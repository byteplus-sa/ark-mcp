"""``gen_task_get`` tool — check Seedance generation tasks.

Tasks are fetched with one ``list_tasks(filter.task_ids=...)`` call per page;
the tool retrieves full details for omitted tasks, entries without a model ID,
and succeeded Seedance entries without the video URL.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress

from fastmcp import Context
from fastmcp.tools import ToolResult
from pydantic import BaseModel, Field

from ark_mcp.artifacts.export import export_ref, prepare_local_export
from ark_mcp.config.model_capabilities import get_capability_registry
from ark_mcp.domain.errors import ProviderError
from ark_mcp.domain.models import GenTaskLookupError
from ark_mcp.observability.logger import info as log_info
from ark_mcp.providers.modelark.generation_tasks import GenerationTaskService
from ark_mcp.providers.modelark.schemas import GenerationTaskResponse
from ark_mcp.providers.retry import call_with_retry
from ark_mcp.runtime import SQLiteTaskOwnershipStore, VideoUsage, get_principal, get_runtime
from ark_mcp.tools._catalog import tool_annotations
from ark_mcp.tools._errors import provider_error_result
from ark_mcp.tools._generation_tasks_shared import (
    RECOMMENDED_POLL_AFTER_MS,
    TERMINAL_STATUSES,
    GenTask,
    build_gen_task,
    build_outputs,
    persist_task_outputs,
)
from ark_mcp.tools._local_export import output_dir_field, overwrite_field
from ark_mcp.tools._task_execution import context_log, persistence_requires_task

_MAX_CONCURRENT_FETCHES = 5
_LIST_PAGE_SIZE = 20
_MAX_LIST_PAGES = 3


class GenTaskGetInput(BaseModel):
    """Input model for ``gen_task_get``."""

    task_ids: list[str] = Field(
        ...,
        min_length=1,
        max_length=50,
        description=(
            "1-50 provider task IDs returned by seedance_create_task. Duplicates are ignored."
        ),
    )
    persist_output: bool = Field(
        False,
        description=(
            "Copy each succeeded task's outputs into durable artifact storage, once per task. "
            "Requires background execution (ark_job_submit or native task augmentation); leave "
            "false for a foreground status poll."
        ),
    )
    output_dir: str | None = output_dir_field("succeeded tasks' outputs")
    overwrite: bool = overwrite_field()


class GenTaskGetOutput(BaseModel):
    """Output model for ``gen_task_get``."""

    tasks: list[GenTask] = Field(..., description="One entry per found task, in request order.")
    errors: list[GenTaskLookupError] = Field(
        default_factory=list,
        description="Task IDs that could not be checked (NOT_OWNED, NOT_FOUND, or a provider code).",
    )
    all_terminal: bool = Field(
        ..., description="True when every found task has finished, so polling can stop."
    )
    active_tasks: int = Field(..., description="Number of found tasks still queued or running.")
    recommended_poll_after_ms: int | None = Field(
        None,
        description="Suggested delay in milliseconds before the next poll; null when all_terminal.",
    )


TOOL_ANNOTATIONS = tool_annotations(idempotent=True, open_world=False)


async def gen_task_get(input: GenTaskGetInput, ctx: Context) -> GenTaskGetOutput | ToolResult:
    """Check status and outputs of tasks from configured Seedance models.

    Pass every task ID in one call. queued or running is not a failure: poll again after
    recommended_poll_after_ms, never resubmit the create tool (that bills a second task).
    Provider output URLs expire in about 24 hours; once all_terminal is true, call again
    through ark_job_submit with persist_output=true to keep durable artifacts. IDs the
    caller does not own and tasks with unbound model IDs are listed in errors.
    """
    task_error = persistence_requires_task(ctx, input.persist_output)
    if task_error is not None:
        return task_error
    if input.output_dir is not None and not input.persist_output:
        raise ValueError("output_dir requires persist_output=true.")
    runtime = get_runtime(ctx)
    owner = get_principal(ctx)
    target = await prepare_local_export(
        output_path=None,
        output_dir=input.output_dir,
        overwrite=input.overwrite,
        ctx=ctx,
        settings=runtime.settings,
    )

    task_ids = list(dict.fromkeys(input.task_ids))
    await context_log(ctx, "info", f"Checking {len(task_ids)} generation tasks")
    errors: list[GenTaskLookupError] = []
    store = runtime.ownership_store
    allowed = None
    # Custom stores and subclasses can define their own per-ID authorization.
    if type(store) is SQLiteTaskOwnershipStore and len(task_ids) > 1:
        # An unencodable ID must still be reported individually.
        with suppress(ValueError):
            allowed = await store.owned_task_ids("modelark", task_ids, owner)
    owned: list[str] = []
    for task_id in task_ids:
        try:
            if allowed is None:
                await store.require_owner("modelark", task_id, owner)
            elif task_id not in allowed:
                raise PermissionError(SQLiteTaskOwnershipStore.NOT_OWNED)
        except (PermissionError, LookupError, ValueError) as exc:
            errors.append(GenTaskLookupError(task_id=task_id, code="NOT_OWNED", message=str(exc)))
        else:
            owned.append(task_id)

    try:
        found = await _fetch_tasks(owned, errors) if owned else {}
    except ProviderError as exc:
        await context_log(ctx, "error", f"Failed to list tasks: {exc.message}")
        return provider_error_result(exc)

    registry = get_capability_registry()
    # Settle the whole verified batch before a download, export or output
    # conversion can fail or be cancelled partway through delivery.
    verified: list[tuple[GenerationTaskResponse, str]] = []
    usage: list[VideoUsage] = []
    for task_id in owned:
        task = found.get(task_id)
        if task is None:
            continue
        caps = registry.resolve_task_model(task.model)
        if caps is None:
            errors.append(
                GenTaskLookupError(
                    task_id=task_id,
                    code="NOT_FOUND",
                    message="Task is unavailable for the configured Seedance models.",
                )
            )
            continue
        verified.append((task, caps.family.value))
        if (tokens := _billable_tokens(task)) is not None:
            usage.append(VideoUsage(task_id, task.model, tokens, _resolution(task)))
    if usage:
        await runtime.budget_ledger.reconcile_videos(owner, usage)

    tasks: list[GenTask] = []
    for task, family in verified:
        persisted = None
        if input.persist_output and task.status == "succeeded":
            persisted = await persist_task_outputs(runtime, owner, task)
            for role, ref in persisted.items():
                persisted[role] = await export_ref(runtime.artifact_store, ref, target, auth=owner)
        outputs = build_outputs(task, persisted)
        tasks.append(build_gen_task(task, family=family, outputs=outputs))

    active = sum(1 for task in tasks if task.status not in TERMINAL_STATUSES)
    log_info("generation_tasks_retrieved", requested=len(task_ids), found=len(tasks), active=active)
    return GenTaskGetOutput(
        tasks=tasks,
        errors=errors,
        all_terminal=active == 0,
        active_tasks=active,
        recommended_poll_after_ms=RECOMMENDED_POLL_AFTER_MS if active else None,
    )


def _billable_tokens(task: GenerationTaskResponse) -> int | None:
    if task.status != "succeeded" or task.error is not None or task.usage is None:
        return None
    return task.usage.billable_tokens


def _resolution(task: GenerationTaskResponse) -> str | None:
    return (
        task.resolution if task.resolution is not None else (task.content or {}).get("resolution")
    )


def _with_list_usage(
    detail: GenerationTaskResponse, listed: GenerationTaskResponse | None
) -> GenerationTaskResponse:
    """A URL refetch can omit usage. Never override a reported or malformed count."""
    if (
        listed is None
        or "usage" in detail.model_fields_set
        or detail.id != listed.id
        or not listed.model
        or detail.model != listed.model
        or detail.status != "succeeded"
        or detail.error is not None
        or _billable_tokens(listed) is None
    ):
        return detail
    fields: dict[str, object] = {"usage": listed.usage}
    # Preserve the list's resolution for the ledger's check against submission.
    if (resolution := _resolution(listed)) is not None:
        if not isinstance(resolution, str) or _resolution(detail) not in (None, resolution):
            return detail
        fields["resolution"] = resolution
    return detail.model_copy(update=fields)


async def _fetch_tasks(
    owned: list[str], errors: list[GenTaskLookupError]
) -> dict[str, GenerationTaskResponse]:
    service = GenerationTaskService()
    found: dict[str, GenerationTaskResponse] = {}
    try:
        for page_num in range(1, _MAX_LIST_PAGES + 1):
            page, _ = await call_with_retry(
                lambda page_num=page_num: service.list_tasks(  # type: ignore[misc]
                    page=page_num, page_size=_LIST_PAGE_SIZE, task_ids=owned
                )
            )
            found.update({task.id: task for task in page.data if task.id in owned})
            if len(found) >= len(owned) or not page.data:
                break

        registry = get_capability_registry()
        refetch = []
        for task_id in owned:
            task = found.get(task_id)
            if (
                task is None
                or not task.model
                or (
                    registry.resolve_task_model(task.model) is not None
                    and task.status == "succeeded"
                    and task.video_url is None
                )
            ):
                refetch.append(task_id)
        limiter = asyncio.Semaphore(_MAX_CONCURRENT_FETCHES)

        async def fetch(task_id: str) -> tuple[str, GenerationTaskResponse | ProviderError]:
            async with limiter:
                try:
                    task, _request_id = await call_with_retry(lambda: service.get_task(task_id))
                except ProviderError as exc:
                    return task_id, exc
                return task_id, task

        for task_id, outcome in await asyncio.gather(*(fetch(t) for t in refetch)):
            if isinstance(outcome, ProviderError):
                found.pop(task_id, None)
                code = (
                    "NOT_FOUND"
                    if outcome.http_status == 404
                    else (outcome.code or "PROVIDER_ERROR")
                )
                errors.append(
                    GenTaskLookupError(task_id=task_id, code=code, message=outcome.message)
                )
            else:
                found[task_id] = _with_list_usage(outcome, found.get(task_id))
    finally:
        await service.close()
    return found

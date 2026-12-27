"""Application ownership and execution safeguards for MCP background tasks."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import wraps
from inspect import signature
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastmcp import Context
from fastmcp.exceptions import NotFoundError, ToolError
from fastmcp.server.dependencies import _is_client_tool_call, extract_version_spec, get_context
from fastmcp.utilities.tasks import TASKS_EXTENSION_ID
from fastmcp.utilities.versions import VersionSpec
from fastmcp_tasks import TasksExtension
from fastmcp_tasks.context import get_task_context
from fastmcp_tasks.creation import create_task
from fastmcp_tasks.encryption import snapshot_codec
from fastmcp_tasks.handlers import tasks_cancel
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from ark_mcp.observability.logger import warning as log_warning
from ark_mcp.runtime import get_principal, get_runtime
from ark_mcp.security.task_admission import admit_background_task

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from fastmcp.server.extensions import (
        ExtensionRequestHandler,
        MethodBinding,
        ToolCallContinuation,
        ToolCallOutcome,
    )
    from fastmcp.tools.base import Tool
    from fastmcp_tasks.models import CreateTaskResult
    from mcp_types import CallToolRequestParams

    from ark_mcp.config.env import Settings
    from ark_mcp.security.auth_context import AuthContext


class TenantTasksExtension(TasksExtension):
    """Enforce application tenant ownership on every task request."""

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        # Docket workers sharing a URL and name can consume each other's jobs.
        queue = self.docket_settings
        if queue.url == "memory://" and "name" not in queue.model_fields_set:
            queue.name = f"{queue.name}-{uuid4().hex}"
        if (
            settings.mcp_auth_mode.value != "local"
            and self.docket_settings.url.startswith(("redis://", "rediss://"))
            and not snapshot_codec().protected
        ):
            raise ValueError("Authenticated Redis tasks require FASTMCP_TASKS_ENCRYPTION_KEY.")

    def methods(self) -> Sequence[MethodBinding]:
        return [
            replace(binding, handler=self._owned_handler(binding.handler))
            for binding in super().methods()
        ]

    def _owned_handler(self, handler: ExtensionRequestHandler) -> ExtensionRequestHandler:
        async def guarded(request: Any, params: Any) -> Any:
            async with Context(self.server) as context:
                try:
                    await require_mcp_task_owner(context, params.task_id)
                except PermissionError:
                    raise MCPError(
                        code=-32602, message="Task is not available to this principal."
                    ) from None
                return await handler(request, params)

        return guarded

    async def intercept_tool_call(
        self,
        params: CallToolRequestParams,
        context: Context,
        call_next: ToolCallContinuation,
    ) -> ToolCallOutcome:
        request = context.request_context
        if (
            not _is_client_tool_call()
            or request is None
            or request.protocol_version not in MODERN_PROTOCOL_VERSIONS
            or context.client_extension_settings(TASKS_EXTENSION_ID) is None
        ):
            return await super().intercept_tool_call(params, context, call_next)

        # Resolve the tool with the same auth, visibility, and version checks
        # as the pinned TasksExtension before touching the queue.
        version_str = extract_version_spec(dict(params.meta) if params.meta else None)
        version = VersionSpec(eq=version_str) if version_str else None
        try:
            target = await context.fastmcp.get_tool(params.name, version)
        except NotFoundError:
            target = None
        if target is None or not target.task_config.supports_tasks():
            return await call_next()

        return await enqueue_mcp_task(context, target, params.arguments, get_principal(context))


async def enqueue_mcp_task(
    context: Context, target: Tool, arguments: dict[str, object] | None, owner: AuthContext
) -> CreateTaskResult:
    """Create and assign an admitted task before releasing the queue gate."""

    async def enqueue() -> CreateTaskResult:
        result = await create_task(target, arguments, context)
        try:
            await claim_mcp_task_owner(context, result.task_id, owner)
        except (Exception, asyncio.CancelledError) as exc:
            # The job is already enqueued. Even a database outage must attempt
            # cleanup, and a failed cancellation must not expose backend errors.
            try:
                await tasks_cancel(context.fastmcp, result.task_id)
            except Exception as cleanup_error:
                log_warning(
                    "unassigned_task_cancel_failed", error_type=type(cleanup_error).__name__
                )
            if isinstance(exc, asyncio.CancelledError):
                raise
            log_warning("task_assignment_failed", error_type=type(exc).__name__)
            raise ToolError(
                "The background job could not be assigned to the caller. "
                "It may have started. Do not automatically resubmit."
            ) from None
        return result

    return await admit_background_task(context, arguments, enqueue)


async def claim_mcp_task_owner(
    context: Context,
    task_id: str,
    owner: AuthContext | None = None,
) -> None:
    """Atomically claim and verify an MCP task for the application principal."""
    resolved_owner = owner or get_principal(context)
    store = get_runtime(context).ownership_store
    # A successful insert establishes ownership atomically. Only conflicts
    # need a second lookup to distinguish a repeated claim from a different owner.
    if not await store.claim("mcp", task_id, resolved_owner):
        await store.require_owner("mcp", task_id, resolved_owner)


async def require_mcp_task_owner(context: Context, task_id: str) -> None:
    """Require the application principal that owns an MCP task."""
    await get_runtime(context).ownership_store.require_owner("mcp", task_id, get_principal(context))


def guard_task_execution[**P, R](handler: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Claim each background execution before starting potentially billable work."""

    @wraps(handler)
    async def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
        task = get_task_context()
        if task is not None:
            context = get_context()
            owner = get_principal(context)
            store = get_runtime(context).ownership_store
            if not await store.claim("mcp-execution", task.task_id, owner):
                raise ToolError(
                    "This background operation already started and will not be replayed. "
                    "Its provider outcome may be unknown; reconcile existing provider tasks "
                    "before submitting another operation."
                )
        return await handler(*args, **kwargs)

    guarded.__dict__["__signature__"] = signature(handler, eval_str=True)
    return guarded

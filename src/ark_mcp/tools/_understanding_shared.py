"""Shared input options, output model, and execution loop for understanding tools.

``seed_understand`` (images/video) and ``seed_audio_understand`` (audio) both
call ModelArk Chat Completions with deep thinking always on and return only
the final answer. This module holds the pieces they share: answer-shaping
options (response_format, json_retry, save_to, return_content, sampling), the
output model, and the billed completion loop with JSON validation, retries,
and local saving. The reasoning trace is discarded here and never returned,
logged, or saved.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, UnknownType
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, model_validator
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, SchemaRegistry

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.config.model_capabilities import UNDERSTANDING_CONTEXT_WINDOW_TOKENS
from ark_mcp.domain.errors import ProviderError
from ark_mcp.domain.models import SchemaViolation, UnderstandingChoice, UnderstandingUsage
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.logger import warning as log_warning
from ark_mcp.providers.modelark.pricing import get_price_book
from ark_mcp.providers.modelark.schemas import (
    ChatCompletionProviderResponse,
    ChatPromptTokensDetails,
)
from ark_mcp.providers.modelark.understanding import SeedUnderstandingService
from ark_mcp.providers.retry import RetryPolicy, call_with_retry
from ark_mcp.runtime import BudgetExceededError, billed_provider_slot
from ark_mcp.security.output_paths import (
    OutputPathError,
    validate_output_target,
    write_output_file,
)
from ark_mcp.tools._errors import provider_error_result
from ark_mcp.tools._task_execution import context_log
from ark_mcp.tools._understanding_cost import LITE_MODEL, PURE_AUDIO_ESTIMATE, understanding_cost

# Chat timeouts are safe to retry but are not auto-retried: a second full-length
# thinking run would double latency and token cost. 429/5xx are still retried.
_UNDERSTANDING_RETRY_POLICY = RetryPolicy(retry_timeouts=False)

_SUMMARY_CHARS = 2000
_MAX_SCHEMA_BYTES = 64 * 1024
_MAX_OUTPUT_TOKENS = 32_768
_OFFLINE: SchemaRegistry = Registry()
_JSON_ANSWER = TypeAdapter(JsonValue)
SaveTarget = tuple[Path, list[Path]] | None


def _check_references(schema: dict[str, Any]) -> None:
    """Resolve only embedded schemas. Leave data inside const, examples, etc. alone."""
    root = DRAFT202012.create_resource(schema)
    pending = [(root, _OFFLINE.resolver_with_root(root))]
    checked: set[int] = set()
    while pending:
        resource, resolver = pending.pop()
        if isinstance(resource.contents, bool) or id(resource.contents) in checked:
            continue
        checked.add(id(resource.contents))
        for keyword in ("$ref", "$dynamicRef"):
            if keyword in resource.contents:
                resolved = resolver.lookup(resource.contents[keyword])
                if not isinstance(resolved.contents, (dict, bool)):
                    raise ValueError("Schema reference must point to a schema.")
                # A pointer may target a custom keyword outside ordinary subschemas.
                if id(resolved.contents) not in checked:
                    Draft202012Validator.check_schema(resolved.contents)
                    pending.append(
                        (DRAFT202012.create_resource(resolved.contents), resolved.resolver)
                    )
        pending.extend((child, resolver.in_subresource(child)) for child in resource.subresources())


class UnderstandingJsonSchema(BaseModel):
    """JSON Schema the answer must satisfy, enforced by the provider during decoding."""

    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(
        ...,
        pattern=r"^[A-Za-z0-9_-]{1,64}$",
        description="Schema name sent to the provider (1-64 chars: letters, digits, '_', '-').",
    )
    schema_: dict[str, Any] = Field(
        ...,
        alias="schema",
        description="JSON Schema (draft 2020-12) the answer must satisfy; at most 64 KB serialized.",
    )
    description: str | None = Field(
        None, max_length=2000, description="Optional description of the schema's purpose."
    )
    strict: bool = Field(
        True, description="Ask the provider to enforce the schema strictly during decoding."
    )


class UnderstandingResponseFormat(BaseModel):
    """Output format constraint for the answer."""

    type: Literal["text", "json_object", "json_schema"] = Field(
        ...,
        description="'text', 'json_object' (any JSON object), or 'json_schema' (JSON matching json_schema).",
    )
    json_schema: UnderstandingJsonSchema | None = Field(
        None, description="Required when type='json_schema'; must be omitted otherwise."
    )

    @model_validator(mode="after")
    def _check_schema(self) -> UnderstandingResponseFormat:
        if self.type == "json_schema":
            if self.json_schema is None:
                raise ValueError("response_format.json_schema is required when type='json_schema'.")
            schema = self.json_schema.schema_
            try:
                if len(json.dumps(schema, allow_nan=False)) > _MAX_SCHEMA_BYTES:
                    raise ValueError("response_format.json_schema.schema must be at most 64 KB.")
                Draft202012Validator.check_schema(schema)
                _check_references(schema)
            except Unresolvable as exc:
                raise ValueError(
                    "Schema references must resolve within the supplied document."
                ) from exc
            except RecursionError as exc:
                raise ValueError("The JSON schema is nested too deeply.") from exc
            except SchemaError as exc:
                raise ValueError(
                    f"response_format.json_schema.schema is invalid: {exc.message}"
                ) from exc
        elif self.json_schema is not None:
            raise ValueError("response_format.json_schema is only allowed when type='json_schema'.")
        return self

    def provider_payload(self) -> dict[str, Any]:
        """Serialize for the provider, sending ``schema_`` under its ``schema`` alias."""
        return self.model_dump(by_alias=True, exclude_none=True)


class UnderstandingOptions(BaseModel):
    """Prompt and answer-shaping options shared by the understanding tools."""

    prompt: str = Field(
        ...,
        min_length=1,
        max_length=32000,
        description="The question or task for the model.",
    )
    system: str | None = Field(
        None,
        max_length=32000,
        description="System instruction for the model.",
    )
    reasoning_effort: Literal["low", "medium", "high"] = Field(
        "medium",
        description="Deep-thinking depth; thinking is always on. Higher costs more latency and tokens.",
    )
    response_format: UnderstandingResponseFormat | None = Field(
        None,
        description="Force JSON output; the parsed result is returned in choices[].parsed.",
    )
    json_retry: int = Field(
        0,
        ge=0,
        le=2,
        description=(
            "Extra billed attempts when a JSON answer fails to parse or validate. If budget "
            "blocks a retry, the previous answer is returned. For truncated answers "
            "(finish_reason='length'), raise max_tokens."
        ),
    )
    save_to: str | None = Field(
        None,
        description=(
            "Absolute file path (stdio only) to write the final answer to (JSON when parsed, "
            "else UTF-8 text). Must be inside an allowed output root; checked before the model runs."
        ),
    )
    overwrite: bool = Field(
        False,
        description="Allow save_to to replace an existing file with different content.",
    )
    return_content: Literal["full", "summary", "none"] = Field(
        "full",
        description=(
            "Answer text to inline: 'full', 'summary' (first 2,000 characters), or 'none' "
            "(use with save_to). parsed is always returned when available."
        ),
    )
    temperature: float | None = Field(
        None,
        ge=0.0,
        le=2.0,
        description="Sampling temperature.",
    )
    max_tokens: int | None = Field(
        None,
        ge=1,
        le=_MAX_OUTPUT_TOKENS,
        description=(
            "Maximum output tokens including thinking. Defaults to the server cap of "
            "32,768 when omitted; raise a lower limit if finish_reason='length'."
        ),
    )
    top_p: float | None = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Nucleus sampling probability.",
    )
    repetition_penalty: float | None = Field(
        None,
        ge=0.0,
        le=2.0,
        description="Repetition penalty.",
    )


class SeedUnderstandOutput(BaseModel):
    """Output model for ``seed_understand`` and ``seed_audio_understand``."""

    provider: Literal["byteplus-modelark"] = Field(
        "byteplus-modelark", description="Provider that generated the response."
    )
    model: str = Field(..., description="Model ID used for the completion.")
    completion_id: str | None = Field(
        None,
        description="Provider completion ID (e.g. 'chatcmpl-...') for tracing.",
    )
    choices: list[UnderstandingChoice] = Field(
        ..., description="Model completion choices (one for non-streaming)."
    )
    usage: UnderstandingUsage = Field(
        ..., description="Token usage summed over all attempts (including json_retry attempts)."
    )
    attempts: int = Field(
        1,
        description="Completions that produced an answer: 1 plus json_retry attempts used.",
    )
    saved_path: str | None = Field(
        None, description="Absolute path the answer was written to when save_to was set."
    )
    saved_bytes: int | None = Field(
        None, description="Size in bytes of the file written to saved_path."
    )
    request_id: str | None = Field(None, description="Provider request ID for support tracing.")


def _check_json(
    content: str,
    finish_reason: str,
    response_format: UnderstandingResponseFormat | None,
) -> tuple[dict[str, Any] | list[Any] | None, SchemaViolation | None]:
    """Parse and (for json_schema) validate the answer. Never raises."""
    if response_format is None or response_format.type == "text":
        return None, None
    try:
        value = _JSON_ANSWER.validate_json(content, strict=True)
        # Pydantic accepts Infinity and NaN, which are invalid in saved JSON.
        json.dumps(value, allow_nan=False, ensure_ascii=False)
    except (ValueError, RecursionError):
        return None, SchemaViolation(
            path="", message="Answer is not valid, serializable JSON.", finish_reason=finish_reason
        )
    if not isinstance(value, dict) and not (
        response_format.type == "json_schema" and isinstance(value, list)
    ):
        return None, SchemaViolation(
            path="",
            message="Answer does not have the required JSON container type.",
            finish_reason=finish_reason,
        )
    if response_format.json_schema is not None:
        validator = Draft202012Validator(response_format.json_schema.schema_, registry=_OFFLINE)
        try:
            error = next(validator.iter_errors(value), None)
        except (Unresolvable, UnknownType, RecursionError, ArithmeticError, ValueError, TypeError):
            return None, SchemaViolation(
                path="",
                message="The schema could not be evaluated locally.",
                finish_reason=finish_reason,
            )
        if error is not None:
            pointer = "".join(
                "/" + str(part).replace("~", "~0").replace("/", "~1")
                for part in error.absolute_path
            )
            return None, SchemaViolation(
                path=pointer, message=error.message, finish_reason=finish_reason
            )
    return value, None


def _retry_prompt(prompt: str, violation: SchemaViolation) -> str:
    location = f" at {violation.path}" if violation.path else ""
    return (
        f"{prompt}\n\nYour previous answer was rejected{location}: {violation.message}. "
        "Reply again with only the corrected JSON."
    )


async def prepare_understanding(
    options: UnderstandingOptions, ctx: Context, message: str
) -> tuple[Settings, SaveTarget]:
    """Check credentials and the local target before an upload or paid completion."""
    await context_log(ctx, "info", message)
    await ctx.report_progress(progress=10, total=100)
    settings = get_settings()
    if not settings.has_understanding:
        raise ValueError(
            "BYTEPLUS_MODELARK_API_KEY is not configured. Set it in .env to enable understanding tools."
        )
    return settings, await validate_output_target(
        options.save_to, ctx=ctx, settings=settings, kind="file", field="save_to"
    )


async def run_understanding[OutputT: SeedUnderstandOutput](
    options: UnderstandingOptions,
    ctx: Context,
    *,
    save_target: SaveTarget,
    model_id: str,
    supports_thinking: bool,
    output_cls: type[OutputT],
    image_parts: list[dict[str, Any]] | None = None,
    video_parts: list[dict[str, Any]] | None = None,
    audio_parts: list[dict[str, Any]] | None = None,
    audio_rejection_fallback: (
        Callable[[ProviderError], Awaitable[list[dict[str, Any]] | None]] | None
    ) = None,
) -> OutputT | ToolResult:
    """Run the billed completion loop after prepare_understanding preflight.

    ``audio_rejection_fallback`` is consulted once, when the first request is
    rejected. It returns replacement ``audio_parts`` to retry with (a rejected
    request is not billed), or None to report the original error.
    """
    await ctx.report_progress(progress=30, total=100)

    response_format_payload = (
        options.response_format.provider_payload() if options.response_format else None
    )
    output_limit = options.max_tokens or _MAX_OUTPUT_TOKENS
    context_window = UNDERSTANDING_CONTEXT_WINDOW_TOKENS
    system_bytes = len((options.system or "").encode())
    schema_bytes = (
        len(json.dumps(response_format_payload, ensure_ascii=False).encode())
        if response_format_payload is not None
        else 0
    )

    service = SeedUnderstandingService()
    prompt = options.prompt
    usage = UnderstandingUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
    attempts = 0
    response: ChatCompletionProviderResponse | None = None
    request_id: str | None = None
    choices: list[UnderstandingChoice] = []
    try:
        while True:
            request = SeedUnderstandingService.build_request(
                model=model_id,
                prompt=prompt,
                image_parts=image_parts,
                video_parts=video_parts,
                audio_parts=audio_parts,
                system=options.system,
                thinking=supports_thinking,
                reasoning_effort=options.reasoning_effort,
                temperature=options.temperature,
                max_tokens=output_limit,
                top_p=options.top_p,
                repetition_penalty=options.repetition_penalty,
                response_format=response_format_payload,
            )
            # A rejected audio URL can become a video file on retry. Only pure
            # audio has a documented duration bound. Other media keep the full
            # context reservation because the provider tokenizes them remotely.
            has_audio = bool(audio_parts or (model_id == LITE_MODEL and video_parts))
            text_tokens = len(prompt.encode()) + system_bytes + schema_bytes + 128
            estimated_details = None
            if (
                model_id == LITE_MODEL
                and audio_parts
                and not any(part["kind"] == "video_file_id" for part in audio_parts)
            ):
                estimated_prompt = min(context_window, text_tokens + PURE_AUDIO_ESTIMATE)
                estimated_details = ChatPromptTokensDetails(audio_tokens=PURE_AUDIO_ESTIMATE)
            elif image_parts or video_parts or audio_parts:
                estimated_prompt = context_window
            else:
                estimated_prompt = min(context_window, text_tokens)
            # Freeze the account price snapshot for this attempt, including settlement.
            pricing = get_price_book().lookup(model_id)
            estimated_cost, source = understanding_cost(
                model_id,
                pricing,
                prompt=estimated_prompt,
                completion=output_limit,
                has_audio=has_audio,
                details=estimated_details,
            )
            log_info(
                "cost_estimate",
                product="understanding",
                variations=1,
                estimated_cost_usd=estimated_cost,
                price_source=source,
            )
            await ctx.report_progress(progress=50, total=100)
            try:
                async with billed_provider_slot(
                    ctx,
                    provider="modelark",
                    product="understanding",
                    estimated_cost_usd=estimated_cost,
                ) as record_cost:
                    attempt_response, request_id = await call_with_retry(
                        lambda request=request: service.generate(request),  # type: ignore[misc]
                        policy=_UNDERSTANDING_RETRY_POLICY,
                    )
                    reported = attempt_response.usage
                    if reported is not None and reported.has_reliable_totals:
                        measured_cost, _ = understanding_cost(
                            model_id,
                            pricing,
                            prompt=reported.prompt_tokens,
                            completion=reported.completion_tokens,
                            has_audio=has_audio,
                            details=reported.prompt_tokens_details,
                        )
                        record_cost(measured_cost)
                    response = attempt_response
            except BudgetExceededError:
                if not choices:
                    raise
                log_warning(
                    "understanding_retry_budget_exhausted_keeping_previous",
                    model=model_id,
                    attempt=attempts + 1,
                )
                break
            except ProviderError as exc:
                if audio_rejection_fallback is not None and not choices:
                    try:
                        replacement = await audio_rejection_fallback(exc)
                    except ProviderError as fallback_exc:
                        await context_log(
                            ctx, "error", f"Audio fallback failed: {fallback_exc.message}"
                        )
                        return provider_error_result(fallback_exc)
                    if replacement is not None:
                        audio_parts = replacement
                        audio_rejection_fallback = None
                        continue
                await context_log(ctx, "error", f"Understanding failed: {exc.message}")
                if choices:
                    # A json_retry attempt failed, but the previous attempt was
                    # billed and produced an answer: keep it instead of losing it.
                    log_warning(
                        "understanding_retry_failed_keeping_previous",
                        model=model_id,
                        attempt=attempts + 1,
                        code=exc.code,
                    )
                    break
                return provider_error_result(exc)

            attempts += 1
            measured = SeedUnderstandingService.extract_usage(attempt_response)
            usage.prompt_tokens += measured.prompt_tokens
            usage.completion_tokens += measured.completion_tokens
            usage.total_tokens += measured.total_tokens
            details = measured.completion_tokens_details
            if details is not None and details.reasoning_tokens is not None:
                usage.reasoning_tokens = (usage.reasoning_tokens or 0) + details.reasoning_tokens

            # Capture only the answer. Keep full text until save_to has succeeded.
            choices = []
            for choice in attempt_response.choices:
                content = choice.message.content or ""
                finish_reason = choice.finish_reason or "stop"
                parsed, violation = _check_json(content, finish_reason, options.response_format)
                # Preserve invalid provider surrogates as escapes for UTF-8 files and MCP.
                if not content.isascii():
                    content = content.encode("utf-8", "backslashreplace").decode()
                choices.append(
                    UnderstandingChoice(
                        content=content,
                        content_chars=len(content),
                        parsed=parsed,
                        schema_violation=violation,
                        finish_reason=finish_reason,
                    )
                )

            first_violation = choices[0].schema_violation if choices else None
            if (
                first_violation is None
                or first_violation.finish_reason == "length"
                or attempts > options.json_retry
            ):
                break
            log_warning(
                "understanding_schema_violation_retry",
                model=model_id,
                attempt=attempts,
                path=first_violation.path,
            )
            prompt = _retry_prompt(options.prompt, first_violation)
    finally:
        await service.close()

    await ctx.report_progress(progress=80, total=100)
    if response is None:  # unreachable: the loop returns or raises before this
        raise RuntimeError("Understanding completed without a provider response.")

    saved_path: str | None = None
    saved_bytes: int | None = None
    if save_target is not None and choices:
        target, roots = save_target
        content, parsed = choices[0].content, choices[0].parsed
        payload = (
            json.dumps(parsed, indent=2, ensure_ascii=False) + "\n"
            if parsed is not None
            else content
        ).encode("utf-8")
        try:
            outcome = await asyncio.to_thread(
                write_output_file, target, payload, roots=roots, overwrite=options.overwrite
            )
        except (OutputPathError, OSError) as exc:
            # The completion was billed; keep the answer inline rather than failing.
            await context_log(ctx, "warning", f"save_to failed: {exc}")
        else:
            saved_path = str(outcome.path)
            saved_bytes = outcome.bytes

    limit = {"none": 0, "summary": _SUMMARY_CHARS}.get(options.return_content)
    for index, answer in enumerate(choices):
        if answer.schema_violation:
            log_warning(
                "understanding_schema_violation",
                model=model_id,
                path=answer.schema_violation.path,
                finish_reason=answer.finish_reason,
            )
        if index == 0 and save_target and saved_path is None:
            continue  # A failed save must leave the full first answer available.
        if limit is not None and answer.content_chars > limit:
            answer.content = answer.content[:limit]
            answer.content_truncated = True

    await ctx.report_progress(progress=100, total=100)
    log_info(
        "understanding_complete",
        model=model_id,
        choices=len(choices),
        attempts=attempts,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        request_id=request_id,
    )

    return output_cls(
        model=model_id,
        completion_id=SeedUnderstandingService.extract_completion_id(response),
        choices=choices,
        usage=usage,
        attempts=attempts,
        saved_path=saved_path,
        saved_bytes=saved_bytes,
        request_id=request_id,
    )

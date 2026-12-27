"""Low-cardinality Prometheus metrics and FastMCP request instrumentation."""

from __future__ import annotations

import asyncio
import inspect
from functools import wraps
from time import perf_counter
from typing import TYPE_CHECKING, Literal, cast

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.utilities.tasks import TASKS_EXTENSION_ID
from fastmcp_tasks.context import get_task_context
from fastmcp_tasks.models import CreateTaskResult
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from prometheus_client import Counter, Histogram

from ark_mcp.background_jobs import background_tool_spec

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import mcp.types as mt
    from fastmcp.tools import ToolResult

TOOL_REQUESTS = Counter(
    "ark_mcp_tool_requests_total",
    "MCP tool requests by tool and outcome.",
    ("tool", "status"),
)
TOOL_DURATION = Histogram(
    "ark_mcp_tool_duration_seconds",
    "MCP tool execution duration.",
    ("tool",),
)
TOOL_ADMISSION_DURATION = Histogram(
    "ark_mcp_tool_admission_duration_seconds",
    "MCP background task admission duration, excluding worker execution.",
    ("tool",),
)
BACKGROUND_JOB_SUBMISSIONS = Counter(
    "ark_mcp_background_job_submissions_total",
    "Background job submissions by allowlisted target, outcome, and entry path.",
    ("target", "status", "path"),
)
PROVIDER_REQUESTS = Counter(
    "ark_mcp_provider_requests_total",
    "Provider requests by provider, operation, and outcome.",
    ("provider", "operation", "status"),
)
PROVIDER_DURATION = Histogram(
    "ark_mcp_provider_duration_seconds",
    "Provider request duration.",
    ("provider", "operation"),
)
ARTIFACT_OPERATIONS = Counter(
    "ark_mcp_artifact_operations_total",
    "Artifact operations by operation, outcome, and media type.",
    ("operation", "status", "media_type"),
)
BUDGET_REJECTIONS = Counter(
    "ark_mcp_budget_rejections_total",
    "Budget rejections by product.",
    ("product",),
)
RETRY_ATTEMPTS = Counter(
    "ark_mcp_retry_attempts_total",
    "Safe provider retry attempts.",
    ("provider", "operation"),
)


def record_background_job_submission(
    *,
    target: str,
    status: Literal["accepted", "rejected"],
    path: Literal["native", "compatibility"],
) -> None:
    """Record one bounded-cardinality background job admission outcome."""
    if background_tool_spec(target) is None:
        return
    BACKGROUND_JOB_SUBMISSIONS.labels(target=target, status=status, path=path).inc()


def _is_native_background_submission(
    context: MiddlewareContext[mt.CallToolRequestParams],
) -> bool:
    spec = background_tool_spec(context.message.name)
    if spec is None:
        return False
    if spec.mode == "required":
        return True
    fastmcp_context = context.fastmcp_context
    if fastmcp_context is None or fastmcp_context.request_context is None:
        return False
    return (
        fastmcp_context.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS
        and fastmcp_context.client_extension_settings(TASKS_EXTENSION_ID) is not None
    )


def _record_native_submission_rejection(target: str, native_submission: bool) -> None:
    if native_submission:
        record_background_job_submission(
            target=target,
            status="rejected",
            path="native",
        )


def instrument_tool_execution[**Parameters, ReturnValue](
    handler: Callable[Parameters, Awaitable[ReturnValue]], *, tool_name: str
) -> Callable[Parameters, Awaitable[ReturnValue]]:
    """Measure real task workers while preserving foreground middleware counts."""

    @wraps(handler)
    async def measured(*args: Parameters.args, **kwargs: Parameters.kwargs) -> ReturnValue:
        if get_task_context() is None:
            return await handler(*args, **kwargs)
        started = perf_counter()
        try:
            result = await handler(*args, **kwargs)
        except asyncio.CancelledError:
            TOOL_REQUESTS.labels(tool=tool_name, status="cancelled").inc()
            raise
        except Exception:
            TOOL_REQUESTS.labels(tool=tool_name, status="exception").inc()
            raise
        else:
            status = "error" if getattr(result, "is_error", False) else "success"
            TOOL_REQUESTS.labels(tool=tool_name, status=status).inc()
            return result
        finally:
            TOOL_DURATION.labels(tool=tool_name).observe(perf_counter() - started)

    measured.__dict__["__signature__"] = inspect.signature(handler, eval_str=True)
    return measured


class MetricsMiddleware(Middleware):
    """Measure MCP tool calls without tenant, model, URL, or request labels."""

    def __init__(self, *, tool_names: frozenset[str] | None = None) -> None:
        self._tool_names = tool_names

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        tool_name = context.message.name
        if self._tool_names is not None and tool_name not in self._tool_names:
            tool_name = "unknown"
        started = perf_counter()
        accepted = False
        native_submission = _is_native_background_submission(context)
        try:
            result = cast("ToolResult | CreateTaskResult", await call_next(context))
        except asyncio.CancelledError:
            TOOL_REQUESTS.labels(tool=tool_name, status="cancelled").inc()
            _record_native_submission_rejection(tool_name, native_submission)
            raise
        except Exception:
            TOOL_REQUESTS.labels(tool=tool_name, status="exception").inc()
            _record_native_submission_rejection(tool_name, native_submission)
            raise
        else:
            if isinstance(result, CreateTaskResult):
                accepted = True
                status = "accepted"
                record_background_job_submission(
                    target=tool_name,
                    status="accepted",
                    path="native",
                )
            else:
                status = "error" if result.is_error else "success"
                _record_native_submission_rejection(tool_name, native_submission)
            TOOL_REQUESTS.labels(tool=tool_name, status=status).inc()
            return cast("ToolResult", result)
        finally:
            duration = TOOL_ADMISSION_DURATION if accepted or native_submission else TOOL_DURATION
            duration.labels(tool=tool_name).observe(perf_counter() - started)

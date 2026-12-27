"""Shared error-result helpers for tool handlers."""

from __future__ import annotations

from fastmcp.tools import ToolResult

from ark_mcp.domain.errors import ProviderError


def format_provider_error_text(exc: ProviderError) -> str:
    """Render a normalized provider error as a human-readable text string.

    The leading ``"{provider} {operation} failed: {message}"`` prefix is kept
    stable so existing callers and assertions continue to match. The remaining
    normalized fields are appended as a bracketed suffix so they are not lost
    when structured content is omitted.
    """
    prefix = f"{exc.provider} {exc.operation} failed: {exc.message}"

    meta: list[str] = []
    if exc.code:
        meta.append(f"code={exc.code}")
    if exc.http_status is not None:
        meta.append(f"http_status={exc.http_status}")
    if exc.request_id:
        meta.append(f"request_id={exc.request_id}")
    meta.append(f"retryable={exc.safe_to_retry}")
    if exc.ambiguous_completion is not None:
        meta.append(f"ambiguous_completion={exc.ambiguous_completion}")

    rendered = f"{prefix} [{', '.join(meta)}]"
    if exc.ambiguous_completion:
        return (
            f"{rendered} The operation may have succeeded; inspect the resource or task status "
            "before retrying."
        )
    return rendered


def provider_error_result(exc: ProviderError) -> ToolResult:
    """Return a safe MCP error result as text-only content.

    The tool's declared output schema is a strict success shape, so the error
    result intentionally carries no ``structured_content``. Returning
    ``{"error": ...}`` here would violate the output schema under strict MCP
    clients (e.g. TRAE) that validate structured content against the declared
    output schema, masking the real provider error behind a schema-validation
    failure. The normalized error fields are embedded in the text content so
    they remain available to callers.
    """
    return ToolResult(
        content=format_provider_error_text(exc),
        is_error=True,
    )

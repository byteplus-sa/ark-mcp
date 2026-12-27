"""Shared HTTP gateway base for BytePlus provider clients.

Both provider gateways (ModelArk for Seedream/Seedance and Seed Speech for Seed
Audio) share the same lifecycle, transport, timeout, and connection-error
normalization. Subclasses provide provider-specific headers, the provider name,
request-ID extraction, and HTTP error normalization.
"""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import perf_counter
from typing import Any, ClassVar

import httpx
from fastmcp.telemetry import get_tracer, record_span_error

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError, ProviderName
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.metrics import PROVIDER_DURATION, PROVIDER_REQUESTS

# A JSON fragment inside an error message may retain its escaped slashes.
_MEDIA_URI = re.compile(
    r"(?:(?:https?|tos|s3|asset):(?:\\?/){2}|data:[^,\s]{0,256};base64,)\S*", re.I
)


def redact_media_uris(message: str) -> str:
    """Retain the reason for failure without echoed media or temporary access links."""
    return _MEDIA_URI.sub("[REDACTED_URL]", message)


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                return None
            seconds = max(0.0, (retry_at - (now or datetime.now(UTC))).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def echoes_request_credentials(response: httpx.Response, value: str) -> bool:
    """Check diagnostic fields and unmodified output links against the outgoing headers."""
    try:
        headers = response.request.headers
    except RuntimeError:  # A detached response has no associated request.
        return False
    auth = headers.get("Authorization", "")
    credentials: tuple[str | None, ...]
    if auth.startswith("HMAC-SHA256 "):
        credentials = (
            auth.partition("Credential=")[2].partition("/")[0],
            auth.partition("Signature=")[2],
            headers.get("X-Security-Token"),
        )
    else:
        credentials = (headers.get("X-Api-Key"), auth.removeprefix("Bearer "))
    return any(key and key in value for key in credentials)


def safe_response_field(
    response: httpx.Response, value: object, *, message: bool = False
) -> str | None:
    """Avoid exposing media references or request credentials in provider diagnostics."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or echoes_request_credentials(response, value)
    ):
        return None
    if not message and _MEDIA_URI.search(value):
        return None
    return redact_media_uris(value) if message else value


def parse_error_fields(
    response: httpx.Response, *, nested: bool = False
) -> tuple[str | None, str | None]:
    """Read only the code and message, never a repr of a partial provider result."""
    try:
        body = response.json()
    except (ValueError, RecursionError):
        # Some upstream gateways return a short plain-text HTTP failure. Never
        # echo a success body, structured data, URLs or authentication headers.
        raw = response.content
        if (
            response.is_error
            and len(raw) <= 128
            and response.headers.get("content-type", "").partition(";")[0] in ("", "text/plain")
            and re.fullmatch(rb"[A-Za-z]+(?: [A-Za-z]+)*[.!?]?", raw)
            and not re.search(rb"\b(?:bearer|authorization|password|token|secret)\b", raw, re.I)
        ):
            return None, safe_response_field(response, raw.decode("ascii"))
        return None, None

    if nested and isinstance(body, dict):
        body = body.get("error", body)
    if not isinstance(body, dict):
        return None, None
    raw_code = body.get("code")
    code = safe_response_field(response, str(raw_code) if type(raw_code) is int else raw_code)
    if response.is_success and not code:
        return None, None
    return code, safe_response_field(response, body.get("message"), message=True)


class BaseHttpGateway(ABC):
    """Abstract base for authenticated BytePlus HTTP gateway clients."""

    PROVIDER: ClassVar[ProviderName]
    _api_key: str
    _base_url: str
    _timeout: float
    _connect_timeout: float
    _client: httpx.AsyncClient | None

    @abstractmethod
    def _headers(self) -> dict[str, str]:
        """Return the auth/content headers for a request."""

    @staticmethod
    def extract_request_id(response: httpx.Response) -> str | None:
        """Extract the provider request/diagnostic ID from a response.

        Default implementation returns ``None``. Providers that return a
        diagnostic ID in response headers (e.g. ModelArk's ``X-Request-Id``,
        Seed Speech's ``X-Tt-Logid``) override this. Providers that return
        the ID in the response body extract it from the parsed body in their
        service layer instead.
        """
        return None

    @classmethod
    @abstractmethod
    def normalize_error(cls, response: httpx.Response, operation: str) -> ProviderError:
        """Normalize an error HTTP response into a ``ProviderError``."""

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=self._connect_timeout),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    @property
    def base_url(self) -> str:
        return self._base_url

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        client = await self._ensure_client()
        url = f"{self._base_url}{path}"
        log_info(f"{self.PROVIDER}_request", method=method, path=path)
        headers = kwargs.pop("headers", None) or self._headers()
        operation = method.lower()
        started = perf_counter()
        with get_tracer().start_as_current_span(f"provider.{self.PROVIDER}.{operation}") as span:
            span.set_attribute("provider.name", self.PROVIDER)
            span.set_attribute("http.request.method", method)
            try:
                response = await client.request(method, url, headers=headers, **kwargs)
            except Exception as exc:
                PROVIDER_REQUESTS.labels(
                    provider=self.PROVIDER,
                    operation=operation,
                    status="exception",
                ).inc()
                # HTTPX decoding happens after dispatch, but DecodingError is
                # outside TransportError. Apply each adapter's read-failure policy.
                if isinstance(exc, httpx.DecodingError):
                    failure = httpx.ReadError("Invalid provider response encoding.")
                    record_span_error(span, failure)
                    raise failure from None
                record_span_error(span, exc)
                raise
            else:
                span.set_attribute("http.response.status_code", response.status_code)
                status = "error" if response.status_code >= 400 else "success"
                PROVIDER_REQUESTS.labels(
                    provider=self.PROVIDER,
                    operation=operation,
                    status=status,
                ).inc()
                return response
            finally:
                PROVIDER_DURATION.labels(
                    provider=self.PROVIDER,
                    operation=operation,
                ).observe(perf_counter() - started)

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def health_check(self, *, timeout_seconds: float = 2.0) -> bool:
        """Return True if the provider base URL responds within the timeout."""
        client = await self._ensure_client()
        try:
            await client.get(
                self._base_url,
                timeout=httpx.Timeout(timeout_seconds, connect=timeout_seconds),
            )
        except Exception:
            return False
        return True

    @classmethod
    def normalize_timeout(cls, operation: str, *, side_effect: bool = True) -> ProviderError:
        """Normalize an HTTP timeout.

        ``side_effect=True`` (the default) is for mutations such as create,
        generate, cancel, and delete: the provider may have acted, so the error
        is ambiguous and must not be retried blindly. ``side_effect=False`` is
        for read-only queries and completions that create no provider state:
        the error is retryable and not ambiguous.
        """
        if side_effect:
            message = (
                f"Request timed out during '{operation}'. "
                "The operation may have succeeded. "
                "Do not retry blindly; reconcile using the task ID or request ID."
            )
        else:
            message = (
                f"Request timed out during '{operation}'. "
                "No provider-side state was created, so it is safe to retry."
            )
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=None,
                code="TIMEOUT",
                message=message,
                request_id=None,
                retryable=not side_effect,
                ambiguous_completion=side_effect,
            )
        )

    @classmethod
    def normalize_connection_error(cls, operation: str, exc: Exception) -> ProviderError:
        # Keep actionable network reasons without echoing addresses or signed URLs.
        detail = str(exc).casefold()
        reason = next(
            (
                label
                for label in (
                    "connection refused",
                    "network is unreachable",
                    "certificate verify failed",
                )
                if label in detail
            ),
            type(exc).__name__,
        )
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=None,
                code="CONNECTION_ERROR",
                message=f"Failed to connect to {cls.PROVIDER}: {reason}",
                request_id=None,
                retryable=True,
            )
        )

    @classmethod
    def normalize_transport_error(
        cls, operation: str, exc: Exception, *, side_effect: bool | None = None
    ) -> ProviderError:
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=None,
                code="TRANSPORT_ERROR",
                message=f"Transport error during '{operation}': {type(exc).__name__}",
                ambiguous_completion=side_effect,
                request_id=None,
                retryable=True,
            )
        )

    @classmethod
    def ambiguous_transport_error(cls, operation: str, exc: Exception) -> ProviderError:
        """Normalize a post-dispatch transport failure of a mutation."""
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=None,
                code="TRANSPORT_ERROR",
                message=(
                    f"Transport error during '{operation}': {type(exc).__name__}. "
                    "The operation may have succeeded; do not retry blindly."
                ),
                request_id=None,
                retryable=False,
                ambiguous_completion=True,
            )
        )


class ApiKeyGateway(BaseHttpGateway):
    """Shared constructor for the four data-plane gateways."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        connect_timeout: float | None = None,
    ) -> None:
        settings = get_settings()
        key, url = self._defaults(settings)
        self._api_key = api_key or key
        self._base_url = (base_url or url).rstrip("/")
        self._timeout = timeout or settings.request_timeout_ms / 1000
        self._connect_timeout = connect_timeout or settings.connect_timeout_ms / 1000
        self._client = None

    @staticmethod
    @abstractmethod
    def _defaults(settings: Settings) -> tuple[str, str]:
        """Select the credential and endpoint for this service."""

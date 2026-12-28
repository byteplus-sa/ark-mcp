"""Seed Speech HTTP gateway — client for Seed Audio (full-scene audio generation).

Seed Audio is hosted by Seed Speech and uses ``X-Api-Key`` authentication,
distinct from ModelArk's ``Authorization: Bearer``. The gateway handles
request/response, error normalization, and diagnostic ``X-Tt-Logid`` capture.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from time import perf_counter
from typing import TYPE_CHECKING, Any, ClassVar

from ark_mcp.domain.errors import NormalizedProviderError, ProviderError, ProviderName
from ark_mcp.observability.logger import error as log_error
from ark_mcp.observability.metrics import PROVIDER_DURATION, PROVIDER_REQUESTS
from ark_mcp.providers.base import (
    ApiKeyGateway,
    parse_error_fields,
    parse_retry_after,
    safe_response_field,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import httpx

    from ark_mcp.config.env import Settings


class SpeechHttpGateway(ApiKeyGateway):
    """Shared diagnostic IDs and HTTP failures for Speech and ASR."""

    PROVIDER: ClassVar[ProviderName] = "seed-speech"
    ERROR_EVENT: ClassVar[str] = "seed_speech_error"

    @staticmethod
    def extract_request_id(response: httpx.Response) -> str | None:
        """Extract the diagnostic ``X-Tt-Logid`` from response headers."""
        return safe_response_field(response, response.headers.get("X-Tt-Logid"))

    extract_log_id = extract_request_id

    @staticmethod
    def _status(response: httpx.Response) -> str | None:
        status: str | None = response.headers.get("x-api-status-code")
        if status is None:
            return None
        if (
            len(status) == 8
            and status.isascii()
            and status.isdecimal()
            and safe_response_field(response, status)
        ):
            return status
        return "INVALID_STATUS"

    @classmethod
    def normalize_error(
        cls, response: httpx.Response, operation: str, *, side_effect: bool = True
    ) -> ProviderError:
        """Treat 5xx as ambiguous unless the caller explicitly identifies a read."""
        log_id = cls.extract_log_id(response)
        status = response.status_code

        code, message = parse_error_fields(response)
        if not code:
            # Speech may supply only a header diagnostic, including on HTTP 5xx.
            header = cls._status(response)
            if header and header.startswith(("45", "55")):
                code = header

        retryable = status == 429 or status >= 500
        retry_after = response.headers.get("Retry-After")

        normalized = NormalizedProviderError(
            provider=cls.PROVIDER,
            operation=operation,
            http_status=status,
            code=code,
            message=message or f"Seed Speech returned HTTP {status}.",
            request_id=log_id,
            retryable=retryable,
            ambiguous_completion=side_effect and status >= 500,
            retry_after_seconds=parse_retry_after(retry_after),
        )
        log_error(
            cls.ERROR_EVENT,
            operation=operation,
            http_status=status,
            code=normalized.code,
            retryable=retryable,
            log_id=log_id,
        )
        return ProviderError(normalized)


class SeedSpeechGateway(SpeechHttpGateway):
    """Authenticated HTTP client for Seed Speech API calls."""

    @staticmethod
    def _defaults(settings: Settings) -> tuple[str, str]:
        return settings.seed_speech_api_key, settings.seed_audio_base_url

    def _headers(self) -> dict[str, str]:
        return {
            "X-Api-Key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def post(
        self,
        path: str,
        json_body: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> httpx.Response:
        """POST to Seed Speech and return the raw response."""
        headers = self._headers()
        if request_id:
            headers["X-Api-Request-Id"] = request_id
        return await self._request("POST", path, json=json_body, headers=headers)

    @asynccontextmanager
    async def stream_tts(
        self, path: str, body: dict[str, Any], *, request_id: str
    ) -> AsyncIterator[httpx.Response]:
        """Open a TTS 3 JSONL response using its distinct correlation header."""
        client = await self._ensure_client()
        headers = self._headers()
        headers.update({"X-Request-Id": request_id, "Accept": "text/plain"})
        started = perf_counter()
        status = "exception"
        try:
            async with client.stream(
                "POST", f"{self._base_url}{path}", json=body, headers=headers
            ) as response:
                status = "error"
                yield response
                status = "success" if response.status_code == 200 else "error"
        finally:
            PROVIDER_REQUESTS.labels(
                provider=self.PROVIDER, operation="synthesize_speech", status=status
            ).inc()
            PROVIDER_DURATION.labels(provider=self.PROVIDER, operation="synthesize_speech").observe(
                perf_counter() - started
            )

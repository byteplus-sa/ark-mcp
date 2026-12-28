"""Seed Speech ASR HTTP gateway — submit + query for speech-to-text.

Seed Speech ASR uses ``X-Api-Key`` authentication (lowercase header),
distinct from ModelArk's ``Authorization: Bearer``. The gateway handles
submission, polling, error normalization and diagnostic ``X-Tt-Logid`` capture.

.. important::
   Standard file ASR uses the same ``X-Api-Request-Id`` and a fixed
   ``X-Api-Sequence: -1`` for submit and every query.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.providers.base import parse_retry_after
from ark_mcp.providers.seed_speech.client import SpeechHttpGateway

if TYPE_CHECKING:
    import httpx

    from ark_mcp.config.env import Settings


class SeedSpeechAsrHttpGateway(SpeechHttpGateway):
    """HTTP client for Seed Speech ASR submit + query."""

    ERROR_EVENT = "seed_speech_asr_error"

    @staticmethod
    def _defaults(settings: Settings) -> tuple[str, str]:
        return settings.seed_speech_api_key, settings.seed_speech_asr_base_url

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "X-Api-Resource-Id": "volc.seedasr.auc",
            "X-Api-Sequence": "-1",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def submit(
        self,
        *,
        audio_data: str | None = None,
        audio_url: str | None = None,
        audio_format: str = "wav",
        language: str = "en-US",
        enable_punc: bool | None = None,
        enable_itn: bool | None = None,
        request_id: str,
    ) -> str:
        """Submit audio for ASR. Returns the task ID (request ID)."""
        audio: dict[str, Any] = {
            "format": audio_format,
            "language": language,
        }
        if audio_format in {"wav", "raw"}:
            audio["codec"] = "raw"
            audio["rate"] = 16000
            audio["bits"] = 16
            audio["channel"] = 1
        if audio_data is not None:
            audio["data"] = audio_data
        if audio_url is not None:
            audio["url"] = audio_url

        body: dict[str, Any] = {
            "user": {"uid": "ark-mcp"},
            "audio": audio,
            "request": {
                "model_name": "bigmodel",
                "enable_itn": enable_itn is not False,
                "enable_punc": enable_punc is not False,
                "show_utterances": True,
                "vad_segment": False,
                "sensitive_words_filter": "",
            },
        }

        response = await self._request(
            "POST",
            "/api/v3/auc/bigmodel/submit",
            json=body,
            headers={**self._headers(), "X-Api-Request-Id": request_id},
        )
        if response.status_code >= 400:
            raise self.normalize_error(response, "submit")
        # Older responses omit the header. Processing and queued are valid
        # query states only. Submit has exactly one documented success code.
        status = self._status(response)
        if status is not None and status != self._SUCCESS_STATUS:
            raise self._status_error(response, code=status, operation="submit")
        return request_id

    _SUCCESS_STATUS = "20000000"
    _TIMEOUT_STATUSES = frozenset({"45000081", "55000000"})
    _NON_TERMINAL_STATUSES = frozenset({"20000001", "20000002"})

    async def query(self, *, task_id: str, sequence: int) -> dict[str, Any] | None:
        """Poll for the result. ``sequence`` counts local attempts, not audio packets."""
        response = await self._request(
            "POST",
            "/api/v3/auc/bigmodel/query",
            json={},
            headers={**self._headers(), "X-Api-Request-Id": task_id},
        )
        if response.status_code >= 400:
            raise self.normalize_error(response, "query", side_effect=False)
        api_status = self._status(response)
        if api_status is None:
            raise self._status_error(
                response,
                code="MISSING_STATUS",
                message="Seed Speech ASR query response is missing the x-api-status-code header.",
            )
        if api_status in self._NON_TERMINAL_STATUSES:
            return None
        if api_status == self._SUCCESS_STATUS:
            try:
                result = response.json()
            except (ValueError, RecursionError):
                result = None
            if not isinstance(result, dict) or not isinstance(result.get("result"), dict):
                raise self._status_error(
                    response, code="INVALID_RESPONSE", message="ASR returned no result object."
                )
            return result
        raise self._status_error(response, code=api_status)

    @classmethod
    def _status_error(
        cls,
        response: httpx.Response,
        *,
        code: str,
        operation: str = "query",
        message: str | None = None,
    ) -> ProviderError:
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=response.status_code,
                code=code,
                message=message or f"Seed Speech ASR {operation} failed with status code {code}.",
                request_id=cls.extract_request_id(response),
                # A query timeout or a busy service can hide a completed transcript.
                retryable=operation == "query"
                and (code in cls._TIMEOUT_STATUSES or code == "55000031"),
                retry_after_seconds=parse_retry_after(response.headers.get("Retry-After")),
                ambiguous_completion=operation == "submit"
                and (code in cls._TIMEOUT_STATUSES or code == "INVALID_STATUS"),
            )
        )

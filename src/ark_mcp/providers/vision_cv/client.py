"""Bearer or explicitly signed HTTP gateway for BytePlus Vision AI."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar

from ark_mcp.config.env import get_settings
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError, ProviderName
from ark_mcp.observability.logger import error as log_error
from ark_mcp.providers.base import (
    ApiKeyGateway,
    echoes_request_credentials,
    parse_retry_after,
    redact_media_uris,
    safe_response_field,
)
from ark_mcp.providers.byteplus_openapi.signing import OpenApiCredentials, sign_request
from ark_mcp.providers.vision_cv.schemas import (
    CONTENT_FILTER_CODE,
    INTERNAL_ERROR_CODES,
    THROTTLE_CODES,
    CvEnvelope,
)

if TYPE_CHECKING:
    import httpx

    from ark_mcp.config.env import Settings

SUBMIT_PATH = "/api/common/v3/submit_task_v2"
GET_PATH = "/api/common/v3/get_result_v2"
CANCEL_PATH = "/api/common/v3/cancel_task"
_ACTIONS = {
    SUBMIT_PATH: "CVSync2AsyncSubmitTask",
    GET_PATH: "CVSync2AsyncGetResult",
    CANCEL_PATH: "CVCancelTask",
}
_SIGNED_HOST = "cv.byteplusapi.com"
_REQUEST_ID = re.compile(r"[a-zA-Z0-9_.:-]{1,256}")
_ECHOED_BODY_MARKER = ", body:"
_MESSAGE_MAX_CHARS = 600
_NESTED_FAILURE = re.compile(r"failed with HTTP (\d{3})")
_NESTED_CODE = re.compile(r'"code"\s*:\s*"([^"]+)"')
_NESTED_DETAIL = re.compile(r'"message"\s*:\s*"(.+?)(?:\. Request id:|"\s*[,}])')


@dataclass(frozen=True, slots=True)
class NestedProviderError:
    """An inner API error that the provider wraps inside its own error message."""

    http_status: int
    code: str | None
    detail: str | None

    @property
    def is_rejection(self) -> bool:
        """True for an inner 4xx: the request itself was invalid, so retrying cannot help."""
        return 400 <= self.http_status < 500


def parse_nested_error(message: str) -> NestedProviderError | None:
    """Extract the inner API error the provider embeds in 50501-style messages.

    The provider reports processing failures as ``Internal RPC Error`` whose text embeds
    the inner ``... failed with HTTP 400: {"error": {"code": ..., "message": ...}}`` response
    with escaped quotes. Returns ``None`` when the message carries no such inner failure.
    """
    text = message.replace('\\"', '"')
    match = _NESTED_FAILURE.search(text)
    if match is None:
        return None
    tail = text[match.end() :]
    code = _NESTED_CODE.search(tail)
    detail = _NESTED_DETAIL.search(tail)
    return NestedProviderError(
        http_status=int(match.group(1)),
        code=code.group(1) if code else None,
        detail=detail.group(1) if detail else None,
    )


def clean_provider_message(message: str, fallback: str) -> str:
    """Redact URLs, drop any echoed upstream response body, and bound the length.

    An embedded inner API rejection is reduced to ``<code>: <detail>`` so the actionable reason
    survives the length bound instead of the surrounding gateway wrapper.
    """
    nested = parse_nested_error(message)
    if nested is not None and nested.is_rejection and nested.detail:
        message = f"{nested.code or 'Rejected'}: {nested.detail}"
    head = message.split(_ECHOED_BODY_MARKER, 1)[0]
    cleaned = redact_media_uris(head).strip() or fallback
    if len(cleaned) > _MESSAGE_MAX_CHARS:
        return f"{cleaned[: _MESSAGE_MAX_CHARS - 3].rstrip()}..."
    return cleaned


class VisionCvGateway(ApiKeyGateway):
    """Vision AI common v3 client with a separate, fixed-host OpenAPI route."""

    PROVIDER: ClassVar[ProviderName] = "byteplus-vision-cv"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        connect_timeout: float | None = None,
    ) -> None:
        settings = get_settings()
        # Check again for programmatic settings copies that bypass model validation.
        settings.validate_cv_credentials()
        self._credentials: OpenApiCredentials | None = None
        if settings.cv_access_key:
            if not settings.omnihuman_enabled or api_key:
                raise ValueError("Signed Vision AI requires OmniHuman enabled and no bearer key.")
            self._credentials = OpenApiCredentials(
                settings.cv_access_key, settings.cv_secret_key, settings.cv_session_token
            )
            base_url = f"https://{_SIGNED_HOST}"
        super().__init__(
            api_key=api_key, base_url=base_url, timeout=timeout, connect_timeout=connect_timeout
        )

    @staticmethod
    def _defaults(settings: Settings) -> tuple[str, str]:
        return settings.cv_api_key, settings.cv_base_url

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def post(self, path: str, json_body: dict[str, Any]) -> httpx.Response:
        """Send exactly one request using the configured authentication scheme."""
        if self._credentials is None:
            return await self._request("POST", path, json=json_body)
        query = {"Action": _ACTIONS[path], "Version": "2024-06-06"}
        payload = json.dumps(json_body, separators=(",", ":")).encode()
        headers = sign_request(
            credentials=self._credentials,
            method="POST",
            host=_SIGNED_HOST,
            query=query,
            payload=payload,
            region="ap-singapore-1",
            service="cv",
            now=datetime.now(UTC),
        )
        return await self._request("POST", "/", params=query, headers=headers, content=payload)

    def read_envelope(self, response: httpx.Response) -> CvEnvelope | None:
        """Keep echoed authentication headers out of errors, log IDs and task results."""
        return self._parse_envelope(response, credentials=self._credentials, api_key=self._api_key)

    @staticmethod
    def _parse_envelope(
        response: httpx.Response,
        *,
        credentials: OpenApiCredentials | None = None,
        api_key: str = "",
    ) -> CvEnvelope | None:
        secrets = (
            (credentials.access_key_id, credentials.secret_access_key, credentials.session_token)
            if credentials
            else (api_key,)
        )

        def unsafe(value: object) -> bool:
            return isinstance(value, str) and any(key and key in value for key in secrets)

        if unsafe(response.headers.get("x-tt-logid")):
            del response.headers["x-tt-logid"]
        try:
            envelope = CvEnvelope.model_validate_json(response.content)
        except ValueError:
            return None
        envelope.request_id = safe_response_field(response, envelope.request_id)
        if envelope.request_id and (
            unsafe(envelope.request_id) or not _REQUEST_ID.fullmatch(envelope.request_id)
        ):
            envelope.request_id = None
        data = envelope.data or {}
        task_id = data.get("task_id")
        if task_id and (unsafe(task_id) or not safe_response_field(response, task_id)):
            return None
        # A legitimate output link has its own signature. Never rewrite its bytes.
        url = data.get("video_url")
        if isinstance(url, str) and (unsafe(url) or echoes_request_credentials(response, url)):
            return None
        message = safe_response_field(response, envelope.message, message=True)
        if credentials or unsafe(envelope.message) or (envelope.message and not message):
            # A signing error can echo all signed headers. Preserve only the
            # inner status needed to distinguish rejection from transient failure.
            nested = _NESTED_FAILURE.search(envelope.message)
            envelope.message = (
                f"Vision AI {nested[0]}." if nested else f"Vision AI returned code {envelope.code}."
            )
        else:
            envelope.message = message or ""
        return envelope

    @staticmethod
    def extract_request_id(response: httpx.Response) -> str | None:
        """Extract the diagnostic ``x-tt-logid`` header."""
        value = safe_response_field(response, response.headers.get("x-tt-logid"))
        return value if value and _REQUEST_ID.fullmatch(value) else None

    @classmethod
    def normalize_error(cls, response: httpx.Response, operation: str) -> ProviderError:
        """Normalize a non-2xx response, preferring the body's envelope when present."""
        return cls.error_from_envelope(
            cls._parse_envelope(response),
            operation,
            http_status=response.status_code,
            fallback_request_id=cls.extract_request_id(response),
            mutation=False,
            retry_after=response.headers.get("Retry-After"),
        )

    @classmethod
    def error_from_envelope(
        cls,
        envelope: CvEnvelope | None,
        operation: str,
        *,
        http_status: int,
        fallback_request_id: str | None,
        mutation: bool,
        retry_after: str | None = None,
    ) -> ProviderError:
        """Classify a failed call; ``mutation`` marks operations that change provider state."""
        code = envelope.code if envelope is not None else None
        fallback = f"Vision AI returned HTTP {http_status} during '{operation}'."
        message = (
            clean_provider_message(envelope.message, fallback) if envelope is not None else fallback
        )
        request_id = (envelope.request_id if envelope is not None else None) or fallback_request_id

        nested = parse_nested_error(envelope.message) if envelope is not None else None
        rejected = nested is not None and nested.is_rejection
        throttled = http_status == 429 or code in THROTTLE_CODES
        server_failure = not rejected and (
            code in INTERNAL_ERROR_CODES or (http_status >= 500 and code != CONTENT_FILTER_CODE)
        )
        ambiguous = mutation and server_failure and not throttled
        retryable = throttled or (server_failure and not mutation)

        normalized = NormalizedProviderError(
            provider=cls.PROVIDER,
            operation=operation,
            http_status=http_status,
            code=str(code) if code is not None else f"HTTP_{http_status}",
            message=message,
            request_id=request_id,
            retryable=retryable,
            ambiguous_completion=ambiguous,
            retry_after_seconds=parse_retry_after(retry_after),
        )
        log_error(
            "vision_cv_error",
            operation=operation,
            http_status=http_status,
            code=normalized.code,
            retryable=retryable,
            ambiguous_completion=ambiguous,
            request_id=request_id,
        )
        return ProviderError(normalized)

    @classmethod
    def invalid_response(
        cls, operation: str, *, http_status: int, request_id: str | None, mutation: bool
    ) -> ProviderError:
        """Build the error for a success response that violates the expected shape."""
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=http_status,
                code="INVALID_RESPONSE",
                message="Vision AI returned a success response in an unexpected shape.",
                request_id=request_id,
                retryable=False,
                ambiguous_completion=mutation,
            )
        )

"""ModelArk OpenAPI gateway — AK/SK-signed control-plane calls.

Used by the private asset library (``CreateAssetGroup``, ``CreateAsset``,
``GetAsset``...). Unlike the data-plane :class:`ModelArkGateway` (Bearer API
key, OpenAI-style bodies), this host requires BytePlus OpenAPI V4 signatures
and wraps every response in ``{"ResponseMetadata": {...}, "Result": {...}}``.

Implements ``plans/PLAN_MODELARK_ASSET_LIBRARY.md`` (Phase 1). The gateway
never logs or returns the secret key, session token, or signed headers.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any, ClassVar, cast

import httpx

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError, ProviderName
from ark_mcp.observability.logger import error as log_error
from ark_mcp.providers.base import BaseHttpGateway, safe_response_field
from ark_mcp.providers.base import parse_retry_after as _parse_retry_after
from ark_mcp.providers.byteplus_openapi.signing import OpenApiCredentials, sign_request

SERVICE = "ark"
VERSION = "2024-01-01"

# Updates and deletes can acknowledge success with metadata alone.
_ACK_ACTIONS = frozenset({"UpdateAssetGroup", "UpdateAsset", "DeleteAsset", "DeleteAssetGroup"})
# Do not retry these actions blindly after an ambiguous response.
MUTATING_ACTIONS = _ACK_ACTIONS | {"CreateAssetGroup", "CreateAsset", "CreateVisualValidateSession"}

# Provider error codes that indicate throttling; retryable like HTTP 429.
_THROTTLE_CODES: frozenset[str] = frozenset(
    {"RequestLimitExceeded", "FlowLimitExceeded", "TooManyRequests", "Throttling"}
)


class _MinIntervalLimiter:
    """Process-wide spacing between calls (a simple QPM guard)."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    async def wait(self, per_minute: int) -> None:
        interval = 60.0 / per_minute
        async with self._lock:
            now = time.monotonic()
            delay = self._next_at - now
            self._next_at = max(now, self._next_at) + interval
        if delay > 0:
            await asyncio.sleep(delay)


CREATE_ASSET_LIMITER = _MinIntervalLimiter()


class ModelArkOpenApiGateway(BaseHttpGateway):
    """Signature-authenticated client for the ModelArk OpenAPI (service ``ark``)."""

    PROVIDER: ClassVar[ProviderName] = "modelark-openapi"

    def __init__(
        self,
        *,
        credentials: OpenApiCredentials | None = None,
        region: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        connect_timeout: float | None = None,
        settings: Settings | None = None,
    ) -> None:
        settings = settings or get_settings()
        self._credentials = credentials or OpenApiCredentials(
            access_key_id=settings.modelark_access_key,
            secret_access_key=settings.modelark_secret_key,
            session_token=settings.modelark_session_token,
        )
        self._region = region or settings.modelark_region
        self._base_url = (base_url or settings.modelark_openapi_base_url).rstrip("/")
        self._timeout = timeout or min(settings.request_timeout_ms / 1000, 60.0)
        self._connect_timeout = connect_timeout or settings.connect_timeout_ms / 1000
        self._client: httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        return {"Accept": "application/json"}

    @staticmethod
    def extract_request_id(response: httpx.Response) -> str | None:
        return safe_response_field(response, response.headers.get("X-Tt-Logid"))

    def _host(self) -> str:
        url = httpx.URL(self._base_url)
        host = url.host or "ark.ap-southeast-1.byteplusapi.com"
        if url.port and url.port != 443:
            host = f"{host}:{url.port}"
        return host

    async def call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST one signed ``Action`` and return its unwrapped ``Result`` object.

        Raises ``ProviderError`` for transport failures, HTTP errors, and
        ``ResponseMetadata.Error`` payloads (which the provider may also return
        with HTTP 200).
        """
        query = {"Action": action, "Version": VERSION}
        payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers = sign_request(
            credentials=self._credentials,
            method="POST",
            host=self._host(),
            query=query,
            payload=payload,
            region=self._region,
            service=SERVICE,
            now=datetime.now(UTC),
        )
        headers["Accept"] = "application/json"
        mutation = action in MUTATING_ACTIONS
        try:
            response = await self._request(
                "POST",
                "/",
                params=query,
                headers=headers,
                content=payload,
            )
        except httpx.TimeoutException:
            raise self.normalize_timeout(action, side_effect=mutation) from None
        except httpx.ConnectError as exc:
            raise self.normalize_connection_error(action, exc) from exc
        except httpx.TransportError as exc:
            if mutation:
                raise self.ambiguous_transport_error(action, exc) from exc
            raise self.normalize_transport_error(action, exc) from exc

        body_json: Any
        try:
            body_json = response.json()
        except (ValueError, RecursionError):
            body_json = None

        metadata = body_json.get("ResponseMetadata", {}) if isinstance(body_json, dict) else None
        # A redirect or a different action's throttling code cannot authorize a retry.
        mismatch = isinstance(metadata, dict) and metadata.get("Action", action) != action
        token = body.get("BytedToken")
        if not mismatch and (
            response.is_error or (response.is_success and _metadata_error(body_json) is not None)
        ):
            raise self.normalize_error(response, action, verification_token=token)

        if (
            response.is_success
            and not mismatch
            and isinstance(metadata, dict)
            and metadata.get("Error") is None
        ):
            result = body_json.get("Result")
            if isinstance(result, dict) and (
                action not in _ACK_ACTIONS or result.get("Error") is None
            ):
                return cast("dict[str, Any]", result)
            if (
                result is None
                and action in _ACK_ACTIONS
                and safe_response_field(response, metadata.get("RequestId"))
            ):
                return {}
        message = (
            "ModelArk OpenAPI returned a non-JSON success response."
            if response.is_success and body_json is None
            else "ModelArk OpenAPI returned an invalid response."
        )
        raise ProviderError(
            NormalizedProviderError(
                provider=self.PROVIDER,
                operation=action,
                http_status=response.status_code,
                code="INVALID_RESPONSE",
                message=message,
                request_id=None if token else self.extract_request_id(response),
                retryable=False,
                ambiguous_completion=mutation,
            )
        )

    @classmethod
    def normalize_error(
        cls, response: httpx.Response, operation: str, *, verification_token: str | None = None
    ) -> ProviderError:
        """Normalize an OpenAPI error (``ResponseMetadata.Error``) to ``ProviderError``."""
        status = response.status_code
        request_id = cls.extract_request_id(response)
        code: str | None = None
        fallback = f"ModelArk OpenAPI {operation} failed with HTTP {status}."
        message = fallback
        try:
            parsed: Any = response.json()
        except (ValueError, RecursionError):
            parsed = None
        error_obj = _metadata_error(parsed)
        if error_obj is not None:
            raw_code = error_obj.get("Code")
            code = safe_response_field(
                response, str(raw_code) if type(raw_code) is int else raw_code
            )
            message = (
                safe_response_field(response, error_obj.get("Message"), message=True) or message
            )
            request_id = (
                safe_response_field(response, parsed["ResponseMetadata"].get("RequestId"))
                or request_id
            )

        # The verification credential travels in the body, outside the signed headers.
        if verification_token:
            if verification_token in (request_id or ""):
                request_id = None
            if verification_token in (code or ""):
                code = None
            if verification_token in message:
                message = fallback

        if status in {401, 403} or (code or "").startswith(("InvalidAccessKey", "InvalidSecret")):
            permission = (
                "GetModerationResult permission and Advanced Creation Rights with whitelist activation."
                if operation == "GetModerationResult"
                else "ArkFullAccess on the project."
            )
            message = (
                f"{message} Check BYTEPLUS_MODELARK_ACCESS_KEY / _SECRET_KEY (and "
                "_SESSION_TOKEN for temporary AKTP... keys) and that the IAM user has "
                f"{permission}"
            )

        throttled = status == 429 or (code or "") in _THROTTLE_CODES
        mutation = operation in MUTATING_ACTIONS
        ambiguous = mutation and status >= 500 and not throttled
        retryable = throttled or (status >= 500 and not mutation)
        retry_after_seconds = _parse_retry_after(
            response.headers.get("Retry-After"), now=datetime.now(UTC)
        )

        normalized = NormalizedProviderError(
            provider=cls.PROVIDER,
            operation=operation,
            http_status=status,
            code=code,
            message=message,
            request_id=request_id,
            retryable=retryable,
            ambiguous_completion=ambiguous,
            retry_after_seconds=retry_after_seconds,
        )
        log_error(
            "modelark_openapi_error",
            operation=operation,
            http_status=status,
            code=code,
            retryable=retryable,
            request_id=request_id,
        )
        return ProviderError(normalized)


def _metadata_error(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, dict):
        return None
    metadata = body.get("ResponseMetadata")
    if not isinstance(metadata, dict):
        return None
    error = metadata.get("Error")
    if isinstance(error, dict) and any(
        (isinstance(value, str) and value.strip()) or type(value) is int
        for value in (error.get("Code"), error.get("Message"))
    ):
        return error
    return None

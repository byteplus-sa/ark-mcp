"""ModelArk HTTP gateway — shared client for Seedream (image) and Seedance (video).

Both products use the ModelArk data-plane host with ``Authorization: Bearer``
authentication. The gateway handles request/response, error normalization, and
request ID capture.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import httpx

from ark_mcp.domain.errors import NormalizedProviderError, ProviderError, ProviderName
from ark_mcp.observability.logger import error as log_error
from ark_mcp.providers.base import (
    ApiKeyGateway,
    parse_error_fields,
    parse_retry_after,
    safe_response_field,
)

if TYPE_CHECKING:
    from pydantic import BaseModel

    from ark_mcp.config.env import Settings


class ModelArkGateway(ApiKeyGateway):
    """Authenticated HTTP client for ModelArk API calls."""

    PROVIDER: ClassVar[ProviderName] = "modelark"

    @staticmethod
    def _defaults(settings: Settings) -> tuple[str, str]:
        return settings.modelark_api_key, settings.modelark_base_url

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def post(self, path: str, json_body: dict[str, Any]) -> httpx.Response:
        """POST to ModelArk and return the raw response."""
        return await self._request("POST", path, json=json_body)

    async def post_model[T: BaseModel](
        self,
        path: str,
        request: BaseModel,
        result: type[T],
        *,
        operation: str,
        side_effect: bool,
    ) -> tuple[httpx.Response, T]:
        """Submit a typed request without changing the operation's retry semantics."""
        # A completion has no persistent provider state but may already be billed.
        billable = side_effect or operation == "chat_completion"
        try:
            response = await self.post(path, request.model_dump(exclude_none=True))
        except httpx.TimeoutException:
            raise self.normalize_timeout(operation, side_effect=side_effect) from None
        except httpx.ConnectError as exc:
            raise self.normalize_connection_error(operation, exc) from exc
        except httpx.TransportError as exc:
            raise self.normalize_transport_error(operation, exc, side_effect=billable) from exc
        if response.status_code >= 400:
            raise self.normalize_error(response, operation)
        return response, self.parse_success(response, operation, result, side_effect=billable)

    @classmethod
    def parse_success[T: BaseModel](
        cls,
        response: httpx.Response,
        operation: str,
        result: type[T],
        *,
        side_effect: bool = False,
    ) -> T:
        """Normalize invalid JSON and invalid DTOs without exposing payload values."""
        try:
            body = response.json()
            if isinstance(body, dict) and body.get("error") and side_effect:
                raise cls.invalid_response(response, operation, side_effect=True)
            return result.model_validate(body)
        except (ValueError, RecursionError):
            raise cls.invalid_response(response, operation, side_effect=side_effect) from None

    @classmethod
    def invalid_response(
        cls, response: httpx.Response, operation: str, *, side_effect: bool = False
    ) -> ProviderError:
        return ProviderError(
            NormalizedProviderError(
                provider=cls.PROVIDER,
                operation=operation,
                http_status=response.status_code,
                code="INVALID_RESPONSE",
                message="ModelArk returned an invalid success response.",
                request_id=cls.extract_request_id(response),
                retryable=False,
                ambiguous_completion=side_effect,
            )
        )

    async def post_multipart(self, path: str, fields: dict[str, str]) -> httpx.Response:
        """POST ``multipart/form-data`` text fields (the Files API rejects other encodings)."""
        headers = {key: value for key, value in self._headers().items() if key != "Content-Type"}
        return await self._request(
            "POST",
            path,
            headers=headers,
            files={name: (None, value) for name, value in fields.items()},
        )

    async def get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET from ModelArk and return the raw response."""
        return await self._request("GET", path, params=params)

    async def delete(self, path: str) -> httpx.Response:
        """DELETE on ModelArk and return the raw response."""
        return await self._request("DELETE", path)

    @staticmethod
    def extract_request_id(response: httpx.Response) -> str | None:
        """Extract the ModelArk request ID from response headers."""
        return safe_response_field(response, response.headers.get("X-Request-Id"))

    @classmethod
    def normalize_error(cls, response: httpx.Response, operation: str) -> ProviderError:
        """Normalize an error HTTP response into a ``ProviderError``."""
        request_id = cls.extract_request_id(response)
        status = response.status_code

        code, message = parse_error_fields(response, nested=True)
        retryable = status == 429 or status >= 500
        mutation = operation in {
            "generate_image",
            "generate_audio",
            "create_task",
            "delete_task",
            "chat_completion",
            "upload_file",
        }
        if response.is_success and not code:
            return cls.invalid_response(response, operation, side_effect=mutation)
        retry_after = response.headers.get("Retry-After")
        normalized = NormalizedProviderError(
            provider=cls.PROVIDER,
            operation=operation,
            http_status=status,
            code=code,
            message=message or f"ModelArk returned HTTP {status}.",
            request_id=request_id,
            retryable=retryable,
            ambiguous_completion=mutation and status >= 500,
            retry_after_seconds=parse_retry_after(retry_after),
        )
        log_error(
            "modelark_error",
            operation=operation,
            http_status=status,
            code=normalized.code,
            retryable=retryable,
            request_id=request_id,
        )
        return ProviderError(normalized)

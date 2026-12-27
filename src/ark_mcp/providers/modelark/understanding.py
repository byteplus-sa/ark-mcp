"""Seed understanding adapter — multimodal understanding through ModelArk.

Translates domain input models to provider DTOs, calls the ModelArk Chat
Completions API, and maps provider responses to domain output models.
Forces ``stream: false`` for MVP — SSE streaming is deferred per the plan.
"""

from __future__ import annotations

from typing import Any

from ark_mcp.config.env import get_settings
from ark_mcp.observability.logger import debug as log_debug
from ark_mcp.providers.modelark.client import ModelArkGateway
from ark_mcp.providers.modelark.schemas import (
    ChatCompletionProviderRequest,
    ChatCompletionProviderResponse,
    ChatContentPart,
    ChatMessage,
    ChatThinkingConfig,
    ChatUsage,
    data_uri_prefix,
)


class SeedUnderstandingService:
    """Service layer for Seed 2.1 multimodal understanding."""

    def __init__(self, gateway: ModelArkGateway | None = None) -> None:
        if gateway is None:
            timeout_ms = get_settings().seed_understanding_timeout_ms
            gateway = ModelArkGateway(timeout=timeout_ms / 1000 if timeout_ms else None)
        self._gateway = gateway

    async def generate(
        self,
        request: ChatCompletionProviderRequest,
    ) -> tuple[ChatCompletionProviderResponse, str | None]:
        """Call the ModelArk Chat Completions API.

        Returns the parsed provider response and the ModelArk request ID.
        Raises ``ProviderError`` on non-2xx responses or timeouts.
        """
        log_debug("chat_completion", model=request.model, stream=request.stream)
        response, parsed = await self._gateway.post_model(
            "/chat/completions",
            request,
            ChatCompletionProviderResponse,
            operation="chat_completion",
            side_effect=False,
        )
        request_id = ModelArkGateway.extract_request_id(response)
        log_debug(
            "chat_completion_complete",
            model=request.model,
            status_code=response.status_code,
            request_id=request_id,
            completion_id=parsed.id,
        )
        return parsed, request_id

    @staticmethod
    def build_request(
        *,
        model: str,
        prompt: str,
        image_parts: list[dict[str, Any]] | None = None,
        video_parts: list[dict[str, Any]] | None = None,
        audio_parts: list[dict[str, Any]] | None = None,
        system: str | None = None,
        thinking: bool = True,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        top_p: float | None = None,
        repetition_penalty: float | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ChatCompletionProviderRequest:
        """Build a provider request from domain-level parameters.

        - Translates image/video URL/Base64 inputs into Chat API content parts.
        - Translates audio inputs into ``input_audio`` parts: URLs as
          ``{"url": ...}``; Base64 as raw ``{"data": ..., "format": ...}``, where
          each Base64 part must carry a ``format`` key (e.g. ``wav``, ``mp3``);
          Files API audio as ``{"file_id": ...}``. A Files API *video* (audio
          part kind ``video_file_id``) becomes ``video_url: {"file_id": ...}``.
        - Forces ``stream: false`` for MVP.
        - ``thinking=True`` (the default) always sends ``thinking.type='enabled'``
          and ``reasoning_effort``; ``thinking=False`` sends neither (used only for
          models whose capabilities report no thinking support).
        - ``response_format`` is passed through verbatim (json_object/json_schema).
        - Video Base64 is rejected (the chat endpoint does not support it).
        """
        content_parts: list[ChatContentPart] = []

        for part in image_parts or ():
            url = data_uri_prefix(part) + part["data"] if part["kind"] == "base64" else part["url"]
            content_parts.append(ChatContentPart(type="image_url", image_url={"url": url}))

        for part in video_parts or ():
            if part["kind"] == "base64":
                raise ValueError(
                    "Video Base64 is not supported by the chat endpoint; "
                    "upload via media_upload and pass a URL."
                )
            content_parts.append(ChatContentPart(type="video_url", video_url={"url": part["url"]}))

        for part in audio_parts or ():
            kind = part["kind"]
            if kind == "video_file_id":
                # input_audio rejects video containers, even for soundtracks.
                content_parts.append(
                    ChatContentPart(type="video_url", video_url={"file_id": part["file_id"]})
                )
                continue
            if kind == "base64":
                audio = {"data": part["data"], "format": part["format"]}
            elif kind in ("url", "file_id"):
                audio = {kind: part[kind]}
            else:
                raise ValueError("Unsupported audio input kind.")
            content_parts.append(ChatContentPart(type="input_audio", input_audio=audio))

        content_parts.append(ChatContentPart(type="text", text=prompt))

        messages: list[ChatMessage] = []
        if system:
            messages.append(ChatMessage(role="system", content=system))
        messages.append(ChatMessage(role="user", content=content_parts))

        return ChatCompletionProviderRequest(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            repetition_penalty=repetition_penalty,
            reasoning_effort=reasoning_effort if thinking else None,
            thinking=ChatThinkingConfig(type="enabled") if thinking else None,
            response_format=response_format,
            stream=False,
        )

    @staticmethod
    def extract_usage(response: ChatCompletionProviderResponse) -> ChatUsage:
        """Extract usage info from the provider response."""
        if response.usage is not None:
            return response.usage
        return ChatUsage()

    @staticmethod
    def extract_completion_id(response: ChatCompletionProviderResponse) -> str | None:
        """Extract the provider completion ID for tracing."""
        return response.id

    async def close(self) -> None:
        await self._gateway.close()

"""Seedance adapter — asynchronous video generation task management.

Translates domain input models to provider DTOs and creates Seedance tasks.
Retrieval, listing and deletion use
``generation_tasks.GenerationTaskService``.
"""

from __future__ import annotations

from typing import Any

from ark_mcp.observability.logger import debug as log_debug
from ark_mcp.providers.modelark.client import ModelArkGateway
from ark_mcp.providers.modelark.schemas import (
    SeedanceContentItem,
    SeedanceCreateProviderRequest,
    SeedanceCreateProviderResponse,
    data_uri_prefix,
)


class SeedanceService:
    """Service layer for Seedance video generation tasks."""

    def __init__(self, gateway: ModelArkGateway | None = None) -> None:
        self._gateway = gateway or ModelArkGateway()

    async def create_task(self, request: SeedanceCreateProviderRequest) -> tuple[str, str | None]:
        """Call ``POST /contents/generations/tasks``.

        Returns ``(task_id, request_id)``.
        Raises ``NormalizedProviderError`` on failure.
        """
        log_debug("seedance_create_task", model=request.model)
        response, parsed = await self._gateway.post_model(
            "/contents/generations/tasks",
            request,
            SeedanceCreateProviderResponse,
            operation="create_task",
            side_effect=True,
        )
        request_id = ModelArkGateway.extract_request_id(response)
        log_debug(
            "seedance_create_task_complete",
            task_id=parsed.id,
            status_code=response.status_code,
            request_id=request_id,
        )
        return parsed.id, request_id

    @staticmethod
    def build_content(
        *,
        prompt: str | None = None,
        images: list[dict[str, Any]] | None = None,
        videos: list[dict[str, Any]] | None = None,
        audios: list[dict[str, Any]] | None = None,
    ) -> list[SeedanceContentItem]:
        """Build the provider ``content[]`` array from domain-level parameters."""
        content: list[SeedanceContentItem] = []

        if prompt:
            content.append(SeedanceContentItem(type="text", text=prompt))

        for kind, items, default_role in (
            ("image_url", images, None),
            ("video_url", videos, "reference_video"),
            ("audio_url", audios, "reference_audio"),
        ):
            for item in items or ():
                url = item.get("url", "")
                if item.get("kind") == "base64" and item.get("data"):
                    url = data_uri_prefix(item, audio=kind == "audio_url") + item["data"]
                content.append(
                    SeedanceContentItem.model_validate(
                        {"type": kind, "role": item.get("role", default_role), kind: {"url": url}}
                    )
                )

        return content

    @staticmethod
    def build_draft_content(draft_task_id: str) -> list[SeedanceContentItem]:
        """Build the ``content[]`` array that renders a final video from a Draft task.

        The provider reuses the Draft task's prompt and media, so the content
        holds only the ``draft_task`` reference.
        """
        return [SeedanceContentItem(type="draft_task", draft_task={"id": draft_task_id})]

    @staticmethod
    def build_request(
        *,
        model: str,
        content: list[SeedanceContentItem],
        resolution: str | None = None,
        ratio: str | None = None,
        duration: int | None = None,
        generate_audio: bool | None = None,
        watermark: bool | None = None,
        return_last_frame: bool | None = None,
        execution_expires_after: int | None = None,
        priority: int | None = None,
        safety_identifier: str | None = None,
        omni_reference_task_type: str | None = None,
        draft: bool | None = None,
        output_format: str | None = None,
    ) -> SeedanceCreateProviderRequest:
        """Build a provider request from domain-level parameters."""
        return SeedanceCreateProviderRequest(
            model=model,
            content=content,
            resolution=resolution,
            ratio=ratio,
            duration=duration,
            generate_audio=generate_audio,
            watermark=watermark,
            return_last_frame=return_last_frame,
            execution_expires_after=execution_expires_after,
            priority=priority,
            safety_identifier=safety_identifier,
            omni_reference_task_type=omni_reference_task_type,
            draft=draft,
            output_format=output_format,
        )

    async def close(self) -> None:
        await self._gateway.close()

"""Shared Seedance tool components.

Input types (``SeedanceImageInput``, ``SeedanceVideoInput``,
``SeedanceAudioInput``), task-type constraints, request building, billed
submission, parallel variations, and Draft task loading for
``seedance_create_task``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from pydantic import BaseModel, Field, GetJsonSchemaHandler, model_validator
from pydantic_core import CoreSchema

from ark_mcp.config.env import SEEDANCE_DRAFT_MAX_AGE_DAYS, get_settings
from ark_mcp.config.model_capabilities import VideoCapabilities
from ark_mcp.domain.artifacts import MediaType
from ark_mcp.domain.errors import ProviderError
from ark_mcp.domain.media import (
    ASSET_REFERENCE_URL_DESCRIPTION,
    MediaSource,
    validate_reference_url,
)
from ark_mcp.domain.models import VariationResult, VariationSummary
from ark_mcp.observability.logger import info as log_info
from ark_mcp.providers.modelark.generation_tasks import GenerationTaskService
from ark_mcp.providers.modelark.schemas import (
    GenerationTaskResponse,
    SeedanceCreateProviderRequest,
)
from ark_mcp.providers.modelark.schemas import parse_provider_time as parse_created_at
from ark_mcp.providers.modelark.seedance import SeedanceService
from ark_mcp.providers.retry import call_with_retry
from ark_mcp.runtime import (
    VideoCharge,
    billed_provider_slot,
    claim_task,
    get_principal,
    get_runtime,
)
from ark_mcp.tools._asset_shared import collect_asset_ids
from ark_mcp.tools._errors import provider_error_result
from ark_mcp.tools._parallel import (
    VariationProgress,
    run_provider_variations,
    variation_batch_deadline,
)
from ark_mcp.tools._seedance_cost import SeedanceQuote
from ark_mcp.tools._task_execution import context_log

_IMAGE_INPUT_EXAMPLE = (
    'Expected each image reference to be a URL string ("https://..." or '
    '"asset://<asset_id>"), {"url": "https://..."}, or {"kind": "url", '
    '"url": "https://...", "role": "reference_image"}.'
)
_AUDIO_INPUT_EXAMPLE = (
    'Expected each audio reference to be a URL string ("https://..." or '
    '"asset://<asset_id>"), {"url": "https://..."}, or {"kind": "url", "url": "https://..."}.'
)


class _ReferenceForms:
    """Advertise the shorthand accepted by the before validators to strict MCP clients."""

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        schema = handler(core_schema)
        if handler.mode != "validation":
            return schema
        link = {"type": "string", "minLength": 1}
        if schema.get("required") == ["kind"]:
            # Ajv strictRequired needs each branch to declare its required key.
            # The parent still validates explicit kinds and all common fields.
            del schema["required"]
            schema["anyOf"] = [
                {
                    "properties": {"kind": {"description": "URL or Base64 input."}},
                    "required": ["kind"],
                },
                {
                    "properties": {
                        "url": {**link, "description": "HTTPS or asset:// media reference."},
                        "data": {"enum": [None, ""], "description": "Omit for URL shorthand."},
                    },
                    "required": ["url"],
                },
            ]
        return {"anyOf": [schema, link]}


class SeedanceImageInput(_ReferenceForms, MediaSource):
    """Image input with an optional role for Seedance."""

    MEDIA_CATEGORY: ClassVar[MediaType] = MediaType.IMAGE
    ALLOW_ASSET_URI: ClassVar[bool] = True

    url: str | None = Field(default=None, description=ASSET_REFERENCE_URL_DESCRIPTION)
    role: Literal["first_frame", "last_frame", "reference_image"] | None = Field(
        None,
        description="Defaults to reference_image for URL shorthand, provider default with kind.",
    )

    @model_validator(mode="before")
    @classmethod
    def coerce_image_reference(cls, data: object) -> object:
        """Accept a plain URL string or ``{"url": ...}`` shorthand.

        A bare string is coerced to ``kind="url"`` with the default
        ``reference_image`` role. A dict with a URL but no explicit ``kind``
        is normalized the same way. Unrecognized dicts raise a tailored error
        that shows the expected shape without echoing the caller's input.
        """
        if isinstance(data, str):
            return {"kind": "url", "url": data, "role": "reference_image"}
        if isinstance(data, dict) and "kind" not in data and "url" in data:
            return {"kind": "url", **data, "role": data.get("role", "reference_image")}
        if isinstance(data, dict) and "kind" not in data:
            raise ValueError(_IMAGE_INPUT_EXAMPLE)
        return data


class SeedanceVideoInput(_ReferenceForms, BaseModel):
    """Video reference input for Seedance."""

    kind: Literal["url"] = Field(
        "url",
        description="Video references require a URL.",
    )
    url: str = Field(
        ...,
        description="HTTPS video URL or asset://<asset_id> for an Active private video.",
    )
    role: Literal["reference_video"] = Field(
        "reference_video",
        description="Use as reference video.",
    )

    @model_validator(mode="before")
    @classmethod
    def coerce_video_reference(cls, data: object) -> object:
        """Accept a plain URL string for a video reference."""
        if isinstance(data, str):
            return {"url": data}
        return data

    @model_validator(mode="after")
    def validate_video_url(self) -> SeedanceVideoInput:
        validate_reference_url(
            self.url, allow_asset=True, log_event="seedance_video_invalid_source_url"
        )
        return self


class SeedanceAudioInput(_ReferenceForms, MediaSource):
    """Audio reference input for Seedance."""

    MEDIA_CATEGORY: ClassVar[MediaType] = MediaType.AUDIO
    ALLOW_ASSET_URI: ClassVar[bool] = True

    url: str | None = Field(default=None, description=ASSET_REFERENCE_URL_DESCRIPTION)
    role: Literal["reference_audio"] = Field(
        "reference_audio",
        description="Use as reference audio.",
    )

    @model_validator(mode="before")
    @classmethod
    def coerce_audio_reference(cls, data: object) -> object:
        """Accept a plain URL string or ``{"url": ...}`` shorthand."""
        if isinstance(data, str):
            return {"kind": "url", "url": data, "role": "reference_audio"}
        if isinstance(data, dict) and "kind" not in data and "url" in data:
            return {"kind": "url", **data}
        if isinstance(data, dict) and "kind" not in data:
            raise ValueError(_AUDIO_INPUT_EXAMPLE)
        return data


OmniReferenceTaskType = Literal["auto", "reference", "edit", "extend"]

OMNI_REFERENCE_TASK_TYPE_DESCRIPTION = (
    "2.5/2.6 infer the type by default. Match the prompt to avoid TaskTypeMismatch. "
    "Edit and extend require a video and adaptive ratio. For edit, omit duration or use -1."
)

_ADAPTIVE_RATIO = "adaptive"
_FRAME_ROLES = frozenset({"first_frame", "last_frame"})


def task_type_constraint_violations(
    *,
    task_type: OmniReferenceTaskType | None,
    ratio: str | None,
    duration: int | None,
    has_videos: bool,
    has_audios: bool,
    image_roles: list[str | None],
) -> list[str]:
    """Validate frame inputs and omni-reference constraints before submitting a task."""
    violations: list[str] = []
    ratio_is_fixed = ratio is not None and ratio != _ADAPTIVE_RATIO
    if task_type in ("edit", "extend"):
        if not has_videos:
            violations.append(
                f"omni_reference_task_type '{task_type}' requires at least one reference video."
            )
        if ratio_is_fixed:
            violations.append(
                f"omni_reference_task_type '{task_type}' requires ratio omitted or "
                f"'{_ADAPTIVE_RATIO}'; got '{ratio}'."
            )
    if task_type == "edit" and duration not in (None, -1):
        violations.append(
            "omni_reference_task_type 'edit' requires duration omitted or -1 (the output "
            f"follows the source video); got {duration}."
        )
    if not any(role in _FRAME_ROLES for role in image_roles):
        return violations

    if (
        image_roles.count("first_frame") != 1
        or image_roles.count("last_frame") > 1
        or any(role not in _FRAME_ROLES for role in image_roles)
    ):
        violations.append(
            "Frame inputs require exactly one first_frame and optionally one last_frame "
            "with no other images."
        )
    if has_videos or has_audios or task_type not in (None, "auto"):
        violations.append(
            "Frame inputs cannot be combined with reference videos, reference audio or an "
            "explicit omni_reference_task_type other than 'auto'."
        )
    if ratio_is_fixed and task_type not in ("edit", "extend"):
        violations.append(
            "First-frame and first/last-frame requests require ratio omitted or "
            f"'{_ADAPTIVE_RATIO}' (the output follows the first frame); got '{ratio}'."
        )
    return violations


DRAFT_RESOLUTION: Literal["480p"] = "480p"
DRAFT_REUSED_FIELDS = (
    "prompt",
    "images",
    "videos",
    "audios",
    "duration",
    "ratio",
    "generate_audio",
    "omni_reference_task_type",
)
DRAFT_EXTENDED_WINDOW_START = datetime(2026, 10, 28, 2, tzinfo=UTC)
DRAFT_TASK_MAX_AGE = timedelta(days=SEEDANCE_DRAFT_MAX_AGE_DAYS)
DRAFT_LEGACY_TASK_MAX_AGE = timedelta(days=7)
RECOMMENDED_POLL_AFTER_MS = 5000


@dataclass(frozen=True, slots=True)
class MediaPayloads:
    """Provider-ready media references for one create request."""

    images: list[dict[str, Any]] | None
    videos: list[dict[str, Any]] | None
    audios: list[dict[str, Any]] | None

    @property
    def asset_ids(self) -> list[str]:
        return collect_asset_ids(self.images, self.videos, self.audios)


def media_payloads(request: Any) -> MediaPayloads:
    """Dump a create request's media references into provider-ready dicts."""
    return MediaPayloads(
        images=[image.model_dump() for image in request.images] if request.images else None,
        videos=[video.model_dump() for video in request.videos] if request.videos else None,
        audios=[audio.model_dump() for audio in request.audios] if request.audios else None,
    )


def build_seedance_request(
    request: Any,
    caps: VideoCapabilities,
    media: MediaPayloads,
    *,
    prompt: str | None,
) -> SeedanceCreateProviderRequest:
    """Build the provider request body for one Seedance task."""
    if request.draft_task_id:
        content = SeedanceService.build_draft_content(request.draft_task_id)
    else:
        content = SeedanceService.build_content(
            prompt=prompt, images=media.images, videos=media.videos, audios=media.audios
        )
    return SeedanceService.build_request(
        model=caps.model_id,
        content=content,
        resolution=request.resolution,
        ratio=request.ratio,
        duration=request.duration,
        generate_audio=request.generate_audio,
        watermark=request.watermark,
        return_last_frame=request.return_last_frame,
        execution_expires_after=request.execution_expires_after,
        priority=request.priority,
        safety_identifier=request.safety_identifier,
        omni_reference_task_type=request.omni_reference_task_type,
        draft=request.draft,
        output_format=request.output_format,
    )


async def submit_seedance_request(
    ctx: Context,
    service: SeedanceService,
    quote: SeedanceQuote,
    request: SeedanceCreateProviderRequest,
) -> tuple[str, str | None]:
    """Submit one billed Seedance task and record its owner; raises ``ProviderError``."""
    charge = None
    if quote.rate_per_million is not None:
        charge = VideoCharge(
            model_id=quote.model_id,
            rate_per_million=quote.rate_per_million,
            has_video=quote.has_video,
            resolution=quote.resolution,
        )
    async with billed_provider_slot(
        ctx,
        provider="modelark",
        product="video",
        estimated_cost_usd=quote.amount_usd,
        video_charge=charge,
    ):
        task_id, request_id = await call_with_retry(lambda: service.create_task(request))
        if charge is not None:
            charge.task_id = task_id
    # Preserve billing for accepted submissions even if a reused ID conflicts.
    await claim_task(ctx, "modelark", task_id)
    return task_id, request_id


async def execute_seedance_create(
    request: Any,
    ctx: Context,
    caps: VideoCapabilities,
    media: MediaPayloads,
    quote: SeedanceQuote,
    *,
    prompt: str | None,
) -> tuple[str, str | None] | ToolResult:
    """Create one Seedance task; returns ``(task_id, request_id)`` or a provider error result."""
    await ctx.report_progress(progress=50, total=100)
    provider_request = build_seedance_request(request, caps, media, prompt=prompt)
    service = SeedanceService()
    try:
        task_id, request_id = await submit_seedance_request(ctx, service, quote, provider_request)
    except ProviderError as exc:
        await context_log(ctx, "error", f"Seedance task creation failed: {exc.message}")
        return provider_error_result(exc)
    finally:
        await service.close()
    await ctx.report_progress(progress=100, total=100)
    log_info("seedance_task_created", task_id=task_id, model=caps.model_id, request_id=request_id)
    return task_id, request_id


async def run_seedance_variations(
    request: Any,
    ctx: Context,
    caps: VideoCapabilities,
    media: MediaPayloads,
    quote: SeedanceQuote,
    prompts: list[str | None],
) -> VariationSummary:
    """Submit one Seedance task per prompt in parallel, capturing failures per variation."""
    settings = get_settings()
    # Only the text changes. Build large inline media URIs once per batch.
    template = build_seedance_request(request, caps, media, prompt=None)
    service = SeedanceService()

    async def create_one(index: int, progress: VariationProgress) -> VariationResult:
        content = SeedanceService.build_content(prompt=prompts[index]) + template.content
        provider_request = template.model_copy(update={"content": content})
        progress.phase = "generating"
        task_id, request_id = await submit_seedance_request(ctx, service, quote, provider_request)
        return VariationResult(index=index, task_id=task_id, request_id=request_id)

    return await run_provider_variations(
        len(prompts),
        create_one,
        product="seedance",
        model_id=caps.model_id,
        close=service.close,
        batch_deadline=variation_batch_deadline(len(prompts), settings, persists=False),
    )


async def load_draft_task(draft_task_id: str, ctx: Context) -> GenerationTaskResponse | ToolResult:
    """Fetch a Draft task and check it can be rendered as a final video.

    Enforces task ownership, then rejects tasks that have not succeeded, were
    not created in Draft mode, or are past the provider's Draft window: 14 days
    for tasks created at or after 2026-10-28 10:00 UTC+8, seven days before.
    """
    await get_runtime(ctx).ownership_store.require_owner(
        "modelark", draft_task_id, get_principal(ctx)
    )
    service = GenerationTaskService()
    try:
        task, _ = await call_with_retry(lambda: service.get_task(draft_task_id))
    except ProviderError as exc:
        await context_log(ctx, "error", f"Failed to retrieve Draft task: {exc.message}")
        return provider_error_result(exc)
    finally:
        await service.close()

    if task.draft is False:
        raise ValueError(
            f"Task '{draft_task_id}' was not created in Draft mode. Create a Draft "
            "with draft=true first."
        )
    if task.status != "succeeded":
        raise ValueError(
            f"Draft task '{draft_task_id}' is {task.status or 'not ready'}; only a "
            "succeeded Draft task can be rendered as a final video. Poll it with "
            "gen_task_get until it succeeds."
        )
    created_at = parse_created_at(task.created_at)
    if created_at is not None:
        max_age = (
            DRAFT_TASK_MAX_AGE
            if created_at >= DRAFT_EXTENDED_WINDOW_START
            else DRAFT_LEGACY_TASK_MAX_AGE
        )
        if datetime.now(UTC) - created_at > max_age:
            raise ValueError(
                f"Draft task '{draft_task_id}' was created more than {max_age.days} days ago "
                "and can no longer be rendered as a final video. Create a new Draft task."
            )
    return task

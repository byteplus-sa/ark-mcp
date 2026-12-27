"""``seedance_create_task`` tool — create Seedance video tasks for any configured model.

One tool covers the Seedance 2.0, 2.5 and 2.6 families, including Flash.
Regular 2.5 and 2.6 support 4K. Only regular 2.5 supports Draft mode.
The schema advertises the widest limits;
the model's own limits are checked at runtime from the capability registry
and every violation is reported at once.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from pydantic import BaseModel, Field, JsonValue, model_validator

from ark_mcp.config.env import get_settings
from ark_mcp.config.model_capabilities import VideoCapabilities, get_capability_registry
from ark_mcp.domain.models import VariationError
from ark_mcp.observability.logger import info as log_info
from ark_mcp.runtime import get_principal, get_runtime
from ark_mcp.tools._asset_shared import preflight_seedance_assets
from ark_mcp.tools._capability_checks import check_video_request, raise_on_violations
from ark_mcp.tools._catalog import tool_annotations
from ark_mcp.tools._redaction import preview_references
from ark_mcp.tools._seedance_cost import quote_seedance
from ark_mcp.tools._seedance_shared import (
    DRAFT_RESOLUTION,
    DRAFT_REUSED_FIELDS,
    OMNI_REFERENCE_TASK_TYPE_DESCRIPTION,
    RECOMMENDED_POLL_AFTER_MS,
    MediaPayloads,
    OmniReferenceTaskType,
    SeedanceAudioInput,
    SeedanceImageInput,
    SeedanceVideoInput,
    build_seedance_request,
    execute_seedance_create,
    load_draft_task,
    media_payloads,
    run_seedance_variations,
    task_type_constraint_violations,
)
from ark_mcp.tools._task_execution import context_log

SeedanceRatio = Literal["16:9", "4:3", "1:1", "3:4", "9:16", "21:9", "adaptive"]
MAX_VARIATIONS = 5

__all__ = [
    "SeedanceAudioInput",
    "SeedanceCreatePreview",
    "SeedanceCreateTaskInput",
    "SeedanceCreateTaskOutput",
    "SeedanceImageInput",
    "SeedanceTaskRef",
    "SeedanceVideoInput",
    "seedance_create_task",
]


class SeedanceCreateTaskInput(BaseModel):
    """Input model for ``seedance_create_task``."""

    prompt: str | None = Field(
        None,
        min_length=1,
        max_length=32000,
        description=(
            "Video prompt (1-32,000 characters). Optional with media or variation_prompts. "
            "Omit for Draft finals."
        ),
    )
    images: list[SeedanceImageInput] | None = Field(
        None,
        max_length=30,
        description=(
            "2.5/2.6 allow 30 images, Flash 10. URL or asset://<id> strings imply reference_image. "
            "For frames use one first_frame with optional last_frame, no other media, auto mode."
        ),
    )
    videos: list[SeedanceVideoInput] | None = Field(
        None,
        max_length=10,
        description="Up to 10 videos on 2.5/2.6 or 5 on Flash. URL, asset://<id> or URL object.",
    )
    audios: list[SeedanceAudioInput] | None = Field(
        None,
        max_length=10,
        description=(
            "Up to 10 clips on 2.5/2.6 or 5 on Flash. Only 2.0 also needs an image or video."
        ),
    )
    model: str | None = Field(
        None,
        description="Exact video model ID. Omit for the configured default or the Draft's model.",
    )
    resolution: Literal["480p", "720p", "1080p", "4k"] | None = Field(
        None,
        description=(
            "2.5 supports all sizes, 2.5 Flash 480p/720p. 2.6 supports 720p/1080p/4k, "
            "2.6 Flash 480p/720p/1080p. Both default to 720p. "
            "2.5 Drafts use 480p and render at 1080p (default) or 4k."
        ),
    )
    ratio: SeedanceRatio | None = Field(
        None,
        description="For frame, edit or extend requests, omit or use the default 'adaptive'.",
    )
    duration: int | None = Field(
        None,
        ge=-1,
        le=30,
        description="4-15s on 2.0, 4-30s on 2.5/2.6, or -1 for auto. For edit, omit or use -1.",
    )
    omni_reference_task_type: OmniReferenceTaskType | None = Field(
        None, description=OMNI_REFERENCE_TASK_TYPE_DESCRIPTION
    )
    output_format: Literal["mp4", "mov"] | None = Field(
        None,
        description=(
            "2.5/2.6 container. Some players lack MOV support (H.264 4:4:4 with PCM audio)."
        ),
    )
    generate_audio: bool | None = Field(None, description="Generate an audio track.")
    watermark: bool | None = Field(False, description="Apply the AIGC watermark.")
    return_last_frame: bool | None = Field(None, description="Return the last frame as an image.")
    execution_expires_after: int | None = Field(
        None,
        ge=3600,
        le=259200,
        description="Seconds before an unfinished task expires (3600-259200).",
    )
    priority: int | None = Field(
        None,
        ge=0,
        le=9,
        description="Task priority (0-9).",
    )
    safety_identifier: str | None = Field(
        None,
        max_length=64,
        description="Content-safety tracking identifier (max 64 characters).",
    )
    draft: bool | None = Field(
        None,
        description="Create a 480p preview on regular 2.5 only. Omit draft_task_id.",
    )
    draft_task_id: str | None = Field(
        None,
        min_length=1,
        description=(
            "Render a succeeded Draft within 14 days (7 before 2026-10-28 10:00 UTC+8). "
            "Set variations=1. Omit draft, prompt, media, duration, ratio, generate_audio "
            "and omni_reference_task_type."
        ),
    )
    variations: int = Field(
        1,
        ge=1,
        le=MAX_VARIATIONS,
        description="1-5 parallel tasks with separate charges and errors.",
    )
    variation_prompts: list[Annotated[str, Field(min_length=1, max_length=32000)]] | None = Field(
        None,
        description="One prompt per variation, overriding prompt; exactly `variations` entries.",
    )
    dry_run: bool = Field(
        False,
        description=(
            "Preview requests and cost without submission or billing. Draft and asset checks "
            "may read provider records."
        ),
    )

    @model_validator(mode="after")
    def validate_duration_floor(self) -> SeedanceCreateTaskInput:
        """Seedance accepts -1 (auto) or at least 4 seconds."""
        if self.duration is not None and self.duration != -1 and self.duration < 4:
            raise ValueError(
                f"duration must be -1 (auto) or at least 4 seconds; got {self.duration}."
            )
        return self

    @model_validator(mode="after")
    def validate_draft_mode(self) -> SeedanceCreateTaskInput:
        """Enforce the provider's Draft mode parameter rules before spending quota."""
        if self.draft_task_id is not None:
            if self.draft is not None:
                raise ValueError(
                    "draft must be omitted with draft_task_id (they are mutually exclusive). "
                    "Use draft=true to create a Draft preview, then draft_task_id (without "
                    "draft) to render the final video."
                )
            reused = [
                name
                for name in DRAFT_REUSED_FIELDS
                if getattr(self, name) is not None and getattr(self, name) != []
            ]
            if reused:
                raise ValueError(
                    f"{', '.join(reused)} must be omitted with draft_task_id: the provider "
                    "reuses the Draft task's values and rejects them even when they match."
                )
            if self.variations != 1 or self.variation_prompts:
                raise ValueError(
                    "draft_task_id renders exactly one final video; omit variations and "
                    "variation_prompts."
                )
        elif self.draft:
            if self.resolution is None:
                self.resolution = DRAFT_RESOLUTION
            elif self.resolution != DRAFT_RESOLUTION:
                raise ValueError(
                    f"Draft tasks only support resolution '{DRAFT_RESOLUTION}'; got "
                    f"'{self.resolution}'. Omit resolution or set it to '{DRAFT_RESOLUTION}'."
                )
        return self

    @model_validator(mode="after")
    def validate_inputs_present(self) -> SeedanceCreateTaskInput:
        """Require something to generate from, and consistent variation prompts."""
        if self.variation_prompts is not None and len(self.variation_prompts) != self.variations:
            raise ValueError(
                f"variation_prompts must have exactly {self.variations} entries "
                f"(one per variation); got {len(self.variation_prompts)}."
            )
        if self.draft_task_id is not None:
            return self
        has_media = bool(self.images or self.videos or self.audios)
        if not (self.prompt or self.variation_prompts or has_media):
            raise ValueError(
                "At least one of prompt, variation_prompts, images, videos, or audios is required."
            )
        if self.variations > 1 and not (self.prompt or self.variation_prompts):
            raise ValueError("Either prompt or variation_prompts is required with variations > 1.")
        return self

    @model_validator(mode="after")
    def validate_task_type_constraints(self) -> SeedanceCreateTaskInput:
        """Reject task-type combinations the provider fails with TaskTypeConstraint."""
        violations = task_type_constraint_violations(
            task_type=self.omni_reference_task_type,
            ratio=self.ratio,
            duration=self.duration,
            has_videos=bool(self.videos),
            has_audios=bool(self.audios),
            image_roles=[image.role for image in self.images or []],
        )
        if violations:
            raise ValueError(" ".join(violations))
        return self


class SeedanceTaskRef(BaseModel):
    """One submitted Seedance task (or a failed submission)."""

    index: int = Field(..., description="0-based variation index (0 for a single request).")
    task_id: str | None = Field(
        None,
        description=(
            "Provider task ID; poll it with gen_task_get. For draft=true, pass it as "
            "draft_task_id once the Draft has succeeded. Null when submission failed."
        ),
    )
    request_id: str | None = Field(
        None, description="Provider request ID for this submission, when returned."
    )
    error: VariationError | None = Field(
        None, description="Why this submission failed; null when it was accepted."
    )


class SeedanceCreatePreview(BaseModel):
    """What a dry run would have submitted."""

    requests: list[dict[str, JsonValue]] = Field(
        ...,
        description=(
            "Provider request bodies that would be sent, one per variation. HTTPS media URLs "
            "are reduced to scheme and host, inline Base64 data to its size, and asset:// "
            "references are kept."
        ),
    )
    estimated_cost_usd: float = Field(
        ...,
        description=(
            "Planning estimate in USD for all variations. Uses the model, resolution, fixed "
            "ratio and duration when known. Fixed overrides take priority. Video references, "
            "adaptive dimensions and unknown rates can trigger a flat fallback that understates cost."
        ),
    )


class SeedanceCreateTaskOutput(BaseModel):
    """Output model for ``seedance_create_task``."""

    model: str = Field(..., description="Resolved model ID.")
    family: str = Field(..., description="Resolved model family.")
    dry_run: bool = Field(False, description="True when nothing was submitted; see preview.")
    tasks: list[SeedanceTaskRef] = Field(
        default_factory=list,
        description="One entry per requested variation, in order; empty for a dry run.",
    )
    submitted: int = Field(0, description="Number of tasks the provider accepted.")
    failed: int = Field(0, description="Number of submissions that failed.")
    recommended_poll_after_ms: int | None = Field(
        None,
        description="Suggested delay in milliseconds before the first gen_task_get poll; null for a dry run.",
    )
    preview: SeedanceCreatePreview | None = Field(
        None, description="Request bodies and cost estimate; set only for a dry run."
    )


TOOL_ANNOTATIONS = tool_annotations()


async def seedance_create_task(
    input: SeedanceCreateTaskInput, ctx: Context
) -> SeedanceCreateTaskOutput | ToolResult:
    """Create Seedance video tasks, variations, or a free dry-run preview.

    Check limits with ark_list_models(kind='video'). Submit via ark_job_submit,
    then poll task IDs with gen_task_get. Resubmission starts new billed tasks.
    A successful poll can settle the reservation once at the saved token rate.
    """
    settings = get_settings()
    if not settings.has_modelark:
        raise ValueError(
            "BYTEPLUS_MODELARK_API_KEY is not configured. Set it in .env to enable Seedance tools."
        )
    await context_log(ctx, "info", "Creating Seedance video generation task")
    await ctx.report_progress(progress=10, total=100)

    draft_task = None
    draft_has_video = None
    if input.draft_task_id is not None:
        loaded = await load_draft_task(input.draft_task_id, ctx)
        if isinstance(loaded, ToolResult):
            return loaded
        draft_task = loaded
        if input.model is not None and input.model != draft_task.model:
            raise ValueError(
                f"Model '{input.model}' does not match the Draft task's model "
                f"'{draft_task.model}'. Omit model to reuse the Draft task's model."
            )
        draft_has_video = await get_runtime(ctx).budget_ledger.video_input_flag(
            get_principal(ctx), task_id=input.draft_task_id, model_id=draft_task.model
        )
        input = input.model_copy(update={"model": draft_task.model})

    caps = get_capability_registry().resolve_video_model(input.model)
    input = _apply_draft_final_resolution(input, caps)
    raise_on_violations(
        check_video_request(input, caps),
        model_id=caps.model_id,
        family=caps.family.value,
        kind="video",
    )
    media = media_payloads(input)
    await preflight_seedance_assets(ctx, media.asset_ids)
    prompts: list[str | None] = (
        list(input.variation_prompts)
        if input.variation_prompts
        else [input.prompt] * input.variations
    )

    quote = quote_seedance(input, caps, draft_task=draft_task, draft_has_video=draft_has_video)
    total = quote.total(len(prompts))
    if input.dry_run:
        return _preview(input, caps, media, prompts, total)
    log_info(
        "cost_estimate",
        product="video",
        variations=len(prompts),
        estimated_cost_usd=total,
        price_source=quote.price_source,
    )
    if input.variations == 1:
        result = await execute_seedance_create(input, ctx, caps, media, quote, prompt=prompts[0])
        if isinstance(result, ToolResult):
            return result
        task_id, request_id = result
        log_info("seedance_create_task_complete", task_id=task_id, model=caps.model_id)
        tasks = [SeedanceTaskRef(index=0, task_id=task_id, request_id=request_id)]
        submitted = 1
    else:
        summary = await run_seedance_variations(input, ctx, caps, media, quote, prompts)
        await ctx.report_progress(progress=100, total=100)
        tasks = [
            SeedanceTaskRef(
                index=r.index, task_id=r.task_id, request_id=r.request_id, error=r.error
            )
            for r in summary.variations
        ]
        submitted = summary.succeeded
    return SeedanceCreateTaskOutput(
        model=caps.model_id,
        family=caps.family.value,
        tasks=tasks,
        submitted=submitted,
        failed=len(tasks) - submitted,
        recommended_poll_after_ms=RECOMMENDED_POLL_AFTER_MS,
    )


def _apply_draft_final_resolution(
    input: SeedanceCreateTaskInput, caps: VideoCapabilities
) -> SeedanceCreateTaskInput:
    if input.draft_task_id is None or caps.draft_final_resolution is None:
        return input
    default_resolution = caps.draft_final_resolution
    if input.resolution is None:
        return input.model_copy(update={"resolution": default_resolution})
    if input.resolution not in caps.draft_final_resolutions:
        allowed = ", ".join(caps.draft_final_resolutions)
        raise ValueError(
            f"Resolution '{input.resolution}' is not supported for a final video rendered "
            f"from a Draft task on '{caps.model_id}'. Choose {allowed} "
            f"or omit resolution for {default_resolution}."
        )
    return input


def _preview(
    input: SeedanceCreateTaskInput,
    caps: VideoCapabilities,
    media: MediaPayloads,
    prompts: list[str | None],
    cost: float,
) -> SeedanceCreateTaskOutput:
    preview_media = MediaPayloads(
        images=preview_references(media.images),
        videos=preview_references(media.videos),
        audios=preview_references(media.audios, audio=True),
    )
    requests = [
        build_seedance_request(input, caps, preview_media, prompt=prompt).model_dump(
            exclude_none=True
        )
        for prompt in prompts
    ]
    return SeedanceCreateTaskOutput(
        model=caps.model_id,
        family=caps.family.value,
        dry_run=True,
        preview=SeedanceCreatePreview(requests=requests, estimated_cost_usd=cost),
    )

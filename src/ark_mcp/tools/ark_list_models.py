"""``ark_list_models`` tool: discover configured models, their limits, and enabled services."""

from __future__ import annotations

from typing import Literal

from fastmcp import Context
from pydantic import BaseModel, Field

from ark_mcp.config.env import Settings
from ark_mcp.config.model_capabilities import (
    SEED_AUDIO_1_0_MAX_VARIATIONS,
    SEED_AUDIO_1_0_MODEL,
    SEED_AUDIO_1_5_FORMATS,
    SEED_AUDIO_1_5_MAX_REFERENCE_AUDIOS,
    SEED_AUDIO_1_5_MAX_REFERENCE_IMAGES,
    SEED_AUDIO_1_5_MAX_REFERENCE_VIDEOS,
    SEED_AUDIO_1_5_MODEL,
    ImageCapabilities,
    UnderstandingCapabilities,
    VideoCapabilities,
)
from ark_mcp.domain.pricing import ModelPricing, PricingStatus
from ark_mcp.domain.tts import TTS_MAX_CHARACTERS, TTS_MODEL
from ark_mcp.providers.modelark.pricing import get_price_book, live_pricing_enabled
from ark_mcp.runtime import get_runtime
from ark_mcp.tools._catalog import tool_annotations
from ark_mcp.tools.seed_audio_understand import MAX_AUDIO_INPUTS

ModelKind = Literal["video", "image", "audio", "understanding"]
UnderstandingModality = Literal["image", "video", "audio"]

VIDEO_TOOL = "seedance_create_task"
IMAGE_TOOL = "seedream_generate_image"
UNDERSTANDING_TOOL = "seed_understand"
AUDIO_UNDERSTANDING_TOOL = "seed_audio_understand"
AUDIO_GENERATION_TOOL = "seed_audio_generate"


class ArkListModelsInput(BaseModel):
    """Input model for ``ark_list_models``."""

    kind: ModelKind | None = Field(
        None,
        description="Filter to video, image, audio (generation and TTS), or understanding. Omit to list every configured kind.",
    )


class VideoModelLimits(BaseModel):
    """Per-model limits for a Seedance video model."""

    availability_note: str | None = Field(
        None,
        description="Provider availability caveat, if any. Null does not confirm account access.",
    )
    resolutions: list[str] = Field(..., description="Accepted resolution values.")
    duration_seconds: tuple[int, int] = Field(
        ...,
        description="Inclusive duration range in seconds; -1 (auto) is always accepted as well.",
    )
    ratios: list[str] = Field(..., description="Accepted ratio values.")
    max_reference_images: int = Field(..., description="Maximum reference images per request.")
    max_reference_videos: int = Field(..., description="Maximum reference videos per request.")
    max_reference_audios: int = Field(..., description="Maximum reference audio clips per request.")
    supports_draft: bool = Field(
        ..., description="Whether draft=true and draft_task_id are accepted."
    )
    draft_final_resolution: str | None = Field(
        None,
        description="Default Draft final resolution when omitted, or null without Draft support.",
    )
    draft_final_resolutions: list[str] = Field(
        ...,
        description="Accepted resolutions for a Draft final render, empty without Draft support.",
    )
    supports_audio_only_input: bool = Field(
        ..., description="Whether audio may be the only media input."
    )
    task_types: list[str] = Field(
        ...,
        description="Accepted omni_reference_task_type values; empty when the field is unsupported.",
    )
    output_formats: list[str] = Field(
        ..., description="Accepted output_format values; empty when the field is unsupported."
    )


class ImageModelLimits(BaseModel):
    """Per-model limits for a Seedream image model."""

    max_reference_images: int = Field(..., description="Maximum reference images.")
    output_formats: list[str] = Field(..., description="Accepted output formats.")
    supports_batch: bool = Field(..., description="Accepts max_images > 1.")
    supported_sizes: list[str] | None = Field(
        None, description="Named size tiers (5.5 default: 2K); null for provider validation."
    )
    custom_size_pixels_range: tuple[int, int] | None = Field(
        None, description="Inclusive custom WIDTHxHEIGHT pixel-count bounds; null if unspecified."
    )
    custom_size_aspect_ratio_range: tuple[float, float] | None = Field(
        None, description="Inclusive custom width/height ratio bounds; null if unspecified."
    )
    background_modes: list[str] = Field(
        ..., description="Accepted backgrounds; 5.5 defaults to auto, older models to opaque."
    )
    prompt_optimization_modes: list[str] = Field(
        ..., description="Accepted explicit prompt_optimization modes."
    )
    supports_safety_identifier: bool = Field(
        ..., description="Accepts a hashed end-user safety_identifier."
    )
    supports_transparent_background: bool = Field(
        ..., description="Accepts background='transparent'."
    )
    supports_transparent_generation: bool = Field(
        ...,
        description="Transparent PNGs from text-only prompts or references without alpha (5.5).",
    )
    supports_prompt_optimization: bool = Field(
        ..., description="Accepts explicit prompt_optimization."
    )


class UnderstandingModelLimits(BaseModel):
    """Per-model limits for a multimodal understanding model."""

    modalities: list[UnderstandingModality] = Field(
        ..., description="Input media modalities accepted by the named tool for this model."
    )
    max_media_parts: int = Field(..., description="Maximum media inputs per request.")
    supports_thinking: bool = Field(..., description="Whether deep thinking is available.")
    reasoning_efforts: list[str] = Field(..., description="Accepted reasoning_effort values.")
    response_formats: list[str] = Field(..., description="Accepted response_format types.")


class TtsModelLimits(BaseModel):
    """Seed TTS limits; format combinations are validated by the create tool."""

    max_text_characters: int = Field(..., description="Maximum text characters per request.")
    max_ssml_characters: int = Field(..., description="Local safety limit for SSML characters.")
    output_formats: list[str] = Field(..., description="Available audio encodings.")
    requires_voice_id: bool = Field(
        True, description="An authorized, compatible voice ID is required."
    )


class AudioModelLimits(BaseModel):
    """Seed Audio generation modes and reference limits."""

    operations: list[Literal["generation", "separation", "dubbing"]] = Field(
        ..., description="Available operations inferred from the supplied inputs."
    )
    output_formats: list[str] = Field(..., description="Accepted audio encodings.")
    max_reference_audios: int = Field(..., description="Maximum audio references per request.")
    max_reference_images: int = Field(..., description="Maximum image references per request.")
    max_reference_videos: int = Field(..., description="Maximum video references per request.")
    max_variations: int = Field(..., description="Maximum independent generations per request.")


class ModelInfo(BaseModel):
    """One configured model binding."""

    model_id: str = Field(
        ..., description="Configured model ID; pass as `model` when the tool supports selection."
    )
    family: str = Field(..., description="Logical model family.")
    kind: ModelKind = Field(..., description="Model kind.")
    is_default: bool = Field(
        ...,
        description=(
            "Whether this model is used when `model` is omitted. For understanding models, "
            "the default for requests with audio and the default for requests without audio "
            "are both marked."
        ),
    )
    tool: str = Field(
        ..., description="Tool serving this model; understanding limits describe this route."
    )
    video: VideoModelLimits | None = Field(None, description="Limits for video models.")
    image: ImageModelLimits | None = Field(None, description="Limits for image models.")
    understanding: UnderstandingModelLimits | None = Field(
        None, description="Limits for understanding models."
    )
    tts: TtsModelLimits | None = Field(None, description="Limits for speech synthesis models.")
    audio: AudioModelLimits | None = Field(None, description="Limits for audio generation models.")
    pricing: ModelPricing | None = Field(
        None, description="Fresh account catalog prices, or null if not cached for this model."
    )


class ServiceStatus(BaseModel):
    """Whether one optional service is available."""

    service: str = Field(..., description="Service name.")
    enabled: bool = Field(..., description="Whether the service's tools or models are available.")
    reason: str | None = Field(
        None,
        description="Why the service is disabled, naming the env var or flag to set; never a secret value.",
    )


class ArkListModelsOutput(BaseModel):
    """Output model for ``ark_list_models``."""

    models: list[ModelInfo] = Field(..., description="Configured models matching the filter.")
    services: list[ServiceStatus] = Field(..., description="Enablement of each optional service.")
    pricing_status: PricingStatus = Field(
        "unavailable", description="live if a fresh catalog snapshot exists; otherwise unavailable."
    )
    pricing_note: str | None = Field(
        None, description="Why cached prices are unavailable, without credential values."
    )


TOOL_ANNOTATIONS = tool_annotations(read_only=True, idempotent=True, open_world=False)


async def ark_list_models(input: ArkListModelsInput, ctx: Context) -> ArkListModelsOutput:
    """List configured models, limits, and cached account prices. Makes no provider calls.

    Call before generation or understanding tools: their `model` argument accepts only the
    exact `model_id` values listed, and the server validates requests against these limits.
    Discovery describes server configuration. Verify provider access separately.
    `services` shows which optional services are enabled and the setting that enables a
    disabled one.
    """
    settings = get_runtime(ctx).settings
    models = describe_models(settings, kind=input.kind)
    book = get_price_book()
    if live_pricing_enabled(settings) and book.is_fresh():
        return ArkListModelsOutput(
            models=[
                model.model_copy(update={"pricing": book.lookup(model.model_id)})
                for model in models
            ],
            services=describe_services(settings),
            pricing_status="live",
        )
    if not settings.has_modelark_openapi:
        note = "Live pricing needs BytePlus AK/SK credentials."
    elif not live_pricing_enabled(settings):
        note = "Live pricing is disabled (BYTEPLUS_MODELARK_PRICING_REFRESH_SECONDS=0)."
    else:
        note = "No fresh catalog snapshot; the background refresher will retry."
    return ArkListModelsOutput(
        models=models, services=describe_services(settings), pricing_note=note
    )


def describe_models(settings: Settings, *, kind: ModelKind | None = None) -> list[ModelInfo]:
    """Build descriptions only for the requested, enabled model kinds."""
    models: list[ModelInfo] = []
    if kind in (None, "audio"):
        models.extend(_audio_models(settings))
    if not settings.has_modelark or kind == "audio":
        return models
    image_caps, video_caps, understanding_caps = settings.capabilities.configured_models()
    if kind in (None, "video"):
        models.extend(_video_info(caps, settings) for caps in video_caps.values())
    if kind in (None, "image"):
        models.extend(_image_info(caps, settings) for caps in image_caps.values())
    if kind in (None, "understanding"):
        models.extend(_understanding_info(caps, settings) for caps in understanding_caps.values())
    return models


def _audio_models(settings: Settings) -> list[ModelInfo]:
    models: list[ModelInfo] = []
    if settings.has_seed_audio:
        models.extend(
            (
                ModelInfo(
                    model_id=SEED_AUDIO_1_0_MODEL,
                    family="seed_audio_1_0",
                    kind="audio",
                    is_default=True,
                    tool=AUDIO_GENERATION_TOOL,
                    audio=AudioModelLimits(
                        operations=["generation"],
                        output_formats=["wav", "mp3", "pcm", "ogg"],
                        max_reference_audios=3,
                        max_reference_images=1,
                        max_reference_videos=0,
                        max_variations=SEED_AUDIO_1_0_MAX_VARIATIONS,
                    ),
                ),
                ModelInfo(
                    model_id=TTS_MODEL,
                    family="seed_tts_3",
                    kind="audio",
                    is_default=True,
                    tool="seed_tts_generate",
                    tts=TtsModelLimits(
                        max_text_characters=TTS_MAX_CHARACTERS,
                        max_ssml_characters=TTS_MAX_CHARACTERS,
                        output_formats=["mp3", "pcm", "ogg_opus"],
                    ),
                ),
            )
        )
    if not settings.has_modelark:
        return models
    models.append(
        ModelInfo(
            model_id=SEED_AUDIO_1_5_MODEL,
            family="seed_audio_1_5",
            kind="audio",
            is_default=False,
            tool=AUDIO_GENERATION_TOOL,
            audio=AudioModelLimits(
                operations=["generation", "separation", "dubbing"],
                output_formats=list(SEED_AUDIO_1_5_FORMATS),
                max_reference_audios=SEED_AUDIO_1_5_MAX_REFERENCE_AUDIOS,
                max_reference_images=SEED_AUDIO_1_5_MAX_REFERENCE_IMAGES,
                max_reference_videos=SEED_AUDIO_1_5_MAX_REFERENCE_VIDEOS,
                max_variations=1,
            ),
        )
    )
    return models


def _video_info(caps: VideoCapabilities, settings: Settings) -> ModelInfo:
    return ModelInfo(
        model_id=caps.model_id,
        family=caps.family.value,
        kind="video",
        is_default=caps.model_id == settings.seedance_default_model,
        tool=VIDEO_TOOL,
        video=VideoModelLimits(
            availability_note=caps.availability_note,
            resolutions=list(caps.supported_resolutions),
            duration_seconds=caps.duration_range,
            ratios=list(caps.supported_ratios),
            max_reference_images=caps.max_reference_images,
            max_reference_videos=caps.max_reference_videos,
            max_reference_audios=caps.max_reference_audios,
            supports_draft=caps.supports_draft,
            draft_final_resolution=caps.draft_final_resolution,
            draft_final_resolutions=list(caps.draft_final_resolutions),
            supports_audio_only_input=caps.supports_audio_only_input,
            task_types=list(caps.supported_task_types),
            output_formats=list(caps.supported_output_formats),
        ),
    )


def _image_info(caps: ImageCapabilities, settings: Settings) -> ModelInfo:
    return ModelInfo(
        model_id=caps.model_id,
        family=caps.family.value,
        kind="image",
        is_default=caps.model_id == settings.seedream_default_model,
        tool=IMAGE_TOOL,
        image=ImageModelLimits(
            max_reference_images=caps.max_references,
            output_formats=list(caps.supported_output_formats),
            supports_batch=caps.supports_batch,
            supported_sizes=list(caps.supported_sizes) if caps.supported_sizes else None,
            custom_size_pixels_range=caps.custom_size_pixels_range,
            custom_size_aspect_ratio_range=caps.custom_size_aspect_ratio_range,
            background_modes=list(caps.background_modes),
            prompt_optimization_modes=(
                list(caps.prompt_optimization_modes) if caps.supports_prompt_optimization else []
            ),
            supports_safety_identifier=caps.supports_safety_identifier,
            supports_transparent_background=caps.supports_transparent_background,
            supports_transparent_generation=caps.supports_transparent_generation,
            supports_prompt_optimization=caps.supports_prompt_optimization,
        ),
    )


def _understanding_info(caps: UnderstandingCapabilities, settings: Settings) -> ModelInfo:
    is_audio_model = caps.model_id == settings.seed_audio_understanding_model
    modalities: list[UnderstandingModality] = []
    if is_audio_model:
        modalities.append("audio")
    else:
        if caps.supports_image:
            modalities.append("image")
        if caps.supports_video:
            modalities.append("video")
    defaults = {settings.seed_understanding_default_model, settings.seed_audio_understanding_model}
    return ModelInfo(
        model_id=caps.model_id,
        family=caps.family.value,
        kind="understanding",
        is_default=caps.model_id in defaults,
        tool=AUDIO_UNDERSTANDING_TOOL if is_audio_model else UNDERSTANDING_TOOL,
        understanding=UnderstandingModelLimits(
            modalities=modalities,
            max_media_parts=MAX_AUDIO_INPUTS if is_audio_model else caps.max_media_parts,
            supports_thinking=caps.supports_thinking,
            reasoning_efforts=list(caps.reasoning_efforts),
            response_formats=list(caps.response_formats),
        ),
    )


def describe_services(settings: Settings) -> list[ServiceStatus]:
    """Report each optional service and the setting that enables it."""
    storage_vars = (
        "S3_ACCESS_KEY, S3_SECRET_KEY and S3_BUCKET"
        if settings.object_storage_backend == "s3"
        else "TOS_ACCESS_KEY, TOS_SECRET_KEY and TOS_BUCKET"
    )
    services = (
        ("modelark", settings.has_modelark, "Set BYTEPLUS_MODELARK_API_KEY."),
        (
            "seed_audio",
            settings.has_seed_audio_generation,
            "Set BYTEPLUS_SEED_SPEECH_API_KEY for 1.0 or BYTEPLUS_MODELARK_API_KEY for 1.5.",
        ),
        ("seed_tts", settings.has_seed_audio, "Set BYTEPLUS_SEED_SPEECH_API_KEY."),
        ("speech_to_text", settings.has_stt, "Set BYTEPLUS_SEED_SPEECH_API_KEY."),
        (
            "omnihuman",
            settings.has_omnihuman,
            "Set BYTEPLUS_OMNIHUMAN_ENABLED=true and either BYTEPLUS_CV_API_KEY or both "
            "BYTEPLUS_CV_ACCESS_KEY and BYTEPLUS_CV_SECRET_KEY.",
        ),
        ("object_storage", settings.has_object_storage, f"Set {storage_vars}."),
        (
            "asset_library",
            settings.has_modelark_openapi,
            "Set BYTEPLUS_MODELARK_ACCESS_KEY and BYTEPLUS_MODELARK_SECRET_KEY.",
        ),
        (
            "asset_delete",
            settings.has_modelark_openapi and settings.modelark_assets_allow_delete,
            "Set BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE=true with the asset library configured.",
        ),
        (
            "moderation",
            settings.has_modelark_moderation,
            "Set BYTEPLUS_MODELARK_MODERATION_ENABLED=true with BYTEPLUS_MODELARK_ACCESS_KEY "
            "and BYTEPLUS_MODELARK_SECRET_KEY. Requires Advanced Creation Rights and whitelist "
            "activation; configuration does not verify entitlement or shared HTTP access.",
        ),
    )
    return [
        ServiceStatus(service=name, enabled=enabled, reason=None if enabled else reason)
        for name, enabled, reason in services
    ]

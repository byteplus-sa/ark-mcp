"""Model capability registry.

Maps logical model families to operator-configured model IDs and supported
parameters. The server validates combinations before spending quota and can
be updated without rewriting tool handlers.

Model IDs are configuration, not hard-coded truth — the official pages use
inconsistent 5.0 Lite aliases, and API keys / model activation / endpoint IDs
are region-scoped. The operator binds the account-authorized model ID for
each logical family via environment variables.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from difflib import get_close_matches
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

from ark_mcp.config.env import (
    SeedanceFamily,
    SeedreamFamily,
    SeedUnderstandingFamily,
    get_settings,
)


class ModelFamily(StrEnum):
    """Logical product family for capability lookup."""

    SEEDREAM_5_5 = "seedream_5_5"
    SEEDREAM_PRO = "seedream_pro"
    SEEDREAM_LITE = "seedream_lite"
    SEEDREAM_4X = "seedream_4x"
    SEEDANCE_2 = "seedance_2"
    SEEDANCE_2_FAST = "seedance_2_fast"
    SEEDANCE_2_MINI = "seedance_2_mini"
    SEEDANCE_2_5 = "seedance_2_5"
    SEEDANCE_2_5_FLASH = "seedance_2_5_flash"
    SEEDANCE_2_6 = "seedance_2_6"
    SEEDANCE_2_6_FLASH = "seedance_2_6_flash"
    SEED_2_1_PRO = "seed_2_1_pro"
    SEED_2_1_TURBO = "seed_2_1_turbo"
    SEED_AUDIO_UNDERSTANDING = "seed_audio_understanding"


SEEDREAM_5_5_2K_MAX_PIXELS = 4_624_220
SEEDREAM_5_5_MAX_OUTPUT_PIXELS = 8_294_400
SEEDANCE_RATIOS: tuple[str, ...] = ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9", "adaptive")
SEEDANCE_OMNI_TASK_TYPES: tuple[str, ...] = ("auto", "reference", "edit", "extend")
SEED_AUDIO_1_0_MODEL: Final = "seed-audio-1.0"
SEED_AUDIO_1_0_MAX_VARIATIONS = 5
SEED_AUDIO_1_5_MODEL: Final = "dola-seed-audio-1-5-261128"
SEED_AUDIO_1_5_FORMATS = ("wav", "mp3", "pcm", "ogg_opus")
SEED_AUDIO_1_5_MAX_REFERENCE_AUDIOS = 6
SEED_AUDIO_1_5_MAX_REFERENCE_IMAGES = 1
SEED_AUDIO_1_5_MAX_REFERENCE_VIDEOS = 1
UNDERSTANDING_CONTEXT_WINDOW_TOKENS = 256_000


def image_size_dimensions(size: str | None) -> tuple[int, int] | None:
    """Parse explicit positive WIDTHxHEIGHT dimensions."""
    match = re.fullmatch(r"([1-9][0-9]{0,6})x([1-9][0-9]{0,6})", size or "")
    return (int(match[1]), int(match[2])) if match is not None else None


@dataclass(frozen=True)
class ImageCapabilities:
    """Capabilities for image generation models (Seedream)."""

    family: ModelFamily
    model_id: str
    max_references: int
    supports_batch: bool
    supports_streaming: bool
    supported_output_formats: tuple[str, ...]
    supported_sizes: tuple[str, ...] | None = None
    custom_size_pixels_range: tuple[int, int] | None = None
    custom_size_aspect_ratio_range: tuple[float, float] | None = None
    supports_watermark: bool = True
    supports_prompt_optimization: bool = True
    prompt_optimization_modes: tuple[str, ...] = ("standard", "fast")
    default_prompt_optimization_mode: str | None = None
    supports_transparent_background: bool = False
    supports_transparent_generation: bool = False
    supports_auto_background: bool = False
    supports_safety_identifier: bool = False
    default_output_format: str | None = None

    def image_size_violations(self, size: str | None) -> list[str]:
        """Check named tiers and optional custom dimensions against this model's limits."""
        if size is None or self.supported_sizes is None or size in self.supported_sizes:
            return []
        dimensions = image_size_dimensions(size)
        if self.custom_size_pixels_range is None or dimensions is None:
            suffix = " or positive WIDTHxHEIGHT dimensions" if self.custom_size_pixels_range else ""
            return [f"size must be one of {list(self.supported_sizes)}{suffix}"]
        width, height = dimensions
        minimum, maximum = self.custom_size_pixels_range
        violations = []
        if not minimum <= width * height <= maximum:
            violations.append(f"size pixel count must be within [{minimum}, {maximum}]")
        if self.custom_size_aspect_ratio_range is not None:
            low, high = self.custom_size_aspect_ratio_range
            if not low <= width / height <= high:
                violations.append(f"size width/height ratio must be within [{low}, {high}]")
        return violations

    @property
    def background_modes(self) -> tuple[str, ...]:
        """Return accepted explicit background values."""
        return (
            ("opaque",)
            + (("transparent",) if self.supports_transparent_background else ())
            + (("auto",) if self.supports_auto_background else ())
        )

    def resolve_output_format(self, requested: str | None, background: str | None) -> str | None:
        """Resolve the format for both the provider request and artifact metadata."""
        return requested or ("png" if background == "transparent" else self.default_output_format)

    def resolve_prompt_optimization(self, requested: str | None) -> str | None:
        """Return the effective prompt optimization mode for a request.

        An explicit caller value always wins. When omitted, the family
        default applies: on Seedream 5.0 Pro that is
        ``SEEDREAM_PROMPT_OPTIMIZATION_MODE`` (``standard`` unless the
        operator sets ``fast``). Families without a default send nothing
        and the provider applies its own mode.
        """
        if not self.supports_prompt_optimization:
            return None
        return requested or self.default_prompt_optimization_mode


@dataclass(frozen=True)
class VideoCapabilities:
    """Capabilities for video generation models (Seedance)."""

    family: ModelFamily
    model_id: str
    max_reference_images: int
    max_reference_videos: int
    max_reference_audios: int
    supported_resolutions: tuple[str, ...]
    supports_seed: bool
    supports_camera_fixed: bool
    supports_frames: bool
    supports_service_tier_flex: bool
    duration_range: tuple[int, int]  # inclusive bounds; -1 (auto) is accepted separately
    priority_range: tuple[int, int]
    execution_expires_after_range: tuple[int, int]
    supports_generate_audio: bool = True
    supports_return_last_frame: bool = True
    supports_watermark: bool = True
    supports_safety_identifier: bool = True
    supports_draft: bool = False
    draft_final_resolution: str | None = None
    draft_final_resolutions: tuple[str, ...] = ()
    supports_audio_only_input: bool = False
    supported_task_types: tuple[str, ...] = ()
    supported_output_formats: tuple[str, ...] = ()
    supported_ratios: tuple[str, ...] = SEEDANCE_RATIOS
    availability_note: str | None = None


@dataclass(frozen=True)
class UnderstandingCapabilities:
    """Capabilities for multimodal understanding models (Seed 2.1)."""

    family: ModelFamily
    model_id: str
    context_window_tokens: int = UNDERSTANDING_CONTEXT_WINDOW_TOKENS
    supports_image: bool = True
    supports_video: bool = True
    supports_audio: bool = False
    supports_thinking: bool = True
    max_media_parts: int = 32
    reasoning_efforts: tuple[str, ...] = ("low", "medium", "high")
    # Confirmed 2026-09-22: every Seed 2.1 binding enforces json_schema while
    # deep thinking is enabled, so schemas are always enforced provider-side.
    response_formats: tuple[str, ...] = ("text", "json_object", "json_schema")


def _seedream_capabilities() -> dict[str, ImageCapabilities]:
    """Build the Seedream capability registry from configured model IDs."""
    settings = get_settings()
    capabilities: dict[str, ImageCapabilities] = {}
    for binding in settings.seedream_model_bindings:
        if binding.family is SeedreamFamily.SEEDREAM_5_5:
            caps = ImageCapabilities(
                family=ModelFamily.SEEDREAM_5_5,
                model_id=binding.model_id,
                max_references=10,
                supports_batch=False,
                supports_streaming=False,
                supported_output_formats=("png", "jpeg"),
                supported_sizes=("1K", "1.5K", "2K"),
                custom_size_pixels_range=(921600, SEEDREAM_5_5_MAX_OUTPUT_PIXELS),
                custom_size_aspect_ratio_range=(1 / 16, 16),
                prompt_optimization_modes=("standard",),
                supports_transparent_background=True,
                supports_transparent_generation=True,
                supports_auto_background=True,
                supports_safety_identifier=True,
                default_output_format="png",
            )
        elif binding.family is SeedreamFamily.PRO:
            caps = ImageCapabilities(
                family=ModelFamily.SEEDREAM_PRO,
                model_id=binding.model_id,
                max_references=10,
                supports_batch=False,
                supports_streaming=False,
                supported_output_formats=("png", "jpeg"),
                default_prompt_optimization_mode=settings.seedream_prompt_optimization_mode,
                supports_transparent_background=True,
                supports_safety_identifier=True,
            )
        elif binding.family is SeedreamFamily.LITE:
            caps = ImageCapabilities(
                family=ModelFamily.SEEDREAM_LITE,
                model_id=binding.model_id,
                max_references=14,
                supports_batch=True,
                supports_streaming=True,
                supported_output_formats=("png", "jpeg"),
            )
        else:
            caps = ImageCapabilities(
                family=ModelFamily.SEEDREAM_4X,
                model_id=binding.model_id,
                max_references=14,
                supports_batch=True,
                supports_streaming=True,
                supported_output_formats=("jpeg",),
            )
        capabilities[binding.model_id] = caps
    return capabilities


_SEEDANCE_RESOLUTIONS: dict[SeedanceFamily, tuple[str, ...]] = {
    SeedanceFamily.STANDARD: ("480p", "720p", "1080p", "4k"),
    SeedanceFamily.FAST: ("480p", "720p"),
    SeedanceFamily.MINI: ("480p", "720p"),
    SeedanceFamily.SEEDANCE_2_5: ("480p", "720p", "1080p", "4k"),
    SeedanceFamily.SEEDANCE_2_5_FLASH: ("480p", "720p"),
    SeedanceFamily.SEEDANCE_2_6: ("720p", "1080p", "4k"),
    SeedanceFamily.SEEDANCE_2_6_FLASH: ("720p", "1080p"),
}
_SEEDANCE_2_0_FAMILIES = {
    SeedanceFamily.STANDARD: ModelFamily.SEEDANCE_2,
    SeedanceFamily.FAST: ModelFamily.SEEDANCE_2_FAST,
    SeedanceFamily.MINI: ModelFamily.SEEDANCE_2_MINI,
}


def _seedance_capabilities() -> dict[str, VideoCapabilities]:
    """Build the Seedance capability registry from configured model IDs."""
    capabilities: dict[str, VideoCapabilities] = {}
    for binding in get_settings().seedance_model_bindings:
        family = binding.family
        legacy = _SEEDANCE_2_0_FAMILIES.get(family)
        is_flash = family in (SeedanceFamily.SEEDANCE_2_5_FLASH, SeedanceFamily.SEEDANCE_2_6_FLASH)
        draft = family is SeedanceFamily.SEEDANCE_2_5
        # The Flash 2.6 card specifies resolutions and duration. Until its full API
        # contract ships, use the existing Flash limits for local request validation.
        note = None
        if family is SeedanceFamily.SEEDANCE_2_6_FLASH:
            note = (
                "Preview. BytePlus lists API access as forthcoming. Use dry_run until access "
                "is confirmed. Reference counts, audio-only input, task hints and output "
                "formats use provisional 2.5 Flash limits."
            )
        images, videos, audios = (10, 5, 5) if is_flash else (30, 10, 10)
        if legacy:
            images, videos, audios = 9, 3, 3
        capabilities[binding.model_id] = VideoCapabilities(
            family=legacy or ModelFamily(family.value),
            model_id=binding.model_id,
            max_reference_images=images,
            max_reference_videos=videos,
            max_reference_audios=audios,
            supported_resolutions=_SEEDANCE_RESOLUTIONS[family],
            supports_seed=False,
            supports_camera_fixed=False,
            supports_frames=False,
            supports_service_tier_flex=False,
            duration_range=(4, 15) if legacy else (4, 30),
            priority_range=(0, 9),
            execution_expires_after_range=(3600, 259200),
            supports_draft=draft,
            draft_final_resolution="1080p" if draft else None,
            draft_final_resolutions=("1080p", "4k") if draft else (),
            supports_audio_only_input=not legacy,
            supported_task_types=() if legacy else SEEDANCE_OMNI_TASK_TYPES,
            supported_output_formats=() if legacy else ("mp4", "mov"),
            availability_note=note,
        )
    return capabilities


def _seed_understanding_capabilities() -> dict[str, UnderstandingCapabilities]:
    """Build the Seed 2.1 understanding capability registry from configured model IDs."""
    settings = get_settings()
    capabilities: dict[str, UnderstandingCapabilities] = {}
    for binding in settings.seed_understanding_model_bindings:
        if binding.family is SeedUnderstandingFamily.PRO:
            family = ModelFamily.SEED_2_1_PRO
        else:
            family = ModelFamily.SEED_2_1_TURBO
        capabilities[binding.model_id] = UnderstandingCapabilities(
            family=family,
            model_id=binding.model_id,
        )
    audio_model = settings.seed_audio_understanding_model
    existing = capabilities.get(audio_model)
    if existing is not None:
        capabilities[audio_model] = replace(existing, supports_audio=True)
    else:
        capabilities[audio_model] = UnderstandingCapabilities(
            family=ModelFamily.SEED_AUDIO_UNDERSTANDING,
            model_id=audio_model,
            supports_audio=True,
            max_media_parts=8,
        )
    return capabilities


class CapabilityRegistry:
    """Registry of model capabilities, keyed by configured model ID."""

    def __init__(self) -> None:
        self._image_caps: dict[str, ImageCapabilities] = _seedream_capabilities()
        self._video_caps: dict[str, VideoCapabilities] = _seedance_capabilities()
        self._understanding_caps: dict[str, UnderstandingCapabilities] = (
            _seed_understanding_capabilities()
        )

    def get_image_capabilities(self, model_id: str | None = None) -> ImageCapabilities:
        """Return image capabilities for the given model or the default."""
        if model_id is None:
            return self._image_caps[get_settings().seedream_default_model]
        if model_id not in self._image_caps:
            raise ValueError(
                f"Model '{model_id}' is not in the configured capability "
                f"registry. Allowed: {list(self._image_caps.keys())}"
            )
        return self._image_caps[model_id]

    def get_video_capabilities(self, model_id: str | None = None) -> VideoCapabilities:
        """Return video capabilities for the given model or the default."""
        if model_id is None:
            return self._video_caps[get_settings().seedance_default_model]
        if model_id not in self._video_caps:
            raise ValueError(
                f"Model '{model_id}' is not in the configured capability "
                f"registry. Allowed: {list(self._video_caps.keys())}"
            )
        return self._video_caps[model_id]

    def list_image_models(self) -> list[str]:
        """Return all configured image model IDs."""
        return list(self._image_caps.keys())

    def list_video_models(self) -> list[str]:
        """Return all configured video model IDs."""
        return list(self._video_caps.keys())

    def get_understanding_capabilities(
        self, model_id: str | None = None
    ) -> UnderstandingCapabilities:
        """Return understanding capabilities for the given model or the default."""
        if model_id is None:
            return self._understanding_caps[get_settings().seed_understanding_default_model]
        if model_id not in self._understanding_caps:
            raise ValueError(
                f"Model '{model_id}' is not in the configured understanding capability "
                f"registry. Allowed: {list(self._understanding_caps.keys())}"
            )
        return self._understanding_caps[model_id]

    def list_understanding_models(self) -> list[str]:
        """Return all configured understanding model IDs."""
        return list(self._understanding_caps.keys())

    def resolve_video_model(self, requested: str | None) -> VideoCapabilities:
        """Return capabilities for an exact configured video model ID, or the default."""
        default = get_settings().seedance_default_model
        return _resolve_exact(self._video_caps, requested, default, kind="video")

    def resolve_image_model(self, requested: str | None) -> ImageCapabilities:
        """Return capabilities for an exact configured image model ID, or the default."""
        default = get_settings().seedream_default_model
        return _resolve_exact(self._image_caps, requested, default, kind="image")

    def resolve_understanding_model(
        self, requested: str | None, *, has_audio: bool
    ) -> UnderstandingCapabilities:
        """Return understanding capabilities, routing an omitted model by input modality.

        Requests with audio default to the audio-understanding binding; all
        other requests default to the Seed 2.1 default model.
        """
        settings = get_settings()
        default = (
            settings.seed_audio_understanding_model
            if has_audio
            else settings.seed_understanding_default_model
        )
        return _resolve_exact(self._understanding_caps, requested, default, kind="understanding")

    def resolve_task_model(self, model_id: str) -> VideoCapabilities | None:
        """Return the configured Seedance binding for the task's exact model ID."""
        return self._video_caps.get(model_id)

    def configured_models(
        self,
    ) -> tuple[
        Mapping[str, ImageCapabilities],
        Mapping[str, VideoCapabilities],
        Mapping[str, UnderstandingCapabilities],
    ]:
        """Return read-only views of every configured binding, by kind."""
        return (
            MappingProxyType(self._image_caps),
            MappingProxyType(self._video_caps),
            MappingProxyType(self._understanding_caps),
        )

    def validate_image_size(self, model_id: str | None, size: str | None) -> str | None:
        """Validate that the size is supported by the model, if sizes are restricted."""
        caps = self.get_image_capabilities(model_id)
        if violations := caps.image_size_violations(size):
            raise ValueError(f"Invalid size for model '{caps.model_id}': {'; '.join(violations)}")
        return size

    def validate_output_format(self, model_id: str | None, output_format: str | None) -> str | None:
        """Validate that the output format is supported by the model."""
        if output_format is None:
            return None
        caps = self.get_image_capabilities(model_id)
        if output_format not in caps.supported_output_formats:
            raise ValueError(
                f"Output format '{output_format}' is not supported by model "
                f"'{caps.model_id}'. Supported: {caps.supported_output_formats}"
            )
        return output_format

    def validate_resolution(self, model_id: str | None, resolution: str | None) -> str | None:
        """Validate that the resolution is supported by the video model."""
        if resolution is None:
            return None
        caps = self.get_video_capabilities(model_id)
        if resolution not in caps.supported_resolutions:
            raise ValueError(
                f"Resolution '{resolution}' is not supported by model "
                f"'{caps.model_id}'. Supported: {caps.supported_resolutions}"
            )
        return resolution

    def validate_duration(self, model_id: str | None, duration: int | None) -> int | None:
        """Validate duration against the model's supported range."""
        if duration is None:
            return None
        caps = self.get_video_capabilities(model_id)
        lo, hi = caps.duration_range
        if duration == -1:
            return duration
        if duration < lo or duration > hi:
            raise ValueError(
                f"Duration {duration}s is outside the supported range "
                f"[{lo}, {hi}] for model '{caps.model_id}'. "
                f"Use -1 for auto-duration."
            )
        return duration


def _resolve_exact[CapsT](
    capabilities: Mapping[str, CapsT], requested: str | None, default: str, *, kind: str
) -> CapsT:
    model_id = requested if requested is not None else default
    caps = capabilities.get(model_id)
    if caps is not None:
        return caps
    configured = list(capabilities)
    suggestion = _closest_model_id(model_id, configured)
    hint = f" Did you mean '{suggestion}'?" if suggestion else ""
    if requested is None:
        raise ValueError(
            f"The default {kind} model '{default}' is not configured. Configured {kind} "
            f"models: {configured}. Call ark_list_models(kind='{kind}') for details."
        )
    raise ValueError(
        f"Model '{requested}' is not configured.{hint} Configured {kind} models: "
        f"{configured}. Call ark_list_models(kind='{kind}') for details."
    )


def _closest_model_id(requested: str, configured: list[str]) -> str | None:
    normalized = {model_id.replace(".", "-").lower(): model_id for model_id in configured}
    matches = get_close_matches(
        requested.replace(".", "-").lower(), list(normalized), n=1, cutoff=0.5
    )
    return normalized[matches[0]] if matches else None


_registry: CapabilityRegistry | None = None


def get_capability_registry() -> CapabilityRegistry:
    """Return the cached capability registry."""
    global _registry
    if _registry is None:
        _registry = CapabilityRegistry()
    return _registry


def refresh_capability_registry() -> CapabilityRegistry:
    """Force-rebuild the capability registry (e.g. after config change)."""
    global _registry
    _registry = CapabilityRegistry()
    return _registry


def to_dict(obj: Any) -> dict[str, Any]:
    """Serialize a capabilities dataclass to a plain dict for logging."""
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items()}
    return {}

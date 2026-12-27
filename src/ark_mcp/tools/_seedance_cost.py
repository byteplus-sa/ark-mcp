"""Seedance planning estimates and the unit price to retain until a task succeeds.

https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing.md
https://ai.byteplus.com/ark/region:ap-southeast-1/docs/create-video-generation-task-api.md
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from ark_mcp.config.env import (
    SEEDANCE_2_5_FLASH_MODEL_ID,
    SEEDANCE_2_6_FLASH_MODEL_ID,
    SEEDANCE_2_6_MODEL_ID,
    get_settings,
)
from ark_mcp.config.model_capabilities import ModelFamily, VideoCapabilities
from ark_mcp.providers.modelark.pricing import get_price_book
from ark_mcp.providers.modelark.schemas import GenerationTaskResponse
from ark_mcp.tools._cost import (
    ceil_usd,
    cost_context,
    estimate_cost,
    token_rate,
    video_cost_override,
)

if TYPE_CHECKING:
    from ark_mcp.tools.seedance_create_task import SeedanceCreateTaskInput

# USD per million tokens (without video, with video), keyed by catalog tier.
# Require exact model bindings. Catalog names alone omit the model version.
_RATES = {
    (SEEDANCE_2_6_MODEL_ID, ModelFamily.SEEDANCE_2_6): {
        "": ("11.70", "7.00"),
        "1080": ("12.80", "7.70"),
        "4K": ("5.20", "3.20"),
    },
    (SEEDANCE_2_6_FLASH_MODEL_ID, ModelFamily.SEEDANCE_2_6_FLASH): {
        "480": ("5.20", "3.20"),
        "": ("4.70", "2.80"),
        "1080": ("4.20", "2.50"),
    },
    ("dreamina-seedance-2-5-260628", ModelFamily.SEEDANCE_2_5): {
        "": ("10.70", "6.40"),
        "1080": ("11.70", "7.00"),
        "4K": ("4.70", "2.90"),
    },
    (SEEDANCE_2_5_FLASH_MODEL_ID, ModelFamily.SEEDANCE_2_5_FLASH): {"": ("7.00", "4.30")},
    ("dreamina-seedance-2-0-260128", ModelFamily.SEEDANCE_2): {
        "": ("7.00", "4.30"),
        "1080": ("7.70", "4.70"),
        "4K": ("4.00", "2.40"),
    },
    ("dreamina-seedance-2-0-fast-260128", ModelFamily.SEEDANCE_2_FAST): {"": ("5.60", "3.30")},
    ("dreamina-seedance-2-0-mini-260615", ModelFamily.SEEDANCE_2_MINI): {"": ("3.50", "2.10")},
}
_TIER = {"480p": "", "720p": "", "1080p": "1080", "4k": "4K"}
_ASPECT = {"16:9": 0, "9:16": 0, "4:3": 1, "3:4": 1, "1:1": 2, "21:9": 3}
_PIXELS = {
    "480p": (854 * 480, 752 * 560, 640 * 640, 992 * 432),
    "720p": (1280 * 720, 1112 * 834, 960 * 960, 1470 * 630),
    "1080p": (1920 * 1080, 1664 * 1248, 1440 * 1440, 2206 * 946),
    "4k": (3840 * 2160, 3326 * 2494, 2880 * 2880, 4398 * 1886),
}


@dataclass(frozen=True, slots=True)
class SeedanceQuote:
    """Freeze one task's price and settlement terms across all variations."""

    model_id: str
    resolution: str
    has_video: bool | None
    rate_per_million: Decimal | None
    amount_usd: float
    price_source: str

    def total(self, variations: int) -> float:
        """Sum independently rounded reservations, retaining sub-cent overrides."""
        with cost_context():
            return float(Decimal(str(self.amount_usd)) * variations)


def _unit_price(
    caps: VideoCapabilities, resolution: str, has_video: bool | None
) -> tuple[Decimal | None, str]:
    # Only 2.6 Flash prices 480p separately. Its unsuffixed rate is for 720p.
    tier = _TIER[resolution]
    if resolution == "480p" and caps.family is ModelFamily.SEEDANCE_2_6_FLASH:
        tier = "480"
    rates = _RATES.get((caps.model_id, caps.family), {}).get(tier)
    if rates is None or has_video is None:
        return None, "fallback"
    pricing = get_price_book().lookup(caps.model_id)
    if pricing:
        item = pricing.charge_item(f"{'V2V' if has_video else 'NV2V'}{tier}Completion")
        if (rate := token_rate(item)) is not None:
            return rate, "live"
    if get_settings().modelark_region != "ap-southeast-1":
        return None, "fallback"
    return Decimal(rates[has_video]), "builtin"


def quote_seedance(
    request: SeedanceCreateTaskInput,
    caps: VideoCapabilities,
    *,
    draft_task: GenerationTaskResponse | None = None,
    draft_has_video: bool | None = None,
) -> SeedanceQuote:
    """Estimate only known dimensions. Actual usage includes any input-video token floor."""
    final = request.draft_task_id is not None
    resolution = request.resolution or (caps.draft_final_resolution if final else None) or "720p"
    has_video = draft_has_video if final else bool(request.videos)
    model = caps.model_id
    if (fixed := video_cost_override(model)) is not None:
        return SeedanceQuote(model, resolution, has_video, None, fixed, "override")

    rate, source = _unit_price(caps, resolution, has_video)
    if rate == 0:
        return SeedanceQuote(model, resolution, has_video, rate, 0.0, source)
    duration: object = request.duration
    ratio: object = request.ratio
    if draft_task:
        # Match the task settings exposed by gen_task_get. Legacy responses
        # may nest these fields inside content and return seconds as a string.
        content = draft_task.content or {}
        duration = (
            draft_task.duration if draft_task.duration is not None else content.get("duration")
        )
        ratio = draft_task.ratio if draft_task.ratio is not None else content.get("ratio")
        if isinstance(duration, str) and re.fullmatch(r"[0-9]{1,2}", duration):
            duration = int(duration)
    aspect = _ASPECT.get(ratio) if isinstance(ratio, str) else None
    if (
        rate is None
        or has_video
        or aspect is None
        or type(duration) is not int
        or not caps.duration_range[0] <= duration <= caps.duration_range[1]
    ):
        # Even when reference length or adaptive dimensions are unknown, a known
        # unit price can be applied later to the provider's completion_tokens.
        amount = estimate_cost(
            product="video", variations=1, model_id=model, video_family=caps.family
        )
        return SeedanceQuote(model, resolution, has_video, rate, amount, "fallback")

    pixels = _PIXELS[resolution][aspect]
    if (
        resolution == "480p"
        and aspect == 0
        and caps.family
        in (ModelFamily.SEEDANCE_2, ModelFamily.SEEDANCE_2_FAST, ModelFamily.SEEDANCE_2_MINI)
    ):
        pixels = 864 * 496
    # Observed 4-second clips include the endpoint frame (97 frames at 24 fps).
    # This is a planning approximation. Settlement uses only provider usage.
    tokens = pixels * (24 * duration + 1) // 1024
    with cost_context():
        amount = ceil_usd(rate * tokens / 1_000_000)
    return SeedanceQuote(model, resolution, has_video, rate, amount, source)

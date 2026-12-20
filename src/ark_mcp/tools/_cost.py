"""Cost estimation and rate limiting for parallel generation.

Provides cost estimation constants and logging for billable operations.
Rate limiting is handled via ``asyncio.Semaphore`` directly in each
variation tool handler.
"""

from __future__ import annotations

import math
from typing import Literal

from ark_mcp.observability.logger import info as log_info
from ark_mcp.providers.modelark.pricing import get_price_book

# Provider cost estimates (USD per unit).
COST_PER_IMAGE = 0.03
COST_PER_AUDIO_SECOND = 0.0031
COST_PER_TTS_MILLION_CHARACTERS = 20.0
COST_PER_VIDEO_TASK = 0.07
COST_PER_VIDEO_TASK_2_5 = 0.35
COST_PER_STT_SECOND = 0.0006
COST_UNDERSTANDING_INPUT_PER_MTOK = 0.50
COST_UNDERSTANDING_OUTPUT_PER_MTOK = 3.00

# Default max concurrent provider calls.
DEFAULT_MAX_CONCURRENT = 5

# Model-specific cost overrides for video tasks.
_VIDEO_COST_OVERRIDES: dict[str, float] = {}


def register_video_cost_override(model_id: str, cost_per_task: float) -> None:
    """Register a model-specific cost-per-task override for video generation."""
    _VIDEO_COST_OVERRIDES[model_id] = cost_per_task


def _video_cost_for_model(model_id: str | None, family: str | None = None) -> float:
    """Return the cost-per-task for a video model, keyed on its registry family.

    A model-specific override wins. Pricing follows the family so that a
    custom endpoint bound to Seedance 2.5 or 2.6 (including Flash) uses the
    same static fallback as its built-in model.
    """
    if model_id and model_id in _VIDEO_COST_OVERRIDES:
        return _VIDEO_COST_OVERRIDES[model_id]
    if family in ("seedance_2_5", "seedance_2_5_flash", "seedance_2_6", "seedance_2_6_flash"):
        return COST_PER_VIDEO_TASK_2_5
    return COST_PER_VIDEO_TASK


def _live_cost_per_image(model_id: str | None) -> float | None:
    pricing = get_price_book().lookup(model_id)
    if pricing is None:
        return None
    item = pricing.charge_item("ToICompletion", "T2ICompletion", "I2ICompletion")
    return item.price_per_piece if item is not None else None


def image_cost_estimate(
    model_id: str | None, count: int
) -> tuple[float, Literal["catalog", "builtin"]]:
    """Return amount and source from one cached price lookup, never a billing quote."""
    rate = _live_cost_per_image(model_id)
    source: Literal["catalog", "builtin"] = "builtin" if rate is None else "catalog"
    return round(count * (COST_PER_IMAGE if rate is None else rate), 4), source


def _live_understanding_rates(model_id: str | None) -> tuple[float, float] | None:
    pricing = get_price_book().lookup(model_id)
    if pricing is None:
        return None
    prompt = pricing.charge_item("InferencePrompt")
    completion = pricing.charge_item("InferenceCompletion")
    if prompt is None or completion is None:
        return None
    input_rate = prompt.price_per_million_tokens
    output_rate = completion.price_per_million_tokens
    if (
        input_rate is None
        or output_rate is None
        or not math.isfinite(input_rate)
        or not math.isfinite(output_rate)
        or input_rate <= 0
        or output_rate <= 0
    ):
        return None
    return input_rate, output_rate


def price_source(product: str, model_id: str | None) -> str:
    """Identify whether the current estimate uses catalog or built-in rates."""
    if product == "image" and _live_cost_per_image(model_id) is not None:
        return "live"
    if product == "understanding" and _live_understanding_rates(model_id) is not None:
        return "live"
    return "builtin"


def estimate_cost(
    *,
    product: str,
    variations: int,
    duration_seconds: float = 0.0,
    characters: int = 0,
    prompt_tokens: int | None = None,
    max_tokens: int | None = None,
    model_id: str | None = None,
    video_family: str | None = None,
) -> float:
    """Estimate the cost of a parallel generation batch.

    Args:
        product: "image", "audio", "tts", "video", "stt", or "understanding".
        variations: Number of variations.
        duration_seconds: Expected output duration (audio only).
        characters: TTS input characters, including SSML markup and audio tags.
        prompt_tokens: Estimated input tokens (understanding only).
        max_tokens: Maximum output tokens (understanding only).
        model_id: Model ID for model-specific image, video, and understanding pricing.
        video_family: Registry family for video pricing (e.g. "seedance_2_5").

    Returns:
        Estimated cost in USD.
    """
    if product == "image":
        return image_cost_estimate(model_id, variations)[0]
    if product == "audio":
        return round(variations * max(duration_seconds, 10) * COST_PER_AUDIO_SECOND, 2)
    if product == "tts":
        return round(
            variations * max(characters, 0) * COST_PER_TTS_MILLION_CHARACTERS / 1_000_000, 6
        )
    if product == "video":
        return round(variations * _video_cost_for_model(model_id, video_family), 2)
    if product == "stt":
        return round(variations * max(duration_seconds, 10) * COST_PER_STT_SECOND, 2)
    if product == "understanding":
        input_rate, output_rate = _live_understanding_rates(model_id) or (
            COST_UNDERSTANDING_INPUT_PER_MTOK,
            COST_UNDERSTANDING_OUTPUT_PER_MTOK,
        )
        out = (max_tokens or 0) / 1_000_000 * output_rate
        inp = (prompt_tokens or 0) / 1_000_000 * input_rate
        return math.ceil(variations * (inp + out) * 1_000_000) / 1_000_000
    return 0.0


def log_cost_estimate(
    *,
    product: str,
    variations: int,
    duration_seconds: float = 0.0,
    characters: int = 0,
    prompt_tokens: int | None = None,
    max_tokens: int | None = None,
    model_id: str | None = None,
    video_family: str | None = None,
) -> float:
    """Log a cost estimate before dispatching a batch."""
    cost = estimate_cost(
        product=product,
        variations=variations,
        duration_seconds=duration_seconds,
        characters=characters,
        prompt_tokens=prompt_tokens,
        max_tokens=max_tokens,
        model_id=model_id,
        video_family=video_family,
    )
    log_info(
        "cost_estimate",
        product=product,
        variations=variations,
        estimated_cost_usd=cost,
        price_source=price_source(product, model_id),
    )
    return cost

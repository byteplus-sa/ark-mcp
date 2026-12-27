"""Cost estimation and rate limiting for parallel generation.

Provides cost estimation constants and logging for billable operations.
Rate limiting is handled via ``asyncio.Semaphore`` directly in each
variation tool handler.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import TYPE_CHECKING, Literal

from ark_mcp.domain.pricing import valid_usd_amount
from ark_mcp.observability.logger import info as log_info
from ark_mcp.providers.modelark.pricing import get_price_book

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from ark_mcp.domain.pricing import ChargeItem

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


def cost_context() -> AbstractContextManager[Context]:
    """Keep host precision and traps out of billing, including non-terminating rates."""
    return localcontext(Context(prec=40))


def ceil_usd(amount: Decimal) -> float:
    """Round the total up once to a micro-dollar, keeping a zero rate free."""
    with cost_context():
        return float((amount * 1_000_000).to_integral_value(ROUND_CEILING) / 1_000_000)


def seed_audio_cost(seconds: float, *, rate_per_minute: float = 0.15) -> float:
    """Price the original generated audio, including all separated tracks once."""
    with cost_context():
        return ceil_usd(Decimal(str(seconds)) * Decimal(str(rate_per_minute)) / 60)


def asr_cost(duration_ms: int) -> float:
    """Price standard file recognition at USD 0.12/hour."""
    with cost_context():
        return ceil_usd(duration_ms * Decimal("0.12") / 3_600_000)


def register_video_cost_override(model_id: str, cost_per_task: float) -> None:
    """Register a model-specific cost-per-task override for video generation."""
    if not valid_usd_amount(cost_per_task):
        raise ValueError("Video cost must be finite and non-negative.")
    _VIDEO_COST_OVERRIDES[model_id] = cost_per_task


def video_cost_override(model_id: str) -> float | None:
    """Return an explicit fixed task price, including zero, if configured."""
    return _VIDEO_COST_OVERRIDES.get(model_id)


def _video_cost_for_model(model_id: str | None, family: str | None = None) -> float:
    """Return the cost-per-task for a video model, keyed on its registry family.

    A model-specific override wins. Pricing follows the family so that a
    custom endpoint bound to Seedance 2.5 or 2.6 (including Flash) uses the
    same static fallback as its built-in model.
    """
    if model_id and (override := video_cost_override(model_id)) is not None:
        return override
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
    with cost_context():
        return ceil_usd(count * Decimal(str(COST_PER_IMAGE if rate is None else rate))), source


def token_rate(item: ChargeItem | None) -> Decimal | None:
    """Convert a usable catalog rate from USD per thousand to USD per million."""
    if item is None:
        return None
    rate = item.price_per_million_tokens
    if rate is None or not valid_usd_amount(rate):
        return None
    # Scale the original decimal price, avoiding a float error at a cost boundary.
    with cost_context():
        return Decimal(str(item.price)) * 1000


def _live_understanding_rates(model_id: str | None) -> tuple[Decimal, Decimal] | None:
    pricing = get_price_book().lookup(model_id)
    if pricing is None:
        return None
    prompt = token_rate(pricing.charge_item("InferencePrompt"))
    completion = token_rate(pricing.charge_item("InferenceCompletion"))
    if prompt is None or completion is None:
        return None
    return prompt, completion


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
    if product == "tts":
        return variations * max(characters, 0) * COST_PER_TTS_MILLION_CHARACTERS / 1_000_000
    with cost_context():
        if product in ("audio", "stt"):
            rate = COST_PER_AUDIO_SECOND if product == "audio" else COST_PER_STT_SECOND
            amount = variations * Decimal(str(max(duration_seconds, 10))) * Decimal(str(rate))
            return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
        if product == "video":
            # A sub-cent override must survive a single-task budget reservation.
            return float(variations * Decimal(str(_video_cost_for_model(model_id, video_family))))
        if product == "understanding":
            input_rate, output_rate = _live_understanding_rates(model_id) or (
                Decimal(str(COST_UNDERSTANDING_INPUT_PER_MTOK)),
                Decimal(str(COST_UNDERSTANDING_OUTPUT_PER_MTOK)),
            )
            units = (prompt_tokens or 0) * input_rate + (max_tokens or 0) * output_rate
            return ceil_usd(variations * units / 1_000_000)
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

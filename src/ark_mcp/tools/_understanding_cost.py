"""Per-attempt Standard Chat estimates based on ModelArk's Singapore rate card.

https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing.md
https://ai.byteplus.com/ark/region:ap-southeast-1/docs/chat-api.md
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ark_mcp.domain.pricing import ModelPricing
from ark_mcp.providers.modelark.schemas import ChatPromptTokensDetails
from ark_mcp.tools._cost import (
    COST_UNDERSTANDING_INPUT_PER_MTOK,
    COST_UNDERSTANDING_OUTPUT_PER_MTOK,
    ceil_usd,
    cost_context,
    token_rate,
)

LITE_MODEL = "seed-2-0-lite-260428"
# Chat limits pure audio to 120 minutes total, excluding video soundtracks.
# Round the documented ~6.25 tokens/second up for admission, pending actual usage.
PURE_AUDIO_ESTIMATE = 120 * 60 * 7


@dataclass(frozen=True)
class _Rates:
    """USD per million tokens. Absent rates receive no implicit discount."""

    prompt: Decimal
    completion: Decimal
    cached: Decimal | None = None
    audio: Decimal | None = None
    audio_cached: Decimal | None = None


_DEFAULT = _Rates(
    Decimal(str(COST_UNDERSTANDING_INPUT_PER_MTOK)),
    Decimal(str(COST_UNDERSTANDING_OUTPUT_PER_MTOK)),
)
_TURBO = _Rates(Decimal("0.50"), Decimal("2.50"), Decimal("0.10"))
_LITE = _Rates(Decimal("0.25"), Decimal(2), Decimal("0.05"), Decimal("3.75"), Decimal("0.75"))
_LITE_LONG = _Rates(Decimal("0.50"), Decimal(4), Decimal("0.10"), Decimal("7.50"), Decimal("1.50"))


def _rates(
    model_id: str, pricing: ModelPricing | None, prompt: int, has_audio: bool
) -> tuple[_Rates, str]:
    base = _DEFAULT
    if model_id == LITE_MODEL:
        # The catalog exposes base prices only, with no long-context tier.
        if prompt > 128_000:
            return _LITE_LONG, "builtin"
        base = _LITE
    elif model_id == "dola-seed-2-1-turbo-260628" and not has_audio:
        base = _TURBO

    if pricing is not None:
        items = {item.charge_type: item for item in pricing.charge_items}
        text = token_rate(items.get("InferencePrompt"))
        output = token_rate(items.get("InferenceCompletion"))
        if text is not None and output is not None:
            audio = token_rate(items.get("AudioPrompt"))
            return _Rates(
                text,
                output,
                token_rate(items.get("ContextSessionHit")),
                base.audio if audio is None else audio,
                base.audio_cached if audio is None else token_rate(items.get("AudioCacheHit")),
            ), "live"
    return base, "builtin"


def understanding_cost(
    model_id: str,
    pricing: ModelPricing | None,
    *,
    prompt: int,
    completion: int,
    has_audio: bool,
    details: ChatPromptTokensDetails | None,
) -> tuple[float, str]:
    """Select the tier before splitting overlapping audio and cache counts."""
    rates, source = _rates(model_id, pricing, prompt, has_audio)
    audio_rate = rates.prompt if rates.audio is None else rates.audio
    cached_rate = rates.prompt if rates.cached is None else rates.cached
    cached_audio_rate = audio_rate if rates.audio_cached is None else rates.audio_cached
    # Missing or inconsistent details cannot justify a cheaper input category.
    with cost_context():
        inputs = prompt * (max(audio_rate, rates.prompt) if has_audio else rates.prompt)
        if details is not None and (details.audio_tokens is not None or not has_audio):
            audio = details.audio_tokens or 0
            hit = details.audio_cached_tokens
            cached_text = details.cached_tokens - hit
            text = prompt - audio - cached_text
            if min(text, cached_text, audio - hit, hit) >= 0:
                inputs = (
                    text * rates.prompt
                    + cached_text * cached_rate
                    + (audio - hit) * audio_rate
                    + hit * cached_audio_rate
                )
        return ceil_usd((inputs + completion * rates.completion) / 1_000_000), source

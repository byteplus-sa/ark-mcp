"""Chat budget properties using synthetic provider usage and catalog prices."""

from itertools import product

import pytest

from ark_mcp.providers.modelark.pricing import parse_model_pricing
from ark_mcp.providers.modelark.schemas import ChatPromptTokensDetails, ChatUsage
from ark_mcp.tools._understanding_cost import understanding_cost

_LITE = "seed-2-0-lite-260428"


def test_zero_is_a_valid_catalog_rate_in_each_disjoint_token_category() -> None:
    counts = {
        "InferencePrompt": 50,
        "ContextSessionHit": 10,
        "AudioPrompt": 30,
        "AudioCacheHit": 10,
        "InferenceCompletion": 20,
    }
    details = ChatPromptTokensDetails(audio_tokens=40, cached_tokens=20, audio_cached_tokens=10)
    for rates in product((0, 1), repeat=len(counts)):
        pricing = parse_model_pricing(
            {
                "FoundationModelName": "seed-2-0-lite",
                "ChargeItems": [
                    {"Type": name, "Price": rate / 1000, "UnitCode": "K tokens"}
                    for name, rate in zip(counts, rates, strict=True)
                ],
            }
        )
        units = sum(n * rate for n, rate in zip(counts.values(), rates, strict=True))
        assert understanding_cost(
            _LITE, pricing, prompt=100, completion=20, has_audio=True, details=details
        ) == (units / 1_000_000, "live")


@pytest.mark.parametrize("value", [False, True])
def test_boolean_catalog_prices_cannot_be_interpreted_as_numbers(value: bool) -> None:
    with pytest.raises(ValueError):
        parse_model_pricing(
            {
                "FoundationModelName": "seed-2-0-lite",
                "ChargeItems": [{"Type": "AudioPrompt", "Price": value, "UnitCode": "K tokens"}],
            }
        )


def test_lite_prices_disjoint_counts_once_across_tiers() -> None:
    # Generate the four *disjoint* populations. The wire format overlaps them.
    # Use integer twentieths of a micro-dollar as an independent rounding oracle.
    for total, audio, cached_audio, cached_text in product(
        (71, 128_000, 128_001, 256_000), (0, 1, 30), (0, 1, 12), (0, 1, 15)
    ):
        text = total - audio - cached_audio - cached_text
        details = ChatPromptTokensDetails(
            audio_tokens=audio + cached_audio,
            cached_tokens=cached_text + cached_audio,
            audio_cached_tokens=cached_audio,
        )
        amount, source = understanding_cost(
            _LITE, None, prompt=total, completion=75, has_audio=True, details=details
        )
        units = 5 * text + 75 * audio + 15 * cached_audio + cached_text + 40 * 75
        if total > 128_000:
            units *= 2
        assert amount == ((units + 19) // 20) / 1_000_000
        assert source == "builtin"


@pytest.mark.parametrize(
    "details",
    [
        None,
        "invalid",
        {"cached_tokens": 1},
        {"audio_tokens": "0"},
        {"audio_tokens": False},
        {"audio_tokens": -1},
        {"audio_tokens": 101},
        {"audio_tokens": 98, "cached_tokens": 3},
        {"audio_tokens": 10, "cached_tokens": 3, "audio_cached_tokens": 4},
        {"audio_tokens": 3, "cached_tokens": 10, "audio_cached_tokens": 4},
    ],
)
def test_unreliable_breakdown_keeps_the_answer_and_no_discounts(details: object) -> None:
    usage = ChatUsage.model_validate(
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": details}
    )
    assert usage.has_reliable_totals
    assert understanding_cost(
        _LITE, None, prompt=100, completion=10, has_audio=True, details=usage.prompt_tokens_details
    ) == (0.000395, "builtin")


@pytest.mark.parametrize(
    ("model", "has_audio", "micro_usd"),
    [
        ("ep-custom", True, 80),
        ("seed-2-0-lite-999999", True, 80),
        ("dola-seed-evolving", False, 80),
        ("dola-seed-2-1-turbo-260628", True, 80),
        ("dola-seed-2-1-turbo-260628", False, 55),
    ],
)
def test_unknown_models_and_modalities_do_not_inherit_lite_prices(
    model: str, has_audio: bool, micro_usd: int
) -> None:
    assert understanding_cost(
        model,
        None,
        prompt=100,
        completion=10,
        has_audio=has_audio,
        details=ChatPromptTokensDetails(cached_tokens=50, audio_tokens=20 if has_audio else 0),
    ) == (micro_usd / 1_000_000, "builtin")


def test_catalog_uses_matching_standard_charge_types_and_respects_prompt_tiers() -> None:
    pricing = parse_model_pricing(
        {
            "FoundationModelName": "seed-2-0-lite",
            "ChargeItems": [
                {"Type": kind, "Price": rate / 1000, "UnitCode": "K tokens"}
                for kind, rate in [
                    ("InferencePrompt", 0.20),
                    ("InferenceCompletion", 1.50),
                    ("ContextSessionHit", 0.04),
                    ("AudioPrompt", 3),
                    ("AudioCacheHit", 0.60),
                    ("FastAudioPrompt", 8),
                    ("BatchAudioCacheHit", 0.10),
                ]
            ],
        }
    )
    details = ChatPromptTokensDetails(audio_tokens=40, cached_tokens=20, audio_cached_tokens=10)
    # 50 text + 10 cached text + 30 audio + 10 cached audio + 20 output.
    assert understanding_cost(
        _LITE, pricing, prompt=100, completion=20, has_audio=True, details=details
    ) == (0.000137, "live")
    assert understanding_cost(
        _LITE, pricing, prompt=128_001, completion=20, has_audio=True, details=details
    ) == (0.064297, "builtin")

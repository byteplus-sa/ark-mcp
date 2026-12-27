"""Seedance planning costs, rate selection and safe fallbacks for settlement."""

from dataclasses import replace
from decimal import Decimal

import pytest

from ark_mcp.config.model_capabilities import get_capability_registry
from ark_mcp.providers.modelark.pricing import get_price_book, parse_model_pricing
from ark_mcp.providers.modelark.schemas import GenerationTaskResponse
from ark_mcp.tools._cost import register_video_cost_override
from ark_mcp.tools._seedance_cost import quote_seedance
from ark_mcp.tools.seedance_create_task import SeedanceCreateTaskInput, seedance_create_task
from tests.fixtures.fake_context import FakeContext

_REGULAR = "dreamina-seedance-2-5-260628"
_VIDEO_26 = "dreamina-seedance-2-6-261215"
_FLASH_26 = "dreamina-seedance-2-6-flash-261215"


@pytest.mark.parametrize(
    "model, family, expected",
    [
        ("dreamina-seedance-2-0-260128", "standard", 0.284158),
        ("dreamina-seedance-2-0-fast-260128", "fast", 0.227327),
        ("dreamina-seedance-2-0-mini-260615", "mini", 0.142079),
        (_REGULAR, "seedance_2_5", 0.415481),
        ("dreamina-seedance-2-5-flash-261115", "seedance_2_5_flash", 0.271810),
    ],
)
async def test_preview_uses_480p_model_dimensions_and_rounds_each_variation(
    monkeypatch: pytest.MonkeyPatch, model: str, family: str, expected: float
) -> None:
    """Four seconds at 16:9 observed 40,594 tokens on 2.0 and 38,830 on 2.5 Draft."""
    monkeypatch.setenv("BYTEPLUS_MODELARK_API_KEY", "test-modelark")
    monkeypatch.setenv("SEEDANCE_DEFAULT_MODEL", model)
    monkeypatch.setenv("SEEDANCE_MODEL_FAMILY", family)
    for ratio in ("16:9", "9:16"):
        request = SeedanceCreateTaskInput(
            prompt="Bird in flight",
            variations=3,
            duration=4,
            ratio=ratio,
            resolution="480p",
            draft=model == _REGULAR,
            dry_run=True,
        )
        output = await seedance_create_task(request, FakeContext())
        assert output.preview.estimated_cost_usd == round(expected * 3, 6)


def test_draft_final_requires_known_reference_type_and_prices_the_final_independently() -> None:
    caps = get_capability_registry().get_video_capabilities()
    draft = GenerationTaskResponse(
        id="draft", model=caps.model_id, duration=4, ratio="16:9", resolution="480p"
    )
    request = SeedanceCreateTaskInput(draft_task_id=draft.id)
    legacy = quote_seedance(request, caps, draft_task=draft)
    assert legacy.amount_usd == 0.35 and legacy.rate_per_million is None
    video = quote_seedance(request, caps, draft_task=draft, draft_has_video=True)
    assert video.amount_usd == 0.35 and video.rate_per_million == 7
    final = quote_seedance(request, caps, draft_task=draft, draft_has_video=False)
    assert final.resolution == "1080p" and final.amount_usd == 2.298173  # 196,425 tokens
    assert draft.resolution == "480p" and request.duration is None
    nested = GenerationTaskResponse(id=draft.id, content={"duration": "4", "ratio": "16:9"})
    assert quote_seedance(request, caps, draft_task=nested, draft_has_video=False) == final
    for bad in ({"duration": "9" * 5000}, {"ratio": []}, {"duration": 0}):
        invalid = nested.model_copy(update={"content": {**nested.content, **bad}})
        fallback = quote_seedance(request, caps, draft_task=invalid, draft_has_video=False)
        assert fallback.amount_usd == 0.35 and fallback.rate_per_million == Decimal("11.70")


def test_unknown_dimensions_keep_flat_reservation_and_known_settlement_rate() -> None:
    caps = get_capability_registry().get_video_capabilities()
    request = SeedanceCreateTaskInput(prompt="x", ratio="16:9", duration=4, resolution="4k")
    assert quote_seedance(request, caps).amount_usd == 3.69279
    for override in ({"ratio": None}, {"ratio": "adaptive"}, {"duration": None}, {"duration": -1}):
        quote = quote_seedance(request.model_copy(update=override), caps)
        assert quote.amount_usd == 0.35 and quote.rate_per_million == Decimal("4.70")
    unknown = quote_seedance(request, replace(caps, model_id="dreamina-seedance-2-5-999999"))
    assert unknown.amount_usd == 0.35 and unknown.rate_per_million is None


@pytest.mark.parametrize(
    "model,resolution,rate,video_rate",
    [
        (_VIDEO_26, "720p", "11.70", "7.00"),
        (_VIDEO_26, "1080p", "12.80", "7.70"),
        (_VIDEO_26, "4k", "5.20", "3.20"),
        (_FLASH_26, "480p", "5.20", "3.20"),
        (_FLASH_26, "720p", "4.70", "2.80"),
        (_FLASH_26, "1080p", "4.20", "2.50"),
    ],
)
def test_2_6_uses_its_own_tiers_only_for_exact_model_bindings(
    model: str, resolution: str, rate: str, video_rate: str
) -> None:
    caps = get_capability_registry().get_video_capabilities(model)
    request = SeedanceCreateTaskInput.model_validate(
        {"prompt": "A bird", "ratio": "1:1", "duration": 4, "resolution": resolution}
    )
    quote = quote_seedance(request, caps)
    assert quote.price_source == "builtin" and quote.rate_per_million == Decimal(rate)
    reference = quote_seedance(request.model_copy(update={"videos": ["asset://clip"]}), caps)
    assert reference.amount_usd == 0.35 and reference.rate_per_million == Decimal(video_rate)
    for custom in ("ep-private", model.removesuffix("261215") + "999999"):
        unknown = quote_seedance(request, replace(caps, model_id=custom))
        assert unknown.amount_usd == 0.35 and unknown.rate_per_million is None


def test_flash_480p_does_not_reuse_the_720p_catalog_price() -> None:
    caps = get_capability_registry().get_video_capabilities(_FLASH_26)
    model = parse_model_pricing(
        {
            "FoundationModelName": "dreamina-seedance-2-6-flash",
            "State": "Available",
            "ChargeItems": [{"Type": "NV2VCompletion", "UnitCode": "K tokens", "Price": 0.003}],
        }
    )
    get_price_book().update({model.catalog_name: model}, max_age_seconds=60)
    request = SeedanceCreateTaskInput(prompt="A bird", ratio="1:1", duration=4)
    regular = quote_seedance(request, caps)
    assert regular.price_source == "live" and regular.amount_usd == 0.2619
    low = quote_seedance(request.model_copy(update={"resolution": "480p"}), caps)
    assert low.price_source == "builtin" and low.amount_usd == 0.20176


def test_catalog_requires_exact_tier_reference_type_and_token_unit() -> None:
    caps = get_capability_registry().get_video_capabilities()
    model = parse_model_pricing(
        {
            "FoundationModelName": "dreamina-seedance-2-5",
            "ChargeItems": [
                {"Type": "NV2VCompletion", "UnitCode": "K tokens", "Price": 0.001},
                {"Type": "NV2V1080Completion", "UnitCode": "K tokens", "Price": 0},
                {"Type": "NV2V4KCompletion", "UnitCode": "Piece", "Price": 0.1},
                {"Type": "V2V4KCompletion", "UnitCode": "K tokens", "Price": 0.0021},
            ],
        }
    )
    get_price_book().update({model.catalog_name: model}, max_age_seconds=60)
    request = SeedanceCreateTaskInput(prompt="x", ratio="16:9", duration=4)
    default = quote_seedance(request, caps)
    assert default.resolution == "720p" and default.amount_usd == 0.0873
    free = quote_seedance(SeedanceCreateTaskInput(prompt="adaptive", resolution="1080p"), caps)
    assert free.amount_usd == 0 and free.rate_per_million == 0
    high = quote_seedance(request.model_copy(update={"resolution": "4k"}), caps)
    assert high.amount_usd == 3.69279 and high.price_source == "builtin"
    video = SeedanceCreateTaskInput(videos=["asset://clip"], resolution="4k")
    with_reference = quote_seedance(video, caps)
    assert with_reference.amount_usd == 0.35
    assert with_reference.rate_per_million == Decimal("2.1")


def test_fixed_overrides_are_never_settled_at_token_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ark_mcp.tools._cost._VIDEO_COST_OVERRIDES", {})
    caps = get_capability_registry().get_video_capabilities()
    request = SeedanceCreateTaskInput(prompt="x", ratio="1:1", duration=4)
    for price in (0.0, 0.0000002, 1.234):
        register_video_cost_override(caps.model_id, price)
        quote = quote_seedance(request, caps)
        assert quote.amount_usd == price and quote.rate_per_million is None
        assert quote.total(3) == round(price * 3, 7)

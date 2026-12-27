"""Cached pricing must not turn model discovery into a provider request."""

from secrets import token_hex
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastmcp import Context

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.config.model_capabilities import SEED_AUDIO_1_5_MODEL, refresh_capability_registry
from ark_mcp.domain.pricing import ChargeItem, ModelPricing
from ark_mcp.providers.modelark.pricing import catalog_name, get_price_book, parse_model_pricing
from ark_mcp.runtime import RuntimeServices
from ark_mcp.tools.ark_list_models import ArkListModelsInput, ark_list_models


def _context(settings: Settings) -> Context:
    context = Mock(spec=Context)
    context.lifespan_context = {"runtime": Mock(spec=RuntimeServices, settings=settings)}
    return cast("Context", context)


@pytest.mark.parametrize("max_age", [-1, 3600])
async def test_discovery_reads_cached_prices_without_network(
    monkeypatch: pytest.MonkeyPatch, max_age: float
) -> None:
    monkeypatch.setenv("BYTEPLUS_MODELARK_API_KEY", "not-a-real-key")
    monkeypatch.setenv("BYTEPLUS_MODELARK_ACCESS_KEY", "AKLTtest")
    monkeypatch.setenv("BYTEPLUS_MODELARK_SECRET_KEY", "fixture-only")  # pragma: allowlist secret
    get_settings.cache_clear()
    refresh_capability_registry()
    settings = get_settings()
    name = catalog_name(settings.seedream_default_model)
    price = ModelPricing(
        catalog_name=name,
        display_name="Seedream",
        available=True,
        charge_items=[
            ChargeItem(charge_type="ToICompletion", price=0.04, list_price=0.05, unit="Piece")
        ],
    )
    get_price_book().update({name: price}, max_age_seconds=max_age)
    fetch = AsyncMock(side_effect=AssertionError("Discovery must not query providers"))
    monkeypatch.setattr("ark_mcp.providers.modelark.pricing.PricingService.fetch", fetch)
    try:
        result = await ark_list_models(ArkListModelsInput(kind="image"), _context(settings))
        assert result.models
        model = next(
            item for item in result.models if item.model_id == settings.seedream_default_model
        )
        assert model.tool == "seedream_generate_image"
        assert model.image is not None
        assert result.services
        assert result.pricing_status == ("live" if max_age > 0 else "unavailable")
        assert model.pricing == (price if max_age > 0 else None)
        fetch.assert_not_awaited()
    finally:
        get_settings.cache_clear()
        refresh_capability_registry()


async def test_missing_credentials_explain_unavailable_prices() -> None:
    result = await ark_list_models(ArkListModelsInput.model_validate({}), _context(get_settings()))
    assert result.pricing_status == "unavailable"
    assert "AK/SK" in (result.pricing_note or "")


@pytest.mark.parametrize("listed", [True, False])
async def test_audio_discovery_preserves_catalog_units_without_fetching(
    monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    settings = Settings.model_validate(
        {
            "BYTEPLUS_MODELARK_API_KEY": token_hex(16),
            "BYTEPLUS_SEED_SPEECH_API_KEY": token_hex(16),
            "BYTEPLUS_MODELARK_ACCESS_KEY": token_hex(16),
            "BYTEPLUS_MODELARK_SECRET_KEY": token_hex(16),
        }
    )
    # Actual catalog labels, synthetic prices including a valid zero rate.
    rates = {
        "Inference": 0.0,
        "AudioCompletion": 0.21,
        "AudioDubbingCompletion": 0.32,
        "AudioV2ACompletion": 0.43,
        "AudioEditCompletion": 0.54,
    }
    price = parse_model_pricing(
        {
            "FoundationModelName": "dola-seed-audio-1-5",
            "State": "Available",
            "ChargeItems": [
                {"Type": kind, "Price": rate / 2, "OriginalPrice": rate, "UnitCode": "Minute"}
                for kind, rate in rates.items()
            ],
        }
    )
    get_price_book().update({price.catalog_name: price} if listed else {}, max_age_seconds=60)
    fetch = AsyncMock(side_effect=AssertionError("Discovery must not query providers"))
    monkeypatch.setattr("ark_mcp.providers.modelark.pricing.PricingService.fetch", fetch)
    for kind in ("audio", None):
        result = await ark_list_models(ArkListModelsInput(kind=kind), _context(settings))
        assert result.pricing_status == "live"
        audio = {model.model_id: model.pricing for model in result.models if model.kind == "audio"}
        cached = audio.pop(SEED_AUDIO_1_5_MODEL)
        assert all(item is None for item in audio.values())
        if listed:
            assert cached is not None
            assert {
                item.charge_type: (item.price, item.list_price, item.unit)
                for item in cached.charge_items
            } == {mode: (rate / 2, rate, "Minute") for mode, rate in rates.items()}
        else:
            assert cached is None
    fetch.assert_not_awaited()

"""Offline Seedream admission, settlement and preview invariants."""

from itertools import product
from unittest.mock import AsyncMock

import pytest

from ark_mcp.config.env import get_settings
from ark_mcp.providers.modelark.pricing import catalog_name, get_price_book, parse_model_pricing
from ark_mcp.providers.modelark.schemas import SeedreamProviderResponse
from ark_mcp.providers.modelark.seedream import SeedreamService
from ark_mcp.tools.seedream_generate_image import (
    SeedreamGenerateInput,
    SeedreamGenerateOutput,
    seedream_generate_image,
)
from tests.fixtures.fake_context import FakeContext

_V55 = "dola-seedream-5-5-261028"
_PRO = "dola-seedream-5-0-pro-260628"
_LITE = "seedream-5-0-260128"
_REF = {"kind": "url", "url": "https://example.org/ref.jpg"}


def _bind(monkeypatch: pytest.MonkeyPatch, model: str, family: str) -> None:
    monkeypatch.setenv("SEEDREAM_DEFAULT_MODEL", model)
    monkeypatch.setenv("SEEDREAM_MODEL_FAMILY", family)
    get_settings.cache_clear()


def _catalog(model: str, **rates: float) -> None:
    name = catalog_name(model)
    pricing = parse_model_pricing(
        {
            "FoundationModelName": name,
            "ChargeItems": [
                {"Type": key, "Price": value, "UnitCode": "Piece"} for key, value in rates.items()
            ],
        }
    )
    get_price_book().update({name: pricing}, max_age_seconds=60)


@pytest.mark.parametrize(
    ("model", "family", "free", "input_mills", "tiers"),
    [
        (
            _V55,
            "seedream_5_5",
            0,
            8,
            [
                (20, ("1K", "1.5K", "480x5419")),
                (35, (None, "2K", "453x5742", "1634x2830")),
                (79, ("1019x4538", "3840x2160")),
            ],
        ),
        (
            _PRO,
            "pro",
            1,
            3,
            [
                (45, ("960x960", "1K", "1.5K", "1500x1740")),
                (90, (None, "2K", "417x6259")),
            ],
        ),
    ],
)
async def test_tier_and_reference_costs_repeat_per_variation(
    model, family, free, input_mills, tiers, fake_ctx, monkeypatch
) -> None:
    _bind(monkeypatch, model, family)
    for output_mills, sizes in tiers:
        for size, references, count in product(sizes, (0, 1, 2, 10), (1, 3, 10)):
            result = await seedream_generate_image(
                SeedreamGenerateInput(
                    prompt="A folded paper lamp",
                    images=[_REF] * references or None,
                    size=size,
                    variations=count,
                    dry_run=True,
                ),
                fake_ctx,
            )
            assert isinstance(result, SeedreamGenerateOutput) and result.preview
            assert result.preview.price_source == "builtin"
            mills = output_mills + max(references - free, 0) * input_mills
            assert result.preview.estimated_cost_usd == count * mills / 1000


@pytest.mark.parametrize(
    ("model", "family", "size", "refs", "rates", "cost"),
    [
        (_V55, "seedream_5_5", None, 1, {"ToILargeCompletion": 0, "ToIPrompt": 0}, 0),
        (_V55, "seedream_5_5", "1K", 2, {"ToICompletion": 0.01, "ToIPrompt": 0.004}, 0.018),
        (_V55, "seedream_5_5", "2K", 1, {"ToICompletion": 0.01}, 0.043),
        (_V55, "seedream_5_5", "3840x2160", 1, {"ToILargeCompletion": 0}, 0.087),
        (_PRO, "pro", None, 2, {"ToILargeCompletion": 0.06, "ToIPrompt": 0.002}, 0.062),
        (_LITE, "lite", None, 1, {}, 0.035),
        ("seedream-4-5-251128", "4x", None, 1, {}, 0.04),
        (
            "seedream-4-0-250828",
            "4x",
            None,
            1,
            {"T2ICompletion": 0.01, "I2ICompletion": 0.02},
            0.02,
        ),
        ("ep-custom", "pro", "2K", 2, {"ToICompletion": 0.0032}, 0.0032),
        ("ep-custom", "pro", "2K", 2, {"ToILargeCompletion": 0, "ToICompletion": 0.02}, 0),
        ("ep-custom", "seedream_5_5", None, 2, {}, 0.03),
    ],
)
async def test_exact_model_rates_and_opaque_endpoint_fallback(
    model, family, size, refs, rates, cost, fake_ctx, monkeypatch
) -> None:
    _bind(monkeypatch, model, family)
    _catalog(model, **rates)
    result = await seedream_generate_image(
        SeedreamGenerateInput(prompt="Lamp", size=size, images=[_REF] * refs, dry_run=True),
        fake_ctx,
    )
    assert isinstance(result, SeedreamGenerateOutput) and result.preview
    assert result.preview.estimated_cost_usd == cost


@pytest.mark.parametrize("count", [1, 3])
async def test_each_account_priced_reservation_settles_at_the_actual_output_size(
    count: int, fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind(monkeypatch, _V55, "seedream_5_5")
    _catalog(_V55, ToICompletion=0.015, ToILargeCompletion=0.0310001, ToIPrompt=0.005)
    ledger = fake_ctx.lifespan_context["runtime"].budget_ledger
    commits = AsyncMock(wraps=ledger.commit)
    monkeypatch.setattr(ledger, "commit", commits)
    request = SeedreamGenerateInput(
        prompt="Relight", images=[_REF], variations=count, persist=False
    )
    preview = await seedream_generate_image(request.model_copy(update={"dry_run": True}), fake_ctx)
    assert isinstance(preview, SeedreamGenerateOutput) and preview.preview
    assert preview.preview.price_source == "catalog"
    assert preview.preview.estimated_cost_usd == count * 36001 / 1_000_000

    async def generate(*args):
        # A concurrent price refresh must not change an already admitted request.
        get_price_book().clear()
        response = SeedreamProviderResponse.model_validate(
            {
                "usage": {"generated_images": 1, "input_images": 1},
                "data": [{"url": "https://example.org/lamp.png", "size": "1024x1024"}],
            }
        )
        return response, None

    monkeypatch.setattr(SeedreamService, "generate", generate)
    result = await seedream_generate_image(request, fake_ctx)
    assert isinstance(result, SeedreamGenerateOutput)
    assert commits.await_count == count
    for call in commits.await_args_list:
        assert call.args[0].estimate.amount_usd == 0.036001
        assert call.kwargs["amount_usd"] == 0.02


def _partial_batch(
    fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch, reported: object
) -> AsyncMock:
    ledger = fake_ctx.lifespan_context["runtime"].budget_ledger
    commit = AsyncMock(wraps=ledger.commit)
    monkeypatch.setattr(ledger, "commit", commit)
    reply = SeedreamProviderResponse.model_validate(
        {
            "usage": {"generated_images": reported},
            "data": [{"url": "https://example.org/1"}, {}, {"url": "https://example.org/2"}],
        }
    )
    monkeypatch.setattr(SeedreamService, "generate", AsyncMock(return_value=(reply, None)))
    return commit


@pytest.mark.parametrize("reported", [2, 1, None, True])
async def test_sequential_batch_settles_only_consistent_generation_counts(
    reported, fake_ctx, monkeypatch
) -> None:
    _bind(monkeypatch, _LITE, "lite")
    commit = _partial_batch(fake_ctx, monkeypatch, reported)
    result = await seedream_generate_image(
        SeedreamGenerateInput(prompt="Three lamps", max_images=3, persist=False), fake_ctx
    )
    assert isinstance(result, SeedreamGenerateOutput) and len(result.artifacts) == 2
    assert commit.await_count == 1
    assert commit.await_args.args[0].estimate.amount_usd == 0.105
    assert commit.await_args.kwargs.get("amount_usd") == (0.07 if reported == 2 else None)


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("seedream-4-0-250828", "4x"),
        ("seedream-4-5-251128", "4x"),
        (_LITE, "lite"),
        ("seedream-5-0-lite-260128", "lite"),
    ],
)
async def test_batch_uses_one_matching_rate_per_output_regardless_of_reference_count(
    model, family, fake_ctx, monkeypatch
) -> None:
    _bind(monkeypatch, model, family)
    commit = _partial_batch(fake_ctx, monkeypatch, 2)
    for edits, references in product((0, 20), (0, 1, 2)):
        _catalog(model, T2ICompletion=0.01, I2ICompletion=edits / 1000)
        request = SeedreamGenerateInput(
            prompt="Three lamps", images=[_REF] * references or None, max_images=3, persist=False
        )
        mills = edits if references else 10
        preview = await seedream_generate_image(
            request.model_copy(update={"dry_run": True}), fake_ctx
        )
        assert isinstance(preview, SeedreamGenerateOutput) and preview.preview
        assert preview.preview.estimated_cost_usd == 3 * mills / 1000
        commit.reset_mock()
        result = await seedream_generate_image(request, fake_ctx)
        assert isinstance(result, SeedreamGenerateOutput) and len(result.artifacts) == 2
        assert commit.await_count == 1
        assert commit.await_args.args[0].estimate.amount_usd == 3 * mills / 1000
        assert commit.await_args.kwargs.get("amount_usd") == 2 * mills / 1000

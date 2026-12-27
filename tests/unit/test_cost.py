"""Unit tests for cost estimation logic."""

from __future__ import annotations

import json
from decimal import localcontext
from unittest.mock import patch

import pytest

from ark_mcp.tools._cost import (
    COST_PER_AUDIO_SECOND,
    COST_PER_IMAGE,
    COST_PER_VIDEO_TASK,
    COST_PER_VIDEO_TASK_2_5,
    DEFAULT_MAX_CONCURRENT,
    asr_cost,
    estimate_cost,
    log_cost_estimate,
    register_video_cost_override,
    seed_audio_cost,
)


class TestEstimateCostImage:
    """Tests for estimate_cost with image product."""

    def test_single_image(self) -> None:
        cost = estimate_cost(product="image", variations=1)
        assert cost == 0.03

    def test_multiple_images(self) -> None:
        cost = estimate_cost(product="image", variations=5)
        assert cost == round(5 * COST_PER_IMAGE, 2)

    def test_zero_variations_image(self) -> None:
        cost = estimate_cost(product="image", variations=0)
        assert cost == 0.0

    def test_large_count_images(self) -> None:
        cost = estimate_cost(product="image", variations=1000)
        assert cost == round(1000 * COST_PER_IMAGE, 2)

    def test_image_ignores_duration(self) -> None:
        cost = estimate_cost(product="image", variations=1, duration_seconds=30.0)
        assert cost == 0.03


class TestEstimateCostAudio:
    """Tests for estimate_cost with audio product."""

    def test_audio_with_duration_above_minimum(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=30.0)
        assert cost == round(30 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_clamps_to_minimum_duration(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=5.0)
        assert cost == round(10 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_clamps_zero_duration(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=0.0)
        assert cost == round(10 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_multiple_variations(self) -> None:
        cost = estimate_cost(product="audio", variations=3, duration_seconds=20.0)
        assert cost == round(3 * 20 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_zero_variations(self) -> None:
        cost = estimate_cost(product="audio", variations=0, duration_seconds=30.0)
        assert cost == 0.0

    def test_audio_exactly_minimum_duration(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=10.0)
        assert cost == round(10 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_fractional_duration(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=2.5)
        assert cost == round(10 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_just_below_minimum(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=9.9)
        assert cost == round(10 * COST_PER_AUDIO_SECOND, 2)

    def test_audio_large_duration(self) -> None:
        cost = estimate_cost(product="audio", variations=1, duration_seconds=3600.0)
        assert cost == round(3600 * COST_PER_AUDIO_SECOND, 2)


@pytest.mark.parametrize("product,seconds,amount", [("audio", 50, 0.16), ("stt", 25, 0.02)])
def test_duration_admission_rounds_decimal_cent_ties(
    product: str, seconds: int, amount: float
) -> None:
    assert estimate_cost(product=product, variations=1, duration_seconds=seconds) == amount


def test_duration_settlement_matches_exact_ratios_independent_of_decimal_settings() -> None:
    # Include every rounding residue for ASR (1/30 micro-dollar per ms) and
    # generated audio (rate in cents per minute / 6 micro-dollars per ms).
    for precision in (6, 28):
        with localcontext(prec=precision):
            for ms in (*range(1, 61), 59_999, 60_000, 60_001, 359_999):
                for cents in (5, 15, 60, 90):
                    expected = ((ms * cents + 5) // 6) / 1_000_000
                    assert seed_audio_cost(ms / 1000, rate_per_minute=cents / 100) == expected
            for ms in (*range(1, 61), 17_999_932):
                assert asr_cost(ms) == ((ms + 29) // 30) / 1_000_000


class TestEstimateCostVideo:
    """Tests for estimate_cost with video product."""

    def test_single_video_task(self) -> None:
        cost = estimate_cost(product="video", variations=1)
        assert cost == 0.07

    def test_multiple_video_tasks(self) -> None:
        cost = estimate_cost(product="video", variations=4)
        assert cost == round(4 * COST_PER_VIDEO_TASK, 2)

    def test_video_zero_variations(self) -> None:
        cost = estimate_cost(product="video", variations=0)
        assert cost == 0.0

    def test_video_ignores_duration(self) -> None:
        cost = estimate_cost(product="video", variations=1, duration_seconds=60.0)
        assert cost == 0.07

    def test_video_large_count(self) -> None:
        cost = estimate_cost(product="video", variations=500)
        assert cost == round(500 * COST_PER_VIDEO_TASK, 2)


class TestEstimateCostUnknown:
    """Tests for estimate_cost with unknown product."""

    def test_unknown_product_returns_zero(self) -> None:
        cost = estimate_cost(product="unknown", variations=10)
        assert cost == 0.0

    def test_unknown_product_with_duration_returns_zero(self) -> None:
        cost = estimate_cost(product="text", variations=5, duration_seconds=30.0)
        assert cost == 0.0

    def test_empty_product_returns_zero(self) -> None:
        cost = estimate_cost(product="", variations=1)
        assert cost == 0.0


@pytest.mark.parametrize("characters,expected", [(0, 0), (1, 0.00002), (10000, 0.2), (1000000, 20)])
def test_tts_pricing_uses_character_count_without_cent_rounding(
    characters: int, expected: float
) -> None:
    assert estimate_cost(product="tts", variations=1, characters=characters) == expected
    assert log_cost_estimate(product="tts", variations=1, characters=characters) == expected


class TestCostConstants:
    """Verify cost per unit values are reasonable."""

    def test_image_cost_is_positive(self) -> None:
        assert COST_PER_IMAGE > 0

    def test_audio_cost_per_second_is_positive(self) -> None:
        assert COST_PER_AUDIO_SECOND > 0

    def test_video_cost_is_positive(self) -> None:
        assert COST_PER_VIDEO_TASK > 0

    def test_video_more_expensive_than_image(self) -> None:
        assert COST_PER_VIDEO_TASK > COST_PER_IMAGE

    def test_default_max_concurrent_is_positive(self) -> None:
        assert DEFAULT_MAX_CONCURRENT > 0


class TestLogCostEstimate:
    """Tests for log_cost_estimate function."""

    def test_returns_same_cost_as_estimate_image(self, capsys: pytest.CaptureFixture[str]) -> None:
        cost = log_cost_estimate(product="image", variations=3)
        expected = estimate_cost(product="image", variations=3)
        assert cost == expected

    def test_returns_same_cost_as_estimate_audio(self, capsys: pytest.CaptureFixture[str]) -> None:
        cost = log_cost_estimate(product="audio", variations=2, duration_seconds=15.0)
        expected = estimate_cost(product="audio", variations=2, duration_seconds=15.0)
        assert cost == expected

    def test_returns_same_cost_as_estimate_video(self, capsys: pytest.CaptureFixture[str]) -> None:
        cost = log_cost_estimate(product="video", variations=5)
        expected = estimate_cost(product="video", variations=5)
        assert cost == expected

    def test_logs_cost_estimate_with_fields(self, capsys: pytest.CaptureFixture[str]) -> None:
        capsys.readouterr()
        log_cost_estimate(product="image", variations=2)
        captured = capsys.readouterr()
        record = json.loads(captured.err.strip())
        assert record["msg"] == "cost_estimate"
        assert record["product"] == "image"
        assert record["variations"] == 2
        assert record["estimated_cost_usd"] == round(2 * COST_PER_IMAGE, 2)

    def test_logs_audio_cost_with_duration(self, capsys: pytest.CaptureFixture[str]) -> None:
        capsys.readouterr()
        log_cost_estimate(product="audio", variations=3, duration_seconds=20.0)
        captured = capsys.readouterr()
        record = json.loads(captured.err.strip())
        assert record["msg"] == "cost_estimate"
        assert record["product"] == "audio"
        assert record["variations"] == 3
        assert record["estimated_cost_usd"] == round(3 * 20 * COST_PER_AUDIO_SECOND, 2)

    def test_logs_video_cost(self, capsys: pytest.CaptureFixture[str]) -> None:
        capsys.readouterr()
        log_cost_estimate(product="video", variations=2)
        captured = capsys.readouterr()
        record = json.loads(captured.err.strip())
        assert record["msg"] == "cost_estimate"
        assert record["product"] == "video"
        assert record["variations"] == 2
        assert record["estimated_cost_usd"] == round(2 * COST_PER_VIDEO_TASK, 2)

    def test_log_cost_estimate_calls_logger(self, capsys: pytest.CaptureFixture[str]) -> None:
        capsys.readouterr()
        with patch("ark_mcp.tools._cost.log_info") as mock_log:
            log_cost_estimate(product="image", variations=1)
            mock_log.assert_called_once_with(
                "cost_estimate",
                product="image",
                variations=1,
                estimated_cost_usd=0.03,
                price_source="builtin",
            )


class TestVideoCostByFamily:
    """Video pricing follows the registry family, not the model ID text."""

    @pytest.mark.parametrize(
        "family", ["seedance_2_5", "seedance_2_5_flash", "seedance_2_6", "seedance_2_6_flash"]
    )
    def test_custom_endpoint_uses_static_2_5_fallback(self, family: str) -> None:
        cost = estimate_cost(
            product="video", variations=1, model_id="ep-my-endpoint", video_family=family
        )
        assert cost == COST_PER_VIDEO_TASK_2_5

    def test_2_5_variations_use_the_2_5_rate(self) -> None:
        cost = estimate_cost(product="video", variations=2, video_family="seedance_2_5")
        assert cost == round(2 * COST_PER_VIDEO_TASK_2_5, 2)

    def test_2_0_family_uses_default_price_even_with_2_5_looking_id(self) -> None:
        cost = estimate_cost(
            product="video",
            variations=1,
            model_id="dreamina-seedance-2-5-lookalike",
            video_family="seedance_2",
        )
        assert cost == COST_PER_VIDEO_TASK

    @pytest.mark.parametrize(
        "family", ["seedance_2_5", "seedance_2_5_flash", "seedance_2_6", "seedance_2_6_flash"]
    )
    def test_model_override_wins_over_family(
        self, monkeypatch: pytest.MonkeyPatch, family: str
    ) -> None:
        monkeypatch.setattr("ark_mcp.tools._cost._VIDEO_COST_OVERRIDES", {})
        register_video_cost_override("ep-special", 1.23)
        cost = estimate_cost(
            product="video", variations=1, model_id="ep-special", video_family=family
        )
        assert cost == 1.23

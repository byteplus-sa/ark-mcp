"""Exercise audio admission and settlement through the real budget ledger."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from fastmcp.tools import ToolResult

from ark_mcp.config.env import get_settings
from ark_mcp.providers.modelark.pricing import PriceBook, parse_model_pricing, use_price_book
from ark_mcp.runtime import BudgetExceededError, CostEstimate, get_principal, get_runtime
from ark_mcp.tools.seed_audio_generate import (
    SeedAudioGenerateInput,
    SeedAudioGenerateOutput,
    seed_audio_generate,
)
from ark_mcp.tools.seed_tts_generate import SeedTtsGenerateInput, seed_tts_generate
from ark_mcp.tools.speech_to_text import (
    AsrAudioInput,
    SpeechToTextInput,
    SpeechToTextOutput,
    speech_to_text,
)
from tests.fixtures.fake_context import FakeContext

_SPEECH = "https://voice.test.example.com/api/v3"
_ARK = "https://ark.test.example.com/api/v3/contents/generations"
_VIDEO = "https://media.example.com/input.mp4"
_AUDIO = "https://media.example.com/audio.wav"


@pytest.fixture(autouse=True)
def daily_limit(test_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAILY_BUDGET_USD", "10")
    get_settings.cache_clear()
    monkeypatch.setattr(get_settings(), "seed_speech_asr_poll_interval_seconds", 0)


async def assert_charged(ctx: FakeContext, microdollars: int) -> None:
    """Check the exact amount by admitting the remaining balance and no more."""
    ledger = get_runtime(ctx).budget_ledger
    owner = get_principal(ctx)
    remaining = 10_000_000 - microdollars
    with pytest.raises(BudgetExceededError):
        await ledger.reserve(owner, CostEstimate("audio", (remaining + 1) / 1_000_000))
    await ledger.reserve(owner, CostEstimate("audio", remaining / 1_000_000))


@respx.mock
async def test_seed_audio_variations_settle_independently_before_delivery(
    fake_ctx: FakeContext,
) -> None:
    # The final call returns billable usage but no deliverable output.
    durations = [3.0001, None, True, "invalid", 60]
    route = respx.post(f"{_SPEECH}/tts/create")
    route.side_effect = [
        httpx.Response(
            200,
            json={
                "duration": 2,
                "original_duration": value,
                "url": _AUDIO if value != 60 else None,
            },
        )
        for value in durations
    ]
    result = await seed_audio_generate(
        SeedAudioGenerateInput(text_prompt="Short sound", variations=5, persist=False), fake_ctx
    )
    assert isinstance(result, SeedAudioGenerateOutput)
    assert result.summary and result.summary.succeeded == 4
    await assert_charged(fake_ctx, 7_501 + 3 * 50_000 + 150_000)


@respx.mock
async def test_audio_variations_reserve_each_prompt_as_a_single_call(
    fake_ctx: FakeContext, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts = ["Rain. Max duration: 50 seconds", "Wind. Max duration: 30 seconds", "Waves"]
    respx.post(f"{_SPEECH}/tts/create").respond(200, json={"url": _AUDIO, "duration": 2})
    result = await seed_audio_generate(
        SeedAudioGenerateInput(variations=3, variation_prompts=prompts, persist=False), fake_ctx
    )
    assert isinstance(result, SeedAudioGenerateOutput)
    assert result.summary and result.summary.succeeded == 3
    await assert_charged(fake_ctx, 160_000 + 90_000 + 50_000)
    records = map(json.loads, capsys.readouterr().err.splitlines())
    assert [r["estimated_cost_usd"] for r in records if r["msg"] == "cost_estimate"] == [0.30]


@pytest.mark.parametrize(
    "fields,duration,charge",
    [
        ({"text_prompt": "Rain"}, 3750, 9375),
        ({"text_prompt": "Rain", "reference_video": _VIDEO}, 60_000, 900_000),
        ({"dubbing_video": _VIDEO, "dubbing_config": {"target_language": "fr"}}, 60_000, 600_000),
        ({"text_prompt": "Split", "separate_audio": _AUDIO}, 30_001, 25_001),
        ({"text_prompt": "Split", "separate_audio": _AUDIO}, 2_160_000, 1_800_000),
        ({"text_prompt": "Split", "separate_audio": _AUDIO}, 2_160_001, 50_000),
        ({"text_prompt": "Rain"}, 360_000, 900_000),
        ({"text_prompt": "Rain"}, 360_001, 50_000),
        ({"text_prompt": "Rain"}, None, 50_000),
        ({"text_prompt": "Rain"}, 0, 50_000),
        ({"text_prompt": "Rain"}, True, 50_000),
        ({"text_prompt": "Rain"}, "invalid", 50_000),
    ],
)
@respx.mock
async def test_modelark_uses_aggregate_original_duration_once(
    fake_ctx: FakeContext, fields: dict[str, object], duration: object, charge: int
) -> None:
    tracks = 3 if "separate_audio" in fields else 1
    respx.post(_ARK).respond(
        200,
        json={
            "id": "test",
            "content": {"audios": [{"url": _AUDIO}] * tracks},
            "usage": {"duration_ms": duration, "final_duration_ms": 1500},
        },
    )
    request = SeedAudioGenerateInput.model_validate(
        {"model": "dola-seed-audio-1-5-261128", "persist": False, **fields}
    )
    result = await seed_audio_generate(request, fake_ctx)
    assert isinstance(result, SeedAudioGenerateOutput)
    assert result.duration_seconds == 1.5
    maximum = 2_160_000 if "separate_audio" in fields else 360_000
    valid = type(duration) is int and 0 < duration <= maximum
    assert result.billing_duration_seconds == (duration / 1000 if valid else None)
    assert result.audio_tracks and len(result.audio_tracks) == tracks
    await assert_charged(fake_ctx, charge)


@pytest.mark.parametrize(
    "fields,catalog,charge",
    [
        ({"text_prompt": "Rain"}, "fresh", 61_000),
        ({"text_prompt": "Rain", "reference_video": _VIDEO}, "fresh", 304_000),
        (
            {"dubbing_video": _VIDEO, "dubbing_config": {"target_language": "fr"}},
            "fresh",
            222_000,
        ),
        ({"text_prompt": "Split", "separate_audio": _AUDIO}, "fresh", 0),
        ({"text_prompt": "Rain"}, "wrong_unit", 150_000),
        ({"text_prompt": "Rain"}, "stale", 150_000),
        ({"text_prompt": "Rain"}, "conflict", 150_000),
    ],
)
@respx.mock
async def test_modelark_snapshots_the_matching_audio_rate_before_submission(
    fake_ctx: FakeContext, fields: dict[str, object], catalog: str, charge: int
) -> None:
    now = 0
    book = PriceBook(clock=lambda: now)
    rates = {
        "Inference": 1,
        "AudioCompletion": 0.061,
        "AudioV2ACompletion": 0.304,
        "AudioDubbingCompletion": 0.222,
        "AudioEditCompletion": 0,
    }
    name = "dola-seed-audio-1-5"
    unit = "Piece" if catalog == "wrong_unit" else "Minute"
    extra_unit = "Minute" if catalog == "conflict" else "Piece"
    pricing = parse_model_pricing(
        {
            "FoundationModelName": name,
            "State": "Available",
            "ChargeItems": [{"Type": "AudioCompletion", "Price": 0.08, "UnitCode": extra_unit}]
            + [
                {"Type": key, "Price": rate, "OriginalPrice": 1, "UnitCode": unit}
                for key, rate in rates.items()
            ],
        }
    )
    book.update({name: pricing}, max_age_seconds=60)
    if catalog == "stale":
        now = 61

    def finish(request: httpx.Request) -> httpx.Response:
        book.clear()
        return httpx.Response(
            200,
            json={
                "id": "test",
                "content": {"audios": [{"url": _AUDIO}]},
                "usage": {"duration_ms": 60_000},
            },
        )

    respx.post(_ARK).mock(side_effect=finish)
    request = SeedAudioGenerateInput.model_validate(
        {"model": f"{name}-261128", "persist": False, **fields}
    )
    with use_price_book(book):
        assert isinstance(await seed_audio_generate(request, fake_ctx), SeedAudioGenerateOutput)
    await assert_charged(fake_ctx, charge)


@respx.mock
async def test_denied_tos_dub_releases_reservation_without_retry(fake_ctx: FakeContext) -> None:
    source = "tos://test-bucket/private-video.mp4"
    route = respx.post(_ARK).respond(
        403, json={"error": {"code": "AccessDenied", "message": f"Access denied for {source}"}}
    )
    request = SeedAudioGenerateInput.model_validate(
        {
            "model": "dola-seed-audio-1-5-261128",
            "dubbing_video": source,
            "dubbing_config": {"target_language": "fr"},
            "persist": False,
        }
    )
    result = await seed_audio_generate(request, fake_ctx)
    assert route.call_count == 1
    assert isinstance(result, ToolResult) and result.is_error
    assert "AccessDenied" in str(result.content) and source not in str(result.content)
    await assert_charged(fake_ctx, 0)


@pytest.mark.parametrize(
    "duration,charge",
    [("60000", 2000), (31, 2), (True, 10_000), (0, 10_000), (18_000_001, 10_000)],
)
@respx.mock
async def test_asr_uses_reported_milliseconds_or_retains_estimate(
    fake_ctx: FakeContext, duration: object, charge: int
) -> None:
    respx.post(f"{_SPEECH}/auc/bigmodel/submit").respond(200, json={})
    respx.post(f"{_SPEECH}/auc/bigmodel/query").respond(
        200,
        headers={"x-api-status-code": "20000000"},
        json={"result": {"text": "hello", "additions": {"duration": duration}}},
    )
    result = await speech_to_text(
        SpeechToTextInput(audio=AsrAudioInput(audio_data="YQ==", audio_format="wav")), fake_ctx
    )
    assert isinstance(result, SpeechToTextOutput) and result.result.text == "hello"
    await assert_charged(fake_ctx, charge)


def assert_asr_recovery(
    result: ToolResult, ctx: FakeContext, request_id: str, *, submitted: bool
) -> None:
    for message in (str(result.content), " ".join(ctx.messages)):
        assert f"request_id={request_id}" in message
        assert "safe to retry" not in message.lower()
        assert "do not resubmit" in message.lower()
        if submitted:
            assert "provider accepted" in message.lower()


@pytest.mark.parametrize(
    "submit_status,query_status,api_status,uncertain",
    [
        (400, None, None, False),
        (503, None, None, True),
        (200, 503, None, True),
        (200, 500, "55000000", True),  # HTTP failure with only a header diagnostic.
        (200, 200, "45000081", True),  # The same ASR task can still return a transcript.
        (200, 200, "45000001", True),  # An invalid query does not reject the audio.
        (200, 200, "45000151", False),  # Explicitly rejected audio format.
        (200, None, "45000151", False),
        (200, None, "malformed-header", True),
        (200, None, "45000081", True),  # A submit timeout cannot confirm rejection.
        (200, None, "55000000", True),
        (200, 200, "20000003", False),
        (200, 200, "45000002", False),
        (200, 200, "55001010", False),  # ASR explicitly stopped the task.
        (200, 200, "55000001", True),  # ASR could not read the result.
        (200, 200, "55000031", True),  # Server busy during a poll.
        (200, 200, "20000000", True),  # Success with a malformed transcript.
        (200, 200, None, True),
        (200, 403, None, True),
    ],
)
@respx.mock
async def test_asr_retains_estimate_only_for_unresolved_submissions(
    fake_ctx: FakeContext,
    submit_status: int,
    query_status: int | None,
    api_status: str | None,
    uncertain: bool,
) -> None:
    headers = {"x-api-status-code": api_status} if api_status else {}
    submit = respx.post(f"{_SPEECH}/auc/bigmodel/submit").respond(
        submit_status,
        headers={} if query_status else {**headers, "X-Tt-Logid": "submit-log"},
        json={},
    )
    if query_status:
        query = respx.post(f"{_SPEECH}/auc/bigmodel/query").respond(
            query_status,
            headers={**headers, "Retry-After": "0", "X-Tt-Logid": "poll-log"},
            json={},
        )
    result = await speech_to_text(
        SpeechToTextInput(audio=AsrAudioInput(audio_data="YQ==", audio_format="wav")), fake_ctx
    )
    assert isinstance(result, ToolResult) and result.is_error
    assert submit.call_count == 1
    if query_status:
        transient = query_status in {500, 503} or api_status in {"45000081", "55000031"}
        assert query.call_count == (3 if transient else 1)
    assert "malformed-header" not in str(result.content)
    if uncertain:
        assert "ambiguous_completion=True" in str(result.content)
        assert "retryable=False" in str(result.content)
        original_id = submit.calls.last.request.headers["X-Api-Request-Id"]
        assert_asr_recovery(result, fake_ctx, original_id, submitted=query_status is not None)
        if query_status in {500, 503}:
            assert f"http_status={query_status}" in str(result.content)
            assert "log_id=poll-log" in str(result.content)
        if api_status in {"45000081", "55000000"}:
            assert f"code={api_status}" in str(result.content)
    await assert_charged(fake_ctx, 10_000 if uncertain else 0)


@pytest.mark.parametrize(
    "body,code,charge",
    [
        (b'{"data":' + b"[" * 2000 + b"0" + b"]" * 2000 + b"}", "INVALID_RESPONSE", 50_000),
        (b'{"error":true,"data":"private-audio"}', "INVALID_RESPONSE", 50_000),
        (b'{"error":{"code":"Rejected"},"data":"private-audio"}', "Rejected", 0),
    ],
    ids=["excessive-depth", "malformed-error", "provider-rejection"],
)
@respx.mock
async def test_audio_rejection_requires_a_recognized_error_envelope(
    fake_ctx: FakeContext, body: bytes, code: str, charge: int
) -> None:
    route = respx.post(_ARK).respond(200, content=body)
    result = await seed_audio_generate(
        SeedAudioGenerateInput(
            model="dola-seed-audio-1-5-261128", text_prompt="Rain", persist=False
        ),
        fake_ctx,
    )
    assert isinstance(result, ToolResult) and result.is_error and route.call_count == 1
    assert f"code={code}" in str(result.content)
    assert "private-audio" not in str(result.content) + str(fake_ctx.messages)
    await assert_charged(fake_ctx, charge)


@pytest.mark.parametrize("failure", ["submit-gzip", "poll-gzip", "poll-json", "poll-timeout"])
@respx.mock
async def test_asr_unreadable_response_keeps_charge_without_leaking_or_resubmitting(
    fake_ctx: FakeContext, failure: str
) -> None:
    def unreadable(_request: httpx.Request) -> httpx.Response:
        headers = {"x-api-status-code": "20000000"}
        if failure == "poll-timeout":
            raise httpx.ReadTimeout("private-audio", request=_request)
        if failure == "poll-json":
            return httpx.Response(200, headers=headers, content=b'{"result":{"text":"private-audio')
        return httpx.Response(
            200,
            headers={**headers, "Content-Encoding": "gzip"},
            stream=httpx.ByteStream(b"private-audio"),
        )

    submit = respx.post(f"{_SPEECH}/auc/bigmodel/submit")
    if failure == "submit-gzip":
        submit.mock(side_effect=unreadable)
    else:
        submit.respond(200, json={})
        query = respx.post(f"{_SPEECH}/auc/bigmodel/query").mock(side_effect=unreadable)

    result = await speech_to_text(
        SpeechToTextInput(audio=AsrAudioInput(audio_data="YQ==", audio_format="wav")), fake_ctx
    )
    assert isinstance(result, ToolResult) and result.is_error
    assert submit.call_count == 1
    assert "ambiguous_completion=True" in str(result.content)
    assert "retryable=False" in str(result.content)
    assert "private-audio" not in str(result.content) + str(fake_ctx.messages)
    original_id = submit.calls.last.request.headers["X-Api-Request-Id"]
    assert_asr_recovery(result, fake_ctx, original_id, submitted=failure.startswith("poll-"))
    if failure == "poll-timeout":
        assert query.call_count == 3
        assert "code=TIMEOUT" in str(result.content)
    if failure == "poll-json":
        assert "INVALID_RESPONSE" in str(result.content)
    await assert_charged(fake_ctx, 10_000)


@respx.mock
async def test_tts_counts_chinese_ideographs_twice_before_dispatch(fake_ctx: FakeContext) -> None:
    ssml = "<speak>中𠀀 AΩ!</speak>"
    units = len(ssml) + 2
    ledger = get_runtime(fake_ctx).budget_ledger
    principal = get_principal(fake_ctx)
    await ledger.reserve(principal, CostEstimate("tts", (10_000_000 - units * 20) / 1_000_000))
    extra = await ledger.reserve(principal, CostEstimate("tts", 0.000001))
    request = SeedTtsGenerateInput(voice_id="test-voice", ssml=ssml)
    with pytest.raises(BudgetExceededError):
        await seed_tts_generate(request, fake_ctx)
    assert not respx.calls
    await ledger.release(extra)
    route = respx.post(f"{_SPEECH}/text-to-speech/test-voice/streaming").respond(400, json={})
    await seed_tts_generate(request, fake_ctx)
    assert route.call_count == 1

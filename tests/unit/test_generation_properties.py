"""History-derived laws for the generation and understanding tools.

The products below exercise finite option spaces and equivalence classes.
They make no provider calls and do not consume live quota.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from itertools import product
from pathlib import Path
from unittest.mock import AsyncMock, call

import httpx
import pytest
from pydantic import ValidationError

from ark_mcp.config.env import get_settings
from ark_mcp.config.model_capabilities import CapabilityRegistry, refresh_capability_registry
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.providers.modelark.client import ModelArkGateway
from ark_mcp.providers.modelark.generation_tasks import GenerationTaskService, task_timestamp
from ark_mcp.providers.modelark.schemas import (
    ChatCompletionProviderResponse,
    GenerationTaskListResponse,
    GenerationTaskResponse,
    SeedreamProviderResponse,
)
from ark_mcp.providers.modelark.seedance import SeedanceService
from ark_mcp.providers.modelark.seedance_queue import queue_info
from ark_mcp.providers.modelark.seedream import SeedreamService
from ark_mcp.providers.modelark.understanding import SeedUnderstandingService
from ark_mcp.providers.seed_speech.schemas import (
    SeedAudioProviderRequest,
    SeedAudioProviderResponse,
)
from ark_mcp.providers.seed_speech.seed_audio import SeedAudioService
from ark_mcp.runtime import close_runtime_services, create_runtime_services
from ark_mcp.tools._capability_checks import check_image_request, check_video_request
from ark_mcp.tools._cost import register_video_cost_override
from ark_mcp.tools._generation_tasks_shared import build_gen_task
from ark_mcp.tools._seedance_shared import build_seedance_request, media_payloads, parse_created_at
from ark_mcp.tools._seedream_shared import build_seedream_request, generation_metadata
from ark_mcp.tools._understanding_shared import UnderstandingResponseFormat, _check_json
from ark_mcp.tools.gen_task_list import GenTaskListInput, _fetch_slice
from ark_mcp.tools.seed_audio_generate import SeedAudioGenerateInput, seed_audio_generate
from ark_mcp.tools.seed_audio_understand import SeedAudioUnderstandInput
from ark_mcp.tools.seed_understand import (
    SeedUnderstandInput,
    UnderstandingImageInput,
    seed_understand,
)
from ark_mcp.tools.seedance_create_task import SeedanceCreateTaskInput, seedance_create_task
from ark_mcp.tools.seedream_generate_image import SeedreamGenerateInput, seedream_generate_image
from tests.fixtures.fake_context import FakeContext

_VIDEO_REFERENCE_LIMITS = {
    "seedance_2_5": (30, 10, 10),
    "seedance_2_5_flash": (10, 5, 5),
    "seedance_2_6": (30, 10, 10),
    "seedance_2_6_flash": (10, 5, 5),
    "standard": (9, 3, 3),
}


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> CapabilityRegistry:
    """Bind synthetic endpoints to test family rules independently of ID spellings."""
    for product_name, families in (
        ("SEEDANCE", list(_VIDEO_REFERENCE_LIMITS)),
        ("SEEDREAM", ["seedream_5_5", "pro"]),
    ):
        bindings = [{"model_id": f"ep-{family}", "family": family} for family in families]
        monkeypatch.setenv(f"{product_name}_DEFAULT_MODEL", bindings[0]["model_id"])
        monkeypatch.setenv(f"{product_name}_MODEL_BINDINGS", json.dumps(bindings))
    monkeypatch.setenv("SEEDREAM_PROMPT_OPTIMIZATION_MODE", "standard")
    monkeypatch.setenv("BYTEPLUS_MODELARK_API_KEY", "test-modelark")
    get_settings.cache_clear()
    return refresh_capability_registry()


def test_video_task_type_cartesian_product() -> None:
    """ae985ba, e5c2db2. Only edit/extend require a source video and adaptive ratio."""
    for mode, ratio, duration, video in product(
        [None, "auto", "reference", "edit", "extend"],
        [None, "adaptive", "16:9"],
        [None, -1, 4, 30],
        [False, True],
    ):
        options = dict(
            prompt="x",
            omni_reference_task_type=mode,
            ratio=ratio,
            duration=duration,
            videos=["asset://video"] if video else [],
        )
        valid = mode not in ("edit", "extend") or (
            video and ratio != "16:9" and (mode == "extend" or duration in (None, -1))
        )
        if valid:
            SeedanceCreateTaskInput.model_validate(options)
        else:
            with pytest.raises(ValidationError):
                SeedanceCreateTaskInput.model_validate(options)


def test_reference_limits_and_audio_only_follow_family(models: CapabilityRegistry) -> None:
    """b751e3d, 8eb9395, cbf7eac. Probe both sides of every per-media limit."""
    for model, bounds in _VIDEO_REFERENCE_LIMITS.items():
        caps = models.get_video_capabilities(f"ep-{model}")
        for field, maximum in zip(("images", "videos", "audios"), bounds, strict=True):
            for count in range(maximum - 1, maximum + 2):
                try:
                    request = SeedanceCreateTaskInput.model_validate(
                        {field: ["asset://ref"] * count}
                    )
                except ValidationError:
                    assert count > maximum
                else:
                    allowed = count <= maximum and (field != "audios" or model != "standard")
                    assert bool(check_video_request(request, caps)) != allowed


def test_draft_reuse_rejects_even_false_flags_and_independent_prompts() -> None:
    """dfd231e, 82cde37. A final render cannot silently discard supplied inputs."""
    for field, value in (
        ("draft", False),
        ("draft", True),
        ("generate_audio", False),
        ("duration", -1),
        ("ratio", "adaptive"),
        ("omni_reference_task_type", "auto"),
        ("prompt", "x"),
        ("variation_prompts", ["x"]),
        ("variations", 2),
        *((field, ["asset://ref"]) for field in ("images", "videos", "audios")),
    ):
        with pytest.raises(ValidationError):
            SeedanceCreateTaskInput.model_validate({"draft_task_id": "draft", field: value})


def test_draft_and_queue_times_are_timezone_invariant() -> None:
    """dfd231e, 8eb9395. Every representation keeps the same instant at cutover."""
    boundary = datetime(2026, 10, 28, 2, tzinfo=UTC)
    for seconds in (-1, 0, 1):
        instant = boundary + timedelta(seconds=seconds)
        epoch = int(instant.timestamp())
        assert task_timestamp(epoch) == task_timestamp(str(epoch))
        values = [epoch, str(epoch), instant.replace(tzinfo=None).isoformat()]
        values.extend(
            instant.astimezone(timezone(timedelta(hours=offset))).isoformat()
            for offset in range(-12, 15)
        )
        for value in values:
            assert parse_created_at(value) == instant
            task = GenerationTaskResponse(id="t", status="queued", created_at=value)
            info = queue_info(task, now=instant + timedelta(seconds=90))
            assert info is not None and info.queued_seconds == 90
            assert datetime.fromisoformat(info.expires_at) == instant + timedelta(days=2)


def test_corrupt_times_do_not_hide_running_tasks() -> None:
    for raw in (None, "bad", "NaN", "1e999", 10**100, -(10**100)):
        assert parse_created_at(raw) is None
        task = GenerationTaskResponse(id="t", status="running", created_at=raw, updated_at=raw)
        result = build_gen_task(task, family="seedance_2_5", outputs=[])
        assert result.queue is not None and result.queue.expires_at is None
    for epoch in (10**100, -(10**100)):
        created_at = SeedreamService.get_created_at(SeedreamProviderResponse(created=epoch))
        assert datetime.fromisoformat(created_at).tzinfo is not None
    for created in ("9999-12-31T23:59:59Z", 0):
        task = GenerationTaskResponse(
            id="t", status="running", created_at=created, execution_expires_after=10**20
        )
        assert queue_info(task).expires_at is None


def test_task_settings_precedence_includes_false_and_zero() -> None:
    """d8934e7. Absent and null fields defer to nested values, zero and false win."""
    for name, nested, top in (
        ("priority", 7, 0),
        ("resolution", "480p", "4k"),
        ("generate_audio", True, False),
        ("return_last_frame", True, False),
    ):
        for override in ({}, {name: None}, {name: top}):
            task = GenerationTaskResponse(
                id="t", status="queued", content={name: nested}, **override
            )
            result = build_gen_task(task, family="seedance_2_5", outputs=[])
            assert getattr(result.settings, name) == (nested if override.get(name) is None else top)


def test_prompt_bounds_include_markup_and_each_override() -> None:
    """8a7fe5c, 46baa3b, bc0ea06. Count Unicode characters, including edit markup."""
    for model, maximum, edit in (
        (SeedanceCreateTaskInput, 32000, {}),
        (SeedreamGenerateInput, 4000, {}),
        (
            SeedreamGenerateInput,
            4000,
            {"images": [{"kind": "url", "url": "asset://ref"}], "point": {"x": 0, "y": 999}},
        ),
    ):
        limit = maximum - (len("Image 1<point>0 999</point> ") if edit else 0)
        for field, size in product(("prompt", "variation_prompts"), (0, 1, limit, limit + 1)):
            prompt = "🌱" * size
            payload = {**edit, field: prompt if field == "prompt" else [prompt]}
            if 1 <= size <= limit:
                model.model_validate(payload)
            else:
                with pytest.raises(ValidationError):
                    model.model_validate(payload)


async def test_variation_previews_preserve_prompts_prices_and_redact_references(
    models: CapabilityRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0a53f3f, 63d971e, 68a3ea5, e09048e. Match submitted media order and URI lengths."""
    monkeypatch.setattr("ark_mcp.tools._cost._VIDEO_COST_OVERRIDES", {})
    register_video_cost_override("ep-seedance_2_5", 1.23)
    for count, mime in product(range(1, 6), (None, "image/jpeg")):
        inline = {"kind": "base64", "mime_type": mime, "data": "YWJj" * count}
        audio = {"kind": "base64", "data": "YWJj"}
        url = "hTtPs://cdn.example.org/private?signature=hidden"
        prompts = [f"take {n}" for n in range(count)]
        video = SeedanceCreateTaskInput.model_validate(
            dict(
                prompt="unused",
                dry_run=True,
                variations=count,
                variation_prompts=prompts,
                images=[inline, url],
                audios=[audio],
                videos=["asset://v"],
            )
        )
        media = media_payloads(video)
        output = (await seedance_create_task(video, FakeContext())).preview
        assert output.estimated_cost_usd == round(count * 1.23, 2)
        src = f"data:{mime or 'image/png'};base64,{inline['data']}"
        sound = "data:audio/mpeg;base64,YWJj"
        real = SeedanceService.build_content(images=media.images, audios=media.audios)
        assert real[0].image_url == {"url": src} and real[-1].audio_url == {"url": sound}
        for prompt, body in zip(prompts, output.requests, strict=True):
            text, image, link, clip, voice = body["content"]
            assert text["text"] == prompt
            assert image["image_url"]["url"] == f"<base64: {len(src)} bytes>"
            assert link["image_url"]["url"] == "https://cdn.example.org"
            assert clip["video_url"]["url"] == "asset://v"
            assert voice["audio_url"]["url"] == f"<base64: {len(sound)} bytes>"
        request = SeedreamGenerateInput.model_validate(
            dict(
                variations=count,
                variation_prompts=prompts,
                images=[inline],
                safety_identifier="private",
                seed=0,
                dry_run=True,
            )
        )
        image_caps = models.get_image_capabilities()
        preview = (await seedream_generate_image(request, FakeContext())).preview
        for index, body in enumerate(preview.requests):
            assert body["prompt"] == prompts[index] and body["seed"] == index
            assert body["image"] == f"<base64: {len(src)} bytes>"
            assert body["safety_identifier"] == "[REDACTED]"
        actual = build_seedream_request(request, image_caps, [inline], prompt=prompts[0], seed=0)
        assert actual.image == src and actual.safety_identifier == "private"
        metadata = generation_metadata(SeedreamProviderResponse(), actual, "r")
        assert "YWJj" not in metadata.model_dump_json()


def test_seedream_family_options(models: CapabilityRegistry) -> None:
    """0848571, 82cde37, ea5d6fa, d2d108d. Explicit supported options override defaults."""
    for family, mode, background, fmt in product(
        ("seedream_5_5", "pro"),
        (None, "fast", "standard"),
        (None, "transparent"),
        (None, "png", "jpeg"),
    ):
        caps = models.get_image_capabilities(f"ep-{family}")
        request = SeedreamGenerateInput(
            prompt="x", prompt_optimization=mode, background=background, output_format=fmt
        )
        invalid = (family == "seedream_5_5" and mode == "fast") or (
            background == "transparent" and (fmt == "jpeg" or family == "pro")
        )
        assert bool(check_image_request(request, caps)) == invalid
        if not invalid:
            body = build_seedream_request(request, caps, None, prompt="x", seed=None)
            expected = mode or ("standard" if family == "pro" else None)
            assert body.optimize_prompt_options == ({"mode": expected} if expected else None)


async def test_invalid_success_payloads_preserve_mutation_uncertainty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5bd0821. Never retry or report untrusted validation payloads as normal results."""
    gateway = ModelArkGateway()
    seedance = SeedanceService(gateway)
    seedream = SeedreamService(gateway)
    for body in (None, [], {"id": ""}, {"id": ["private"], "data": "private"}):
        response = httpx.Response(200, json=body)
        monkeypatch.setattr(gateway, "post", AsyncMock(return_value=response))
        with pytest.raises(ProviderError) as exc:
            await seedance.create_task(seedance.build_request(model="ep", content=[]))
        assert exc.value.code == "INVALID_RESPONSE" and exc.value.ambiguous_completion
        assert not exc.value.retryable and "private" not in exc.value.message
        if body != {"id": ""}:
            with pytest.raises(ProviderError) as exc:
                await seedream.generate(seedream.build_request(model="ep", prompt="x"))
            assert exc.value.ambiguous_completion and not exc.value.retryable
    for body in ([], {"id": "different"}):
        monkeypatch.setattr(gateway, "get", AsyncMock(return_value=httpx.Response(200, json=body)))
        with pytest.raises(ProviderError) as exc:
            await GenerationTaskService(gateway).get_task("requested")
        assert exc.value.code == "INVALID_RESPONSE" and not exc.value.ambiguous_completion


async def test_owned_pagination_accepts_short_pages_and_stops_if_repeated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """551e05b. Each continuing page must discover at least one new owned task."""
    service = GenerationTaskService()
    for size in (1, 7, 99):
        requested = [f"t{i}" for i in range(size + 1)]
        items = [GenerationTaskResponse(id=i) for i in requested[:-1]]
        if size == 99:
            items.append(items[0])  # A full page with a duplicate and one missing ID.
        page = GenerationTaskListResponse(data=items, has_more=True)
        last = GenerationTaskListResponse(
            data=[GenerationTaskResponse(id=requested[-1])], has_more=False
        )
        for terminal in (last, page):
            # A third call would exhaust the finite provider fixture.
            monkeypatch.setattr(
                service, "list_tasks", AsyncMock(side_effect=[(page, None), (terminal, None)])
            )
            found = await _fetch_slice(service, GenTaskListInput(), requested)
            assert set(found) == set(requested if terminal is last else requested[:-1])


def test_video_task_estimates_add_up_even_for_subcent_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """63d971e. A preview and the individual reservations must price the same tasks."""
    from decimal import Decimal

    from ark_mcp.tools._cost import estimate_cost

    monkeypatch.setattr("ark_mcp.tools._cost._VIDEO_COST_OVERRIDES", {})
    for invalid in (False, True, -1, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            register_video_cost_override("ep", invalid)
    for rate, count in product((1.23, 0.35, 0.004, 0.0000002, 0.0), range(1, 6)):
        register_video_cost_override("ep", rate)
        cost = estimate_cost(product="video", variations=count, model_id="ep")
        assert Decimal(str(cost)) == count * Decimal(str(rate))


async def test_malformed_billable_completions_cannot_be_mistaken_for_free_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    gateway = ModelArkGateway()
    service = SeedUnderstandingService(gateway)
    request = service.build_request(model="ep", prompt="test")
    for body in ([], {"error": {"code": "private"}}, {"choices": "private"}, None):
        monkeypatch.setattr(gateway, "post", AsyncMock(return_value=httpx.Response(200, json=body)))
        with pytest.raises(ProviderError) as exc:
            await service.generate(request)
        assert exc.value.ambiguous_completion and not exc.value.retryable
        assert "private" not in exc.value.message


async def test_batch_bodies_match_independent_requests(
    models: CapabilityRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reusing references cannot mix prompts, per-image seeds, or video roles."""
    runtime = await create_runtime_services(
        get_settings().model_copy(update={"artifact_dir": str(tmp_path)})
    )
    ctx = FakeContext(lifespan_context={"runtime": runtime})
    inline = {"kind": "base64", "data": "YWJj"}
    prompts = ["a", "b", "a"]
    common = dict(variations=3, variation_prompts=prompts, images=[inline])
    image = SeedreamGenerateInput.model_validate(dict(**common, seed=2147483647, persist=False))
    video = SeedanceCreateTaskInput.model_validate(
        dict(**common, audios=[inline], videos=["https://example.org/v"])
    )
    generate = AsyncMock(
        return_value=(
            SeedreamProviderResponse.model_validate({"data": [{"url": "https://example.org/i"}]}),
            "r",
        )
    )
    submit = AsyncMock(side_effect=[(f"task-{i}", f"request-{i}") for i in range(3)])
    monkeypatch.setattr(SeedreamService, "generate", generate)
    monkeypatch.setattr(SeedanceService, "create_task", submit)
    try:
        images = await seedream_generate_image(image, ctx)
        videos = await seedance_create_task(video, ctx)
    finally:
        await close_runtime_services(runtime)
    seeds = [2147483647, 0, 1]
    assert [m.seed for m in images.generations] == seeds
    assert videos.submitted == 3
    image_caps = models.get_image_capabilities()
    video_caps = models.resolve_video_model(None)
    media = media_payloads(video)
    generate.assert_has_awaits(
        [
            call(build_seedream_request(image, image_caps, [inline], prompt=prompt, seed=seed))
            for prompt, seed in zip(prompts, seeds, strict=True)
        ],
        any_order=True,
    )
    submit.assert_has_awaits(
        [
            call(build_seedance_request(video, video_caps, media, prompt=prompt))
            for prompt in prompts
        ],
        any_order=True,
    )


async def test_audio_batch_reports_every_failure_without_echoing_private_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BYTEPLUS_SEED_SPEECH_API_KEY", "test-speech")
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path))
    prompts = ["ok", "empty", "inline", "unexpected", "timeout"]
    ids: dict[str, str] = {}

    async def generate(
        self: SeedAudioService, request: SeedAudioProviderRequest, *, request_id: str
    ) -> tuple[SeedAudioProviderResponse, str]:
        prompt = request.text_prompt
        ids[prompt] = request_id
        if prompt == "unexpected":
            raise RuntimeError("private diagnostics")
        if prompt == "timeout":
            raise ProviderError(
                NormalizedProviderError(
                    provider="seed-speech",
                    operation="generate_audio",
                    code="TIMEOUT",
                    request_id=request_id,
                    message="timeout",
                    retryable=False,
                    ambiguous_completion=True,
                )
            )
        return SeedAudioProviderResponse(
            url="https://example.org/a" if prompt == "ok" else None,
            audio="YWJj" if prompt == "inline" else None,
        ), prompt

    monkeypatch.setattr(SeedAudioService, "generate", generate)
    runtime = await create_runtime_services(get_settings())
    try:
        output = await seed_audio_generate(
            SeedAudioGenerateInput(variations=5, variation_prompts=prompts, persist=False),
            FakeContext(lifespan_context={"runtime": runtime}),
        )
    finally:
        await close_runtime_services(runtime)
    summary = output.summary
    assert (summary.succeeded, summary.failed) == (1, 4)
    assert [item.error.code if item.error else None for item in summary.variations] == [
        None,
        "NO_DELIVERABLE_OUTPUT",
        "NO_DELIVERABLE_OUTPUT",
        "UNEXPECTED_ERROR",
        "TIMEOUT",
    ]
    assert len(set(ids.values())) == len(prompts)
    assert "private diagnostics" not in summary.model_dump_json()
    timeout = summary.variations[-1].error
    assert timeout.ambiguous_completion and not timeout.retryable
    assert timeout.request_id == ids["timeout"]


async def test_seed_audio_format_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1e4a2dc. Each service closes once, including on the parallel delivery path."""
    closed = []
    close = SeedAudioService.close

    async def track_close(service: SeedAudioService) -> None:
        await close(service)
        closed.append(service)

    monkeypatch.setattr(SeedAudioService, "close", track_close)
    monkeypatch.setenv("BYTEPLUS_SEED_SPEECH_API_KEY", "test-speech")
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path))
    response = SeedAudioProviderResponse(audio="YWJj", url="https://example.org/audio")
    generate = AsyncMock(return_value=(response, None))
    monkeypatch.setattr(SeedAudioService, "generate", generate)
    runtime = await create_runtime_services(get_settings())
    ctx = FakeContext(lifespan_context={"runtime": runtime})
    types = {"wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg", "pcm": "audio/pcm"}
    try:
        for fmt, count, persist in product(types, (1, 2), (False, True)):
            request = SeedAudioGenerateInput.model_validate(
                dict(text_prompt="test", variations=count, output={"format": fmt}, persist=persist)
            )
            previous = len(closed)
            output = await seed_audio_generate(request, ctx)
            assert len(closed) == previous + 1 and closed[-1] not in closed[:-1]
            assert generate.await_args.args[0].to_api_dict()["audio_config"]["format"] == fmt
            items = output.summary.variations if count > 1 else [output]
            assert len(items) == count
            for item in items:
                assert item.artifact.mime_type == types[fmt]
                if persist:
                    stored = await runtime.artifact_store.get(item.artifact.id)
                    assert (stored.mime_type, stored.data) == (types[fmt], b"abc")
                else:
                    assert item.artifact.uri == response.url
    finally:
        await close_runtime_services(runtime)


def _schema_format(schema: dict) -> UnderstandingResponseFormat:
    return UnderstandingResponseFormat.model_validate(
        {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}
    )


def test_local_schema_references_preserve_exact_json_pointers() -> None:
    """Pointers, anchors, and embedded IDs resolve without interpreting data as schema."""
    for ref in ("#/$defs/a~1b~0", "#number", "n.json"):
        definition = {"type": "number", "$anchor": "number"}
        if ref == "n.json":
            definition["$id"] = ref
        fmt = _schema_format(
            {
                "$id": "https://example.org/root",
                "$defs": {"a/b~": definition},
                "properties": {"a/b~": {"$ref": ref}},
                "examples": [{"$ref": "not-a-reference"}],
            }
        )
        valid = {"a/b~": 1}
        assert _check_json(json.dumps(valid), "stop", fmt) == (valid, None)
        parsed, violation = _check_json('{"a/b~": "x"}', "stop", fmt)
        assert parsed is None and violation.path == "/a~1b~0"


def test_nonlocal_and_broken_schema_references_fail_in_preflight() -> None:
    for keyword, ref in product(
        ("$ref", "$dynamicRef"), ("#/$defs/missing", "https://example.org/missing")
    ):
        with pytest.raises(ValidationError):
            _schema_format({"properties": {"value": {keyword: ref}}})
        with pytest.raises(ValidationError):
            _schema_format({"$ref": "#/custom", "custom": {"items": {keyword: ref}}})
    # Recursive schemas are valid when their references stay within the document.
    _schema_format({"$ref": "#/custom", "custom": {"items": {"$ref": "#/custom"}}})


def test_only_serializable_json_of_requested_shape_is_returned() -> None:
    fmt = UnderstandingResponseFormat(type="json_object")
    for value in (
        "NaN",
        "Infinity",
        "-Infinity",
        "1e9999",
        "9" * 5000,
        '"\ud800"',
        r'"\ud800"',
        "[" * 1200 + "]" * 1200,
    ):
        parsed, violation = _check_json('{"x":' + value + "}", "length", fmt)
        assert parsed is None and violation.finish_reason == "length"
    assert _check_json("[]", "stop", fmt)[1] is not None
    assert _check_json("[]", "stop", _schema_format({"type": "array"})) == ([], None)


def test_understanding_media_wire_formats() -> None:
    """6a2d7e1, 0a53f3f. Normalize raw audio, preserve ordering and default omitted MIME."""
    for mime in (None, "image/png", "image/jpeg"):
        image = UnderstandingImageInput(kind="base64", mime_type=mime, data="YWJj")
        request = SeedUnderstandingService.build_request(
            model="example", prompt="x", image_parts=[image.model_dump()]
        )
        assert request.messages[0].content[0].image_url == {
            "url": f"data:{mime or 'image/png'};base64,YWJj"
        }
    for count in range(10):
        audios = [
            {
                "kind": "base64",
                "data": "YWJj",
                "mime_type": (" AUDIO/X-WAV ", "audio/mpeg; codecs=mp3")[i % 2],
            }
            for i in range(count)
        ]
        if 1 <= count <= 8:
            options = SeedAudioUnderstandInput(prompt="x", audios=audios)
            assert [a.provider_part()["format"] for a in options.audios] == ["wav", "mp3"] * (
                count // 2
            ) + ["wav"] * (count % 2)
        else:
            with pytest.raises(ValidationError):
                SeedAudioUnderstandInput(prompt="x", audios=audios)


async def test_unserializable_answer_is_preserved_without_losing_usage(
    models: CapabilityRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = '{"answer":"' + chr(0xD800) + '"}'
    reply = ChatCompletionProviderResponse.model_validate(
        {"choices": [{"message": {"content": text}}], "usage": {"total_tokens": 8}}
    )
    monkeypatch.setattr(
        SeedUnderstandingService, "generate", AsyncMock(return_value=(reply, "req"))
    )
    runtime = await create_runtime_services(
        get_settings().model_copy(update={"artifact_dir": str(tmp_path)})
    )
    try:
        output = await seed_understand(
            SeedUnderstandInput(
                prompt="x", response_format=UnderstandingResponseFormat(type="json_object")
            ),
            FakeContext(lifespan_context={"runtime": runtime}),
        )
    finally:
        await close_runtime_services(runtime)
    response = json.loads(output.model_dump_json())
    assert response["usage"]["total_tokens"] == 8
    assert response["choices"][0]["schema_violation"]
    assert response["choices"][0]["content"] == text.encode("ascii", "backslashreplace").decode()

"""Generated regression cases for wire formats, isolation, throttling and safe retries."""

import asyncio
import base64
import json
import struct
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from pydantic import ValidationError

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.domain.media import AudioReference, MediaSource
from ark_mcp.domain.models import VariationResult
from ark_mcp.providers.modelark.client import ModelArkGateway
from ark_mcp.providers.retry import RetryPolicy, call_with_retry
from ark_mcp.providers.seed_speech.asr_http import SeedSpeechAsrHttpGateway
from ark_mcp.providers.seed_speech.client import SeedSpeechGateway
from ark_mcp.providers.seed_speech.seed_audio import SeedAudioService
from ark_mcp.providers.seed_speech.seed_tts import SeedTtsService
from ark_mcp.providers.vision_cv.client import VisionCvGateway
from ark_mcp.providers.vision_cv.schemas import CvEnvelope
from ark_mcp.security import http_middleware
from ark_mcp.security.media_policy import (
    MediaValidationError,
    check_audio_duration_from_base64,
    check_base64_size,
)
from ark_mcp.tools._errors import provider_error_result
from ark_mcp.tools._parallel import (
    generate_seeds,
    resolve_prompts,
    run_provider_variations,
    run_variation_batch,
)
from ark_mcp.tools.ark_list_models import describe_models
from ark_mcp.tools.seed_audio_understand import UnderstandingAudioInput
from ark_mcp.tools.speech_to_text import AsrAudioInput


def test_base64_estimates_are_exact_in_every_padding_class() -> None:
    for n in range(513):
        data = base64.b64encode(b"x" * n).decode()
        assert check_base64_size(data, n) == n
        if n:
            with pytest.raises(MediaValidationError):
                check_base64_size(data, n - 1)


def test_wav_duration_is_independent_of_chunk_alignment_and_channel_count() -> None:
    """ec1a4c7, 056ba58. Sweep padding parity and the first sample above the limit."""
    for channels, rate, extra, delta in product((1, 2), (8000, 44100), range(4), (-1, 0, 1)):
        frames = rate + delta
        fmt = struct.pack("<HHIIHH", 1, channels, rate, 2 * channels * rate, 2 * channels, 16)
        chunk = b"JUNK" + struct.pack("<I", extra) + bytes(extra + extra % 2)
        pcm = bytes(2 * channels * frames)
        body = (
            b"WAVEfmt "
            + struct.pack("<I", len(fmt))
            + fmt
            + chunk
            + b"data"
            + struct.pack("<I", len(pcm))
            + pcm
        )
        data = base64.b64encode(b"RIFF" + struct.pack("<I", len(body)) + body).decode()
        if delta > 0:
            with pytest.raises(MediaValidationError):
                check_audio_duration_from_base64(data, 1)
        else:
            assert check_audio_duration_from_base64(data, 1) == frames / rate
    # A short fmt chunk must not borrow a byte rate from the following chunk.
    malformed = (
        b"RIFF"
        + bytes(4)
        + b"WAVEfmt "
        + bytes(4)
        + b"JUNK"
        + struct.pack("<II", 4, 1)
        + b"data"
        + struct.pack("<I", 40)
    )
    assert check_audio_duration_from_base64(base64.b64encode(malformed).decode(), 1) is None


def test_inline_audio_format_survives_mime_normalization() -> None:
    """6a2d7e1. Data URIs and raw Base64 are distinct contracts."""
    for mime, fmt in (
        ("x-wav", "wav"),
        ("mpeg", "mp3"),
        ("mp4", "m4a"),
        ("x-flac", "flac"),
        ("aac", "aac"),
    ):
        for spelling in (mime, mime.upper(), mime + ";rate=24000 "):
            args = {"kind": "base64", "mime_type": f" Audio/{spelling}"}
            item = UnderstandingAudioInput(**args, data="YQ==")
            assert item.provider_part() == {"kind": "base64", "data": "YQ==", "format": fmt}
            with pytest.raises(ValidationError):
                UnderstandingAudioInput(**args, data=" DATA:audio/wav;base64,YQ==")


def test_bad_media_addresses_are_not_logged(capfd: pytest.CaptureFixture[str]) -> None:
    """050acf3, 5c88027. All three URL validators must suppress address details."""
    for host in ("127.0.0.1", "169.254.169.254", "[::1]", "10.10.1.2"):
        url = f"https://{host}/private"
        for cls, kwargs in (
            (AsrAudioInput, {"audio_url": url, "audio_format": "wav"}),
            (MediaSource, {"kind": "url", "url": url}),
            (AudioReference, {"kind": "url", "url": url}),
        ):
            with pytest.raises(ValidationError) as err:
                cls(**kwargs)
            assert "Invalid media URL." in err.value.errors()[0]["msg"]
            assert host not in capfd.readouterr().err


def test_nested_audio_options_preserve_false_zero_and_omission() -> None:
    """9968c2d supersedes the temporary flattened wire format in 2170d2f."""
    for config, watermark in product(
        (None, {}, {"sample_rate": 24000, "volume": 0}), (None, {}, {"enabled": False})
    ):
        request = SeedAudioService.build_request(
            text_prompt="test", audio_config=config, watermark=watermark
        )
        expected = {
            "model": "seed-audio-1.0",
            "text_prompt": "test",
            "audio_config": config,
            "watermark": watermark,
        }
        assert request.to_api_dict() == {k: v for k, v in expected.items() if v is not None}


def test_nested_omnihuman_rejections_survive_whitespace_and_escaping() -> None:
    """9640ef7, f31330b. A permanent nested rejection is never retried."""
    for status, compact, escape, mutation in product(
        (400, 403, 422), (True, False), (True, False), (True, False)
    ):
        body = json.dumps(
            {"error": {"code": "RejectedAudio", "message": "Unsupported audio."}},
            separators=(",", ":") if compact else None,
        )
        if escape:
            body = body.replace('"', r"\"")
        err = VisionCvGateway.error_from_envelope(
            CvEnvelope(code=50501, message=f"failed with HTTP {status}: {body}"),
            "submit" if mutation else "query",
            http_status=500,
            fallback_request_id=None,
            mutation=mutation,
        )
        assert "RejectedAudio: Unsupported audio." in err.message
        assert not err.retryable and not err.ambiguous_completion


def test_retry_hints_cannot_mask_original_http_error() -> None:
    for gateway, header in product(
        (ModelArkGateway, SeedSpeechGateway, SeedSpeechAsrHttpGateway, VisionCvGateway),
        ("-1", "NaN", "inf", "1e999", "invalid", "0", "1.25"),
    ):
        response = httpx.Response(
            429, json={"code": 429, "message": None}, headers={"Retry-After": header}
        )
        error = gateway.normalize_error(response, "query")
        assert error.http_status == 429 and error.retryable
        assert error.error.retry_after_seconds == {"0": 0, "1.25": 1.25}.get(header)


async def test_retry_eligibility_and_failure_shape() -> None:
    """5bd0821, 2170d2f. Enumerate the entire retry decision table."""
    for retryable, ambiguous, timeout, allow_timeout in product((False, True), repeat=4):
        exc = ProviderError(
            NormalizedProviderError(
                provider="modelark",
                operation="test",
                message="synthetic",
                code="TIMEOUT" if timeout else "429",
                retryable=retryable,
                ambiguous_completion=ambiguous,
            )
        )
        call = AsyncMock(side_effect=exc)
        with pytest.raises(ProviderError):
            await call_with_retry(
                call,
                policy=RetryPolicy(max_attempts=3, retry_timeouts=allow_timeout),
                sleep=AsyncMock(),
            )
        assert call.await_count == (
            3 if retryable and not ambiguous and (not timeout or allow_timeout) else 1
        )
        result = provider_error_result(exc)
        assert result.is_error and result.structured_content is None
        assert "synthetic" in result.content[0].text
        assert f"retryable={retryable and not ambiguous}" in result.content[0].text
        assert f"ambiguous_completion={ambiguous}" in result.content[0].text


async def test_variations_do_not_recommend_replaying_an_ambiguous_mutation() -> None:
    """A 500 on live dubbing reported both retryable and ambiguous completion."""
    errors = [
        ModelArkGateway.normalize_error(
            httpx.Response(status, json={"error": {"message": "unavailable"}}),
            "generate_audio",
        )
        for status in (429, 500, 503)
    ]
    batch = await run_provider_variations(
        len(errors),
        AsyncMock(side_effect=errors),
        batch_deadline=5,
        close=AsyncMock(),
        product="seed_audio",
    )
    assert batch.failed == len(errors)
    assert [
        (item.error.retryable, item.error.ambiguous_completion)
        for item in batch.variations
        if item.error
    ] == [(True, False), (False, True), (False, True)]


async def test_rate_limit_matches_reference_across_sweeps(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(http_middleware, "time", SimpleNamespace(monotonic=lambda: clock.now))
    for burst in range(1, 5):
        limiter = http_middleware.RateLimitMiddleware(None, rpm=120, burst=burst)
        limiter._MAX_BUCKETS = 2
        balances = {}
        for i in range(300):
            key = str(i * i % 11)
            clock.now += (0, 0.125, 0.25, 0, 0, 2.0)[(i // 13) % 6]
            old, then = balances.get(key, (burst, clock.now))
            tokens = min(burst, old + 2 * (clock.now - then))
            assert await limiter._consume(key) == max(0, 1 - tokens) / 2
            balances[key] = (tokens - int(tokens >= 1), clock.now)


async def test_variation_order_counts_and_failure_log(capfd: pytest.CaptureFixture[str]) -> None:
    """c6ec23c, 551e05b, 0a53f3f. Input order survives out-of-order completion."""
    for n in range(1, 11):
        for base in (0, 2**31 - 1, -1):
            seeds = generate_seeds(base, n)
            assert len(set(seeds)) == len(seeds) == n
            assert all(0 <= seed < 2**31 for seed in seeds)
        prompts = [str(i) for i in range(n)]
        assert resolve_prompts("unused", prompts, n) == prompts
        with pytest.raises(ValueError):
            resolve_prompts("unused", prompts[:-1], n)

        async def factory(index, progress):
            if index % 2:
                raise ValueError("not-for-logs")
            await asyncio.sleep(0)
            return VariationResult(index=index, task_id=str(index))

        out = await run_variation_batch(n, factory, batch_deadline=5, max_concurrent=3)
        assert [r.index for r in out.variations] == list(range(n))
        assert out.succeeded + out.failed == out.total == n
        assert out.failed == n // 2
        assert "not-for-logs" not in out.model_dump_json()
    assert "not-for-logs" not in capfd.readouterr().err


def test_explicit_bindings_and_defaults_do_not_leak_between_registries() -> None:
    """4002187, ea5d6fa, 8eb9395. Discovery follows the supplied configuration."""
    for i, family in enumerate(("standard", "seedance_2_5", "seedance_2_5_flash")):
        endpoint = f"ep-{i}"
        settings = Settings(
            _env_file=None,
            BYTEPLUS_MODELARK_API_KEY="synthetic",  # pragma: allowlist secret
            SEEDANCE_DEFAULT_MODEL=endpoint,
            SEEDANCE_MODEL_BINDINGS=[{"model_id": endpoint, "family": family}],
        )
        videos = [m for m in describe_models(settings) if m.kind == "video"]
        assert [(v.model_id, v.is_default) for v in videos] == [(endpoint, True)]
        assert any(m.is_default and m.family == "seed_2_1_turbo" for m in describe_models(settings))
    assert get_settings().seedance_default_model != endpoint
    outer = get_settings()
    original = describe_models(outer)
    copy = outer.model_copy(
        update={
            "modelark_api_key": settings.modelark_api_key,
            "seedance_default_model": endpoint,
            "seedance_model_bindings": settings.seedance_model_bindings,
        }
    )
    assert [m.model_id for m in describe_models(copy) if m.kind == "video"] == [endpoint]
    assert describe_models(outer) == original


async def test_tts_jsonl_is_invariant_under_every_single_split() -> None:
    """The complete decoded audio and session ID cannot depend on packet boundaries."""
    data = bytes(range(64))
    events = [
        {"event": "ready", "session_id": "s"},
        *[
            {"event": "audio", "audio": base64.b64encode(part).decode()}
            for part in (data[:1], data[1:3], data[3:])
        ],
        {"event": "final", "is_final": True, "reason": "TTS_STREAM_FINAL_REASON_CLOSED"},
    ]
    wire = b"\r\n\n".join(json.dumps(event).encode() for event in events)
    service = SeedTtsService(timeout_seconds=5)
    try:
        for i in range(len(wire) + 1):

            async def chunks(cut=i):
                yield wire[:cut]
                yield wire[cut:]

            result = await service._collect(
                SimpleNamespace(aiter_bytes=chunks), len(data), "test", None
            )
            assert result.audio == data and result.session_id == "s"
    finally:
        await service.close()


def test_queue_isolation_respects_explicit_names_and_persistent_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ark_mcp.security.tasks import TenantTasksExtension

    for url, name in product(("memory://", "redis://localhost:6379/0"), (None, "custom")):
        monkeypatch.setenv("FASTMCP_DOCKET_URL", url)
        if name:
            monkeypatch.setenv("FASTMCP_DOCKET_NAME", name)
        else:
            monkeypatch.delenv("FASTMCP_DOCKET_NAME", raising=False)
        queues = [TenantTasksExtension(get_settings()).docket_settings for _ in range(2)]
        assert all(q.url == url for q in queues)
        if not name and url == "memory://":
            assert queues[0].name != queues[1].name
        else:
            assert all(q.name == (name or "fastmcp") for q in queues)


def test_connection_errors_keep_safe_diagnostics_across_gateways() -> None:
    """5c88027. Preserve useful failure classes without exposing input addresses."""
    for gateway, reason in product(
        (ModelArkGateway, SeedSpeechGateway, SeedSpeechAsrHttpGateway, VisionCvGateway),
        ("connection refused", "network is unreachable", "certificate verify failed"),
    ):
        error = gateway.normalize_connection_error(
            "read", httpx.ConnectError(f"{reason} at 10.0.0.1")
        )
        assert reason in error.message and "10.0.0.1" not in error.message
        assert error.retryable and not error.ambiguous_completion


def test_explicit_env_path_is_independent_of_launch_directory(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """c212898. A missing override must never select a different deployment's file."""
    from ark_mcp.config.env import resolve_env_file

    configured = tmp_path / "server config.env"
    configured.write_text("MCP_PORT=3101\n")
    for folder, available in product(("folder with spaces", "work"), (True, False)):
        cwd = tmp_path / folder
        cwd.mkdir(exist_ok=True)
        (cwd / ".env").write_text("MCP_PORT=3102\n")
        monkeypatch.chdir(cwd)
        source = configured if available else tmp_path / "absent.env"
        monkeypatch.setenv("ARK_MCP_ENV_FILE", f" {source} ")
        selected = Settings(_env_file=resolve_env_file())
        assert selected.mcp_port == (3101 if available else Settings(_env_file=None).mcp_port)


def test_task_input_size_handles_control_bytes_and_coerced_mapping_keys() -> None:
    """6318b5a. Queued request sizes must include every escape and key delimiter."""
    from ark_mcp.security.task_admission import _json_size

    for key, char in product(("field", 0, -234, None, False, 1.25), range(128)):
        value = {key: ["plain", "X" + chr(char) + "Y", "\ud800", "😀"]}
        assert _json_size(value) == len(json.dumps(value).encode())
    with pytest.raises(TypeError):
        _json_size({("a", "b"): 0})


async def test_body_limit_checks_all_decimal_lengths_before_application_dispatch() -> None:
    """Equal header values agree independently of case, whitespace, order or coalescing."""
    app = AsyncMock()
    receive = AsyncMock()
    middleware = http_middleware.RequestBodyLimitMiddleware(app, max_bytes=10)
    for a, b in product(
        [b"10", b"010", b" 10 ", b"11", b"+1", b"1_0", b"-1", b"", b"1" * 5000], repeat=2
    ):
        for headers in (
            [(b"Content-Length", a), (b"content-length", b)],
            [(b"content-length", a + b", " + b)],
        ):
            app.reset_mock()
            send = AsyncMock()
            await middleware({"type": "http", "headers": headers}, receive, send)
            aa, bb = a.strip(), b.strip()
            if not aa.isdigit() or not bb.isdigit() or aa.lstrip(b"0") != bb.lstrip(b"0"):
                status = 400
            elif aa.lstrip(b"0") == b"10":
                app.assert_awaited_once()
                continue
            else:
                status = 413
            app.assert_not_awaited()
            assert send.await_args_list[0].args[0]["status"] == status
    receive.assert_not_awaited()


def test_remote_draft_retention_depends_on_any_bound_family() -> None:
    """1a3d693. Nondefault Draft ownership must survive a full promotion window."""
    for days, draft, first, transport in product(
        (1, 13, 14, 15), (False, True), (False, True), ("stdio", "http")
    ):
        bindings = [
            {"model_id": "custom", "family": "seedance_2_5" if draft else "standard"},
            {"model_id": "preview", "family": "seedance_2_5_flash"},
        ]
        args = dict(
            MCP_TRANSPORT=transport,
            MCP_AUTH_MODE="api_key",
            MCP_API_KEY_SHA256="a" * 64,
            BYTEPLUS_MODELARK_API_KEY="synthetic",  # pragma: allowlist secret
            SEEDANCE_DEFAULT_MODEL="preview",
            SEEDANCE_MODEL_BINDINGS=bindings if first else bindings[::-1],
            STATE_PRUNE_MAX_AGE_DAYS=days,
        )
        if transport == "http" and draft and days < 14:
            with pytest.raises(ValidationError, match="STATE_PRUNE_MAX_AGE_DAYS"):
                Settings(_env_file=None, **args)
        else:
            settings = Settings(_env_file=None, **args)
            assert settings.seedance_default_model == "preview"
            assert [
                m.model_id for m in describe_models(settings) if m.kind == "video" and m.is_default
            ] == ["preview"]
            assert len(settings.seedance_model_bindings) == len(bindings)


async def test_file_recovery_requires_a_safe_upload_id_and_matching_poll_response() -> None:
    """16e7dd2. Retrieve cannot switch files, and failed cleanup cannot hide a lost upload."""
    from ark_mcp.providers.modelark.files import ModelArkFilesService

    gateway = AsyncMock()
    service = ModelArkFilesService(gateway)
    for file_id, valid in [
        ("file-1", True),
        ("X" * 256, True),
        ("", False),
        ("/", False),
        ("X" * 257, False),
    ]:
        for cleanup_error in (None, httpx.ConnectError("offline"), RuntimeError("closed")):
            gateway.delete.reset_mock()
            gateway.delete.side_effect = cleanup_error
            gateway.delete.return_value = httpx.Response(204)
            gateway.post_multipart.return_value = httpx.Response(200, json={"id": file_id})
            with pytest.raises(ProviderError) as err:
                await service.upload_url("https://example.org/clip")
            assert err.value.code == "INVALID_RESPONSE" and err.value.ambiguous_completion
            if valid:
                gateway.delete.assert_awaited_once_with(f"/files/{file_id}")
            else:
                gateway.delete.assert_not_awaited()
    gateway.delete.reset_mock()
    for status in ("active", "processing", "error"):
        gateway.get.return_value = httpx.Response(200, json={"id": "file-2", "status": status})
        with pytest.raises(ProviderError) as err:
            await service.retrieve("file-1")
        assert err.value.code == "INVALID_RESPONSE" and not err.value.ambiguous_completion
    gateway.delete.assert_not_awaited()


async def test_job_poll_and_cancel_have_indistinguishable_remote_ownership_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3dec75f. Get and cancel must not reveal an unowned job's existence."""
    from fastmcp.exceptions import ToolError
    from mcp.shared.exceptions import MCPError

    from ark_mcp.security.auth_context import AuthContext
    from ark_mcp.tools import background_jobs as jobs

    request = jobs.BackgroundJobIdInput(job_id="job-" + "x" * 20)
    ctx = SimpleNamespace(fastmcp=object())
    for principal in (AuthContext(), AuthContext(transport="http"), None):

        def identify(_, owner=principal):
            if owner is None:
                raise PermissionError("missing identity")
            return owner

        monkeypatch.setattr(jobs, "get_principal", identify)
        messages = set()
        for method, owned in product(("get", "cancel"), (True, False)):
            check = AsyncMock(side_effect=None if owned else PermissionError("different owner"))
            action = AsyncMock(side_effect=MCPError(code=-32602, message="expired"))
            monkeypatch.setattr(jobs, "require_mcp_task_owner", check)
            monkeypatch.setattr(jobs.background_job_bridge, method, action)
            invoke = jobs.ark_job_get if method == "get" else jobs.ark_job_cancel
            with pytest.raises(ToolError) as err:
                await invoke(request, ctx)
            assert action.await_count == int(owned)
            messages.add(str(err.value))
        assert len(messages) == 1
        message = messages.pop()
        assert ("process-local" in message) == (principal is not None and principal.is_local)
        assert request.job_id not in message and "different owner" not in message


def test_admission_metrics_only_count_catalog_background_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """e7a9d15. Both submission paths must bound metric labels to actual worker targets."""
    from ark_mcp.observability import metrics
    from ark_mcp.tools._catalog import CATALOG

    counter = Mock()
    monkeypatch.setattr(metrics, "BACKGROUND_JOB_SUBMISSIONS", counter)
    for entry, status, path in product(
        CATALOG, ("accepted", "rejected"), ("native", "compatibility")
    ):
        counter.reset_mock()
        labels = dict(target=entry.name, status=status, path=path)
        metrics.record_background_job_submission(**labels)
        if entry.background:
            counter.labels.assert_called_once_with(**labels)
            counter.labels.return_value.inc.assert_called_once_with()
        else:
            counter.labels.assert_not_called()


async def test_price_refresh_never_publishes_an_incomplete_page_sequence() -> None:
    """16e7dd2 and 7cb14b7. A failed refresh must not erase or extend the old snapshot."""
    from ark_mcp.providers.modelark.pricing import (
        PriceBook,
        PricingService,
        parse_model_pricing,
        refresh_price_book,
    )

    settings = Settings(_env_file=None)
    names = ["dola-seed-2-1-turbo", "dreamina-seedance-2-5", "dola-seedream-5-5"]
    pages = [{"Items": [{"FoundationModelName": name}], "TotalCount": 3} for name in names]
    old = parse_model_pricing(dict(FoundationModelName="old"))
    for position, fault in product((1, 2), ("missing", "empty", "repeat", "shrinking", "none")):
        clock = [0.0]
        book = PriceBook(clock=lambda source=clock: source[0])
        book.update({"old": old}, max_age_seconds=10)
        clock[0] = 9
        replies = [page.copy() for page in pages]
        if fault == "missing":
            replies[position].pop("Items")
        elif fault == "empty":
            replies[position]["Items"] = []
        elif fault == "repeat":
            replies[position] = replies[0]
        elif fault == "shrinking":
            replies[position]["TotalCount"] = 2
        gateway = AsyncMock()
        gateway.call.side_effect = replies
        refreshed = await refresh_price_book(
            settings=settings, price_book=book, service=PricingService(gateway)
        )
        if fault == "none":
            assert refreshed and book.lookup("old") is None
            assert all(book.lookup(name) for name in names)
        else:
            assert not refreshed and book.lookup("old") == old
            assert all(book.lookup(name) is None for name in names)
            clock[0] = 11
            assert not book.is_fresh()


async def test_failed_task_assignment_always_attempts_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """6318b5a. Failed ownership assignment never returns an accepted job or retries submission."""
    from fastmcp.exceptions import ToolError

    from ark_mcp.security import tasks
    from ark_mcp.security.auth_context import AuthContext

    async def admit(context, arguments, submit):
        return await submit()

    monkeypatch.setattr(tasks, "admit_background_task", admit)
    ctx = SimpleNamespace(fastmcp=object())
    for error, cleanup in product(
        (PermissionError, OSError, asyncio.CancelledError),
        (None, RuntimeError("private cancellation detail")),
    ):
        create = AsyncMock(return_value=SimpleNamespace(task_id="new-job"))
        cancel = AsyncMock(side_effect=cleanup)
        monkeypatch.setattr(tasks, "create_task", create)
        monkeypatch.setattr(tasks, "tasks_cancel", cancel)
        monkeypatch.setattr(
            tasks, "claim_mcp_task_owner", AsyncMock(side_effect=error("private state detail"))
        )
        with pytest.raises(
            asyncio.CancelledError if error is asyncio.CancelledError else ToolError
        ) as err:
            await tasks.enqueue_mcp_task(ctx, object(), {}, AuthContext())
        if error is not asyncio.CancelledError:
            assert "private" not in str(err.value)
        create.assert_awaited_once()
        cancel.assert_awaited_once_with(ctx.fastmcp, "new-job")

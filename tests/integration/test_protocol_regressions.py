"""Historical invariants crossing the MCP, provider and billing boundaries."""

import asyncio
import json
from contextlib import asynccontextmanager
from itertools import product
from pathlib import Path
from unittest.mock import ANY, AsyncMock

import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp_tasks import call_tool_task

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.providers.modelark.schemas import ChatCompletionProviderResponse
from ark_mcp.providers.modelark.understanding import SeedUnderstandingService
from ark_mcp.providers.seed_speech.asr_http import SeedSpeechAsrHttpGateway
from ark_mcp.runtime import BudgetLedger
from ark_mcp.security.auth_context import AuthContext
from ark_mcp.server import create_server
from ark_mcp.tools.media_presign import MediaPresignInput, media_presign
from ark_mcp.tools.media_upload import MediaUploadInput, MediaUploadItem, media_upload
from ark_mcp.tools.seed_understand import SeedUnderstandInput, SeedUnderstandOutput, seed_understand
from ark_mcp.tools.speech_to_text import SpeechToTextInput, SpeechToTextOutput, speech_to_text
from tests.fixtures.fake_context import FakeContext


@pytest.mark.parametrize("retry,block", list(product((1, 2), ("provider", "budget"))))
async def test_retry_cannot_erase_paid_answer(
    retry: int, block: str, fake_ctx: FakeContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """551e05b, 2971a4a, 6318b5a. Keep the last completed response and its usage."""
    # A Turbo attempt reserves about $0.082. After the first $0.017504
    # settlement, a $0.09 budget cannot admit a second attempt.
    ledger = BudgetLedger(
        tmp_path / "retry.sqlite3", daily_limit_usd=0.09 if block == "budget" else 1.0
    )
    runtime = fake_ctx.lifespan_context["runtime"]
    original = runtime.budget_ledger
    runtime.budget_ledger = ledger
    commit = AsyncMock(wraps=ledger.commit)
    monkeypatch.setattr(ledger, "commit", commit)
    first = ChatCompletionProviderResponse.model_validate(
        {
            "id": "answer",
            "choices": [{"message": {"content": "incomplete JSON"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 7000, "total_tokens": 7008},
        }
    )
    fail = ProviderError(
        NormalizedProviderError(
            provider="modelark",
            operation="chat_completion",
            code="INVALID_RESPONSE",
            message="failed retry",
            retryable=False,
        )
    )
    provider = AsyncMock(side_effect=[(first, "first-request"), fail])
    monkeypatch.setattr(SeedUnderstandingService, "generate", provider)
    try:
        result = await seed_understand(
            SeedUnderstandInput(
                prompt="Summarize.", response_format={"type": "json_object"}, json_retry=retry
            ),
            fake_ctx,
        )
        assert isinstance(result, SeedUnderstandOutput)
        assert result.attempts == 1 and result.usage.total_tokens == 7008
        assert result.request_id == "first-request" and result.completion_id == "answer"
        assert result.choices[0].content == "incomplete JSON" and result.choices[0].schema_violation
        assert provider.await_count == (1 if block == "budget" else 2)
        commit.assert_awaited_once_with(ANY, amount_usd=0.017504)
    finally:
        runtime.budget_ledger = original
        await ledger.close()


@pytest.mark.parametrize(
    "status,code",
    [(429, None), (503, None), (500, "55000000"), (200, "45000081"), (200, "55000031")],
)
@pytest.mark.parametrize("failures", [1, 2])
@respx.mock
async def test_asr_retries_only_the_poll(
    status: int,
    code: str | None,
    failures: int,
    fake_ctx: FakeContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5bd0821. Poll failures must not restart a billable submit or reset its sequence."""
    settings = get_settings()
    monkeypatch.setattr(settings, "seed_speech_asr_poll_interval_seconds", 0)
    endpoint = settings.seed_speech_asr_base_url + "/api/v3/auc/bigmodel"
    submit = respx.post(endpoint + "/submit").respond(200, json={})
    query = respx.post(endpoint + "/query")
    attempts: list[int] = []
    send_query = SeedSpeechAsrHttpGateway.query

    async def observe_query(gateway: SeedSpeechAsrHttpGateway, *, task_id: str, sequence: int):
        attempts.append(sequence)
        return await send_query(gateway, task_id=task_id, sequence=sequence)

    monkeypatch.setattr(SeedSpeechAsrHttpGateway, "query", observe_query)
    headers = {"Retry-After": "0"}
    if code:
        headers["X-Api-Status-Code"] = code
    query.side_effect = [
        *[
            httpx.Response(status, headers=headers, json={} if code else {"code": str(status)})
            for _ in range(failures)
        ],
        httpx.Response(
            200, headers={"x-api-status-code": "20000000"}, json={"result": {"text": "done"}}
        ),
    ]
    result = await speech_to_text(
        SpeechToTextInput(audio={"audio_data": "YQ==", "audio_format": "wav"}), fake_ctx
    )
    assert isinstance(result, SpeechToTextOutput) and result.result.text == "done"
    assert submit.call_count == 1
    request_id = submit.calls[0].request.headers["X-Api-Request-Id"]
    assert [c.request.headers["X-Api-Request-Id"] for c in query.calls] == [request_id] * (
        failures + 1
    )
    # Internal attempt numbers advance. The standard file API always uses a final packet.
    assert attempts == list(range(failures + 1))
    for call in query.calls:
        assert call.request.headers["X-Api-Sequence"] == "-1"
        assert json.loads(call.request.content) == {}


async def test_concurrent_servers_use_their_own_model_in_discovery_and_workers(
    tmp_path: Path,
) -> None:
    """A server can be configured explicitly even when process-level credentials are absent."""
    original = get_settings()

    async def exercise(name: str) -> None:
        settings = Settings(
            _env_file=None,
            ARTIFACT_DIR=str(tmp_path / name),
            BYTEPLUS_MODELARK_API_KEY="synthetic",  # pragma: allowlist secret
            SEEDANCE_DEFAULT_MODEL=name,
            SEEDANCE_MODEL_BINDINGS=[{"model_id": name, "family": "seedance_2_5"}],
        )
        async with Client(create_server(settings)) as client:
            catalog = await client.call_tool("ark_list_models", {"input": {"kind": "video"}})
            assert [model["model_id"] for model in catalog.structured_content["models"]] == [name]
            task = await call_tool_task(
                client, "seedance_create_task", {"input": {"prompt": "A cloud", "dry_run": True}}
            )
            result = await task.result()
            assert result.structured_content["preview"]["requests"][0]["model"] == name

    await asyncio.gather(exercise("ep-a"), exercise("ep-b"))
    assert get_settings() is original


@respx.mock
async def test_concurrent_discovery_keeps_account_prices_separate(tmp_path: Path) -> None:
    """Two catalog refreshes for the same model cannot overwrite another server's prices."""
    from ark_mcp.providers.modelark.pricing import catalog_name

    def server(label: str):
        url = f"https://{label}.example.org"
        settings = Settings(
            _env_file=None,
            ARTIFACT_DIR=str(tmp_path / label),
            BYTEPLUS_MODELARK_API_KEY="synthetic",  # pragma: allowlist secret
            BYTEPLUS_MODELARK_ACCESS_KEY="synthetic",
            BYTEPLUS_MODELARK_SECRET_KEY="fixture-only",  # pragma: allowlist secret
            BYTEPLUS_MODELARK_OPENAPI_BASE_URL=url,
        )
        item = {
            "FoundationModelName": catalog_name(settings.seedream_default_model),
            "DisplayName": label,
        }
        respx.post(url + "/").respond(200, json={"Result": {"Items": [item], "TotalCount": 1}})
        return Client(create_server(settings))

    async def price(client: Client) -> str:
        result = await client.call_tool("ark_list_models", {"input": {"kind": "image"}})
        default = next(m for m in result.structured_content["models"] if m["is_default"])
        return default["pricing"]["display_name"]

    async with server("first") as first, server("second") as second:
        assert await asyncio.gather(price(first), price(second)) == ["first", "second"]


async def test_transport_failure_only_marks_mutating_task_requests_ambiguous() -> None:
    from ark_mcp.providers.modelark.generation_tasks import GenerationTaskService

    for error in (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError):
        gateway = AsyncMock()
        gateway.get.side_effect = gateway.delete.side_effect = error("private details")
        service = GenerationTaskService(gateway)
        for action, mutation in [(service.get_task, False), (service.delete_task, True)]:
            with pytest.raises(ProviderError) as exc:
                await action("task")
            assert exc.value.ambiguous_completion is mutation
            assert exc.value.retryable is not mutation
            assert "private details" not in exc.value.message


async def test_presign_batches_preserve_order_duplicates_and_tenant_boundaries(
    test_env: None, fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8a0b08e and b985dc7. Batch authorization must agree with individual decisions."""
    store = fake_ctx.lifespan_context["runtime"].object_key_ownership_store
    local = AuthContext()
    remote = AuthContext(principal_id="alice", tenant_id="team", transport="http")
    for key, owner in {
        "own": remote,
        "other-user": remote.model_copy(update={"principal_id": "bob"}),
        "other-team": remote.model_copy(update={"tenant_id": "other"}),
        "local": local,
    }.items():
        await store.record(key, owner)
    presigned = []

    class Gateway:
        async def presign_get(self, *, key: str) -> str:
            presigned.append(key)
            return "https://example.org/" + key

        async def close(self) -> None:
            pass

    monkeypatch.setattr(
        "ark_mcp.tools.media_presign.make_object_storage_gateway", lambda _: Gateway()
    )
    keys = ["own", "other-user", "missing", "local", "other-team", "own", "bad//key"]
    for caller, permitted in [(local, {"local", "missing"}), (remote, {"own"})]:
        monkeypatch.setattr("ark_mcp.tools.media_presign.get_principal", lambda _, c=caller: c)
        for offset in range(len(keys)):
            batch = keys[offset:] + keys[:offset]
            presigned.clear()
            output = await media_presign(MediaPresignInput(object_keys=batch), fake_ctx)
            expected = [key for key in batch if key in permitted]
            assert presigned == expected
            assert [item.object_key for item in output.items] == batch
            assert [item.object_key for item in output.items if item.url] == expected
            assert output.succeeded == len(expected) == len(batch) - output.failed
            for item in output.items:
                if item.object_key not in permitted:
                    assert item.code == ("INVALID_KEY" if "//" in item.object_key else "NOT_OWNED")


async def test_upload_progress_and_sibling_settlement_are_independent_of_failure_position(
    test_env: None, fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """b985dc7. Local validation and an unexpected storage failure each affect one item."""
    items = [
        MediaUploadItem(media_type="image", mime_type="image/png", data=data)
        for data in ("YQ==", "invalid", "Yg==")
    ]

    class Gateway:
        closed = False
        completed = False

        async def upload_bytes(self, *, key: str, data: bytes, mime_type: str) -> None:
            if data == b"a":
                raise RuntimeError("private diagnostic")
            await asyncio.sleep(0)
            assert not self.closed
            self.completed = True

        async def presign_get(self, *, key: str) -> str:
            return "https://example.org/" + key

        async def close(self) -> None:
            self.closed = True

    for offset in range(len(items)):
        gateway = Gateway()
        monkeypatch.setattr(
            "ark_mcp.tools.media_upload.make_object_storage_gateway", lambda _, g=gateway: g
        )
        fake_ctx.progress_reports.clear()
        batch = items[offset:] + items[:offset]
        output = await media_upload(MediaUploadInput(items=batch), fake_ctx)
        assert gateway.closed and gateway.completed
        assert (output.succeeded, output.failed, output.total_bytes) == (1, 2, 1)
        assert [it.index for it in output.items if it.url] == [batch.index(items[2])]
        assert "private diagnostic" not in output.model_dump_json()
        assert fake_ctx.progress_reports == sorted(fake_ctx.progress_reports)
        assert fake_ctx.progress_reports[-1] == (100, 100)


async def test_storage_dispatch_charges_the_selected_limiter_only(
    test_env: None, fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """583bc8e. Verify both operations use their configured backend for each batch shape."""
    limiter = fake_ctx.lifespan_context["runtime"].provider_limiters
    acquire = limiter.acquire
    dispatches = []

    @asynccontextmanager
    async def record(provider, owner):
        dispatches.append(provider)
        async with acquire(provider, owner):
            yield

    monkeypatch.setattr(limiter, "acquire", record)
    gateway = AsyncMock()
    gateway.presign_get.return_value = "https://example.org/object"
    for backend, count in product(("tos", "s3"), (1, 3)):
        override = get_settings().model_copy(
            update={
                "object_storage_backend": backend,
                "s3_access_key": "fake",
                "s3_secret_key": "fake",  # pragma: allowlist secret
                "s3_bucket": "example",
            }
        )
        for module in ("media_upload", "media_presign"):
            monkeypatch.setattr(f"ark_mcp.tools.{module}.get_settings", lambda s=override: s)
            monkeypatch.setattr(
                f"ark_mcp.tools.{module}.make_object_storage_gateway", lambda _: gateway
            )
        dispatches.clear()
        item = MediaUploadItem(media_type="image", mime_type="image/png", data="YWJj")
        uploaded = await media_upload(MediaUploadInput(items=[item] * count), fake_ctx)
        assert uploaded.succeeded == count
        assert dispatches == [backend] * count
        request = MediaPresignInput(object_keys=[result.object_key for result in uploaded.items])
        renewed = await media_presign(request, fake_ctx)
        assert renewed.succeeded == count
        assert dispatches == [backend] * (count + 1)


async def test_unknown_requests_do_not_create_caller_controlled_metric_series(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """e7a9d15. Reject unknown tools without using their arbitrary names as labels."""
    from unittest.mock import Mock

    from fastmcp.exceptions import ToolError
    from mcp.shared.exceptions import MCPError

    from ark_mcp.observability import metrics

    counters = [Mock(), Mock()]
    for name, counter in zip(("TOOL_REQUESTS", "TOOL_DURATION"), counters, strict=True):
        monkeypatch.setattr(metrics, name, counter)
    settings = Settings(_env_file=None, ARTIFACT_DIR=str(tmp_path))
    async with Client(create_server(settings)) as client:
        for index in range(12):
            with pytest.raises((MCPError, ToolError)):
                await client.call_tool(f"missing_{index}", {})
        result = await client.call_tool("ark_list_models", {"input": {}})
        assert not result.is_error
    for counter in counters:
        assert [call.kwargs["tool"] for call in counter.labels.call_args_list] == [
            "unknown"
        ] * 12 + ["ark_list_models"]


async def test_discovery_kind_is_an_order_preserving_projection(tmp_path: Path) -> None:
    """Filtering cannot change entries, ordering, pricing or advertised services."""
    for ark, speech in product((False, True), repeat=2):
        settings = Settings(
            _env_file=None,
            ARTIFACT_DIR=str(tmp_path),
            BYTEPLUS_MODELARK_API_KEY="synthetic" if ark else "",  # pragma: allowlist secret
            BYTEPLUS_SEED_SPEECH_API_KEY="synthetic" if speech else "",  # pragma: allowlist secret
        )
        async with Client(create_server(settings)) as client:
            all_models = (
                await client.call_tool("ark_list_models", {"input": {}})
            ).structured_content
            for kind in ("audio", "video", "image", "understanding"):
                result = await client.call_tool("ark_list_models", {"input": {"kind": kind}})
                expected = [item for item in all_models["models"] if item["kind"] == kind]
                assert result.structured_content == dict(all_models, models=expected)

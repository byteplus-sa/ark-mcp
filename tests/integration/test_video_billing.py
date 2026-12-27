"""Verify Seedance settlement across the real submission, polling and budget layers."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from fastmcp.tools import ToolResult

from ark_mcp.config.env import get_settings
from ark_mcp.runtime import (
    BudgetExceededError,
    BudgetLedger,
    CostEstimate,
    SQLiteTaskOwnershipStore,
    VideoCharge,
    VideoUsage,
    get_principal,
    get_runtime,
)
from ark_mcp.security.auth_context import AuthContext
from ark_mcp.tools.gen_task_get import GenTaskGetInput, GenTaskGetOutput, gen_task_get
from ark_mcp.tools.seedance_create_task import (
    SeedanceCreateTaskInput,
    SeedanceCreateTaskOutput,
    seedance_create_task,
)
from tests.fixtures.fake_context import FakeContext

_ENDPOINT = "https://ark.test.example.com/api/v3/contents/generations/tasks"


@pytest.fixture(autouse=True)
def budget(test_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAILY_BUDGET_USD", "1")
    get_settings.cache_clear()


@respx.mock
async def test_only_first_consistent_terminal_usage_reprices_the_submission(
    fake_ctx: FakeContext,
) -> None:
    respx.post(_ENDPOINT).respond(200, json={"id": "scene"})
    created = await seedance_create_task(
        SeedanceCreateTaskInput(prompt="A paper boat floats on water.", resolution="480p"),
        fake_ctx,
    )
    assert isinstance(created, SeedanceCreateTaskOutput) and created.submitted == 1
    task = {
        "id": "scene",
        "model": created.model,
        "resolution": "480p",
        "content": {"video_url": "https://example.com/out.mp4"},
    }

    def page(status: str, completion: Any, total: int) -> httpx.Response:
        usage = {"completion_tokens": completion, "total_tokens": total}
        return httpx.Response(200, json={"items": [dict(task, status=status, usage=usage)]})

    respx.get(_ENDPOINT).mock(
        side_effect=[
            page("running", 1, 1),
            page("succeeded", True, 1),
            page("succeeded", 1.5, 2),
            page("succeeded", 10, 1),
            page("succeeded", 40594, 40594),
            page("succeeded", 2, 2),
        ]
    )
    for _ in range(6):
        response = await gen_task_get(GenTaskGetInput(task_ids=["scene", "scene"]), fake_ctx)
        assert isinstance(response, GenTaskGetOutput) and len(response.tasks) == 1
    # Observed 4s Seedance 2.0 usage at $7/M. Re-polling never doubles the charge.
    ledger = get_runtime(fake_ctx).budget_ledger
    owner = get_principal(fake_ctx)
    with pytest.raises(BudgetExceededError):
        await ledger.reserve(owner, CostEstimate("video", 0.715843))
    await ledger.reserve(owner, CostEstimate("video", 0.715842))


async def _assert_remaining_budget(ctx: FakeContext, micros: int) -> None:
    ledger, owner = get_runtime(ctx).budget_ledger, get_principal(ctx)
    with pytest.raises(BudgetExceededError):
        await ledger.reserve(owner, CostEstimate("video", (micros + 1) / 1_000_000))
    await ledger.reserve(owner, CostEstimate("video", micros / 1_000_000))


@respx.mock
async def test_unreadable_submit_response_is_uncertain_and_never_replayed(
    fake_ctx: FakeContext,
) -> None:
    submit = respx.post(_ENDPOINT).mock(
        return_value=httpx.Response(
            200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"bad encoding")
        )
    )
    result = await seedance_create_task(SeedanceCreateTaskInput(prompt="Waves"), fake_ctx)
    assert isinstance(result, ToolResult) and result.is_error
    assert submit.call_count == 1
    assert "ambiguous_completion=True" in str(result.content)
    assert "retryable=False" in str(result.content)
    await _assert_remaining_budget(fake_ctx, 930_000)


@respx.mock
async def test_interrupted_first_download_cannot_skip_later_settlements(
    fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = {"alpha": 30_000, "beta": 50_000}
    respx.post(_ENDPOINT).mock(
        side_effect=[httpx.Response(200, json={"id": task_id}) for task_id in usage]
    )
    created = await seedance_create_task(
        SeedanceCreateTaskInput(
            prompt="A leaf floats downstream.", resolution="480p", variations=2
        ),
        fake_ctx,
    )
    assert isinstance(created, SeedanceCreateTaskOutput) and created.submitted == 2
    items = [
        {
            "id": task_id,
            "model": created.model,
            "status": "succeeded",
            "usage": {"completion_tokens": tokens},
            "content": {"video_url": f"https://example.com/{task_id}.mp4"},
        }
        for task_id, tokens in usage.items()
    ]
    respx.get(_ENDPOINT).respond(200, json={"items": items})
    download = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(get_runtime(fake_ctx).artifact_store, "copy_from_trusted_url", download)
    with pytest.raises(asyncio.CancelledError):
        await gen_task_get(
            GenTaskGetInput(task_ids=["beta", "alpha", "beta"], persist_output=True), fake_ctx
        )
    download.assert_awaited_once()
    # Both verified successes cost $0.56 for 80,000 tokens at $7/M.
    await _assert_remaining_budget(fake_ctx, 440_000)


@respx.mock
@pytest.mark.parametrize(
    ("listed_update", "detail_update", "expected_debit"),
    [
        ({}, {}, 280_000),
        ({"content": {"resolution": "480p"}}, {"resolution": "480p"}, 280_000),
        ({"model": ""}, {}, 70_000),
        ({"error": {"code": "failed"}}, {}, 70_000),
        ({"content": {"resolution": "720p"}}, {}, 70_000),
        ({"resolution": "720p"}, {"resolution": "480p"}, 70_000),
        ({"usage": {"completion_tokens": 40_000, "total_tokens": 4}}, {}, 70_000),
        ({}, {"model": "retired-model"}, 70_000),
        ({}, {"id": "unrelated"}, 70_000),
        ({}, {"status": "running"}, 70_000),
        ({}, {"error": {"code": "failed"}}, 70_000),
        ({}, {"usage": None}, 70_000),
        ({}, {"usage": {"completion_tokens": True}}, 70_000),
        ({}, {"usage": {"completion_tokens": 15_000}}, 105_000),
    ],
)
async def test_url_refetch_keeps_only_verified_list_usage_when_detail_omits_it(
    fake_ctx: FakeContext,
    listed_update: dict[str, Any],
    detail_update: dict[str, Any],
    expected_debit: int,
) -> None:
    respx.post(_ENDPOINT).respond(200, json={"id": "scene"})
    created = await seedance_create_task(
        SeedanceCreateTaskInput(prompt="Wind ripples a pond.", resolution="480p"), fake_ctx
    )
    assert isinstance(created, SeedanceCreateTaskOutput) and created.submitted == 1
    task = {"id": "scene", "model": created.model, "status": "succeeded"}
    listed = {**task, "usage": {"completion_tokens": 40_000}, **listed_update}
    detail = {**task, "content": {"video_url": "https://example.com/out.mp4"}, **detail_update}
    respx.get(_ENDPOINT).respond(200, json={"items": [listed]})
    respx.get(f"{_ENDPOINT}/scene").respond(200, json=detail)
    result = await gen_task_get(GenTaskGetInput(task_ids=["scene"]), fake_ctx)
    assert isinstance(result, GenTaskGetOutput)
    if "id" in detail_update or "model" in detail_update:
        assert not result.tasks and [error.task_id for error in result.errors] == ["scene"]
    else:
        assert len(result.tasks) == 1 and not result.errors
    if expected_debit == 280_000:
        [found] = result.tasks
        assert found.usage is not None and found.usage.completion_tokens == 40_000
        assert str(found.outputs[0].source_url) == "https://example.com/out.mp4"
    # Missing or inconsistent evidence keeps the $0.07 estimate. Valid counts cost $7/M.
    await _assert_remaining_budget(fake_ctx, 1_000_000 - expected_debit)


async def test_competing_poll_batches_settle_each_task_once_and_round_individually(
    fake_ctx: FakeContext,
) -> None:
    runtime = get_runtime(fake_ctx)
    ledger, owner = runtime.budget_ledger, get_principal(fake_ctx)
    path = Path(runtime.settings.artifact_dir) / "runtime.sqlite3"
    for name in ("a", "b"):
        reservation = await ledger.reserve(owner, CostEstimate("video", 0.35))
        await ledger.commit(
            reservation, video_charge=VideoCharge("model", Decimal("10.7"), name, False, "480p")
        )

    def poll(count: int) -> list[VideoUsage]:
        return [
            VideoUsage("a", "wrong-model", 1),
            VideoUsage("b", "model", 1, "720p"),
            VideoUsage("b", "model", 0),
            VideoUsage("a", "model", count, "480p"),
            VideoUsage("b", "model", count),
            VideoUsage("a", "model", 1),
        ]

    assert await ledger.reconcile_videos(AuthContext(tenant_id="other"), poll(1)) == 0
    with closing(sqlite3.connect(path)) as db:
        # A failed second write must not leave the first task partially settled.
        db.execute("""
            CREATE TRIGGER ignore_second BEFORE UPDATE OF amount_usd ON budget_reservations
            WHEN OLD.id = (SELECT reservation_id FROM budget_video_charges WHERE task_id='b')
            BEGIN SELECT RAISE(IGNORE); END
        """)
        with pytest.raises(RuntimeError):
            await ledger.reconcile_videos(owner, poll(1))
        db.execute("DROP TRIGGER ignore_second")
    second = BudgetLedger(path, daily_limit_usd=1)
    try:
        counts = [20_003, 30_003]
        with localcontext(prec=3):
            outcomes = await asyncio.gather(
                ledger.reconcile_videos(owner, poll(counts[0])),
                second.reconcile_videos(owner, poll(counts[1])),
            )
        assert sorted(outcomes) == [0, 2]
        count = counts[outcomes.index(2)]
        assert not await second.reconcile_video(
            owner, task_id="a", model_id="model", completion_tokens=1
        )
        await _assert_remaining_budget(fake_ctx, 1_000_000 - 2 * ((count * 107 + 9) // 10))
    finally:
        await second.close()


@respx.mock
@pytest.mark.parametrize("local", [True, False])
async def test_batch_ownership_filters_requested_ids_and_provider_results(
    fake_ctx: FakeContext, monkeypatch: pytest.MonkeyPatch, local: bool
) -> None:
    owner = (
        AuthContext()
        if local
        else AuthContext(principal_id="alice", tenant_id="t", transport="http")
    )
    monkeypatch.setattr("ark_mcp.tools.gen_task_get.get_principal", lambda _ctx: owner)
    store = get_runtime(fake_ctx).ownership_store
    other = owner.model_copy(update={"principal_id": "someone-else"})
    await store.record("modelark", "mine", owner)
    await store.record("modelark", "foreign", other)
    await store.record("modelark", "other-tenant", owner.model_copy(update={"tenant_id": "other"}))
    await store.record("vision-cv", "other-provider", other)
    requested = ["foreign", "unclaimed", "mine", "other-tenant", "other-provider", "mine"]
    allowed = ["unclaimed", "mine", "other-provider"] if local else ["mine"]
    # A provider returning extra tasks must not bypass the ownership check.
    items = [
        {"id": name, "model": "dreamina-seedance-2-0-260128", "status": "running"}
        for name in reversed(requested)
    ]
    route = respx.get(_ENDPOINT).respond(200, json={"items": items})
    result = await gen_task_get(GenTaskGetInput(task_ids=requested), fake_ctx)
    assert route.calls.last.request.url.params.get_list("filter.task_ids") == allowed
    assert isinstance(result, GenTaskGetOutput)
    assert [task.task_id for task in result.tasks] == allowed
    assert [(err.task_id, err.code) for err in result.errors] == [
        (name, "NOT_OWNED") for name in requested if name not in allowed
    ]


@respx.mock
async def test_custom_store_authorization_still_runs_per_id(
    fake_ctx: FakeContext,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class RestrictedStore(SQLiteTaskOwnershipStore):
        async def require_owner(self, provider: str, task_id: str, owner: AuthContext) -> None:
            if task_id == "restricted":
                raise PermissionError("Custom restriction.")

    store = RestrictedStore(tmp_path / "custom.sqlite3")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(get_runtime(fake_ctx), "ownership_store", store)
            item = {"id": "mine", "model": "dreamina-seedance-2-0-260128", "status": "running"}
            route = respx.get(_ENDPOINT).respond(200, json={"items": [item]})
            result = await gen_task_get(GenTaskGetInput(task_ids=["mine", "restricted"]), fake_ctx)
        assert route.calls.last.request.url.params.get_list("filter.task_ids") == ["mine"]
        assert isinstance(result, GenTaskGetOutput)
        assert [(e.task_id, e.message) for e in result.errors] == [
            ("restricted", "Custom restriction.")
        ]
    finally:
        await store.close()

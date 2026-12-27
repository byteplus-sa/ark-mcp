"""Regression laws for durable runtime state, task admission and permit ownership."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import permutations, product
from pathlib import Path

import pytest

from ark_mcp.config.env import Settings
from ark_mcp.domain.artifacts import ArtifactRef, MediaType
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.runtime import (
    BudgetExceededError,
    BudgetLedger,
    CostEstimate,
    ProviderLimiters,
    SQLiteObjectKeyOwnershipStore,
    SQLiteTaskArtifactCache,
    SQLiteTaskOwnershipStore,
    TaskArtifactPersistenceLocks,
    VideoCharge,
    billed_provider_slot,
    build_state_stores,
    claim_task,
    close_runtime_services,
    create_runtime_services,
    get_principal,
)
from ark_mcp.security.auth_context import AuthContext
from ark_mcp.security.task_admission import _json_size
from tests.fixtures.fake_context import FakeContext

ALICE = AuthContext(tenant_id="t", principal_id="a", transport="http")
OTHER_TENANT = AuthContext(tenant_id="u", principal_id="a", transport="http")
OTHER_PRINCIPAL = AuthContext(tenant_id="t", principal_id="b", transport="http")


@pytest.mark.parametrize("capacity,ttl", [(1, 60), (2, 0)])
async def test_live_principal_limit_survives_eviction(capacity: int, ttl: int) -> None:
    """dae1cb1 — remote calls share permits even under TTL or capacity pressure."""
    limiters = ProviderLimiters(
        principal_limit=1, principal_cache_size=capacity, principal_ttl_seconds=ttl
    )
    for current, other in permutations([ALICE, OTHER_TENANT, OTHER_PRINCIPAL], 2):
        async with limiters.acquire("modelark", current):
            assert not (await limiters.principal(other)).locked()
            assert (await limiters.principal(current)).locked()
        assert not (await limiters.principal(current)).locked()


async def test_distinct_principal_tuples_do_not_alias() -> None:
    limiters = ProviderLimiters(principal_limit=1)
    for sep in ("\0", ":", "/"):
        first = AuthContext(tenant_id=f"x{sep}y", principal_id="z", transport="http")
        second = AuthContext(tenant_id="x", principal_id=f"y{sep}z", transport="http")
        async with limiters.acquire("modelark", first):
            assert not (await limiters.principal(second)).locked()


@pytest.mark.parametrize("invalid", [False, True, -1.0, float("inf"), float("-inf"), float("nan")])
async def test_invalid_amounts_cannot_change_available_budget(
    tmp_path: Path, invalid: float
) -> None:
    copied = Settings(_env_file=None).model_copy(update={"daily_budget_usd": invalid})
    with pytest.raises(ValueError):
        build_state_stores(copied, tmp_path / "budget.db")
    with pytest.raises(ValueError):
        BudgetLedger(tmp_path / "budget.db", daily_limit_usd=invalid)
    ledger = BudgetLedger(tmp_path / "budget.db", daily_limit_usd=1)
    try:
        with pytest.raises(ValueError):
            await ledger.reserve(ALICE, CostEstimate("video", invalid))
        held = await ledger.reserve(ALICE, CostEstimate("video", 1))
        with pytest.raises(ValueError):
            await ledger.commit(held, amount_usd=invalid)
        with pytest.raises(BudgetExceededError):
            await ledger.reserve(ALICE, CostEstimate("image", 0.01))
    finally:
        await ledger.close()


async def test_boolean_usage_cannot_replace_a_measured_charge_or_the_estimate(
    tmp_path: Path,
) -> None:
    runtime = await create_runtime_services(Settings(_env_file=None, ARTIFACT_DIR=str(tmp_path)))
    ctx = FakeContext(lifespan_context={"runtime": runtime})
    try:
        for flag, actual in product((False, True), (None, 0, 0.02)):
            async with billed_provider_slot(
                ctx, provider="seed-speech", product="tts", estimated_cost_usd=0.03
            ) as record:
                if actual is not None:
                    record(actual)
                record(flag)
    finally:
        await close_runtime_services(runtime)
    with closing(sqlite3.connect(tmp_path / "runtime.sqlite3")) as db:
        rows = db.execute("SELECT amount_usd, status FROM budget_reservations ORDER BY id")
        assert rows.fetchall() == [(amount, "committed") for amount in (0.03, 0, 0.02)] * 2


async def test_daily_budget_admits_each_exact_decimal_partition(tmp_path: Path) -> None:
    """Check every ordered split of thirty cents and a one-microdollar excess."""
    ledger = BudgetLedger(tmp_path / "budget.db", daily_limit_usd=0.30)
    try:
        for cents in range(31):
            first = await ledger.reserve(ALICE, CostEstimate("video", cents / 100))
            second = await ledger.reserve(ALICE, CostEstimate("image", (30 - cents) / 100))
            with pytest.raises(BudgetExceededError):
                await ledger.reserve(ALICE, CostEstimate("tts", 0.000001))
            await ledger.release(first)
            await ledger.release(second)
    finally:
        await ledger.close()


async def test_full_budget_rejects_positive_charges_regardless_of_precision(tmp_path: Path) -> None:
    ledger = BudgetLedger(tmp_path / "budget.db", daily_limit_usd=0.3)
    try:
        for precision, excess in product((6, 28), (1e-10, 1e-30, 5e-324)):
            with localcontext(prec=precision):
                held = await ledger.reserve(ALICE, CostEstimate("image", 0.3))
                with pytest.raises(BudgetExceededError):
                    await ledger.reserve(ALICE, CostEstimate("image", excess))
                await ledger.release(held)
    finally:
        await ledger.close()


async def test_concurrent_daily_budget_counts_only_active_owner_charges(tmp_path: Path) -> None:
    ledgers = [BudgetLedger(tmp_path / "budget.db", daily_limit_usd=0.3) for _ in range(2)]
    try:
        for owner in (ALICE, OTHER_PRINCIPAL, OTHER_TENANT):
            reservations = await asyncio.gather(
                *(ledgers[i % 2].reserve(owner, CostEstimate("video", 0.01)) for i in range(30))
            )
            for i, reservation in enumerate(reservations):
                if i % 2:
                    await ledgers[0].release(reservation)
                else:
                    await ledgers[1].commit(reservation, amount_usd=0.015)
            results = await asyncio.gather(
                *(ledger.reserve(owner, CostEstimate("image", 0.075)) for ledger in ledgers),
                return_exceptions=True,
            )
            assert sum(isinstance(result, BudgetExceededError) for result in results) == 1
            assert sum(not isinstance(result, BaseException) for result in results) == 1
    finally:
        for ledger in ledgers:
            await ledger.close()


async def test_budget_rechecks_other_connections_and_utc_rollover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 1, 1, 23, 59, tzinfo=UTC)

    class Clock:
        @staticmethod
        def now(_zone: object) -> datetime:
            return now

    monkeypatch.setattr("ark_mcp.runtime.datetime", Clock)
    ledger, other = [BudgetLedger(tmp_path / "budget.db", daily_limit_usd=0.3) for _ in range(2)]
    try:
        charge = CostEstimate("image", 0.1)
        for owner in (ALICE, OTHER_TENANT, OTHER_PRINCIPAL):
            for _ in range(2):
                await ledger.commit(await ledger.reserve(owner, charge))
            competing = await other.reserve(owner, charge)
            with pytest.raises(BudgetExceededError):
                await ledger.reserve(owner, charge)
            await other.release(competing)
            await ledger.commit(await ledger.reserve(owner, charge))
        now += timedelta(minutes=1)
        await ledger.reserve(OTHER_PRINCIPAL, CostEstimate("image", 0.3))
    finally:
        await ledger.close()
        await other.close()


async def test_budget_survives_ignored_inserts_rollbacks_and_trigger_writes(tmp_path: Path) -> None:
    database = tmp_path / "budget.db"
    ledger = BudgetLedger(database, daily_limit_usd=0.3)
    try:
        with closing(sqlite3.connect(database)) as db:
            db.executescript(
                """
                CREATE TRIGGER ignore_insert BEFORE INSERT ON budget_reservations
                WHEN NEW.product = 'ignored' BEGIN SELECT RAISE(IGNORE); END;
                CREATE TRIGGER rollback_insert AFTER INSERT ON budget_reservations
                WHEN NEW.product = 'rollback' BEGIN SELECT RAISE(ROLLBACK, 'reverted'); END;
                CREATE TRIGGER adjust_insert AFTER INSERT ON budget_reservations
                WHEN NEW.product = 'adjusted' BEGIN
                    UPDATE budget_reservations SET amount_usd = 0.2 WHERE id = NEW.id;
                END;
                """
            )
        for _ in range(2):
            await ledger.commit(await ledger.reserve(ALICE, CostEstimate("image", 0.05)))
        with pytest.raises(RuntimeError):
            await ledger.reserve(ALICE, CostEstimate("ignored", 0.2))
        with pytest.raises(sqlite3.IntegrityError):
            await ledger.reserve(ALICE, CostEstimate("rollback", 0.2))
        await ledger.reserve(ALICE, CostEstimate("adjusted", 0.1))
        with pytest.raises(BudgetExceededError):
            await ledger.reserve(ALICE, CostEstimate("image", 0.1))
    finally:
        await ledger.close()


async def test_budget_uses_stored_real_for_large_integer_charges(tmp_path: Path) -> None:
    # SQLite rounds this integer up to the next representable REAL.
    price = 2**53 + 3
    ledger = BudgetLedger(tmp_path / "budget.db", daily_limit_usd=float(price))
    try:
        await ledger.reserve(ALICE, CostEstimate("video", price))
        with pytest.raises(BudgetExceededError):
            await ledger.reserve(ALICE, CostEstimate("image", 0.01))
    finally:
        await ledger.close()


@pytest.mark.parametrize("rate", ["-1", "NaN", "sNaN", "-Infinity", "Infinity"])
def test_invalid_video_rates_rejected_before_dispatch(rate: str) -> None:
    with pytest.raises(ValueError):
        VideoCharge("model", Decimal(rate))


async def test_video_settlement_is_owner_scoped_and_once_across_reconnects(tmp_path: Path) -> None:
    path = tmp_path / "video.db"
    metadata = {"task_id": "draft", "model_id": "model"}
    ledger = BudgetLedger(path)
    charge = VideoCharge(
        **metadata, rate_per_million=Decimal("10.7"), has_video=True, resolution="480p"
    )
    try:
        held = await ledger.reserve(ALICE, CostEstimate("video", 0.35))
        await ledger.commit(held, video_charge=charge)
        assert await ledger.video_input_flag(ALICE, **metadata) is True
    finally:
        await ledger.close()

    ledgers = [BudgetLedger(path, daily_limit_usd=1) for _ in range(2)]
    try:
        left, right = ledgers
        for owner in (OTHER_PRINCIPAL, OTHER_TENANT):
            assert await left.video_input_flag(owner, **metadata) is None
            assert not await left.reconcile_video(owner, **metadata, completion_tokens=1)
        for key in ("task_id", "model_id", "resolution"):
            assert not await left.reconcile_video(
                ALICE, **(metadata | {key: "mismatch"}), completion_tokens=1
            )
        for bad_count in (None, -1, 0, True, 2.5, "1", 2**53 + 1):
            assert not await left.reconcile_video(ALICE, **metadata, completion_tokens=bad_count)

        # Both the writer and a different connection can hold an old balance.
        for ledger in ledgers:
            await ledger.commit(await ledger.reserve(ALICE, CostEstimate("image", 0.0)))
        counts = [40_001, 50_001] * 4
        with localcontext(prec=3):
            outcomes = await asyncio.gather(
                *(
                    ledgers[i % 2].reconcile_video(
                        ALICE, **metadata, completion_tokens=n, resolution="480p"
                    )
                    for i, n in enumerate(counts)
                )
            )
        assert outcomes.count(True) == 1
        winner = counts[outcomes.index(True)]
        remaining = 1_000_000 - ((winner * 107 + 9) // 10)
        for ledger in ledgers:
            with pytest.raises(BudgetExceededError):
                await ledger.reserve(ALICE, CostEstimate("image", (remaining + 1) / 1_000_000))
        await left.reserve(ALICE, CostEstimate("image", remaining / 1_000_000))
        # A repeated ID cannot steal even a completed link or change the original rate.
        other = await right.reserve(OTHER_PRINCIPAL, CostEstimate("video", 0.1))
        duplicate = VideoCharge(**metadata, rate_per_million=Decimal(0), has_video=False)
        await right.commit(other, video_charge=duplicate)
        assert await right.video_input_flag(ALICE, **metadata) is True
        assert await right.video_input_flag(OTHER_PRINCIPAL, **metadata) is None
        assert not await right.reconcile_video(OTHER_PRINCIPAL, **metadata, completion_tokens=1)
    finally:
        for ledger in ledgers:
            await ledger.close()


async def test_video_usage_preserves_legacy_rows_original_day_and_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            """
            CREATE TABLE budget_reservations(
                id INTEGER PRIMARY KEY AUTOINCREMENT, usage_date TEXT, principal_id TEXT,
                tenant_id TEXT, product TEXT, amount_usd REAL, status TEXT
            );
            INSERT INTO budget_reservations VALUES (1, '2026-01-01', 'a', 't', 'video', 0.1, 'committed');
            """
        )
    now = datetime(2026, 1, 1, 23, 59, tzinfo=UTC)

    class Clock:
        @staticmethod
        def now(_zone: object) -> datetime:
            return now

    monkeypatch.setattr("ark_mcp.runtime.datetime", Clock)
    ledger = BudgetLedger(path, daily_limit_usd=0.3)
    try:
        assert not await ledger.reconcile_video(
            ALICE, task_id="old", model_id="model", completion_tokens=1
        )
        held = await ledger.reserve(ALICE, CostEstimate("video", 0.2))
        await ledger.commit(held, video_charge=VideoCharge("model", Decimal("11.7"), "new", False))
        now += timedelta(minutes=1)
        await ledger.commit(await ledger.reserve(ALICE, CostEstimate("image", 0.3)))
        assert await ledger.reconcile_video(
            ALICE, task_id="new", model_id="model", completion_tokens=100_000
        )
        assert await ledger.video_input_flag(ALICE, task_id="new", model_id="model") is False
        with closing(sqlite3.connect(path)) as db:
            assert db.execute(
                "SELECT usage_date, amount_usd FROM budget_reservations ORDER BY id"
            ).fetchall() == [
                ("2026-01-01", 0.1),
                ("2026-01-01", 1.17),
                ("2026-01-02", 0.3),
            ]
        assert await ledger.prune(0) == 2
        with closing(sqlite3.connect(path)) as db:
            assert not db.execute("SELECT 1 FROM budget_video_charges").fetchone()
    finally:
        await ledger.close()


async def test_free_video_settlement_survives_rollback_and_cancellation(tmp_path: Path) -> None:
    runtime = await create_runtime_services(
        Settings(_env_file=None, ARTIFACT_DIR=str(tmp_path), DAILY_BUDGET_USD=0.35)
    )
    ctx = FakeContext(lifespan_context={"runtime": runtime})
    ledger, owner = runtime.budget_ledger, get_principal(ctx)
    charge = VideoCharge("model", Decimal(0))
    metadata = {"task_id": "accepted", "model_id": "model"}
    try:
        with pytest.raises(asyncio.CancelledError):
            async with billed_provider_slot(
                ctx,
                provider="modelark",
                product="video",
                estimated_cost_usd=0.35,
                video_charge=charge,
            ):
                charge.task_id = "accepted"
                raise asyncio.CancelledError
        with closing(sqlite3.connect(tmp_path / "runtime.sqlite3")) as db:
            db.executescript(
                """
                CREATE TRIGGER ignore_charge BEFORE UPDATE OF amount_usd ON budget_reservations
                BEGIN SELECT RAISE(IGNORE); END;
                """
            )
            with pytest.raises(RuntimeError):
                await ledger.reconcile_video(owner, **metadata, completion_tokens=1)
            db.execute("DROP TRIGGER ignore_charge")
        with pytest.raises(BudgetExceededError):
            await ledger.reserve(owner, CostEstimate("image", 0.01))
        assert await ledger.reconcile_video(owner, **metadata, completion_tokens=1)
        assert not await ledger.reconcile_video(owner, **metadata, completion_tokens=100)
        await ledger.reserve(owner, CostEstimate("image", 0.35))
    finally:
        await close_runtime_services(runtime)


async def test_tracking_cannot_reopen_released_or_already_measured_charges(tmp_path: Path) -> None:
    ledger = BudgetLedger(tmp_path / "budget.db")
    try:
        for product, outcome in (
            ("image", "estimate"),
            ("video", "released"),
            ("video", "measured"),
        ):
            held = await ledger.reserve(ALICE, CostEstimate(product, 0.1))
            if outcome == "released":
                await ledger.release(held)
            elif outcome == "measured":
                await ledger.commit(held, amount_usd=0.01)
            await ledger.commit(held, video_charge=VideoCharge("model", Decimal("7"), outcome))
            assert not await ledger.reconcile_video(
                ALICE, task_id=outcome, model_id="model", completion_tokens=50_000
            )
    finally:
        await ledger.close()


async def test_video_link_trigger_cannot_hide_a_balance_change(tmp_path: Path) -> None:
    path = tmp_path / "budget.db"
    ledger = BudgetLedger(path, daily_limit_usd=0.3)
    try:
        with closing(sqlite3.connect(path)) as db:
            db.executescript(
                """
                CREATE TRIGGER adjust_budget AFTER INSERT ON budget_video_charges BEGIN
                    UPDATE budget_reservations SET amount_usd = 0.3 WHERE id = NEW.reservation_id;
                END;
                """
            )
        held = await ledger.reserve(ALICE, CostEstimate("video", 0.1))
        await ledger.commit(held, video_charge=VideoCharge("model", Decimal("7"), "task"))
        with pytest.raises(BudgetExceededError):
            await ledger.reserve(ALICE, CostEstimate("image", 0.000001))
    finally:
        await ledger.close()


async def test_repeated_provider_ids_never_shift_existing_ownership(tmp_path: Path) -> None:
    runtime = await create_runtime_services(Settings(_env_file=None, ARTIFACT_DIR=str(tmp_path)))
    ctx = FakeContext(lifespan_context={"runtime": runtime})
    try:
        await runtime.ownership_store.record("modelark", "same", ALICE)
        with pytest.raises(PermissionError):
            await claim_task(ctx, "modelark", "same")
        await runtime.ownership_store.require_owner("modelark", "same", ALICE)
        await asyncio.gather(*(claim_task(ctx, "vision-cv", "same") for _ in range(3)))
        await runtime.ownership_store.require_owner("vision-cv", "same", get_principal(ctx))
        with pytest.raises(PermissionError):
            await runtime.ownership_store.require_owner("vision-cv", "same", OTHER_PRINCIPAL)
    finally:
        await close_runtime_services(runtime)


@pytest.mark.parametrize("limit", [1, 2, 3, 10])
async def test_keyset_walk_visits_each_legacy_and_current_task_once(
    tmp_path: Path, limit: int
) -> None:
    database = tmp_path / "tasks.db"
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
    ids = ["id3", "id1", "id2"]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "CREATE TABLE task_ownership (task_id TEXT PRIMARY KEY, "
            "principal_id TEXT, tenant_id TEXT, created_at TEXT)"
        )
        db.executemany(
            "INSERT INTO task_ownership VALUES (?, ?, ?, ?)",
            [(i, ALICE.principal_id, ALICE.tenant_id, start.isoformat()) for i in ids],
        )
    store = SQLiteTaskOwnershipStore(database)
    try:
        await store.record("modelark", "new", ALICE)
        await store.record("modelark", "other", OTHER_TENANT)
        await store.record("vision-cv", "foreign", ALICE)
        for since in (start - timedelta(seconds=1), start):
            cursor = None
            seen = []
            for _ in range(len(ids) + 2):
                page = await store.list_owned_tasks(
                    "modelark", ALICE, since=since, before=cursor, limit=limit
                )
                if not page:
                    break
                seen.extend(task.task_id for task in page)
                cursor = (page[-1].created_at, page[-1].task_id)
            assert seen == ["new", *sorted(ids, reverse=True)]
    finally:
        await store.close()


async def test_only_a_successful_key_lookup_extends_retention(tmp_path: Path) -> None:
    """8a0b08e — cross-tenant access attempts must not refresh old keys."""
    database = tmp_path / "keys.db"
    store = SQLiteObjectKeyOwnershipStore(database)
    owners = (ALICE, OTHER_TENANT, OTHER_PRINCIPAL)
    pairs = list(product(owners, repeat=2))
    try:
        for index, (owner, _) in enumerate(pairs):
            await store.record(str(index), owner)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "UPDATE object_key_ownership SET created_at = ?",
                ((datetime.now(UTC) - timedelta(days=3)).isoformat(),),
            )
        for index, (owner, caller) in enumerate(pairs):
            if owner == caller:
                await store.require_owner(str(index), caller)
            else:
                with pytest.raises(PermissionError):
                    await store.require_owner(str(index), caller)
        assert await store.prune(2) == len(pairs) - len(owners)
        for index, (owner, caller) in enumerate(pairs):
            if owner == caller:
                await store.require_owner(str(index), owner)
            else:
                with pytest.raises(PermissionError):
                    await store.require_owner(str(index), owner)
    finally:
        await store.close()


async def test_claim_has_one_winner_per_namespace_across_connections(tmp_path: Path) -> None:
    """62a7078 — claiming execution once cannot reassign job or provider ownership."""
    database = tmp_path / "claims.db"
    stores = [SQLiteTaskOwnershipStore(database) for _ in range(2)]
    try:
        for namespace in ("mcp", "mcp-execution", "modelark", "vision-cv"):
            for index, owners in enumerate(permutations((ALICE, OTHER_TENANT, OTHER_PRINCIPAL))):
                task_id = f"job-{index}"
                claims = await asyncio.gather(
                    *(
                        stores[i % 2].claim(namespace, task_id, owner)
                        for i, owner in enumerate(owners)
                    )
                )
                assert sum(claims) == 1
                for caller, won in zip(owners, claims, strict=True):
                    if won:
                        await stores[0].require_owner(namespace, task_id, caller)
                    else:
                        with pytest.raises(PermissionError):
                            await stores[1].require_owner(namespace, task_id, caller)
    finally:
        for store in stores:
            await store.close()


async def test_displaced_legacy_rows_cannot_replace_current_state(tmp_path: Path) -> None:
    """A partial migration can leave both old and provider-scoped tables."""
    database = tmp_path / "partial.db"
    owners = SQLiteTaskOwnershipStore(database)
    cache = SQLiteTaskArtifactCache(database)
    try:
        await owners.record("modelark", "old", ALICE)
        await cache.set("modelark", "old", {"current": None})
    finally:
        await owners.close()
        await cache.close()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "CREATE TABLE task_ownership_legacy AS "
            "SELECT task_id, ? AS principal_id, tenant_id, created_at FROM task_ownership",
            (OTHER_PRINCIPAL.principal_id,),
        )
        db.execute(
            "CREATE TABLE task_artifacts_legacy AS "
            "SELECT task_id, ? AS artifacts_json, created_at FROM task_artifacts",
            (json.dumps({"stale": None}),),
        )
    owners = SQLiteTaskOwnershipStore(database)
    cache = SQLiteTaskArtifactCache(database)
    try:
        await owners.require_owner("modelark", "old", ALICE)
        assert await cache.get("modelark", "old") == {"current": None}
    finally:
        await owners.close()
        await cache.close()


async def test_cache_preserves_legacy_paths_and_null_roles(tmp_path: Path) -> None:
    cache = SQLiteTaskArtifactCache(tmp_path / "cache.db")
    try:
        for path in (None, "東京/🎞️.mp4", "clip-\udcff.mp4"):
            ref = ArtifactRef(
                id="id",
                uri="seed-media://artifacts/id",
                media_type=MediaType.VIDEO,
                mime_type="video/mp4",
                created_at=datetime.now(UTC).isoformat(),
                local_path=path,
            )
            entries = {"video": ref, "last_frame": None}
            await cache.set("modelark", "id", entries)
            assert await cache.get("modelark", "id") == entries
            assert await cache.pop("modelark", "id") == entries
    finally:
        await cache.close()


@pytest.mark.parametrize("capacity", [1, 2, 3])
async def test_cache_tracks_newest_provider_pairs_after_resize(
    tmp_path: Path, capacity: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """258b5e9, 0a11bfd — overwrites refresh age and pop consumes only its own entry."""
    database = tmp_path / "cache.db"
    now = datetime.now(UTC)

    class Clock:
        fromisoformat = datetime.fromisoformat

        @staticmethod
        def now(_zone: object) -> datetime:
            nonlocal now
            now += timedelta(milliseconds=1)
            return now

    monkeypatch.setattr("ark_mcp.runtime.datetime", Clock)
    keys = list(product(("modelark", "vision-cv"), ("x", "y")))
    cache = SQLiteTaskArtifactCache(database)
    expected = {}
    try:
        for key in keys:
            expected[key] = {"initial": None}
            await cache.set(*key, expected[key])
    finally:
        await cache.close()
    cache = SQLiteTaskArtifactCache(database, max_size=capacity)
    try:
        for step, key in enumerate([keys[0], *reversed(keys), *keys]):
            expected.pop(key, None)
            expected[key] = {str(step): None}
            while len(expected) > capacity:
                del expected[next(iter(expected))]
            await cache.set(*key, expected[key])
            for candidate in keys:
                assert await cache.get(*candidate) == expected.get(candidate)
        for key in keys:
            assert await cache.pop(*key) == expected.get(key)
            assert await cache.get(*key) is None
    finally:
        await cache.close()


def test_admission_counts_exact_wire_bytes_for_nested_json() -> None:
    """6318b5a — exercise escaping, chunk boundaries and nested containers."""
    for n, marker, leaf in product(
        (0, 65535, 65536, 65537),
        ("", '"', "\\", "\u0000", "鳥", "🐚"),
        (None, False, 12, 0.5, {}, []),
    ):
        value = {marker: ["x" * n + marker, {"item": leaf}], "input": {"v": [leaf, marker]}}
        assert _json_size(value) == len(json.dumps(value).encode("utf-8"))


async def test_failed_dispatch_settles_once_by_billing_risk(tmp_path: Path) -> None:
    """5bd0821, f271158 — timeout and ambiguity determine billing, independent of retries."""
    runtime = await create_runtime_services(Settings(_env_file=None, ARTIFACT_DIR=str(tmp_path)))
    ctx = FakeContext(lifespan_context={"runtime": runtime})
    expected = []
    try:
        for code, ambiguous, retryable in product(
            ("TIMEOUT", "TRANSPORT_ERROR", "BAD_REQUEST"), (None, False, True), (False, True)
        ):
            error = NormalizedProviderError(
                provider="seed-speech",
                operation="tts",
                code=code,
                message="Synthetic failure",
                retryable=retryable,
                ambiguous_completion=ambiguous,
            )
            with pytest.raises(ProviderError):
                async with billed_provider_slot(
                    ctx, provider="seed-speech", product="tts", estimated_cost_usd=0.01
                ):
                    raise ProviderError(error)
            expected.append("committed" if ambiguous or code == "TIMEOUT" else "released")
    finally:
        await close_runtime_services(runtime)
    with closing(sqlite3.connect(tmp_path / "runtime.sqlite3")) as db:
        assert [
            row[0] for row in db.execute("SELECT status FROM budget_reservations ORDER BY id")
        ] == expected


async def test_single_flight_waiters_share_one_result_only_until_last_exit() -> None:
    """0a11bfd, 2cad719, 5bd0821 — a cancelled waiter cannot split a task's lock."""
    registry = TaskArtifactPersistenceLocks()

    async def waiter(entered: asyncio.Event) -> None:
        entered.set()
        async with registry.acquire("modelark", "id") as group:
            assert group.artifacts == {"cached": None}

    for cancelled in range(3):
        entered = [asyncio.Event() for _ in range(3)]
        async with registry.acquire("modelark", "id") as first:
            tasks = [asyncio.create_task(waiter(event)) for event in entered]
            await asyncio.gather(*(e.wait() for e in entered))
            tasks[cancelled].cancel()
            with pytest.raises(asyncio.CancelledError):
                await tasks.pop(cancelled)
            first.artifacts = {"cached": None}
        await asyncio.gather(*tasks)
        async with registry.acquire("modelark", "id") as next_group:
            assert next_group.artifacts is None

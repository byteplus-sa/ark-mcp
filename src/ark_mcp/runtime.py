"""Process-lifetime services shared by tools and resources.

The FastMCP lifespan owns this container. Keeping artifact persistence,
concurrency controls, ownership, and budget state here prevents request-scoped
limiters and mutable server-module globals from leaking across test servers.
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import MAX_PREC, Decimal, DecimalException, localcontext
from decimal import Context as DecimalContext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from weakref import WeakValueDictionary

from cachetools import TTLCache
from fastmcp.server.dependencies import get_access_token
from pydantic import TypeAdapter, ValidationError

from ark_mcp.artifacts.filesystem_store import FilesystemArtifactStore
from ark_mcp.artifacts.object_storage_store import ObjectStorageArtifactStore
from ark_mcp.config.env import Settings
from ark_mcp.domain.artifacts import ArtifactRef
from ark_mcp.domain.errors import ProviderError
from ark_mcp.domain.pricing import valid_usd_amount
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.logger import warning as log_warning
from ark_mcp.observability.metrics import BUDGET_REJECTIONS
from ark_mcp.providers.modelark.moderation_limits import ModerationQueryLimiter
from ark_mcp.providers.modelark.pricing import (
    PriceBook,
    live_pricing_enabled,
    run_price_refresher,
    use_price_book,
)
from ark_mcp.security.auth_context import AuthContext, PrincipalContext
from ark_mcp.security.safe_downloader import SafeDownloader

if TYPE_CHECKING:
    from collections.abc import Coroutine, Sequence

    from fastmcp import Context, FastMCP

    from ark_mcp.artifacts.store import ArtifactStore

ProviderKey = Literal["modelark", "modelark-openapi", "seed-speech", "vision-cv", "tos", "s3"]


def _open_sqlite_connection(database_path: Path) -> sqlite3.Connection:
    """Open a WAL-mode SQLite connection safe for thread-offloaded access.

    ``check_same_thread=False`` is required because database access is
    dispatched to worker threads via :func:`asyncio.to_thread`. Each store owns an
    ``asyncio.Lock`` that serializes access to its connection object, so at
    most one thread touches a given connection at a time.
    """
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, check_same_thread=False)
    connection.execute("PRAGMA journal_mode=WAL").fetchone()
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


async def _settle_worker[T](worker: asyncio.Task[T]) -> T:
    """Wait for a worker even if the caller receives another cancellation."""
    while not worker.done():
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            continue
    return worker.result()


async def _run_locked[T](
    lock: asyncio.Lock,
    func: Callable[[], T],
    *,
    on_cancel: Callable[[T], None] | None = None,
) -> T:
    """Run a synchronous closure off the loop while holding ``lock``.

    The lock serializes access to a store's ``sqlite3.Connection``, and
    ``asyncio.to_thread`` moves the synchronous database call off the event
    loop so a slow commit cannot block unrelated MCP requests.
    """
    async with lock:
        worker = asyncio.create_task(asyncio.to_thread(func))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            # Cancelling the await does not stop an in-flight SQLite operation.
            # Keep exclusive ownership through its result and any compensation.
            try:
                updated = await _settle_worker(worker)
                if on_cancel is not None:
                    await _settle_worker(asyncio.create_task(asyncio.to_thread(on_cancel, updated)))
            except Exception:
                log_warning("sqlite_cancellation_settlement_failed")
            raise


class ProviderLimiters:
    """Shared provider and bounded per-principal concurrency controls."""

    def __init__(
        self,
        *,
        provider_limit: int = 5,
        principal_limit: int = 3,
        principal_cache_size: int = 10_000,
        principal_ttl_seconds: int = 86_400,
    ) -> None:
        if provider_limit <= 0 or principal_limit <= 0:
            raise ValueError("Concurrency limits must be positive.")
        self._provider = {
            "modelark": asyncio.Semaphore(provider_limit),
            "modelark-openapi": asyncio.Semaphore(provider_limit),
            "seed-speech": asyncio.Semaphore(provider_limit),
            "vision-cv": asyncio.Semaphore(provider_limit),
            "tos": asyncio.Semaphore(provider_limit),
            "s3": asyncio.Semaphore(provider_limit),
        }
        self.modelark_seed_audio = asyncio.Semaphore(2)
        self._principal_limit = principal_limit
        self._principals: TTLCache[tuple[str, str], asyncio.Semaphore] = TTLCache(
            maxsize=principal_cache_size,
            ttl=principal_ttl_seconds,
        )
        # An eviction must never split a holder/waiter group across two semaphores.
        self._live: WeakValueDictionary[tuple[str, str], asyncio.Semaphore] = WeakValueDictionary()
        self._cache_lock = asyncio.Lock()

    def provider(self, provider: ProviderKey) -> asyncio.Semaphore:
        return self._provider[provider]

    async def principal(self, owner: AuthContext) -> asyncio.Semaphore:
        key = (owner.tenant_id, owner.principal_id)
        async with self._cache_lock:
            limiter = self._principals.get(key)
            if limiter is None:
                limiter = self._live.get(key)
                if limiter is None:
                    limiter = self._live[key] = asyncio.Semaphore(self._principal_limit)
                self._principals[key] = limiter
            return limiter

    @asynccontextmanager
    async def acquire(
        self,
        provider: ProviderKey,
        owner: AuthContext,
    ) -> AsyncIterator[None]:
        if owner.is_local:
            # A local stdio principal is a single trusted caller; the
            # per-principal semaphore would otherwise cap ALL concurrent calls
            # across every provider at ``principal_limit``, below the
            # per-provider limit. Bound local concurrency by provider only.
            async with self.provider(provider):
                yield
        else:
            principal_limiter = await self.principal(owner)
            async with self.provider(provider), principal_limiter:
                yield


@dataclass(frozen=True, slots=True)
class OwnedTask:
    """A provider task ID owned by one principal, with its recording time."""

    task_id: str
    created_at: datetime


class TaskOwnershipStore(Protocol):
    async def claim(self, provider: str, task_id: str, owner: AuthContext) -> bool: ...

    async def record(self, provider: str, task_id: str, owner: AuthContext) -> None: ...

    async def require_owner(self, provider: str, task_id: str, owner: AuthContext) -> None: ...

    async def list_owned_tasks(
        self,
        provider: str,
        owner: AuthContext,
        *,
        since: datetime,
        before: tuple[datetime, str] | None,
        limit: int,
    ) -> list[OwnedTask]: ...

    async def prune(self, max_age_days: int) -> int: ...

    async def ping(self) -> None: ...

    async def close(self) -> None: ...


class ObjectKeyOwnershipStore(Protocol):
    """Ownership ledger for object-storage keys minted by ``media_upload``."""

    async def record(self, object_key: str, owner: AuthContext) -> None: ...

    async def require_owner(self, object_key: str, owner: AuthContext) -> None: ...

    async def prune(self, max_age_days: int) -> int: ...

    async def ping(self) -> None: ...

    async def close(self) -> None: ...


class TaskArtifactCache(Protocol):
    async def get(self, provider: str, task_id: str) -> dict[str, ArtifactRef | None] | None: ...

    async def set(
        self,
        provider: str,
        task_id: str,
        artifacts: dict[str, ArtifactRef | None],
    ) -> None: ...

    async def pop(self, provider: str, task_id: str) -> dict[str, ArtifactRef | None] | None: ...

    async def prune_expired(self) -> int: ...

    async def clear(self) -> None: ...

    async def close(self) -> None: ...


@dataclass(slots=True)
class _TaskArtifactLockEntry:
    lock: asyncio.Lock
    users: int = 0
    artifacts: dict[str, ArtifactRef | None] | None = None


class TaskArtifactPersistenceLocks:
    """Bounded-lifetime task locks for artifact persistence single-flight."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], _TaskArtifactLockEntry] = {}

    @asynccontextmanager
    async def acquire(self, provider: str, task_id: str) -> AsyncIterator[_TaskArtifactLockEntry]:
        """Serialize persistence for one provider task while leaving other tasks concurrent."""
        key = (provider, task_id)
        # The runtime owns one event loop. Keep both registry mutations
        # synchronous so cancellation cannot strand a reference in cleanup.
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = _TaskArtifactLockEntry(lock=asyncio.Lock())
        entry.users += 1
        try:
            async with entry.lock:
                yield entry
        finally:
            entry.users -= 1
            if entry.users == 0:
                del self._entries[key]


def _utc_timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


class _SQLiteStore:
    """One serialized connection per runtime store and atomic single-statement writes."""

    def __init__(self, database_path: Path) -> None:
        self._connection = _open_sqlite_connection(database_path)
        self._lock = asyncio.Lock()

    async def _write(self, query: str, *params: str) -> int:
        def _run() -> int:
            with self._connection:
                return self._connection.execute(query, params).rowcount

        return await _run_locked(self._lock, _run)

    def _table_exists(self, table: str) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        return row is not None

    async def ping(self) -> None:
        await _run_locked(self._lock, lambda: self._connection.execute("SELECT 1").fetchone())

    async def close(self) -> None:
        await _run_locked(self._lock, self._connection.close)


class SQLiteTaskOwnershipStore(_SQLiteStore):
    """Small single-instance ownership database for provider task IDs."""

    NOT_OWNED = "Task is not owned by the current principal."

    def __init__(self, database_path: Path) -> None:
        super().__init__(database_path)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Create or migrate the ownership table to provider-scoped keys."""
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            columns = {
                str(row[1])
                for row in self._connection.execute("PRAGMA table_info(task_ownership)").fetchall()
            }
            legacy_exists = self._table_exists("task_ownership_legacy")
            if columns and "provider" not in columns:
                if legacy_exists:
                    self._connection.execute(
                        """
                        INSERT OR REPLACE INTO task_ownership_legacy
                        SELECT task_id, principal_id, tenant_id, created_at FROM task_ownership
                        """
                    )
                    self._connection.execute("DROP TABLE task_ownership")
                else:
                    self._connection.execute(
                        "ALTER TABLE task_ownership RENAME TO task_ownership_legacy"
                    )
                legacy_exists = True
            self._create_table()
            if legacy_exists:
                self._connection.execute(
                    """
                    INSERT INTO task_ownership(
                        provider, task_id, principal_id, tenant_id, created_at
                    )
                    SELECT 'modelark', task_id, principal_id, tenant_id, created_at
                    FROM task_ownership_legacy WHERE true
                    ON CONFLICT(provider, task_id) DO NOTHING
                    """
                )
                self._connection.execute("DROP TABLE task_ownership_legacy")

            # Legacy .isoformat() omitted zero microseconds. Without normalization,
            # a whole-second row sorts before its own exclusive page cursor forever.
            version = self._connection.execute("PRAGMA user_version").fetchone()[0]
            if legacy_exists or version == 0:
                self._connection.execute(
                    """
                    UPDATE task_ownership
                    SET created_at = substr(created_at, 1, 19) || '.000000+00:00'
                    WHERE created_at GLOB '????-??-??T??:??:??+00:00'
                    """
                )
                if version == 0:
                    self._connection.execute("PRAGMA user_version=1")

    def _create_table(self) -> None:
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS task_ownership (
                provider TEXT NOT NULL,
                task_id TEXT NOT NULL,
                principal_id TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(provider, task_id)
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS task_ownership_owner_created
            ON task_ownership(provider, tenant_id, principal_id, created_at, task_id)
            """
        )

    async def record(self, provider: str, task_id: str, owner: AuthContext) -> None:
        await self._write(
            """
            INSERT INTO task_ownership(provider, task_id, principal_id, tenant_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(provider, task_id) DO UPDATE SET
                principal_id = excluded.principal_id,
                tenant_id = excluded.tenant_id
            """,
            provider,
            task_id,
            owner.principal_id,
            owner.tenant_id,
            _utc_timestamp(datetime.now(UTC)),
        )

    async def claim(self, provider: str, task_id: str, owner: AuthContext) -> bool:
        inserted = await self._write(
            """
            INSERT INTO task_ownership(provider, task_id, principal_id, tenant_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(provider, task_id) DO NOTHING
            """,
            provider,
            task_id,
            owner.principal_id,
            owner.tenant_id,
            _utc_timestamp(datetime.now(UTC)),
        )
        return inserted == 1

    async def require_owner(self, provider: str, task_id: str, owner: AuthContext) -> None:
        if not await self.owned_task_ids(provider, [task_id], owner):
            raise PermissionError(self.NOT_OWNED)

    async def owned_task_ids(
        self, provider: str, task_ids: Sequence[str], owner: AuthContext
    ) -> set[str]:
        """Check a poll in one read snapshot. Only a local caller can use unclaimed IDs."""
        ids = tuple(task_ids)

        def _run() -> set[str]:
            allowed = set()
            identity = owner.principal_id, owner.tenant_id
            with self._connection as db:
                db.execute("BEGIN")
                for task_id in ids:
                    row = db.execute(
                        "SELECT principal_id, tenant_id FROM task_ownership "
                        "WHERE provider = ? AND task_id = ?",
                        (provider, task_id),
                    ).fetchone()
                    if row == identity or (row is None and owner.is_local):
                        allowed.add(task_id)
            return allowed

        return await _run_locked(self._lock, _run)

    async def list_owned_tasks(
        self,
        provider: str,
        owner: AuthContext,
        *,
        since: datetime,
        before: tuple[datetime, str] | None,
        limit: int,
    ) -> list[OwnedTask]:
        """Return owned task IDs recorded at or after ``since``, newest first.

        ``before`` is an exclusive ``(created_at, task_id)`` keyset cursor.
        """
        query = """
            SELECT task_id, created_at FROM task_ownership
            WHERE provider = ? AND tenant_id = ? AND principal_id = ? AND created_at >= ?
        """
        params: list[str | int] = [
            provider,
            owner.tenant_id,
            owner.principal_id,
            _utc_timestamp(since),
        ]
        if before is not None:
            query += " AND (created_at, task_id) < (?, ?)"
            params.extend([_utc_timestamp(before[0]), before[1]])
        query += " ORDER BY created_at DESC, task_id DESC LIMIT ?"
        params.append(limit)

        def _run() -> list[tuple[str, str]]:
            return self._connection.execute(query, params).fetchall()

        rows = await _run_locked(self._lock, _run)
        return [
            OwnedTask(task_id=str(task_id), created_at=datetime.fromisoformat(str(created_at)))
            for task_id, created_at in rows
        ]

    async def prune(self, max_age_days: int) -> int:
        cutoff = _utc_timestamp(datetime.now(UTC) - timedelta(days=max_age_days))
        return await self._write("DELETE FROM task_ownership WHERE created_at < ?", cutoff)


class SQLiteObjectKeyOwnershipStore(_SQLiteStore):
    """SQLite ownership ledger for object-storage keys (``media_upload``)."""

    def __init__(self, database_path: Path) -> None:
        super().__init__(database_path)
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS object_key_ownership (
                object_key TEXT NOT NULL PRIMARY KEY,
                principal_id TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

    async def record(self, object_key: str, owner: AuthContext) -> None:
        await self._write(
            """
            INSERT INTO object_key_ownership(object_key, principal_id, tenant_id, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(object_key) DO UPDATE SET
                principal_id = excluded.principal_id,
                tenant_id = excluded.tenant_id,
                created_at = excluded.created_at
            """,
            object_key,
            owner.principal_id,
            owner.tenant_id,
            datetime.now(UTC).isoformat(),
        )

    async def require_owner(self, object_key: str, owner: AuthContext) -> None:
        if not await self.owned_keys({object_key}, owner):
            raise PermissionError("Object key is not owned by the current principal.")

    async def owned_keys(self, keys: set[str], owner: AuthContext) -> set[str]:
        """Authorize a batch and refresh matching keys in one transaction."""

        def _run() -> set[str]:
            allowed = set()
            now = datetime.now(UTC).isoformat()
            with self._connection as db:
                for key in keys:
                    # Decide and refresh in the same statement. Another connection
                    # cannot transfer a key between the check and the write.
                    updated = db.execute(
                        """UPDATE object_key_ownership SET created_at = ?
                           WHERE object_key = ? AND principal_id = ? AND tenant_id = ?""",
                        (now, key, owner.principal_id, owner.tenant_id),
                    )
                    if updated.rowcount == 1 or (
                        owner.is_local
                        and db.execute(
                            "SELECT 1 FROM object_key_ownership WHERE object_key = ?", (key,)
                        ).fetchone()
                        is None
                    ):
                        allowed.add(key)
            return allowed

        return await _run_locked(self._lock, _run)

    async def prune(self, max_age_days: int) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=max_age_days)).isoformat()

        return await self._write("DELETE FROM object_key_ownership WHERE created_at < ?", cutoff)


class SQLiteTaskArtifactCache(_SQLiteStore):
    """SQLite-backed cache mapping provider task IDs to persisted artifact refs."""

    _refs = TypeAdapter(dict[str, ArtifactRef | None])

    def __init__(
        self,
        database_path: Path,
        *,
        ttl_seconds: int = 86_400,
        max_size: int = 10_000,
    ) -> None:
        super().__init__(database_path)
        self._ensure_schema()
        self._ttl_seconds = ttl_seconds
        self._max_size = max_size

    def _ensure_schema(self) -> None:
        """Create or migrate the artifact cache to provider-scoped keys."""
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            columns = {
                str(row[1])
                for row in self._connection.execute("PRAGMA table_info(task_artifacts)").fetchall()
            }
            legacy_exists = self._table_exists("task_artifacts_legacy")
            if columns and "provider" not in columns:
                if legacy_exists:
                    self._connection.execute(
                        """
                        INSERT OR REPLACE INTO task_artifacts_legacy
                        SELECT task_id, artifacts_json, created_at FROM task_artifacts
                        """
                    )
                    self._connection.execute("DROP TABLE task_artifacts")
                else:
                    self._connection.execute(
                        "ALTER TABLE task_artifacts RENAME TO task_artifacts_legacy"
                    )
                legacy_exists = True
            self._create_table()
            if legacy_exists:
                self._connection.execute(
                    """
                    INSERT INTO task_artifacts(
                        provider, task_id, artifacts_json, created_at
                    )
                    SELECT 'modelark', task_id, artifacts_json, created_at
                    FROM task_artifacts_legacy WHERE true
                    ON CONFLICT(provider, task_id) DO NOTHING
                    """
                )
                self._connection.execute("DROP TABLE task_artifacts_legacy")

    def _create_table(self) -> None:
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS task_artifacts (
                provider TEXT NOT NULL,
                task_id TEXT NOT NULL,
                artifacts_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(provider, task_id)
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS task_artifacts_created ON task_artifacts(created_at)"
        )

    async def get(self, provider: str, task_id: str) -> dict[str, ArtifactRef | None] | None:
        return await self._read(provider, task_id, remove=False)

    async def pop(self, provider: str, task_id: str) -> dict[str, ArtifactRef | None] | None:
        return await self._read(provider, task_id, remove=True)

    async def _read(
        self, provider: str, task_id: str, *, remove: bool
    ) -> dict[str, ArtifactRef | None] | None:
        def _run() -> tuple[str, str] | None:
            with self._connection as db:
                if remove:
                    db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    """
                    SELECT artifacts_json, created_at FROM task_artifacts
                    WHERE provider = ? AND task_id = ?
                    """,
                    (provider, task_id),
                ).fetchone()
                if remove and row is not None:
                    db.execute(
                        "DELETE FROM task_artifacts WHERE provider = ? AND task_id = ?",
                        (provider, task_id),
                    )
                return cast("tuple[str, str] | None", row)

        row = await _run_locked(self._lock, _run)
        if row is None:
            return None
        artifacts_json, created_at = row
        age = datetime.now(UTC) - datetime.fromisoformat(created_at)
        if age.total_seconds() > self._ttl_seconds:
            return None
        try:
            return self._refs.validate_json(artifacts_json)
        except ValidationError:
            # Legacy JSON can contain escaped surrogates from filesystem paths.
            return self._refs.validate_python(json.loads(artifacts_json))

    async def set(
        self,
        provider: str,
        task_id: str,
        artifacts: dict[str, ArtifactRef | None],
    ) -> None:
        try:
            artifacts_json = self._refs.dump_json(artifacts).decode()
        except ValueError:
            # Python's JSON encoder can escape paths that cannot encode as UTF-8.
            artifacts_json = json.dumps(self._refs.dump_python(artifacts, mode="json"))

        def _run() -> None:
            with self._connection as db:
                db.execute(
                    """
                    INSERT INTO task_artifacts(provider, task_id, artifacts_json, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(provider, task_id) DO UPDATE SET
                        artifacts_json = excluded.artifacts_json,
                        created_at = excluded.created_at
                    """,
                    (provider, task_id, artifacts_json, _utc_timestamp(datetime.now(UTC))),
                )
                # Usually one overflow row. Read only that prefix of the age index,
                # even after a restart with a much smaller capacity.
                overflow = (
                    db.execute("SELECT COUNT(*) FROM task_artifacts").fetchone()[0] - self._max_size
                )
                if overflow > 0:
                    db.execute(
                        """
                        DELETE FROM task_artifacts WHERE rowid IN (
                            SELECT rowid FROM task_artifacts ORDER BY created_at, rowid LIMIT ?
                        )
                        """,
                        (overflow,),
                    )

        await _run_locked(self._lock, _run)

    async def clear(self) -> None:
        await self._write("DELETE FROM task_artifacts")

    async def prune_expired(self) -> int:
        cutoff = _utc_timestamp(datetime.now(UTC) - timedelta(seconds=self._ttl_seconds))
        return await self._write("DELETE FROM task_artifacts WHERE created_at < ?", cutoff)


@dataclass(frozen=True, slots=True)
class CostEstimate:
    product: str
    amount_usd: float


@dataclass(slots=True)
class VideoCharge:
    """One Seedance quote. Fill in the task ID only when submission succeeds."""

    model_id: str
    rate_per_million: Decimal
    task_id: str | None = field(default=None, repr=False)
    has_video: bool | None = None
    resolution: str | None = None

    def __post_init__(self) -> None:
        if not self.model_id or not self.valid_rate(self.rate_per_million):
            raise ValueError("Video charges require a model and a finite nonnegative rate.")

    @staticmethod
    def valid_rate(rate: Decimal) -> bool:
        return isinstance(rate, Decimal) and rate.is_finite() and rate >= 0 and math.isfinite(rate)


@dataclass(frozen=True, slots=True)
class VideoUsage:
    """Completion usage for a successful provider task in one poll."""

    task_id: str
    model_id: str
    completion_tokens: int
    resolution: str | None = None


@dataclass(frozen=True, slots=True)
class BudgetReservation:
    reservation_id: int
    owner: AuthContext
    estimate: CostEstimate
    usage_date: date


class BudgetExceededError(ValueError):
    """Raised before dispatch when a principal's daily budget is exhausted."""


@dataclass(slots=True)
class _BudgetSnapshot:
    """One owner/day, valid only while both SQLite change counters match."""

    scope: tuple[str, str, str]
    data_version: int
    changes: int
    amount: Decimal
    exact: bool


class BudgetLedger(_SQLiteStore):
    """SQLite-backed daily budget reservations for one server instance."""

    def __init__(self, database_path: Path, *, daily_limit_usd: float | None = None) -> None:
        if daily_limit_usd is not None:
            self._validate_amount(daily_limit_usd)
        super().__init__(database_path)
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS budget_reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usage_date TEXT NOT NULL,
                principal_id TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                product TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('reserved', 'committed', 'released'))
            )
            """
        )
        # Keep settled links until the original charge ages out. Otherwise a
        # duplicate task ID could be attached to a different reservation.
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS budget_video_charges (
                reservation_id INTEGER PRIMARY KEY REFERENCES budget_reservations(id)
                    ON DELETE CASCADE,
                task_id TEXT NOT NULL UNIQUE,
                model_id TEXT NOT NULL,
                rate_per_million TEXT NOT NULL,
                has_video INTEGER CHECK(has_video IN (0, 1)),
                resolution TEXT,
                completion_tokens INTEGER CHECK(completion_tokens > 0)
            )
            """
        )
        if daily_limit_usd is not None:
            # Cover both the sum and the exact calculation, grouping equal prices
            # in index order without a temporary sort.
            self._connection.execute(
                """
                CREATE INDEX IF NOT EXISTS budget_active_prices
                ON budget_reservations(usage_date, principal_id, tenant_id, amount_usd, status)
                WHERE status IN ('reserved', 'committed')
                """
            )
            self._connection.execute("DROP INDEX IF EXISTS budget_active_day_owner")
        self._daily_limit_usd = daily_limit_usd
        self._snapshot: _BudgetSnapshot | None = None

    @staticmethod
    def _validate_amount(amount: float) -> None:
        if not valid_usd_amount(amount):
            raise ValueError("Budget amounts must be finite and non-negative.")

    def _check_limit(self, day: str, owner: AuthContext, estimate: CostEstimate) -> Decimal | None:
        limit = self._daily_limit_usd
        if limit is None:
            return None
        db = self._connection
        params = (day, owner.principal_id, owner.tenant_id)
        # BEGIN IMMEDIATE excludes other writers while we check the version.
        # data_version tracks other connections, total_changes tracks ours.
        version = db.execute("PRAGMA data_version").fetchone()[0]
        snapshot = self._snapshot
        if (
            snapshot is None
            or snapshot.scope != params
            or snapshot.data_version != version
            or snapshot.changes != db.total_changes
        ):
            current = db.execute(
                """
                SELECT SUM(amount_usd) FROM budget_reservations
                WHERE usage_date = ? AND principal_id = ? AND tenant_id = ?
                  AND status IN ('reserved', 'committed')
                """,
                params,
            ).fetchone()[0]
            snapshot = self._snapshot = _BudgetSnapshot(
                params, version, db.total_changes, Decimal(str(current or 0)), current is None
            )

        # Don't accumulate more float rounding. For close decisions, replace
        # the initial SQL sum with an exact value from the prices in this transaction.
        with localcontext(DecimalContext(prec=MAX_PREC)):
            amount = Decimal(str(estimate.amount_usd))
            total = snapshot.amount + amount
            if not snapshot.exact and math.isclose(float(total), limit):
                rows = db.execute(
                    """
                    SELECT amount_usd, COUNT(*) FROM budget_reservations
                    WHERE usage_date = ? AND principal_id = ? AND tenant_id = ?
                      AND status IN ('reserved', 'committed')
                    GROUP BY amount_usd
                    """,
                    params,
                )
                snapshot.amount = sum(
                    (Decimal(str(price)) * count for price, count in rows), Decimal(0)
                )
                snapshot.exact = True
                total = snapshot.amount + amount
            if total <= Decimal(str(limit)):
                return total
        BUDGET_REJECTIONS.labels(product=estimate.product).inc()
        log_warning(
            "budget_rejected",
            product=estimate.product,
            amount_usd=round(estimate.amount_usd, 6),
            current_usd=round(float(snapshot.amount), 6),
            daily_limit_usd=limit,
            principal_id=owner.principal_id,
        )
        raise BudgetExceededError(f"Daily budget of ${limit:.2f} would be exceeded.")

    async def reserve(
        self,
        owner: AuthContext,
        estimate: CostEstimate,
    ) -> BudgetReservation:
        self._validate_amount(estimate.amount_usd)

        def _run() -> BudgetReservation:
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                usage_date = datetime.now(UTC).date()
                updated = self._check_limit(usage_date.isoformat(), owner, estimate)
                cursor = self._connection.execute(
                    """
                    INSERT INTO budget_reservations(
                        usage_date, principal_id, tenant_id, product, amount_usd, status
                    ) VALUES (?, ?, ?, ?, ?, 'reserved')
                    """,
                    (
                        usage_date.isoformat(),
                        owner.principal_id,
                        owner.tenant_id,
                        estimate.product,
                        estimate.amount_usd,
                    ),
                )
                if cursor.rowcount != 1 or cursor.lastrowid is None:
                    raise RuntimeError("Budget reservation did not return an ID.")
            # Publish only after commit. Count the one expected row, so any
            # additional writes (including triggers) invalidate the snapshot.
            # SQLite converts integers to REAL, which may round large integers.
            if (
                self._snapshot is not None
                and updated is not None
                and isinstance(estimate.amount_usd, float)
            ):
                self._snapshot.changes += 1
                self._snapshot.amount = updated
            return BudgetReservation(cursor.lastrowid, owner, estimate, usage_date)

        return await _run_locked(
            self._lock, _run, on_cancel=lambda held: self._settle(held.reservation_id, "released")
        )

    async def commit(
        self,
        reservation: BudgetReservation,
        *,
        amount_usd: float | None = None,
        video_charge: VideoCharge | None = None,
    ) -> None:
        if amount_usd is not None:
            self._validate_amount(amount_usd)
        await _run_locked(
            self._lock,
            lambda: self._settle(reservation.reservation_id, "committed", amount_usd, video_charge),
        )

    async def release(self, reservation: BudgetReservation) -> None:
        await _run_locked(self._lock, lambda: self._settle(reservation.reservation_id, "released"))

    def _settle(
        self,
        reservation_id: int,
        status: Literal["committed", "released"],
        amount_usd: float | None = None,
        video_charge: VideoCharge | None = None,
    ) -> None:
        with self._connection:
            cursor = self._connection.execute(
                """
                UPDATE budget_reservations
                SET status = ?, amount_usd = COALESCE(?, amount_usd)
                WHERE id = ? AND status = 'reserved'
                """,
                (status, amount_usd, reservation_id),
            )
            changes = cursor.rowcount
            if changes and video_charge and video_charge.task_id and amount_usd is None:
                link = self._connection.execute(
                    """
                    INSERT INTO budget_video_charges(
                        reservation_id, task_id, model_id, rate_per_million, has_video, resolution
                    )
                    SELECT id, ?, ?, ?, ?, ? FROM budget_reservations
                    WHERE id = ? AND product = 'video' AND status = 'committed'
                    ON CONFLICT(task_id) DO NOTHING
                    """,
                    (
                        video_charge.task_id,
                        video_charge.model_id,
                        str(video_charge.rate_per_million),
                        video_charge.has_video,
                        video_charge.resolution,
                        reservation_id,
                    ),
                )
                # Linking an unchanged estimate has no monetary effect. Count
                # just that insert so trigger writes still invalidate the cache.
                changes += link.rowcount
        # Only an unchanged estimate preserves the active balance. Releases,
        # corrections and pruning invalidate it through total_changes.
        if self._snapshot is not None and status == "committed" and amount_usd is None:
            self._snapshot.changes += changes

    def _video_charge(self, owner: AuthContext, task_id: str, model_id: str) -> sqlite3.Row | None:
        cursor = self._connection.cursor()
        cursor.row_factory = sqlite3.Row
        return cast(
            "sqlite3.Row | None",
            cursor.execute(
                """
                SELECT c.* FROM budget_video_charges AS c
                JOIN budget_reservations AS r ON r.id = c.reservation_id
                WHERE c.task_id = ? AND c.model_id = ?
                  AND r.tenant_id = ? AND r.principal_id = ?
                  AND r.product = 'video' AND r.status = 'committed'
                """,
                (task_id, model_id, owner.tenant_id, owner.principal_id),
            ).fetchone(),
        )

    async def video_input_flag(
        self, owner: AuthContext, *, task_id: str, model_id: str
    ) -> bool | None:
        """Recover a draft's input type without exposing other principals' history."""
        row = await _run_locked(self._lock, lambda: self._video_charge(owner, task_id, model_id))
        return None if row is None or row["has_video"] is None else bool(row["has_video"])

    async def reconcile_video(
        self,
        owner: AuthContext,
        *,
        task_id: str,
        model_id: str,
        completion_tokens: int | None,
        resolution: str | None = None,
    ) -> bool:
        """Settle the first valid successful usage against the original UTC day."""
        if completion_tokens is None:
            return False
        usage = VideoUsage(task_id, model_id, completion_tokens, resolution)
        return bool(await self.reconcile_videos(owner, [usage]))

    async def reconcile_videos(self, owner: AuthContext, usage: Sequence[VideoUsage]) -> int:
        """Apply the first valid count per task in one transaction. Return the number settled."""
        valid = tuple(
            item
            for item in usage
            if type(item.completion_tokens) is int and 0 < item.completion_tokens <= 2**53
        )
        if not valid:
            return 0

        def _run() -> int:
            settled = 0
            with self._connection as db, localcontext(DecimalContext(prec=MAX_PREC)):
                db.execute("BEGIN IMMEDIATE")
                for item in valid:
                    row = self._video_charge(owner, item.task_id, item.model_id)
                    if row is None or row["completion_tokens"] is not None:
                        continue
                    if item.resolution is not None and row["resolution"] not in (
                        None,
                        item.resolution,
                    ):
                        continue
                    # USD per million tokens is micro-dollars per token. Round each task once.
                    try:
                        rate = Decimal(row["rate_per_million"])
                        if not VideoCharge.valid_rate(rate):
                            continue
                        amount = math.ceil(rate * item.completion_tokens) / 1_000_000
                    except (DecimalException, OverflowError):
                        log_warning("invalid_video_charge_rate")
                        continue
                    marked = db.execute(
                        "UPDATE budget_video_charges SET completion_tokens = ? "
                        "WHERE reservation_id = ? AND completion_tokens IS NULL",
                        (item.completion_tokens, row["reservation_id"]),
                    )
                    updated = db.execute(
                        "UPDATE budget_reservations SET amount_usd = ? WHERE id = ?",
                        (amount, row["reservation_id"]),
                    )
                    if marked.rowcount != 1 or updated.rowcount != 1:
                        raise RuntimeError("Video settlement could not be applied.")
                    settled += 1
            return settled

        return await _run_locked(self._lock, _run)

    async def prune(self, max_age_days: int) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=max_age_days)).date().isoformat()
        return await self._write("DELETE FROM budget_reservations WHERE usage_date < ?", cutoff)


@dataclass(slots=True)
class RuntimeServices:
    settings: Settings
    artifact_store: ArtifactStore
    safe_downloader: SafeDownloader
    ownership_store: TaskOwnershipStore
    object_key_ownership_store: ObjectKeyOwnershipStore
    budget_ledger: BudgetLedger
    provider_limiters: ProviderLimiters
    task_artifact_cache: TaskArtifactCache
    task_artifact_locks: TaskArtifactPersistenceLocks
    moderation_query_limiter: ModerationQueryLimiter = field(default_factory=ModerationQueryLimiter)


@dataclass(slots=True)
class RuntimeState:
    price_book: PriceBook = field(default_factory=PriceBook, kw_only=True)
    runtime: RuntimeServices | None = None


def build_state_stores(
    settings: Settings,
    database_path: Path,
) -> tuple[TaskOwnershipStore, ObjectKeyOwnershipStore, BudgetLedger, TaskArtifactCache]:
    """Build the state stores for the configured ``STATE_BACKEND``."""
    if settings.state_backend != "sqlite":
        raise ValueError(f"Unsupported STATE_BACKEND: {settings.state_backend}")
    daily_limit = settings.daily_budget_limit
    log_warning(
        "single_instance_state_backend",
        backend=settings.state_backend,
        note="Only one replica may run with the SQLite state backend.",
    )
    return (
        SQLiteTaskOwnershipStore(database_path),
        SQLiteObjectKeyOwnershipStore(database_path),
        BudgetLedger(database_path, daily_limit_usd=daily_limit),
        SQLiteTaskArtifactCache(
            database_path,
            ttl_seconds=settings.persistence_cache_ttl_seconds,
            max_size=settings.persistence_cache_max_size,
        ),
    )


async def create_runtime_services(settings: Settings) -> RuntimeServices:
    artifact_dir = Path(settings.artifact_dir).expanduser().resolve()
    artifact_dir.mkdir(parents=True, exist_ok=True)
    downloader = SafeDownloader(
        timeout=settings.artifact_download_timeout_seconds,
        connect_timeout=settings.connect_timeout_ms / 1000,
        max_attempts=settings.artifact_download_max_attempts,
    )
    if settings.artifact_backend == "object_storage":
        artifact_store: ArtifactStore = ObjectStorageArtifactStore(
            settings=settings,
            downloader=downloader,
        )
    else:
        artifact_store = FilesystemArtifactStore(
            artifact_dir=str(artifact_dir),
            ttl_seconds=settings.artifact_ttl_seconds,
            downloader=downloader,
        )
    database_path = artifact_dir / "runtime.sqlite3"
    ownership_store, object_key_ownership_store, budget_ledger, task_artifact_cache = (
        build_state_stores(settings, database_path)
    )
    return RuntimeServices(
        settings=settings,
        artifact_store=artifact_store,
        safe_downloader=downloader,
        ownership_store=ownership_store,
        object_key_ownership_store=object_key_ownership_store,
        budget_ledger=budget_ledger,
        provider_limiters=ProviderLimiters(
            provider_limit=settings.provider_max_concurrency,
            principal_limit=settings.principal_max_concurrency,
        ),
        task_artifact_cache=task_artifact_cache,
        task_artifact_locks=TaskArtifactPersistenceLocks(),
    )


async def close_runtime_services(runtime: RuntimeServices) -> None:
    await runtime.artifact_store.close()
    await runtime.ownership_store.close()
    await runtime.object_key_ownership_store.close()
    await runtime.budget_ledger.close()
    await runtime.task_artifact_cache.close()


RuntimeFactory = Callable[[Settings], Awaitable[RuntimeServices]]


def get_runtime(ctx: Context) -> RuntimeServices:
    runtime = ctx.lifespan_context.get("runtime")
    if not isinstance(runtime, RuntimeServices):
        raise RuntimeError("Runtime services are unavailable outside the server lifespan.")
    return runtime


def get_principal(ctx: Context) -> PrincipalContext:
    """Derive application ownership from local mode or the verified token."""
    settings = get_runtime(ctx).settings
    if settings.mcp_auth_mode.value == "local":
        return PrincipalContext()

    token = get_access_token()
    if token is None:
        raise PermissionError("An authenticated access token is required.")
    claims = token.claims or {}
    principal_id = claims.get("sub") or token.subject or token.client_id
    tenant_id = claims.get("tenant_id")
    if not isinstance(principal_id, str) or not principal_id:
        raise PermissionError("The access token is missing a principal identity.")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise PermissionError("The access token is missing tenant claim 'tenant_id'.")
    return PrincipalContext(
        principal_id=principal_id,
        tenant_id=tenant_id,
        scopes=frozenset(token.scopes),
        transport="http",
    )


async def claim_task(ctx: Context, provider: str, task_id: str) -> None:
    """Bind an accepted task without replacing any existing principal's claim."""
    owner = get_principal(ctx)
    store = get_runtime(ctx).ownership_store
    if not await store.claim(provider, task_id, owner):
        await store.require_owner(provider, task_id, owner)


@asynccontextmanager
async def billed_provider_slot(
    ctx: Context,
    *,
    provider: ProviderKey,
    product: str,
    estimated_cost_usd: float,
    video_charge: VideoCharge | None = None,
) -> AsyncIterator[Callable[[float], None]]:
    """Reserve budget and acquire shared limits around one billable call.

    The reservation is committed when the call succeeds, when the provider
    error is ambiguous, or when it is a ``TIMEOUT`` (a timed-out completion may
    still have consumed billable tokens). It is released for other errors.
    The yielded callback records a measured amount for a successful call.
    Without a measured amount, the estimate remains charged. On cancellation,
    the reservation is committed if the provider call had already started
    (the outcome is unknown) and released if the call was still waiting for a
    limiter slot, so a cancelled call never leaves a dangling reservation.
    """
    runtime = get_runtime(ctx)
    owner = get_principal(ctx)
    if video_charge is not None and (provider != "modelark" or product != "video"):
        raise ValueError("Only ModelArk video submissions can attach a video charge.")
    reservation = await runtime.budget_ledger.reserve(
        owner,
        CostEstimate(product=product, amount_usd=estimated_cost_usd),
    )
    dispatched = False
    measured_amount: float | None = None

    def record_cost(amount_usd: float) -> None:
        nonlocal measured_amount
        if valid_usd_amount(amount_usd):
            measured_amount = amount_usd

    def commit_estimate() -> Coroutine[Any, Any, None]:
        if video_charge is not None and video_charge.task_id:
            return runtime.budget_ledger.commit(reservation, video_charge=video_charge)
        return runtime.budget_ledger.commit(reservation)

    try:
        async with runtime.provider_limiters.acquire(provider, owner):
            dispatched = True
            yield record_cost
    except ProviderError as exc:
        if exc.ambiguous_completion or exc.code == "TIMEOUT":
            await _finish_budget_operation(commit_estimate())
        else:
            await _finish_budget_operation(runtime.budget_ledger.release(reservation))
        raise
    except asyncio.CancelledError:
        with suppress(Exception):
            if dispatched:
                await _finish_budget_operation(commit_estimate())
            else:
                await _finish_budget_operation(runtime.budget_ledger.release(reservation))
        raise
    except Exception:
        await _finish_budget_operation(runtime.budget_ledger.release(reservation))
        raise
    else:
        if measured_amount is None:
            await _finish_budget_operation(commit_estimate())
        else:
            await _finish_budget_operation(
                runtime.budget_ledger.commit(reservation, amount_usd=measured_amount)
            )


async def _finish_budget_operation(operation: Coroutine[Any, Any, None]) -> None:
    """Settle a reservation even if cancellation arrives before the SQLite lock."""
    worker = asyncio.create_task(operation)
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        try:
            await _settle_worker(worker)
        except Exception:
            log_warning("budget_finalization_failed_during_cancellation")
        raise


async def _state_sweeper(runtime: RuntimeServices, settings: Settings) -> None:
    """Periodically sweep expired artifacts and prune aged state rows."""
    operations: dict[str, Callable[[], Awaitable[int]]] = {
        "ownership": lambda: runtime.ownership_store.prune(settings.state_prune_max_age_days),
        "object_keys": lambda: runtime.object_key_ownership_store.prune(
            settings.state_prune_max_age_days
        ),
        "budget": lambda: runtime.budget_ledger.prune(settings.state_prune_max_age_days),
        "cache": lambda: runtime.task_artifact_cache.prune_expired(),
    }
    while True:
        await asyncio.sleep(settings.artifact_sweep_interval_seconds)
        try:
            deleted = await runtime.artifact_store.delete_expired(datetime.now(UTC))
            log_info("state_sweep_artifacts", deleted=deleted)
        except Exception as exc:
            log_warning("state_sweep_artifact_error", error=str(exc))
        for name, prune in operations.items():
            try:
                log_info(f"state_sweep_{name}", pruned=await prune())
            except Exception as exc:
                log_warning(f"state_sweep_{name}_error", error=str(exc))


def build_lifespan(
    settings: Settings,
    runtime_factory: RuntimeFactory = create_runtime_services,
    state: RuntimeState | None = None,
) -> Callable[
    [FastMCP[dict[str, object]]],
    AbstractAsyncContextManager[dict[str, object]],
]:
    @asynccontextmanager
    async def server_lifespan(
        _server: FastMCP[dict[str, object]],
    ) -> AsyncIterator[dict[str, object]]:
        runtime = await runtime_factory(settings)
        if state is not None:
            state.runtime = runtime
        sweeper = asyncio.create_task(_state_sweeper(runtime, settings))
        price_refresher = None
        if live_pricing_enabled(settings):
            with use_price_book(state.price_book if state else PriceBook()):
                price_refresher = asyncio.create_task(run_price_refresher(settings))
        try:
            yield {"runtime": runtime}
        finally:
            for background in (sweeper, price_refresher):
                if background is not None:
                    background.cancel()
                    with suppress(asyncio.CancelledError):
                        await background
            if state is not None:
                state.runtime = None
            await close_runtime_services(runtime)

    return server_lifespan

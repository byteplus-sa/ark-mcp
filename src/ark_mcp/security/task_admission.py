"""Bound the task input retained by a single Ark MCP queue."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Protocol, cast
from weakref import WeakKeyDictionary

from fastmcp.exceptions import ToolError
from fastmcp_tasks.dependencies import _current_docket
from fastmcp_tasks.keys import parse_task_key, task_redis_prefix

from ark_mcp.observability.logger import warning as log_warning

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from docket import Docket
    from docket._redis import RedisClient
    from fastmcp import Context


_MAX_RETAINED_JOBS = 32
_MAX_RETAINED_INPUT_BYTES = 1024**3
_MAX_INVENTORY_KEYS = 512
_INVENTORY_TIMEOUT_SECONDS = 10
_JSON_STRING_CHUNK = 64 * 1024
_GATES: WeakKeyDictionary[Docket, asyncio.Lock] = WeakKeyDictionary()
_TERMINAL_RUN_STATES = frozenset({b"cancelled", b"completed", b"failed"})
_REDIS_GLOB_ESCAPES = str.maketrans({character: "\\" + character for character in "\\*?[]"})


class _RedisLengthCommands(Protocol):
    """Length reads available on Redis and Valkey but absent on BurnerRedis."""

    async def strlen(self, key: str) -> int: ...

    async def hstrlen(self, key: str, field: str) -> int: ...


def _json_size(value: object) -> int:
    """Count the exact default JSON byte size without copying large strings."""
    if isinstance(value, str):
        # Unescaped printable ASCII (including ordinary Base64) needs just
        # two quotes. isascii alone would miss control characters and DEL.
        if value.isascii() and '"' not in value and "\\" not in value and value.isprintable():
            return len(value) + 2
        # FastMCP stores JSON with ensure_ascii=True. Escaping is independent
        # for each Unicode code point, so quotes are the only chunk overhead.
        return 2 + sum(
            len(json.dumps(value[i : i + _JSON_STRING_CHUNK])) - 2
            for i in range(0, len(value), _JSON_STRING_CHUNK)
        )
    if isinstance(value, dict):
        return (
            2
            + 2 * max(0, len(value) - 1)
            + sum(_json_key_size(key) + 2 + _json_size(item) for key, item in value.items())
        )
    if isinstance(value, (list, tuple)):
        return 2 + 2 * max(0, len(value) - 1) + sum(_json_size(item) for item in value)
    return len(json.dumps(value))


def _json_key_size(key: object) -> int:
    if isinstance(key, str):
        return _json_size(key)
    # Python callers can supply scalar keys. JSON quotes their serialized
    # forms even for numbers, booleans and null. Reject unsupported key types.
    if key is None or isinstance(key, (bool, int, float)):
        return len(json.dumps(key)) + 2
    raise TypeError("Invalid JSON object key")


async def _string_size(redis: RedisClient, key: str, *, memory_backend: bool) -> int:
    if memory_backend:
        return len(await redis.get(key) or b"")
    return await cast("_RedisLengthCommands", redis).strlen(key)


async def _run_input_size(redis: RedisClient, key: str, *, memory_backend: bool) -> int:
    if memory_backend:
        args_size = len(await redis.hget(key, "args") or b"")
        kwargs_size = len(await redis.hget(key, "kwargs") or b"")
    else:
        commands = cast("_RedisLengthCommands", redis)
        args_size = await commands.hstrlen(key, "args")
        kwargs_size = await commands.hstrlen(key, "kwargs")
    if not (args_size and kwargs_size):
        # Docket can keep cancellation tombstones with no argument fields.
        # If a nonterminal record is still present, reserve nothing further
        # until we can account for its input.
        state = await redis.hget(key, "state")
        if state not in _TERMINAL_RUN_STATES and await redis.exists(key):
            raise ToolError("Background job capacity could not be verified.")
    return args_size + kwargs_size


async def _check_backend_capacity(docket: Docket, incoming_bytes: int) -> None:
    # A logical task can have multiple execution legs. Group those runs with
    # its wire-argument key so input is counted once while that key exists.
    jobs: dict[str, list[str]] = {}
    seen: set[bytes] = set()
    runs_prefix = docket.key("runs:")
    wire_prefix = docket.key("fastmcp:task:")
    patterns = (
        f"{wire_prefix.translate(_REDIS_GLOB_ESCAPES)}*:args",
        f"{runs_prefix.translate(_REDIS_GLOB_ESCAPES)}*",
    )
    memory_backend = docket.url.startswith("memory://")

    async with docket.redis() as redis:
        for pattern in patterns:
            async for key in redis.scan_iter(match=pattern, count=64):
                if key in seen:
                    continue
                seen.add(key)
                if len(seen) > _MAX_INVENTORY_KEYS:
                    raise ToolError("Background job capacity could not be verified.")
                name = key.decode()
                if name.startswith(runs_prefix):
                    task = parse_task_key(name.removeprefix(runs_prefix))
                    prefix = task_redis_prefix(task["task_scope"])
                    args_key = docket.key(f"{prefix}:{task['client_task_id']}:args")
                    jobs.setdefault(args_key, []).append(name)
                else:
                    jobs.setdefault(name, [])
                if len(jobs) >= _MAX_RETAINED_JOBS:
                    raise ToolError(
                        "Background job capacity reached. Wait for retained jobs to expire."
                    )

        total_bytes = incoming_bytes
        for args_key, run_keys in jobs.items():
            wire_bytes = await _string_size(redis, args_key, memory_backend=memory_backend)
            if wire_bytes:
                total_bytes += wire_bytes
            else:
                # The wire key can expire before Docket discards an execution.
                # Measure the remaining serialized fields without unpickling.
                for name in run_keys:
                    total_bytes += await _run_input_size(redis, name, memory_backend=memory_backend)
                    if total_bytes > _MAX_RETAINED_INPUT_BYTES:
                        break
            if total_bytes > _MAX_RETAINED_INPUT_BYTES:
                raise ToolError(
                    "Background job input capacity reached. Wait for retained jobs to expire "
                    "or submit smaller inputs."
                )


async def admit_background_task[T](
    context: Context,
    arguments: dict[str, object] | None,
    submit: Callable[[], Awaitable[T]],
) -> T:
    """Check retained inputs before enqueueing and hold admission until settlement."""
    docket = context.fastmcp._docket or _current_docket.get()
    if docket is None:
        raise ToolError("Background tasks require a running task backend.")
    try:
        incoming_bytes = await asyncio.to_thread(_json_size, arguments or {})
    except (TypeError, ValueError, RecursionError):
        raise ToolError("Background job arguments could not be sized.") from None
    if incoming_bytes > _MAX_RETAINED_INPUT_BYTES:
        raise ToolError("Background job input exceeds the retained-input limit.")

    gate = _GATES.get(docket)
    if gate is None:
        gate = _GATES[docket] = asyncio.Lock()

    async with gate:
        try:
            async with asyncio.timeout(_INVENTORY_TIMEOUT_SECONDS):
                await _check_backend_capacity(docket, incoming_bytes)
        except ToolError:
            raise
        except Exception as exc:
            log_warning("background_inventory_unavailable", error_type=type(exc).__name__)
            raise ToolError("Background job capacity could not be verified.") from None

        async def enqueue() -> T:
            return await submit()

        pending = asyncio.create_task(enqueue())
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            # FastMCP writes input before its submission completes. Keep the
            # gate until that operation settles even if a client disconnects.
            while not pending.done():
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not pending.cancelled():
                pending.exception()
            raise

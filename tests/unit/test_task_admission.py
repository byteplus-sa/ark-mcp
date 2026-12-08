from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest
from docket import Docket
from fastmcp.exceptions import ToolError
from fastmcp_tasks.keys import build_task_key, task_redis_prefix

from ark_mcp.security import task_admission

if TYPE_CHECKING:
    from fastmcp import Context


def _context(docket: Docket) -> Context:
    return cast("Context", SimpleNamespace(fastmcp=SimpleNamespace(_docket=docket)))


def test_input_size_matches_task_backend_json_encoding() -> None:
    arguments = {
        "input": {
            "name": 'Tone "A"',
            "notes": ["\\背\n", "🎵", None, False, 2.1],
            "content": "m" * (task_admission._JSON_STRING_CHUNK + 1),
        }
    }

    assert task_admission._json_size(arguments) == len(json.dumps(arguments).encode())


@pytest.mark.parametrize("wire_args_present", [False, True])
async def test_retained_input_counts_after_restart_with_custom_namespace(
    monkeypatch: pytest.MonkeyPatch, wire_args_present: bool
) -> None:
    monkeypatch.setattr(task_admission, "_MAX_RETAINED_INPUT_BYTES", 30)
    namespace = f"retained-[studio]-音-{wire_args_present}"
    async with Docket(name=namespace, url="memory://") as previous:
        task_id = "retained-job"
        args_key = previous.key(f"{task_redis_prefix(None)}:{task_id}:args")
        key = previous.runs_key(build_task_key(None, task_id, "tool", "example"))
        async with previous.redis() as redis:
            await redis.hset(
                key,
                mapping={"state": "completed", "args": b"stored args", "kwargs": b"stored kwargs"},
            )
            if wire_args_present:
                await redis.set(args_key, json.dumps({"input": "A retained tone."}))

    async with Docket(name=namespace, url="memory://") as docket:
        enqueue = AsyncMock(return_value="accepted")
        with pytest.raises(ToolError, match="input capacity reached"):
            await task_admission.admit_background_task(_context(docket), {"input": "tone"}, enqueue)
        enqueue.assert_not_awaited()

        async with docket.redis() as redis:
            await redis.delete(key, args_key)

        assert (
            await task_admission.admit_background_task(_context(docket), {"input": "tone"}, enqueue)
            == "accepted"
        )


async def test_wire_args_and_execution_count_as_one_retained_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(task_admission, "_MAX_RETAINED_JOBS", 2)
    monkeypatch.setattr(task_admission, "_MAX_RETAINED_INPUT_BYTES", 35)
    async with Docket(name="logical-retained-job", url="memory://") as docket:
        task_id = "retained-job"
        args_key = docket.key(f"{task_redis_prefix(None)}:{task_id}:args")
        run_key = docket.runs_key(build_task_key(None, task_id, "tool", "example"))
        async with docket.redis() as redis:
            await redis.set(args_key, json.dumps({"input": "tone"}))
            await redis.hset(
                run_key, mapping={"state": "completed", "args": b"args", "kwargs": b"kwargs"}
            )

        enqueue = AsyncMock(return_value="accepted")
        assert (
            await task_admission.admit_background_task(_context(docket), {"input": "beat"}, enqueue)
            == "accepted"
        )


async def test_cancellation_keeps_gate_until_enqueue_settles() -> None:
    started = asyncio.Event()
    settle = asyncio.Event()
    next_attempt = asyncio.Event()
    next_started = asyncio.Event()

    async def first_enqueue() -> None:
        started.set()
        await settle.wait()

    async with Docket(name="settle-cancelled-admission", url="memory://") as docket:
        context = _context(docket)

        async def next_enqueue() -> str:
            next_started.set()
            return "accepted"

        async def next_admission() -> str:
            next_attempt.set()
            return await task_admission.admit_background_task(context, {}, next_enqueue)

        async with asyncio.timeout(5):
            first = asyncio.create_task(
                task_admission.admit_background_task(context, {}, first_enqueue)
            )
            await started.wait()
            try:
                first.cancel()
                await asyncio.sleep(0)
                assert not first.done()
                following = asyncio.create_task(next_admission())
                await next_attempt.wait()
                assert not next_started.is_set()
            finally:
                settle.set()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert await following == "accepted"

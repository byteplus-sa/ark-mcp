"""Shared MCP client helpers for standalone smoke scripts."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Coroutine
    from pathlib import Path
    from typing import Any

    from fastmcp import Client

    from ark_mcp.artifacts.store import ArtifactStore
    from ark_mcp.config.env import Settings
    from ark_mcp.domain.artifacts import ArtifactRef
    from ark_mcp.runtime import RuntimeServices
    from ark_mcp.tools._generation_tasks_shared import GenTask
    from ark_mcp.tools.seedance_create_task import SeedanceCreateTaskOutput

SHORT_SPEECH = 'Max duration: 1 second. Speak only "Hi." No music or sound effects.'


def image_size(minimal: bool) -> str:
    from ark_mcp.config.env import get_settings

    if minimal and get_settings().seedream_default_model == "dola-seedream-5-5-261028":
        return "960x960"
    return "1024x1024"


def run_cli(main: Callable[[bool], Coroutine[Any, Any, int]]) -> int:
    parser = argparse.ArgumentParser(
        description="Live MCP generation smoke test. This submits billable requests.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--minimal",
        action="store_true",
        help="Use 960x960 on Seedream 5.5, brief speech, silent 4s 480p videos and two per variation batch.",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(main(args.minimal))
    except Exception as exc:
        print(
            f"Smoke failed ({type(exc).__name__}). Check saved task IDs before retrying.",
            file=sys.stderr,
        )
        return 1


def header(title: str) -> None:
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print(f"{'=' * 60}\n")


async def save_artifact(store: ArtifactStore, ref: ArtifactRef, directory: Path, name: str) -> None:
    """Verify retrieval and save a nonempty copy inside the smoke directory."""
    from ark_mcp.artifacts._base import _mime_to_ext
    from ark_mcp.security.output_paths import write_output_file

    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError("Invalid smoke output filename.")
    stored = await store.get(ref.id)
    if not stored.data or (stored.media_type, stored.mime_type) != (ref.media_type, ref.mime_type):
        raise ValueError("Smoke artifact is empty or has unexpected metadata.")
    root = directory.resolve()
    extension = ".jpeg" if ref.mime_type == "image/jpeg" else _mime_to_ext(ref.mime_type)
    output = root / f"{name}{extension}"
    write_output_file(output, stored.data, roots=[root], overwrite=True)
    print(f"  Saved verified copy: {output} ({len(stored.data):,} bytes)")


@dataclass
class SmokeClient:
    """Run smoke workflows through the public MCP task protocol."""

    client: Client[Any]
    foreground_client: Client[Any] | None = None

    async def call[T: BaseModel](
        self, name: str, params: BaseModel, output_type: type[T], *, background: bool = True
    ) -> T:
        from fastmcp_tasks import call_tool_task

        arguments = {"input": params.model_dump(mode="json")}
        if background:
            task = await call_tool_task(self.client, name, arguments)
            print(f"  MCP task ID: {task.task_id}")
            result = await task.result()
        else:
            client = self.foreground_client or self.client
            result = await client.call_tool(name, arguments)
        if result.is_error:
            raise RuntimeError(f"{name} returned an MCP error. Check the task before retrying.")
        return output_type.model_validate(result.structured_content)

    async def video_status(self, task_id: str, *, persist: bool = False) -> GenTask:
        from ark_mcp.tools.gen_task_get import GenTaskGetInput, GenTaskGetOutput

        result = await self.call(
            "gen_task_get",
            GenTaskGetInput(task_ids=[task_id], persist_output=persist),
            GenTaskGetOutput,
            background=persist,
        )
        if result.errors or len(result.tasks) != 1 or result.tasks[0].task_id != task_id:
            raise ValueError("Unexpected video lookup result. Check saved task IDs.")
        task = result.tasks[0]
        if not persist and task.usage:
            print(f"  Completion tokens: {task.usage.completion_tokens}")
        return task

    def submitted_ids(
        self, directory: Path, result: SeedanceCreateTaskOutput, expected: int
    ) -> list[str]:
        """Keep accepted IDs for recovery even when only part of the batch succeeded."""
        ids = [item.task_id for item in result.tasks if item.task_id]
        if ids:
            self.save_provider_ids(directory, ids)
        if (
            result.failed
            or result.submitted != expected
            or len(result.tasks) != expected
            or len(set(ids)) != expected
            or {item.index for item in result.tasks} != set(range(expected))
            or any(item.error for item in result.tasks)
        ):
            print("  Incomplete video submission. Check saved IDs before retrying.")
            return []
        return ids

    def save_provider_ids(self, directory: Path, task_ids: list[str]) -> None:
        import os
        from datetime import UTC, datetime

        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "smoke_provider_tasks.jsonl").open("a") as stream:
            stream.write(
                json.dumps(
                    {
                        "created_at": datetime.now(UTC).isoformat(),
                        "provider": "seedance",
                        "task_ids": task_ids,
                    }
                )
                + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())


@asynccontextmanager
async def smoke_session(settings: Settings) -> AsyncIterator[tuple[SmokeClient, RuntimeServices]]:
    """Own one real server lifespan and expose its artifact store to the scripts."""
    from fastmcp import Client

    from ark_mcp.runtime import create_runtime_services
    from ark_mcp.server import create_server

    runtime: RuntimeServices | None = None

    async def runtime_factory(resolved_settings: Settings) -> RuntimeServices:
        nonlocal runtime
        runtime = await create_runtime_services(resolved_settings)
        return runtime

    server = create_server(settings, runtime_factory=runtime_factory)
    async with Client(server) as client, Client(server, mode="legacy") as foreground_client:
        assert runtime is not None
        yield SmokeClient(client, foreground_client), runtime

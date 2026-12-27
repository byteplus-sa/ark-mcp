"""Live smoke test: generate image, audio, and video variations in parallel.

Run with: uv run python scripts/live_smoke_test_variations.py

Exercises the three parallel variation tools:
1. Seedream — 3 image variations with distinct seeds
2. Seed Audio — 3 audio variations
3. Seedance — 2 video task variations

Use --minimal for two outputs per product and shorter generations.
All artifacts are saved locally in .artifacts/.
"""

from __future__ import annotations

import asyncio
import base64
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from _smoke_context import (
    SHORT_SPEECH,
    SmokeClient,
    header,
    image_size,
    run_cli,
    save_artifact,
    smoke_session,
)

from ark_mcp.config.env import get_settings
from ark_mcp.tools.gen_task_list import (
    GenTaskListInput,
    GenTaskPage,
)
from ark_mcp.tools.seed_audio_generate import (
    SeedAudioGenerateInput,
    SeedAudioGenerateOutput,
)
from ark_mcp.tools.seedance_create_task import (
    SeedanceCreateTaskInput,
    SeedanceCreateTaskOutput,
)
from ark_mcp.tools.seedream_generate_image import (
    SeedreamGenerateInput,
    SeedreamGenerateOutput,
)

if TYPE_CHECKING:
    from ark_mcp.artifacts.store import ArtifactStore
    from ark_mcp.domain.artifacts import ArtifactRef
    from ark_mcp.domain.models import VariationSummary
    from ark_mcp.runtime import RuntimeServices

ARTIFACTS_DIR = Path(".artifacts")


async def _verify_variations(
    summary: VariationSummary | None, store: ArtifactStore, kind: str, expected: int
) -> tuple[bool, ArtifactRef | None]:
    if summary is None:
        return False, None
    print(f"  Total: {summary.total}, succeeded: {summary.succeeded}, failed: {summary.failed}")
    verified = (
        summary.total == summary.succeeded == len(summary.variations) == expected
        and summary.failed == 0
        and {item.index for item in summary.variations} == set(range(expected))
    )
    first = None
    for item in summary.variations:
        if (
            item.error
            or not item.artifact
            or item.artifact.media_type != kind
            or (kind == "image" and item.seed != 42 + item.index)
        ):
            print(f"  [{item.index}] No usable {kind} artifact")
            verified = False
            continue
        name = (
            f"variation_image_seed{item.seed}"
            if kind == "image"
            else f"variation_audio_{item.index}"
        )
        await save_artifact(store, item.artifact, ARTIFACTS_DIR, name)
        first = first or item.artifact
    return verified, first


async def test_image_variations(
    ctx: SmokeClient, store: ArtifactStore, *, minimal: bool = False
) -> tuple[bool, ArtifactRef | None]:
    count = 2 if minimal else 3
    header(f"Seedream: {count} Image Variations (starting seed 42)")
    result = await ctx.call(
        "seedream_generate_image",
        SeedreamGenerateInput.model_validate(
            {
                "prompt": "A beautiful mountain landscape, digital art",
                "variations": count,
                "seed": 42,
                "size": image_size(minimal),
                "response_format": "url",
                "persist": True,
            }
        ),
        SeedreamGenerateOutput,
    )

    return await _verify_variations(result.summary, store, "image", count)


async def test_audio_variations(
    ctx: SmokeClient, store: ArtifactStore, *, minimal: bool = False
) -> bool:
    count = 2 if minimal else 3
    header(f"Seed Audio: {count} Audio Variations")
    result = await ctx.call(
        "seed_audio_generate",
        SeedAudioGenerateInput.model_validate(
            {
                "text_prompt": SHORT_SPEECH
                if minimal
                else "Hello, this is a parallel variation test of the Seed Audio MCP tool.",
                "variations": count,
            }
        ),
        SeedAudioGenerateOutput,
    )

    verified, _ = await _verify_variations(result.summary, store, "audio", count)
    return verified


async def test_seedance_variations(
    ctx: SmokeClient,
    runtime: RuntimeServices,
    reference_image: ArtifactRef,
    *,
    minimal: bool = False,
) -> bool:
    header("Seedance: 2 Video Task Variations")
    reference_data = await runtime.artifact_store.get(reference_image.id)
    reference_b64 = base64.b64encode(reference_data.data).decode("ascii")

    result = await ctx.call(
        "seedance_create_task",
        SeedanceCreateTaskInput.model_validate(
            {
                "variation_prompts": [
                    "Clouds drift over the mountains.",
                    "Sunlight brightens the mountain peaks.",
                ]
                if minimal
                else [
                    "A cat walks forward slowly through a garden",
                    "A cat looks around curiously, then jumps playfully",
                ],
                "variations": 2,
                "images": [
                    {
                        "kind": "base64",
                        "data": reference_b64,
                        "mime_type": reference_data.mime_type,
                        "role": "reference_image",
                    }
                ],
                "resolution": "480p",
                "duration": 4 if minimal else 5,
                "generate_audio": False if minimal else None,
                "ratio": "16:9" if minimal else None,
            }
        ),
        SeedanceCreateTaskOutput,
    )

    print(f"  Total: {len(result.tasks)}")
    print(f"  Submitted: {result.submitted}")
    print(f"  Failed: {result.failed}")
    task_ids = ctx.submitted_ids(ARTIFACTS_DIR, result, 2)
    if not task_ids:
        return False
    all_verified = True
    listed = await ctx.call(
        "gen_task_list",
        GenTaskListInput.model_validate({"task_ids": task_ids}),
        GenTaskPage,
        background=False,
    )
    listed_ids = {task.task_id for task in listed.tasks}
    if len(listed.tasks) != len(task_ids) or listed_ids != set(task_ids):
        print("  List verification failed: missing or unexpected task IDs")
        return False
    print(f"  Listed all {len(listed_ids)} created tasks")

    pending = set(task_ids)
    deadline = time.monotonic() + 300
    while pending and time.monotonic() < deadline:
        for task_id in list(pending):
            task = await ctx.video_status(task_id)
            print(f"  Task {task_id}: {task.status}")
            if task.status in {"queued", "running"}:
                continue
            pending.remove(task_id)
            if task.status == "succeeded":
                task = await ctx.video_status(task_id, persist=True)
            video = next(
                (output.artifact for output in task.outputs if output.role == "video"), None
            )
            if (
                task.status != "succeeded"
                or task.error
                or video is None
                or video.media_type != "video"
            ):
                print(f"  Task {task_id} failed")
                all_verified = False
                continue
            await save_artifact(
                runtime.artifact_store, video, ARTIFACTS_DIR, f"variation_video_{task_id}"
            )
        if pending:
            await asyncio.sleep(10)

    if pending:
        print(f"  Timed out waiting for tasks: {sorted(pending)}")
        all_verified = False
    return all_verified


async def main(minimal: bool = False) -> int:
    header("Ark Seed MCP — Live Variation Smoke Test")

    settings = get_settings()
    print(f"  ModelArk configured: {settings.has_modelark}")
    print(f"  Seed Audio configured: {settings.has_seed_audio}")

    if minimal and not (settings.has_modelark and settings.has_seed_audio):
        print("Minimal smoke requires ModelArk and Seed Speech credentials.")
        return 1
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    async with smoke_session(settings) as (ctx, runtime):
        image_ok, reference_image = await test_image_variations(
            ctx, runtime.artifact_store, minimal=minimal
        )
        if minimal and not image_ok:
            return 1
        audio_ok = await test_audio_variations(ctx, runtime.artifact_store, minimal=minimal)
        if minimal and not audio_ok:
            return 1
        seedance_ok = (
            await test_seedance_variations(ctx, runtime, reference_image, minimal=minimal)
            if reference_image is not None
            else False
        )

    header("Done")
    return 0 if image_ok and audio_ok and seedance_ok else 1


if __name__ == "__main__":
    sys.exit(run_cli(main))

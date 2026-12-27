"""Live smoke test: generate image, audio, and video through the MCP tools.

Run with: uv run python scripts/live_smoke_test.py

Exercises the full tool handler path for all three products:
1. Seedream — generate an image, persist to artifact store
2. Seed Audio — generate audio, persist to artifact store
3. Seedance — create video task using the generated image as reference,
   poll until succeeded, persist video

All artifacts are saved locally in .artifacts/ and verified retrievable
through the configured artifact store.

Use --minimal to reuse the first image and shorten the paid generations.
"""

from __future__ import annotations

import asyncio
import base64
import sys
import time
from datetime import UTC, datetime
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
    from ark_mcp.runtime import RuntimeServices

ARTIFACTS_DIR = Path(".artifacts")


async def test_image_generation(
    ctx: SmokeClient, store: ArtifactStore, *, minimal: bool = False
) -> dict[str, str]:
    """Generate an image via seedream_generate_image and verify the artifact."""
    header("Seedream: Image Generation")
    print("Generating image: 'A serene mountain landscape at sunset, digital art'...")
    print(f"  Model: {get_settings().seedream_default_model}")
    size = image_size(minimal)
    print(f"  Size: {size}")

    result = await ctx.call(
        "seedream_generate_image",
        SeedreamGenerateInput.model_validate(
            {
                "prompt": "A serene mountain landscape at sunset, digital art",
                "size": size,
                "response_format": "url",
                "persist": True,
            }
        ),
        SeedreamGenerateOutput,
    )

    print(f"\n  Provider: {result.provider}")
    print(f"  Model: {result.model}")
    print(f"  Created: {result.created_at}")
    print(f"  Artifacts: {len(result.artifacts)}")
    print(f"  Item errors: {len(result.item_errors)}")
    print(f"  Usage: {result.usage.model_dump() if result.usage else None}")

    if (
        result.item_errors
        or len(result.artifacts) != 1
        or result.artifacts[0].media_type != "image"
    ):
        raise ValueError("Expected exactly one generated image.")
    artifact = result.artifacts[0]
    print(f"\n  Artifact ID: {artifact.id}")
    print(f"  Media type: {artifact.media_type}")
    print(f"  MIME: {artifact.mime_type}")
    print(f"  Bytes: {artifact.bytes}")
    print(f"  SHA-256: {artifact.sha256}")

    await save_artifact(store, artifact, ARTIFACTS_DIR, "smoke_test_image")

    return {"image": artifact.id}


async def test_audio_generation(
    ctx: SmokeClient, store: ArtifactStore, *, minimal: bool = False
) -> dict[str, str]:
    """Generate audio via seed_audio_generate and verify the artifact."""
    header("Seed Audio: Audio Generation")

    result = await ctx.call(
        "seed_audio_generate",
        SeedAudioGenerateInput.model_validate(
            {
                "text_prompt": SHORT_SPEECH
                if minimal
                else (
                    "Welcome to the Ark Seed Multimodal MCP Server. "
                    "This is a live smoke test of the Seed Audio generation tool. "
                    "The generated audio is persisted as a durable artifact."
                ),
                "persist": True,
            }
        ),
        SeedAudioGenerateOutput,
    )

    print(f"\n  Provider: {result.provider}")
    print(f"  Model: {result.model}")
    print(f"  Duration: {result.duration_seconds}s")
    print(f"  Billing duration: {result.billing_duration_seconds}s")
    if result.artifact is None or result.artifact.media_type != "audio":
        raise ValueError("Expected one audio artifact.")
    artifact = result.artifact
    print(f"\n  Artifact ID: {artifact.id}")
    print(f"  Media type: {artifact.media_type}")
    print(f"  MIME: {artifact.mime_type}")
    print(f"  Bytes: {artifact.bytes}")

    await save_artifact(store, artifact, ARTIFACTS_DIR, "smoke_test_audio")

    return {"audio": artifact.id}


async def test_video_generation_with_image(
    ctx: SmokeClient,
    runtime: RuntimeServices,
    *,
    minimal: bool = False,
    reference_id: str | None = None,
) -> dict[str, str]:
    """Create a Seedance video task using a generated image as reference."""
    header("Seedance: Video Generation (with generated image)")

    if minimal:
        if not reference_id:
            raise ValueError("Missing verified reference image.")
    else:
        print("Step 1: Generating reference image...")
        image_result = await ctx.call(
            "seedream_generate_image",
            SeedreamGenerateInput.model_validate(
                {
                    "prompt": "A fluffy orange cat sitting on a garden path, photorealistic",
                    "size": "1024x1024",
                    "response_format": "b64_json",
                    "persist": True,
                }
            ),
            SeedreamGenerateOutput,
        )
        if image_result.item_errors or len(image_result.artifacts) != 1:
            raise ValueError("Expected exactly one reference image.")
        reference_id = image_result.artifacts[0].id

    # Get the image data as base64 for Seedance input.
    store = runtime.artifact_store
    stored_image = await store.get(reference_id)
    if not stored_image.data or stored_image.media_type != "image":
        raise ValueError("Invalid reference image.")
    image_b64 = base64.b64encode(stored_image.data).decode()

    # Step 2: Create the video task using the generated image.
    print("\nStep 2: Creating Seedance video task...")
    print(f"  Model: {get_settings().seedance_default_model}")
    print("  Resolution: 480p")
    print(f"  Duration: {4 if minimal else 5}s")

    create_result = await ctx.call(
        "seedance_create_task",
        SeedanceCreateTaskInput.model_validate(
            {
                "prompt": "Clouds drift slowly over the mountains."
                if minimal
                else "The cat walks forward through the garden, gentle movement, warm sunlight",
                "images": [
                    {
                        "kind": "base64",
                        "data": image_b64,
                        "mime_type": stored_image.mime_type,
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

    ids = ctx.submitted_ids(ARTIFACTS_DIR, create_result, 1)
    if not ids:
        return {"video": "submission_failed"}
    task_id = ids[0]
    print(f"\n  Task ID: {task_id}")
    print(f"  Submitted: {create_result.submitted}")
    print(f"  Poll after: {create_result.recommended_poll_after_ms}ms")

    # Step 3: Poll until terminal.
    print("\nStep 3: Polling for completion...")
    max_wait_seconds = 300  # 5 minutes max
    poll_interval = 10  # seconds
    start_time = time.monotonic()

    final_result = None
    while time.monotonic() - start_time < max_wait_seconds:
        elapsed = int(time.monotonic() - start_time)
        print(f"  [{elapsed}s] Polling task {task_id}...")

        result = await ctx.video_status(task_id)

        print(f"  [{elapsed}s] Status: {result.status}")

        if result.status in ("succeeded", "failed", "expired", "cancelled"):
            final_result = result
            break

        await asyncio.sleep(poll_interval)

    if final_result is None:
        print(f"\n  TIMEOUT: Task did not complete within {max_wait_seconds}s")
        print(f"  Task ID: {task_id} (check later with gen_task_get)")
        return {"video": "timeout"}

    print(f"\n  Final status: {final_result.status}")
    print(f"  Model: {final_result.model}")
    print(f"  Created: {final_result.created_at}")
    print(f"  Updated: {final_result.updated_at}")

    if final_result.status != "succeeded" or final_result.error:
        return {"video": "failed"}
    final_result = await ctx.video_status(task_id, persist=True)
    if final_result.status != "succeeded" or final_result.error:
        return {"video": "failed"}

    artifact = next(
        (output.artifact for output in final_result.outputs if output.role == "video"), None
    )
    if artifact and artifact.media_type == "video":
        print(f"\n  Video artifact ID: {artifact.id}")
        print(f"  Media type: {artifact.media_type}")
        print(f"  MIME: {artifact.mime_type}")
        print(f"  Bytes: {artifact.bytes}")

        await save_artifact(store, artifact, ARTIFACTS_DIR, "smoke_test_video")

        return {"video": artifact.id}

    last_frame = next(
        (output.artifact for output in final_result.outputs if output.role == "last_frame"),
        None,
    )
    if last_frame:
        artifact = last_frame
        print(f"\n  Last frame artifact ID: {artifact.id}")
        await save_artifact(store, artifact, ARTIFACTS_DIR, "smoke_test_last_frame")

    return {"video": final_result.status}


async def verify_artifacts(artifact_ids: dict[str, str], store: ArtifactStore) -> bool:
    """Verify all expected artifacts are retrievable from the store."""
    header("Artifact Verification")
    all_verified = bool(artifact_ids)

    for media_type, artifact_id in artifact_ids.items():
        if artifact_id in {
            "skipped",
            "timeout",
            "submission_failed",
            "expired",
            "cancelled",
            "succeeded",
        } or artifact_id.startswith("failed"):
            print(f"  {media_type}: No verified artifact ({artifact_id})")
            all_verified = False
            continue

        print(f"  {media_type}: Retrieving artifact {artifact_id}...")
        try:
            artifact = await store.get(artifact_id)
            if not artifact.data or artifact.media_type != media_type:
                raise ValueError("Empty artifact or unexpected media type.")
            print(f"    Data: {len(artifact.data)} bytes")
            print(f"    MIME: {artifact.mime_type}")
            print(f"    Media type: {artifact.media_type}")
            print("    PASS")
        except Exception as exc:
            print(f"    FAIL: {type(exc).__name__}")
            all_verified = False

    return all_verified


async def main(minimal: bool = False) -> int:
    header("Ark Seed MCP — Live Smoke Test")
    print(f"Timestamp: {datetime.now(UTC).isoformat()}")
    print(f"Artifacts dir: {ARTIFACTS_DIR.resolve()}")

    settings = get_settings()
    print(f"ModelArk configured: {settings.has_modelark}")
    print(f"Seed Audio configured: {settings.has_seed_audio}")
    print(f"Seedream model: {settings.seedream_default_model}")
    print(f"Seedance model: {settings.seedance_default_model}")

    if minimal and not (settings.has_modelark and settings.has_seed_audio):
        print("Minimal smoke requires ModelArk and Seed Speech credentials.")
        return 1
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)

    results: dict[str, str] = {}
    async with smoke_session(settings) as (ctx, runtime):
        for media_type, check in (
            ("image", test_image_generation),
            ("audio", test_audio_generation),
            ("video", None),
        ):
            try:
                if check is not None:
                    results.update(await check(ctx, runtime.artifact_store, minimal=minimal))
                else:
                    results.update(
                        await test_video_generation_with_image(
                            ctx, runtime, minimal=minimal, reference_id=results.get("image")
                        )
                    )
            except Exception as exc:
                print(f"  {media_type} failed ({type(exc).__name__})")
                results[media_type] = "failed"
                if minimal:
                    break

        artifacts_verified = await verify_artifacts(results, runtime.artifact_store)

    # Summary
    header("Summary")
    for media_type, status in results.items():
        print(f"  {media_type}: {status}")

    expected_media = {"image", "audio", "video"}
    successful = artifacts_verified and set(results) == expected_media
    return 0 if successful else 1


if __name__ == "__main__":
    sys.exit(run_cli(main))

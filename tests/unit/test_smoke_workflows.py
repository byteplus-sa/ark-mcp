import sys
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.server import Context
from fastmcp_tasks import TasksExtension
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from _smoke_context import SmokeClient


class Request(BaseModel):
    persist_output: bool = False


class Result(BaseModel):
    task_id: str


@pytest.mark.asyncio
async def test_smoke_client_uses_real_worker_and_preserves_provider_ids(tmp_path):
    server = FastMCP("smoke-test")
    server.add_extension(TasksExtension())
    calls = []

    @server.tool(task=True)
    async def submit(input: Request, ctx: Context) -> Result:
        assert ctx.task_id is not None
        calls.append("submit")
        return Result(task_id="provider-123")

    @server.tool
    async def status(input: Request) -> Result:
        raise ValueError("poll interrupted")

    async with Client(server) as client:
        smoke = SmokeClient(client)
        result = await smoke.call("submit", Request(), Result)
        smoke.save_provider_ids(tmp_path, [result.task_id])
        with pytest.raises(Exception, match="poll interrupted"):
            await smoke.call("status", Request(), Result, background=False)
    assert calls == ["submit"]
    assert "provider-123" in (tmp_path / "smoke_provider_tasks.jsonl").read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("variation", [False, True])
@pytest.mark.parametrize("poll_failure", [False, True])
async def test_video_workflows_persist_after_status_and_never_resubmit(
    tmp_path, monkeypatch, variation, poll_failure
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import live_smoke_test as single
    import live_smoke_test_variations as multiple

    module = multiple if variation else single
    monkeypatch.setattr(module, "ARTIFACTS_DIR", tmp_path)
    artifact = SimpleNamespace(
        id="video", uri="seed-media://video", media_type="video", mime_type="video/mp4", bytes=3
    )
    reference = SimpleNamespace(id="image", media_type="image", mime_type="image/png")
    stored = {
        ref.id: SimpleNamespace(data=b"abc", mime_type=ref.mime_type, media_type=ref.media_type)
        for ref in (reference, artifact)
    }
    store = SimpleNamespace(get=AsyncMock(side_effect=stored.__getitem__))
    ids = ["provider-123", "provider-456"] if variation else ["provider-123"]
    tasks = [SimpleNamespace(task_id=value, index=i, error=None) for i, value in enumerate(ids)]
    runtime = SimpleNamespace(artifact_store=store)
    calls = []
    smoke = SmokeClient(None)

    async def call(name, params, output_type, *, background=True):
        calls.append((name, background, getattr(params, "persist_output", None)))
        if name == "seedream_generate_image":
            return SimpleNamespace(artifacts=[reference], item_errors=[])
        if name == "seedance_create_task":
            return SimpleNamespace(
                tasks=tasks,
                submitted=len(tasks),
                failed=0,
                recommended_poll_after_ms=1,
            )
        saved = (tmp_path / "smoke_provider_tasks.jsonl").read_text()
        assert all(task_id in saved for task_id in ids)
        if name == "gen_task_list":
            assert list(params.task_ids) == ids
            return SimpleNamespace(tasks=tasks)
        assert params.task_ids[0] in ids
        if poll_failure:
            raise RuntimeError("poll interrupted")
        output = SimpleNamespace(role="video", artifact=artifact if params.persist_output else None)
        task = SimpleNamespace(
            task_id=params.task_ids[0],
            usage=None,
            status="succeeded",
            outputs=[output],
            error=None,
            model="test",
            created_at=None,
            updated_at=None,
        )
        return SimpleNamespace(tasks=[task], errors=[])

    monkeypatch.setattr(smoke, "call", call)
    workflow = (
        multiple.test_seedance_variations(smoke, runtime, reference)
        if variation
        else single.test_video_generation_with_image(smoke, runtime)
    )
    if poll_failure:
        with pytest.raises(RuntimeError, match="poll interrupted"):
            await workflow
    else:
        result = await workflow
        assert result == (True if variation else {"video": "video"})
        assert [entry[1:] for entry in calls if entry[0] == "gen_task_get"] == [
            (False, False),
            (True, True),
        ] * len(ids)
        assert len(list(tmp_path.glob("*.mp4"))) == len(ids)
    assert sum(name.startswith("seedance_create_task") for name, _, _ in calls) == 1


@pytest.mark.asyncio
async def test_smoke_session_persists_video_through_real_server(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from _smoke_context import smoke_session

    import ark_mcp.runtime as runtime_module
    from ark_mcp.config.env import Settings, get_settings
    from ark_mcp.config.model_capabilities import refresh_capability_registry
    from ark_mcp.providers.modelark.generation_tasks import GenerationTaskService
    from ark_mcp.providers.modelark.schemas import (
        GenerationTaskListResponse,
        GenerationTaskResponse,
    )
    from ark_mcp.security.safe_downloader import DownloadedMedia, SafeDownloader
    from ark_mcp.tools.gen_task_get import GenTaskGetInput, GenTaskGetOutput

    get_settings.cache_clear()
    refresh_capability_registry()
    create_runtime = AsyncMock(wraps=runtime_module.create_runtime_services)
    monkeypatch.setattr(runtime_module, "create_runtime_services", create_runtime)

    settings = Settings(
        _env_file=None, artifact_dir=str(tmp_path), BYTEPLUS_MODELARK_API_KEY="test-key"
    )
    from fastmcp.server.dependencies import get_context

    task_contexts = []

    async def list_tasks(*args, **kwargs):
        task_contexts.append(get_context().task_id)
        task = GenerationTaskResponse(
            id="provider-123",
            model="dreamina-seedance-2-5-260628",
            status="succeeded",
            created_at=1721400000,
            updated_at=1721400000,
            content={"video_url": "https://example.com/video.mp4"},
        )
        return GenerationTaskListResponse(data=[task]), None

    monkeypatch.setattr(GenerationTaskService, "list_tasks", list_tasks)
    download = AsyncMock(
        return_value=DownloadedMedia(
            body=b"video", content_type="video/mp4", final_url="https://example.com/video.mp4"
        )
    )
    monkeypatch.setattr(SafeDownloader, "download", download)
    async with smoke_session(settings) as (smoke, runtime):
        status = await smoke.call(
            "gen_task_get",
            GenTaskGetInput(task_ids=["provider-123"]),
            GenTaskGetOutput,
            background=False,
        )
        assert status.tasks[0].status == "succeeded"
        assert status.tasks[0].outputs[0].artifact is None
        result = await smoke.call(
            "gen_task_get",
            GenTaskGetInput(task_ids=["provider-123"], persist_output=True),
            GenTaskGetOutput,
        )
        video = result.tasks[0].outputs[0].artifact
        assert video is not None
        assert (await runtime.artifact_store.get(video.id)).data == b"video"
    download.assert_awaited_once()
    assert task_contexts[0] is None
    assert task_contexts[1] is not None
    create_runtime.assert_awaited_once()


@pytest.mark.asyncio
async def test_incomplete_variation_batch_preserves_ids_and_fails(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import live_smoke_test_variations as multiple

    monkeypatch.setattr(multiple, "ARTIFACTS_DIR", tmp_path)
    ref = SimpleNamespace(id="image", data=b"image", mime_type="image/png")
    runtime = SimpleNamespace(artifact_store=SimpleNamespace(get=AsyncMock(return_value=ref)))
    batch = SimpleNamespace(
        tasks=[SimpleNamespace(task_id="provider-123", index=0, error=None)], submitted=1, failed=0
    )
    smoke = SmokeClient(None)
    submit = AsyncMock(return_value=batch)
    monkeypatch.setattr(smoke, "call", submit)
    assert not await multiple.test_seedance_variations(smoke, runtime, ref)
    assert "provider-123" in (tmp_path / "smoke_provider_tasks.jsonl").read_text()
    submit.assert_awaited_once()


@pytest.mark.parametrize("variation", [False, True])
@pytest.mark.parametrize("minimal", [False, True])
async def test_live_smoke_modes_use_exact_billed_requests_and_verify_outputs(
    tmp_path, monkeypatch, capsys, variation, minimal
):
    import base64

    import live_smoke_test as single
    import live_smoke_test_variations as multiple

    from ark_mcp.providers.modelark.generation_tasks import GenerationTaskService
    from ark_mcp.providers.modelark.schemas import (
        GenerationTaskListResponse,
        GenerationTaskResponse,
        SeedreamProviderResponse,
    )
    from ark_mcp.providers.modelark.seedance import SeedanceService
    from ark_mcp.providers.modelark.seedream import SeedreamService
    from ark_mcp.providers.seed_speech.schemas import SeedAudioProviderResponse
    from ark_mcp.providers.seed_speech.seed_audio import SeedAudioService
    from ark_mcp.security.safe_downloader import DownloadedMedia, SafeDownloader
    from tests.fixtures.images import solid_image

    module = multiple if variation else single
    monkeypatch.setattr(module, "ARTIFACTS_DIR", tmp_path / "outputs")
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("BYTEPLUS_MODELARK_API_KEY", "synthetic-model-key")
    monkeypatch.setenv("BYTEPLUS_SEED_SPEECH_API_KEY", "synthetic-speech-key")
    images, speeches, videos = [], [], []
    side = 960 if minimal else 1024
    image = solid_image((side, side), (0, 90, 150)).pngsave_buffer()
    encoded = base64.b64encode(image).decode()

    async def generate(self, request):
        images.append(request)
        return SeedreamProviderResponse.model_validate({"data": [{"b64_json": encoded}]}), "request"

    async def speak(self, request, *, request_id):
        speeches.append(request)
        return SeedAudioProviderResponse(audio="YWJj", duration=1, original_duration=1), "log"

    async def submit(self, request):
        videos.append(request)
        return f"task-{len(videos)}", "request"

    async def list_tasks(self, *, task_ids, **kwargs):
        return GenerationTaskListResponse(
            data=[
                GenerationTaskResponse(
                    id=value,
                    model=videos[0].model,
                    status="succeeded",
                    created_at=1721400000,
                    updated_at=1721400000,
                    content={"video_url": "https://example.org/out.mp4?sig=temporary-value"},
                )
                for value in task_ids
            ]
        ), None

    async def download(self, *args, **kwargs):
        return DownloadedMedia(
            body=b"abc", content_type="video/mp4", final_url="https://example.org/output"
        )

    monkeypatch.setattr(SeedreamService, "generate", generate)
    monkeypatch.setattr(SeedAudioService, "generate", speak)
    monkeypatch.setattr(SeedanceService, "create_task", submit)
    monkeypatch.setattr(GenerationTaskService, "list_tasks", list_tasks)
    monkeypatch.setattr(SafeDownloader, "download", download)
    assert await module.main(minimal) == 0
    expected = (
        ((2, 2, 2) if minimal else (3, 3, 2))
        if variation
        else ((1, 1, 1) if minimal else (2, 1, 1))
    )
    assert (len(images), len(speeches), len(videos)) == expected
    assert all(request.size == f"{side}x{side}" for request in images)
    assert all(("No music" in request.text_prompt) == minimal for request in speeches)
    for video in videos:
        assert video.duration == (4 if minimal else 5)
        assert video.resolution == "480p"
        assert video.generate_audio is (False if minimal else None)
        assert any(
            (item.image_url or {}).get("url", "").endswith(encoded) for item in video.content
        )
    assert len(list(module.ARTIFACTS_DIR.glob("*.mp4"))) == len(videos)
    captured = capsys.readouterr()
    assert not any(
        token in captured.out + captured.err
        for token in ("temporary-value", "synthetic-model-key", "synthetic-speech-key")
    )


@pytest.mark.parametrize("variation", [False, True])
async def test_minimal_stops_after_incomplete_image_without_additional_paid_calls(
    variation, tmp_path, monkeypatch
):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import live_smoke_test as single
    import live_smoke_test_variations as multiple

    module = multiple if variation else single
    monkeypatch.setattr(module, "ARTIFACTS_DIR", tmp_path)
    monkeypatch.setenv("BYTEPLUS_MODELARK_API_KEY", "synthetic-model-key")
    monkeypatch.setenv("BYTEPLUS_SEED_SPEECH_API_KEY", "synthetic-speech-key")
    image = SimpleNamespace(id="image", media_type="image", mime_type="image/png", data=b"abc")
    store = SimpleNamespace(get=AsyncMock(return_value=image))
    partial = SimpleNamespace(index=0, seed=42, artifact=image, error=None)
    response = SimpleNamespace(
        provider="test",
        model="test",
        usage=None,
        created_at=None,
        artifacts=[],
        item_errors=[],
        summary=SimpleNamespace(total=1, succeeded=1, failed=0, variations=[partial]),
    )
    smoke = SmokeClient(None)
    submit = AsyncMock(return_value=response)
    monkeypatch.setattr(smoke, "call", submit)

    @asynccontextmanager
    async def session(settings):
        yield smoke, SimpleNamespace(artifact_store=store)

    monkeypatch.setattr(module, "smoke_session", session)
    assert await module.main(minimal=True) == 1
    submit.assert_awaited_once()
    assert submit.await_args.args[0] == "seedream_generate_image"

"""Seedance 2.5 Flash and 2.6 family coverage on the unified create tool."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Literal

import pytest
from fastmcp import Client

from ark_mcp.config.env import get_settings
from ark_mcp.config.model_capabilities import get_capability_registry, refresh_capability_registry
from ark_mcp.providers.modelark.schemas import GenerationTaskResponse, SeedanceCreateProviderRequest
from ark_mcp.providers.modelark.seedance import SeedanceService
from ark_mcp.runtime import close_runtime_services, create_runtime_services
from ark_mcp.server import create_server
from ark_mcp.tools.seedance_create_task import (
    SeedanceCreateTaskInput,
    SeedanceCreateTaskOutput,
    seedance_create_task,
)
from tests.fixtures.fake_context import FakeContext

MODEL = "dreamina-seedance-2-5-flash-261115"
REGULAR_26 = "dreamina-seedance-2-6-261215"
FLASH_26 = "dreamina-seedance-2-6-flash-261215"


@pytest.fixture
def flash_env(test_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SEEDANCE_DEFAULT_MODEL", "dreamina-seedance-2-5-260628")
    monkeypatch.setenv("SEEDANCE_MODEL_BINDINGS", "[]")
    get_settings.cache_clear()
    refresh_capability_registry()
    yield
    get_settings.cache_clear()
    refresh_capability_registry()


@pytest.fixture
async def flash_ctx(flash_env: None) -> AsyncIterator[FakeContext]:
    runtime = await create_runtime_services(get_settings())
    try:
        yield FakeContext(lifespan_context={"runtime": runtime})
    finally:
        await close_runtime_services(runtime)


@pytest.fixture
def captured_creates(monkeypatch: pytest.MonkeyPatch) -> list[SeedanceCreateProviderRequest]:
    captured: list[SeedanceCreateProviderRequest] = []

    async def create(
        self: SeedanceService, request: SeedanceCreateProviderRequest
    ) -> tuple[str, str | None]:
        captured.append(request)
        return f"flash-task-{len(captured)}", None

    monkeypatch.setattr(SeedanceService, "create_task", create)
    return captured


async def test_flash_discovery_shares_the_existing_tool_and_keeps_regular_default(
    flash_env: None,
) -> None:
    async with Client(create_server(get_settings())) as client:
        result = await client.call_tool("ark_list_models", {"input": {"kind": "video"}})
        payload = result.structured_content
        tools = await client.list_tools()
    assert payload is not None
    models = {model["model_id"]: model for model in payload["models"]}
    assert set(models) == {MODEL, "dreamina-seedance-2-5-260628", REGULAR_26, FLASH_26}
    for model_id, family, resolutions, refs in [
        (REGULAR_26, "seedance_2_6", ["720p", "1080p", "4k"], (30, 10, 10)),
        (FLASH_26, "seedance_2_6_flash", ["480p", "720p", "1080p"], (10, 5, 5)),
    ]:
        model = models[model_id]
        assert model["tool"] == "seedance_create_task"
        assert model["family"] == family
        assert model["is_default"] is False
        limits = model["video"]
        assert limits["availability_note"] is None
        assert limits["resolutions"] == resolutions
        assert limits["duration_seconds"] == [4, 30]
        assert limits["supports_draft"] is False
        assert limits["draft_final_resolutions"] == []
        assert limits["draft_final_resolution"] is None
        assert (
            tuple(limits[f"max_reference_{kind}"] for kind in ("images", "videos", "audios"))
            == refs
        )
    flash = models[MODEL]
    assert (flash["family"], flash["tool"], flash["is_default"]) == (
        "seedance_2_5_flash",
        "seedance_create_task",
        False,
    )
    assert models["dreamina-seedance-2-5-260628"]["is_default"] is True
    assert flash["video"]["resolutions"] == ["480p", "720p"]
    assert flash["video"]["duration_seconds"] == [4, 30]
    assert (
        flash["video"]["max_reference_images"],
        flash["video"]["max_reference_videos"],
        flash["video"]["max_reference_audios"],
    ) == (10, 5, 5)
    regular = models["dreamina-seedance-2-5-260628"]["video"]
    assert (
        regular["max_reference_images"],
        regular["max_reference_videos"],
        regular["max_reference_audios"],
    ) == (30, 10, 10)
    assert flash["video"]["supports_draft"] is False
    assert flash["video"]["draft_final_resolution"] is None
    assert flash["video"]["draft_final_resolutions"] == []
    assert flash["video"]["task_types"] == ["auto", "reference", "edit", "extend"]
    assert flash["video"]["output_formats"] == ["mp4", "mov"]
    assert not any("flash" in tool.name for tool in tools)


async def test_flash_forwards_the_supplied_multimodal_request(
    flash_ctx: FakeContext, captured_creates: list[SeedanceCreateProviderRequest]
) -> None:
    image_urls = [
        "https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_image/r2v_tea_pic1.jpg",
        "https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_image/r2v_tea_pic2.jpg",
    ]
    video_url = "https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_video/r2v_tea_video1.mp4"
    audio_url = "https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_audio/r2v_tea_audio1.mp3"
    result = await seedance_create_task(
        SeedanceCreateTaskInput(
            model=MODEL,
            prompt="Use Video 1 POV and Audio 1 for a fruit tea promotional ad.",
            images=image_urls,
            videos=[video_url],
            audios=[audio_url],
            generate_audio=True,
            ratio="16:9",
            duration=11,
            watermark=False,
        ),
        flash_ctx,
    )
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert (result.model, result.family, result.submitted) == (MODEL, "seedance_2_5_flash", 1)
    body = captured_creates[0].model_dump(exclude_none=True)
    assert body["model"] == MODEL
    assert (body["duration"], body["ratio"], body["generate_audio"], body["watermark"]) == (
        11,
        "16:9",
        True,
        False,
    )
    assert body["content"][1:] == [
        {"type": "image_url", "image_url": {"url": url}, "role": "reference_image"}
        for url in image_urls
    ] + [
        {"type": "video_url", "video_url": {"url": video_url}, "role": "reference_video"},
        {"type": "audio_url", "audio_url": {"url": audio_url}, "role": "reference_audio"},
    ]


@pytest.mark.parametrize("resolution", [None, "480p", "720p"])
@pytest.mark.parametrize("duration", [None, -1, 4, 30])
async def test_flash_accepts_supported_resolution_and_duration_boundaries(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    resolution: str | None,
    duration: int | None,
) -> None:
    result = await seedance_create_task(
        SeedanceCreateTaskInput.model_validate(
            {
                "model": MODEL,
                "prompt": "A fruit tea ad",
                "resolution": resolution,
                "duration": duration,
                "dry_run": True,
            }
        ),
        flash_ctx,
    )
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert result.preview is not None
    body = result.preview.requests[0]
    assert body.get("resolution") == resolution
    assert body.get("duration") == duration
    assert captured_creates == []


@pytest.mark.parametrize("resolution", ["1080p", "4k"])
async def test_flash_rejects_high_resolution_before_submission(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    resolution: str,
) -> None:
    with pytest.raises(ValueError, match=f"resolution '{resolution}' is not supported"):
        await seedance_create_task(
            SeedanceCreateTaskInput.model_validate(
                {
                    "model": MODEL,
                    "prompt": "A tea ad",
                    "resolution": resolution,
                }
            ),
            flash_ctx,
        )
    assert captured_creates == []


@pytest.mark.parametrize("model", [MODEL, REGULAR_26, FLASH_26])
async def test_non_draft_models_reject_preview_before_submission(
    model: str,
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
) -> None:
    with pytest.raises(ValueError, match=r"Draft mode .* is not supported"):
        await seedance_create_task(
            SeedanceCreateTaskInput(model=model, prompt="A tea ad", draft=True), flash_ctx
        )
    assert captured_creates == []


@pytest.mark.parametrize("resolution", [None, "4k"])
@pytest.mark.parametrize("model", [MODEL, REGULAR_26, FLASH_26])
async def test_non_draft_models_reject_promotion_before_submission(
    model: str,
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    monkeypatch: pytest.MonkeyPatch,
    resolution: Literal["4k"] | None,
) -> None:
    async def load(task_id: str, ctx: FakeContext) -> GenerationTaskResponse:
        return GenerationTaskResponse(id=task_id, model=model, draft=True, status="succeeded")

    monkeypatch.setattr("ark_mcp.tools.seedance_create_task.load_draft_task", load)
    with pytest.raises(ValueError, match=r"Draft mode .* is not supported"):
        await seedance_create_task(
            SeedanceCreateTaskInput(draft_task_id="draft-1", resolution=resolution), flash_ctx
        )
    assert captured_creates == []


async def test_flash_variations_keep_the_same_model_and_resolution(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
) -> None:
    result = await seedance_create_task(
        SeedanceCreateTaskInput(
            model=MODEL,
            resolution="720p",
            variations=2,
            variation_prompts=["A sunrise tea ad", "A sunset tea ad"],
        ),
        flash_ctx,
    )
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert (result.submitted, result.failed) == (2, 0)
    assert len(captured_creates) == 2
    assert {(request.model, request.resolution) for request in captured_creates} == {
        (MODEL, "720p")
    }


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("field,maximum", [("images", 10), ("videos", 5), ("audios", 5)])
async def test_flash_rejects_excess_references_before_submission(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    field: str,
    maximum: int,
    dry_run: bool,
) -> None:
    with pytest.raises(ValueError, match=f"maximum of {maximum}"):
        request = SeedanceCreateTaskInput.model_validate(
            {
                "model": MODEL,
                field: ["https://cdn.example.com/reference"] * (maximum + 1),
                "dry_run": dry_run,
            }
        )
        await seedance_create_task(request, flash_ctx)
    assert captured_creates == []


@pytest.mark.parametrize("duration", [0, 3, 31])
async def test_flash_rejects_invalid_durations_before_submission(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    duration: int,
) -> None:
    with pytest.raises(ValueError):
        request = SeedanceCreateTaskInput(model=MODEL, prompt="A tea ad", duration=duration)
        await seedance_create_task(request, flash_ctx)
    assert captured_creates == []


@pytest.mark.parametrize("task_type", ["auto", "reference", "edit", "extend"])
async def test_flash_supports_structured_task_types_and_mov(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    task_type: str,
) -> None:
    result = await seedance_create_task(
        SeedanceCreateTaskInput.model_validate(
            {
                "model": MODEL,
                "prompt": "Edit or continue the fruit tea ad.",
                "videos": ["https://cdn.example.com/tea.mp4"],
                "output_format": "mov",
                "omni_reference_task_type": task_type,
                "dry_run": True,
            }
        ),
        flash_ctx,
    )
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert result.preview is not None
    assert result.preview.requests[0]["omni_reference_task_type"] == task_type
    assert result.preview.requests[0]["output_format"] == "mov"
    assert captured_creates == []


@pytest.mark.parametrize("dry_run", [False, True])
async def test_flash_supports_audio_only_input_and_reference_count_boundaries(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    dry_run: bool,
) -> None:
    for media in [
        {"audios": ["https://cdn.example.com/music.mp3"]},
        {
            "images": ["https://cdn.example.com/tea.jpg"] * 10,
            "videos": ["https://cdn.example.com/tea.mp4"] * 5,
            "audios": ["https://cdn.example.com/music.mp3"] * 5,
        },
    ]:
        result = await seedance_create_task(
            SeedanceCreateTaskInput.model_validate({"model": MODEL, "dry_run": dry_run, **media}),
            flash_ctx,
        )
        assert isinstance(result, SeedanceCreateTaskOutput)
        reference_count = sum(len(references) for references in media.values())
        if dry_run:
            assert result.preview is not None
            assert len(result.preview.requests[0]["content"]) == reference_count
        else:
            assert result.submitted == 1
            assert len(captured_creates[-1].content) == reference_count
    assert len(captured_creates) == (0 if dry_run else 2)


async def test_custom_flash_endpoint_keeps_flash_limits(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "SEEDANCE_MODEL_BINDINGS",
        '[{"model_id":"dreamina-seedance-2-5-260628","family":"seedance_2_5"},'
        '{"model_id":"ep-flash","family":"seedance_2_5_flash"}]',
    )
    get_settings.cache_clear()
    refresh_capability_registry()
    caps = get_capability_registry().resolve_video_model("ep-flash")
    assert caps.supported_resolutions == ("480p", "720p")
    assert caps.supports_draft is False
    assert (
        caps.max_reference_images,
        caps.max_reference_videos,
        caps.max_reference_audios,
    ) == (10, 5, 5)
    for field, maximum in [("images", 10), ("videos", 5), ("audios", 5)]:
        with pytest.raises(ValueError, match=f"maximum of {maximum}"):
            await seedance_create_task(
                SeedanceCreateTaskInput.model_validate(
                    {
                        "model": "ep-flash",
                        field: ["https://cdn.example.com/reference"] * (maximum + 1),
                    }
                ),
                flash_ctx,
            )
    with pytest.raises(ValueError, match="resolution '4k' is not supported"):
        await seedance_create_task(
            SeedanceCreateTaskInput(model="ep-flash", prompt="A tea ad", resolution="4k"),
            flash_ctx,
        )
    assert captured_creates == []


@pytest.mark.parametrize(
    "model,resolution", [(REGULAR_26, "4k"), (FLASH_26, "480p"), (FLASH_26, "1080p")]
)
async def test_2_6_preview_and_variations_use_the_selected_model(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    model: str,
    resolution: str,
) -> None:
    request = SeedanceCreateTaskInput.model_validate(
        {
            "model": model,
            "resolution": resolution,
            "duration": 30,
            "prompt": "Continue the shot as the boat docks.",
            "videos": ["https://cdn.example.com/boat.mp4"],
            "omni_reference_task_type": "extend",
            "output_format": "mov",
            "variations": 2,
            "dry_run": True,
        }
    )
    preview = await seedance_create_task(request, flash_ctx)
    assert isinstance(preview, SeedanceCreateTaskOutput)
    assert preview.preview is not None
    assert preview.preview.estimated_cost_usd == 0.70
    assert len(preview.preview.requests) == 2
    assert captured_creates == []
    result = await seedance_create_task(request.model_copy(update={"dry_run": False}), flash_ctx)
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert result.submitted == len(captured_creates) == 2
    for body in preview.preview.requests + [
        r.model_dump(exclude_none=True) for r in captured_creates
    ]:
        assert (body["model"], body["resolution"], body["duration"]) == (model, resolution, 30)
        assert "draft" not in body
        assert body["omni_reference_task_type"] == "extend"
        assert body["output_format"] == "mov"


@pytest.mark.parametrize("model", [REGULAR_26, FLASH_26])
@pytest.mark.parametrize("roles", [["first_frame"], ["first_frame", "last_frame"]])
async def test_2_6_frame_inputs_keep_their_roles(
    flash_ctx: FakeContext, model: str, roles: list[str]
) -> None:
    request = SeedanceCreateTaskInput.model_validate(
        {
            "model": model,
            "images": [{"url": f"https://example.com/{role}.png", "role": role} for role in roles],
            "ratio": "adaptive",
            "dry_run": True,
        }
    )
    result = await seedance_create_task(request, flash_ctx)
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert result.preview is not None
    assert [item["role"] for item in result.preview.requests[0]["content"]] == roles


@pytest.mark.parametrize("model,resolution", [(REGULAR_26, "480p"), (FLASH_26, "4k")])
async def test_2_6_rejects_unsupported_resolutions_before_submission(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    model: str,
    resolution: str,
) -> None:
    with pytest.raises(ValueError, match="resolution"):
        await seedance_create_task(
            SeedanceCreateTaskInput.model_validate(
                {"model": model, "prompt": "A boat docks", "resolution": resolution}
            ),
            flash_ctx,
        )
    assert captured_creates == []


async def test_custom_2_6_bindings_control_discovery_and_default_routing(
    flash_ctx: FakeContext,
    captured_creates: list[SeedanceCreateProviderRequest],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SEEDANCE_DEFAULT_MODEL", "ep-speed")
    monkeypatch.setenv(
        "SEEDANCE_MODEL_BINDINGS",
        '[{"model_id":"ep-quality","family":"seedance_2_6"},'
        '{"model_id":"ep-speed","family":"seedance_2_6_flash"}]',
    )
    get_settings.cache_clear()
    registry = refresh_capability_registry()
    assert set(registry.list_video_models()) == {"ep-quality", "ep-speed"}
    assert registry.resolve_video_model("ep-quality").supported_resolutions == (
        "720p",
        "1080p",
        "4k",
    )
    assert registry.resolve_video_model(None).availability_note is None
    with pytest.raises(ValueError, match="resolution"):
        await seedance_create_task(
            SeedanceCreateTaskInput(prompt="A boat", resolution="4k"), flash_ctx
        )
    result = await seedance_create_task(
        SeedanceCreateTaskInput(prompt="A boat", resolution="480p"), flash_ctx
    )
    assert isinstance(result, SeedanceCreateTaskOutput)
    assert result.family == "seedance_2_6_flash"
    assert [(r.model, r.resolution) for r in captured_creates] == [("ep-speed", "480p")]

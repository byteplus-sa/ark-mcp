"""Integration tests for ``ark_list_models`` through an MCP client."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.config.model_capabilities import refresh_capability_registry
from ark_mcp.server import create_server


@pytest.fixture
def configured(test_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv(
        "SEEDANCE_MODEL_BINDINGS",
        '[{"model_id":"dreamina-seedance-2-0-260128","family":"standard"},'
        '{"model_id":"dreamina-seedance-2-5-260628","family":"seedance_2_5"}]',
    )
    get_settings.cache_clear()
    refresh_capability_registry()
    yield
    get_settings.cache_clear()
    refresh_capability_registry()


async def _list_models(
    arguments: dict[str, Any], *, settings: Settings | None = None
) -> dict[str, Any]:
    async with Client(create_server(settings or get_settings())) as client:
        result = await client.call_tool("ark_list_models", {"input": arguments})
    assert result.structured_content is not None
    return result.structured_content


def _by_id(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {model["model_id"]: model for model in payload["models"]}


async def test_lists_every_configured_kind(configured: None) -> None:
    models = _by_id(await _list_models({}))
    assert {model["kind"] for model in models.values()} == {
        "video",
        "image",
        "audio",
        "understanding",
    }
    seedance_2_5 = models["dreamina-seedance-2-5-260628"]
    assert set(seedance_2_5) == {
        "audio",
        "family",
        "image",
        "is_default",
        "kind",
        "model_id",
        "pricing",
        "tool",
        "tts",
        "understanding",
        "video",
    }
    assert seedance_2_5["tool"] == "seedance_create_task"
    assert seedance_2_5["video"]["duration_seconds"] == [4, 30]
    assert seedance_2_5["video"]["supports_draft"] is True
    assert seedance_2_5["video"]["draft_final_resolution"] == "1080p"
    assert seedance_2_5["video"]["draft_final_resolutions"] == ["1080p", "4k"]
    assert seedance_2_5["video"]["task_types"] == ["auto", "reference", "edit", "extend"]
    assert seedance_2_5["video"]["resolutions"] == ["480p", "720p", "1080p", "4k"]
    seedance_2 = models["dreamina-seedance-2-0-260128"]
    assert seedance_2["is_default"] is True
    assert seedance_2["video"]["draft_final_resolution"] is None
    assert seedance_2["video"]["draft_final_resolutions"] == []
    assert seedance_2["video"]["task_types"] == []
    assert seedance_2["video"]["resolutions"][-1] == "4k"


async def test_kind_filter_limits_results(configured: None) -> None:
    payload = await _list_models({"kind": "image"})
    assert [model["kind"] for model in payload["models"]] == ["image"]
    assert payload["models"][0]["image"]["supports_transparent_background"] is True


async def test_understanding_models_report_modalities_and_defaults(configured: None) -> None:
    models = _by_id(await _list_models({"kind": "understanding"}))
    audio_model = models["seed-2-0-lite-260428"]
    assert audio_model["understanding"]["modalities"] == ["audio"]
    assert audio_model["is_default"] is True
    turbo = models["dola-seed-2-1-turbo-260628"]
    assert "audio" not in turbo["understanding"]["modalities"]
    assert turbo["tool"] == "seed_understand"


@pytest.mark.parametrize("audio_model_id", ["seed-2-0-lite-260428", "dola-seed-2-1-turbo-260628"])
async def test_understanding_discovery_matches_named_tool_schema(
    configured: None, monkeypatch: pytest.MonkeyPatch, audio_model_id: str
) -> None:
    monkeypatch.setenv("SEED_AUDIO_UNDERSTANDING_MODEL", audio_model_id)
    get_settings.cache_clear()
    refresh_capability_registry()
    payload = await _list_models({"kind": "understanding"})
    tools = {tool.name: tool for tool in await create_server(get_settings()).list_tools()}
    fields_by_modality = {"image": "images", "video": "videos", "audio": "audios"}

    for model in payload["models"]:
        schema = tools[model["tool"]].parameters
        input_properties = schema["properties"]["input"]["properties"]
        limits = model["understanding"]
        for modality in limits["modalities"]:
            field = fields_by_modality[modality]
            assert field in input_properties, (model["tool"], modality)
            arguments = {
                "prompt": "Describe the supplied media.",
                field: [
                    {"kind": "url", "url": "https://cdn.example.com/reference"}
                    for _ in range(limits["max_media_parts"])
                ],
            }
            Draft202012Validator(schema).validate({"input": arguments})

    audio_model = _by_id(payload)[audio_model_id]
    assert audio_model["tool"] == "seed_audio_understand"
    assert audio_model["understanding"]["modalities"] == ["audio"]
    assert audio_model["understanding"]["max_media_parts"] == 8


async def test_disabled_services_explain_how_to_enable_them(configured: None) -> None:
    services = {item["service"]: item for item in (await _list_models({}))["services"]}
    assert set(services) == {
        "asset_delete",
        "asset_library",
        "modelark",
        "moderation",
        "object_storage",
        "omnihuman",
        "seed_audio",
        "seed_tts",
        "speech_to_text",
    }
    assert services["modelark"] == {"service": "modelark", "enabled": True, "reason": None}
    assert services["omnihuman"]["enabled"] is False
    assert "BYTEPLUS_OMNIHUMAN_ENABLED" in services["omnihuman"]["reason"]


async def test_reasons_never_contain_secret_values(configured: None) -> None:
    payload = await _list_models({})
    rendered = str(payload)
    assert "sk-test-modelark" not in rendered
    assert "ak-test-tos" not in rendered


async def test_no_models_without_provider_keys(test_env: None) -> None:
    settings = Settings(
        _env_file=None,
        BYTEPLUS_MODELARK_API_KEY="",
        BYTEPLUS_SEED_SPEECH_API_KEY="",
    )
    payload = await _list_models({}, settings=settings)
    assert payload["models"] == []
    services = {item["service"]: item for item in payload["services"]}
    assert services["modelark"]["enabled"] is False
    assert services["modelark"]["reason"] == "Set BYTEPLUS_MODELARK_API_KEY."


@pytest.mark.parametrize("kind", ["3d", "invalid"])
async def test_invalid_kind_is_rejected(configured: None, kind: str) -> None:
    async with Client(create_server(get_settings())) as client:
        result = await client.call_tool(
            "ark_list_models", {"input": {"kind": kind}}, raise_on_error=False
        )
    assert result.is_error


@pytest.mark.parametrize("speech_configured", [False, True])
@pytest.mark.parametrize("modelark_configured", [False, True])
async def test_audio_discovery_matches_provider_keys(
    test_env: None,
    speech_configured: bool,
    modelark_configured: bool,
) -> None:
    modelark_key = "test-modelark" if modelark_configured else ""
    speech_key = "test-speech" if speech_configured else ""
    settings = Settings(
        _env_file=None,
        BYTEPLUS_MODELARK_API_KEY=modelark_key,
        BYTEPLUS_SEED_SPEECH_API_KEY=speech_key,
    )
    payload = await _list_models({"kind": "audio"}, settings=settings)
    models = _by_id(payload)
    services = {item["service"]: item for item in payload["services"]}
    assert services["seed_audio"]["enabled"] is (speech_configured or modelark_configured)
    assert services["seed_tts"]["enabled"] is speech_configured
    assert ("seed-audio-1.0" in models) is speech_configured
    assert ("dola-seed-tts-3.0" in models) is speech_configured
    assert ("dola-seed-audio-1-5-261128" in models) is modelark_configured

    if speech_configured:
        legacy = models["seed-audio-1.0"]
        assert legacy["tool"] == "seed_audio_generate"
        assert legacy["is_default"] is True
        assert legacy["audio"]["output_formats"] == ["wav", "mp3", "pcm", "ogg"]
        assert legacy["audio"]["max_variations"] == 5
        tts = models["dola-seed-tts-3.0"]
        assert tts["tool"] == "seed_tts_generate"
        assert tts["tts"]["max_text_characters"] == 10000
        assert tts["tts"]["output_formats"] == ["mp3", "pcm", "ogg_opus"]
    if modelark_configured:
        preview = models["dola-seed-audio-1-5-261128"]
        assert preview["tool"] == "seed_audio_generate"
        assert preview["is_default"] is False
        assert preview["audio"]["output_formats"] == ["wav", "mp3", "pcm", "ogg_opus"]
        assert preview["audio"]["max_reference_audios"] == 6
        assert preview["audio"]["max_reference_images"] == 1
        assert preview["audio"]["max_reference_videos"] == 1
        assert preview["audio"]["max_variations"] == 1
        assert preview["audio"]["operations"] == ["generation", "separation", "dubbing"]

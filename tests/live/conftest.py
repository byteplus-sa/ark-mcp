"""Opt-in end-to-end transcription through the native task protocol."""

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp_tasks import call_tool_task

from ark_mcp.config.env import get_settings

_SPEECH = {
    ".wav": "The sky is blue and the sun is shining. Today we are going to the park.",
    ".mp3": (
        "Welcome to the morning podcast. Today we are talking about coffee. "
        "Our first guest grows coffee beans on a mountain farm. "
        "Thank you for listening and have a wonderful day."
    ),
}


def _synthesize(directory: Path, suffix: str) -> Path:
    """Keep synthesized test media local until the explicit live transcription."""
    ffmpeg = shutil.which("ffmpeg")
    if sys.platform == "darwin":
        speaker = shutil.which("say")
        source = directory / "speech.aiff"
        args = ["-v", "Samantha", "-o", str(source)]
    else:
        speaker = shutil.which("espeak-ng") or shutil.which("espeak")
        source = directory / "speech.wav"
        args = ["-v", "en-us", "-w", str(source)]
    if not (speaker and ffmpeg):
        pytest.fail("Supply the sample or install FFmpeg and macOS say or eSpeak NG.")
    subprocess.run([speaker, *args, _SPEECH[suffix]], check=True, timeout=30)
    sample = directory / f"synthetic{suffix}"
    codec = "pcm_s16le" if suffix == ".wav" else "libmp3lame"
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(source),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            codec,
            str(sample),
        ],
        check=True,
        timeout=30,
    )
    return sample


@pytest.fixture(autouse=True)
def isolate_settings_env():
    """Keep shell-provided Speech credentials available only for the live suite."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def transcribe(request: pytest.FixtureRequest, socket_enabled: None, tmp_path: Path):
    if not request.config.getoption("force_enable_socket", default=False):
        pytest.skip("Live transcription requires --force-enable-socket")

    from ark_mcp.server import create_server

    settings = get_settings()
    if not settings.has_stt:
        pytest.fail("Live transcription requires BYTEPLUS_SEED_SPEECH_API_KEY.")
    # Keep the configured ledger when a daily limit is active.
    settings = settings.model_copy(update={"modelark_pricing_refresh_seconds": 0})
    if not settings.daily_budget_usd:
        settings = settings.model_copy(
            update={"artifact_dir": str(tmp_path / "artifacts"), "artifact_backend": "filesystem"}
        )

    async def run(sample: Path) -> dict[str, Any]:
        synthetic = not sample.is_file()
        if synthetic:
            sample = _synthesize(tmp_path, sample.suffix)
        audio = {"audio_file_path": str(sample), "audio_format": sample.suffix[1:]}
        async with Client(create_server(settings)) as client:
            task = await call_tool_task(client, "speech_to_text", {"input": {"audio": audio}})
            result = await task.result()
        assert not result.is_error, "Transcription failed"
        content = result.structured_content
        assert content is not None, "No structured content returned"
        text = content["result"].get("text")
        assert text, "Expected non-empty transcription"
        if synthetic:
            expected = "park" if sample.suffix == ".wav" else "coffee"
            assert expected in text.lower(), "Expected spoken word in synthetic transcription"
        return content

    return run

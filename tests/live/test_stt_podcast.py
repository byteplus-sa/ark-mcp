"""Live test for speech_to_text with MP3 audio.

Requires a valid BYTEPLUS_SEED_SPEECH_API_KEY in the environment or .env.
Uses local speech synthesis if out/pax_silica_podcast.mp3 is missing.

Run with:
    uv run pytest tests/live/test_stt_podcast.py -v -s --force-enable-socket
"""

from __future__ import annotations

import json
from pathlib import Path

SAMPLE_MP3 = Path(__file__).resolve().parents[2] / "out" / "pax_silica_podcast.mp3"
OUTPUT_FILE = Path(__file__).resolve().parents[2] / "out" / "pax_silica_podcast_transcription.json"


class TestSpeechToTextPodcastLive:
    async def test_transcribe_podcast_mp3(self, transcribe, tmp_path: Path) -> None:
        content = await transcribe(SAMPLE_MP3)
        transcription = content["result"]
        text = transcription.get("text", "")
        utterances = transcription.get("utterances", [])

        print("\n=== Podcast Transcription Result ===")
        print(f"Text length: {len(text)} chars")
        print(f"Utterances: {len(utterances)}")
        for i, u in enumerate(utterances):
            print(f"\n  Utterance {i}: {u['text'][:120]}...")
            print(f"    Time: {u.get('start_time_ms')}-{u.get('end_time_ms')}ms")
            words = u.get("words", [])
            if words:
                print(f"    Words: {len(words)}")

        print("\n=== Full Text (first 500 chars) ===")
        print(text[:500])
        if len(text) > 500:
            print(f"... ({len(text) - 500} more chars)")

        destination = OUTPUT_FILE if SAMPLE_MP3.is_file() else tmp_path / OUTPUT_FILE.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(content, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"\n=== Result persisted to {destination} ===")

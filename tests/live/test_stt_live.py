"""Live test for speech_to_text with WAV audio.

Requires a valid BYTEPLUS_SEED_SPEECH_API_KEY in the environment or .env.
Uses local speech synthesis if sample/mix_s01_v03.wav is missing.

Run with:
    uv run pytest tests/live/test_stt_live.py -v -s --force-enable-socket
"""

from __future__ import annotations

from pathlib import Path

SAMPLE_WAV = Path(__file__).resolve().parents[2] / "sample" / "mix_s01_v03.wav"


class TestSpeechToTextLive:
    async def test_transcribe_sample_wav(self, transcribe) -> None:
        content = await transcribe(SAMPLE_WAV)
        transcription = content["result"]
        text = transcription.get("text", "")
        utterances = transcription.get("utterances", [])

        print("\n=== Transcription Result ===")
        print(f"Text: {text}")
        print(f"Utterances: {len(utterances)}")
        for i, u in enumerate(utterances):
            print(f"\n  Utterance {i}: {u['text']}")
            print(f"    Time: {u.get('start_time_ms')}-{u.get('end_time_ms')}ms")
            words = u.get("words", [])
            if words:
                print(f"    Words: {len(words)}")
                for w in words[:5]:
                    print(f"      '{w['text']}' ({w.get('confidence', 'N/A')})")
                if len(words) > 5:
                    print(f"      ... and {len(words) - 5} more")

"""Unit tests for Seedance reference input auto-coercion."""

from __future__ import annotations

from itertools import product

import pytest
from pydantic import ValidationError

from ark_mcp.tools._seedance_shared import (
    SeedanceAudioInput,
    SeedanceVideoInput,
)
from ark_mcp.tools.seedance_create_task import SeedanceCreateTaskInput


class TestSeedanceImageCoercion:
    """Image reference accepts a plain URL string or {"url": ...} shorthand."""

    def test_plain_string_coerced_to_reference_image(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="a cat",
            images=["https://example.com/cat.png"],
        )
        img = inp.images[0]
        assert img.kind == "url"
        assert img.url == "https://example.com/cat.png"
        assert img.role == "reference_image"

    def test_url_only_dict_coerced(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="a cat",
            images=[{"url": "https://example.com/cat.png"}],
        )
        img = inp.images[0]
        assert img.kind == "url"
        assert img.url == "https://example.com/cat.png"
        assert img.role == "reference_image"

    def test_full_dict_preserves_explicit_role(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="a cat",
            images=[{"kind": "url", "url": "https://example.com/start.png", "role": "first_frame"}],
        )
        img = inp.images[0]
        assert img.kind == "url"
        assert img.role == "first_frame"

    def test_full_dict_without_role_keeps_none(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="a cat",
            images=[{"kind": "url", "url": "https://example.com/cat.png"}],
        )
        img = inp.images[0]
        assert img.kind == "url"
        assert img.role is None

    def test_base64_dict_unaffected(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="a cat",
            images=[{"kind": "base64", "data": "aGVsbG8=", "mime_type": "image/png"}],
        )
        img = inp.images[0]
        assert img.kind == "base64"
        assert img.role is None

    def test_malformed_dict_raises_tailored_error(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            SeedanceCreateTaskInput(prompt="a cat", images=[{"mime_type": "image/png"}])
        assert "Expected each image reference" in str(exc_info.value)

    def test_data_only_dict_raises_tailored_error(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            SeedanceCreateTaskInput(
                prompt="a cat",
                images=[{"data": "aGVsbG8=", "mime_type": "image/png"}],
            )
        assert "Expected each image reference" in str(exc_info.value)


_FIRST_FRAME = {"url": "https://example.com/start.png", "role": "first_frame"}
_LAST_FRAME = {"url": "https://example.com/end.png", "role": "last_frame"}


class TestSeedanceFrameInputs:
    def test_frame_only_requests_require_auto_mode_and_adaptive_ratio(self) -> None:
        """781d5d1. Frames cannot become reference inputs by selecting an explicit mode."""
        for images, mode, ratio, media in product(
            ([_FIRST_FRAME], [_FIRST_FRAME, _LAST_FRAME]),
            (None, "auto", "reference", "edit", "extend"),
            (None, "adaptive", "16:9"),
            ({}, {"videos": ["asset://clip"]}, {"audios": ["asset://voice"]}),
        ):
            request = dict(images=images, omni_reference_task_type=mode, ratio=ratio, **media)
            if not media and mode in (None, "auto") and ratio in (None, "adaptive"):
                SeedanceCreateTaskInput.model_validate(request)
            else:
                with pytest.raises(ValidationError):
                    SeedanceCreateTaskInput.model_validate(request)

    @pytest.mark.parametrize(
        "images",
        [
            [_LAST_FRAME],
            [_FIRST_FRAME, _FIRST_FRAME],
            [_FIRST_FRAME, _LAST_FRAME, _LAST_FRAME],
            [_FIRST_FRAME, "https://example.com/ref.png"],
            [_FIRST_FRAME, {"kind": "url", "url": "https://example.com/other.png"}],
        ],
    )
    def test_invalid_frame_roles(self, images: list[object]) -> None:
        with pytest.raises(ValidationError, match="first_frame"):
            SeedanceCreateTaskInput.model_validate({"images": images})

    @pytest.mark.parametrize(
        "extra",
        [
            {"videos": ["https://example.com/ref.mp4"]},
            {"audios": ["https://example.com/ref.wav"]},
            {"omni_reference_task_type": "reference"},
        ],
    )
    def test_frames_cannot_mix_with_omni_references(self, extra: dict[str, object]) -> None:
        with pytest.raises(ValidationError, match="reference"):
            SeedanceCreateTaskInput.model_validate({"images": [_FIRST_FRAME, _LAST_FRAME], **extra})


class TestSeedanceAudioCoercion:
    """Audio reference accepts a plain URL string or {"url": ...} shorthand."""

    def test_plain_string_coerced(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="dance",
            videos=[SeedanceVideoInput(url="https://example.com/v.mp4")],
            audios=["https://example.com/song.wav"],
        )
        aud = inp.audios[0]
        assert aud.kind == "url"
        assert aud.url == "https://example.com/song.wav"
        assert aud.role == "reference_audio"

    def test_url_only_dict_coerced(self) -> None:
        aud = SeedanceAudioInput.model_validate({"url": "https://example.com/song.wav"})
        assert aud.kind == "url"
        assert aud.url == "https://example.com/song.wav"
        assert aud.role == "reference_audio"

    def test_malformed_dict_raises_tailored_error(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            SeedanceAudioInput.model_validate({"mime_type": "audio/mpeg"})
        assert "Expected each audio reference" in str(exc_info.value)


class TestSeedanceVideoCoercion:
    """Video reference accepts a plain URL string."""

    def test_plain_string_coerced(self) -> None:
        vid = SeedanceVideoInput.model_validate("https://example.com/v.mp4")
        assert vid.kind == "url"
        assert vid.url == "https://example.com/v.mp4"
        assert vid.role == "reference_video"

    def test_dict_unaffected(self) -> None:
        vid = SeedanceVideoInput.model_validate({"url": "https://example.com/v.mp4"})
        assert vid.url == "https://example.com/v.mp4"
        assert vid.role == "reference_video"


class TestSeedance25Coercion:
    """Seedance 2.5 inherits the same coercion via shared models."""

    def test_plain_string_image_coerced(self) -> None:
        inp = SeedanceCreateTaskInput(
            prompt="a cat",
            images=["https://example.com/cat.png"],
        )
        assert inp.images[0].kind == "url"
        assert inp.images[0].role == "reference_image"

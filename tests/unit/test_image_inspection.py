from __future__ import annotations

import asyncio
import zlib
from struct import pack

import pytest
import pyvips

from ark_mcp.artifacts import image_inspection
from ark_mcp.artifacts.image_inspection import inspect_image_bytes
from tests.fixtures.images import solid_image


def make_image(image_format: str = "PNG", *, transparent: bool = False) -> bytes:
    color = (0, 0, 255, 0) if transparent else (0, 0, 255)
    return solid_image((32, 24), color).write_to_buffer(f".{image_format.lower()}")


def _chunk(kind: bytes, payload: bytes = b"") -> bytes:
    return pack(">I", len(payload)) + kind + payload + pack(">I", zlib.crc32(kind + payload))


def _png(*chunks: bytes, depth: int = 8, color_type: int = 6) -> bytes:
    """Build one-pixel PNGs independently of the decoder's supported encoders."""
    header = _chunk(b"IHDR", pack(">IIBBBBB", 1, 1, depth, color_type, 0, 0, 0))
    return b"\x89PNG\r\n\x1a\n" + header + b"".join(chunks) + _chunk(b"IEND")


@pytest.mark.parametrize("image_format", ["PNG", "JPEG"])
def test_inspection_measures_format_dimensions_and_opaque_pixels(image_format: str) -> None:
    result = inspect_image_bytes(make_image(image_format))
    assert result.status == "verified"
    assert result.width == 32
    assert result.height == 24
    assert result.output_format == image_format.lower()
    assert result.has_transparency is False
    assert result.issues == []


def test_inspection_checks_actual_alpha_not_only_rgba_mode() -> None:
    assert inspect_image_bytes(make_image(transparent=True)).has_transparency is True
    opaque = solid_image((32, 24), (0, 0, 255, 255)).pngsave_buffer()
    assert inspect_image_bytes(opaque).has_transparency is False


@pytest.mark.parametrize("index", [0, 1])
def test_only_used_palette_entries_affect_transparency(index: int) -> None:
    data = _png(
        _chunk(b"PLTE", b"\0\0\xff\xff\0\0"),
        _chunk(b"tRNS", b"\0\xff"),
        _chunk(b"IDAT", zlib.compress(bytes((0, index)))),
        color_type=3,
    )
    assert inspect_image_bytes(data).has_transparency is (index == 0)


@pytest.mark.parametrize("alpha", [0, 0xFEFF, 0xFF00, 0xFFFF])
def test_16_bit_png_alpha_uses_the_high_byte(alpha: int) -> None:
    scanline = pack(">B4H", 0, 0, 0, 65535, alpha)
    data = _png(_chunk(b"IDAT", zlib.compress(scanline)), depth=16)
    result = inspect_image_bytes(data)
    assert result.status == "verified"
    assert result.has_transparency == (alpha >> 8 < 255)


@pytest.mark.parametrize("bad_chunk", [b"IDAT", b"tEXt"])
def test_crc_mismatch_invalidates_critical_and_ancillary_chunks(bad_chunk: bytes) -> None:
    text = _chunk(b"tEXt", b"Title\x00sample")
    pixels = _chunk(b"IDAT", zlib.compress(bytes(5)))
    data = bytearray(_png(text, pixels))
    assert inspect_image_bytes(bytes(data)).status == "verified"
    chunk = text if bad_chunk == b"tEXt" else pixels
    data[data.index(chunk) + len(chunk) - 1] ^= 1
    assert inspect_image_bytes(bytes(data)).issues == ["invalid_image"]


def test_valid_png_crcs_do_not_excuse_a_truncated_scanline() -> None:
    # A filter byte and three samples cannot fill an RGBA pixel.
    data = _png(_chunk(b"IDAT", zlib.compress(bytes(4))))
    assert inspect_image_bytes(data).issues == ["invalid_image"]


@pytest.mark.parametrize(("frames", "separate_default"), [(2, False), (1, True), (1, False)])
def test_apng_counts_a_separate_default_image_as_a_frame(
    frames: int, separate_default: bool
) -> None:
    def frame(sequence: int) -> bytes:
        return _chunk(b"fcTL", pack(">5I2H2B", sequence, 1, 1, 0, 0, 1, 10, 0, 0))

    chunks = [_chunk(b"acTL", pack(">II", frames, 0))]
    if not separate_default:
        chunks.append(frame(0))
    chunks.append(_chunk(b"IDAT", zlib.compress(bytes(5))))
    if frames > 1 or separate_default:
        sequence = 0 if separate_default else 1
        chunks.append(frame(sequence))
        chunks.append(_chunk(b"fdAT", pack(">I", sequence + 1) + zlib.compress(b"\0\xff\0\0\xff")))
    result = inspect_image_bytes(_png(*chunks))
    if frames == 1 and not separate_default:
        assert result.status == "verified"
        assert result.has_transparency is True
        return
    assert result.status == "invalid"
    assert result.issues == ["animated_image"]


def test_progressive_cmyk_jpeg_has_no_alpha_channel() -> None:
    image = solid_image((32, 24), (12, 34, 56, 0)).copy(interpretation="cmyk")
    result = inspect_image_bytes(image.jpegsave_buffer(interlace=True))
    assert result.status == "verified"
    assert result.has_transparency is False


def test_incomplete_jpeg_scan_is_invalid_even_with_end_marker() -> None:
    data = make_image("JPEG")
    assert data.endswith(b"\xff\xd9")
    for damaged in (data[:-2], data[:-15] + data[-2:]):
        result = inspect_image_bytes(damaged)
        assert result.status == "invalid"
        assert result.issues == ["invalid_image"]
        assert result.has_transparency is None


@pytest.mark.parametrize("data", [b"", b"not-an-image", make_image()[:45], make_image()[:-20]])
def test_invalid_or_truncated_image_is_reported_without_exception(data: bytes) -> None:
    result = inspect_image_bytes(data)
    assert result.status == "invalid"
    assert result.issues
    assert result.has_transparency is None


def test_inspection_restricts_decoders_to_png_and_jpeg() -> None:
    result = inspect_image_bytes(make_image("GIF"))
    assert result.status == "invalid"


def test_inspection_checks_pixel_bound_before_loading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ark_mcp.artifacts.image_inspection.MAX_IMAGE_PIXELS", 767)
    result = inspect_image_bytes(make_image())
    assert result.status == "invalid"
    assert result.issues == ["pixel_limit_exceeded"]


def test_inspection_checks_byte_bound() -> None:
    result = inspect_image_bytes(b"x" * (32 * 1024 * 1024 + 1))
    assert result.status == "invalid"
    assert result.issues == ["byte_limit_exceeded"]


async def test_concurrent_inspections_do_not_mutate_decoder_limits() -> None:
    def limits() -> tuple[int, int, int, int]:
        return (
            image_inspection.MAX_IMAGE_PIXELS,
            pyvips.cache_get_max(),
            pyvips.cache_get_max_mem(),
            pyvips.cache_get_max_files(),
        )

    original_limits = limits()
    results = await asyncio.gather(
        *(
            asyncio.to_thread(inspect_image_bytes, make_image(transparent=bool(index % 2)))
            for index in range(10)
        )
    )
    assert all(result.status == "verified" for result in results)
    assert [result.has_transparency for result in results] == [
        bool(index % 2) for index in range(10)
    ]
    assert limits() == original_limits

"""Bounded PNG/JPEG byte inspection without changing decoder-global policy."""

from __future__ import annotations

import struct
import zlib
from typing import NamedTuple

from ark_mcp.artifacts.store import MAX_IMAGE_ARTIFACT_BYTES
from ark_mcp.domain.models import SeedreamImageInspection

MAX_IMAGE_PIXELS = 36_000_000
_PNG = b"\x89PNG\r\n\x1a\n"


class ImageMeasurements(NamedTuple):
    output_format: str
    width: int
    height: int
    alpha_min: int
    alpha_max: int


def _png_issue(data: bytes) -> str | None:
    """The native loader can ignore ancillary CRCs, animation and a missing IEND."""
    view = memoryview(data)
    start = len(_PNG)
    while start + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", view, start)
        end = start + 8 + size
        if end + 4 > len(data):
            return "invalid_image"
        if zlib.crc32(view[start + 4 : end]) != struct.unpack_from(">I", view, end)[0]:
            return "invalid_image"
        if kind == b"acTL":
            if size != 8:
                return "invalid_image"
            if struct.unpack_from(">I", view, start + 8)[0] != 1:
                return "animated_image"
        # A separate default image adds a frame even when acTL declares just one.
        if kind == b"fdAT":
            return "animated_image"
        if kind == b"IEND":
            return None if size == 0 else "invalid_image"
        start = end + 4
    return "invalid_image"


def measure_image_bytes(data: bytes) -> ImageMeasurements | str:
    """Return decoded measurements or a safe issue code without provider data."""
    if len(data) > MAX_IMAGE_ARTIFACT_BYTES:
        return "byte_limit_exceeded"
    png = data.startswith(_PNG)
    if png:
        if issue := _png_issue(data):
            return issue
    elif not data.startswith(b"\xff\xd8\xff"):
        return "invalid_image"

    import pyvips

    try:
        # Use only the requested codecs. Header loading is lazy until pixel evaluation.
        load = pyvips.Image.pngload_buffer if png else pyvips.Image.jpegload_buffer
        image = load(data, access="sequential", fail_on="warning")
        width, height = image.width, image.height
        if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
            return "pixel_limit_exceeded"
        if png and image.hasalpha():
            # A full pass catches corruption after a transparent first pixel.
            stats = image[image.bands - 1].stats()
            shift = 8 if image.format == "ushort" else 0
            low = int(stats(0, 0)[0]) >> shift
            high = int(stats(1, 0)[0]) >> shift
        else:
            image.avg()  # Force full decode even when there is no alpha channel.
            low = high = 255
        return ImageMeasurements("png" if png else "jpeg", width, height, low, high)
    except pyvips.Error:
        return "invalid_image"


def inspect_image_bytes(data: bytes) -> SeedreamImageInspection:
    """Measure valid static image bytes; return safe issues for invalid input."""
    result = measure_image_bytes(data)
    if isinstance(result, str):
        return SeedreamImageInspection(status="invalid", issues=[result])
    return SeedreamImageInspection(
        status="verified",
        width=result.width,
        height=result.height,
        output_format=result.output_format,
        has_transparency=result.alpha_min < 255,
    )

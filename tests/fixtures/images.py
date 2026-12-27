"""In-memory Seedream fixtures with explicit RGB or RGBA samples."""

from pyvips import Image


def solid_image(size: tuple[int, int], color: tuple[int, ...]) -> Image:
    return Image.black(*size).new_from_image(color).copy(interpretation="srgb")

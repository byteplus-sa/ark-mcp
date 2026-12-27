"""Redaction for dry-run previews of provider request bodies."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ark_mcp.providers.modelark.schemas import data_uri_prefix


def redact_media_url(url: str) -> str:
    """Reduce a media reference to what is safe to echo back.

    HTTPS URLs keep only scheme and host (paths and signatures can carry
    credentials), inline ``data:`` URIs become their size, and ``asset://``
    references are returned unchanged.
    """
    if url.startswith("data:"):
        return f"<base64: {len(url)} bytes>"
    parts = urlsplit(url)
    if parts.scheme == "https":
        return f"{parts.scheme}://{parts.netloc}"
    return url


def preview_references(
    items: list[dict[str, Any]] | None, *, audio: bool = False
) -> list[dict[str, Any]] | None:
    """Redact once per batch without allocating full inline URIs for each variation."""
    if not items:
        return None
    references = []
    for item in items:
        if item.get("data"):
            size = len(data_uri_prefix(item, audio=audio)) + len(item["data"])
            url = f"<base64: {size} bytes>"
        else:
            url = redact_media_url(item["url"])
        references.append({**item, "kind": "url", "url": url, "data": None})
    return references

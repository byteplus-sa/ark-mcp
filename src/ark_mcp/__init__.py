"""Ark Seed Multimodal MCP Server.

A Python MCP server (FastMCP on uv) that exposes BytePlus multimodal
generation through a small, typed, safe tool surface:

- Seed Audio — full-scene audio generation through Seed Speech.
- Seedream — image generation and editing through ModelArk.
- Seedance — asynchronous video generation and task management through ModelArk.
- Durable artifacts — MCP resources for generated media whose provider URLs expire.
- Transports — local stdio first, with protected Streamable HTTP as a deployable option.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import truststore

# Initialize before an SDK such as botocore captures ssl.SSLContext.
truststore.inject_into_ssl()

if TYPE_CHECKING:
    from ark_mcp.server import create_server, mcp

__all__ = ["create_server", "mcp"]
__version__ = "0.8.0"


def __getattr__(name: str) -> Any:
    # Importing a model or helper must not read credentials or create a server.
    if name in __all__:
        from ark_mcp import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()).union(__all__))

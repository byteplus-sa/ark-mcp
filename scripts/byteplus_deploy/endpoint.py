"""Bind hosted verification to the intended public IP without weakening TLS."""

from __future__ import annotations

import socket
from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import TYPE_CHECKING, Any

import httpx2

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable


@dataclass(frozen=True)
class DeploymentEndpoint:
    hostname: str
    address: IPv4Address

    @property
    def url(self) -> str:
        return f"https://{self.hostname}/mcp"

    @classmethod
    def from_outputs(
        cls, outputs: dict[str, Any], configured_hostname: str | None
    ) -> DeploymentEndpoint:
        ip = outputs.get("public_ip")
        if not isinstance(ip, str):
            raise ValueError("Deployment has no recorded public IPv4 address.")
        try:
            address = IPv4Address(ip)
        except ValueError:
            raise ValueError("Deployment public IPv4 address is invalid.") from None
        hostname = configured_hostname or f"ark-mcp.{ip.replace('.', '-')}.sslip.io"
        endpoint = cls(hostname, address)
        if outputs.get("public_hostname") != hostname or outputs.get("mcp_url") != endpoint.url:
            raise ValueError("Recorded public hostname or MCP URL differs from the deployment.")
        return endpoint

    def verify_dns(self) -> None:
        """Confirm public DNS without relying on it when sending credentials."""
        try:
            addresses = {
                result[4][0]
                for result in socket.getaddrinfo(self.hostname, 443, type=socket.SOCK_STREAM)
            }
        except OSError:
            raise ValueError("Cannot resolve the recorded deployment hostname.") from None
        if addresses != {str(self.address)}:
            raise ValueError("Deployment hostname must resolve only to the verified EIP.")

    def bind(self, request: httpx2.Request) -> httpx2.Request:
        """Preserve the HTTP authority and TLS server name when pinning the socket IP."""
        if (
            request.url.scheme != "https"
            or request.url.host != self.hostname
            or request.url.port not in (None, 443)
            or request.url.userinfo
        ):
            raise ValueError("Verification request is outside the recorded deployment origin.")
        headers = httpx2.Headers(request.headers)
        headers["Host"] = self.hostname
        return httpx2.Request(
            request.method,
            request.url.copy_with(host=str(self.address)),
            headers=headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": self.hostname},
        )


class _PinnedTransport(httpx2.HTTPTransport):
    def __init__(self, endpoint: DeploymentEndpoint, context: ssl.SSLContext) -> None:
        super().__init__(verify=context, trust_env=False)
        self.endpoint = endpoint

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        response = super().handle_request(self.endpoint.bind(request))
        if response.has_redirect_location:
            response.close()
            raise ValueError("Deployment verification endpoint returned a redirect.")
        return response


class _PinnedAsyncTransport(httpx2.AsyncHTTPTransport):
    def __init__(self, endpoint: DeploymentEndpoint, context: ssl.SSLContext) -> None:
        super().__init__(verify=context, trust_env=False)
        self.endpoint = endpoint

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await super().handle_async_request(self.endpoint.bind(request))
        if response.has_redirect_location:
            await response.aclose()
            raise ValueError("Deployment verification endpoint returned a redirect.")
        return response


def probe_client(endpoint: DeploymentEndpoint, context: ssl.SSLContext) -> httpx2.Client:
    return httpx2.Client(
        transport=_PinnedTransport(endpoint, context),
        timeout=20,
        follow_redirects=False,
        trust_env=False,
    )


def stream_client_factory(
    endpoint: DeploymentEndpoint, context: ssl.SSLContext
) -> Callable[..., httpx2.AsyncClient]:
    def client(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        **_kwargs: Any,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            headers=headers,
            timeout=timeout or httpx2.Timeout(30, read=300),
            auth=auth,
            transport=_PinnedAsyncTransport(endpoint, context),
            follow_redirects=False,
            trust_env=False,
        )

    return client

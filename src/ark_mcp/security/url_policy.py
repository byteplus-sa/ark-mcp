"""URL security policy — SSRF prevention.

Allows HTTPS input URLs only. Rejects loopback, link-local, private,
multicast, and cloud metadata IPs after DNS resolution. Caps redirects and
revalidates every redirect target. ``file://`` is never allowed.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import SplitResult, urlsplit

import httpx
from pydantic import AnyUrl, TypeAdapter, UrlConstraints

from ark_mcp.observability.logger import warning as log_warning

HttpsUrl = Annotated[AnyUrl, UrlConstraints(allowed_schemes=["https"])]
_HTTPS_URL = TypeAdapter(HttpsUrl)


class UrlValidationError(ValueError):
    """Raised when a URL fails security validation.

    ``safe_message`` is a caller-visible message that never contains the
    hostname or IP that failed validation (which ``str(exc)`` does).
    """

    safe_message = "Invalid media URL."


_BLOCKED_HOSTS: frozenset[str] = frozenset(
    {
        "169.254.169.254",  # AWS / cloud metadata
        "metadata.google.internal",  # GCP metadata
        "100.100.100.200",  # Alibaba cloud metadata
        "fd00:ec2::254",  # AWS IPv6 metadata
    }
)

AddressResolver = Callable[[str, int], Sequence[str]]


@dataclass(frozen=True, slots=True)
class ValidatedUrl:
    """Normalized URL and the public addresses observed during validation."""

    url: str
    parsed: SplitResult
    hostname: str
    port: int
    addresses: tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]


def system_resolver(hostname: str, port: int) -> tuple[str, ...]:
    """Resolve a hostname with the operating-system resolver."""
    infos = socket.getaddrinfo(
        hostname,
        port,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    return tuple(dict.fromkeys(str(info[4][0]) for info in infos))


def _is_blocked_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Check if an IP address is private, loopback, link-local, or metadata."""
    blocked = (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )
    if blocked or isinstance(addr, ipaddress.IPv4Address):
        return blocked

    # IPv6 transition formats can embed an unsafe IPv4 address.
    if addr.ipv4_mapped is not None and _is_blocked_address(addr.ipv4_mapped):
        return True
    if addr.sixtofour is not None and _is_blocked_address(addr.sixtofour):
        return True
    return addr.teredo is not None and _is_blocked_address(addr.teredo[1])


def validate_url_syntax(url: str, *, allow_http: bool = False) -> tuple[SplitResult, str, int]:
    """Validate URL syntax and return the parsed URL, normalized host, and port."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("https", "http"):
        raise UrlValidationError(f"URL scheme '{parsed.scheme}' is not allowed. Use https.")
    if parsed.scheme == "http" and not allow_http:
        raise UrlValidationError("HTTP URLs are not allowed. Use HTTPS.")
    if not parsed.hostname:
        raise UrlValidationError("URL must have a hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise UrlValidationError("Credentials embedded in URLs are not allowed.")

    try:
        hostname = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except (UnicodeError, ValueError) as exc:
        raise UrlValidationError(f"URL has an invalid hostname or port: {exc}") from exc

    allowed_ports = {443} if parsed.scheme == "https" else {80}
    if parsed.port is not None and parsed.port not in allowed_ports:
        raise UrlValidationError(
            f"URL port '{parsed.port}' is not allowed for {parsed.scheme}. "
            f"Allowed ports: {sorted(allowed_ports)}."
        )

    if hostname in _BLOCKED_HOSTS:
        raise UrlValidationError(f"Host '{hostname}' is blocked (metadata endpoint).")
    return parsed, hostname, port


def is_valid_provider_url(url: str) -> bool:
    """Check provider link syntax and literal IPs without rewriting signed bytes or doing DNS."""
    if not url.isprintable() or " " in url or "\\" in url:
        return False
    try:
        validate_url_syntax(url)
        # URL clients can interpret abbreviated or hexadecimal hosts as IPv4.
        host = (_HTTPS_URL.validate_python(url).host or "").strip("[]").rstrip(".")
        suffix = host.rpartition(".")[2]
        if not host or suffix == "localhost":
            return False
        if ":" in host or suffix.isdigit():
            return not _is_blocked_address(ipaddress.ip_address(host))
    except ValueError:
        return False
    return True


def resolve_public_addresses(
    hostname: str,
    port: int,
    *,
    resolver: AddressResolver | None = None,
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    """Resolve a host and require every returned address to be public."""
    raw_addresses: Sequence[str]
    try:
        literal = ipaddress.ip_address(hostname)
        raw_addresses = (str(literal),)
    except ValueError:
        try:
            raw_addresses = tuple((resolver or system_resolver)(hostname, port))
        except (OSError, socket.gaierror) as exc:
            log_warning("url_resolution_failed", reason="dns_error")
            raise UrlValidationError(f"Failed to resolve hostname '{hostname}': {exc}") from exc

    if not raw_addresses:
        log_warning("url_resolution_failed", reason="no_addresses")
        raise UrlValidationError(f"Hostname '{hostname}' did not resolve to an address.")

    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for raw_address in raw_addresses:
        try:
            address = ipaddress.ip_address(raw_address)
        except ValueError as exc:
            raise UrlValidationError(
                f"Resolver returned invalid IP address '{raw_address}' for '{hostname}'."
            ) from exc
        if _is_blocked_address(address):
            log_warning("url_blocked", reason="private_or_reserved_ip")
            raise UrlValidationError(f"Hostname '{hostname}' resolves to blocked IP '{address}'.")
        addresses.append(address)
    return tuple(dict.fromkeys(addresses))


def validate_url(
    url: str,
    *,
    allow_http: bool = False,
    resolver: AddressResolver | None = None,
) -> ValidatedUrl:
    """Validate a user-supplied URL for SSRF safety.

    Args:
        url: The URL to validate.
        allow_http: If True, allow http:// URLs (default: HTTPS only).

    Raises:
        UrlValidationError: If the URL scheme, host, or resolved IP is unsafe.
    """
    parsed, hostname, port = validate_url_syntax(url, allow_http=allow_http)
    addresses = resolve_public_addresses(hostname, port, resolver=resolver)
    return ValidatedUrl(
        url=url,
        parsed=parsed,
        hostname=hostname,
        port=port,
        addresses=addresses,
    )


def make_safe_client(*, timeout: float, connect_timeout: float) -> httpx.AsyncClient:
    """Create an HTTP client with automatic redirects disabled.

    The caller must validate each destination. Use ``SafeDownloader`` for
    untrusted media URLs that require address pinning and redirect checks.
    """
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=connect_timeout),
        follow_redirects=False,  # We handle redirects manually for safety.
    )

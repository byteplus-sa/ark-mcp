"""ASGI request-size policy and rate limiting for Streamable HTTP."""

from __future__ import annotations

import asyncio
import math
import time
from typing import TYPE_CHECKING

from starlette.responses import PlainTextResponse

from ark_mcp.observability.logger import warning as log_warning

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestBodyTooLarge(Exception):
    pass


class RequestBodyLimitMiddleware:
    """Reject declared and streamed HTTP request bodies above a hard limit."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes
        digits = str(max_bytes).encode("ascii")
        self._max_digits = (len(digits), digits)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = None
        for name, value in scope.get("headers", []):
            if name.lower() != b"content-length":
                continue
            for field in value.split(b","):
                digits = field.strip(b" \t")
                length = digits.lstrip(b"0") or b"0"
                if not digits.isdigit() or (declared is not None and declared != length):
                    log_warning("request_body_invalid_content_length", path=scope.get("path", ""))
                    await PlainTextResponse("Invalid Content-Length", status_code=400)(
                        scope, receive, send
                    )
                    return
                declared = length

        # RFC 9110 section 8.6 permits arbitrarily long decimal numerals.
        # Compare normalized digits without converting unbounded input to int.
        if declared is not None and (len(declared), declared) > self._max_digits:
            log_warning(
                "request_body_too_large", max_bytes=self.max_bytes, path=scope.get("path", "")
            )
            await self._reject(scope, receive, send)
            return

        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise RequestBodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except RequestBodyTooLarge:
            if response_started:
                raise
            log_warning(
                "request_body_too_large_streamed",
                received=received,
                max_bytes=self.max_bytes,
                path=scope.get("path", ""),
            )
            await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        response = PlainTextResponse("Request body too large", status_code=413)
        await response(scope, receive, send)


class RateLimitMiddleware:
    """Per-client-IP token bucket rate limiter for HTTP requests."""

    _MAX_BUCKETS = 10_000

    def __init__(
        self,
        app: ASGIApp,
        *,
        rpm: int,
        burst: int | None = None,
        trust_proxy_headers: bool = False,
    ) -> None:
        self.app = app
        self.rpm = rpm
        self.capacity = burst if burst and burst > 0 else rpm
        self._rate = rpm / 60.0
        self._buckets: dict[str, tuple[float, float]] = {}
        self._next_sweep = 0.0
        self._lock = asyncio.Lock()
        self.trust_proxy_headers = trust_proxy_headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.rpm <= 0:
            await self.app(scope, receive, send)
            return

        ip = self._client_key(scope)

        retry_after = await self._consume(ip)
        if retry_after > 0:
            reset = math.ceil(retry_after)
            log_warning(
                "rate_limit_exceeded",
                client_ip=ip,
                retry_after_seconds=reset,
                capacity=self.capacity,
                path=scope.get("path", ""),
            )
            response = PlainTextResponse(
                "Rate limit exceeded",
                status_code=429,
                headers={
                    "Retry-After": str(reset),
                    "X-RateLimit-Limit": str(self.capacity),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(int(time.time()) + reset),
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

    def _client_key(self, scope: Scope) -> str:
        if self.trust_proxy_headers:
            headers = dict(scope.get("headers", []))
            forwarded = headers.get(b"x-forwarded-for")
            if isinstance(forwarded, bytes):
                first = forwarded.decode("latin-1").split(",", 1)[0].strip()
                if first:
                    return first
        client = scope.get("client")
        return str(client[0]) if client else "unknown"

    async def _consume(self, ip: str) -> float:
        """Try to consume one token. Return 0 on success, or seconds to wait."""
        async with self._lock:
            now = time.monotonic()
            # Retaining a full bucket is equivalent to recreating it. Under
            # pressure, scan at most once per token interval, never per request.
            if len(self._buckets) > self._MAX_BUCKETS and now >= self._next_sweep:
                self._evict_expired(now)
                self._next_sweep = now + 1.0 / self._rate
            tokens, last_refill = self._buckets.get(ip, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last_refill) * self._rate)
            if tokens >= 1.0:
                self._buckets[ip] = (tokens - 1.0, now)
                return 0.0
            self._buckets[ip] = (tokens, now)
            return (1.0 - tokens) / self._rate

    def _evict_expired(self, now: float) -> None:
        """Remove buckets whose tokens have fully refilled (no active throttle)."""
        expired = [
            ip
            for ip, (tokens, last_refill) in self._buckets.items()
            if tokens + (now - last_refill) * self._rate >= self.capacity
        ]
        for ip in expired:
            del self._buckets[ip]

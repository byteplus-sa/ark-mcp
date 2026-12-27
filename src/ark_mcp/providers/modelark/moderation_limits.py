"""Runtime-owned quota guard for specs/SPEC_MODELARK_MODERATION_CONTRACT.md."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


class ModerationQueryLimiter:
    """Admit at most ten requests per rolling minute without quota waits."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = asyncio.Lock()
        self._expiries: deque[float] = deque()

    async def try_reserve(self) -> float:
        """Return zero on admission, otherwise seconds until quota is available."""
        async with self._lock:
            now = self._clock()
            # Compare and compute delays from the same deadline. Subtracting
            # 60 from now can round down and return zero without a reservation.
            while self._expiries and self._expiries[0] <= now:
                self._expiries.popleft()
            if len(self._expiries) >= 10:
                return self._expiries[0] - now
            self._expiries.append(now + 60.0)
            return 0.0

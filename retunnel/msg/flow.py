"""Per-stream credit flow control (protocol v3, issuedb #124)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

INITIAL_WINDOW = 256 * 1024
MAX_WINDOW = 16 * 1024 * 1024
GROWTH = 4
WINDOW_SLACK = 1024 * 1024
GROW_WITHIN = 0.5
FRAME_OVERHEAD = 64


class StreamClosedError(Exception):
    pass


def frame_cost(data: bytes) -> int:
    return len(data) + FRAME_OVERHEAD


class SendCredit:
    """Bytes this side may still send on one stream."""

    def __init__(self, initial: int = INITIAL_WINDOW) -> None:
        self._credit = initial
        self._closed = False
        self._changed = asyncio.Event()

    @property
    def available(self) -> int:
        return self._credit

    async def take(self, n: int, timeout: float | None = None) -> None:
        """Spend `n`, waiting while the credit is used up."""
        while self._credit <= 0 and not self._closed:
            self._changed.clear()
            try:
                async with asyncio.timeout(timeout):
                    await self._changed.wait()
            except TimeoutError:
                raise StreamClosedError("peer stopped reading") from None
        if self._closed:
            raise StreamClosedError("stream closed")
        self._credit -= n

    def add(self, n: int) -> None:
        if n > 0:
            self._credit += n
            self._changed.set()

    def close(self) -> None:
        self._closed = True
        self._changed.set()


class ReceiveWindow:
    """Decides how much credit to grant as received data is consumed."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.window = INITIAL_WINDOW
        self._clock = clock
        self._outstanding = 0
        self._ungranted = 0
        self._epoch_bytes = 0
        self._epoch_start = clock()

    def received(self, n: int) -> bool:
        """Account for `n` arriving; False when the peer ignores the window."""
        self._outstanding += n
        return self._outstanding <= self.window + WINDOW_SLACK

    def consumed(self, n: int, may_grow: bool = True) -> int:
        """Account for `n` consumed; returns the credit to grant now."""
        self._outstanding -= n
        self._ungranted += n
        if self._ungranted < self.window // 2:
            return 0
        grant, self._ungranted = self._ungranted, 0
        self._epoch_bytes += grant
        if self._epoch_bytes >= self.window:
            now = self._clock()
            quick = now - self._epoch_start < GROW_WITHIN
            if quick and may_grow and self.window < MAX_WINDOW:
                larger = min(MAX_WINDOW, self.window * GROWTH)
                grant += larger - self.window
                self.window = larger
            self._epoch_bytes = 0
            self._epoch_start = now
        return grant


__all__ = [
    "FRAME_OVERHEAD",
    "INITIAL_WINDOW",
    "MAX_WINDOW",
    "ReceiveWindow",
    "SendCredit",
    "StreamClosedError",
    "frame_cost",
]

"""Inbound memory limits of one control connection and of the process."""

from __future__ import annotations

import asyncio
import logging
import time

from .stream import MAX_MESSAGE_BYTES, Stream

logger = logging.getLogger(__name__)

# Global (per-connection) backpressure thresholds. The read loop pauses at the
# high-water mark and resumes once buffered bytes fall to the low-water mark;
# the hysteresis avoids thrashing on every chunk.
GLOBAL_INBOUND_HIGH_WATER = 2 * MAX_MESSAGE_BYTES
INBOUND_HYSTERESIS = 1024 * 1024
# A v3 peer is held per stream, so the connection limit is only a backstop.
FLOW_INBOUND_HIGH_WATER = 64 * 1024 * 1024
# Across every connection of this process; a connection holding more than its
# share stops being read while the process is over the limit (issuedb #124).
PROCESS_INBOUND_LIMIT = 256 * 1024 * 1024
PROCESS_FAIR_SHARE = 1024 * 1024
STALLED_MIN_BYTES = 64 * 1024
STALLED_AFTER = 5.0


class InboundBudget:
    process_buffered = 0

    def __init__(self) -> None:
        self.peer_version = 1
        self._streams: dict[int, Stream] = {}
        self._buffered_bytes = 0
        self._capacity = asyncio.Event()
        self._capacity.set()

    async def send_reset(self, stream_id: int, reason: str = "") -> None:
        raise NotImplementedError

    @property
    def flow_control(self) -> bool:
        return self.peer_version >= 3

    @property
    def high_water(self) -> int:
        if self.flow_control:
            return FLOW_INBOUND_HIGH_WATER
        return GLOBAL_INBOUND_HIGH_WATER

    @property
    def low_water(self) -> int:
        return self.high_water - INBOUND_HYSTERESIS

    @property
    def buffered_bytes(self) -> int:
        """Total inbound bytes buffered across all streams on this connection."""
        return self._buffered_bytes

    @property
    def has_capacity(self) -> bool:
        """False while buffered data is above the high-water mark."""
        return self._capacity.is_set() and not self._over_process_limit()

    def _over_process_limit(self) -> bool:
        return (
            InboundBudget.process_buffered > PROCESS_INBOUND_LIMIT
            and self._buffered_bytes > PROCESS_FAIR_SHARE
        )

    def _account_reserve(self, n: int) -> None:
        self._buffered_bytes += n
        InboundBudget.process_buffered += n
        if self._buffered_bytes >= self.high_water:
            self._capacity.clear()

    def _account_release(self, n: int) -> None:
        n = min(n, self._buffered_bytes)
        self._buffered_bytes -= n
        InboundBudget.process_buffered -= n
        if self._buffered_bytes <= self.low_water:
            self._capacity.set()

    async def wait_for_capacity(self, timeout: float | None = None) -> bool:
        """Block while buffered data is above the high-water mark.

        The transport read loop awaits this before reading the next frame. Not
        reading stops draining the socket, so TCP flow control pushes back on
        the peer and it stops sending -- which is what real backpressure is.
        Returns False if the timeout expired while still over budget.
        """
        if self._capacity.is_set():
            return True
        try:
            if timeout is None:
                await self._capacity.wait()
            else:
                await asyncio.wait_for(self._capacity.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def stalled_streams(self, now: float | None = None) -> list[int]:
        """Streams holding data that nobody has read for STALLED_AFTER."""
        at = time.monotonic() if now is None else now
        return [
            sid
            for sid, s in self._streams.items()
            if s.unread
            and s.buffered_bytes >= STALLED_MIN_BYTES
            and at - s.last_read >= STALLED_AFTER
        ]

    def largest_unfinished(self) -> list[int]:
        """The stream with the most data in one unfinished message."""
        held = [
            (s.buffered_bytes, sid)
            for sid, s in self._streams.items()
            if s.buffered_bytes and not s.unread
        ]
        return [max(held)[1]] if held else []

    async def relieve(self, limit: float = 15.0, step: float = 1.0) -> bool:
        """Wait for capacity, resetting stalled streams (issuedb #124)."""
        waited = 0.0
        while waited < limit:
            if not self._capacity.is_set():
                await self.wait_for_capacity(timeout=step)
            elif self._over_process_limit():
                await asyncio.sleep(step)
            if self.has_capacity:
                return True
            waited += step
            victims = self.stalled_streams()
            reason = "caller stopped reading"
            if not victims and waited >= STALLED_AFTER:
                victims = self.largest_unfinished()
                reason = "too much unfinished message data"
            for sid in victims:
                logger.warning("Resetting stream %d: %s", sid, reason)
                self._streams[sid].discard()
                await self.send_reset(sid, reason=reason)
        return self.has_capacity


__all__ = ["GLOBAL_INBOUND_HIGH_WATER", "InboundBudget"]

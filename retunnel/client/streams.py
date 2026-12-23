"""Per-stream plumbing shared by the HTTP, WebSocket and TCP handlers.

A StreamState holds the frames the server sent for one stream; `next_message`
reassembles v2 `fin` framing so a handler always sees whole messages.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
from collections.abc import Awaitable, Callable
from typing import Union

from typing_extensions import TypeAlias

from retunnel.msg.flow import ReceiveWindow, SendCredit, frame_cost
from retunnel.msg.messages import (
    MAX_CHUNK_SIZE,
    StreamClose,
    StreamData,
    StreamOpen,
    StreamReset,
    StreamWindow,
    header_pairs,
    serialize,
)

# Per-stream inbound queue cap for server->client frames. A local consumer that
# is slower than the server must not let memory grow without bound.
MAX_STREAM_QUEUE = 256

InboundMsg: TypeAlias = Union[StreamData, StreamClose, StreamReset]
# A reassembled item: ("data", payload, ws_type) or ("close", code, reason).
Message: TypeAlias = "tuple[str, bytes | int | None, str | None]"
SendRaw: TypeAlias = "Callable[[bytes], Awaitable[None]]"


class StreamState:
    def __init__(self, stream_id: int, grant: SendRaw | None = None) -> None:
        """`grant` sends raw frames; giving it turns on v3 credit, which
        bounds the queue in place of MAX_STREAM_QUEUE."""
        self.stream_id = stream_id
        self._grant = grant
        self.credit = SendCredit() if grant is not None else None
        self._window = ReceiveWindow() if grant is not None else None
        self.queue: asyncio.Queue[InboundMsg] = asyncio.Queue(
            maxsize=MAX_STREAM_QUEUE if grant is None else 0
        )
        self.task: asyncio.Task[None] | None = None
        self._partial: list[bytes] = []
        self._partial_type: str | None = None

    def add_credit(self, n: int) -> None:
        if self.credit is not None:
            self.credit.add(n)

    def close_credit(self) -> None:
        if self.credit is not None:
            self.credit.close()

    async def next_frame(self) -> InboundMsg:
        msg = await self.queue.get()
        if (
            self._grant is not None
            and self._window is not None
            and isinstance(msg, StreamData)
        ):
            credit = self._window.consumed(frame_cost(msg.data))
            if credit:
                await self._grant(
                    serialize(StreamWindow(self.stream_id, credit))
                )
        return msg

    async def next_message(self) -> Message:
        """Next whole message: ("data", bytes, ws_type) or ("close", code,
        reason). v2 frames are accumulated until fin=True; a v1 frame (fin is
        None) is a whole message by itself."""
        while True:
            msg = await self.next_frame()
            if isinstance(msg, StreamClose):
                return ("close", msg.code, msg.reason)
            if isinstance(msg, StreamReset):
                return ("close", 1011, msg.reason or "reset by server")
            if msg.fin is None and not self._partial:
                return ("data", msg.data, msg.ws_type)
            self._partial.append(msg.data)
            if self._partial_type is None:
                self._partial_type = msg.ws_type
            if msg.fin is None or msg.fin:
                whole = b"".join(self._partial)
                whole_type = self._partial_type
                self._partial = []
                self._partial_type = None
                return ("data", whole, whole_type)


class Sender:
    """Outbound side of one stream: frames the payload for the negotiated
    protocol version and writes to the control socket."""

    def __init__(
        self,
        send_raw: SendRaw,
        stream_id: int,
        v2: bool,
        credit: SendCredit | None = None,
    ) -> None:
        self._send_raw = send_raw
        self._credit = credit
        self.stream_id = stream_id
        self.v2 = v2

    async def _data(self, frame: StreamData) -> None:
        if self._credit is not None:
            await self._credit.take(frame_cost(frame.data))
        await self._send_raw(serialize(frame))

    async def message(self, data: bytes, ws_type: str | None = None) -> None:
        """One whole message, split into MAX_CHUNK_SIZE frames. With a v2
        peer the frames carry `fin` so the server reassembles; with a v1 peer
        a large message is sent as one frame (the server's limit is 16 MiB)
        because splitting would break its boundaries."""
        if not self.v2:
            await self._send_raw(
                serialize(StreamData(self.stream_id, data, ws_type))
            )
            return
        chunks = [
            data[i : i + MAX_CHUNK_SIZE]
            for i in range(0, len(data), MAX_CHUNK_SIZE)
        ] or [b""]
        last = len(chunks) - 1
        for i, chunk in enumerate(chunks):
            await self._data(
                StreamData(self.stream_id, chunk, ws_type, fin=(i == last))
            )

    async def chunk(self, data: bytes) -> None:
        """One body chunk of a byte stream (HTTP response body)."""
        for i in range(0, len(data), MAX_CHUNK_SIZE):
            await self._data(
                StreamData(self.stream_id, data[i : i + MAX_CHUNK_SIZE])
            )

    async def close(
        self, code: int | None = None, reason: str | None = None
    ) -> None:
        await self._send_raw(
            serialize(StreamClose(self.stream_id, code=code, reason=reason))
        )

    async def reset(self, reason: str) -> None:
        await self._send_raw(
            serialize(StreamReset(self.stream_id, reason=reason[:200]))
        )


def open_headers(msg: StreamOpen) -> list[tuple[str, str]]:
    """Request headers from a StreamOpen in either wire form, minus the verb
    a v1 server smuggles in as a header."""
    return [
        (k, v)
        for k, v in header_pairs(msg.headers)
        if k.lower() not in ("method", ":method")
    ]


def open_method(msg: StreamOpen) -> str:
    if msg.method:
        return msg.method
    for k, v in header_pairs(msg.headers):
        if k.lower() in ("method", ":method"):
            return v
    return "GET"


def basic_auth_ok(headers: list[tuple[str, str]], expected: str) -> bool:
    """`expected` is "user:pass" from -a/--auth or RETUNNEL_BASIC_AUTH.

    The scheme name is case-insensitive (RFC 7617 section 2, RFC 9110 section
    11.1) and the credentials are compared in constant time.
    """
    want = expected.encode("utf-8")
    ok = False
    for k, v in headers:
        if k.lower() != "authorization":
            continue
        scheme, _, token = v.strip().partition(" ")
        if scheme.lower() != "basic":
            continue
        try:
            got = base64.b64decode(token.strip(), validate=True)
        except (binascii.Error, ValueError):
            continue
        if hmac.compare_digest(got, want):
            ok = True
    return ok

"""The close frame the local app receives, read from the socket (#129)."""

from __future__ import annotations

import asyncio
import base64
import hashlib

import pytest

from retunnel.client.ws_stream import _close_local
from retunnel.local_proxy import LocalProxy

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def _close_frame(code: int | None, reason: str | None) -> bytes:
    got: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    async def app(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        head = await r.readuntil(b"\r\n\r\n")
        key = head.lower().index(b"sec-websocket-key:") + 18
        digest = hashlib.sha1(head[key:].split(b"\r\n")[0].strip() + GUID)
        w.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: "
            + base64.b64encode(digest.digest())
            + b"\r\n\r\n"
        )
        first, size = await r.readexactly(2)
        assert first == 0x88
        mask = await r.readexactly(4)
        body = await r.readexactly(size & 0x7F)
        got.set_result(bytes(b ^ mask[i % 4] for i, b in enumerate(body)))
        w.write(b"\x88\x00")
        w.close()

    server = await asyncio.start_server(app, "127.0.0.1", 0)
    local = LocalProxy(server.sockets[0].getsockname()[1])
    try:
        await _close_local((await local.open_ws("/", [], []))[0], code, reason)
        return await asyncio.wait_for(got, 5)
    finally:
        await local.close()
        server.close()


@pytest.mark.parametrize(
    ("code", "sent"),
    [(None, 1000), (1005, 1000), (1006, 1001), (1001, 1001), (4321, 4321)],
)
@pytest.mark.asyncio
async def test_the_app_gets_a_code_it_may_receive(
    code: int | None, sent: int
) -> None:
    assert await _close_frame(code, None) == sent.to_bytes(2, "big")


@pytest.mark.asyncio
async def test_a_long_reason_is_cut() -> None:
    assert await _close_frame(1000, "a" * 500) == b"\x03\xe8" + b"a" * 123

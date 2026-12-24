"""Header values keep their bytes on the way to and from the local app (#130)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiohttp
import pytest

from retunnel.client.ws_stream import _refusal_headers
from retunnel.local_proxy import LocalProxy, for_aiohttp

UTF8 = "größe-日本.pdf".encode()
LATIN1 = "größe.pdf".encode("latin-1")
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class App:
    """An HTTP server that is written by hand, so that no library touches the
    bytes."""

    def __init__(self) -> None:
        self.requests: list[bytes] = []
        self.answer = b""

    async def serve(
        self, r: asyncio.StreamReader, w: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                head = await r.readuntil(b"\r\n\r\n")
                self.requests.append(head)
                key = head.partition(b"Sec-WebSocket-Key: ")[2].split(b"\r")[0]
                accept = base64.b64encode(hashlib.sha1(key + GUID).digest())
                w.write(self.answer.replace(b"ACCEPT", accept))
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            w.close()


@asynccontextmanager
async def _app(answer: bytes) -> AsyncIterator[tuple[App, LocalProxy]]:
    app = App()
    app.answer = answer
    server = await asyncio.start_server(app.serve, "127.0.0.1", 0)
    proxy = LocalProxy(server.sockets[0].getsockname()[1])
    try:
        yield app, proxy
    finally:
        await proxy.close()
        server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [UTF8, LATIN1, b"\x80\xff"])
async def test_an_answer_keeps_its_bytes(value: bytes) -> None:
    answer = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX-Name: %s\r\n\r\n"
    async with _app(answer % value) as (_, proxy):
        resp = await proxy.open_http("GET", "/", [], b"")
        got = dict(resp.header_pairs)["X-Name"]
        await resp.close()
    assert got.encode("latin-1") == value


@pytest.mark.asyncio
async def test_a_request_keeps_utf8_bytes() -> None:
    async with _app(b"HTTP/1.1 204 No Content\r\n\r\n") as (app, proxy):
        for value in (UTF8, LATIN1):
            headers = [("X-Name", value.decode("latin-1"))]
            await (await proxy.open_http("GET", "/", headers, b"")).close()
    assert b"X-Name: " + UTF8 in app.requests[0]
    assert "X-Name: größe.pdf".encode() in app.requests[1]


def test_text_for_aiohttp() -> None:
    assert for_aiohttp("plain") == "plain"
    assert for_aiohttp(UTF8.decode("latin-1")).encode() == UTF8
    assert for_aiohttp("日本") == "日本"


@pytest.mark.asyncio
async def test_the_app_sets_a_cookie_and_the_next_request_has_none() -> None:
    answer = b"HTTP/1.1 204 No Content\r\nSet-Cookie: sid=1; Path=/\r\n\r\n"
    async with _app(answer) as (app, proxy):
        for _ in range(2):
            await (await proxy.open_http("GET", "/", [], b"")).close()
    assert len(app.requests) == 2
    assert b"ookie" not in app.requests[1]


@pytest.mark.asyncio
async def test_an_upgrade_returns_the_headers_of_the_app() -> None:
    answer = (
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
        b"Connection: Upgrade\r\nSec-WebSocket-Accept: ACCEPT\r\n"
        b"Set-Cookie: a=1\r\nSet-Cookie: b=2\r\nX-Name: %s\r\n\r\n" % LATIN1
    )
    async with _app(answer) as (_, proxy):
        ws, headers = await proxy.open_ws("/", [], [])
        ws._response.close()
    assert [v for k, v in headers if k == "Set-Cookie"] == ["a=1", "b=2"]
    assert dict(headers)["X-Name"].encode("latin-1") == LATIN1


@pytest.mark.asyncio
async def test_parallel_upgrades_do_not_mix_their_headers() -> None:
    async def one(n: int) -> list[str]:
        answer = (
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: ACCEPT\r\n"
            b"X-N: %d\r\n\r\n" % n
        )
        async with _app(answer) as (_, proxy):
            ws, headers = await proxy.open_ws("/", [], [])
            ws._response.close()
            return [v for k, v in headers if k == "X-N"]

    got = await asyncio.gather(*(one(n) for n in range(20)))
    assert got == [[str(n)] for n in range(20)]


@pytest.mark.asyncio
async def test_a_refused_upgrade_keeps_its_bytes() -> None:
    answer = b"HTTP/1.1 401 No\r\nContent-Length: 0\r\nX-Name: %s\r\n\r\n"
    for value in (UTF8, LATIN1):
        async with _app(answer % value) as (_, proxy):
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await proxy.open_ws("/", [], [])
        got = {pair[0]: pair[1] for pair in _refusal_headers(e.value)}
        assert got["X-Name"].encode("latin-1") == value

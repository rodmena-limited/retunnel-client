"""The first attempt after a working connection comes quickly (#130)."""

from __future__ import annotations

import asyncio

import pytest

from retunnel.client.refusals import FIRST_RETRY, SETTLED_AFTER, schedule
from retunnel.local_proxy import LOCAL_KEEPALIVE, LocalProxy


@pytest.mark.parametrize("unit_random", [0.0, 0.5, 0.999])
def test_a_settled_connection_is_replaced_within_half_a_second(
    unit_random: float,
) -> None:
    wait, delay = schedule(1.0, None, unit_random, 0.0, SETTLED_AFTER)
    assert 0.0 <= wait < FIRST_RETRY
    assert delay == 1.0


@pytest.mark.parametrize("was_up_for", [0.0, SETTLED_AFTER - 0.1])
def test_other_attempts_back_off(was_up_for: float) -> None:
    wait, delay = schedule(1.0, None, 0.5, 0.0, was_up_for)
    assert (wait, delay) == (1.0, 2.0)


class CountingApp:
    def __init__(self) -> None:
        self.connections = 0
        self.port = 0

    async def handle(
        self, r: asyncio.StreamReader, w: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        try:
            while True:
                await r.readuntil(b"\r\n\r\n")
                w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        except asyncio.IncompleteReadError:
            w.close()

    async def start(self) -> asyncio.Server:
        server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        return server


@pytest.mark.asyncio
async def test_an_idle_connection_to_the_app_is_not_reused() -> None:
    app = CountingApp()
    server = await app.start()
    local = LocalProxy(app.port)

    async def post() -> None:
        resp = await local.open_http("POST", "/", [], b"")
        assert [c async for c in resp.iter_chunks()] == []
        await resp.close()

    try:
        await post()
        await post()
        assert app.connections == 1
        await asyncio.sleep(LOCAL_KEEPALIVE + 0.1)
        await post()
        assert app.connections == 2
    finally:
        await local.close()
        server.close()

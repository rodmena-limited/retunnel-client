from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from retunnel.client.client import ReTunnelClient, TunnelConfig
from retunnel.client.refusals import SUPERSEDED_CLOSE_CODE

from .fake_server import Conn, FakeServer, hold_open


def _cfg() -> TunnelConfig:
    return TunnelConfig(
        **cast(dict[str, Any], {"protocol": "http", "local_port": 1})
    )


async def _closes_with(code: int) -> Any:
    async def first(conn: Conn) -> None:
        await conn.expect_auth()
        await conn.expect_create()
        await asyncio.sleep(0.1)
        await conn.ws.close(code=code, reason="superseded by a new session")

    async def second(conn: Conn) -> None:
        await conn.expect_auth()
        await conn.expect_create()
        await hold_open(conn)

    return first, second


@pytest.mark.asyncio
async def test_4409_stops_with_exit_69_without_reconnecting() -> None:
    first, second = await _closes_with(SUPERSEDED_CLOSE_CODE)
    async with FakeServer() as srv:
        srv.on_connection(first, second)
        client = ReTunnelClient(srv.url, "tok")
        try:
            await asyncio.wait_for(client.request_tunnel(_cfg()), 5)
            code = await asyncio.wait_for(client.wait_closed(), 5)
            assert code == 69
            await asyncio.sleep(1.5)
            assert len(srv.connections) == 1
            failed = client._failed
            assert failed is not None and failed.code == "SUPERSEDED"
            assert "https://fake-sub.example.test" in str(failed)
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_1000_still_reconnects() -> None:
    first, second = await _closes_with(1000)
    async with FakeServer() as srv:
        srv.on_connection(first, second)
        client = ReTunnelClient(srv.url, "tok")
        try:
            await asyncio.wait_for(client.request_tunnel(_cfg()), 5)
            for _ in range(100):
                if len(srv.connections) == 2 and client.is_connected:
                    break
                await asyncio.sleep(0.05)
            assert len(srv.connections) == 2
            assert client.is_connected
            assert client._failed is None
        finally:
            await client.close()

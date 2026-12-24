from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web

from retunnel import ReTunnelClient, TunnelConfig
from retunnel.client import config_manager as cm
from retunnel.core.conf_store import ConfigUnreadable

from .fake_server import Conn, FakeServer, hold_open


@pytest.fixture
def conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "retunnel.conf"
    monkeypatch.setattr(cm, "config_manager", cm.ConfigManager(path))
    return path


@pytest_asyncio.fixture
async def registrar() -> AsyncIterator[tuple[str, list[Any]]]:
    seen: list[Any] = []

    async def register(request: web.Request) -> web.Response:
        seen.append(await request.json())
        return web.json_response({"auth_token": "fresh"})

    app = web.Application()
    app.router.add_post("/api/v1/auth/register", register)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    yield f"ws://127.0.0.1:{port}", seen
    await runner.cleanup()


@pytest.mark.asyncio
async def test_a_saved_account_is_used_and_kept(
    conf: Path, registrar: tuple[str, list[Any]]
) -> None:
    conf.write_text(json.dumps({"auth_token": "saved", "api_key": "k"}))
    before = conf.read_bytes()
    client = ReTunnelClient(registrar[0])
    await client.connect()
    assert client.auth_token == "saved"
    assert registrar[1] == []
    assert conf.read_bytes() == before


@pytest.mark.asyncio
async def test_the_first_run_registers_and_saves(
    conf: Path, registrar: tuple[str, list[Any]]
) -> None:
    client = ReTunnelClient(registrar[0])
    await client.connect()
    assert client.auth_token == "fresh"
    assert len(registrar[1]) == 1
    assert json.loads(conf.read_text())["auth_token"] == "fresh"


@pytest.mark.asyncio
async def test_a_given_token_is_not_replaced_or_saved(
    conf: Path, registrar: tuple[str, list[Any]]
) -> None:
    client = ReTunnelClient(registrar[0], "given")
    await client.connect()
    assert client.auth_token == "given"
    assert registrar[1] == []
    assert not conf.exists()


@pytest.mark.asyncio
async def test_an_unreadable_file_stops_and_is_kept(
    conf: Path, registrar: tuple[str, list[Any]]
) -> None:
    conf.write_text("{broken")
    with pytest.raises(ConfigUnreadable):
        await ReTunnelClient(registrar[0]).connect()
    assert registrar[1] == []
    assert conf.read_text() == "{broken"


@pytest.mark.asyncio
async def test_the_client_is_a_context_manager(conf: Path) -> None:
    async def script(conn: Conn) -> None:
        await conn.expect_auth()
        await conn.expect_create()
        await hold_open(conn)

    async with FakeServer() as srv:
        srv.on_connection(script)
        async with ReTunnelClient(srv.url, "tok") as client:
            tunnel = await client.request_tunnel(TunnelConfig("http", 1))
            assert tunnel.url.startswith("https://")
            assert client.is_connected
        assert not client.is_connected


def test_the_default_server_is_the_hosted_service() -> None:
    assert ReTunnelClient().server_addr == (
        "wss://retunnel.net/api/v1/ws/tunnel"
    )

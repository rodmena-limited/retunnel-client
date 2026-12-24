"""Client side of issuedb #124."""

from __future__ import annotations

import asyncio
import re
import ssl
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from click.testing import CliRunner

from retunnel.client import hostname_cli, refusals, ws_stream
from retunnel.client.client import ReTunnelClient, TunnelConfig
from retunnel.client.streams import MAX_STREAM_QUEUE, Sender, StreamState
from retunnel.local_proxy import LocalProxy
from retunnel.msg.flow import INITIAL_WINDOW, StreamClosedError
from retunnel.msg.messages import (
    MAX_CHUNK_SIZE,
    Heartbeat,
    HeartbeatAck,
    StreamClose,
    StreamData,
    StreamOpen,
    StreamReset,
    StreamWindow,
    TunnelCreated,
    deserialize,
)

from .fake_server import Conn, FakeServer, hold_open


class _Rcvd:
    def __init__(self, code: int) -> None:
        self.code = code


class _Closed(Exception):
    def __init__(self, code: int) -> None:
        self.rcvd = _Rcvd(code)


@pytest.mark.asyncio
async def test_requests_during_the_handshake_are_served_after_it() -> None:
    async def script(conn: Conn) -> None:
        await conn.expect_auth()
        for i in range(2):
            create: Any = await conn.recv()
            while isinstance(create, HeartbeatAck):
                create = await conn.recv()
            await conn.send(
                StreamOpen(i, create.subdomain, "http", "/", [], method="GET")
            )
            await conn.send(Heartbeat())
            await conn.send(
                TunnelCreated(
                    url=f"https://{create.subdomain}.example.test",
                    subdomain=create.subdomain,
                )
            )
        await hold_open(conn)

    async with FakeServer() as srv:
        srv.on_connection(script)
        client = ReTunnelClient(srv.url, "tok")
        for name in ("one", "two"):
            client.add_tunnel(TunnelConfig("http", 1, subdomain=name))
        try:
            tunnels = await asyncio.wait_for(client.start(), 5)
            assert [t.subdomain for t in tunnels] == ["one", "two"]
            for _ in range(100):
                answers = [
                    m for m in srv.all_received if isinstance(m, StreamReset)
                ]
                if len(answers) == 2:
                    break
                await asyncio.sleep(0.02)
            assert {m.stream_id for m in answers} == {0, 1}
            assert any(isinstance(m, HeartbeatAck) for m in srv.all_received)
            assert len(srv.connections) == 1
        finally:
            await client.close()


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionRefusedError(),
        ConnectionResetError(),
        TimeoutError(),
        TimeoutError(),
        _Closed(1012),
    ],
)
@pytest.mark.parametrize("r", [0.0, 0.5, 0.999])
def test_a_restarting_server_is_retried_within_five_seconds(
    exc: BaseException, r: float
) -> None:
    delay = 1.0
    for _ in range(20):
        wait, delay = refusals.schedule(delay, exc, r, down_for=599)
        assert wait <= 5.0


def test_a_long_outage_falls_back_to_the_long_wait() -> None:
    delay, waits = 1.0, []
    for _ in range(10):
        wait, delay = refusals.schedule(
            delay, ConnectionRefusedError(), 0.999, down_for=601
        )
        waits.append(wait)
    assert max(waits) == refusals.MAX_BACKOFF


@pytest.mark.parametrize(
    "exc", [ssl.SSLCertVerificationError(), _Closed(1008), ValueError(), None]
)
def test_other_failures_are_not_retried_fast(
    exc: BaseException | None,
) -> None:
    assert refusals.schedule(60.0, exc, 0.999, 0)[0] == refusals.MAX_BACKOFF


def _flow() -> tuple[StreamState, Sender, list[Any]]:
    sent: list[Any] = []

    async def raw(data: bytes) -> None:
        sent.append(deserialize(data))

    state = StreamState(7, raw)
    return state, Sender(raw, 7, True, state.credit), sent


@pytest.mark.asyncio
async def test_a_response_waits_for_credit_and_resumes() -> None:
    state, sender, sent = _flow()
    job = asyncio.ensure_future(sender.chunk(b"x" * MAX_CHUNK_SIZE * 20))
    await asyncio.sleep(0.02)
    assert not job.done() and len(sent) < 20
    state.add_credit(20 * MAX_CHUNK_SIZE)
    await asyncio.wait_for(job, 1)
    assert len(sent) == 20


@pytest.mark.asyncio
async def test_a_waiting_response_ends_when_the_server_closes() -> None:
    state, sender, _ = _flow()
    job = asyncio.ensure_future(sender.chunk(b"x" * MAX_CHUNK_SIZE * 20))
    await asyncio.sleep(0.02)
    state.close_credit()
    with pytest.raises(StreamClosedError):
        await asyncio.wait_for(job, 1)


@pytest.mark.asyncio
async def test_a_burst_of_small_messages_fits_and_grants_credit() -> None:
    state, _, sent = _flow()
    count = MAX_STREAM_QUEUE * 8
    for _ in range(count):
        state.queue.put_nowait(StreamData(7, b"x" * 200, "text", fin=True))
    state.queue.put_nowait(StreamClose(7))
    got = 0
    while (await state.next_message())[0] == "data":
        got += 1
    assert got == count
    granted = sum(m.credit for m in sent if isinstance(m, StreamWindow))
    assert granted > INITIAL_WINDOW


@pytest.mark.asyncio
async def test_an_older_server_gets_no_stream_window() -> None:
    state = StreamState(1)
    assert state.credit is None
    assert state.queue.maxsize == MAX_STREAM_QUEUE


@pytest.mark.parametrize(
    ("automatic", "expected"),
    [
        (True, "requested automatically"),
        (None, "requested automatically"),
        (False, "operator step"),
    ],
)
def test_verify_says_how_the_certificate_is_issued(
    monkeypatch: pytest.MonkeyPatch, automatic: bool | None, expected: str
) -> None:
    body = {"verified": True, "certificate_state": "not_requested"}
    if automatic is not None:
        body["certificate_automatic"] = automatic

    async def call(*_args: Any, **_kw: Any) -> tuple[int, dict[str, Any]]:
        return 200, dict(body)

    monkeypatch.setattr(hostname_cli, "_call", call)
    result = CliRunner().invoke(
        hostname_cli.hostname, ["verify", "app.example.com"]
    )
    assert result.exit_code == 0, result.output
    assert expected in result.output


def test_dependency_floors_exclude_known_advisories() -> None:
    text = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    assert '"aiohttp>=3.14.4,<4",' in text
    assert '"msgpack>=1.2.3,<2",' in text
    assert "python_version" not in text.partition("[tool.")[0]


@pytest.mark.asyncio
async def test_the_control_connection_offers_no_compression() -> None:
    offered: list[Any] = []
    agents: list[str] = []

    async def script(conn: Conn) -> None:
        request = conn.ws.request
        assert request is not None
        offered.append(request.headers.get("Sec-WebSocket-Extensions"))
        agents.append(request.headers.get("User-Agent", ""))
        await conn.expect_auth()
        await conn.expect_create()
        await hold_open(conn)

    async with FakeServer() as srv:
        srv.on_connection(script)
        client = ReTunnelClient(srv.url, "tok")
        try:
            await asyncio.wait_for(
                client.request_tunnel(TunnelConfig("http", 1)), 5
            )
        finally:
            await client.close()
    assert offered == [None]
    assert re.fullmatch(r"retunnel/\d+\.\d+\.\d+ Python/3\.\d+\..+", agents[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [StreamClose(7), StreamReset(7)])
async def test_a_server_close_releases_a_waiting_response(end: Any) -> None:
    state, sender, _ = _flow()
    client = ReTunnelClient("ws://127.0.0.1:1", "tok")
    client._streams[7] = state
    job = asyncio.ensure_future(sender.chunk(b"x" * MAX_CHUNK_SIZE * 20))
    await asyncio.sleep(0.02)
    client._on_stream(end)
    with pytest.raises(StreamClosedError):
        await asyncio.wait_for(job, 1)


@pytest.mark.asyncio
async def test_a_long_header_field_is_relayed() -> None:
    async def handler(_request: web.Request) -> web.Response:
        return web.Response(text="ok", headers={"X-Big": "a" * 32000})

    app = web.Application()
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    local = LocalProxy(port)
    try:
        resp = await local.open_http("GET", "/", [("Host", "x")], b"")
        assert dict(resp.header_pairs)["X-Big"] == "a" * 32000
        await resp.close()
    finally:
        await local.close()
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [1000, 1006, None])
async def test_an_app_that_only_pushes_is_let_go(
    monkeypatch: pytest.MonkeyPatch, code: int | None
) -> None:
    monkeypatch.setattr(ws_stream, "LOCAL_CLOSE_WAIT", 0.3, raising=False)
    live = 0

    async def push(request: web.Request) -> web.WebSocketResponse:
        nonlocal live
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        live += 1
        try:
            while True:
                await ws.send_bytes(b"x" * 1000)
                await asyncio.sleep(0.001)
        except ConnectionError:
            return ws
        finally:
            live -= 1

    app = web.Application()
    app.router.add_get("/push", push)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    local = LocalProxy(runner.addresses[0][1])
    sent: list[bytes] = []

    async def send_raw(raw: bytes) -> None:
        sent.append(raw)

    state = StreamState(1, send_raw)
    state.add_credit(2**30)
    sender = Sender(send_raw, 1, True, state.credit)
    opened = StreamOpen(1, "t", "ws", "/push", [["Host", "x"]])
    job = asyncio.ensure_future(
        ws_stream.handle_ws_stream(opened, state, sender, local, None)
    )
    try:
        for _ in range(100):
            if live and len(sent) > 5:
                break
            await asyncio.sleep(0.02)
        assert live == 1
        state.close_credit()
        state.queue.put_nowait(StreamClose(1, code=code))
        await asyncio.wait_for(job, 3)
        await asyncio.sleep(0.05)
        assert live == 0
    finally:
        await local.close()
        await runner.cleanup()

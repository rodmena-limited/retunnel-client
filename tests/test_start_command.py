from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner, Result

from retunnel import ReTunnelClient, TunnelConfig
from retunnel.client.cli import cli
from retunnel.msg.messages import StreamOpen, StreamReset

from .fake_server import Conn, FakeServer

SECRET = "hunter2-very-secret"


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def fake_run(configs: list[TunnelConfig], **kwargs: Any) -> int:
        calls.append({"configs": configs, **kwargs})
        return 0

    monkeypatch.setattr("retunnel.client.start_cli.run_tunnels", fake_run)
    for name in ("RETUNNEL_SERVER", "RETUNNEL_SERVER_ADDR", "UNSET_NAME"):
        monkeypatch.delenv(name, raising=False)
    return calls


def _start(tmp_path: Path, text: str, *args: str) -> Result:
    path = tmp_path / "retunnel.yml"
    path.write_text(text)
    return CliRunner().invoke(cli, ["start", str(path), *args])


ONE = "tunnels:\n  - {name: web, protocol: http, local_port: 3000%s}\n"


def test_default_server_is_left_to_the_client(
    tmp_path: Path, started: list[dict[str, Any]]
) -> None:
    res = _start(tmp_path, ONE % "")
    assert res.exit_code == 0, res.output
    assert started[0]["server"] is None
    assert ReTunnelClient("", "tok").server_addr.startswith(
        "wss://retunnel.net/"
    )


def test_server_from_the_file_then_from_the_environment(
    tmp_path: Path,
    started: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RETUNNEL_SERVER", "wss://env.example.test")
    _start(tmp_path, ONE % "")
    _start(tmp_path, "server_addr: wss://file.example.test\n" + ONE % "")
    assert [c["server"] for c in started] == [
        "wss://env.example.test",
        "wss://file.example.test",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "auth_token: ${UNSET_NAME}\n" + ONE % "",
        ONE % ", auth: 'demo:${UNSET_NAME}'",
    ],
)
def test_unset_variable_is_named(
    tmp_path: Path, started: list[dict[str, Any]], text: str
) -> None:
    res = _start(tmp_path, text)
    assert res.exit_code == 2, res.output
    assert "UNSET_NAME" in res.output
    assert not started


def test_unsupported_default_syntax_is_refused(
    tmp_path: Path, started: list[dict[str, Any]]
) -> None:
    res = _start(tmp_path, "auth_token: ${UNSET_NAME:abc}\n" + ONE % "")
    assert res.exit_code == 2, res.output
    assert "abc" not in res.output
    assert not started


def test_variable_inside_a_value_is_replaced(
    tmp_path: Path,
    started: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_PASSWORD", SECRET)
    res = _start(tmp_path, ONE % ", auth: 'demo:${DEMO_PASSWORD}'")
    assert res.exit_code == 0, res.output
    assert started[0]["configs"][0].auth == f"demo:{SECRET}"


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (ONE % f", basic_auth: 'demo:{SECRET}'", "basic_auth"),
        (f"auth_tokn: {SECRET}\n" + ONE % "", "auth_tokn"),
        (ONE % f", auth: {SECRET}", "web"),
        (
            f"tunnels:\n  - {{name: web, protocol: http, auth: '{SECRET}:x'}}\n",
            "local_port",
        ),
        (ONE.replace("3000", f"'{SECRET}'") % "", "local_port"),
        (ONE.replace("3000", "70000") % "", "local_port"),
        ("log_level: LOUD\n" + ONE % "", "log_level"),
        ("- a\n- b\n", "mapping"),
        ("", "no tunnels"),
        ("tunnels: []\n", "no tunnels"),
    ],
)
def test_refused_files_name_the_problem_and_no_value(
    tmp_path: Path, started: list[dict[str, Any]], text: str, named: str
) -> None:
    res = _start(tmp_path, text)
    assert res.exit_code == 2, res.output
    assert named in res.output
    assert SECRET not in res.output
    assert not started


def test_log_level_from_the_file_unless_the_command_line_sets_it(
    tmp_path: Path, started: list[dict[str, Any]]
) -> None:
    text = "log_level: WARNING\n" + ONE % ""
    _start(tmp_path, text)
    assert started[-1]["logger"].level == 30
    _start(tmp_path, text, "--log-level", "DEBUG")
    assert started[-1]["logger"].level == 10


def test_example_is_accepted_by_start(
    tmp_path: Path,
    started: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RETUNNEL_AUTH_TOKEN", "tok")
    example = CliRunner().invoke(cli, ["config", "--example"])
    assert example.exit_code == 0
    tunnels = yaml.safe_load(example.output)["tunnels"]
    assert {t["protocol"] for t in tunnels} == {"http"}
    assert not [t for t in tunnels if t.get("subdomain") or t.get("hostname")]
    res = _start(tmp_path, example.output)
    assert res.exit_code == 0, res.output
    assert len(started[0]["configs"]) == len(tunnels)


async def _open_unknown(ports: list[int]) -> bool:
    outcome: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

    async def script(conn: Conn) -> None:
        await conn.expect_auth()
        for _ in ports:
            await conn.expect_create()
        await conn.send(
            StreamOpen(stream_id=1, tunnel_id="other", mode="http", path="/")
        )
        reply = await conn.recv()
        refused = isinstance(reply, StreamReset) and "tunnel" in reply.reason
        outcome.set_result(refused)
        await conn.recv(timeout=30)

    async with FakeServer() as srv:
        srv.on_connection(script)
        client = ReTunnelClient(srv.url, "tok")
        for i, port in enumerate(ports):
            client.add_tunnel(
                TunnelConfig("http", local_port=port, subdomain=f"n{i}")
            )
        try:
            await asyncio.wait_for(client.start(), 5)
            return await asyncio.wait_for(outcome, 5)
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_stream_for_an_unknown_tunnel_is_reset() -> None:
    assert await _open_unknown([1, 2]) is True


@pytest.mark.asyncio
async def test_a_single_tunnel_still_takes_every_stream() -> None:
    assert await _open_unknown([1]) is False


def test_broken_yaml_is_reported_without_its_text(
    tmp_path: Path, started: list[dict[str, Any]]
) -> None:
    res = _start(tmp_path, f"auth_token: '{SECRET}\ntunnels: [\n")
    assert res.exit_code == 2, res.output
    assert "line" in res.output
    assert SECRET not in res.output

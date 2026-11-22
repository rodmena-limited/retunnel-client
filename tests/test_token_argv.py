from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from retunnel.client import account_cli, token_argv
from retunnel.client.cli import cli

VALUED = token_argv.value_options(cli)


@pytest.mark.parametrize(
    ("args", "kept", "token"),
    [
        (["http", "8080", "--token=abc"], ["http", "8080"], "abc"),
        (["http", "8080", "--token", "-abc"], ["http", "8080"], "-abc"),
        (
            ["http", "--token", "one", "8080", "--token", "two"],
            ["http", "8080"],
            "two",
        ),
        (
            ["http", "8080", "--", "--token", "x"],
            ["http", "8080", "--", "--token", "x"],
            None,
        ),
        (
            ["http", "8080", "--subdomain", "--token"],
            ["http", "8080", "--subdomain", "--token"],
            None,
        ),
        (
            ["--log-level", "DEBUG", "http", "8080", "--token", "t"],
            ["--log-level", "DEBUG", "http", "8080"],
            "t",
        ),
        (["http", "8080"], ["http", "8080"], None),
        (
            ["http", "--subdomain", "--token", "8080"],
            ["http", "--subdomain", "--token", "8080"],
            None,
        ),
    ],
)
def test_strip_token(
    args: list[str], kept: list[str], token: str | None
) -> None:
    assert token_argv.strip_token(args, VALUED) == (kept, token)


def test_value_options_come_from_the_commands() -> None:
    assert {"--subdomain", "--server", "-a", "--log-level"} <= VALUED
    assert "--token" not in VALUED
    assert "--insecure" not in VALUED
    assert token_argv.token_commands(cli) == {"http", "tcp"}


@pytest.fixture
def script(tmp_path: Path) -> Path:
    path = tmp_path / "retunnel"
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def execs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []

    def fake_exec(path: str, argv: list[str]) -> None:
        calls.append((path, argv))

    monkeypatch.setattr(os, "execv", fake_exec)
    monkeypatch.delenv(token_argv.REEXEC_MARK, raising=False)
    monkeypatch.delenv(token_argv.TOKEN_ENV, raising=False)
    return calls


def test_reexec_moves_the_token_to_the_environment(
    monkeypatch: pytest.MonkeyPatch, script: Path, execs: list[Any]
) -> None:
    argv = [str(script), "http", "8080", "--token", "s3cret"]
    monkeypatch.setattr("sys.argv", argv)
    token_argv.reexec_without_token(cli)
    assert execs == [(str(script), [str(script), "http", "8080"])]
    assert os.environ[token_argv.TOKEN_ENV] == "s3cret"
    assert "s3cret" not in " ".join(execs[0][1])


@pytest.mark.parametrize(
    "args",
    [
        ["http", "8080"],
        ["hostname", "list", "--token", "x"],
        ["http", "8080", "--", "--token", "x"],
    ],
)
def test_no_reexec_without_a_token_option(
    monkeypatch: pytest.MonkeyPatch,
    script: Path,
    execs: list[Any],
    args: list[str],
) -> None:
    monkeypatch.setattr("sys.argv", [str(script), *args])
    token_argv.reexec_without_token(cli)
    assert execs == []


def test_no_loop_after_a_reexec(
    monkeypatch: pytest.MonkeyPatch,
    script: Path,
    execs: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(token_argv.REEXEC_MARK, "1")
    monkeypatch.setattr("sys.argv", [str(script), "http", "1", "--token=x"])
    token_argv.reexec_without_token(cli)
    assert execs == []
    assert "RETUNNEL_AUTH_TOKEN" in capsys.readouterr().err


def test_a_module_run_gets_advice_not_exec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    execs: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = tmp_path / "cli.py"
    module.write_text("")
    module.chmod(module.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr("sys.argv", [str(module), "http", "1", "--token=x"])
    token_argv.reexec_without_token(cli)
    assert execs == []
    assert "process list" in capsys.readouterr().err


def test_windows_gets_advice(
    monkeypatch: pytest.MonkeyPatch,
    script: Path,
    execs: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr("sys.argv", [str(script), "http", "1", "--token=x"])
    token_argv.reexec_without_token(cli)
    assert execs == []
    assert "process list" in capsys.readouterr().err


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, Any]]:
    calls: list[tuple[str, str, Any]] = []
    replies: dict[str, tuple[int, dict[str, Any]]] = {
        "/api/v1/account/email": (202, {"status": "sent"}),
        "/api/v1/account/email/confirm": (200, {"email": "a@example.org"}),
        "/api/v1/account": (
            200,
            {"id": "u-1", "email": None, "email_verified": False},
        ),
    }

    async def fake_call(
        method: str, base: str, path: str, bearer: str, body: Any = None
    ) -> tuple[int, dict[str, Any]]:
        calls.append((method, path, body))
        return replies[path]

    monkeypatch.setattr(account_cli, "_call", fake_call)
    monkeypatch.setattr(account_cli, "_load", lambda: (object(), "tok"))
    monkeypatch.setattr(
        account_cli, "_api_base", lambda cfg: "https://retunnel.net/"
    )
    return calls


def test_account_email(api: list[Any]) -> None:
    result = CliRunner().invoke(cli, ["account", "email", "a@example.org"])
    assert result.exit_code == 0, result.output
    assert "retunnel account verify" in result.output
    assert api == [
        ("POST", "/api/v1/account/email", {"email": "a@example.org"})
    ]


def test_account_verify(api: list[Any]) -> None:
    result = CliRunner().invoke(cli, ["account", "verify", "ABCDE-FGHJK"])
    assert result.exit_code == 0, result.output
    assert "a@example.org" in result.output
    assert api[0][2] == {"code": "ABCDE-FGHJK"}


def test_account_show(api: list[Any]) -> None:
    result = CliRunner().invoke(cli, ["account", "show"])
    assert result.exit_code == 0
    assert (
        "(none verified)" in result.output and "verified: no" in result.output
    )


def test_old_server_404_is_explained(
    api: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_found(*args: Any, **kw: Any) -> tuple[int, dict[str, Any]]:
        return 404, {"detail": "Not Found"}

    monkeypatch.setattr(account_cli, "_call", not_found)
    result = CliRunner().invoke(cli, ["account", "email", "a@example.org"])
    assert result.exit_code == 1
    assert "does not support e-mail verification" in result.output


def test_the_installed_command_runs_the_reexec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    import re

    root = Path(__file__).resolve().parents[1]
    text = (root / "pyproject.toml").read_text()
    found = re.search(r'^retunnel = "([^"]+)"$', text, re.M)
    assert found, "no retunnel console script in pyproject.toml"
    module, _, attr = found.group(1).partition(":")
    entry = getattr(importlib.import_module(module), attr)
    seen: list[Any] = []
    cli_module = importlib.import_module("retunnel.client.cli")
    monkeypatch.setattr(
        cli_module, "reexec_without_token", lambda group: seen.append(group)
    )
    monkeypatch.setattr(cli_module, "cli", lambda: None)
    monkeypatch.setattr("sys.argv", ["retunnel", "http", "1"])
    entry()
    assert len(seen) == 1

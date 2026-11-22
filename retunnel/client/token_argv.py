from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Iterable

import click

TOKEN_OPTION = "--token"
TOKEN_ENV = "RETUNNEL_AUTH_TOKEN"
REEXEC_MARK = "RETUNNEL_TOKEN_REEXEC"
TOKEN_HELP = (
    "Authentication token. Prefer RETUNNEL_AUTH_TOKEN or the saved config. "
    "On Linux and macOS the client removes --token from its own command line "
    "as it starts, but sudo, uv run or any wrapper that launched it still "
    "shows the token to other users in ps."
)
ADVICE = (
    "Warning: --token is visible to other users of this machine in the "
    "process list. Set RETUNNEL_AUTH_TOKEN instead, or save it once with "
    "`retunnel authtoken <TOKEN>`."
)


def value_options(group: click.Group) -> frozenset[str]:
    names: set[str] = set()
    commands: list[click.Command] = [group, *group.commands.values()]
    for command in commands:
        for param in command.params:
            if isinstance(param, click.Option) and not param.is_flag:
                names.update(param.opts)
                names.update(param.secondary_opts)
    names.discard(TOKEN_OPTION)
    return frozenset(names)


def token_commands(group: click.Group) -> frozenset[str]:
    return frozenset(
        name
        for name, command in group.commands.items()
        if any(
            isinstance(p, click.Option) and TOKEN_OPTION in p.opts
            for p in command.params
        )
    )


def strip_token(
    args: list[str], takes_value: Iterable[str]
) -> tuple[list[str], str | None]:
    valued = frozenset(takes_value)
    kept: list[str] = []
    token: str | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            kept.extend(args[i:])
            break
        if arg == TOKEN_OPTION:
            if i + 1 < len(args):
                token = args[i + 1]
                i += 2
                continue
            kept.append(arg)
            i += 1
            continue
        if arg.startswith(TOKEN_OPTION + "="):
            token = arg[len(TOKEN_OPTION) + 1 :]
            i += 1
            continue
        kept.append(arg)
        if arg in valued and i + 1 < len(args):
            kept.append(args[i + 1])
            i += 2
            continue
        i += 1
    return kept, token


def _positionals(args: list[str], takes_value: frozenset[str]) -> list[str]:
    found: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            break
        if arg in takes_value or arg == TOKEN_OPTION:
            i += 2
            continue
        if not arg.startswith("-"):
            found.append(arg)
        i += 1
    return found


def _console_script(argv0: str) -> str | None:
    path = argv0 if os.sep in argv0 else shutil.which(argv0)
    if not path or path.endswith(".py"):
        return None
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        return None
    return path


def reexec_without_token(group: click.Group) -> None:
    args = sys.argv[1:]
    valued = value_options(group)
    if not set(_positionals(args, valued)) & token_commands(group):
        return
    kept, token = strip_token(args, valued)
    if token is None:
        return
    script = _console_script(sys.argv[0])
    if os.name != "posix" or script is None or os.environ.get(REEXEC_MARK):
        click.echo(ADVICE, err=True)
        return
    os.environ[TOKEN_ENV] = token
    os.environ[REEXEC_MARK] = "1"
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(script, [sys.argv[0], *kept])

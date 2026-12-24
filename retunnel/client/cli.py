"""ReTunnel command-line interface: the URL goes to stdout, the rest to stderr."""

from __future__ import annotations

import asyncio
import json
import sys

import click

from .. import __version__
from ..core.config import LOG_LEVELS, AuthConfig
from .account_cli import account as account_group
from .cli_common import Context, pass_context, setup_logging
from .cli_group import RelocatingGroup
from .client import TunnelConfig
from .hostname import InvalidHostname, normalize_hostname
from .hostname_cli import hostname as hostname_group
from .runner import (
    EXIT_ERROR,
    EXIT_SUCCESS,
    EXIT_USAGE,
    echo_stderr,
    echo_stdout,
    run_tunnels,
)
from .start_cli import config as config_command
from .start_cli import start as start_command
from .token_argv import TOKEN_HELP, reexec_without_token
from .token_cli import token as token_group


@click.group(cls=RelocatingGroup, invoke_without_command=True)
@click.option("--version", "-V", is_flag=True, help="Show version and exit")
@click.option(
    "--quiet",
    "-q",
    is_flag=True,
    envvar="RETUNNEL_QUIET",
    help="Suppress all output except errors and the tunnel URL",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    help="Output tunnel information as JSON (implies --quiet)",
)
@click.option(
    "--log-level",
    "-l",
    type=click.Choice(LOG_LEVELS, case_sensitive=False),
    default="INFO",
    envvar="RETUNNEL_LOG_LEVEL",
    help="Set logging verbosity [default: INFO]",
)
@click.option(
    "--log-file",
    type=click.Path(dir_okay=False, writable=True),
    envvar="RETUNNEL_LOG_FILE",
    help="Write logs to file in addition to stderr",
)
@click.pass_context
def cli(
    ctx: click.Context,
    version: bool,
    quiet: bool,
    json_output: bool,
    log_level: str,
    log_file: str | None,
) -> None:
    """ReTunnel - Securely expose local servers to the internet."""
    ctx.ensure_object(Context)
    ctx.obj.quiet = quiet or json_output
    ctx.obj.json_output = json_output
    ctx.obj.log_level = log_level
    ctx.obj.log_file = log_file

    if version:
        if json_output:
            echo_stdout(json.dumps({"version": __version__}))
        else:
            echo_stdout(f"retunnel {__version__}")
        ctx.exit(EXIT_SUCCESS)

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@cli.command()
@click.argument("port", type=click.IntRange(1, 65535))
@click.option(
    "--subdomain",
    metavar="NAME",
    help="Request specific subdomain",
)
@click.option(
    "-s",
    "--spa",
    is_flag=True,
    help="Tunnel id mode: a random id on its own origin, https://<id>.retunnel.net",
)
@click.option(
    "-H",
    "--hostname",
    metavar="HOST",
    help=(
        "Serve on a custom hostname you own, e.g. app.example.com "
        "(must be registered and verified first)"
    ),
)
@click.option(
    "-a",
    "--auth",
    metavar="USER:PASS",
    envvar="RETUNNEL_BASIC_AUTH",
    help="Require HTTP basic auth (or set RETUNNEL_BASIC_AUTH)",
)
@click.option(
    "--server",
    metavar="URL",
    envvar="RETUNNEL_SERVER",
    help="ReTunnel server address [default: wss://retunnel.net]",
)
@click.option(
    "--token",
    metavar="TOKEN",
    envvar="RETUNNEL_AUTH_TOKEN",
    help=TOKEN_HELP,
)
@click.option(
    "--insecure",
    "-k",
    is_flag=True,
    envvar="RETUNNEL_INSECURE",
    help="Disable SSL certificate verification (NOT recommended)",
)
@pass_context
def http(
    ctx: Context,
    port: int,
    subdomain: str | None,
    spa: bool,
    hostname: str | None,
    auth: str | None,
    server: str | None,
    token: str | None,
    insecure: bool,
) -> None:
    """Create an HTTP tunnel to expose a local port."""
    logger = setup_logging(ctx.log_level, ctx.log_file, ctx.quiet)

    if hostname:
        if subdomain:
            echo_stderr(
                "Error: --hostname and --subdomain are mutually exclusive"
            )
            sys.exit(EXIT_USAGE)
        if spa:
            echo_stderr("Error: --hostname and --spa are mutually exclusive")
            sys.exit(EXIT_USAGE)
        try:
            # Checked locally so an obvious typo costs no round trip, and so
            # the value sent on the wire is already canonical.
            hostname = normalize_hostname(hostname)
        except InvalidHostname as exc:
            echo_stderr(f"Error: --hostname {hostname!r}: {exc}")
            sys.exit(EXIT_USAGE)
    if auth and ":" not in auth:
        echo_stderr("Error: --auth must be USER:PASS")
        sys.exit(EXIT_USAGE)

    config = TunnelConfig(
        protocol="http",
        local_port=port,
        subdomain=subdomain,
        spa=spa,
        hostname=hostname,
        auth=auth,
        inspect=True,
    )

    exit_code = asyncio.run(
        run_tunnels(
            [config],
            server,
            token,
            ssl_verify=not insecure,
            quiet=ctx.quiet,
            json_output=ctx.json_output,
            logger=logger,
        )
    )
    sys.exit(exit_code)


@cli.command()
@click.argument("port", type=click.IntRange(1, 65535))
@click.option(
    "-r",
    "--remote-port",
    type=click.IntRange(1, 65535),
    metavar="PORT",
    help="Request specific remote port",
)
@click.option(
    "--server",
    metavar="URL",
    envvar="RETUNNEL_SERVER",
    help="ReTunnel server address [default: wss://retunnel.net]",
)
@click.option(
    "--token",
    metavar="TOKEN",
    envvar="RETUNNEL_AUTH_TOKEN",
    help=TOKEN_HELP,
)
@click.option(
    "--insecure",
    "-k",
    is_flag=True,
    envvar="RETUNNEL_INSECURE",
    help="Disable SSL certificate verification (NOT recommended)",
)
@pass_context
def tcp(
    ctx: Context,
    port: int,
    remote_port: int | None,
    server: str | None,
    token: str | None,
    insecure: bool,
) -> None:
    """Create a TCP tunnel to expose a local port."""
    logger = setup_logging(ctx.log_level, ctx.log_file, ctx.quiet)

    config = TunnelConfig(
        protocol="tcp",
        local_port=port,
        remote_port=remote_port,
    )

    exit_code = asyncio.run(
        run_tunnels(
            [config],
            server,
            token,
            ssl_verify=not insecure,
            quiet=ctx.quiet,
            json_output=ctx.json_output,
            logger=logger,
        )
    )
    sys.exit(exit_code)


@cli.command()
@click.argument("token", required=False)
@click.option(
    "--stdin", is_flag=True, help="Read token from stdin (for piping)"
)
def authtoken(token: str | None, stdin: bool) -> None:
    """Save authentication token for future use."""
    if stdin:
        token = sys.stdin.read().strip()
    elif not token:
        token = click.prompt("Enter authentication token", hide_input=True)

    if not token:
        echo_stderr("Error: Token cannot be empty")
        sys.exit(EXIT_USAGE)

    try:
        auth_config = AuthConfig()
        auth_config.auth_token = token
        echo_stderr(f"Auth token saved to {auth_config.CONFIG_PATH}")
        sys.exit(EXIT_SUCCESS)
    except Exception as e:
        echo_stderr(f"Error saving token: {e}")
        sys.exit(EXIT_ERROR)


@cli.command()
def version() -> None:
    """Show version and build information."""
    echo_stdout(f"retunnel {__version__}")
    echo_stderr(f"Python {sys.version.split()[0]}")
    echo_stderr(f"Platform: {sys.platform}")


@cli.command()
def credits() -> None:
    """Show open source library credits."""
    echo_stderr("ReTunnel Open Source Credits")
    echo_stderr("=" * 40)
    credits_data = [
        ("aiohttp", "Apache-2.0", "Async HTTP client/server"),
        ("websockets", "BSD", "WebSocket client/server"),
        ("msgpack", "Apache-2.0", "Binary serialization"),
        ("click", "BSD-3-Clause", "CLI framework"),
        ("pydantic", "MIT", "Data validation"),
        ("pyyaml", "MIT", "YAML parser"),
    ]
    for package, license_name, desc in credits_data:
        echo_stderr(f"  {package:<15} {license_name:<12} {desc}")
    echo_stderr("")
    echo_stderr("Source: https://github.com/rodmena-limited/retunnel-client")


def main() -> None:
    """Entry point for the CLI."""
    try:
        reexec_without_token(cli)
        cli()
    except KeyboardInterrupt:
        echo_stderr("\nInterrupted")
        sys.exit(130)


# Registered here, BEFORE the __main__ block: placing it after would mean
# main() had already run by the time the group was attached, so
# `retunnel hostname ...` would not exist when invoked as a module.
cli.add_command(start_command)
cli.add_command(config_command)
cli.add_command(hostname_group)
cli.add_command(token_group)
cli.add_command(account_group)


if __name__ == "__main__":
    main()

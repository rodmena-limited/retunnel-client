"""`retunnel start` and `retunnel config`."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import click
import yaml
from click.core import ParameterSource

from ..core.config import AuthConfig, ClientConfig
from ..core.exceptions import ConfigurationError
from .cli_common import Context, pass_context, setup_logging
from .client import TunnelConfig
from .hostname import InvalidHostname, normalize_hostname
from .runner import (
    EXIT_USAGE,
    echo_stderr,
    echo_stdout,
    run_tunnels,
)

EXAMPLE = """\
# Save as retunnel.yml and run: retunnel start
# Without auth_token, the token in ~/.retunnel.conf is used.
# auth_token: ${RETUNNEL_AUTH_TOKEN}

tunnels:
  - name: web
    protocol: http
    local_port: 3000

  - name: preview
    protocol: http
    local_port: 5173
    auth: demo:choose-a-password

  # A domain of your own, after `retunnel hostname add` and `verify`:
  # - name: api
  #   protocol: http
  #   local_port: 8000
  #   hostname: api.example.com"""


def _load(path: Path) -> tuple[ClientConfig, list[TunnelConfig]]:
    config = ClientConfig.from_yaml(path)
    tunnels = []
    for t in config.tunnels:
        try:
            hostname = normalize_hostname(t.hostname) if t.hostname else None
        except InvalidHostname as exc:
            raise ConfigurationError(
                f"{path}: tunnel {t.name}: hostname {t.hostname!r}: {exc}"
            ) from exc
        tunnels.append(
            TunnelConfig(
                protocol=t.protocol,
                local_port=t.local_port,
                name=t.name,
                subdomain=t.subdomain,
                hostname=hostname,
                auth=t.auth,
                inspect=t.inspect,
            )
        )
    if not tunnels:
        raise ConfigurationError(f"no tunnels defined in {path}")
    return config, tunnels


def _log_level(from_file: str, from_command: str) -> str:
    root = click.get_current_context().find_root()
    if root.get_parameter_source("log_level") is ParameterSource.DEFAULT:
        return from_file
    return from_command


@click.command()
@click.argument(
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default="retunnel.yml",
    required=False,
)
@pass_context
def start(ctx: Context, config_path: Path) -> None:
    """Start tunnels from a YAML configuration file."""
    try:
        config, tunnels = _load(config_path)
        logger = setup_logging(
            _log_level(config.log_level, ctx.log_level),
            ctx.log_file,
            ctx.quiet,
        )
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        at = f" at line {mark.line + 1}" if mark else ""
        echo_stderr(f"Error: {config_path} is not valid YAML{at}")
        sys.exit(EXIT_USAGE)
    except (ConfigurationError, OSError) as e:
        echo_stderr(f"Error: {e}")
        sys.exit(EXIT_USAGE)
    code = asyncio.run(
        run_tunnels(
            tunnels,
            server=config.server_addr or os.environ.get("RETUNNEL_SERVER"),
            token=config.auth_token,
            quiet=ctx.quiet,
            json_output=ctx.json_output,
            logger=logger,
        )
    )
    sys.exit(code)


@click.command()
@click.option("--show", is_flag=True, help="Show current configuration")
@click.option(
    "--example", is_flag=True, help="Print example YAML configuration"
)
@click.option("--path", is_flag=True, help="Print config file path")
def config(show: bool, example: bool, path: bool) -> None:
    """View or manage ReTunnel configuration."""
    auth_config = AuthConfig()

    if path:
        echo_stdout(str(auth_config.CONFIG_PATH))
        return

    if show:
        echo_stderr("ReTunnel Configuration")
        echo_stderr("=" * 40)
        if auth_config.auth_token:
            echo_stderr(
                f"  Token: {auth_config.auth_token[:8]}...{auth_config.auth_token[-4:]}"
            )
        else:
            echo_stderr("  Token: (not configured)")
        echo_stderr(f"  Config: {auth_config.CONFIG_PATH}")
        echo_stderr("")
        echo_stderr("Environment:")
        echo_stderr(
            f"  RETUNNEL_SERVER: {os.environ.get('RETUNNEL_SERVER', '(not set)')}"
        )
        echo_stderr(
            f"  RETUNNEL_AUTH_TOKEN: {'(set)' if os.environ.get('RETUNNEL_AUTH_TOKEN') else '(not set)'}"
        )

    elif example:
        echo_stdout(EXAMPLE)

    else:
        echo_stderr("Usage: retunnel config [--show|--example|--path]")

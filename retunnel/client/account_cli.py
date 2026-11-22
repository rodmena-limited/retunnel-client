from __future__ import annotations

import ssl
import sys
from typing import Any
from urllib.parse import urljoin

import click

from .token_cli import EXIT_ERROR, _api_base, _load, _run

ACCEPTED = (
    "If {email} can receive mail, a code is on its way to it. Run "
    "`retunnel account verify <code>` within 30 minutes. Nothing changes on "
    "this account until the code is entered."
)


async def _call(
    method: str, base: str, path: str, bearer: str, body: Any = None
) -> tuple[int, dict[str, Any]]:
    import aiohttp

    connector = aiohttp.TCPConnector(ssl=ssl.create_default_context())
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=30), connector=connector
    ) as session:
        async with session.request(
            method,
            urljoin(base, path.lstrip("/")),
            json=body,
            headers={"Authorization": f"Bearer {bearer}"},
        ) as resp:
            try:
                data = await resp.json()
            except (aiohttp.ContentTypeError, ValueError):
                data = {"detail": await resp.text()}
            if not isinstance(data, dict):
                data = {"detail": data}
            return resp.status, data


def _refused(status: int, body: dict[str, Any]) -> None:
    detail = body.get("detail", body)
    if status == 404:
        detail = "this server does not support e-mail verification yet"
    click.echo(f"Error ({status}): {detail}", err=True)
    sys.exit(EXIT_ERROR)


@click.group()
def account() -> None:
    """Add and verify the e-mail address of this machine's account."""


@account.command("email")
@click.argument("address")
def email(address: str) -> None:
    """Send a verification code to ADDRESS."""
    cfg, token = _load()
    status, body = _run(
        _call(
            "POST",
            _api_base(cfg),
            "/api/v1/account/email",
            token,
            {"email": address},
        )
    )
    if status != 202:
        _refused(status, body)
    click.echo(ACCEPTED.format(email=address))


@account.command("verify")
@click.argument("code")
def verify(code: str) -> None:
    """Confirm the address with the CODE from the e-mail."""
    cfg, token = _load()
    status, body = _run(
        _call(
            "POST",
            _api_base(cfg),
            "/api/v1/account/email/confirm",
            token,
            {"code": code},
        )
    )
    if status != 200:
        _refused(status, body)
    click.echo(f"Verified: {body.get('email')} is now this account's address.")


@account.command("show")
def show() -> None:
    """Show the account id and whether its address is verified."""
    cfg, token = _load()
    status, body = _run(_call("GET", _api_base(cfg), "/api/v1/account", token))
    if status != 200:
        _refused(status, body)
    click.echo(f"account:  {body.get('id')}")
    click.echo(f"e-mail:   {body.get('email') or '(none verified)'}")
    click.echo(f"verified: {'yes' if body.get('email_verified') else 'no'}")

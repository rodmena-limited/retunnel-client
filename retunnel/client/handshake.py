"""Builds TunnelCreate requests and reads replies among tunnel traffic (#124)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Union
from urllib.parse import urlsplit

from typing_extensions import TypeAlias

from retunnel.core.exceptions import TerminalError
from retunnel.msg.messages import (
    Heartbeat,
    HeartbeatAck,
    Message,
    StreamClose,
    StreamData,
    StreamOpen,
    StreamReset,
    StreamWindow,
    TunnelCreate,
    serialize,
)

from .models import Tunnel, TunnelConfig

StreamMessage: TypeAlias = Union[
    StreamOpen, StreamData, StreamClose, StreamReset, StreamWindow
]
STREAM_MESSAGES = (
    StreamOpen,
    StreamData,
    StreamClose,
    StreamReset,
    StreamWindow,
)


async def next_reply(
    recv: Callable[[float], Awaitable[Message]],
    send: Callable[[bytes], Awaitable[None]],
    early: list[StreamMessage],
    limit: float,
) -> Message:
    """The next handshake reply. Public requests that arrive first are kept
    in `early`, because the server may route to a tunnel before its reply."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while True:
        msg = await recv(max(0.0, deadline - loop.time()))
        if isinstance(msg, STREAM_MESSAGES):
            early.append(msg)
        elif isinstance(msg, Heartbeat):
            await send(serialize(HeartbeatAck()))
        else:
            return msg


def create_request(cfg: TunnelConfig, prev: Tunnel | None) -> TunnelCreate:
    """The TunnelCreate for `cfg`, asking for the name it had before."""
    if cfg.hostname:
        return TunnelCreate(
            protocol=cfg.protocol,
            hostname=cfg.hostname,
            remote_port=cfg.remote_port,
        )
    if cfg.spa or (prev is not None and prev.path):
        path = prev.path if prev is not None and prev.path else cfg.path
        return TunnelCreate(
            protocol=cfg.protocol,
            path=path or "",
            remote_port=cfg.remote_port,
        )
    return TunnelCreate(
        protocol=cfg.protocol,
        subdomain=prev.subdomain if prev is not None else cfg.subdomain,
        remote_port=cfg.remote_port,
    )


def assert_hostname_honoured(requested: str, url: str) -> None:
    """Refuse a tunnel the server did not actually serve on our hostname.

    `TunnelCreate.hostname` is an OPTIONAL field, and the deserializer
    drops fields it does not know (that is what keeps v1 peers working).
    So a server older than issuedb #60 does not reject the request -- it
    silently ignores the hostname and allocates a pool subdomain instead.
    The user would see "Tunnel ready: https://calm-fox-12.retunnel.net"
    after asking for https://app.example.com, and their DNS would point at
    a name nothing was listening on.

    An accepted-and-ignored flag is exactly the failure audit #47 called
    out, so the client checks the answer rather than trusting it.
    """
    host = urlsplit(url).hostname or ""
    if host.lower() != requested.lower():
        raise TerminalError(
            "HOSTNAME_IGNORED",
            f"asked for https://{requested} but the server returned "
            f"{url} -- this server does not support custom hostnames "
            f"(needs the issuedb #60 server release)",
            69,
        )

"""WebSocket stream handler: public WS <-> local app WS, via the tunnel.

With a v2 server the local upgrade happens FIRST and its result (101 + the
negotiated subprotocol, or the app's refusal status) is reported back before
the public socket is accepted. Messages are reassembled from `fin` frames so
boundaries and UTF-8 survive any size (audit #47 D1-D5, B2).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import aiohttp
import msgpack

from retunnel.msg.flow import StreamClosedError
from retunnel.msg.messages import (
    StreamOpen,
    ws_close_code,
    ws_close_reason,
)

from .streams import Sender, StreamState, basic_auth_ok, open_headers

if TYPE_CHECKING:
    from retunnel.local_proxy import LocalProxy

logger = logging.getLogger(__name__)

SERVER_CLOSE_WAIT = 10.0
LOCAL_CLOSE_WAIT = 5.0


def _subprotocols(headers: list[tuple[str, str]]) -> list[str]:
    out: list[str] = []
    for k, v in headers:
        if k.lower() == "sec-websocket-protocol":
            out.extend(p.strip() for p in v.split(",") if p.strip())
    return out


def _meta(status: int, **extra: object) -> bytes:
    return bytes(msgpack.packb({"status": status, **extra}, use_bin_type=True))


def _refusal_headers(e: aiohttp.WSServerHandshakeError) -> list[list[str]]:
    """aiohttp decodes these as UTF-8; the protocol has a character per byte."""
    return [
        [
            part.encode("utf-8", "surrogateescape").decode("latin-1")
            for part in pair
        ]
        for pair in (e.headers or {}).items()
    ]


async def _pump_local_to_server(
    ws: aiohttp.ClientWebSocketResponse, sender: Sender
) -> tuple[int | None, str | None]:
    """Relay local messages until the local side closes; returns (code,
    reason). An explicit receive() loop is used because `async for` stops
    at a CLOSE frame without yielding it, which would lose the app's close
    code and reason."""
    while True:
        m = await ws.receive()
        if m.type == aiohttp.WSMsgType.TEXT:
            await sender.message(m.data.encode("utf-8"), "text")
        elif m.type == aiohttp.WSMsgType.BINARY:
            await sender.message(m.data, "binary")
        elif m.type == aiohttp.WSMsgType.CLOSE:
            # The peer's close code is in .data, the reason in .extra.
            return (
                int(m.data) if m.data is not None else ws.close_code,
                str(m.extra) if m.extra else None,
            )
        elif m.type in (aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
            return ws.close_code, None
        elif m.type == aiohttp.WSMsgType.ERROR:
            raise RuntimeError(f"local websocket error: {ws.exception()}")


async def _pump_server_to_local(
    state: StreamState, ws: aiohttp.ClientWebSocketResponse
) -> tuple[int | None, str | None]:
    """Relay reassembled server messages until the server closes the stream."""
    while True:
        kind, payload, ws_type = await state.next_message()
        if kind == "close":
            return (payload if isinstance(payload, int) else None), ws_type
        data = payload if isinstance(payload, bytes) else b""
        if ws_type == "text":
            await ws.send_str(data.decode("utf-8"))
        else:
            await ws.send_bytes(data)


async def _close_local(
    ws: aiohttp.ClientWebSocketResponse, code: int | None, reason: str | None
) -> None:
    """Close the local socket within LOCAL_CLOSE_WAIT in total. aiohttp's own
    limit restarts with each message, so an app that only sends would never
    be let go (#124)."""
    try:
        async with asyncio.timeout(LOCAL_CLOSE_WAIT):
            await ws.close(
                code=ws_close_code(code),
                message=ws_close_reason(reason).encode(),
            )
    except TimeoutError:
        logger.debug("the local app did not answer the close; dropped it")


async def handle_ws_stream(
    msg: StreamOpen,
    state: StreamState,
    sender: Sender,
    local: LocalProxy,
    auth: str | None,
) -> None:
    headers = open_headers(msg)
    if auth and not basic_auth_ok(headers, auth):
        if sender.v2:
            await sender.message(
                _meta(
                    401,
                    reason="Unauthorized",
                    headers=[["WWW-Authenticate", 'Basic realm="retunnel"']],
                )
            )
            await sender.close()
        else:
            await sender.reset("Unauthorized")
        return

    subprotocols = _subprotocols(headers)
    clean = [
        (k, v) for k, v in headers if k.lower() != "sec-websocket-protocol"
    ]
    try:
        ws, answered = await local.open_ws(msg.path, clean, subprotocols)
    except aiohttp.WSServerHandshakeError as e:
        logger.info("local WS upgrade %s refused: HTTP %s", msg.path, e.status)
        if sender.v2:
            await sender.message(
                _meta(
                    e.status,
                    reason=e.message,
                    headers=_refusal_headers(e),
                )
            )
            await sender.close()
        else:
            await sender.reset(
                f"server rejected WebSocket connection: HTTP {e.status}"
            )
        return
    except Exception as e:
        logger.warning("local WS connect %s failed: %s", msg.path, e)
        await sender.reset(f"{type(e).__name__}: {e}")
        return

    local_close: tuple[int | None, str | None] = (None, None)
    server_close: tuple[int | None, str | None] | None = None
    t_local = asyncio.ensure_future(_pump_local_to_server(ws, sender))
    t_server = asyncio.ensure_future(_pump_server_to_local(state, ws))
    try:
        if sender.v2:
            await sender.message(
                _meta(
                    101,
                    subprotocol=ws.protocol,
                    headers=[[k, v] for k, v in answered],
                )
            )
        done, _ = await asyncio.wait(
            [t_local, t_server], return_when=asyncio.FIRST_COMPLETED
        )
        for t in done:
            t.result()  # re-raise a pump failure
        if t_server in done:
            server_close = t_server.result()
        if t_local in done:
            local_close = t_local.result()
    except StreamClosedError:
        try:
            server_close = await asyncio.wait_for(t_server, SERVER_CLOSE_WAIT)
        except Exception as e:
            logger.debug("stream %d: local side ended: %r", msg.stream_id, e)
            server_close = (1001, None)
    except Exception as e:
        logger.error("stream %d: websocket relay failed: %s", msg.stream_id, e)
        try:
            await sender.reset(f"{type(e).__name__}: {e}")
        except Exception:
            logger.debug(
                "stream %d: reset not delivered", msg.stream_id, exc_info=True
            )
        return
    finally:
        for t in (t_local, t_server):
            if not t.done():
                t.cancel()
        await asyncio.gather(t_local, t_server, return_exceptions=True)
        if server_close is not None:
            code, reason = server_close
            await _close_local(ws, code, reason)
        else:
            await _close_local(ws, 1000, "")

    if server_close is None:
        # The local app closed first: tell the public side with its code.
        code = local_close[0] if local_close[0] is not None else ws.close_code
        await sender.close(code=code or 1000, reason=local_close[1] or "")

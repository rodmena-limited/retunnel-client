"""HTTP stream handler: one public request -> local app -> response frames."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, ClassVar

import msgpack

from retunnel.msg.flow import StreamClosedError
from retunnel.msg.messages import StreamClose, StreamData, StreamOpen

from .streams import (
    Sender,
    StreamState,
    basic_auth_ok,
    open_headers,
    open_method,
)

if TYPE_CHECKING:
    from retunnel.local_proxy import LocalProxy, LocalProxyResponse

logger = logging.getLogger(__name__)

# Largest request body accepted from the server (matches the server's cap).
MAX_REQUEST_BODY = 10 * 1024 * 1024
# All request bodies buffered at once in this process (#93): 256 concurrent
# streams x 10 MiB would otherwise let the public exhaust a small client. One
# address gets half, as it gets half of a tunnel's streams (#97, #130).
MAX_BUFFERED_BODIES = 64 * 1024 * 1024
MAX_BUFFERED_PER_VISITOR = MAX_BUFFERED_BODIES // 2


class BodiesFull(Exception):
    """The client holds as many request bodies as it may."""


class BodyBudget:
    in_use = 0
    by_visitor: ClassVar[dict[str, int]] = {}

    def __init__(self, visitor: str = "") -> None:
        self.visitor = visitor
        self.held = 0

    def take(self, n: int) -> None:
        mine = BodyBudget.by_visitor.get(self.visitor, 0) + n
        if (
            mine > MAX_BUFFERED_PER_VISITOR
            or BodyBudget.in_use + n > MAX_BUFFERED_BODIES
        ):
            raise BodiesFull
        BodyBudget.by_visitor[self.visitor] = mine
        BodyBudget.in_use += n
        self.held += n

    def release(self) -> None:
        BodyBudget.in_use -= self.held
        left = BodyBudget.by_visitor.pop(self.visitor, 0) - self.held
        if left > 0:
            BodyBudget.by_visitor[self.visitor] = left
        self.held = 0


def _visitor(headers: list[tuple[str, str]]) -> str:
    """The caller's address, which the server puts in X-Real-IP."""
    return next((v for k, v in headers if k.lower() == "x-real-ip"), "")


async def _collect_body(
    msg: StreamOpen, state: StreamState, budget: BodyBudget
) -> bytes | None:
    """Request body: inline for v1, streamed frames ending with fin=True for
    v2. Returns None if the server closed/reset the stream before the body
    completed."""
    if not msg.has_body:
        return msg.body
    parts: list[bytes] = []
    total = 0
    while True:
        frame = await state.next_frame()
        if isinstance(frame, StreamData):
            if frame.data:
                total += len(frame.data)
                if total > MAX_REQUEST_BODY:
                    raise ValueError("request body larger than 10 MiB")
                budget.take(len(frame.data))
                parts.append(frame.data)
            if frame.fin:
                return b"".join(parts)
        elif isinstance(frame, (StreamClose,)):
            return None
        else:  # StreamReset
            return None


async def _open_unless_abandoned(
    local: LocalProxy,
    method: str,
    msg: StreamOpen,
    headers: list[tuple[str, str]],
    body: bytes,
    state: StreamState,
    sender: Sender,
) -> LocalProxyResponse | None:
    """Open the local request, dropping it if the server closes the stream
    first (#93): a hung local app must not pin a stream the server already
    abandoned at its first-byte timeout."""
    opening = asyncio.ensure_future(
        local.open_http(method, msg.path, headers, body)
    )
    gone = asyncio.ensure_future(state.next_frame())
    try:
        await asyncio.wait(
            {opening, gone}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        if not gone.done():
            gone.cancel()
    if gone.done() and not gone.cancelled():
        opening.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            resp = await opening
            await resp.close()
        return None
    try:
        return opening.result()
    except Exception as e:
        logger.warning("local %s %s failed: %s", method, msg.path, e)
        await sender.reset(f"{type(e).__name__}: {e}")
        return None


def _meta(status: int, headers: list[tuple[str, str]]) -> bytes:
    return bytes(
        msgpack.packb(
            {"status": status, "headers": [[k, v] for k, v in headers]},
            use_bin_type=True,
        )
    )


async def _answer(
    sender: Sender, status: int, text: bytes, headers: list[tuple[str, str]]
) -> None:
    """An answer from this client. The local app is not contacted."""
    await sender.message(
        _meta(
            status,
            [
                *headers,
                ("Content-Type", "text/plain; charset=utf-8"),
                ("Content-Length", str(len(text))),
            ],
        )
    )
    await sender.chunk(text)
    await sender.close()


async def handle_http_stream(
    msg: StreamOpen,
    state: StreamState,
    sender: Sender,
    local: LocalProxy,
    auth: str | None,
) -> None:
    method = open_method(msg)
    headers = open_headers(msg)

    if auth and not basic_auth_ok(headers, auth):
        # -a user:pass: answer 401 here; the local app is never contacted.
        await _answer(
            sender,
            401,
            b"Unauthorized",
            [("WWW-Authenticate", 'Basic realm="retunnel"')],
        )
        return

    budget = BodyBudget(_visitor(headers))
    try:
        try:
            body = await _collect_body(msg, state, budget)
        except BodiesFull:
            await _answer(
                sender,
                503,
                b"Too many uploads at once",
                [("Retry-After", "1")],
            )
            return
        except ValueError as e:
            await sender.reset(str(e))
            return
        if body is None:
            return  # server gave up on the request before the body arrived
        resp = await _open_unless_abandoned(
            local, method, msg, headers, body, state, sender
        )
    finally:
        budget.release()
    if resp is None:
        return

    try:
        await sender.message(_meta(resp.status_code, resp.header_pairs))
        async for chunk in resp.iter_chunks():
            if not state.queue.empty():
                # Only close/reset can arrive here: the server lost interest.
                break
            await sender.chunk(chunk)
        else:
            await sender.close()
            return
    except StreamClosedError:
        logger.debug("stream %d: the caller left", msg.stream_id)
    except Exception as e:
        logger.error(
            "stream %d: relaying response failed: %s", msg.stream_id, e
        )
        try:
            await sender.reset(f"{type(e).__name__}: {e}")
        except Exception:
            logger.debug(
                "stream %d: reset not delivered", msg.stream_id, exc_info=True
            )
    finally:
        await resp.close()

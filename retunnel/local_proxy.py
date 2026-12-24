"""Local side of the tunnel: HTTP and WebSocket connections to the user's app.

One aiohttp session per client (keep-alive to the local app, no per-request
connector), requests built from the EXACT target bytes the server relayed
(`yarl.URL(..., encoded=True)` -- never decoded and re-encoded), and the
public Host header passed through on both HTTP and WebSocket upgrades.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextvars import ContextVar
from typing import Any

import aiohttp
from multidict import CIMultiDict
from yarl import URL

from retunnel.msg.messages import MAX_STREAMS_PER_CLIENT

# Automatic headers aiohttp would otherwise add when the public caller did
# not send them; the local app must see the caller's request, not ours.
_SKIP_AUTO = frozenset({"Accept", "Accept-Encoding", "User-Agent"})

# Loopback addresses tried, in order, when reaching the local application.
#
# Hardcoding 127.0.0.1 meant an app the user could browse at
# http://localhost:PORT answered 502 through the tunnel whenever it was bound
# to ::1 -- the common case on macOS, where localhost resolves to ::1 first and
# many dev servers bind IPv6 only (issuedb #59).
#
# Resolving the NAME "localhost" is NOT a fix: it depends on the host's
# /etc/hosts, and where localhost has no AAAA record (this build machine)
# getaddrinfo returns 127.0.0.1 alone and an IPv6-only app stays unreachable.
# Both literals are therefore tried explicitly, IPv4 first as the common case;
# whichever answers is remembered for the rest of the session.
LOCAL_HOSTS = ("127.0.0.1", "::1")
LOCAL_POOL_LIMIT = MAX_STREAMS_PER_CLIENT
LOCAL_CONNECT_TIMEOUT = 30.0
LOCAL_HEADER_LIMIT = 64 * 1024
LOCAL_KEEPALIVE = 1.5
# The name used in logs and messages.
LOCAL_HOST = "localhost"


def _authority(host: str, port: int) -> str:
    """host:port, bracketing an IPv6 literal as a URL requires."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def wire_pairs(raw: tuple[tuple[bytes, bytes], ...]) -> list[tuple[str, str]]:
    """Header bytes as the protocol carries them: one character per byte.
    Order and duplicates are kept."""
    return [(k.decode("latin-1"), v.decode("latin-1")) for k, v in raw]


def for_aiohttp(text: str) -> str:
    """aiohttp writes a string as UTF-8. This returns the string for which that
    gives the bytes in `text`. Bytes that are not UTF-8 go out as UTF-8."""
    if text.isascii():
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return text


def _outgoing(headers: list[tuple[str, str]]) -> CIMultiDict[str]:
    return CIMultiDict((k, for_aiohttp(v)) for k, v in headers)


_upgrade_headers: ContextVar[tuple[tuple[bytes, bytes], ...]] = ContextVar(
    "upgrade_headers", default=()
)


async def _keep_upgrade_headers(
    _session: aiohttp.ClientSession,
    _context: Any,
    params: aiohttp.TraceRequestEndParams,
) -> None:
    _upgrade_headers.set(params.response.raw_headers)


class LocalProxyResponse:
    def __init__(self, resp: aiohttp.ClientResponse) -> None:
        self._resp = resp
        self.status_code = resp.status
        self.header_pairs = wire_pairs(resp.raw_headers)

    async def iter_chunks(self) -> AsyncIterator[bytes]:
        async for chunk in self._resp.content.iter_any():
            yield chunk

    async def close(self) -> None:
        self._resp.release()


class LocalProxy:
    """Connections to the local application on localhost:<port>."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._session: aiohttp.ClientSession | None = None
        self._ws_session: aiohttp.ClientSession | None = None
        # The loopback address that last worked, so only the first request of
        # a session pays for probing both families.
        self._host: str | None = None

    @staticmethod
    def _new_session(*traces: aiohttp.TraceConfig) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(
            auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=list(traces),
            max_line_size=LOCAL_HEADER_LIMIT,
            max_field_size=LOCAL_HEADER_LIMIT,
            connector=aiohttp.TCPConnector(
                limit=LOCAL_POOL_LIMIT, keepalive_timeout=LOCAL_KEEPALIVE
            ),
            # No overall deadline: the server's idle timeout governs
            # long-lived responses (SSE, slow origins). `connect` bounds the
            # wait for a pool slot plus the TCP connect (#93).
            timeout=aiohttp.ClientTimeout(
                total=None, sock_connect=10, connect=LOCAL_CONNECT_TIMEOUT
            ),
        )

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = self._new_session()
        return self._session

    def _get_ws_session(self) -> aiohttp.ClientSession:
        if self._ws_session is None or self._ws_session.closed:
            trace = aiohttp.TraceConfig()
            trace.on_request_end.append(_keep_upgrade_headers)
            self._ws_session = self._new_session(trace)
        return self._ws_session

    def hosts(self) -> tuple[str, ...]:
        """Loopback addresses to try, best-known first."""
        if self._host is None:
            return LOCAL_HOSTS
        return (self._host, *(h for h in LOCAL_HOSTS if h != self._host))

    def url(self, target: str, scheme: str = "http", host: str = "") -> URL:
        if not target.startswith("/"):
            target = "/" + target
        authority = _authority(host or self.hosts()[0], self.port)
        return URL(f"{scheme}://{authority}{target}", encoded=True)

    async def open_http(
        self,
        method: str,
        target: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> LocalProxyResponse:
        last: Exception | None = None
        for host in self.hosts():
            try:
                resp = await self._get_session().request(
                    method,
                    self.url(target, host=host),
                    headers=_outgoing(headers),
                    data=body if body else None,
                    allow_redirects=False,
                    skip_auto_headers=_SKIP_AUTO,
                )
            except aiohttp.ClientConnectorError as e:
                last = e  # nothing listening on this family; try the other
                continue
            self._host = host
            return LocalProxyResponse(resp)
        raise last if last is not None else RuntimeError("no loopback address")

    async def open_ws(
        self,
        target: str,
        headers: list[tuple[str, str]],
        subprotocols: list[str],
    ) -> tuple[aiohttp.ClientWebSocketResponse, list[tuple[str, str]]]:
        """Upgrade to the local app; returns the socket and the headers of the
        app's answer. Raises aiohttp.WSServerHandshakeError (with .status and
        .headers) when the app refuses the upgrade."""
        last: Exception | None = None
        for host in self.hosts():
            try:
                ws = await self._get_ws_session().ws_connect(
                    self.url(target, "ws", host=host),
                    headers=_outgoing(headers),
                    protocols=subprotocols,
                    autoping=True,
                    max_msg_size=0,
                    compress=0,
                )
            except aiohttp.ClientConnectorError as e:
                last = e
                continue
            self._host = host
            return ws, wire_pairs(_upgrade_headers.get())
        raise last if last is not None else RuntimeError("no loopback address")

    async def close(self) -> None:
        for session in (self._session, self._ws_session):
            if session is not None and not session.closed:
                await session.close()
        self._session = None
        self._ws_session = None

"""How the client treats each server refusal (issuedb #93, audit R3).

Three kinds:
- terminal: retrying cannot help; the process exits with the mapped code.
- transient: the server says it will pass (database blip, pool briefly
  empty, allocator contention, certificate still being issued). Retried
  forever at a capped rate: an unattended client must never give up on
  a server that told it to wait.
- anything else: retried RETRY_BUDGET times, then the client exits with
  EXIT_TEMPFAIL (75), which supervisors restart, unlike 69.
"""

from __future__ import annotations

import asyncio
import ssl

from retunnel.core.exceptions import TerminalError, TunnelError
from retunnel.msg.messages import Error

EXIT_TEMPFAIL = 75
MAX_BACKOFF = 60.0
FAST_BACKOFF = 10.0
NETWORK_BACKOFF = 5.0
NETWORK_FAST_FOR = 600.0
SETTLED_AFTER = 30.0
FIRST_RETRY = 0.5
SERVICE_RESTART = 1012
BACKEND_DOWN_STATUSES = frozenset({502, 503, 504})
RETRY_BUDGET = 6

TERMINAL_CODES: dict[str, int] = {
    "UNAUTHORIZED": 69,
    "AUTH_REQUIRED": 69,
    "SUBDOMAIN_UNAVAILABLE": 69,
    "PATH_TAKEN": 69,
    "PATH_LIMIT": 69,
    "TCP_DISABLED": 69,
    "HOSTNAME_NOT_REGISTERED": 69,
    "HOSTNAME_NOT_VERIFIED": 69,
    "HOSTNAME_TAKEN": 69,
    "INVALID_PATH": 2,
    "INVALID_HOSTNAME": 2,
    "UNSUPPORTED_PROTOCOL": 2,
}

TRANSIENT_CODES = frozenset(
    {
        "SERVICE_UNAVAILABLE",
        "POOL_EXHAUSTED",
        "TUNNEL_CREATE_FAILED",
        "HOSTNAME_NO_CERTIFICATE",
    }
)


SUPERSEDED_CLOSE_CODE = 4409


def superseded(exc: BaseException, urls: list[str]) -> TerminalError | None:
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is None or getattr(rcvd, "code", None) != SUPERSEDED_CLOSE_CODE:
        return None
    names = ", ".join(urls) or "this tunnel"
    return TerminalError(
        "SUPERSEDED",
        f"another retunnel session on this account took over {names}. "
        "Stop the other session, or start this one with a different "
        "--subdomain",
        69,
    )


class TransientRefusal(TunnelError):
    """The server refused for now and said so; never counts toward a budget."""


def refusal(err: Error) -> Exception:
    exit_code = TERMINAL_CODES.get(err.code)
    if exit_code is not None:
        return TerminalError(err.code, err.message, exit_code)
    if err.code in TRANSIENT_CODES:
        return TransientRefusal(f"{err.message} [{err.code}]")
    return TunnelError(f"{err.message} [{err.code}]")


def next_delay(delay: float, cap: float = MAX_BACKOFF) -> float:
    return min(delay * 2, cap)


def jittered(
    delay: float, unit_random: float, cap: float = MAX_BACKOFF
) -> float:
    return min(cap, delay * (0.5 + unit_random))


def backend_restarting(exc: BaseException | None) -> bool:
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) in BACKEND_DOWN_STATUSES


def server_unreachable(exc: BaseException | None) -> bool:
    """The server host is restarting or cannot be reached (#124)."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return False
    if isinstance(exc, (OSError, TimeoutError, asyncio.TimeoutError)):
        return True
    rcvd = getattr(exc, "rcvd", None)
    return getattr(rcvd, "code", None) == SERVICE_RESTART


def schedule(
    delay: float,
    exc: BaseException | None,
    unit_random: float,
    down_for: float = 0.0,
    was_up_for: float = 0.0,
) -> tuple[float, float]:
    """The wait before the next attempt and the delay to pass in after it.

    `was_up_for` is how long the connection that was just lost had worked,
    0 if the last attempt did not connect.
    """
    if was_up_for >= SETTLED_AFTER:
        return FIRST_RETRY * unit_random, delay
    cap = MAX_BACKOFF
    if backend_restarting(exc):
        cap = FAST_BACKOFF
    elif server_unreachable(exc) and down_for < NETWORK_FAST_FOR:
        cap = NETWORK_BACKOFF
    delay = min(delay, cap)
    return jittered(delay, unit_random, cap), next_delay(delay, cap)


__all__ = [
    "BACKEND_DOWN_STATUSES",
    "EXIT_TEMPFAIL",
    "FAST_BACKOFF",
    "MAX_BACKOFF",
    "RETRY_BUDGET",
    "TERMINAL_CODES",
    "TRANSIENT_CODES",
    "TransientRefusal",
    "backend_restarting",
    "jittered",
    "next_delay",
    "refusal",
    "schedule",
    "server_unreachable",
]

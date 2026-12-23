"""What a tunnel is asked to be, and what the server made of it."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TunnelConfig:
    protocol: str
    local_port: int
    name: str | None = None
    auth: str | None = None
    remote_port: int | None = None
    subdomain: str | None = None
    spa: bool = False
    path: str | None = None
    hostname: str | None = None
    inspect: bool = True


@dataclass
class Tunnel:
    id: str
    url: str
    protocol: str
    config: TunnelConfig
    tunnel_id: str = ""
    subdomain: str | None = None
    path: str | None = None


__all__ = ["Tunnel", "TunnelConfig"]

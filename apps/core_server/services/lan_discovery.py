"""Signed zero-IP UDP LAN auto-discovery responder & host IPv4 enumeration."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import time
from contextlib import suppress
from typing import Any

import structlog

from core_server.config import Settings

DISCOVERY_MAGIC = "AFS_SULUR_DISCOVER_V1"
DISCOVERY_REPLY_MAGIC = "AFS_SULUR_SERVER_HERE_V1"
_logger = structlog.get_logger(__name__)


def list_local_lan_ipv4s() -> list[str]:
    """Discover active private/link-local IPv4 addresses on this host without internet calls."""
    found: list[str] = []

    def _add_candidate(raw_ip: str) -> None:
        cleaned = raw_ip.strip()
        if not cleaned or cleaned in found:
            return
        try:
            ip_obj = ipaddress.ip_address(cleaned)
        except ValueError:
            return
        if (
            ip_obj.version != 4
            or ip_obj.is_loopback
            or ip_obj.is_unspecified
            or ip_obj.is_multicast
        ):
            return
        if ip_obj.is_private or ip_obj.is_link_local:
            found.append(str(ip_obj))

    with suppress(OSError):
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _add_candidate(str(info[4][0]))

    # Probe local routing table toward RFC1918 addresses without transmitting packets.
    for probe_target in ("192.168.137.1", "10.43.0.1", "192.168.10.1", "172.16.0.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe_target, 9))
            _add_candidate(str(sock.getsockname()[0]))
        except OSError:
            pass
        finally:
            sock.close()

    return found


def _canonical_discovery_bytes(payload: dict[str, Any]) -> bytes:
    unsigned = {k: v for k, v in payload.items() if k != "hmac_sig"}
    return json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_signed_discovery_reply(
    settings: Settings,
    *,
    nonce: str | None = None,
    active_version: str | None = None,
) -> dict[str, Any]:
    """Construct an HMAC-SHA256 authenticated LAN discovery announcement."""
    lan_ips = list_local_lan_ipv4s()
    payload: dict[str, Any] = {
        "magic": DISCOVERY_REPLY_MAGIC,
        "station_code": settings.STATION_CODE,
        "version": active_version or settings.APP_VERSION,
        "http_port": settings.CORE_HTTP_PORT,
        "https_port": settings.CORE_HTTPS_PORT,
        "mdns_hostnames": list(settings.MDNS_HOSTNAMES),
        "lan_ipv4_addresses": lan_ips,
        "ts_unix": int(time.time()),
    }
    if nonce:
        payload["nonce"] = nonce[:64]
    sig = hmac.new(
        settings.AUTH_TOKEN_SECRET.encode("utf-8"),
        _canonical_discovery_bytes(payload),
        hashlib.sha256,
    ).hexdigest()
    payload["hmac_sig"] = sig
    return payload


def verify_discovery_reply(
    payload: dict[str, Any],
    *,
    auth_token_secret: str | None = None,
    expected_nonce: str | None = None,
    max_skew_sec: int = 120,
) -> bool:
    """Verify discovery beacon magic, freshness, optional nonce, and HMAC signature."""
    if payload.get("magic") != DISCOVERY_REPLY_MAGIC:
        return False
    if expected_nonce is not None and payload.get("nonce") != expected_nonce:
        return False
    ts_raw = payload.get("ts_unix")
    if not isinstance(ts_raw, int) or abs(int(time.time()) - ts_raw) > max_skew_sec:
        return False
    if auth_token_secret:
        sig = payload.get("hmac_sig")
        if not isinstance(sig, str) or not sig:
            return False
        expected = hmac.new(
            auth_token_secret.encode("utf-8"),
            _canonical_discovery_bytes(payload),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(sig, expected)
    return True


class _DiscoveryUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if isinstance(transport, asyncio.DatagramTransport):
            self._transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self._transport is None or len(data) > 1024:
            return
        try:
            decoded = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(decoded, dict) or decoded.get("magic") != DISCOVERY_MAGIC:
            return
        raw_nonce = decoded.get("nonce")
        nonce = str(raw_nonce)[:64] if isinstance(raw_nonce, str) and raw_nonce.strip() else None
        reply = build_signed_discovery_reply(self._settings, nonce=nonce)
        with suppress(OSError):
            self._transport.sendto(json.dumps(reply).encode("utf-8"), addr)


class LanDiscoveryResponder:
    """Lifecycle-managed UDP auto-discovery responder listening across all LAN interfaces."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._transport: asyncio.DatagramTransport | None = None

    @property
    def bound_port(self) -> int | None:
        if self._transport is None:
            return None
        sock = self._transport.get_extra_info("socket")
        if sock is None:
            return None
        with suppress(OSError):
            addr = sock.getsockname()
            if isinstance(addr, tuple) and len(addr) >= 2:
                return int(addr[1])
        return None

    async def start(self) -> None:
        """Bind UDP discovery listener on INADDR_ANY so workstations auto-locate Core Server."""
        if self._transport is not None:
            return
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", self._settings.LAN_DISCOVERY_PORT))
            sock.setblocking(False)
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _DiscoveryUdpProtocol(self._settings),
                sock=sock,
            )
            self._transport = transport
            _logger.info(
                "lan_discovery_responder_started",
                port=self.bound_port,
                mdns_hostnames=self._settings.MDNS_HOSTNAMES,
            )
        except OSError as exc:
            sock.close()
            _logger.warning(
                "lan_discovery_responder_bind_skipped",
                port=self._settings.LAN_DISCOVERY_PORT,
                detail=str(exc),
            )

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

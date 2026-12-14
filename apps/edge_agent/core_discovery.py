"""Automatic zero-IP Core Server discovery (mDNS + signed UDP LAN beacon) for edge_agent."""

from __future__ import annotations

import asyncio
import json
import os
import socket
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import structlog

from core_server.logging_guard import scrub_value
from core_server.services.lan_discovery import DISCOVERY_MAGIC, verify_discovery_reply
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from shared_contracts.schemas import validate_local_only_target_url

_logger = structlog.get_logger(__name__)


async def probe_udp_core_discovery(
    *,
    discovery_port: int,
    auth_token_secret: str | None,
    timeout_sec: float = 0.75,
    probe_targets: tuple[str, ...] = ("255.255.255.255", "127.0.0.1"),
) -> list[str]:
    """Broadcast a signed UDP discovery probe and return candidate Core Server base URLs."""
    nonce = uuid4().hex[:16]
    packet = json.dumps({"magic": DISCOVERY_MAGIC, "nonce": nonce}).encode("utf-8")
    discovered: list[str] = []

    def _sync_probe() -> list[dict[str, Any]]:
        replies: list[dict[str, Any]] = []
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(timeout_sec)
            for target_host in probe_targets:
                with suppress(OSError):
                    sock.sendto(packet, (target_host, discovery_port))
            while True:
                try:
                    raw_data, _ = sock.recvfrom(4096)
                except (TimeoutError, OSError):
                    break
                with suppress(UnicodeDecodeError, ValueError):
                    parsed = json.loads(raw_data.decode("utf-8"))
                    if isinstance(parsed, dict) and verify_discovery_reply(
                        parsed,
                        auth_token_secret=auth_token_secret,
                        expected_nonce=nonce,
                    ):
                        replies.append(parsed)
                        break
        finally:
            sock.close()
        return replies

    replies = await asyncio.to_thread(_sync_probe)
    for rep in replies:
        http_port = int(rep.get("http_port") or 8000)
        for ip_addr in rep.get("lan_ipv4_addresses") or []:
            if isinstance(ip_addr, str) and ip_addr.strip():
                candidate = f"http://{ip_addr.strip()}:{http_port}"
                if candidate not in discovered:
                    discovered.append(candidate)
        for mdns_host in rep.get("mdns_hostnames") or []:
            if isinstance(mdns_host, str) and mdns_host.strip():
                candidate = f"http://{mdns_host.strip()}:{http_port}"
                if candidate not in discovered:
                    discovered.append(candidate)
    return discovered


class CoreServerResolver:
    """Maintains active Core Server base URL with automatic LAN failover & Caddy sync."""

    def __init__(self, *, settings: EdgeSettings, store: EdgeStore) -> None:
        self._settings = settings
        self._store = store
        self._active_url = settings.CORE_SERVER_URL.rstrip("/")
        self._discovered_url: str | None = None
        self._lock = asyncio.Lock()

    @property
    def active_url(self) -> str:
        """Current active Core Server URL used by sync worker and upstream bridge."""
        return self._active_url

    @property
    def discovered_url(self) -> str | None:
        """Most recently auto-discovered Core Server URL, if any."""
        return self._discovered_url

    async def load_persisted(self) -> str:
        """Load persisted resolved Core Server URL from local EdgeStore if available."""
        saved = await self._store.get_local_config("resolved_core_server_url")
        if saved and saved.strip():
            with suppress(ValueError):
                normalized = validate_local_only_target_url(saved).rstrip("/")
                if not normalized.startswith("/"):
                    self._active_url = normalized
                    self._discovered_url = normalized
        return self._active_url

    async def set_manual_url(self, core_server_url: str) -> str:
        """Explicitly set and persist a local Core Server base URL."""
        normalized = validate_local_only_target_url(core_server_url).rstrip("/")
        if normalized.startswith("/"):
            raise ValueError("core_server_url must be a full http:// or https:// local URL")
        self._active_url = normalized
        self._discovered_url = normalized
        await self._store.set_local_config("resolved_core_server_url", normalized)
        await self._sync_caddy_upstream_file(normalized)
        return normalized

    async def _sync_caddy_upstream_file(self, base_url: str) -> None:
        upstream_path_str = self._settings.CADDY_UPSTREAM_FILE_PATH
        if not upstream_path_str or not upstream_path_str.strip():
            return
        parsed = urlsplit(base_url)
        if not parsed.netloc:
            return
        upstream_path = Path(upstream_path_str.strip())
        body = f"reverse_proxy {parsed.netloc}\n"

        def _write_atomic() -> None:
            upstream_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = upstream_path.with_suffix(".tmp")
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, upstream_path)

        with suppress(OSError):
            await asyncio.to_thread(_write_atomic)

    async def _probe_health(self, candidate_url: str) -> bool:
        try:
            async with httpx.AsyncClient(base_url=candidate_url, timeout=1.5) as client:
                resp = await client.get("/api/v1/system/health")
                if resp.status_code != 200:
                    return False
                data = resp.json()
                return isinstance(data, dict) and isinstance(data.get("station_code"), str)
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError):
            return False

    async def discover_and_update(
        self,
        *,
        probe_targets: tuple[str, ...] = ("255.255.255.255", "127.0.0.1"),
    ) -> str | None:
        """Probe configured, UDP-discovered, and mDNS Core Server candidates on LAN."""
        async with self._lock:
            candidates: list[str] = []

            def _add(url: str | None) -> None:
                if not url:
                    return
                cleaned = url.strip().rstrip("/")
                if cleaned and cleaned not in candidates:
                    candidates.append(cleaned)

            _add(self._active_url)
            _add(self._settings.CORE_SERVER_URL)

            udp_candidates = await probe_udp_core_discovery(
                discovery_port=self._settings.LAN_DISCOVERY_PORT,
                auth_token_secret=self._settings.AUTH_TOKEN_SECRET,
                probe_targets=probe_targets,
            )
            for item in udp_candidates:
                _add(item)

            for host in self._settings.MDNS_CANDIDATE_HOSTS:
                clean_host = host.strip()
                if clean_host:
                    _add(f"http://{clean_host}:8000")
                    _add(f"http://{clean_host}")

            for candidate in candidates:
                if await self._probe_health(candidate):
                    if candidate != self._active_url:
                        _logger.info(
                            "core_server_auto_discovered",
                            **scrub_value(
                                {
                                    "workstation_code": self._settings.WORKSTATION_CODE,
                                    "previous_url": self._active_url,
                                    "resolved_url": candidate,
                                }
                            ),
                        )
                    self._active_url = candidate
                    self._discovered_url = candidate
                    await self._store.set_local_config("resolved_core_server_url", candidate)
                    await self._sync_caddy_upstream_file(candidate)
                    return candidate
            return None

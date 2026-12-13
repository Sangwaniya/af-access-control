"""LAN IPv4 reachability probe and kernel ARP/neighbor MAC resolution helpers."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
from pathlib import Path

from shared_contracts.schemas import DeviceIpProbeResponse

_MAC_LINE_RE = re.compile(r"^([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})$")
_IP_NEIGH_RE = re.compile(
    r"lladdr\s+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})",
    re.IGNORECASE,
)
_ZERO_MAC = "00:00:00:00:00:00"
_PROBE_PORTS: tuple[int, ...] = (80, 4370, 8085, 22)


def normalize_mac(raw: str | None) -> str | None:
    """Normalize colon/hyphen MAC strings to uppercase XX:XX:XX:XX:XX:XX."""
    if raw is None:
        return None
    cleaned = raw.strip().replace("-", ":").upper()
    if _MAC_LINE_RE.fullmatch(cleaned) is None or cleaned == _ZERO_MAC:
        return None
    return cleaned


def read_proc_net_arp(
    arp_path: Path = Path("/proc/net/arp"),
) -> dict[str, tuple[str, str | None]]:
    """Parse Linux /proc/net/arp into {ip: (UPPER_MAC, interface_name)}."""
    if not arp_path.exists():
        return {}
    try:
        content = arp_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}

    entries: dict[str, tuple[str, str | None]] = {}
    lines = content.splitlines()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        ip_str = parts[0].strip()
        flags = parts[2].strip().lower()
        mac = normalize_mac(parts[3])
        iface = parts[5].strip() if len(parts) >= 6 else None
        if flags == "0x0" or mac is None:
            continue
        entries[ip_str] = (mac, iface)
    return entries


def lookup_kernel_arp_mac(
    ip_address: str,
    *,
    arp_path: Path = Path("/proc/net/arp"),
) -> tuple[str | None, str | None]:
    """Synchronously read the OS ARP table for a peer IPv4 address."""
    try:
        normalized_ip = str(ipaddress.ip_address(ip_address.strip()))
    except ValueError:
        return (None, None)
    entries = read_proc_net_arp(arp_path=arp_path)
    return entries.get(normalized_ip, (None, None))


async def _tcp_probe(ip_address: str, port: int, timeout_sec: float = 0.35) -> bool:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ip_address, port),
            timeout=timeout_sec,
        )
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        del reader
        return True
    except (OSError, TimeoutError):
        return False


async def _icmp_ping(ip_address: str) -> bool:
    cmd = (
        ["ping", "-n", "1", "-w", "600", ip_address]
        if os.name == "nt"
        else ["ping", "-c", "1", "-W", "1", ip_address]
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        rc = await asyncio.wait_for(proc.wait(), timeout=1.5)
        return rc == 0
    except (OSError, TimeoutError):
        return False


async def _ip_neigh_mac(ip_address: str) -> tuple[str | None, str | None]:
    if os.name == "nt":
        return (None, None)
    try:
        proc = await asyncio.create_subprocess_exec(
            "ip",
            "neigh",
            "show",
            ip_address,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=1.0)
    except (OSError, TimeoutError):
        return (None, None)

    text = stdout.decode("utf-8", errors="ignore").strip()
    if not text:
        return (None, None)
    mac_match = _IP_NEIGH_RE.search(text)
    mac = normalize_mac(mac_match.group(1)) if mac_match else None
    iface: str | None = None
    tokens = text.split()
    if "dev" in tokens:
        dev_idx = tokens.index("dev")
        if dev_idx + 1 < len(tokens):
            iface = tokens[dev_idx + 1]
    return (mac, iface)


async def probe_lan_ip_mac(
    ip_address: str,
    *,
    arp_path: Path = Path("/proc/net/arp"),
) -> DeviceIpProbeResponse:
    """Ping + TCP-probe a LAN IP so kernel ARP resolves, then extract its MAC address."""
    normalized_ip = str(ipaddress.ip_address(ip_address.strip()))
    ping_task = asyncio.create_task(_icmp_ping(normalized_ip))
    tcp_tasks = [asyncio.create_task(_tcp_probe(normalized_ip, port)) for port in _PROBE_PORTS]
    results = await asyncio.gather(ping_task, *tcp_tasks, return_exceptions=True)
    reachable = any(res is True for res in results)

    mac, iface = lookup_kernel_arp_mac(normalized_ip, arp_path=arp_path)
    if mac is None:
        mac, neigh_iface = await _ip_neigh_mac(normalized_ip)
        iface = iface or neigh_iface

    if mac is not None:
        detail = (
            f"Resolved MAC {mac} for {normalized_ip}"
            + (f" via {iface}" if iface else "")
            + (" (reachable)" if reachable else " (from ARP neighbor cache)")
        )
    elif reachable:
        detail = (
            f"{normalized_ip} responded on LAN, but no ARP L2 MAC entry was visible "
            "(host may be local loopback or behind a routed hop)."
        )
    else:
        detail = (
            f"No ARP MAC or ICMP/TCP response from {normalized_ip}. Ensure the device is "
            "powered on and plugged into the switch, or enter MAC manually if needed."
        )

    return DeviceIpProbeResponse(
        ip_address=normalized_ip,
        mac_address=mac,
        reachable=reachable,
        interface=iface,
        detail=detail,
    )

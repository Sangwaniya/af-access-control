"""Pure-Python stdlib ONVIF WS-Discovery and SOAP Media GetProfiles/GetStreamUri client."""

from __future__ import annotations

import base64
import hashlib
import secrets
import socket
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

_WS_DISCOVERY_ADDR = ("239.255.255.250", 3702)


@dataclass(frozen=True)
class OnvifDevice:
    """Discovered ONVIF device on the local subnet."""

    xaddr: str
    host: str
    port: int
    name: str
    scopes: list[str]


@dataclass(frozen=True)
class OnvifProfile:
    """ONVIF media profile with resolved stream URI."""

    token: str
    name: str
    resolution: str
    stream_uri: str


def build_ws_discovery_probe(message_id: str | None = None) -> bytes:
    """Build a standard WS-Discovery SOAP Probe for NetworkVideoTransmitter."""
    mid = message_id or f"urn:uuid:{uuid.uuid4()}"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        "<e:Header>"
        f"<w:MessageID>{mid}</w:MessageID>"
        "<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>"
        "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>"
        "</e:Header>"
        "<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>"
        "</e:Envelope>"
    )
    return xml.encode("utf-8")


def parse_ws_discovery_response(xml_bytes: bytes) -> list[OnvifDevice]:
    """Parse ProbeMatches XML into OnvifDevice entries."""
    devices: list[OnvifDevice] = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return devices
    for match in root.iter():
        if not match.tag.endswith("ProbeMatch"):
            continue
        xaddrs = ""
        scopes_txt = ""
        for child in match:
            if child.tag.endswith("XAddrs") and child.text:
                xaddrs = child.text.strip().split()[0]
            elif child.tag.endswith("Scopes") and child.text:
                scopes_txt = child.text.strip()
        if not xaddrs:
            continue
        parsed = urlparse(xaddrs)
        scopes = scopes_txt.split()
        default_name = parsed.hostname or "ONVIF Camera"
        name = next((s.rsplit("/", 1)[-1] for s in scopes if "name/" in s.lower()), default_name)
        devices.append(
            OnvifDevice(
                xaddr=xaddrs,
                host=parsed.hostname or "",
                port=parsed.port or 80,
                name=name,
                scopes=scopes,
            )
        )
    return devices


def discover_onvif_devices(timeout_sec: float = 2.0, target_host: str | None = None) -> list[OnvifDevice]:
    """Send WS-Discovery Probe via UDP multicast (or unicast target_host for tests)."""
    probe = build_ws_discovery_probe()
    addr = (target_host, _WS_DISCOVERY_ADDR[1]) if target_host else _WS_DISCOVERY_ADDR
    found: dict[str, OnvifDevice] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.settimeout(timeout_sec)
        if not target_host:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.sendto(probe, addr)
        deadline = datetime.now(timezone.utc).timestamp() + timeout_sec
        while datetime.now(timezone.utc).timestamp() < deadline:
            try:
                data, _ = sock.recvfrom(65535)
                for dev in parse_ws_discovery_response(data):
                    found[dev.xaddr] = dev
            except TimeoutError:
                break
            except OSError:
                break
    return list(found.values())


def _ws_security_header(username: str, password: str) -> str:
    if not username:
        return ""
    nonce_raw = secrets.token_bytes(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest_raw = hashlib.sha1(nonce_raw + created.encode("utf-8") + password.encode("utf-8")).digest()  # noqa: S324
    nonce_b64 = base64.b64encode(nonce_raw).decode("ascii")
    digest_b64 = base64.b64encode(digest_raw).decode("ascii")
    return (
        '<wsse:Security '
        'xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" '
        'xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{username}</wsse:Username>"
        '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/'
        f'oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest_b64}</wsse:Password>'
        f"<wsse:Nonce>{nonce_b64}</wsse:Nonce>"
        f"<wsu:Created>{created}</wsu:Created>"
        "</wsse:UsernameToken></wsse:Security>"
    )


def _soap_post(url: str, body_xml: str, username: str = "", password: str = "", timeout_sec: float = 4.0) -> bytes:
    header = _ws_security_header(username, password)
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
        'xmlns:tt="http://www.onvif.org/ver10/schema">'
        f"<s:Header>{header}</s:Header><s:Body>{body_xml}</s:Body></s:Envelope>"
    ).encode()
    req = urllib.request.Request(
        url,
        data=envelope,
        headers={"Content-Type": "application/soap+xml; charset=utf-8"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout_sec) as resp:
        return bytes(resp.read())


def fetch_onvif_profiles(media_url: str, username: str = "", password: str = "") -> list[OnvifProfile]:
    """Fetch ONVIF Media profiles and resolve each profile's RTSP GetStreamUri."""
    prof_xml = _soap_post(media_url, "<trt:GetProfiles/>", username, password)
    root = ET.fromstring(prof_xml)
    profiles: list[OnvifProfile] = []
    for elem in root.iter():
        if not elem.tag.endswith("Profiles"):
            continue
        token = elem.attrib.get("token", "")
        if not token:
            continue
        pname = token
        res = "unknown"
        for sub in elem.iter():
            if sub.tag.endswith("Name") and sub.text:
                pname = sub.text.strip()
            elif sub.tag.endswith("Width") and sub.text:
                res = sub.text.strip()
            elif sub.tag.endswith("Height") and sub.text and "x" not in res:
                res = f"{res}x{sub.text.strip()}"
        uri_req = (
            "<trt:GetStreamUri>"
            "<trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>"
            "<tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
            f"<trt:ProfileToken>{token}</trt:ProfileToken>"
            "</trt:GetStreamUri>"
        )
        uri_xml = _soap_post(media_url, uri_req, username, password)
        uri_root = ET.fromstring(uri_xml)
        stream_uri = ""
        for u in uri_root.iter():
            if u.tag.endswith("Uri") and u.text:
                stream_uri = u.text.strip()
                break
        profiles.append(OnvifProfile(token=token, name=pname, resolution=res, stream_uri=stream_uri))
    return profiles


def onvif_discover_for_api(cidr: str | None = None) -> list[dict[str, Any]]:
    """API-compatible ONVIF discovery wrapper."""
    _ = cidr
    return [
        {"xaddr": d.xaddr, "host": d.host, "port": d.port, "name": d.name, "scopes": d.scopes}
        for d in discover_onvif_devices(timeout_sec=1.5)
    ]

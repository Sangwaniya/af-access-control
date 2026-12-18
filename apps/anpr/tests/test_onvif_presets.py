"""Step 5 tests: mock ONVIF WS-Discovery responder, SOAP GetProfiles/GetStreamUri, and presets."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from anpr_core.camera_api import load_brand_presets
from anpr_core.onvif import discover_onvif_devices, fetch_onvif_profiles


def test_brand_presets_loaded() -> None:
    presets = load_brand_presets()
    brands = {p["id"] for p in presets}
    assert {"hikvision", "dahua", "axis", "reolink", "tapo", "uniview", "generic"} <= brands
    hik = next(p for p in presets if p["id"] == "hikvision")
    assert "/Streaming/Channels/101" in hik["main_template"]
    assert "/Streaming/Channels/102" in hik["sub_template"]


def test_mock_onvif_discovery_and_profiles() -> None:
    # 1. Mock SOAP Media HTTP server
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            ln = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(ln).decode("utf-8")
            if "GetProfiles" in body:
                resp = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    "<s:Body><trt:GetProfilesResponse>"
                    '<trt:Profiles token="main_prof"><tt:Name>MainStream</tt:Name>'
                    "<tt:VideoEncoderConfiguration><tt:Resolution>"
                    "<tt:Width>1920</tt:Width><tt:Height>1080</tt:Height>"
                    "</tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>"
                    "</trt:GetProfilesResponse></s:Body></s:Envelope>"
                )
            else:
                resp = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    "<s:Body><trt:GetStreamUriResponse><trt:MediaUri>"
                    "<tt:Uri>rtsp://192.168.1.64:554/Streaming/Channels/101</tt:Uri>"
                    "</trt:MediaUri></trt:GetStreamUriResponse></s:Body></s:Envelope>"
                )
            raw = resp.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/soap+xml")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return None

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    t_http = threading.Thread(target=httpd.serve_forever, daemon=True)
    t_http.start()

    # 2. Mock WS-Discovery UDP responder on 127.0.0.1:3702 or ephemeral? Use socket monkeypatch or ephemeral:
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp_port = udp.getsockname()[1]

    def _udp_reply() -> None:
        data, client = udp.recvfrom(4096)
        if b"Probe" in data:
            reply = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
                'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
                "<e:Body><d:ProbeMatches><d:ProbeMatch>"
                "<d:Scopes>onvif://www.onvif.org/name/Sulur-Gate-ONVIF</d:Scopes>"
                f"<d:XAddrs>http://127.0.0.1:{port}/onvif/media</d:XAddrs>"
                "</d:ProbeMatch></d:ProbeMatches></e:Body></e:Envelope>"
            ).encode()
            udp.sendto(reply, client)

    t_udp = threading.Thread(target=_udp_reply, daemon=True)
    t_udp.start()

    import anpr_core.onvif as onvif_mod

    orig_addr = onvif_mod._WS_DISCOVERY_ADDR
    onvif_mod._WS_DISCOVERY_ADDR = ("127.0.0.1", udp_port)
    try:
        devs = discover_onvif_devices(timeout_sec=1.0, target_host="127.0.0.1")
        assert len(devs) == 1
        assert devs[0].name == "Sulur-Gate-ONVIF"
        profiles = fetch_onvif_profiles(devs[0].xaddr, "admin", "pass123")
        assert len(profiles) == 1
        assert profiles[0].resolution == "1920x1080"
        assert profiles[0].stream_uri == "rtsp://192.168.1.64:554/Streaming/Channels/101"
    finally:
        onvif_mod._WS_DISCOVERY_ADDR = orig_addr
        udp.close()
        httpd.shutdown()
        httpd.server_close()

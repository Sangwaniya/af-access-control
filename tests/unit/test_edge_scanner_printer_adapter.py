"""Unit tests for Workstation USB/eSCL Scanner & CUPS/Windows Printer Adapter."""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from core_server.security.auth_rbac import TokenService
from edge_agent.config import EdgeSettings
from edge_agent.hardware.qr_reader_adapter import EdgeHardwareDisabledError
from edge_agent.hardware.scanner_printer_adapter import (
    ScannerPrinterUnavailableError,
    ScannerPrinterValidationError,
    WorkstationScannerPrinterAdapter,
    validate_printer_name,
    validate_scanner_device_id,
    wrap_image_bytes_as_pdf,
)
from edge_agent.main import create_edge_app
from shared_contracts.enums import EdgeHardwareDeviceState, SystemRole
from shared_contracts.schemas import (
    EdgeDocumentPrintRequest,
    EdgeDocumentScanRequest,
)

_TEST_SIGNING_KEY = "-".join(["scanner", "printer", "unit", "test", "hmac", "key", "32ch!"])
_TEST_AES_B64 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _build_minimal_jpeg(width: int = 16, height: int = 12) -> bytes:
    """Build minimal valid JPEG bytes containing a SOF0 header for PDF wrapping tests."""
    sof0_payload = (
        struct.pack(">BHHB", 8, height, width, 3)
        + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    )
    return (
        b"\xff\xd8"
        b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + b"\xff\xc0"
        + struct.pack(">H", len(sof0_payload) + 2)
        + sof0_payload
        + b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00\x00"
        + b"\xff\xd9"
    )


def _build_minimal_png(width: int = 4, height: int = 4) -> bytes:
    """Build minimal valid 8-bit RGB PNG bytes for fallback PDF packaging tests."""

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + (b"\x10\x80\xf0" * width) for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


class _MockLinuxScannerPrinterRunner:
    def __init__(
        self,
        *,
        scanimage_stdout: str = (
            "airscan:escl:HP Smart Tank 520_540 series:http://localhost:60000/eSCL/"
            "|HP|Smart Tank 520_540 series|eSCL\n"
        ),
        lpstat_p_stdout: str = (
            "printer HP_Smart_Tank_520_540_series is idle.  enabled since Mon 15 Dec 2026\n"
            "system default destination: HP_Smart_Tank_520_540_series\n"
        ),
        lpstat_v_stdout: str = (
            "device for HP_Smart_Tank_520_540_series: ipp://localhost:60000/ipp/print\n"
        ),
        scan_payload_jpeg: bytes | None = None,
        scan_payload_png: bytes | None = None,
        reject_jpeg_format: bool = False,
    ) -> None:
        self.calls: list[tuple[str, list[str], dict[str, str]]] = []
        self.scanimage_stdout = scanimage_stdout
        self.lpstat_p_stdout = lpstat_p_stdout
        self.lpstat_v_stdout = lpstat_v_stdout
        self.scan_payload_jpeg = (
            scan_payload_jpeg if scan_payload_jpeg is not None else _build_minimal_jpeg()
        )
        self.scan_payload_png = (
            scan_payload_png if scan_payload_png is not None else _build_minimal_png()
        )
        self.reject_jpeg_format = reject_jpeg_format
        self.printed_files: list[bytes] = []

    async def run(
        self,
        executable: str,
        args: Sequence[str],
        *,
        timeout_sec: float,
        env_overrides: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes, bytes]:
        del timeout_sec
        arg_list = list(args)
        self.calls.append((executable, arg_list, dict(env_overrides or {})))

        if executable == "scanimage":
            if arg_list[:1] == ["-f"]:
                return (0, self.scanimage_stdout.encode("utf-8"), b"")
            if "--format=jpeg" in arg_list and self.reject_jpeg_format:
                return (1, b"", b"scanimage: invalid value for --format: jpeg")
            out_idx = arg_list.index("-o") + 1
            out_path = Path(arg_list[out_idx])
            payload = (
                self.scan_payload_png
                if "--format=png" in arg_list
                else self.scan_payload_jpeg
            )
            await asyncio.to_thread(out_path.write_bytes, payload)
            return (0, b"", b"")

        if executable == "lpstat":
            if arg_list == ["-p", "-d"]:
                return (0, self.lpstat_p_stdout.encode("utf-8"), b"")
            if arg_list == ["-v"]:
                return (0, self.lpstat_v_stdout.encode("utf-8"), b"")

        if executable == "lp":
            in_path = Path(arg_list[-1])
            data = await asyncio.to_thread(in_path.read_bytes)
            self.printed_files.append(data)
            return (0, b"request id is HP_Smart_Tank_520_540_series-42 (1 file(s))\n", b"")

        raise AssertionError(f"Unexpected executable call: {executable} {arg_list}")


def test_validation_blocks_option_and_shell_injection() -> None:
    assert validate_scanner_device_id(
        "airscan:escl:HP Smart Tank 520:http://localhost:60000/eSCL/"
    ).startswith("airscan:")
    assert validate_printer_name("HP_Smart_Tank_520_540_series") == "HP_Smart_Tank_520_540_series"

    for bad in ("-rf", "dev;rm -rf /", "dev|cat", "dev$(id)", "dev\nid"):
        with pytest.raises(ScannerPrinterValidationError):
            validate_scanner_device_id(bad)
        with pytest.raises(ScannerPrinterValidationError):
            validate_printer_name(bad)


def test_pdf_wrapper_embeds_jpeg_and_png_cleanly() -> None:
    jpeg_pdf = wrap_image_bytes_as_pdf(_build_minimal_jpeg(320, 240), "image/jpeg")
    assert jpeg_pdf.startswith(b"%PDF-1.4")
    assert b"/Filter /DCTDecode" in jpeg_pdf
    assert b"/Width 320 /Height 240" in jpeg_pdf
    assert jpeg_pdf.rstrip().endswith(b"%%EOF")

    png_pdf = wrap_image_bytes_as_pdf(_build_minimal_png(12, 8), "image/png")
    assert png_pdf.startswith(b"%PDF-1.4")
    assert b"/Filter /FlateDecode" in png_pdf
    assert b"/Width 12 /Height 8" in png_pdf
    assert png_pdf.rstrip().endswith(b"%%EOF")


async def test_linux_sane_and_cups_probe_scan_and_print_flow() -> None:
    runner = _MockLinuxScannerPrinterRunner()
    adapter = WorkstationScannerPrinterAdapter(platform_name="linux", runner=runner)

    scan_status = await adapter.probe_scanners(force_refresh=True)
    assert scan_status.enabled is True
    assert scan_status.state is EdgeHardwareDeviceState.CONNECTED_READY
    assert len(scan_status.devices) == 1
    assert scan_status.devices[0].backend == "ESCL"
    assert "HP" in scan_status.devices[0].display_name

    print_status = await adapter.probe_printers(force_refresh=True)
    assert print_status.enabled is True
    assert print_status.state is EdgeHardwareDeviceState.CONNECTED_READY
    assert print_status.default_printer_name == "HP_Smart_Tank_520_540_series"
    assert print_status.printers[0].port_or_uri == "ipp://localhost:60000/ipp/print"

    # Scan JPEG & PDF
    scanned_jpg = await adapter.scan_document(
        EdgeDocumentScanRequest(dpi=300, color_mode="COLOR", output_format="JPEG")
    )
    assert scanned_jpg.mime_type == "image/jpeg"
    assert scanned_jpg.filename.endswith(".jpg")
    assert base64.b64decode(scanned_jpg.content_b64).startswith(b"\xff\xd8")

    scanned_pdf = await adapter.scan_document(
        EdgeDocumentScanRequest(dpi=200, color_mode="GRAY", output_format="PDF")
    )
    assert scanned_pdf.mime_type == "application/pdf"
    assert scanned_pdf.filename.endswith(".pdf")
    assert base64.b64decode(scanned_pdf.content_b64).startswith(b"%PDF-1.4")

    # Print rendered pass PNG via CUPS lp
    png_bytes = _build_minimal_png(20, 10)
    print_res = await adapter.print_document(
        EdgeDocumentPrintRequest(
            job_title="Pass IAF-1001",
            mime_type="image/png",
            content_b64=base64.b64encode(png_bytes).decode("ascii"),
            copies=2,
            page_size="A4",
        )
    )
    assert print_res.printer_name == "HP_Smart_Tank_520_540_series"
    assert print_res.job_id == "HP_Smart_Tank_520_540_series-42"
    assert print_res.copies == 2
    assert runner.printed_files == [png_bytes]


async def test_linux_sane_falls_back_to_png_when_jpeg_unsupported() -> None:
    runner = _MockLinuxScannerPrinterRunner(reject_jpeg_format=True)
    adapter = WorkstationScannerPrinterAdapter(platform_name="linux", runner=runner)

    res = await adapter.scan_document(EdgeDocumentScanRequest(output_format="JPEG"))
    assert res.mime_type == "image/png"
    assert res.filename.endswith(".png")
    assert base64.b64decode(res.content_b64).startswith(b"\x89PNG")


async def test_windows_wia_and_print_document_probe_and_scan() -> None:
    class _WinRunner:
        def __init__(self) -> None:
            self.envs: list[dict[str, str]] = []

        async def run(
            self,
            executable: str,
            args: Sequence[str],
            *,
            timeout_sec: float,
            env_overrides: Mapping[str, str] | None = None,
        ) -> tuple[int, bytes, bytes]:
            del timeout_sec
            assert executable == "powershell.exe"
            script = str(args[-1])
            env_map = dict(env_overrides or {})
            self.envs.append(env_map)
            if "WIA.DeviceManager" in script and "Transfer" not in script:
                payload = [
                    {
                        "device_id": r"SWD\EsclUsb\{1111-2222}",
                        "display_name": "HP Smart Tank 520_540 series",
                        "vendor": "Microsoft",
                        "model": "HP Smart Tank 520_540 series",
                    }
                ]
                return (0, json.dumps(payload).encode("utf-8"), b"")
            if "Transfer" in script:
                out_path = Path(env_map["AFS_WIA_OUT_FILE"])
                await asyncio.to_thread(out_path.write_bytes, _build_minimal_jpeg(100, 80))
                return (0, b'{"device_id":"SWD\\\\EsclUsb\\\\{1111-2222}"}', b"")
            if "InstalledPrinters" in script:
                printers = [
                    {
                        "queue_name": "HP Smart Tank 520_540 series",
                        "display_name": "HP Smart Tank 520_540 series",
                        "port_or_uri": "USB001",
                        "is_default": True,
                        "state": "IDLE",
                    }
                ]
                return (0, json.dumps(printers).encode("utf-8"), b"")
            if "PrintDocument" in script:
                is_present = await asyncio.to_thread(Path(env_map["AFS_PRINT_FILE"]).is_file)
                assert is_present
                return (0, b"", b"")
            raise AssertionError(f"Unexpected PS script: {script[:80]}")

    adapter = WorkstationScannerPrinterAdapter(platform_name="win32", runner=_WinRunner())
    scan_status = await adapter.probe_scanners(force_refresh=True)
    assert scan_status.state is EdgeHardwareDeviceState.CONNECTED_READY
    assert scan_status.devices[0].backend == "WIA"

    scanned = await adapter.scan_document(EdgeDocumentScanRequest(output_format="JPEG"))
    assert scanned.mime_type == "image/jpeg"

    printed = await adapter.print_document(
        EdgeDocumentPrintRequest(
            mime_type="image/png",
            content_b64=base64.b64encode(_build_minimal_png()).decode("ascii"),
        )
    )
    assert printed.printer_name == "HP Smart Tank 520_540 series"
    assert printed.job_id.startswith("WIN-")


async def test_edge_http_scanner_and_printer_endpoints(tmp_path: Path) -> None:
    cfg = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-PASS-01",
        ASSIGNED_GATE_ID="PASS_SECTION",
        LOCAL_DB_PATH=str(tmp_path / "edge.sqlite3"),
        MASTER_ENCRYPTION_KEY_B64=_TEST_AES_B64,
        AUTH_TOKEN_SECRET=_TEST_SIGNING_KEY,
        ENABLE_LOCAL_QR_READER=True,
        ENABLE_LOCAL_ADB_BA=False,
        ENABLE_LOCAL_ANPR=False,
        ENABLE_LOCAL_SCANNER=True,
        ENABLE_LOCAL_PRINTER=True,
    )
    runner = _MockLinuxScannerPrinterRunner()
    app = create_edge_app(settings=cfg, scanner_printer_runner=runner)
    app.state.scanner_printer_adapter._platform = "linux"
    await app.state.edge_store.initialize()

    tok_svc = TokenService(_TEST_SIGNING_KEY)
    op_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="PASS-CLK-1",
        rank="Sgt",
        full_name="Pass Clerk",
        role=SystemRole.DATA_FEEDER,
        can_approve_passes=False,
    )
    headers = {"Authorization": f"Bearer {op_tok}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8085",
    ) as client:
        caps = await client.get("/api/v1/edge/hardware/capabilities", headers=headers)
        assert caps.status_code == 200
        caps_json = caps.json()
        assert caps_json["document_scanner_enabled"] is True
        assert caps_json["document_scanner_status"] == "CONNECTED_READY"
        assert len(caps_json["document_scanner_devices"]) == 1
        assert caps_json["printer_enabled"] is True
        assert caps_json["printer_status"] == "CONNECTED_READY"
        assert caps_json["printer_devices"][0]["queue_name"] == "HP_Smart_Tank_520_540_series"

        scan_resp = await client.post(
            "/api/v1/edge/hardware/scanner/scan",
            headers=headers,
            json={"dpi": 200, "color_mode": "COLOR", "output_format": "JPEG"},
        )
        assert scan_resp.status_code == 200
        assert scan_resp.json()["mime_type"] == "image/jpeg"

        print_resp = await client.post(
            "/api/v1/edge/hardware/printer/print",
            headers=headers,
            json={
                "job_title": "Pass SUL-001",
                "mime_type": "image/png",
                "content_b64": base64.b64encode(_build_minimal_png()).decode("ascii"),
                "copies": 1,
                "page_size": "A4",
            },
        )
        assert print_resp.status_code == 200
        assert print_resp.json()["job_id"] == "HP_Smart_Tank_520_540_series-42"


async def test_scanner_disabled_and_disconnected_errors() -> None:
    disabled_adapter = WorkstationScannerPrinterAdapter(
        scanner_enabled=False,
        printer_enabled=False,
        platform_name="linux",
        runner=_MockLinuxScannerPrinterRunner(),
    )
    with pytest.raises(EdgeHardwareDisabledError):
        await disabled_adapter.scan_document(EdgeDocumentScanRequest())
    with pytest.raises(EdgeHardwareDisabledError):
        await disabled_adapter.print_document(
            EdgeDocumentPrintRequest(
                content_b64=base64.b64encode(_build_minimal_png()).decode("ascii")
            )
        )

    empty_runner = _MockLinuxScannerPrinterRunner(
        scanimage_stdout="",
        lpstat_p_stdout="",
        lpstat_v_stdout="",
    )
    disconnected_adapter = WorkstationScannerPrinterAdapter(
        platform_name="linux",
        runner=empty_runner,
    )
    with pytest.raises(ScannerPrinterUnavailableError):
        await disconnected_adapter.scan_document(EdgeDocumentScanRequest())
    with pytest.raises(ScannerPrinterUnavailableError):
        await disconnected_adapter.print_document(
            EdgeDocumentPrintRequest(
                content_b64=base64.b64encode(_build_minimal_png()).decode("ascii")
            )
        )


def test_ubuntu_provisioning_includes_sane_ipp_usb_and_cups_deps() -> None:
    laptop_ps1 = (_REPO_ROOT / "laptop_control.ps1").read_text(encoding="utf-8")
    mint_sh = (
        _REPO_ROOT / "infra" / "mint_workstation" / "provision_mint_workstation.sh"
    ).read_text(encoding="utf-8")
    udev_rules = (
        _REPO_ROOT / "infra" / "mint_workstation" / "51-afs-workstation-hardware.rules"
    ).read_text(encoding="utf-8")
    usbguard = (
        _REPO_ROOT / "infra" / "mint_workstation" / "usbguard-workstation.conf"
    ).read_text(encoding="utf-8")

    for pkg in ("cups", "cups-client", "cups-filters", "ipp-usb", "sane-utils", "sane-airscan"):
        assert pkg in laptop_ps1
        assert pkg in mint_sh
    assert "AFS_EDGE_ENABLE_LOCAL_SCANNER=true" in laptop_ps1
    assert "AFS_EDGE_ENABLE_LOCAL_PRINTER=true" in laptop_ps1
    assert 'ATTRS{bInterfaceClass}=="07"' in udev_rules
    assert "libsane_matched" in udev_rules
    assert "07:01:*" in usbguard
    assert "06:*:*" in usbguard

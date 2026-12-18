"""Workstation-local USB/eSCL document scanner & CUPS/Windows pass printer adapter.

Implements:
- Ubuntu/Linux support via SANE (`scanimage` + `ipp-usb` / `sane-airscan` / `hplip`)
  and CUPS (`lpstat`, `lp`)
- Windows support via WIA (`WIA.DeviceManager`) and `.NET PrintDocument`
- Strict input validation against command/option injection (`shell=False` always)
- Zero-dependency JPEG/PNG-to-PDF wrapper for scanned PDF attachments and pass print jobs
- Injectable `ScannerPrinterRunnerProtocol` for deterministic offline unit & integration tests
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import shutil
import struct
import sys
import tempfile
import time
import zlib
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

import structlog

from edge_agent.hardware.qr_reader_adapter import EdgeHardwareDisabledError
from shared_contracts.enums import EdgeHardwareDeviceState
from shared_contracts.schemas import (
    EdgeDocumentPrintRequest,
    EdgeDocumentPrintResponse,
    EdgeDocumentScannerStatusResponse,
    EdgeDocumentScanRequest,
    EdgeDocumentScanResponse,
    EdgePrinterDeviceItem,
    EdgePrinterStatusResponse,
    EdgeScannerDeviceItem,
)

_logger = structlog.get_logger(__name__)
_FORBIDDEN_SHELL_CHARS = frozenset(
    {";", "&", "|", "`", "$", "<", ">", "(", ")", '"', "'", "\n", "\r", "\0"}
)
_PRINTER_FORBIDDEN_CHARS = _FORBIDDEN_SHELL_CHARS | {"/", "\\"}
_SAFE_JOB_TITLE_RE = re.compile(r"[^A-Za-z0-9 ._:/#()-]+")
_CUPS_REQUEST_ID_RE = re.compile(r"request id is\s+([A-Za-z0-9_.-]+)")
_MAX_PRINT_IMAGE_BYTES = 10 * 1024 * 1024
_PROBE_CACHE_TTL_SEC = 4.0

_WINDOWS_WIA_LIST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$wia = New-Object -ComObject WIA.DeviceManager
$items = @()
foreach ($info in $wia.DeviceInfos) {
  if ($info.Type -eq 1) {
    $items += [pscustomobject]@{
      device_id = [string]$info.DeviceID
      display_name = [string]$info.Properties['Name'].Value
      vendor = [string]$info.Properties['Manufacturer'].Value
      model = [string]$info.Properties['Description'].Value
    }
  }
}
ConvertTo-Json -InputObject @($items) -Compress
"""

_WINDOWS_WIA_SCAN_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$targetId = $env:AFS_WIA_DEVICE_ID
$dpi = [int]$env:AFS_WIA_DPI
$intent = [int]$env:AFS_WIA_INTENT
$outFile = $env:AFS_WIA_OUT_FILE
$wia = New-Object -ComObject WIA.DeviceManager
$chosen = $null
foreach ($info in $wia.DeviceInfos) {
  if ($info.Type -eq 1) {
    if ([string]::IsNullOrWhiteSpace($targetId) -or ([string]$info.DeviceID -eq $targetId)) {
      $chosen = $info
      break
    }
  }
}
if ($null -eq $chosen) { throw 'No matching WIA scanner device found' }
$dev = $chosen.Connect()
$item = $dev.Items[1]
foreach ($propId in @(6147, 6148)) {
  try { $item.Properties.Item($propId).Value = $dpi } catch {}
}
try { $item.Properties.Item(6146).Value = $intent } catch {}
$img = $item.Transfer('{B96B3CAE-0728-11D3-9D7B-0000F81EF32E}')
if (Test-Path $outFile) { Remove-Item $outFile -Force }
$img.SaveFile($outFile)
[pscustomobject]@{
  device_id = [string]$chosen.DeviceID
  display_name = [string]$chosen.Properties['Name'].Value
} | ConvertTo-Json -Compress
"""

_WINDOWS_PRINTER_LIST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$defaultName = (New-Object System.Drawing.Printing.PrintDocument).PrinterSettings.PrinterName
$rows = @()
try {
  $cimPrinters = Get-Printer -ErrorAction Stop
  foreach ($p in $cimPrinters) {
    $rows += [pscustomobject]@{
      queue_name = [string]$p.Name
      display_name = [string]$p.Name
      port_or_uri = [string]$p.PortName
      is_default = ([string]$p.Name -eq [string]$defaultName)
      state = if ([string]$p.PrinterStatus -eq 'Normal') {
        'IDLE'
      } elseif ([string]$p.PrinterStatus -eq 'Printing') {
        'PRINTING'
      } else { 'UNKNOWN' }
    }
  }
} catch {
  foreach ($name in [System.Drawing.Printing.PrinterSettings]::InstalledPrinters) {
    $rows += [pscustomobject]@{
      queue_name = [string]$name
      display_name = [string]$name
      port_or_uri = $null
      is_default = ([string]$name -eq [string]$defaultName)
      state = 'IDLE'
    }
  }
}
ConvertTo-Json -InputObject @($rows) -Compress
"""

_WINDOWS_PRINTER_PRINT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$printerName = $env:AFS_PRINT_PRINTER
$imgPath = $env:AFS_PRINT_FILE
$jobTitle = $env:AFS_PRINT_TITLE
$copies = [int]$env:AFS_PRINT_COPIES
$img = [System.Drawing.Image]::FromFile($imgPath)
try {
  $doc = New-Object System.Drawing.Printing.PrintDocument
  $doc.PrinterSettings.PrinterName = $printerName
  if (-not $doc.PrinterSettings.IsValid) { throw "Invalid printer: $printerName" }
  $doc.PrinterSettings.Copies = [int16][Math]::Max(1, [Math]::Min(20, $copies))
  $doc.DocumentName = $jobTitle
  $doc.add_PrintPage({
    param($sender, $e)
    $bounds = $e.MarginBounds
    if ($bounds.Width -le 0 -or $bounds.Height -le 0) { $bounds = $e.PageBounds }
    $ratio = [Math]::Min($bounds.Width / $img.Width, $bounds.Height / $img.Height)
    $drawW = [int][Math]::Max(1, $img.Width * $ratio)
    $drawH = [int][Math]::Max(1, $img.Height * $ratio)
    $drawX = [int]($bounds.X + (($bounds.Width - $drawW) / 2))
    $drawY = [int]($bounds.Y + (($bounds.Height - $drawH) / 2))
    $e.Graphics.DrawImage($img, $drawX, $drawY, $drawW, $drawH)
    $e.HasMorePages = $false
  })
  $doc.Print()
} finally {
  $img.Dispose()
}
"""


class ScannerPrinterValidationError(ValueError):
    """Raised when a scanner device ID, printer queue, or payload fails validation."""


class ScannerPrinterCommandError(RuntimeError):
    """Raised when SANE/CUPS/WIA/PrintDocument execution fails or times out."""


class ScannerPrinterUnavailableError(RuntimeError):
    """Raised when no USB/eSCL scanner or printer is connected on this workstation."""


def _validate_executable_name(binary: str, field_name: str) -> str:
    cleaned = binary.strip()
    if not cleaned or any(ch in _FORBIDDEN_SHELL_CHARS for ch in cleaned):
        raise ScannerPrinterValidationError(f"Unsafe {field_name} binary path: {binary!r}")
    return cleaned


def validate_scanner_device_id(device_id: str) -> str:
    """Validate SANE/eSCL/WIA scanner identifier without allowing shell/option injection."""
    cleaned = device_id.strip()
    if not cleaned or len(cleaned) > 256:
        raise ScannerPrinterValidationError("Scanner device_id must be 1..256 characters")
    if cleaned.startswith("-"):
        raise ScannerPrinterValidationError("Scanner device_id must not begin with '-'")
    if any(ch in _FORBIDDEN_SHELL_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ScannerPrinterValidationError(
            f"Unsafe characters in scanner device_id: {device_id!r}"
        )
    return cleaned


def validate_printer_name(printer_name: str) -> str:
    """Validate CUPS/Windows printer queue name without allowing shell/option injection."""
    cleaned = printer_name.strip()
    if not cleaned or len(cleaned) > 256:
        raise ScannerPrinterValidationError("Printer name must be 1..256 characters")
    if cleaned.startswith("-"):
        raise ScannerPrinterValidationError("Printer name must not begin with '-'")
    if any(ch in _PRINTER_FORBIDDEN_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ScannerPrinterValidationError(f"Unsafe characters in printer_name: {printer_name!r}")
    return cleaned


def sanitize_job_title(job_title: str) -> str:
    """Return an ASCII-safe print spool job title that cannot start with '-'."""
    cleaned = _SAFE_JOB_TITLE_RE.sub("-", job_title.strip()).strip(" -")
    return (cleaned or "Trident Station Pass")[:128]


def _extract_jpeg_dimensions(jpeg_bytes: bytes) -> tuple[int, int, int]:
    """Return (width, height, components) from JPEG SOF marker."""
    if len(jpeg_bytes) < 4 or jpeg_bytes[:2] != b"\xff\xd8":
        raise ScannerPrinterCommandError("Scanned payload is not a valid JPEG image")
    idx = 2
    n = len(jpeg_bytes)
    while idx + 3 < n:
        if jpeg_bytes[idx] != 0xFF:
            idx += 1
            continue
        while idx < n and jpeg_bytes[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = jpeg_bytes[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", jpeg_bytes[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
            if seg_len >= 8:
                height, width, comps = struct.unpack(">HHB", jpeg_bytes[idx + 3 : idx + 8])
                if width > 0 and height > 0 and comps in (1, 3, 4):
                    return width, height, comps
        idx += seg_len
    raise ScannerPrinterCommandError("Unable to read JPEG dimensions for PDF packaging")


def _png_paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _extract_png_rgb_stream(png_bytes: bytes) -> tuple[int, int, int, bytes]:
    """Decode an 8-bit PNG into raw compressed RGB/Gray zlib stream for PDF XObject."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ScannerPrinterCommandError("Scanned payload is not a valid PNG image")
    pos = 8
    width = height = bit_depth = color_type = 0
    idat_chunks: list[bytes] = []
    while pos + 8 <= len(png_bytes):
        chunk_len = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        chunk_type = png_bytes[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + chunk_len
        if data_end + 4 > len(png_bytes):
            break
        chunk_data = png_bytes[data_start:data_end]
        if chunk_type == b"IHDR" and len(chunk_data) >= 13:
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk_data[:10])
        elif chunk_type == b"IDAT":
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            break
        pos = data_end + 4

    if width <= 0 or height <= 0 or bit_depth != 8 or color_type not in (0, 2, 6):
        raise ScannerPrinterCommandError("Unsupported PNG bit depth/color type for PDF packaging")
    bpp = 1 if color_type == 0 else (3 if color_type == 2 else 4)
    raw = zlib.decompress(b"".join(idat_chunks))
    stride = width * bpp
    expected_len = height * (1 + stride)
    if len(raw) < expected_len:
        raise ScannerPrinterCommandError("Truncated PNG scanline data")

    unfiltered = bytearray(height * stride)
    prev_row = bytearray(stride)
    for row_idx in range(height):
        src_off = row_idx * (1 + stride)
        flt = raw[src_off]
        row = bytearray(raw[src_off + 1 : src_off + 1 + stride])
        for i in range(stride):
            left = row[i - bpp] if i >= bpp else 0
            up = prev_row[i]
            up_left = prev_row[i - bpp] if i >= bpp else 0
            if flt == 1:
                row[i] = (row[i] + left) & 0xFF
            elif flt == 2:
                row[i] = (row[i] + up) & 0xFF
            elif flt == 3:
                row[i] = (row[i] + ((left + up) >> 1)) & 0xFF
            elif flt == 4:
                row[i] = (row[i] + _png_paeth(left, up, up_left)) & 0xFF
        unfiltered[row_idx * stride : (row_idx + 1) * stride] = row
        prev_row = row

    if color_type == 6:
        # Composite RGBA onto white background so PDF XObject stays pure DeviceRGB.
        rgb = bytearray(width * height * 3)
        for px in range(width * height):
            r = unfiltered[px * 4]
            g = unfiltered[px * 4 + 1]
            b = unfiltered[px * 4 + 2]
            a = unfiltered[px * 4 + 3]
            inv = 255 - a
            rgb[px * 3] = (r * a + 255 * inv) // 255
            rgb[px * 3 + 1] = (g * a + 255 * inv) // 255
            rgb[px * 3 + 2] = (b * a + 255 * inv) // 255
        return width, height, 3, zlib.compress(bytes(rgb), level=6)
    return width, height, bpp, zlib.compress(bytes(unfiltered), level=6)


def wrap_image_bytes_as_pdf(
    image_bytes: bytes, mime_type: Literal["image/jpeg", "image/png"]
) -> bytes:
    """Package a scanned JPEG or PNG image into a valid single-page A4 PDF."""
    if mime_type == "image/jpeg":
        width, height, comps = _extract_jpeg_dimensions(image_bytes)
        color_space = (
            "/DeviceGray"
            if comps == 1
            else ("/DeviceCMYK" if comps == 4 else "/DeviceRGB")
        )
        filter_line = "/Filter /DCTDecode"
        img_stream = image_bytes
    else:
        width, height, comps, img_stream = _extract_png_rgb_stream(image_bytes)
        color_space = "/DeviceGray" if comps == 1 else "/DeviceRGB"
        filter_line = "/Filter /FlateDecode"

    page_w, page_h = 595.28, 841.89  # A4 in PDF points
    margin = 18.0
    scale = min((page_w - 2 * margin) / width, (page_h - 2 * margin) / height)
    draw_w = width * scale
    draw_h = height * scale
    draw_x = (page_w - draw_w) / 2.0
    draw_y = (page_h - draw_h) / 2.0
    content_bytes = (
        f"q\n{draw_w:.2f} 0 0 {draw_h:.2f} {draw_x:.2f} {draw_y:.2f} cm\n/Im0 Do\nQ\n"
    ).encode("ascii")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w:.2f} {page_h:.2f}] "
            "/Resources << /XObject << /Im0 5 0 R >> >> /Contents 4 0 R >>\nendobj\n"
        ).encode("ascii"),
        (
            f"4 0 obj\n<< /Length {len(content_bytes)} >>\nstream\n".encode("ascii")
            + content_bytes
            + b"endstream\nendobj\n"
        ),
        (
            f"5 0 obj\n<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
            f"/ColorSpace {color_space} /BitsPerComponent 8 {filter_line} "
            f"/Length {len(img_stream)} >>\nstream\n".encode("ascii")
            + img_stream
            + b"\nendstream\nendobj\n"
        ),
    ]

    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(pdf)


class ScannerPrinterRunnerProtocol(Protocol):
    """Injectable async command runner executing OS scanner/printer tools without a shell."""

    async def run(
        self,
        executable: str,
        args: Sequence[str],
        *,
        timeout_sec: float,
        env_overrides: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes, bytes]:
        """Execute `executable <args>` and return (returncode, stdout_bytes, stderr_bytes)."""
        ...


class SubprocessScannerPrinterRunner:
    """Production async subprocess runner using `asyncio.create_subprocess_exec` (`shell=False`)."""

    async def run(
        self,
        executable: str,
        args: Sequence[str],
        *,
        timeout_sec: float,
        env_overrides: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes, bytes]:
        import os

        resolved = shutil.which(executable) or executable
        env: dict[str, str] | None = None
        if env_overrides:
            env = dict(os.environ)
            env.update(env_overrides)
        try:
            proc = await asyncio.create_subprocess_exec(
                resolved,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except FileNotFoundError as exc:
            raise ScannerPrinterCommandError(
                f"Required system utility not found: {executable}"
            ) from exc
        except OSError as exc:
            raise ScannerPrinterCommandError(f"Failed starting {executable}: {exc}") from exc

        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except TimeoutError as exc:
            with suppress(ProcessLookupError):
                proc.kill()
                await proc.wait()
            raise ScannerPrinterCommandError(
                f"{executable} timed out after {timeout_sec:.1f}s"
            ) from exc
        return int(proc.returncode or 0), stdout_b, stderr_b


def _infer_linux_scanner_backend(device_id: str) -> Literal["SANE", "ESCL"]:
    lowered = device_id.lower()
    if any(tok in lowered for tok in ("escl", "airscan", "wsd")):
        return "ESCL"
    return "SANE"


def _parse_linux_scanimage_lines(stdout_text: str) -> list[EdgeScannerDeviceItem]:
    items: list[EdgeScannerDeviceItem] = []
    seen_ids: set[str] = set()
    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line or "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|", 3)]
        device_id = parts[0]
        if not device_id or device_id in seen_ids:
            continue
        vendor = parts[1] if len(parts) > 1 and parts[1] else None
        model = parts[2] if len(parts) > 2 and parts[2] else None
        display = " ".join(p for p in (vendor, model) if p).strip() or device_id
        seen_ids.add(device_id)
        items.append(
            EdgeScannerDeviceItem(
                device_id=device_id[:256],
                display_name=display[:256],
                vendor=vendor,
                model=model,
                backend=_infer_linux_scanner_backend(device_id),
                is_ready=True,
            )
        )
    return items


def _parse_linux_lpstat(
    lpstat_p_text: str, lpstat_v_text: str
) -> tuple[list[EdgePrinterDeviceItem], str | None]:
    uris: dict[str, str] = {}
    for raw in lpstat_v_text.splitlines():
        m = re.match(r"^device for ([^:]+):\s*(.+)$", raw.strip())
        if m:
            uris[m.group(1).strip()] = m.group(2).strip()

    default_name: str | None = None
    printers: list[EdgePrinterDeviceItem] = []
    seen: set[str] = set()
    for raw in lpstat_p_text.splitlines():
        line = raw.strip()
        if line.startswith("system default destination:"):
            candidate = line.split(":", 1)[1].strip()
            if candidate:
                default_name = candidate
            continue
        m = re.match(r"^printer\s+([^\s]+)\s+(.+)$", line)
        if not m:
            continue
        queue = m.group(1).strip()
        if not queue or queue in seen:
            continue
        status_text = m.group(2).lower()
        state: Literal["IDLE", "PRINTING", "PAUSED", "UNKNOWN"] = "UNKNOWN"
        if "is idle" in status_text:
            state = "IDLE"
        elif "now printing" in status_text or "printing" in status_text:
            state = "PRINTING"
        elif "disabled" in status_text or "paused" in status_text:
            state = "PAUSED"
        seen.add(queue)
        printers.append(
            EdgePrinterDeviceItem(
                queue_name=queue[:256],
                display_name=queue.replace("_", " ")[:256],
                port_or_uri=uris.get(queue),
                is_default=False,
                state=state,
            )
        )

    if default_name is None and printers:
        default_name = printers[0].queue_name
    normalized = [
        p.model_copy(update={"is_default": p.queue_name == default_name})
        for p in printers
    ]
    return normalized, default_name


class WorkstationScannerPrinterAdapter:
    """Cross-platform workstation scanner and printer adapter (SANE/CUPS and WIA/PrintDocument)."""

    def __init__(
        self,
        *,
        scanner_enabled: bool = True,
        printer_enabled: bool = True,
        scanimage_binary: str = "scanimage",
        lpstat_binary: str = "lpstat",
        lp_binary: str = "lp",
        default_scanner_device_id: str | None = None,
        default_printer_name: str | None = None,
        scanner_timeout_sec: float = 45.0,
        printer_timeout_sec: float = 30.0,
        platform_name: str | None = None,
        runner: ScannerPrinterRunnerProtocol | None = None,
    ) -> None:
        self._scanner_enabled = scanner_enabled
        self._printer_enabled = printer_enabled
        self._scanimage_binary = _validate_executable_name(
            scanimage_binary, "SCANIMAGE_BINARY_PATH"
        )
        self._lpstat_binary = _validate_executable_name(lpstat_binary, "LPSTAT_BINARY_PATH")
        self._lp_binary = _validate_executable_name(lp_binary, "LP_BINARY_PATH")
        self._default_scanner_device_id = (
            validate_scanner_device_id(default_scanner_device_id)
            if default_scanner_device_id and default_scanner_device_id.strip()
            else None
        )
        self._default_printer_name = (
            validate_printer_name(default_printer_name)
            if default_printer_name and default_printer_name.strip()
            else None
        )
        self._scanner_timeout_sec = scanner_timeout_sec
        self._printer_timeout_sec = printer_timeout_sec
        self._platform = platform_name or sys.platform
        self._runner: ScannerPrinterRunnerProtocol = runner or SubprocessScannerPrinterRunner()
        self._scanner_cache: tuple[float, EdgeDocumentScannerStatusResponse] | None = None
        self._printer_cache: tuple[float, EdgePrinterStatusResponse] | None = None

    @property
    def scanner_enabled(self) -> bool:
        return self._scanner_enabled

    @property
    def printer_enabled(self) -> bool:
        return self._printer_enabled

    def _is_windows(self) -> bool:
        return self._platform.startswith("win")

    async def probe_scanners(
        self, *, force_refresh: bool = False
    ) -> EdgeDocumentScannerStatusResponse:
        """Discover locally attached USB/eSCL document scanners."""
        if not self._scanner_enabled:
            return EdgeDocumentScannerStatusResponse(
                enabled=False,
                state=EdgeHardwareDeviceState.DISABLED_ON_THIS_WORKSTATION,
                detail="Document scanner bridge is disabled on this workstation",
            )
        now_mono = time.monotonic()
        if (
            not force_refresh
            and self._scanner_cache is not None
            and (now_mono - self._scanner_cache[0]) < _PROBE_CACHE_TTL_SEC
        ):
            return self._scanner_cache[1]

        res = await self._probe_scanners_uncached()
        self._scanner_cache = (time.monotonic(), res)
        return res

    async def _probe_scanners_uncached(self) -> EdgeDocumentScannerStatusResponse:
        if self._is_windows():
            try:
                rc, stdout_b, stderr_b = await self._runner.run(
                    "powershell.exe",
                    ["-NoProfile", "-NonInteractive", "-Command", _WINDOWS_WIA_LIST_SCRIPT],
                    timeout_sec=5.0,
                )
            except ScannerPrinterCommandError as exc:
                return EdgeDocumentScannerStatusResponse(
                    enabled=True,
                    state=EdgeHardwareDeviceState.DISCONNECTED,
                    detail=str(exc),
                )
            err_txt = stderr_b.decode("utf-8", errors="replace").strip()
            if rc != 0:
                state = (
                    EdgeHardwareDeviceState.DEVICE_UNAUTHORIZED
                    if "80070005" in err_txt or "access is denied" in err_txt.lower()
                    else EdgeHardwareDeviceState.DISCONNECTED
                )
                return EdgeDocumentScannerStatusResponse(
                    enabled=True,
                    state=state,
                    detail=err_txt or "WIA scanner enumeration failed",
                )
            raw_json = stdout_b.decode("utf-8", errors="replace").strip() or "[]"
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                parsed = []
            if isinstance(parsed, dict):
                parsed = [parsed]
            devices = [
                EdgeScannerDeviceItem(
                    device_id=str(row.get("device_id") or "")[:256],
                    display_name=str(
                        row.get("display_name") or row.get("model") or "WIA Scanner"
                    )[:256],
                    vendor=str(row.get("vendor") or "") or None,
                    model=str(row.get("model") or "") or None,
                    backend="WIA",
                    is_ready=True,
                )
                for row in parsed
                if isinstance(row, dict) and row.get("device_id")
            ]
        else:
            try:
                rc, stdout_b, stderr_b = await self._runner.run(
                    self._scanimage_binary,
                    ["-f", "%d|%v|%m|%t%n"],
                    timeout_sec=6.0,
                    env_overrides={"LC_ALL": "C"},
                )
            except ScannerPrinterCommandError as exc:
                return EdgeDocumentScannerStatusResponse(
                    enabled=True,
                    state=EdgeHardwareDeviceState.DISCONNECTED,
                    detail=f"{exc}. Install Ubuntu packages: sane-utils sane-airscan ipp-usb",
                )
            err_txt = stderr_b.decode("utf-8", errors="replace").strip()
            if rc != 0 and not stdout_b.strip():
                state = (
                    EdgeHardwareDeviceState.DEVICE_UNAUTHORIZED
                    if "permission denied" in err_txt.lower() or "access" in err_txt.lower()
                    else EdgeHardwareDeviceState.DISCONNECTED
                )
                return EdgeDocumentScannerStatusResponse(
                    enabled=True,
                    state=state,
                    detail=err_txt or "No SANE/eSCL scanners detected",
                )
            devices = _parse_linux_scanimage_lines(stdout_b.decode("utf-8", errors="replace"))

        if not devices:
            return EdgeDocumentScannerStatusResponse(
                enabled=True,
                state=EdgeHardwareDeviceState.DISCONNECTED,
                devices=[],
                detail="No USB or eSCL scanner detected on this workstation",
            )
        default_id = self._default_scanner_device_id
        if not default_id or not any(d.device_id == default_id for d in devices):
            default_id = devices[0].device_id
        return EdgeDocumentScannerStatusResponse(
            enabled=True,
            state=EdgeHardwareDeviceState.CONNECTED_READY,
            devices=devices,
            default_device_id=default_id,
            detail=f"{len(devices)} scanner(s) ready: {devices[0].display_name}",
        )

    async def probe_printers(
        self, *, force_refresh: bool = False
    ) -> EdgePrinterStatusResponse:
        """Discover locally attached USB/CUPS/Windows printer queues."""
        if not self._printer_enabled:
            return EdgePrinterStatusResponse(
                enabled=False,
                state=EdgeHardwareDeviceState.DISABLED_ON_THIS_WORKSTATION,
                detail="Workstation printer bridge is disabled on this workstation",
            )
        now_mono = time.monotonic()
        if (
            not force_refresh
            and self._printer_cache is not None
            and (now_mono - self._printer_cache[0]) < _PROBE_CACHE_TTL_SEC
        ):
            return self._printer_cache[1]

        res = await self._probe_printers_uncached()
        self._printer_cache = (time.monotonic(), res)
        return res

    async def _probe_printers_uncached(self) -> EdgePrinterStatusResponse:
        default_name: str | None = None
        if self._is_windows():
            try:
                rc, stdout_b, stderr_b = await self._runner.run(
                    "powershell.exe",
                    ["-NoProfile", "-NonInteractive", "-Command", _WINDOWS_PRINTER_LIST_SCRIPT],
                    timeout_sec=5.0,
                )
            except ScannerPrinterCommandError as exc:
                return EdgePrinterStatusResponse(
                    enabled=True,
                    state=EdgeHardwareDeviceState.DISCONNECTED,
                    detail=str(exc),
                )
            if rc != 0:
                return EdgePrinterStatusResponse(
                    enabled=True,
                    state=EdgeHardwareDeviceState.DISCONNECTED,
                    detail=(
                        stderr_b.decode("utf-8", errors="replace").strip()
                        or "Printer query failed"
                    ),
                )
            raw_json = stdout_b.decode("utf-8", errors="replace").strip() or "[]"
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                parsed = []
            if isinstance(parsed, dict):
                parsed = [parsed]
            printers = [
                EdgePrinterDeviceItem(
                    queue_name=str(row.get("queue_name") or "")[:256],
                    display_name=str(
                        row.get("display_name") or row.get("queue_name") or "Printer"
                    )[:256],
                    port_or_uri=str(row.get("port_or_uri") or "") or None,
                    is_default=bool(row.get("is_default")),
                    state=row.get("state")
                    if row.get("state") in ("IDLE", "PRINTING", "PAUSED", "UNKNOWN")
                    else "IDLE",
                )
                for row in parsed
                if isinstance(row, dict) and row.get("queue_name")
            ]
            printers.sort(
                key=lambda p: (
                    1
                    if (p.port_or_uri or "").upper()
                    in {"PORTPROMPT:", "SHRFAX:", "XPSPORT:"}
                    else 0,
                    0 if p.is_default else 1,
                    p.display_name.lower(),
                )
            )
            default_item = next(
                (p for p in printers if p.is_default),
                printers[0] if printers else None,
            )
            default_name = default_item.queue_name if default_item else None
        else:
            try:
                rc_p, out_p, err_p = await self._runner.run(
                    self._lpstat_binary,
                    ["-p", "-d"],
                    timeout_sec=5.0,
                    env_overrides={"LC_ALL": "C"},
                )
                rc_v, out_v, _ = await self._runner.run(
                    self._lpstat_binary,
                    ["-v"],
                    timeout_sec=5.0,
                    env_overrides={"LC_ALL": "C"},
                )
            except ScannerPrinterCommandError as exc:
                return EdgePrinterStatusResponse(
                    enabled=True,
                    state=EdgeHardwareDeviceState.DISCONNECTED,
                    detail=f"{exc}. Install Ubuntu packages: cups cups-client cups-filters ipp-usb",
                )
            err_txt = err_p.decode("utf-8", errors="replace").strip()
            if rc_p != 0 and "no destinations added" in err_txt.lower():
                return EdgePrinterStatusResponse(
                    enabled=True,
                    state=EdgeHardwareDeviceState.DISCONNECTED,
                    printers=[],
                    detail=(
                        "No CUPS printer queue detected yet "
                        "(plug in USB printer & run ipp-usb/cups)."
                    ),
                )
            printers, default_name = _parse_linux_lpstat(
                out_p.decode("utf-8", errors="replace"),
                out_v.decode("utf-8", errors="replace") if rc_v == 0 else "",
            )

        if not printers:
            return EdgePrinterStatusResponse(
                enabled=True,
                state=EdgeHardwareDeviceState.DISCONNECTED,
                printers=[],
                detail="No printer queues detected on this workstation",
            )
        if self._default_printer_name and any(
            p.queue_name == self._default_printer_name for p in printers
        ):
            default_name = self._default_printer_name
        return EdgePrinterStatusResponse(
            enabled=True,
            state=EdgeHardwareDeviceState.CONNECTED_READY,
            printers=printers,
            default_printer_name=default_name,
            detail=f"{len(printers)} printer(s) ready (default: {default_name})",
        )

    async def scan_document(self, request: EdgeDocumentScanRequest) -> EdgeDocumentScanResponse:
        """Scan a page from the flatbed/ADF USB scanner and return base64 bytes in RAM."""
        if not self._scanner_enabled:
            raise EdgeHardwareDisabledError("Local document scanner bridge is disabled")

        status_res = await self.probe_scanners(force_refresh=True)
        if status_res.state is EdgeHardwareDeviceState.DEVICE_UNAUTHORIZED:
            raise ScannerPrinterUnavailableError(
                status_res.detail or "Scanner access denied; check plugdev/scanner permissions"
            )
        if not status_res.devices:
            raise ScannerPrinterUnavailableError(
                status_res.detail or "No USB or eSCL scanner connected to this workstation"
            )

        chosen_id = (
            validate_scanner_device_id(request.device_id)
            if request.device_id and request.device_id.strip()
            else (status_res.default_device_id or status_res.devices[0].device_id)
        )
        matched_dev = next((d for d in status_res.devices if d.device_id == chosen_id), None)
        display_name = matched_dev.display_name if matched_dev else chosen_id

        with tempfile.TemporaryDirectory(prefix="afs_scan_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            if self._is_windows():
                out_file = tmp_path / "scan_capture.jpg"
                rc, _, stderr_b = await self._runner.run(
                    "powershell.exe",
                    ["-NoProfile", "-NonInteractive", "-Command", _WINDOWS_WIA_SCAN_SCRIPT],
                    timeout_sec=self._scanner_timeout_sec,
                    env_overrides={
                        "AFS_WIA_DEVICE_ID": chosen_id,
                        "AFS_WIA_DPI": str(request.dpi),
                        "AFS_WIA_INTENT": "2" if request.color_mode == "GRAY" else "1",
                        "AFS_WIA_OUT_FILE": str(out_file),
                    },
                )
                if rc != 0 or not out_file.is_file():
                    err_txt = stderr_b.decode("utf-8", errors="replace").strip()
                    raise ScannerPrinterCommandError(err_txt or "Windows WIA scan transfer failed")
                raw_bytes = out_file.read_bytes()
                raw_mime: Literal["image/jpeg", "image/png"] = "image/jpeg"
            else:
                req_fmt = "png" if request.output_format == "PNG" else "jpeg"
                out_file = tmp_path / f"scan_capture.{ 'png' if req_fmt == 'png' else 'jpg' }"
                sane_mode = "Gray" if request.color_mode == "GRAY" else "Color"
                args = [
                    "-d",
                    chosen_id,
                    "--resolution",
                    str(request.dpi),
                    "--mode",
                    sane_mode,
                    f"--format={req_fmt}",
                    "-o",
                    str(out_file),
                ]
                rc, _, stderr_b = await self._runner.run(
                    self._scanimage_binary,
                    args,
                    timeout_sec=self._scanner_timeout_sec,
                    env_overrides={"LC_ALL": "C"},
                )
                if rc != 0 and req_fmt == "jpeg":
                    # Some legacy SANE backends lack --format=jpeg; fall back cleanly to PNG.
                    out_file = tmp_path / "scan_capture.png"
                    fallback_args = [
                        "-d",
                        chosen_id,
                        "--resolution",
                        str(request.dpi),
                        "--mode",
                        sane_mode,
                        "--format=png",
                        "-o",
                        str(out_file),
                    ]
                    rc, _, stderr_b = await self._runner.run(
                        self._scanimage_binary,
                        fallback_args,
                        timeout_sec=self._scanner_timeout_sec,
                        env_overrides={"LC_ALL": "C"},
                    )
                    req_fmt = "png"
                if rc != 0 or not out_file.is_file():
                    err_txt = stderr_b.decode("utf-8", errors="replace").strip()
                    raise ScannerPrinterCommandError(err_txt or "SANE scanimage capture failed")
                raw_bytes = out_file.read_bytes()
                raw_mime = "image/png" if req_fmt == "png" else "image/jpeg"

        if not raw_bytes:
            raise ScannerPrinterCommandError("Scanner returned an empty scan payload")

        if request.output_format == "PDF":
            final_bytes = wrap_image_bytes_as_pdf(raw_bytes, raw_mime)
            final_mime: Literal["image/jpeg", "image/png", "application/pdf"] = "application/pdf"
            ext = "pdf"
        elif raw_mime == "image/png":
            final_bytes = raw_bytes
            final_mime = "image/png"
            ext = "png"
        else:
            final_bytes = raw_bytes
            final_mime = "image/jpeg"
            ext = "jpg"

        now_utc = datetime.now(UTC)
        stamp = now_utc.strftime("%Y%m%d_%H%M%S")
        _logger.info(
            "workstation_document_scanned",
            device_id=chosen_id,
            mime_type=final_mime,
            byte_size=len(final_bytes),
            dpi=request.dpi,
        )
        return EdgeDocumentScanResponse(
            device_id=chosen_id,
            device_name=display_name,
            mime_type=final_mime,
            filename=f"printer_scan_{stamp}.{ext}",
            byte_size=len(final_bytes),
            dpi=request.dpi,
            content_b64=base64.b64encode(final_bytes).decode("ascii"),
            scanned_at=now_utc,
        )

    async def print_document(self, request: EdgeDocumentPrintRequest) -> EdgeDocumentPrintResponse:
        """Dispatch a rendered pass/permit image or PDF directly to the local printer spooler."""
        if not self._printer_enabled:
            raise EdgeHardwareDisabledError("Local workstation printer bridge is disabled")

        try:
            raw_bytes = base64.b64decode(request.content_b64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise ScannerPrinterValidationError("Print content_b64 must be valid base64") from exc
        if not raw_bytes or len(raw_bytes) > _MAX_PRINT_IMAGE_BYTES:
            raise ScannerPrinterValidationError("Print payload must be 1 byte .. 10 MB")

        status_res = await self.probe_printers(force_refresh=True)
        if not status_res.printers:
            raise ScannerPrinterUnavailableError(
                status_res.detail or "No local printer queue connected on this workstation"
            )

        target_printer = (
            validate_printer_name(request.printer_name)
            if request.printer_name and request.printer_name.strip()
            else (status_res.default_printer_name or status_res.printers[0].queue_name)
        )
        safe_title = sanitize_job_title(request.job_title)
        ext = (
            "pdf"
            if request.mime_type == "application/pdf"
            else ("jpg" if request.mime_type == "image/jpeg" else "png")
        )

        with tempfile.TemporaryDirectory(prefix="afs_print_") as tmp_dir:
            out_file = Path(tmp_dir) / f"pass_print.{ext}"
            out_file.write_bytes(raw_bytes)

            if self._is_windows():
                if request.mime_type == "application/pdf":
                    raise ScannerPrinterValidationError(
                        "Windows direct print bridge requires image/png or image/jpeg pass payload"
                    )
                rc, _, stderr_b = await self._runner.run(
                    "powershell.exe",
                    ["-NoProfile", "-NonInteractive", "-Command", _WINDOWS_PRINTER_PRINT_SCRIPT],
                    timeout_sec=self._printer_timeout_sec,
                    env_overrides={
                        "AFS_PRINT_PRINTER": target_printer,
                        "AFS_PRINT_FILE": str(out_file),
                        "AFS_PRINT_TITLE": safe_title,
                        "AFS_PRINT_COPIES": str(request.copies),
                    },
                )
                if rc != 0:
                    err_txt = stderr_b.decode("utf-8", errors="replace").strip()
                    raise ScannerPrinterCommandError(
                        err_txt or "Windows print spooler submission failed"
                    )
                job_id = f"WIN-{int(datetime.now(UTC).timestamp())}"
            else:
                lp_args = [
                    "-d",
                    target_printer,
                    "-n",
                    str(request.copies),
                    "-t",
                    safe_title,
                    "-o",
                    "fit-to-page",
                ]
                if request.page_size in {"A4", "LETTER"}:
                    lp_args.extend(["-o", f"media={request.page_size}"])
                lp_args.append(str(out_file))
                rc, stdout_b, stderr_b = await self._runner.run(
                    self._lp_binary,
                    lp_args,
                    timeout_sec=self._printer_timeout_sec,
                    env_overrides={"LC_ALL": "C"},
                )
                if rc != 0:
                    err_txt = stderr_b.decode("utf-8", errors="replace").strip()
                    raise ScannerPrinterCommandError(err_txt or "CUPS lp print submission failed")
                out_txt = stdout_b.decode("utf-8", errors="replace").strip()
                m = _CUPS_REQUEST_ID_RE.search(out_txt)
                fallback_id = f"CUPS-{int(datetime.now(UTC).timestamp())}"
                job_id = m.group(1) if m else (out_txt[:64] or fallback_id)

        now_utc = datetime.now(UTC)
        _logger.info(
            "workstation_document_printed",
            printer=target_printer,
            job_id=job_id,
            copies=request.copies,
        )
        return EdgeDocumentPrintResponse(
            printer_name=target_printer,
            job_id=job_id,
            job_title=safe_title,
            copies=request.copies,
            printed_at=now_utc,
            detail=f"Sent {request.copies} copy/copies to {target_printer} (Job {job_id})",
        )

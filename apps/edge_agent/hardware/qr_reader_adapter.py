"""Workstation-local RAM-only QR decoder & USB HID/Serial listener (DPDP-23 safe).

Integrates:
- UIDAI Aadhaar Secure QR V1/V2/V3/V4+ (RSA-2048 signature verification against official
  UIDAI certificates + 0xFF field extraction + JP2/JPEG portrait extraction)
- UIDAI Legacy/eKYC XML QR (via hardened expat parser rejecting DTD/ENTITY)
- Indian PAN Enhanced SecureCode (ECDSA P-384) & Legacy Text QR
- Internal AFS1.<payload>.<mac> station pass sticky-slip HMAC-SHA256 verification
- Generic JSON / compressed visitor QR payloads

DPDP-23 Invariant: All raw QR payloads and government ID digits (Aadhaar, RRN, MyNumber,
PAN) are parsed strictly in workstation RAM and immediately discarded. Zero ID digits are
ever returned in DTOs, written to logs, stored in SQLite, or sent upstream to ML110.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import gzip
import importlib
import io
import re
import xml.parsers.expat as expat
import zlib
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from xml.parsers.expat import ExpatError

import structlog
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import load_der_public_key

from core_server.logging_guard import REDACTED_MARKER, scrub_text, scrub_value
from core_server.security.qr_slip_signer import InvalidQrSlipError, QrSlipSigner
from core_server.services.offline_qr_parser import (
    OfflineQrParseError,
    parse_offline_visitor_qr,
)
from shared_contracts.schemas import LocalQrDecodeResponse, ParsedOfflineVisitorDemographics

_logger = structlog.get_logger(__name__)

_FIELD_DELIMITER = 0xFF
_JP2_CODESTREAM_START = b"\xff\x4f\xff\x51"
_JP2_BOX_START = b"\x00\x00\x00\x0c\x6a\x50\x20\x20"
_JPEG_START = b"\xff\xd8\xff"
_JPEG_END = b"\xff\xd9"
_MAX_DECOMPRESSED_BYTES = 4_000_000
_MAX_EMBEDDED_PHOTO_BYTES = 900_000
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_ANY_DIGIT_SEQ_RE = re.compile(r"\d+")
_PAN_REGEX = re.compile(r"\b([A-Z]{5}[0-9]{4}[A-Z])\b")
_FORBIDDEN_XML_DECL_RE = re.compile(r"<!\s*(?:doctype|entity)\b", re.IGNORECASE)
_ALLOWED_XML_PHOTO_TAGS = frozenset({"pht", "photo", "photo_b64", "embedded_photo_b64"})

_EMAIL_MOBILE_STATUS_MAP: dict[int, str] = {
    0: "none",
    1: "email",
    2: "mobile",
    3: "both",
}

_BASE_FIELDS: tuple[str, ...] = (
    "email_mobile_status",
    "reference_id",
    "name",
    "dob",
    "gender",
    "care_of",
    "district",
    "landmark",
    "house",
    "location",
    "pincode",
    "post_office",
    "state",
    "street",
    "sub_district",
    "vtc",
)

# Official UIDAI RSA-2048 public keys (SPKI DER base64) used for Secure QR verification.
UIDAI_PUBLIC_KEYS_B64: tuple[str, ...] = (
    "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",
)

_PAN_WHITELISTED_V1 = frozenset({0x9990, 0x998F})
_PAN_WHITELISTED_V2 = frozenset({0x1E, 0x20})
_PAN_WHITELISTED_V3 = frozenset({0x998E, 0x998D})
_PAN_WHITELISTED_V4 = frozenset({0x1F, 0x21})
_ALL_PAN_VERSIONS = (
    _PAN_WHITELISTED_V1 | _PAN_WHITELISTED_V2 | _PAN_WHITELISTED_V3 | _PAN_WHITELISTED_V4
)

_PAN_ECC_KEY_1_B64 = (
    "AwEAA0VDQ1UAAAABAAwxLjMuMTMyLjAuMzQAYwRhBI1vbBVnA1KE/T1UpdQYzG6LLot++cuCP5DdEdeKtedw5G8RKAhU0KbNXVUwym8CSw"
    "UyzdAPC98DAgvkJGOZA/x+cnJOWhVvYTqJvy+IlcOgjSe9kqs0O7zEBy26UmvlIw=="
)
_PAN_ECC_KEY_2_B64 = (
    "AwEAA0VDQ1UAAAABAAwxLjMuMTMyLjAuMzQAYwRhBJ+fsFQNaIohp5JnCmGArWA5i25WAKHqFYnOEpRYsVmxK/O2W7iIy2T9x3vkZHaZm6"
    "61w93VNc/99coCSzL92c1x9y5zxQPJCUztH2kT/EwGphLgvKKe2tK/rKMjNDMpSA=="
)


def _load_uidai_keys() -> tuple[rsa.RSAPublicKey, ...]:
    loaded: list[rsa.RSAPublicKey] = []
    for b64 in UIDAI_PUBLIC_KEYS_B64:
        key = load_der_public_key(base64.b64decode(b64))
        if isinstance(key, rsa.RSAPublicKey):
            loaded.append(key)
    return tuple(loaded)


def _load_pan_ecc_key(b64_blob: str) -> ec.EllipticCurvePublicKey:
    raw = base64.b64decode(b64_blob)
    oid_len = int.from_bytes(raw[12:14], "big")
    key_len_pos = 14 + oid_len
    key_len = int.from_bytes(raw[key_len_pos : key_len_pos + 2], "big")
    key_bytes = raw[key_len_pos + 2 : key_len_pos + 2 + key_len]
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), key_bytes[2:])


_UIDAI_KEYS = _load_uidai_keys()
_PAN_ECC_KEYS: dict[str, ec.EllipticCurvePublicKey] = {
    "key_1": _load_pan_ecc_key(_PAN_ECC_KEY_1_B64),
    "key_2": _load_pan_ecc_key(_PAN_ECC_KEY_2_B64),
}


class EdgeHardwareDisabledError(RuntimeError):
    """Raised when a workstation attempts to access a locally disabled hardware bridge."""


class QrDecodeError(ValueError):
    """Raised when a QR payload cannot be decoded or violates DPDP-23 invariants."""

    def __init__(self, message: str, reason_code: str = "INVALID_QR") -> None:
        super().__init__(scrub_text(message))
        self.reason_code = reason_code


class QrSignatureVerificationError(QrDecodeError):
    """Raised in strict mode when Aadhaar/PAN cryptographic verification fails."""


class QrSerialListenerProtocol(Protocol):
    """Injectable protocol for USB serial/HID QR reader streams."""

    async def read_line(self) -> str | None:
        """Read next raw QR line from USB serial/HID device or None on EOF."""
        ...

    async def close(self) -> None:
        """Close underlying device handle."""
        ...


class SerialDeviceQrListener:
    """Non-blocking line listener for Linux /dev/ttyACM* or /dev/hidraw* scanners."""

    def __init__(self, device_path: str) -> None:
        self._path = Path(device_path)
        self._closed = False

    async def read_line(self) -> str | None:
        if self._closed or not self._path.exists():
            return None

        def _read_blocking() -> str | None:
            with self._path.open("r", encoding="utf-8", errors="ignore") as handle:
                line = handle.readline()
                return line.strip() if line else None

        return await asyncio.to_thread(_read_blocking)

    async def close(self) -> None:
        self._closed = True


def _decimal_to_bytes(decimal_str: str) -> bytes:
    value = int(decimal_str.strip())
    if value <= 0:
        raise QrDecodeError("Numeric QR payload must be positive", "NOT_AADHAAR")
    byte_len = max(1, (value.bit_length() + 7) // 8)
    return value.to_bytes(byte_len, "big")


def _safe_decompress_candidate(candidate: bytes) -> bytes | None:
    if candidate[:2] == b"\x1f\x8b":
        try:
            out = gzip.decompress(candidate)
            if len(out) > _MAX_DECOMPRESSED_BYTES:
                raise QrDecodeError("Decompressed QR exceeds safe size limit", "PAYLOAD_TOO_LARGE")
            return out
        except (OSError, EOFError, zlib.error):
            pass
    for wbits in (16 + zlib.MAX_WBITS, zlib.MAX_WBITS, -zlib.MAX_WBITS, 47):
        decompressor = zlib.decompressobj(wbits)
        try:
            out = decompressor.decompress(candidate, _MAX_DECOMPRESSED_BYTES + 1)
            out += decompressor.flush(_MAX_DECOMPRESSED_BYTES + 1 - len(out))
        except zlib.error:
            continue
        if len(out) > _MAX_DECOMPRESSED_BYTES:
            raise QrDecodeError("Decompressed QR exceeds safe size limit", "PAYLOAD_TOO_LARGE")
        if out:
            return out
    return None


def _decompress_secure_qr(raw_bytes: bytes) -> bytes:
    for pad in range(4):
        candidate = (b"\x00" * pad) + raw_bytes
        decompressed = _safe_decompress_candidate(candidate)
        if decompressed is not None:
            return decompressed
    raise QrDecodeError(
        "Not a valid Aadhaar Secure QR payload (compression/format mismatch).",
        "NOT_AADHAAR",
    )


def _verify_uidai_signature(signed_data: bytes, signature: bytes) -> tuple[bool, str | None]:
    if len(signature) != 256:
        return False, None
    legacy_sha1_cls = getattr(hashes, "SHA1", None)
    alg_candidates: list[tuple[hashes.HashAlgorithm, str]] = [
        (hashes.SHA256(), "SHA256withRSA"),
    ]
    if legacy_sha1_cls is not None:
        alg_candidates.append((legacy_sha1_cls(), "SHA1withRSA"))
    for hash_alg, label in alg_candidates:
        for key in _UIDAI_KEYS:
            try:
                key.verify(signature, signed_data, padding.PKCS1v15(), hash_alg)
                return True, label
            except (InvalidSignature, ValueError):
                continue
    return False, None


def _find_image_bounds(data: bytes, search_start: int, default_end: int) -> tuple[int, int] | None:
    idx = data.find(_JP2_CODESTREAM_START, search_start)
    if idx == -1:
        idx = data.find(_JP2_BOX_START, search_start)
    if idx == -1:
        idx = data.find(_JPEG_START, search_start)
    if idx == -1 or idx >= default_end:
        return None
    end_marker = data.find(_JPEG_END, idx + 4, default_end)
    end = end_marker + 2 if end_marker != -1 else default_end
    return idx, end


def _encode_embedded_photo_b64(image_bytes: bytes) -> str | None:
    if not image_bytes or len(image_bytes) > _MAX_EMBEDDED_PHOTO_BYTES:
        return None
    try:
        pil_image_mod = importlib.import_module("PIL.Image")
        with pil_image_mod.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            scale = max(1, min(6, 460 // max(w, h)))
            if scale > 1:
                rgb = rgb.resize((w * scale, h * scale), pil_image_mod.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            png_bytes = buf.getvalue()
            if len(png_bytes) <= _MAX_EMBEDDED_PHOTO_BYTES:
                return base64.b64encode(png_bytes).decode("ascii")
    except (ImportError, OSError, ValueError):
        return base64.b64encode(image_bytes).decode("ascii")
    return base64.b64encode(image_bytes).decode("ascii")


def _extract_year_of_birth(raw_map: Mapping[str, Any]) -> int | None:
    for key in ("year_of_birth", "yob"):
        val = raw_map.get(key)
        if val is not None and str(val).strip():
            match = _YEAR_RE.search(str(val).strip())
            if match is not None:
                year = int(match.group(1))
                if 1900 <= year <= 2100:
                    return year
    dob_val = raw_map.get("dob") or raw_map.get("date_of_birth")
    if dob_val is not None:
        match = _YEAR_RE.search(str(dob_val))
        if match is not None:
            year = int(match.group(1))
            if 1900 <= year <= 2100:
                return year
    return None


def _extract_clean_gender(raw_map: Mapping[str, Any]) -> str | None:
    for key in ("gender", "g", "sex"):
        val = raw_map.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = scrub_text(val.strip())
            if REDACTED_MARKER in cleaned or _ANY_DIGIT_SEQ_RE.search(cleaned):
                return None
            return cleaned
    return None


def _extract_locality(raw_map: Mapping[str, Any]) -> str | None:
    parts: list[str] = []
    seen_lower: set[str] = set()
    for keys in (
        ("vtc", "city", "town", "loc", "location"),
        ("dist", "district"),
        ("state",),
    ):
        for key in keys:
            val = raw_map.get(key)
            if isinstance(val, str) and val.strip():
                cleaned = scrub_text(" ".join(val.split()))
                if REDACTED_MARKER in cleaned:
                    continue
                lower = cleaned.lower()
                if lower not in seen_lower:
                    seen_lower.add(lower)
                    parts.append(cleaned)
                break
    return ", ".join(parts) if parts else None


def _sanitize_name(raw_name: Any) -> str:
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise QrDecodeError("QR payload is missing visitor name", "MISSING_NAME")
    cleaned = scrub_text(" ".join(raw_name.split()))
    if REDACTED_MARKER in cleaned or _ANY_DIGIT_SEQ_RE.search(cleaned):
        cleaned = _ANY_DIGIT_SEQ_RE.sub("", cleaned).strip()
    if not cleaned:
        raise QrDecodeError("Visitor name violates DPDP-23 redaction invariant", "DPDP_REJECTED")
    return cleaned


def _decode_aadhaar_secure_qr(
    raw_qr: str, *, strict_mode: bool
) -> tuple[ParsedOfflineVisitorDemographics, bool, str | None]:
    """Decode UIDAI Secure QR in RAM, immediately discarding reference_id & national ID digits."""
    raw_bytes = _decimal_to_bytes(raw_qr)
    decompressed = _decompress_secure_qr(raw_bytes)

    signature_present = len(decompressed) > 256
    signed_data = decompressed[:-256] if signature_present else decompressed
    signature = decompressed[-256:] if signature_present else b""
    signature_valid, signature_algo = (
        _verify_uidai_signature(signed_data, signature) if signature_present else (False, None)
    )

    first_two = signed_data[:2].decode("latin-1", errors="ignore")
    has_version_prefix = len(first_two) == 2 and first_two[0] == "V" and first_two[1].isdigit()

    expected_fields = list(_BASE_FIELDS)
    if has_version_prefix:
        expected_fields = ["version", *expected_fields, "last_4_digits_mobile_no"]

    parts: list[str] = []
    pos = 0
    max_text_fields = len(expected_fields)
    while pos < len(signed_data) and len(parts) < max_text_fields:
        next_delim = signed_data.find(bytes([_FIELD_DELIMITER]), pos)
        if next_delim == -1:
            break
        parts.append(signed_data[pos:next_delim].decode("latin-1"))
        pos = next_delim + 1

    gender_idx = next(
        (i for i, val in enumerate(parts) if i >= 4 and val.strip().upper() in {"M", "F", "T"}),
        -1,
    )

    extracted: dict[str, Any] = {}
    if gender_idx != -1 and (
        (has_version_prefix and gender_idx != 5) or (not has_version_prefix and gender_idx != 4)
    ):
        status_code_raw = (parts[1] if has_version_prefix and len(parts) > 1 else parts[0]).strip()
        dob_idx = gender_idx - 1
        # Note: reference_id (dob_idx - 2) is intentionally NOT copied to extracted (DPDP-23)
        aligned_keys = [
            (dob_idx - 1, "name"),
            (dob_idx, "dob"),
            (dob_idx + 1, "gender"),
            (dob_idx + 3, "district"),
            (dob_idx + 6, "location"),
            (dob_idx + 9, "state"),
            (dob_idx + 12, "vtc"),
        ]
        for idx, key in aligned_keys:
            if 0 <= idx < len(parts):
                extracted[key] = parts[idx].strip()
    else:
        for idx, key in enumerate(expected_fields):
            if idx < len(parts) and key not in {"reference_id", "last_4_digits_mobile_no"}:
                extracted[key] = parts[idx].strip()
        status_code_raw = str(extracted.get("email_mobile_status", "")).strip()

    if strict_mode and (not signature_present or not signature_valid):
        _logger.warning(
            "aadhaar_secure_qr_signature_failed",
            **scrub_value(
                {
                    "signature_present": signature_present,
                    "payload_len": len(decompressed),
                }
            ),
        )
        raise QrSignatureVerificationError(
            "Signature unverified: Aadhaar Secure QR RSA-2048 signature did not match UIDAI keys.",
            "TAMPERED_SIGNATURE",
        )

    status_code = int(status_code_raw) if status_code_raw in {"0", "1", "2", "3"} else 0
    if status_code_raw not in set(_EMAIL_MOBILE_STATUS_MAP.keys().__str__()) and len(parts) < 3:
        raise QrDecodeError("Not a valid Aadhaar Secure QR payload.", "NOT_AADHAAR")

    hash_tail_bytes = 64 if status_code == 3 else (32 if status_code in (1, 2) else 0)
    image_end_limit = max(pos, len(signed_data) - hash_tail_bytes)
    image_bounds = _find_image_bounds(signed_data, pos, image_end_limit)
    photo_b64: str | None = None
    if image_bounds is not None:
        img_start, img_end = image_bounds
        photo_b64 = _encode_embedded_photo_b64(signed_data[img_start:img_end])

    demographics = ParsedOfflineVisitorDemographics(
        full_name=_sanitize_name(extracted.get("name")),
        year_of_birth=_extract_year_of_birth(extracted),
        gender=_extract_clean_gender(extracted),
        locality_city_state=_extract_locality(extracted),
        embedded_photo_b64=photo_b64,
        id_redaction_marker=REDACTED_MARKER,
        verified_offline_qr=True,
    )
    return demographics, signature_valid, signature_algo


def _decode_aadhaar_xml_qr(raw_qr: str, *, strict_mode: bool) -> ParsedOfflineVisitorDemographics:
    """Decode legacy UIDAI XML QR via hardened expat parser with zero UID retention."""
    xml_text = raw_qr.strip().lstrip("\ufeff \t\r\n")
    if _FORBIDDEN_XML_DECL_RE.search(xml_text):
        raise QrDecodeError("XML DTD/ENTITY declarations are forbidden", "FORBIDDEN_XML")

    collected: dict[str, str] = {}
    photo_chunks: list[str] = []
    current_tag_lower: list[str] = []
    root_tag: list[str] = []

    def _reject_dtd(*_args: Any, **_kwargs: Any) -> None:
        raise QrDecodeError("XML DTD/ENTITY declarations are forbidden", "FORBIDDEN_XML")

    def _on_start(name: str, attrs: dict[str, str]) -> None:
        tag_short = name.split("}")[-1]
        if not root_tag:
            root_tag.append(tag_short)
        current_tag_lower.append(tag_short.lower())
        for attr_key, attr_val in attrs.items():
            key_lower = attr_key.strip().lower()
            # Explicitly ignore uid/aadhaar attributes (DPDP-23)
            if key_lower in {
                "name",
                "full_name",
                "n",
                "yob",
                "year_of_birth",
                "dob",
                "gender",
                "g",
                "sex",
                "locality",
                "locality_city_state",
                "vtc",
                "city",
                "town",
                "loc",
                "dist",
                "district",
                "state",
                "photo",
                "photo_b64",
                "embedded_photo_b64",
                "pht",
            }:
                collected.setdefault(key_lower, attr_val)

    def _on_end(_name: str) -> None:
        if current_tag_lower:
            current_tag_lower.pop()

    def _on_char(data: str) -> None:
        if current_tag_lower and current_tag_lower[-1] in _ALLOWED_XML_PHOTO_TAGS:
            photo_chunks.append(data)

    parser = expat.ParserCreate("UTF-8")
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = lambda *_a: 0
    parser.StartElementHandler = _on_start
    parser.EndElementHandler = _on_end
    parser.CharacterDataHandler = _on_char

    try:
        parser.Parse(xml_text.encode("utf-8"), True)
    except ExpatError as exc:
        raise QrDecodeError("Malformed XML offline visitor QR payload", "NOT_AADHAAR") from exc

    if strict_mode and root_tag and root_tag[0] == "PrintLetterBarcodeData":
        raise QrSignatureVerificationError(
            "Legacy unsigned XML Aadhaar QR is blocked in Strict Secure Mode.",
            "LEGACY_UNSIGNED_XML",
        )

    if photo_chunks and "photo" not in collected:
        joined = "".join(photo_chunks).strip()
        if joined:
            collected["photo"] = joined

    photo_b64: str | None = None
    for key in ("embedded_photo_b64", "photo_b64", "photo", "pht"):
        val = collected.get(key)
        if not val or not val.strip():
            continue
        compact = "".join(val.split())
        if not compact.isascii():
            continue
        try:
            decoded = base64.b64decode(compact.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError):
            continue
        if 1 <= len(decoded) <= _MAX_EMBEDDED_PHOTO_BYTES:
            photo_b64 = base64.b64encode(decoded).decode("ascii")
            break

    raw_name = collected.get("full_name") or collected.get("name") or collected.get("n")
    return ParsedOfflineVisitorDemographics(
        full_name=_sanitize_name(raw_name),
        year_of_birth=_extract_year_of_birth(collected),
        gender=_extract_clean_gender(collected),
        locality_city_state=_extract_locality(collected),
        embedded_photo_b64=photo_b64,
        id_redaction_marker=REDACTED_MARKER,
        verified_offline_qr=True,
    )


def _unpack_pan_numeric_qr(scanned_string: str) -> bytes:
    out = bytearray()
    acc = 0
    bit_count = 0
    for i in range(0, len(scanned_string), 4):
        v = int(scanned_string[i : i + 4])
        bits = 13
        if bit_count > 0 and bit_count + bits >= 8:
            byte_val = (acc | (v << bit_count)) & 0xFF
            out.append(byte_val)
            v >>= 8 - bit_count
            bits -= 8 - bit_count
            acc = 0
            bit_count = 0
        while bits >= 8:
            out.append(v & 0xFF)
            v >>= 8
            bits -= 8
        if bits > 0:
            acc = ((v << bit_count) | acc) & 0xFF
            bit_count += bits
    return bytes(out)


def _is_likely_enhanced_pan_numeric(raw_qr: str) -> bool:
    if not re.fullmatch(r"\d{40,}", raw_qr):
        return False
    try:
        unpacked = _unpack_pan_numeric_qr(raw_qr[:80])
    except ValueError:
        return False
    if len(unpacked) < 10:
        return False
    code_type = unpacked[0]
    reserved_1 = int.from_bytes(unpacked[2:6], "big")
    reserved_3 = int.from_bytes(unpacked[7:9], "big")
    return code_type in (3, 6) and reserved_1 in _ALL_PAN_VERSIONS and reserved_3 <= 6


def _decode_pan_inner_blocks(
    buf: bytes, offset: int, count: int
) -> tuple[list[tuple[int, bytes]], int]:
    blocks: list[tuple[int, bytes]] = []
    for _ in range(count):
        if offset >= len(buf):
            raise QrDecodeError("Truncated PAN QR block header.", "NOT_AADHAAR_OR_PAN")
        meta = buf[offset]
        offset += 1
        rev = int(f"{meta:08b}"[::-1], 2)
        control_type = (rev >> 5) & 0x07
        exceed_len = bool((rev >> 4) & 0x01)
        if exceed_len:
            if offset + 2 > len(buf):
                raise QrDecodeError("Truncated PAN QR extended length.", "NOT_AADHAAR_OR_PAN")
            blk_len = int.from_bytes(buf[offset : offset + 2], "big")
            offset += 2
        else:
            if offset + 1 > len(buf):
                raise QrDecodeError("Truncated PAN QR length.", "NOT_AADHAAR_OR_PAN")
            blk_len = buf[offset]
            offset += 1
        if offset + blk_len > len(buf):
            raise QrDecodeError("Truncated PAN QR block payload.", "NOT_AADHAAR_OR_PAN")
        blocks.append((control_type, buf[offset : offset + blk_len]))
        offset += blk_len
    return blocks, offset


def _verify_pan_ecc_signature(
    message: bytes, signature: bytes, reserved_1: int
) -> tuple[bool | None, str]:
    keys = (
        [_PAN_ECC_KEYS["key_2"], _PAN_ECC_KEYS["key_1"]]
        if reserved_1 in _PAN_WHITELISTED_V4
        else [_PAN_ECC_KEYS["key_1"], _PAN_ECC_KEYS["key_2"]]
    )
    candidates: list[bytes] = []
    if len(signature) == 96:
        r = int.from_bytes(signature[:48], "big")
        s = int.from_bytes(signature[48:], "big")
        candidates.append(encode_dss_signature(r, s))
    if signature.startswith(b"\x30"):
        candidates.append(signature)

    for key in keys:
        for der_sig in candidates:
            try:
                key.verify(der_sig, message, ec.ECDSA(hashes.SHA384()))
                return True, "ECDSA-P384"
            except (InvalidSignature, ValueError):
                continue

    if reserved_1 in (_PAN_WHITELISTED_V2 | _PAN_WHITELISTED_V4):
        return False, "ECDSA-P384-mismatch"
    return None, "unknown_key"


def _parse_pan_pii_blob(inflated_pii: bytes) -> dict[str, str]:
    pattern = re.compile(b"\x08\x02(.)", re.DOTALL)
    values: list[str] = []
    for match in pattern.finditer(inflated_pii):
        length_byte = match.group(1)[0]
        start = match.end()
        end = start + length_byte
        if end <= len(inflated_pii):
            values.append(inflated_pii[start:end].decode("utf-8", errors="replace").strip())
    out: dict[str, str] = {}
    if len(values) >= 2:
        out["name"] = values[1]
    if len(values) >= 4:
        out["dob"] = values[3]
    return out


def _decode_enhanced_pan_qr(
    raw_qr: str, *, strict_mode: bool
) -> tuple[ParsedOfflineVisitorDemographics, bool | None, str | None]:
    unpacked = _unpack_pan_numeric_qr(raw_qr.strip())
    if len(unpacked) < 16:
        raise QrDecodeError("Not a valid Enhanced PAN QR code.", "NOT_AADHAAR_OR_PAN")
    code_type = unpacked[0]
    reserved_1 = int.from_bytes(unpacked[2:6], "big")
    reserved_3 = int.from_bytes(unpacked[7:9], "big")
    if code_type not in (3, 6) or reserved_1 not in _ALL_PAN_VERSIONS or reserved_3 > 6:
        raise QrDecodeError("Not a valid Enhanced PAN QR header.", "NOT_AADHAAR_OR_PAN")

    offset = 9
    num_blocks_1 = unpacked[offset]
    offset += 1
    blocks_1, offset = _decode_pan_inner_blocks(unpacked, offset, num_blocks_1)
    if offset >= len(unpacked):
        raise QrDecodeError("Missing second block section in PAN QR.", "NOT_AADHAAR_OR_PAN")
    num_blocks_2 = unpacked[offset]
    offset += 1
    blocks_2, offset = _decode_pan_inner_blocks(unpacked, offset, num_blocks_2)
    message_bytes = unpacked[:offset]

    if offset + 6 > len(unpacked) or unpacked[offset : offset + 1] != b"\x01":
        raise QrDecodeError("Missing signature trailer in Enhanced PAN QR.", "NOT_AADHAAR_OR_PAN")
    sig_scheme = unpacked[offset + 1]
    sig_len = int.from_bytes(unpacked[offset + 4 : offset + 6], "big")
    sig_start = offset + 6
    if sig_start + sig_len > len(unpacked):
        raise QrDecodeError("Truncated signature in Enhanced PAN QR.", "NOT_AADHAAR_OR_PAN")
    signature_data = unpacked[sig_start : sig_start + sig_len]

    pii: dict[str, str] = {}
    for control_type, blob_data in blocks_1 + blocks_2:
        if control_type != 5 or len(blob_data) < 2:
            continue
        blob_id = int.from_bytes(blob_data[:2], "big")
        if blob_id == 0x0302:
            inflated = zlib.decompress(blob_data[2:])
            pii.update(_parse_pan_pii_blob(inflated))

    sig_valid: bool | None = None
    sig_algo: str | None = None
    if sig_scheme == 0:
        sig_valid, sig_algo = _verify_pan_ecc_signature(message_bytes, signature_data, reserved_1)
    if strict_mode and sig_valid is not True:
        raise QrSignatureVerificationError(
            "PAN Enhanced QR ECDSA P-384 signature could not be verified in Strict Secure Mode.",
            "TAMPERED_SIGNATURE" if sig_valid is False else "UNVERIFIED_SIGNATURE",
        )

    demographics = ParsedOfflineVisitorDemographics(
        full_name=_sanitize_name(pii.get("name")),
        year_of_birth=_extract_year_of_birth(pii),
        gender=None,
        locality_city_state=None,
        embedded_photo_b64=None,
        id_redaction_marker=REDACTED_MARKER,
        verified_offline_qr=True,
    )
    return demographics, sig_valid, sig_algo


def _is_likely_legacy_pan_text(raw_qr: str) -> bool:
    if not _PAN_REGEX.search(raw_qr):
        return False
    lower = raw_qr.lower()
    return any(tok in lower for tok in ("pan", "name", "father", "dob", "birth", "income tax")) or (
        raw_qr.count("\n") >= 2 or raw_qr.count("|") >= 2
    )


def _decode_legacy_pan_qr(raw_qr: str, *, strict_mode: bool) -> ParsedOfflineVisitorDemographics:
    if not _PAN_REGEX.search(raw_qr):
        raise QrDecodeError("Not a valid legacy PAN QR code.", "NOT_AADHAAR_OR_PAN")
    if strict_mode:
        raise QrSignatureVerificationError(
            "Legacy unsigned plain-text PAN QR is blocked in Strict Secure Mode.",
            "LEGACY_UNSIGNED_PAN",
        )
    extracted: dict[str, str] = {}
    lines = [ln.strip() for ln in re.split(r"[\r\n|;,]+", raw_qr) if ln.strip()]
    for line in lines:
        if ":" in line or "=" in line:
            k, v = re.split(r"[:=]", line, maxsplit=1)
            kl = k.strip().lower()
            val = v.strip()
            if (
                "name" in kl
                and "father" not in kl
                and "fname" not in kl
                and "name" not in extracted
            ):
                extracted["name"] = val
            elif "dob" in kl or "birth" in kl or "date" in kl:
                extracted["dob"] = val
    return ParsedOfflineVisitorDemographics(
        full_name=_sanitize_name(extracted.get("name")),
        year_of_birth=_extract_year_of_birth(extracted),
        gender=None,
        locality_city_state=None,
        embedded_photo_b64=None,
        id_redaction_marker=REDACTED_MARKER,
        verified_offline_qr=True,
    )


class WorkstationQrReaderAdapter:
    """Workstation-local RAM-only QR decoder and USB HID/Serial stream adapter."""

    def __init__(
        self,
        *,
        enabled: bool,
        auth_token_secret: str,
        serial_device_path: str | None = None,
        serial_listener: QrSerialListenerProtocol | None = None,
        on_decoded: Callable[[LocalQrDecodeResponse], Awaitable[None]] | None = None,
    ) -> None:
        self._enabled = enabled
        self._slip_signer = QrSlipSigner(secret_key=auth_token_secret)
        self._serial_device_path = serial_device_path
        self._serial_listener = serial_listener or (
            SerialDeviceQrListener(serial_device_path) if serial_device_path else None
        )
        self._on_decoded = on_decoded
        self._latest_decoded: LocalQrDecodeResponse | None = None
        self._listener_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def latest_decoded(self) -> LocalQrDecodeResponse | None:
        return self._latest_decoded

    def decode(
        self,
        raw_qr_payload: str,
        *,
        strict_mode: bool = False,
        verify_sticky_slip: bool = True,
    ) -> LocalQrDecodeResponse:
        """Decode station sticky-slips or visitor QR payloads strictly in workstation RAM."""
        if not self._enabled:
            raise EdgeHardwareDisabledError(
                "Local QR reader bridge is disabled on this workstation"
            )
        cleaned = (raw_qr_payload or "").strip()
        if not cleaned:
            raise QrDecodeError("QR payload must not be empty", "EMPTY_QR")

        lowered = cleaned.lower()
        if lowered.startswith(("http://", "https://", "upi://", "wifi:", "begin:vcard")):
            raise QrDecodeError(
                "Rejected: QR payload is a URL/URI/contact card, "
                "not an Aadhaar, PAN, or station pass QR.",
                "NOT_AADHAAR_OR_PAN",
            )

        now_utc = datetime.now(UTC)

        # 1. Internal station pass sticky-slip (AFS1.<payload>.<mac>)
        if cleaned.startswith("AFS1."):
            if not verify_sticky_slip:
                raise QrDecodeError("Sticky-slip verification disabled", "STICKY_SLIP_DISABLED")
            try:
                claims = self._slip_signer.verify_token(cleaned)
            except InvalidQrSlipError as exc:
                raise QrSignatureVerificationError(str(exc), "INVALID_STICKY_SLIP") from exc
            resp = LocalQrDecodeResponse(
                qr_kind="STATION_STICKY_SLIP",
                demographics=None,
                sticky_slip_verified=True,
                sticky_slip_identity_id=claims.identity_id,
                sticky_slip_device_pin=claims.device_pin,
                sticky_slip_display_pass_code=claims.display_pass_code,
                sticky_slip_version=claims.qr_slip_version,
                signature_verified=True,
                signature_algo="HMAC-SHA256",
                id_redaction_marker=REDACTED_MARKER,
                decoded_at=now_utc,
            )
            self._latest_decoded = resp
            _logger.info(
                "workstation_qr_sticky_slip_decoded",
                **scrub_value(
                    {
                        "pass_code": claims.display_pass_code,
                        "qr_slip_version": claims.qr_slip_version,
                    }
                ),
            )
            return resp

        # 2. Enhanced / Legacy PAN QR
        if re.fullmatch(r"\d{40,}", cleaned) and _is_likely_enhanced_pan_numeric(cleaned):
            demo, sig_valid, sig_algo = _decode_enhanced_pan_qr(cleaned, strict_mode=strict_mode)
            resp = LocalQrDecodeResponse(
                qr_kind="VISITOR_PAN",
                demographics=demo,
                signature_verified=sig_valid,
                signature_algo=sig_algo,
                id_redaction_marker=REDACTED_MARKER,
                decoded_at=now_utc,
            )
            self._latest_decoded = resp
            return resp

        if _is_likely_legacy_pan_text(cleaned):
            demo = _decode_legacy_pan_qr(cleaned, strict_mode=strict_mode)
            resp = LocalQrDecodeResponse(
                qr_kind="VISITOR_PAN",
                demographics=demo,
                signature_verified=False,
                signature_algo=None,
                id_redaction_marker=REDACTED_MARKER,
                decoded_at=now_utc,
            )
            self._latest_decoded = resp
            return resp

        # 3. UIDAI Secure QR (decimal integer compressed bytes)
        if re.fullmatch(r"\d{80,}", cleaned):
            try:
                demo, sig_valid, sig_algo = _decode_aadhaar_secure_qr(
                    cleaned, strict_mode=strict_mode
                )
                resp = LocalQrDecodeResponse(
                    qr_kind="VISITOR_AADHAAR",
                    demographics=demo,
                    signature_verified=sig_valid,
                    signature_algo=sig_algo,
                    id_redaction_marker=REDACTED_MARKER,
                    decoded_at=now_utc,
                )
                self._latest_decoded = resp
                _logger.info(
                    "workstation_qr_aadhaar_decoded",
                    **scrub_value(
                        {
                            "qr_kind": resp.qr_kind,
                            "signature_verified": sig_valid,
                            "redaction": REDACTED_MARKER,
                        }
                    ),
                )
                return resp
            except QrSignatureVerificationError:
                raise
            except QrDecodeError:
                # Could be base10-encoded zlib JSON/XML (used in station offline visitor tests)
                pass

        # 4. XML Aadhaar QR (<PrintLetterBarcodeData> or eKYC)
        if cleaned.startswith("<"):
            demo = _decode_aadhaar_xml_qr(cleaned, strict_mode=strict_mode)
            resp = LocalQrDecodeResponse(
                qr_kind="VISITOR_AADHAAR",
                demographics=demo,
                signature_verified=False,
                signature_algo=None,
                id_redaction_marker=REDACTED_MARKER,
                decoded_at=now_utc,
            )
            self._latest_decoded = resp
            return resp

        # 5. Compressed / JSON / UIDAI delimited fallback via RAM-only parser
        try:
            demo = parse_offline_visitor_qr(cleaned)
        except OfflineQrParseError as exc:
            raise QrDecodeError(str(exc), "UNRECOGNIZED_QR") from exc

        resp = LocalQrDecodeResponse(
            qr_kind="VISITOR_GENERIC",
            demographics=demo,
            signature_verified=None,
            signature_algo=None,
            id_redaction_marker=REDACTED_MARKER,
            decoded_at=now_utc,
        )
        self._latest_decoded = resp
        _logger.info(
            "workstation_qr_generic_decoded",
            **scrub_value({"qr_kind": resp.qr_kind, "redaction": REDACTED_MARKER}),
        )
        return resp

    async def process_serial_line(self, raw_line: str) -> LocalQrDecodeResponse:
        """Decode a raw line received from a USB serial/HID QR scanner and notify listeners."""
        result = self.decode(raw_line)
        if self._on_decoded is not None:
            await self._on_decoded(result)
        return result

    async def _serial_loop(self) -> None:
        if self._serial_listener is None:
            return
        while not self._stop_event.is_set():
            try:
                line = await self._serial_listener.read_line()
                if line is None:
                    await asyncio.sleep(0.2)
                    continue
                with suppress(QrDecodeError):
                    await self.process_serial_line(line)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive serial guard
                _logger.warning(
                    "workstation_qr_serial_read_error",
                    **scrub_value({"detail": str(exc)[:180]}),
                )
                await asyncio.sleep(0.5)

    def start_serial_listener(self) -> None:
        """Start background USB serial/HID QR reader loop when configured."""
        if (
            self._enabled
            and self._serial_listener is not None
            and (self._listener_task is None or self._listener_task.done())
        ):
            self._stop_event.clear()
            self._listener_task = asyncio.create_task(self._serial_loop())

    async def stop_serial_listener(self) -> None:
        """Stop background USB serial/HID QR listener cleanly."""
        self._stop_event.set()
        if self._listener_task is not None:
            self._listener_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._listener_task
            self._listener_task = None
        if self._serial_listener is not None:
            await self._serial_listener.close()

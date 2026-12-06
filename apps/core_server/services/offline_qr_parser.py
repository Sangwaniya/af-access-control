"""100% RAM-only offline compressed/XML/JSON visitor QR demographic parser.

DPDP-23 Invariant: National identification numbers (Aadhaar, RRN, MyNumber, etc.)
are NEVER returned, hashed, masked, stored, or echoed anywhere.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import xml.parsers.expat as expat
import zlib
from collections.abc import Mapping
from typing import Any
from xml.parsers.expat import ExpatError

from pydantic import ValidationError

from core_server.logging_guard import REDACTED_MARKER, scrub_text
from shared_contracts.schemas import ParsedOfflineVisitorDemographics

_MAX_DECOMPRESSED_BYTES = 4_000_000
_MAX_EMBEDDED_PHOTO_BYTES = 900_000
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_ANY_DIGIT_SEQ_RE = re.compile(r"\d+")
_ALLOWED_XML_PHOTO_TAGS = frozenset({"pht", "photo", "photo_b64", "embedded_photo_b64"})
_FORBIDDEN_XML_DECL_RE = re.compile(r"<!\s*(?:doctype|entity)\b", re.IGNORECASE)


class OfflineQrParseError(ValueError):
    """Raised when an offline visitor QR payload cannot be decoded or lacks visitor fields."""


def _safe_zlib_decompress(raw_bytes: bytes) -> bytes:
    """Decompress zlib or gzip bytes while guarding against zip-bomb expansion."""
    for wbits in (zlib.MAX_WBITS, 16 + zlib.MAX_WBITS):
        decompressor = zlib.decompressobj(wbits)
        try:
            out = decompressor.decompress(raw_bytes, _MAX_DECOMPRESSED_BYTES + 1)
            out += decompressor.flush(_MAX_DECOMPRESSED_BYTES + 1 - len(out))
        except zlib.error:
            continue
        if len(out) > _MAX_DECOMPRESSED_BYTES:
            raise OfflineQrParseError("Decompressed QR payload exceeds safe size limit")
        if out:
            return out
    raise OfflineQrParseError("Unable to decompress offline QR payload")


def _try_base64_decode(text: str) -> bytes | None:
    compact = "".join(text.split())
    if not compact or not compact.isascii():
        return None
    padding = "=" * (-len(compact) % 4)
    padded = f"{compact}{padding}"
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(padded.encode("ascii"))
            if decoded:
                return decoded
        except (binascii.Error, UnicodeEncodeError, ValueError):
            continue
    return None


def _parse_safe_xml_demographics(xml_bytes: bytes) -> dict[str, Any]:
    """Parse XML strictly without DTD/ENTITY support, allowlisting benign fields only."""
    xml_text = xml_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if _FORBIDDEN_XML_DECL_RE.search(xml_text):
        raise OfflineQrParseError("XML DTD/ENTITY declarations are forbidden")

    collected: dict[str, str] = {}
    photo_chunks: list[str] = []
    current_tag_lower: list[str] = []

    def _reject_dtd(*_args: Any, **_kwargs: Any) -> None:
        raise OfflineQrParseError("XML DTD/ENTITY declarations are forbidden")

    def _on_start(name: str, attrs: dict[str, str]) -> None:
        current_tag_lower.append(name.lower())
        for attr_key, attr_val in attrs.items():
            key_lower = attr_key.strip().lower()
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
        raise OfflineQrParseError("Malformed XML offline visitor QR payload") from exc

    if photo_chunks and "photo" not in collected:
        joined = "".join(photo_chunks).strip()
        if joined:
            collected["photo"] = joined
    return collected


def _parse_uidai_delimited(decompressed: bytes) -> dict[str, Any]:
    """Parse UIDAI Secure QR byte-delimited (0xFF) format while discarding reference_id."""
    tokens = decompressed.split(b"\xff")
    idx = 0
    if idx < len(tokens) and tokens[idx] in {b"V2", b"V3", b"V4", b"V5"}:
        idx += 1
    if idx < len(tokens) and tokens[idx] in {b"0", b"1", b"2", b"3", b"4", b"5"}:
        idx += 1

    # Token at `idx` is UIDAI reference_id (contains Aadhaar last 4 + timestamp) -> DISCARD!
    idx += 1
    fields = [tok.decode("utf-8", errors="ignore").strip() for tok in tokens[idx : idx + 15]]
    if not fields or not fields[0]:
        raise OfflineQrParseError("Compressed binary QR lacks visitor name")

    result: dict[str, Any] = {"name": fields[0]}
    if len(fields) > 1 and fields[1]:
        result["dob"] = fields[1]
    if len(fields) > 2 and fields[2]:
        result["gender"] = fields[2]
    if len(fields) > 13 and fields[13]:
        result["vtc"] = fields[13]
    elif len(fields) > 7 and fields[7]:
        result["loc"] = fields[7]
    if len(fields) > 4 and fields[4]:
        result["dist"] = fields[4]
    if len(fields) > 10 and fields[10]:
        result["state"] = fields[10]
    return result


def _decode_to_raw_mapping(raw_qr_payload: str) -> dict[str, Any]:
    stripped = raw_qr_payload.strip()
    if not stripped:
        raise OfflineQrParseError("Offline QR payload must not be empty")

    candidate_bytes: bytes | None = None
    if stripped.startswith("{") or stripped.startswith("<"):
        candidate_bytes = stripped.encode("utf-8")
    elif stripped.isascii() and stripped.isdigit():
        big_int = int(stripped)
        if big_int <= 0:
            raise OfflineQrParseError("Numeric QR payload must be positive")
        raw_bytes = big_int.to_bytes((big_int.bit_length() + 7) // 8, "big")
        candidate_bytes = _safe_zlib_decompress(raw_bytes)
    else:
        decoded = _try_base64_decode(stripped)
        if decoded is None:
            raise OfflineQrParseError("Unsupported offline QR payload encoding")
        try:
            candidate_bytes = _safe_zlib_decompress(decoded)
        except OfflineQrParseError:
            candidate_bytes = decoded

    text_preview = candidate_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if text_preview.startswith("{"):
        try:
            parsed_json = json.loads(text_preview)
        except json.JSONDecodeError as exc:
            raise OfflineQrParseError("Malformed JSON offline visitor QR payload") from exc
        if not isinstance(parsed_json, Mapping):
            raise OfflineQrParseError("JSON offline visitor QR payload must be an object")
        return {str(k).lower(): v for k, v in parsed_json.items()}
    if text_preview.startswith("<"):
        return _parse_safe_xml_demographics(candidate_bytes)
    if b"\xff" in candidate_bytes:
        return _parse_uidai_delimited(candidate_bytes)

    raise OfflineQrParseError("Unrecognized offline visitor QR demographic structure")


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
    for direct_key in ("locality_city_state", "locality"):
        direct_val = raw_map.get(direct_key)
        if isinstance(direct_val, str) and direct_val.strip():
            cleaned = scrub_text(" ".join(direct_val.split()))
            if REDACTED_MARKER not in cleaned:
                return cleaned

    parts: list[str] = []
    seen_lower: set[str] = set()
    for keys in (
        ("vtc", "city", "town", "loc"),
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


def _extract_photo_b64(raw_map: Mapping[str, Any]) -> str | None:
    for key in ("embedded_photo_b64", "photo_b64", "photo", "pht"):
        val = raw_map.get(key)
        if not isinstance(val, str) or not val.strip():
            continue
        compact = "".join(val.split())
        if not compact.isascii():
            continue
        try:
            decoded = base64.b64decode(compact.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError):
            continue
        if 1 <= len(decoded) <= _MAX_EMBEDDED_PHOTO_BYTES:
            return base64.b64encode(decoded).decode("ascii")
    return None


def parse_offline_visitor_qr(raw_qr_payload: str) -> ParsedOfflineVisitorDemographics:
    """Parse an offline visitor QR strictly in RAM, discarding all national ID digits."""
    raw_map = _decode_to_raw_mapping(raw_qr_payload)

    raw_name = raw_map.get("full_name") or raw_map.get("name") or raw_map.get("n")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise OfflineQrParseError("Offline QR payload is missing visitor name")
    clean_name = scrub_text(" ".join(raw_name.split()))
    if REDACTED_MARKER in clean_name:
        raise OfflineQrParseError("Visitor name violates DPDP-23 national ID redaction invariant")

    try:
        return ParsedOfflineVisitorDemographics(
            full_name=clean_name,
            year_of_birth=_extract_year_of_birth(raw_map),
            gender=_extract_clean_gender(raw_map),
            locality_city_state=_extract_locality(raw_map),
            embedded_photo_b64=_extract_photo_b64(raw_map),
            id_redaction_marker=REDACTED_MARKER,
            verified_offline_qr=True,
        )
    except ValidationError as exc:
        raise OfflineQrParseError(
            "Extracted visitor demographics failed DPDP-23 validation"
        ) from exc

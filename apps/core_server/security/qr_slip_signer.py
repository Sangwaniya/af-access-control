"""Offline HMAC-SHA256 QR sticky-slip signer and verifier for card-back pass labels."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from uuid import UUID

from core_server.config import Settings

_QR_PREFIX = "AFS1"
_DOMAIN_SEPARATION_PREFIX = b"afs-qr-sticky-slip-v1:"


class InvalidQrSlipError(ValueError):
    """Raised when a QR sticky-slip token is malformed, tampered, or version-rotated."""


@dataclass(frozen=True, slots=True)
class QrSlipClaims:
    """Verified minimal offline identifiers decoded from an AFS1 QR sticky-slip."""

    identity_id: UUID
    device_pin: int
    display_pass_code: str
    qr_slip_version: int


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(encoded: str) -> bytes:
    if not encoded:
        raise InvalidQrSlipError("Empty QR sticky-slip segment")
    padding = "=" * (-len(encoded) % 4)
    try:
        decoded = base64.urlsafe_b64decode(f"{encoded}{padding}".encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise InvalidQrSlipError("Malformed QR sticky-slip base64url segment") from exc
    if _b64u_encode(decoded) != encoded:
        raise InvalidQrSlipError("Non-canonical QR sticky-slip base64url encoding")
    return decoded


class QrSlipSigner:
    """Issues and verifies compact HMAC-SHA256 QR sticky-slip tokens with zero PII."""

    def __init__(self, secret_key: str) -> None:
        if len(secret_key) < 32:
            raise ValueError("QR signing key material must be at least 32 characters")
        self._secret = secret_key.encode("utf-8")

    @classmethod
    def from_settings(cls, settings: Settings) -> QrSlipSigner:
        """Construct QrSlipSigner using runtime AUTH_TOKEN_SECRET."""
        return cls(secret_key=settings.AUTH_TOKEN_SECRET)

    def _compute_mac_b64(self, payload_bytes: bytes) -> str:
        digest = hmac.new(
            self._secret,
            _DOMAIN_SEPARATION_PREFIX + payload_bytes,
            hashlib.sha256,
        ).digest()
        return _b64u_encode(digest)

    def sign_slip(
        self,
        *,
        identity_id: UUID,
        device_pin: int,
        display_pass_code: str,
        qr_slip_version: int,
    ) -> str:
        """Generate a tamper-proof AFS1.<payload>.<mac> token with minimal pass IDs only."""
        if device_pin < 1:
            raise ValueError("device_pin must be a positive integer")
        if qr_slip_version < 1:
            raise ValueError("qr_slip_version must be >= 1")
        cleaned_code = display_pass_code.strip()
        if not cleaned_code:
            raise ValueError("display_pass_code must not be blank")

        payload = {
            "i": str(identity_id),
            "p": device_pin,
            "c": cleaned_code,
            "v": qr_slip_version,
        }
        payload_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        payload_b64 = _b64u_encode(payload_bytes)
        mac_b64 = self._compute_mac_b64(payload_bytes)
        return f"{_QR_PREFIX}.{payload_b64}.{mac_b64}"

    def verify_token(
        self,
        token: str,
        *,
        expected_version: int | None = None,
        expected_identity_id: UUID | None = None,
    ) -> QrSlipClaims:
        """Verify HMAC-SHA256 domain-separated signature, structure, and optional live version."""
        parts = token.strip().split(".")
        if len(parts) != 3 or parts[0] != _QR_PREFIX:
            raise InvalidQrSlipError("Malformed QR sticky-slip token prefix or format")

        _, payload_b64, sig_b64 = parts
        payload_bytes = _b64u_decode(payload_b64)
        expected_sig = self._compute_mac_b64(payload_bytes)
        if not hmac.compare_digest(sig_b64, expected_sig):
            raise InvalidQrSlipError("QR sticky-slip HMAC verification failed")

        try:
            raw_obj = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidQrSlipError("Corrupted QR sticky-slip JSON payload") from exc

        if not isinstance(raw_obj, dict) or set(raw_obj.keys()) != {"i", "p", "c", "v"}:
            raise InvalidQrSlipError("Unexpected QR sticky-slip payload schema")

        raw_id = raw_obj["i"]
        raw_pin = raw_obj["p"]
        raw_code = raw_obj["c"]
        raw_ver = raw_obj["v"]
        if (
            not isinstance(raw_id, str)
            or type(raw_pin) is not int
            or raw_pin < 1
            or not isinstance(raw_code, str)
            or not raw_code.strip()
            or type(raw_ver) is not int
            or raw_ver < 1
        ):
            raise InvalidQrSlipError("Invalid QR sticky-slip claim types or bounds")

        try:
            parsed_id = UUID(raw_id)
        except ValueError as exc:
            raise InvalidQrSlipError("Invalid UUID in QR sticky-slip payload") from exc

        if expected_identity_id is not None and parsed_id != expected_identity_id:
            raise InvalidQrSlipError("QR sticky-slip identity mismatch")
        if expected_version is not None and raw_ver != expected_version:
            raise InvalidQrSlipError(
                f"QR sticky-slip version mismatch: token v{raw_ver} != live v{expected_version}"
            )

        return QrSlipClaims(
            identity_id=parsed_id,
            device_pin=raw_pin,
            display_pass_code=raw_code,
            qr_slip_version=raw_ver,
        )

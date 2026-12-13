"""Single-use 60-second live Face/Fingerprint Approver Stamp Ticket engine."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from core_server.config import Settings
from shared_contracts.enums import DeviceOperationalMode, SystemRole, VerificationMethod
from shared_contracts.schemas import ApproverStampRecord

_TICKET_VERSION = "apv1"
_ALLOWED_APPROVER_ROLES = frozenset({SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER})
_ALLOWED_TERMINAL_MODES = frozenset(
    {DeviceOperationalMode.PASS_GATE_ENROLL_IN, DeviceOperationalMode.ENROLLMENT_DESK}
)
_ALLOWED_BIOMETRICS = frozenset({VerificationMethod.FACE, VerificationMethod.FINGERPRINT})


class ApproverBiometricError(ValueError):
    """Raised when biometric factor, terminal mode, or operator approval authority is invalid."""


class TicketValidationError(ValueError):
    """Raised when an approver ticket is malformed, expired, tampered, or action-mismatched."""


class TicketReplayError(ValueError):
    """Raised when an already-consumed approver ticket nonce is replayed."""


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    try:
        return base64.urlsafe_b64decode(f"{encoded}{padding}".encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise TicketValidationError("Malformed approver ticket encoding") from exc


class _TicketNonceStore:
    """Valkey-backed nonce store with async-safe in-memory TTL fallback (Island Mode)."""

    def __init__(self, valkey: aioredis.Redis[str] | None = None) -> None:
        self._valkey = valkey
        self._lock = asyncio.Lock()
        self._mem_nonces: dict[str, float] = {}

    @staticmethod
    def _valkey_key(nonce: str) -> str:
        return f"afs:approver_nonce:{nonce}"

    def _purge_expired_locked(self, now_mono: float) -> None:
        expired = [key for key, exp_mono in self._mem_nonces.items() if exp_mono <= now_mono]
        for key in expired:
            del self._mem_nonces[key]

    async def store_nonce(self, nonce: str, ttl_sec: int) -> None:
        """Persist single-use nonce in Valkey, falling back cleanly to memory store."""
        if self._valkey is not None:
            try:
                async with asyncio.timeout(0.25):
                    await self._valkey.set(self._valkey_key(nonce), "1", ex=ttl_sec)
                return
            except (OSError, TimeoutError, RedisError):
                pass

        async with self._lock:
            now_mono = time.monotonic()
            self._purge_expired_locked(now_mono)
            self._mem_nonces[nonce] = now_mono + ttl_sec

    async def consume_nonce(self, nonce: str) -> bool:
        """Atomically consume a nonce once; return False if missing, expired, or replayed."""
        if self._valkey is not None:
            try:
                async with asyncio.timeout(0.25):
                    deleted_val = await self._valkey.getdel(self._valkey_key(nonce))
                if deleted_val is not None:
                    return True
            except (OSError, TimeoutError, RedisError):
                pass

        async with self._lock:
            now_mono = time.monotonic()
            self._purge_expired_locked(now_mono)
            exp_mono = self._mem_nonces.pop(nonce, None)
            return exp_mono is not None and exp_mono > now_mono

    async def is_nonce_active(self, nonce: str) -> bool:
        """Check whether an issued nonce still exists and has not been consumed yet."""
        if self._valkey is not None:
            try:
                async with asyncio.timeout(0.25):
                    exists_count = await self._valkey.exists(self._valkey_key(nonce))
                if exists_count:
                    return True
            except (OSError, TimeoutError, RedisError):
                pass

        async with self._lock:
            now_mono = time.monotonic()
            self._purge_expired_locked(now_mono)
            exp_mono = self._mem_nonces.get(nonce)
            return exp_mono is not None and exp_mono > now_mono


class ApproverTicketManager:
    """Mints and atomically consumes 60-second single-use biometric approver tickets."""

    def __init__(
        self,
        secret_key: str,
        *,
        ttl_sec: int = 60,
        timezone_name: str = "Asia/Kolkata",
        valkey: aioredis.Redis[str] | None = None,
    ) -> None:
        if len(secret_key) < 32:
            raise ValueError("Signing key material must be at least 32 characters")
        self._secret = secret_key.encode("utf-8")
        self._ttl_sec = ttl_sec
        self._tz = ZoneInfo(timezone_name)
        self._store = _TicketNonceStore(valkey=valkey)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        valkey: aioredis.Redis[str] | None = None,
    ) -> ApproverTicketManager:
        """Construct ApproverTicketManager from runtime Settings and optional Valkey client."""
        return cls(
            secret_key=settings.AUTH_TOKEN_SECRET,
            ttl_sec=settings.APPROVER_TICKET_TTL_SEC,
            timezone_name=settings.TIMEZONE,
            valkey=valkey,
        )

    def _sign(self, signing_input: str) -> str:
        digest = hmac.new(self._secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        return _b64u_encode(digest)

    async def mint_ticket(
        self,
        *,
        approver_id: UUID,
        approver_service_no: str,
        approver_rank: str,
        approver_full_name: str,
        role: SystemRole,
        can_approve_passes: bool,
        verify_method: VerificationMethod,
        device_serial: str,
        device_display_name: str,
        device_mode: DeviceOperationalMode,
        action: str,
        now: datetime | None = None,
    ) -> tuple[str, ApproverStampRecord, datetime]:
        """Validate approver authority, terminal mode, and live biometric; mint 60s ticket."""
        if role not in _ALLOWED_APPROVER_ROLES or not can_approve_passes:
            raise ApproverBiometricError(
                "Approver stamp requires MASTER_ADMIN or PASS_AUTHORIZER with CAN_APPROVE_PASS"
            )
        if device_mode not in _ALLOWED_TERMINAL_MODES:
            raise ApproverBiometricError(
                f"Terminal mode {device_mode.value} is not authorized for biometric approvals; "
                "requires PASS_GATE_ENROLL_IN or ENROLLMENT_DESK"
            )
        if verify_method not in _ALLOWED_BIOMETRICS:
            raise ApproverBiometricError(
                f"Approver stamp requires live FACE or FINGERPRINT; {verify_method.value} rejected"
            )

        return await self._issue_signed_ticket(
            approver_id=approver_id,
            approver_service_no=approver_service_no,
            approver_rank=approver_rank,
            approver_full_name=approver_full_name,
            verify_method=verify_method,
            device_serial=device_serial,
            device_display_name=device_display_name,
            action=action,
            now=now,
        )

    async def mint_bootstrap_password_ticket(
        self,
        *,
        approver_id: UUID,
        approver_service_no: str,
        approver_rank: str,
        approver_full_name: str,
        role: SystemRole,
        can_approve_passes: bool,
        action: str,
        now: datetime | None = None,
    ) -> tuple[str, ApproverStampRecord, datetime]:
        """Mint single-use ticket via ID+password before any approving officer enrolls on FRT."""
        if role not in _ALLOWED_APPROVER_ROLES or not can_approve_passes:
            raise ApproverBiometricError(
                "Bootstrap approval requires MASTER_ADMIN or PASS_AUTHORIZER with CAN_APPROVE_PASS"
            )
        return await self._issue_signed_ticket(
            approver_id=approver_id,
            approver_service_no=approver_service_no,
            approver_rank=approver_rank,
            approver_full_name=approver_full_name,
            verify_method=VerificationMethod.FACE,
            device_serial="BOOTSTRAP-PASSWORD",
            device_display_name="Admin ID+Password Bootstrap (Pre-Biometric)",
            action=action,
            now=now,
        )

    async def _issue_signed_ticket(
        self,
        *,
        approver_id: UUID,
        approver_service_no: str,
        approver_rank: str,
        approver_full_name: str,
        verify_method: VerificationMethod,
        device_serial: str,
        device_display_name: str,
        action: str,
        now: datetime | None = None,
    ) -> tuple[str, ApproverStampRecord, datetime]:
        approved_at = (now or datetime.now(self._tz)).astimezone(self._tz)
        expires_at = approved_at + timedelta(seconds=self._ttl_sec)
        stamp = ApproverStampRecord(
            approver_identity_id=approver_id,
            approver_service_no=approver_service_no,
            approver_rank=approver_rank,
            approver_full_name=approver_full_name,
            verify_method=verify_method,
            device_serial=device_serial,
            device_display_name=device_display_name,
            approved_at=approved_at,
        )

        nonce = uuid4().hex
        payload: dict[str, Any] = {
            "nonce": nonce,
            "action": action.strip(),
            "iat": int(approved_at.astimezone(UTC).timestamp()),
            "exp": int(expires_at.astimezone(UTC).timestamp()),
            "stamp": stamp.model_dump(mode="json"),
        }
        canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        signing_input = f"{_TICKET_VERSION}.{_b64u_encode(canonical)}"
        ticket = f"{signing_input}.{self._sign(signing_input)}"

        await self._store.store_nonce(nonce, self._ttl_sec)
        return (ticket, stamp, expires_at)

    async def is_ticket_active(
        self,
        ticket_str: str,
        now: datetime | None = None,
    ) -> bool:
        """Return True iff ticket signature, TTL, and unconsumed single-use nonce are active."""
        parts = ticket_str.split(".")
        if len(parts) != 3 or parts[0] != _TICKET_VERSION:
            return False

        version, payload_b64, sig_b64 = parts
        expected_sig = self._sign(f"{version}.{payload_b64}")
        if not hmac.compare_digest(sig_b64, expected_sig):
            return False

        try:
            payload = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
            if not isinstance(payload, dict):
                return False
            nonce = str(payload["nonce"])
            exp_ts = int(payload["exp"])
        except (
            TicketValidationError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ):
            return False

        current_ts = int((now or datetime.now(UTC)).astimezone(UTC).timestamp())
        if current_ts >= exp_ts:
            return False

        return await self._store.is_nonce_active(nonce)

    async def consume_ticket(
        self,
        ticket_str: str,
        expected_action: str,
        now: datetime | None = None,
    ) -> ApproverStampRecord:
        """Verify ticket signature, TTL, and action, then burn single-use nonce atomically."""
        parts = ticket_str.split(".")
        if len(parts) != 3 or parts[0] != _TICKET_VERSION:
            raise TicketValidationError("Malformed approver ticket format")

        version, payload_b64, sig_b64 = parts
        expected_sig = self._sign(f"{version}.{payload_b64}")
        if not hmac.compare_digest(sig_b64, expected_sig):
            raise TicketValidationError("Approver ticket signature mismatch")

        try:
            payload = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TicketValidationError("Corrupted approver ticket payload") from exc

        if not isinstance(payload, dict):
            raise TicketValidationError("Invalid approver ticket claims")

        try:
            nonce = str(payload["nonce"])
            action = str(payload["action"])
            exp_ts = int(payload["exp"])
            stamp = ApproverStampRecord.model_validate(payload["stamp"])
        except (KeyError, TypeError, ValueError) as exc:
            raise TicketValidationError("Incomplete or invalid approver ticket claims") from exc

        if action != expected_action.strip():
            raise TicketValidationError(
                f"Approver ticket action mismatch: expected {expected_action!r}, got {action!r}"
            )

        current_ts = int((now or datetime.now(UTC)).astimezone(UTC).timestamp())
        if current_ts >= exp_ts:
            raise TicketValidationError("Approver biometric ticket expired")

        consumed = await self._store.consume_nonce(nonce)
        if not consumed:
            raise TicketReplayError("Approver biometric ticket already consumed or expired")

        return stamp

    async def consume_ticket_any(
        self,
        ticket_str: str,
        allowed_actions: Sequence[str],
        now: datetime | None = None,
    ) -> ApproverStampRecord:
        """Consume a single-use ticket permitting any action in allowed_actions."""
        if not allowed_actions:
            raise TicketValidationError("No allowed approver actions specified")
        last_exc: Exception | None = None
        for idx, expected_action in enumerate(allowed_actions):
            try:
                return await self.consume_ticket(
                    ticket_str,
                    expected_action=expected_action,
                    now=now,
                )
            except TicketValidationError as exc:
                last_exc = exc
                if "action mismatch" in str(exc).lower() and idx + 1 < len(allowed_actions):
                    continue
                raise
        raise last_exc or TicketValidationError("Invalid approver ticket action")

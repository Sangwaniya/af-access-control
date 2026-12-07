"""AES-256-GCM cryptographic vault with AAD context binding and key rotation."""

import base64
import binascii
import os
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core_server.config import Settings

_ENVELOPE_VERSION = "v1"
_NONCE_LEN_BYTES = 12
_AES256_KEY_BYTES = 32


class VaultConfigurationError(ValueError):
    """Raised when vault encryption keys or identifiers are misconfigured."""


class VaultIntegrityError(ValueError):
    """Raised when envelope parsing, AAD verification, or GCM authentication fails."""


def _decode_aes256_key(key_id: str, key_b64: str) -> bytes:
    cleaned_id = key_id.strip()
    if not cleaned_id or ":" in cleaned_id:
        raise VaultConfigurationError(f"Invalid encryption key_id: {key_id!r}")
    try:
        key_bytes = base64.b64decode(key_b64.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise VaultConfigurationError(f"Key {cleaned_id!r} is not valid base64") from exc
    if len(key_bytes) != _AES256_KEY_BYTES:
        raise VaultConfigurationError(f"Key {cleaned_id!r} must decode to 32 bytes")
    return key_bytes


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64u_decode(encoded: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(encoded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise VaultIntegrityError("Corrupted base64url segment in vault envelope") from exc


def _require_aad(aad_context: str) -> bytes:
    cleaned = aad_context.strip()
    if not cleaned:
        raise VaultIntegrityError("Non-empty aad_context is mandatory for vault operations")
    return cleaned.encode("utf-8")


class CryptoVault:
    """Encrypts and authenticates sensitive payloads with AES-256-GCM + AAD."""

    def __init__(
        self,
        active_key_id: str,
        active_key_b64: str,
        retired_keys_b64: Mapping[str, str] | None = None,
    ) -> None:
        self._active_key_id = active_key_id.strip()
        self._active_key = _decode_aes256_key(self._active_key_id, active_key_b64)
        self._keys: dict[str, bytes] = {self._active_key_id: self._active_key}
        if retired_keys_b64:
            for retired_id, retired_b64 in retired_keys_b64.items():
                clean_retired = retired_id.strip()
                if clean_retired == self._active_key_id:
                    raise VaultConfigurationError("Retired key_id collides with active_key_id")
                self._keys[clean_retired] = _decode_aes256_key(clean_retired, retired_b64)

    @classmethod
    def from_settings(cls, settings: Settings) -> "CryptoVault":
        """Instantiate CryptoVault using Settings active and retired keys."""
        return cls(
            active_key_id=settings.ACTIVE_KEY_ID,
            active_key_b64=settings.MASTER_ENCRYPTION_KEY_B64,
            retired_keys_b64=settings.RETIRED_ENCRYPTION_KEYS,
        )

    @property
    def active_key_id(self) -> str:
        """Return the currently active encryption key identifier."""
        return self._active_key_id

    def encrypt_bytes(self, plaintext: bytes, aad_context: str) -> bytes:
        """Encrypt raw bytes using the active AES-256-GCM key and AAD context."""
        aad_bytes = _require_aad(aad_context)
        nonce = os.urandom(_NONCE_LEN_BYTES)
        ciphertext = AESGCM(self._active_key).encrypt(nonce, plaintext, aad_bytes)
        envelope = (
            f"{_ENVELOPE_VERSION}:{self._active_key_id}:"
            f"{_b64u_encode(nonce)}:{_b64u_encode(ciphertext)}"
        )
        return envelope.encode("ascii")

    def decrypt_bytes(self, envelope_bytes: bytes, aad_context: str) -> bytes:
        """Authenticate and decrypt a v1 vault byte envelope using active or retired keys."""
        try:
            envelope = envelope_bytes.decode("ascii")
        except UnicodeDecodeError as exc:
            raise VaultIntegrityError("Malformed vault envelope encoding") from exc
        return self._decrypt_envelope_to_bytes(envelope, aad_context)

    def encrypt_str(self, plaintext: str, aad_context: str) -> str:
        """Encrypt UTF-8 plaintext using the active AES-256-GCM key and AAD context."""
        return self.encrypt_bytes(plaintext.encode("utf-8"), aad_context).decode("ascii")

    def _decrypt_envelope_to_bytes(self, envelope: str, aad_context: str) -> bytes:
        aad_bytes = _require_aad(aad_context)
        parts = envelope.split(":")
        if len(parts) != 4 or parts[0] != _ENVELOPE_VERSION:
            raise VaultIntegrityError("Malformed vault envelope header")

        _, key_id, nonce_b64, ciphertext_b64 = parts
        key_bytes = self._keys.get(key_id)
        if key_bytes is None:
            raise VaultIntegrityError(f"Unknown vault encryption key_id: {key_id!r}")

        nonce = _b64u_decode(nonce_b64)
        if len(nonce) != _NONCE_LEN_BYTES:
            raise VaultIntegrityError("Invalid AES-GCM nonce length")
        ciphertext = _b64u_decode(ciphertext_b64)

        try:
            return AESGCM(key_bytes).decrypt(nonce, ciphertext, aad_bytes)
        except InvalidTag as exc:
            raise VaultIntegrityError("AES-GCM authentication failed or AAD mismatch") from exc

    def decrypt_str(self, envelope: str, aad_context: str) -> str:
        """Authenticate and decrypt a v1 vault envelope using active or retired keys."""
        plaintext_bytes = self._decrypt_envelope_to_bytes(envelope, aad_context)
        try:
            return plaintext_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VaultIntegrityError("Decrypted payload is not valid UTF-8") from exc

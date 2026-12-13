"""Ed25519 release signing, verification, and hardened .afspkg archive extraction."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import posixpath
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from shared_contracts.schemas import AfsReleaseManifest, SignedAfspkgEnvelope

RELEASE_SIGNATURE_DOMAIN: Final[bytes] = b"AFS-SULUR-RELEASE-V1:"
MAX_AFSPKG_CONTAINER_BYTES: Final[int] = 262_144_000
MAX_UNCOMPRESSED_PAYLOAD_BYTES: Final[int] = 262_144_000
MAX_TAR_MEMBER_COUNT: Final[int] = 4096

_OUTER_MANIFEST_NAME: Final[str] = "manifest.json"
_OUTER_SIG_NAME: Final[str] = "signature.ed25519.b64"
_OUTER_PAYLOAD_NAME: Final[str] = "payload.tar.gz"
_EXPECTED_OUTER_ENTRIES: Final[frozenset[str]] = frozenset(
    {_OUTER_MANIFEST_NAME, _OUTER_SIG_NAME, _OUTER_PAYLOAD_NAME}
)
_SEMVER_PARSE_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$")


class ReleaseCryptoError(ValueError):
    """Base error for Ed25519 key parsing or release signature verification failures."""


class ReleaseSignatureError(ReleaseCryptoError):
    """Raised when an .afspkg fails Ed25519 signature or digest verification."""


class ReleaseArchiveSecurityError(ReleaseCryptoError):
    """Raised when an .afspkg violates tar-slip, symlink, or size-cap safety rules."""


@dataclass(frozen=True, slots=True)
class VerifiedAfspkgBundle:
    """Cryptographically verified .afspkg bundle ready for transactional rollout."""

    manifest: AfsReleaseManifest
    signature_b64: str
    package_sha256: str
    package_byte_size: int
    payload_tar_bytes: bytes
    payload_entries: tuple[str, ...]


def canonical_manifest_bytes(manifest: AfsReleaseManifest) -> bytes:
    """Serialize AfsReleaseManifest deterministically for Ed25519 signing/verification."""
    encoded = json.dumps(
        manifest.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return encoded.encode("utf-8")


def default_dev_ed25519_keypair() -> tuple[str, str]:
    """Return a deterministic Ed25519 development/test keypair (private_b64, public_b64)."""
    raw_seed = hashlib.sha256(b"afs-sulur-dev-ed25519-release-anchor-v1").digest()
    private_key = Ed25519PrivateKey.from_private_bytes(raw_seed)
    public_raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return (
        base64.b64encode(raw_seed).decode("ascii"),
        base64.b64encode(public_raw).decode("ascii"),
    )


def generate_ed25519_keypair() -> tuple[str, str]:
    """Generate a fresh random Ed25519 keypair encoded as base64 raw 32-byte keys."""
    private_key = Ed25519PrivateKey.generate()
    private_raw = private_key.private_bytes(
        Encoding.Raw,
        PrivateFormat.Raw,
        NoEncryption(),
    )
    public_raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return (
        base64.b64encode(private_raw).decode("ascii"),
        base64.b64encode(public_raw).decode("ascii"),
    )


def decode_ed25519_public_key(public_key_b64: str) -> Ed25519PublicKey:
    """Decode and validate a base64 raw 32-byte Ed25519 public key."""
    try:
        raw = base64.b64decode(public_key_b64.strip().encode("ascii"), validate=True)
    except Exception as exc:
        raise ReleaseCryptoError("Invalid base64 encoding for Ed25519 public key") from exc
    if len(raw) != 32:
        raise ReleaseCryptoError(f"Ed25519 public key must be 32 bytes, got {len(raw)}")
    return Ed25519PublicKey.from_public_bytes(raw)


def decode_ed25519_private_key(private_key_b64: str) -> Ed25519PrivateKey:
    """Decode and validate a base64 raw 32-byte Ed25519 private seed."""
    try:
        raw = base64.b64decode(private_key_b64.strip().encode("ascii"), validate=True)
    except Exception as exc:
        raise ReleaseCryptoError("Invalid base64 encoding for Ed25519 private key") from exc
    if len(raw) != 32:
        raise ReleaseCryptoError(f"Ed25519 private key must be 32 bytes, got {len(raw)}")
    return Ed25519PrivateKey.from_private_bytes(raw)


def public_key_fingerprint_sha256(public_key_b64: str) -> str:
    """Return lowercase SHA-256 hex fingerprint of the pinned 32-byte Ed25519 public key."""
    pub = decode_ed25519_public_key(public_key_b64)
    raw = pub.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()


def parse_semver_key(version: str) -> tuple[int, int, int, int, str]:
    """Convert semantic version string into comparable tuple (major, minor, patch, stable, pre)."""
    match = _SEMVER_PARSE_RE.match(version.strip())
    if match is None:
        raise ReleaseCryptoError(f"Invalid semantic version: {version!r}")
    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))
    prerelease = match.group(4) or ""
    is_stable = 1 if prerelease == "" else 0
    return (major, minor, patch, is_stable, prerelease)


def compare_semver(left: str, right: str) -> int:
    """Return -1 if left < right, 0 if equal, +1 if left > right."""
    left_key = parse_semver_key(left)
    right_key = parse_semver_key(right)
    if left_key < right_key:
        return -1
    if left_key > right_key:
        return 1
    return 0


def sign_manifest(manifest: AfsReleaseManifest, private_key_b64: str) -> str:
    """Sign canonical manifest bytes using Ed25519 and return base64 signature."""
    private_key = decode_ed25519_private_key(private_key_b64)
    payload = RELEASE_SIGNATURE_DOMAIN + canonical_manifest_bytes(manifest)
    signature = private_key.sign(payload)
    return base64.b64encode(signature).decode("ascii")


def build_payload_tar_gz(files: dict[str, bytes]) -> bytes:
    """Create deterministic compressed tar.gz payload bytes from relative path -> content."""
    if not files:
        raise ReleaseArchiveSecurityError("Release payload must contain at least one file")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
        for rel_path in sorted(files):
            normalized = _validate_relative_archive_path(rel_path)
            content = files[rel_path]
            info = tarfile.TarInfo(name=normalized)
            info.size = len(content)
            info.mode = 0o644
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            archive.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def build_signed_afspkg_bytes(
    *,
    manifest: AfsReleaseManifest,
    payload_tar_bytes: bytes,
    private_key_b64: str,
) -> tuple[bytes, SignedAfspkgEnvelope]:
    """Assemble and Ed25519-sign a complete .afspkg container archive."""
    actual_sha256 = hashlib.sha256(payload_tar_bytes).hexdigest()
    if actual_sha256 != manifest.payload_tar_sha256:
        raise ReleaseArchiveSecurityError(
            "payload_tar_sha256 in manifest does not match supplied payload_tar_bytes"
        )
    if len(payload_tar_bytes) != manifest.payload_byte_size:
        raise ReleaseArchiveSecurityError(
            "payload_byte_size in manifest does not match supplied payload_tar_bytes"
        )

    validate_payload_tar_safety(payload_tar_bytes)
    signature_b64 = sign_manifest(manifest, private_key_b64)
    envelope = SignedAfspkgEnvelope(
        manifest=manifest,
        signature_b64=signature_b64,
        signature_algo="Ed25519",
    )

    manifest_bytes = canonical_manifest_bytes(manifest)
    sig_bytes = signature_b64.encode("ascii")

    outer_buf = io.BytesIO()
    with tarfile.open(fileobj=outer_buf, mode="w:gz", format=tarfile.PAX_FORMAT) as outer:
        for name, raw in (
            (_OUTER_MANIFEST_NAME, manifest_bytes),
            (_OUTER_SIG_NAME, sig_bytes),
            (_OUTER_PAYLOAD_NAME, payload_tar_bytes),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(raw)
            info.mode = 0o644
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            outer.addfile(info, io.BytesIO(raw))

    return outer_buf.getvalue(), envelope


def _validate_relative_archive_path(raw_name: str) -> str:
    cleaned = raw_name.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith(("/", "\\")) or ":" in cleaned.split("/", 1)[0]:
        raise ReleaseArchiveSecurityError(f"Unsafe absolute or drive-prefixed path: {raw_name!r}")
    normalized = posixpath.normpath(cleaned)
    parts = normalized.split("/")
    if normalized in {"", ".", ".."} or ".." in parts or "\\" in normalized:
        raise ReleaseArchiveSecurityError(f"Unsafe path traversal entry in archive: {raw_name!r}")
    return normalized


def validate_payload_tar_safety(payload_tar_bytes: bytes) -> tuple[str, ...]:
    """Validate payload.tar.gz for tar-slip, links, device nodes, and zip-bomb caps."""
    if len(payload_tar_bytes) > MAX_AFSPKG_CONTAINER_BYTES:
        raise ReleaseArchiveSecurityError("payload.tar.gz exceeds 250 MiB limit")

    entries: list[str] = []
    total_uncompressed = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(payload_tar_bytes), mode="r:gz") as archive:
            members = archive.getmembers()
            if len(members) > MAX_TAR_MEMBER_COUNT:
                raise ReleaseArchiveSecurityError(
                    f"Archive contains {len(members)} entries; max is {MAX_TAR_MEMBER_COUNT}"
                )
            if not members:
                raise ReleaseArchiveSecurityError("payload.tar.gz contains no files")
            for member in members:
                if (
                    member.issym()
                    or member.islnk()
                    or member.ischr()
                    or member.isblk()
                    or member.isfifo()
                    or member.isdev()
                ):
                    raise ReleaseArchiveSecurityError(
                        f"Forbidden non-regular tar entry type for {member.name!r}"
                    )
                if not (member.isreg() or member.isdir()):
                    raise ReleaseArchiveSecurityError(
                        f"Unsupported tar entry type for {member.name!r}"
                    )
                safe_rel = _validate_relative_archive_path(member.name)
                if member.size < 0:
                    raise ReleaseArchiveSecurityError(f"Negative entry size for {member.name!r}")
                total_uncompressed += member.size
                if total_uncompressed > MAX_UNCOMPRESSED_PAYLOAD_BYTES:
                    raise ReleaseArchiveSecurityError(
                        "Uncompressed payload exceeds 250 MiB zip-bomb protection ceiling"
                    )
                if member.isreg():
                    entries.append(safe_rel)
    except tarfile.TarError as exc:
        raise ReleaseArchiveSecurityError(f"Corrupted payload.tar.gz archive: {exc}") from exc

    if not entries:
        raise ReleaseArchiveSecurityError("payload.tar.gz has no extractable regular files")
    return tuple(entries)


def safe_extract_payload_tar(payload_tar_bytes: bytes, dest_dir: Path) -> tuple[str, ...]:
    """Safely extract validated regular files from payload.tar.gz inside dest_dir."""
    validate_payload_tar_safety(payload_tar_bytes)
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []

    with tarfile.open(fileobj=io.BytesIO(payload_tar_bytes), mode="r:gz") as archive:
        for member in archive.getmembers():
            rel = _validate_relative_archive_path(member.name)
            target = (dest_root / rel).resolve()
            if not target.is_relative_to(dest_root):
                raise ReleaseArchiveSecurityError(
                    f"Resolved path escapes target directory: {member.name!r}"
                )
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            file_handle = archive.extractfile(member)
            if file_handle is None:
                raise ReleaseArchiveSecurityError(f"Failed reading archive member {member.name!r}")
            with file_handle:
                target.write_bytes(file_handle.read())
            extracted.append(rel)

    return tuple(extracted)


class Ed25519ReleaseVerifier:
    """Offline Ed25519 verifier enforcing cryptographic authenticity of .afspkg bundles."""

    def __init__(self, public_key_b64: str) -> None:
        self._public_key_b64 = public_key_b64.strip()
        self._public_key = decode_ed25519_public_key(self._public_key_b64)
        self._fingerprint = public_key_fingerprint_sha256(self._public_key_b64)

    @classmethod
    def from_configured_key(cls, configured_pubkey_b64: str | None) -> Ed25519ReleaseVerifier:
        """Build verifier from configured key or deterministic dev anchor when unset."""
        if configured_pubkey_b64 and configured_pubkey_b64.strip():
            return cls(configured_pubkey_b64)
        _, dev_pub_b64 = default_dev_ed25519_keypair()
        return cls(dev_pub_b64)

    @property
    def public_key_b64(self) -> str:
        """Return base64-encoded pinned Ed25519 public key."""
        return self._public_key_b64

    @property
    def fingerprint_sha256(self) -> str:
        """Return SHA-256 fingerprint of the pinned Ed25519 public key."""
        return self._fingerprint

    def verify_manifest_signature(self, manifest: AfsReleaseManifest, signature_b64: str) -> None:
        """Verify Ed25519 signature over AFS-SULUR-RELEASE-V1 + canonical manifest bytes."""
        try:
            sig_bytes = base64.b64decode(signature_b64.strip().encode("ascii"), validate=True)
        except Exception as exc:
            raise ReleaseSignatureError("Malformed base64 Ed25519 signature") from exc
        if len(sig_bytes) != 64:
            raise ReleaseSignatureError(
                f"Invalid Ed25519 signature length: {len(sig_bytes)} (expected 64)"
            )
        message = RELEASE_SIGNATURE_DOMAIN + canonical_manifest_bytes(manifest)
        try:
            self._public_key.verify(sig_bytes, message)
        except InvalidSignature as exc:
            raise ReleaseSignatureError(
                "Ed25519 signature verification failed against pinned station public key"
            ) from exc

    def verify_afspkg_bytes(self, package_bytes: bytes) -> VerifiedAfspkgBundle:
        """Inspect and verify outer .afspkg archive, Ed25519 signature, SHA-256, and inner tar."""
        if not package_bytes:
            raise ReleaseArchiveSecurityError("Empty .afspkg package")
        if len(package_bytes) > MAX_AFSPKG_CONTAINER_BYTES:
            raise ReleaseArchiveSecurityError(".afspkg exceeds 250 MiB container ceiling")

        package_sha256 = hashlib.sha256(package_bytes).hexdigest()
        outer_blobs: dict[str, bytes] = {}
        total_outer_uncompressed = 0

        try:
            with tarfile.open(fileobj=io.BytesIO(package_bytes), mode="r:gz") as outer:
                members = outer.getmembers()
                if len(members) != len(_EXPECTED_OUTER_ENTRIES):
                    raise ReleaseArchiveSecurityError(
                        "Outer .afspkg must contain exactly manifest.json, "
                        "signature.ed25519.b64, and payload.tar.gz"
                    )
                for member in members:
                    if not member.isreg() or member.issym() or member.islnk():
                        raise ReleaseArchiveSecurityError(
                            f"Invalid outer .afspkg member type for {member.name!r}"
                        )
                    safe_name = _validate_relative_archive_path(member.name)
                    if safe_name not in _EXPECTED_OUTER_ENTRIES or safe_name in outer_blobs:
                        raise ReleaseArchiveSecurityError(
                            f"Unexpected or duplicate outer .afspkg member: {member.name!r}"
                        )
                    total_outer_uncompressed += member.size
                    if total_outer_uncompressed > MAX_UNCOMPRESSED_PAYLOAD_BYTES:
                        raise ReleaseArchiveSecurityError(
                            "Outer .afspkg uncompressed size exceeds 250 MiB limit"
                        )
                    handle = outer.extractfile(member)
                    if handle is None:
                        raise ReleaseArchiveSecurityError(
                            f"Unable to read outer .afspkg member {safe_name!r}"
                        )
                    with handle:
                        outer_blobs[safe_name] = handle.read()
        except tarfile.TarError as exc:
            raise ReleaseArchiveSecurityError(f"Invalid .afspkg container format: {exc}") from exc

        try:
            manifest_dict = json.loads(outer_blobs[_OUTER_MANIFEST_NAME].decode("utf-8"))
            manifest = AfsReleaseManifest.model_validate(manifest_dict)
        except Exception as exc:
            raise ReleaseSignatureError(f"Malformed manifest.json inside .afspkg: {exc}") from exc

        try:
            signature_b64 = outer_blobs[_OUTER_SIG_NAME].decode("ascii").strip()
        except Exception as exc:
            raise ReleaseSignatureError("Malformed ASCII signature.ed25519.b64") from exc

        self.verify_manifest_signature(manifest, signature_b64)

        payload_tar_bytes = outer_blobs[_OUTER_PAYLOAD_NAME]
        actual_payload_sha = hashlib.sha256(payload_tar_bytes).hexdigest()
        if len(payload_tar_bytes) != manifest.payload_byte_size:
            raise ReleaseSignatureError(
                "payload.tar.gz size mismatch against Ed25519-signed manifest"
            )
        if actual_payload_sha != manifest.payload_tar_sha256:
            raise ReleaseSignatureError(
                "payload.tar.gz SHA-256 digest mismatch against Ed25519-signed manifest"
            )

        payload_entries = validate_payload_tar_safety(payload_tar_bytes)
        return VerifiedAfspkgBundle(
            manifest=manifest,
            signature_b64=signature_b64,
            package_sha256=package_sha256,
            package_byte_size=len(package_bytes),
            payload_tar_bytes=payload_tar_bytes,
            payload_entries=payload_entries,
        )

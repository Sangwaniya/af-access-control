"""Offline Ed25519 keygen and signed .afspkg release packager CLI for air-gapped USB rollout."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from core_server.security.release_signer import (
    build_payload_tar_gz,
    build_signed_afspkg_bytes,
    generate_ed25519_keypair,
    public_key_fingerprint_sha256,
)
from shared_contracts.schemas import AfsReleaseManifest


def package_directory_to_afspkg(
    *,
    source_dir: Path,
    output_path: Path,
    version: str,
    private_key_b64: str,
    alembic_head_revision: str,
    release_notes: str,
    min_compatible_version: str = "1.0.0",
    signer_key_id: str = "afs-sulur-prod-ed25519-01",
    target_nodes: list[Literal["CORE_SERVER", "EDGE_WORKSTATION"]] | None = None,
) -> tuple[Path, AfsReleaseManifest]:
    """Pack a directory of release artifacts into an Ed25519-signed .afspkg bundle."""
    if not source_dir.exists() or not source_dir.is_dir():
        raise FileNotFoundError(f"Source directory does not exist: {source_dir}")

    files: dict[str, bytes] = {}
    for file_path in sorted(source_dir.rglob("*")):
        if file_path.is_file():
            rel_posix = file_path.relative_to(source_dir).as_posix()
            files[rel_posix] = file_path.read_bytes()

    payload_tar_bytes = build_payload_tar_gz(files)
    manifest = AfsReleaseManifest(
        version=version,
        build_timestamp_utc=datetime.now(UTC),
        min_compatible_version=min_compatible_version,
        alembic_head_revision=alembic_head_revision,
        payload_tar_sha256=hashlib.sha256(payload_tar_bytes).hexdigest(),
        payload_byte_size=len(payload_tar_bytes),
        target_nodes=target_nodes or ["CORE_SERVER", "EDGE_WORKSTATION"],
        release_notes=release_notes,
        signer_key_id=signer_key_id,
    )
    pkg_bytes, _ = build_signed_afspkg_bytes(
        manifest=manifest,
        payload_tar_bytes=payload_tar_bytes,
        private_key_b64=private_key_b64,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(pkg_bytes)
    return output_path, manifest


def build_cli_parser() -> argparse.ArgumentParser:
    """Create argument parser for offline Ed25519 keygen and .afspkg packaging."""
    parser = argparse.ArgumentParser(description="AFS Sulur offline signed .afspkg CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    keygen_p = sub.add_parser("keygen", help="Generate offline Ed25519 signing keypair")
    keygen_p.add_argument("--out-private", type=Path, required=True)
    keygen_p.add_argument("--out-public", type=Path, required=True)

    build_p = sub.add_parser("build", help="Package & Ed25519-sign an .afspkg release bundle")
    build_p.add_argument("--source-dir", type=Path, required=True)
    build_p.add_argument("--output", type=Path, required=True)
    build_p.add_argument("--version", type=str, required=True)
    build_p.add_argument("--private-key-file", type=Path, required=True)
    build_p.add_argument("--alembic-head", type=str, required=True)
    build_p.add_argument("--notes", type=str, required=True)
    build_p.add_argument("--min-compatible", type=str, default="1.0.0")
    build_p.add_argument("--key-id", type=str, default="afs-sulur-prod-ed25519-01")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for offline USB release packaging."""
    parser = build_cli_parser()
    args = parser.parse_args(argv)

    if args.command == "keygen":
        priv_b64, pub_b64 = generate_ed25519_keypair()
        args.out_private.parent.mkdir(parents=True, exist_ok=True)
        args.out_public.parent.mkdir(parents=True, exist_ok=True)
        args.out_private.write_text(priv_b64, encoding="utf-8")
        args.out_public.write_text(pub_b64, encoding="utf-8")
        print(
            json.dumps(
                {
                    "public_key_b64": pub_b64,
                    "fingerprint_sha256": public_key_fingerprint_sha256(pub_b64),
                },
                indent=2,
            )
        )
        return 0

    private_key_b64 = args.private_key_file.read_text(encoding="utf-8").strip()
    out_path, manifest = package_directory_to_afspkg(
        source_dir=args.source_dir,
        output_path=args.output,
        version=args.version,
        private_key_b64=private_key_b64,
        alembic_head_revision=args.alembic_head,
        release_notes=args.notes,
        min_compatible_version=args.min_compatible,
        signer_key_id=args.key_id,
    )
    print(
        json.dumps(
            {
                "output_path": str(out_path),
                "version": manifest.version,
                "payload_tar_sha256": manifest.payload_tar_sha256,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

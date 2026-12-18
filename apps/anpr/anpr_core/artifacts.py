"""Artifact persistence (crops and context snapshots), retention cleanup, disk guard, and privacy hashing."""

from __future__ import annotations

import hashlib
import hmac
import logging
import shutil
import time
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

from anpr_core.config import PrivacyConfig, StorageConfig

LOGGER = logging.getLogger(__name__)


def hash_plate_value(plate: str, salt: str) -> str:
    """Compute keyed HMAC-SHA256 digest of a plate string for pseudonymized logging."""
    digest = hmac.new(salt.encode("utf-8"), plate.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"sha256:{digest}"


def sanitize_event_privacy(
    plate: str,
    raw_text: str,
    privacy_cfg: PrivacyConfig,
) -> tuple[str, str]:
    """Apply optional salted hashing and raw text redaction according to privacy config."""
    if not privacy_cfg.hash_plates:
        return plate, raw_text
    assert privacy_cfg.hash_salt is not None
    salt = privacy_cfg.hash_salt.get_secret_value()
    hashed = hash_plate_value(plate, salt) if plate else ""
    return hashed, "[REDACTED]"


class ArtifactStore:
    """
    Saves plate crops and context frames with disk-space guarding and age-based retention.
    """

    def __init__(self, storage_cfg: StorageConfig, privacy_cfg: PrivacyConfig) -> None:
        self._storage = storage_cfg
        self._privacy = privacy_cfg
        self._crops_dir = self._storage.output_dir / "crops"
        self._snapshots_dir = self._storage.output_dir / "snapshots"
        self._last_disk_warn_ts = 0.0

        self._storage.output_dir.mkdir(parents=True, exist_ok=True)
        if self._should_save_crops():
            self._crops_dir.mkdir(parents=True, exist_ok=True)
        if self._should_save_snapshots():
            self._snapshots_dir.mkdir(parents=True, exist_ok=True)

    def _should_save_crops(self) -> bool:
        return self._storage.save_crops and not (
            self._privacy.hash_plates and self._privacy.redact_images_when_hashed
        )

    def _should_save_snapshots(self) -> bool:
        return self._storage.save_snapshots and not (
            self._privacy.hash_plates and self._privacy.redact_images_when_hashed
        )

    def check_writable(self) -> bool:
        """Verify output directories are writable (used by --self-test)."""
        try:
            self._storage.output_dir.mkdir(parents=True, exist_ok=True)
            probe = self._storage.output_dir / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return True
        except OSError as exc:
            LOGGER.error("Output directory %s is not writable: %s", self._storage.output_dir, exc)
            return False

    def has_sufficient_disk_space(self) -> bool:
        """
        Check disk free space against configured MB and percentage floors.
        Runs an immediate retention purge once if below threshold before giving up.
        """
        if self._is_disk_above_floor():
            return True

        if self._storage.retention_days > 0:
            LOGGER.warning(
                "Low disk space under %s; triggering immediate retention sweep",
                self._storage.output_dir,
            )
            self.purge_expired()
            if self._is_disk_above_floor():
                return True

        now = time.monotonic()
        if (now - self._last_disk_warn_ts) >= 60.0:
            usage = shutil.disk_usage(self._storage.output_dir)
            free_mb = usage.free / (1024.0 * 1024.0)
            free_pct = (usage.free / usage.total * 100.0) if usage.total > 0 else 0.0
            LOGGER.critical(
                "Disk space guard triggered at %s: %.1f MB free (%.2f%%); skipping image saves",
                self._storage.output_dir,
                free_mb,
                free_pct,
            )
            self._last_disk_warn_ts = now
        return False

    def _is_disk_above_floor(self) -> bool:
        usage = shutil.disk_usage(self._storage.output_dir)
        free_mb = usage.free / (1024.0 * 1024.0)
        free_pct = (usage.free / usage.total * 100.0) if usage.total > 0 else 0.0
        return free_mb >= self._storage.min_free_disk_mb and free_pct >= self._storage.min_free_disk_percent

    def save_event_images(
        self,
        event_id: str,
        utc_ts: datetime,
        crop_bgr: np.ndarray | None,
        context_bgr: np.ndarray | None,
    ) -> tuple[str | None, str | None]:
        """
        Save event crop and context snapshot JPEGs if enabled and disk space allows.
        Uses event_id (not plate text) in filenames so pseudonymized runs do not leak PII.
        """
        want_crop = self._should_save_crops() and crop_bgr is not None and crop_bgr.size > 0
        want_snap = self._should_save_snapshots() and context_bgr is not None and context_bgr.size > 0
        if not want_crop and not want_snap:
            return None, None

        if not self.has_sufficient_disk_space():
            return None, None

        day_str = utc_ts.strftime("%Y-%m-%d")
        stamp = utc_ts.strftime("%Y%m%dT%H%M%SZ")
        encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), int(self._storage.jpeg_quality)]

        crop_path_str: str | None = None
        snap_path_str: str | None = None

        if want_crop and crop_bgr is not None:
            crop_dir = self._crops_dir / day_str
            crop_dir.mkdir(parents=True, exist_ok=True)
            crop_file = crop_dir / f"{stamp}_{event_id}_crop.jpg"
            try:
                if cv2.imwrite(str(crop_file), crop_bgr, encode_params):
                    crop_path_str = str(crop_file)
            except Exception as exc:
                LOGGER.error("Failed to save crop %s: %s", crop_file, exc)

        if want_snap and context_bgr is not None:
            snap_dir = self._snapshots_dir / day_str
            snap_dir.mkdir(parents=True, exist_ok=True)
            snap_file = snap_dir / f"{stamp}_{event_id}_snapshot.jpg"
            try:
                if cv2.imwrite(str(snap_file), context_bgr, encode_params):
                    snap_path_str = str(snap_file)
            except Exception as exc:
                LOGGER.error("Failed to save snapshot %s: %s", snap_file, exc)

        return crop_path_str, snap_path_str

    def purge_expired(self, now_utc: datetime | None = None) -> int:
        """Delete crop and snapshot files older than retention_days."""
        if self._storage.retention_days <= 0:
            return 0

        now = now_utc or datetime.now(timezone.utc)
        cutoff_epoch = (now - timedelta(days=self._storage.retention_days)).timestamp()
        deleted = 0

        for root in (self._crops_dir, self._snapshots_dir):
            if not root.exists():
                continue
            for path in list(root.rglob("*")):
                if path.is_file():
                    try:
                        if path.stat().st_mtime < cutoff_epoch:
                            path.unlink(missing_ok=True)
                            deleted += 1
                    except OSError as exc:
                        LOGGER.warning("Failed to remove expired artifact %s: %s", path, exc)
            # Clean empty dated subdirectories.
            for subdir in sorted(root.rglob("*"), reverse=True):
                if subdir.is_dir():
                    try:
                        if not any(subdir.iterdir()):
                            subdir.rmdir()
                    except OSError:
                        pass

        if deleted > 0:
            LOGGER.info("Retention cleanup removed %d expired image artifacts", deleted)
        return deleted

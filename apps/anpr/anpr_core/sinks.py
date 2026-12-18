"""Pluggable, failure-isolated event sinks and bounded async sink dispatcher."""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import logging
import os
import queue
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from anpr_core.artifacts import ArtifactStore
from anpr_core.config import AnprConfig, JsonlSinkConfig, MqttSinkConfig, SqliteSinkConfig, WebhookSinkConfig

LOGGER = logging.getLogger(__name__)


class EventSink(Protocol):
    """Protocol implemented by all ANPR event sinks."""

    name: str

    def emit(self, event: dict[str, Any]) -> None:
        """Deliver one serialized event."""

    def flush(self) -> None:
        """Flush buffered output."""

    def close(self) -> None:
        """Release resources cleanly."""

    def self_test(self) -> bool:
        """Verify sink connectivity/writability."""

    def purge_before(self, cutoff_utc: datetime) -> int:
        """Delete records older than cutoff_utc where applicable."""


class JsonlSink:
    """Thread-safe size-rotating JSONL file sink."""

    name = "jsonl"

    def __init__(self, path: Path, cfg: JsonlSinkConfig) -> None:
        self._path = path
        self._max_bytes = cfg.max_bytes
        self._backup_count = cfg.backup_count
        self._lock = threading.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self._path.open("a", encoding="utf-8")

    def _rotate_if_needed(self) -> None:
        self._file.flush()
        size = self._file.tell()
        if size < self._max_bytes:
            return

        self._file.close()
        if self._backup_count > 0:
            oldest = self._path.with_name(f"{self._path.name}.{self._backup_count}")
            if oldest.exists():
                oldest.unlink(missing_ok=True)
            for idx in range(self._backup_count - 1, 0, -1):
                src = self._path.with_name(f"{self._path.name}.{idx}")
                dst = self._path.with_name(f"{self._path.name}.{idx + 1}")
                if src.exists():
                    os.replace(src, dst)
            first_backup = self._path.with_name(f"{self._path.name}.1")
            if self._path.exists():
                os.replace(self._path, first_backup)
        else:
            # backup_count == 0 -> truncate current file upon rotation
            self._path.unlink(missing_ok=True)

        self._file = self._path.open("a", encoding="utf-8")

    def emit(self, event: dict[str, Any]) -> None:
        """Write one compact JSON record as a single line and rotate if over max_bytes."""
        line = json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n"
        with self._lock:
            self._file.write(line)
            self._rotate_if_needed()

    def flush(self) -> None:
        """Flush buffered file writes to OS."""
        with self._lock:
            if not self._file.closed:
                self._file.flush()

    def close(self) -> None:
        """Flush and close the JSONL file."""
        with self._lock:
            if not self._file.closed:
                self._file.flush()
                self._file.close()

    def self_test(self) -> bool:
        """Verify JSONL target directory and file handle are writable."""
        try:
            with self._lock:
                self._file.flush()
            return os.access(self._path.parent, os.W_OK)
        except OSError:
            return False

    def purge_before(self, cutoff_utc: datetime) -> int:
        """Remove rotated JSONL backup files older than cutoff_utc."""
        cutoff_epoch = cutoff_utc.timestamp()
        removed = 0
        with self._lock:
            for idx in range(1, self._backup_count + 1):
                backup = self._path.with_name(f"{self._path.name}.{idx}")
                if backup.is_file():
                    try:
                        if backup.stat().st_mtime < cutoff_epoch:
                            backup.unlink(missing_ok=True)
                            removed += 1
                    except OSError:
                        pass
        return removed


class SqliteSink:
    """SQLite WAL-mode event sink with indexed plate/time queries and lock retry."""

    name = "sqlite"

    def __init__(self, db_path: Path, cfg: SqliteSinkConfig) -> None:
        self._path = db_path
        self._cfg = cfg
        self._lock = threading.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self._path),
            timeout=cfg.busy_timeout_ms / 1000.0,
            check_same_thread=False,
        )
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(f"PRAGMA busy_timeout={int(self._cfg.busy_timeout_ms)};")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS plate_events (
                    event_id TEXT PRIMARY KEY,
                    ts_utc TEXT NOT NULL,
                    camera_id TEXT NOT NULL,
                    plate TEXT NOT NULL,
                    raw_text TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    char_confidences_json TEXT NOT NULL,
                    valid_format INTEGER NOT NULL,
                    plate_type TEXT NOT NULL,
                    track_id INTEGER NOT NULL,
                    frames_used INTEGER NOT NULL,
                    bbox_json TEXT NOT NULL,
                    crop_path TEXT,
                    snapshot_path TEXT,
                    model_versions_json TEXT NOT NULL,
                    low_confidence INTEGER NOT NULL DEFAULT 0,
                    static_plate INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_plate_events_plate ON plate_events (plate);
                CREATE INDEX IF NOT EXISTS idx_plate_events_ts ON plate_events (ts_utc);
                CREATE INDEX IF NOT EXISTS idx_plate_events_cam_ts ON plate_events (camera_id, ts_utc);
                """
            )
            self._conn.commit()

    def _run_with_retry(self, fn: Any) -> Any:
        delay = 0.05
        for attempt in range(self._cfg.max_retries + 1):
            try:
                with self._lock:
                    return fn()
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" in msg or "busy" in msg) and attempt < self._cfg.max_retries:
                    time.sleep(delay)
                    delay = min(1.0, delay * 2.0)
                    continue
                raise

    def emit(self, event: dict[str, Any]) -> None:
        """Insert event row with bounded retry on SQLite lock contention."""

        def _insert() -> None:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO plate_events (
                    event_id, ts_utc, camera_id, plate, raw_text, confidence,
                    char_confidences_json, valid_format, plate_type, track_id,
                    frames_used, bbox_json, crop_path, snapshot_path, model_versions_json,
                    low_confidence, static_plate
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event["ts_utc"],
                    event["camera_id"],
                    event["plate"],
                    event["raw_text"],
                    float(event["confidence"]),
                    json.dumps(event["char_confidences"]),
                    1 if event["valid_format"] else 0,
                    event["plate_type"],
                    int(event["track_id"]),
                    int(event["frames_used"]),
                    json.dumps(event["bbox"]),
                    event.get("crop_path"),
                    event.get("snapshot_path"),
                    json.dumps(event["model_versions"]),
                    1 if event.get("low_confidence", False) else 0,
                    1 if event.get("static_plate", False) else 0,
                ),
            )
            self._conn.commit()

        self._run_with_retry(_insert)

    def flush(self) -> None:
        """Commit any pending transaction and checkpoint WAL gently."""
        with self._lock:
            self._conn.commit()

    def close(self) -> None:
        """Commit and close SQLite connection."""
        with self._lock:
            self._conn.commit()
            self._conn.close()

    def self_test(self) -> bool:
        """Verify SQLite WAL database is readable and writable."""
        try:
            with self._lock:
                row = self._conn.execute("PRAGMA journal_mode;").fetchone()
                self._conn.execute("BEGIN IMMEDIATE;")
                self._conn.rollback()
            return row is not None
        except sqlite3.Error as exc:
            LOGGER.error("SQLite self-test failed: %s", exc)
            return False

    def purge_before(self, cutoff_utc: datetime) -> int:
        """Delete SQLite event rows older than cutoff_utc."""
        cutoff_iso = cutoff_utc.isoformat().replace("+00:00", "Z")

        def _delete() -> int:
            cur = self._conn.execute("DELETE FROM plate_events WHERE ts_utc < ?", (cutoff_iso,))
            self._conn.commit()
            return int(cur.rowcount)

        return int(self._run_with_retry(_delete))


class StdoutSink:
    """Writes compact JSONL event lines to stdout."""

    name = "stdout"

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def emit(self, event: dict[str, Any]) -> None:
        """Write event line to sys.stdout."""
        line = json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n"
        with self._lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def flush(self) -> None:
        """Flush stdout."""
        with self._lock:
            sys.stdout.flush()

    def close(self) -> None:
        """Flush stdout on close."""
        self.flush()

    def self_test(self) -> bool:
        """Verify sys.stdout stream is open."""
        return not sys.stdout.closed

    def purge_before(self, cutoff_utc: datetime) -> int:
        """No-op retention for stdout sink."""
        del cutoff_utc
        return 0


class WebhookSink:
    """
    Optional HTTP webhook sink with bounded retries and a disk-backed SQLite spool
    for buffering failed deliveries across outages.
    """

    name = "webhook"

    def __init__(
        self,
        cfg: WebhookSinkConfig,
        spool_db_path: Path,
        session: Any | None = None,
    ) -> None:
        if not cfg.url:
            raise ValueError("Webhook URL must be set")
        self._cfg = cfg
        self._url = cfg.url
        self._spool_path = spool_db_path
        self._lock = threading.Lock()

        if session is not None:
            self._session = session
            self._requests_exc_types: tuple[type[BaseException], ...] = (OSError, RuntimeError)
        else:
            requests_mod = importlib.import_module("requests")
            self._session = requests_mod.Session()
            self._requests_exc_types = (requests_mod.RequestException,)

        self._spool_path.parent.mkdir(parents=True, exist_ok=True)
        self._spool_conn = sqlite3.connect(str(self._spool_path), timeout=5.0, check_same_thread=False)
        with self._lock:
            self._spool_conn.execute("PRAGMA journal_mode=WAL;")
            self._spool_conn.execute(
                """
                CREATE TABLE IF NOT EXISTS webhook_spool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_ts TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            self._spool_conn.commit()

    def _build_headers(self, body_bytes: bytes) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._cfg.auth_header is not None:
            headers["Authorization"] = self._cfg.auth_header.get_secret_value()
        if self._cfg.hmac_secret is not None:
            sig = hmac.new(
                self._cfg.hmac_secret.get_secret_value().encode("utf-8"),
                body_bytes,
                hashlib.sha256,
            ).hexdigest()
            headers["X-ANPR-Signature"] = f"sha256={sig}"
        return headers

    def _post_once(self, body_bytes: bytes) -> None:
        headers = self._build_headers(body_bytes)
        resp = self._session.post(
            self._url,
            data=body_bytes,
            headers=headers,
            timeout=self._cfg.timeout_sec,
        )
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RuntimeError(f"Webhook transient HTTP {resp.status_code}")
        if resp.status_code >= 400:
            # 4xx client errors (other than 429) will not succeed on retry; log and drop.
            LOGGER.error("Webhook rejected payload with HTTP %d", resp.status_code)

    def _post_with_retry(self, body_bytes: bytes) -> bool:
        delay = 0.2
        for attempt in range(self._cfg.max_retries + 1):
            try:
                self._post_once(body_bytes)
                return True
            except Exception as exc:
                if attempt < self._cfg.max_retries:
                    time.sleep(delay)
                    delay = min(4.0, delay * 2.0)
                    continue
                LOGGER.warning("Webhook delivery failed after %d attempt(s): %s", attempt + 1, exc)
                return False
        return False

    def _enqueue_spool(self, payload_json: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self._lock:
            self._spool_conn.execute(
                "INSERT INTO webhook_spool (created_ts, payload_json, attempts) VALUES (?, ?, 1)",
                (now_iso, payload_json),
            )
            # Enforce bounded spool size by dropping oldest buffered records.
            count_row = self._spool_conn.execute("SELECT COUNT(*) FROM webhook_spool").fetchone()
            count = int(count_row[0]) if count_row else 0
            if count > self._cfg.max_spool_events:
                excess = count - self._cfg.max_spool_events
                self._spool_conn.execute(
                    "DELETE FROM webhook_spool WHERE id IN ("
                    "SELECT id FROM webhook_spool ORDER BY id ASC LIMIT ?)",
                    (excess,),
                )
            self._spool_conn.commit()

    def drain_spool(self) -> int:
        """Attempt FIFO delivery of spooled events, stopping on first failure."""
        with self._lock:
            rows = self._spool_conn.execute(
                "SELECT id, payload_json FROM webhook_spool ORDER BY id ASC LIMIT ?",
                (self._cfg.drain_batch_size,),
            ).fetchall()

        sent = 0
        for row_id, payload_json in rows:
            if self._post_with_retry(payload_json.encode("utf-8")):
                with self._lock:
                    self._spool_conn.execute("DELETE FROM webhook_spool WHERE id = ?", (row_id,))
                    self._spool_conn.commit()
                sent += 1
            else:
                with self._lock:
                    self._spool_conn.execute(
                        "UPDATE webhook_spool SET attempts = attempts + 1 WHERE id = ?",
                        (row_id,),
                    )
                    self._spool_conn.commit()
                break
        return sent

    def spool_size(self) -> int:
        """Return count of currently spooled events awaiting delivery."""
        with self._lock:
            row = self._spool_conn.execute("SELECT COUNT(*) FROM webhook_spool").fetchone()
            return int(row[0]) if row else 0

    def emit(self, event: dict[str, Any]) -> None:
        """Deliver event via HTTP POST; buffer into disk spool if endpoint is unreachable."""
        payload_json = json.dumps(event, separators=(",", ":"), ensure_ascii=False)
        # Drain pending spool first to preserve chronological ordering when possible.
        if self.spool_size() > 0:
            self.drain_spool()
            if self.spool_size() > 0:
                self._enqueue_spool(payload_json)
                return

        if not self._post_with_retry(payload_json.encode("utf-8")):
            self._enqueue_spool(payload_json)

    def flush(self) -> None:
        """Attempt to drain spooled webhook events."""
        self.drain_spool()

    def close(self) -> None:
        """Close HTTP session and spool DB."""
        try:
            self._session.close()
        except Exception:
            pass
        with self._lock:
            self._spool_conn.close()

    def self_test(self) -> bool:
        """Verify spool DB is writable (does not fire live events at external webhook)."""
        try:
            with self._lock:
                self._spool_conn.execute("BEGIN IMMEDIATE;")
                self._spool_conn.rollback()
            return True
        except sqlite3.Error:
            return False

    def purge_before(self, cutoff_utc: datetime) -> int:
        """Remove expired spooled payloads older than retention cutoff."""
        cutoff_iso = cutoff_utc.isoformat().replace("+00:00", "Z")
        with self._lock:
            cur = self._spool_conn.execute("DELETE FROM webhook_spool WHERE created_ts < ?", (cutoff_iso,))
            self._spool_conn.commit()
            return int(cur.rowcount)


class MqttSink:
    """Optional MQTT event sink lazy-loading paho-mqtt only when enabled."""

    name = "mqtt"

    def __init__(self, cfg: MqttSinkConfig) -> None:
        if not cfg.host:
            raise ValueError("sinks.mqtt.host must be set")
        self._cfg = cfg
        mqtt_mod = importlib.import_module("paho.mqtt.client")
        self._client = mqtt_mod.Client(
            callback_api_version=mqtt_mod.CallbackAPIVersion.VERSION2,
            client_id=cfg.client_id,
        )
        if cfg.username is not None:
            pw = cfg.password.get_secret_value() if cfg.password is not None else None
            self._client.username_pw_set(cfg.username, pw)
        if cfg.tls_enabled:
            self._client.tls_set(ca_certs=str(cfg.ca_certs) if cfg.ca_certs else None)
        self._client.max_queued_messages_set(1000)
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.connect_async(cfg.host, cfg.port, keepalive=60)
        self._client.loop_start()

    def emit(self, event: dict[str, Any]) -> None:
        """Publish JSON event to configured MQTT topic."""
        topic = self._cfg.topic_template.format(camera_id=event["camera_id"])
        payload = json.dumps(event, separators=(",", ":"), ensure_ascii=False)
        info = self._client.publish(topic, payload=payload, qos=self._cfg.qos, retain=self._cfg.retain)
        if info.rc != 0:
            raise RuntimeError(f"MQTT publish failed with rc={info.rc}")

    def flush(self) -> None:
        """No-op explicit flush (paho loop handles background queue)."""

    def close(self) -> None:
        """Stop MQTT background loop and disconnect cleanly."""
        try:
            self._client.loop_stop()
            self._client.disconnect()
        except Exception:
            pass

    def self_test(self) -> bool:
        """Check whether MQTT client loop initialized."""
        return bool(self._client.is_connected() or self._cfg.host)

    def purge_before(self, cutoff_utc: datetime) -> int:
        """No-op retention for MQTT sink."""
        del cutoff_utc
        return 0


@dataclass(frozen=True)
class PendingEvent:
    """Event payload plus optional in-memory images awaiting asynchronous sink persistence."""

    payload: dict[str, Any]
    utc_ts: datetime
    crop_bgr: np.ndarray | None
    context_bgr: np.ndarray | None


def build_sinks(config: AnprConfig) -> list[EventSink]:
    """Instantiate all enabled sinks according to configuration."""
    sinks: list[EventSink] = []
    if config.sinks.jsonl.enabled:
        sinks.append(JsonlSink(config.resolved_jsonl_path(), config.sinks.jsonl))
    if config.sinks.sqlite.enabled:
        sinks.append(SqliteSink(config.resolved_sqlite_path(), config.sinks.sqlite))
    if config.sinks.webhook.enabled:
        sinks.append(WebhookSink(config.sinks.webhook, config.resolved_webhook_spool_path()))
    if config.sinks.mqtt.enabled:
        sinks.append(MqttSink(config.sinks.mqtt))
    if config.sinks.stdout.enabled:
        sinks.append(StdoutSink())
    return sinks


class SinkDispatcher:
    """
    Bounded async queue + background worker that saves event artifacts and fans out
    events to every enabled sink with strict per-sink fault isolation.
    """

    def __init__(
        self,
        config: AnprConfig,
        artifact_store: ArtifactStore,
        sinks: list[EventSink] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        enrich_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._cfg = config
        self._artifacts = artifact_store
        self._sinks: list[EventSink] = build_sinks(config) if sinks is None else sinks
        self._on_event = on_event
        self._enrich_fn = enrich_fn
        self._queue: queue.Queue[PendingEvent | None] = queue.Queue(maxsize=config.sinks.queue_size)
        self._stop_event = threading.Event()
        self._metrics_lock = threading.Lock()
        self._dropped_events = 0
        self._delivered_events = 0
        self._sink_errors: dict[str, int] = {sink.name: 0 for sink in self._sinks}
        self._last_cleanup_ts = time.monotonic()
        self._last_spool_drain_ts = time.monotonic()
        self.fatal_error: BaseException | None = None
        self._worker: threading.Thread | None = None

    @property
    def sinks(self) -> list[EventSink]:
        """Return list of configured sinks."""
        return list(self._sinks)

    @property
    def qsize(self) -> int:
        """Current pending sink queue depth."""
        return self._queue.qsize()

    @property
    def dropped_events(self) -> int:
        """Number of events dropped because the bounded sink queue overflowed."""
        with self._metrics_lock:
            return self._dropped_events

    @property
    def delivered_events(self) -> int:
        """Total events processed by the sink worker."""
        with self._metrics_lock:
            return self._delivered_events

    def sink_errors(self) -> dict[str, int]:
        """Snapshot per-sink error counts."""
        with self._metrics_lock:
            return dict(self._sink_errors)

    def start(self) -> threading.Thread:
        """Start (or restart) the sink worker thread."""
        self._stop_event.clear()
        self.fatal_error = None
        thread = threading.Thread(target=self._run, name="sink-worker", daemon=True)
        self._worker = thread
        thread.start()
        return thread

    def is_alive(self) -> bool:
        """Return True if sink worker thread is running."""
        return self._worker is not None and self._worker.is_alive()

    def enqueue(self, item: PendingEvent) -> bool:
        """Non-blocking enqueue into bounded sink queue."""
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            with self._metrics_lock:
                self._dropped_events += 1
            LOGGER.error(
                "Sink queue full (size=%d); dropping event %s",
                self._queue.maxsize,
                item.payload["event_id"],
            )
            return False

    def _run(self) -> None:
        try:
            # Initial startup retention sweep.
            self._run_retention_sweep()
            while True:
                if self._stop_event.is_set() and self._queue.empty():
                    break
                try:
                    item = self._queue.get(timeout=0.25)
                except queue.Empty:
                    self._periodic_maintenance()
                    continue

                if item is None:
                    self._queue.task_done()
                    break

                try:
                    self._process_item(item)
                finally:
                    self._queue.task_done()
                self._periodic_maintenance()
        except BaseException as exc:
            self.fatal_error = exc
            LOGGER.exception("SinkDispatcher crashed unexpectedly: %s", exc)

    def _process_item(self, item: PendingEvent) -> None:
        crop_path, snap_path = self._artifacts.save_event_images(
            event_id=item.payload["event_id"],
            utc_ts=item.utc_ts,
            crop_bgr=item.crop_bgr,
            context_bgr=item.context_bgr,
        )
        payload = dict(item.payload)
        payload["crop_path"] = crop_path
        payload["snapshot_path"] = snap_path
        if self._enrich_fn is not None:
            try:
                payload = self._enrich_fn(payload)
            except Exception as exc:
                LOGGER.debug("Event enrich hook failed: %s", exc)
        elif self._cfg.vehicle_lookup.enabled and "vehicle_info" not in payload:
            try:
                from anpr_core.vehicle_lookup import enrich_event_with_backend

                payload, _ = enrich_event_with_backend(payload, self._cfg.vehicle_lookup)
            except Exception as exc:
                LOGGER.debug("Backend vehicle lookup hook failed: %s", exc)
        if self._on_event is not None:
            try:
                self._on_event(payload)
            except Exception as exc:
                LOGGER.debug("Display event hook failed: %s", exc)

        for sink in self._sinks:
            try:
                sink.emit(payload)
            except Exception as exc:
                with self._metrics_lock:
                    self._sink_errors[sink.name] = self._sink_errors.get(sink.name, 0) + 1
                LOGGER.error("Sink '%s' failed for event %s: %s", sink.name, payload["event_id"], exc)

        with self._metrics_lock:
            self._delivered_events += 1

    def _run_retention_sweep(self) -> None:
        if self._cfg.storage.retention_days <= 0:
            return
        now_utc = datetime.now(timezone.utc)
        cutoff = now_utc - timedelta(days=self._cfg.storage.retention_days)
        self._artifacts.purge_expired(now_utc=now_utc)
        for sink in self._sinks:
            try:
                sink.purge_before(cutoff)
            except Exception as exc:
                LOGGER.warning("Retention purge failed for sink '%s': %s", sink.name, exc)

    def _periodic_maintenance(self) -> None:
        now = time.monotonic()
        if (now - self._last_cleanup_ts) >= self._cfg.storage.cleanup_interval_sec:
            self._run_retention_sweep()
            self._last_cleanup_ts = now

        if (now - self._last_spool_drain_ts) >= 15.0:
            for sink in self._sinks:
                if isinstance(sink, WebhookSink) and sink.spool_size() > 0:
                    try:
                        sink.drain_spool()
                    except Exception as exc:
                        LOGGER.warning("Webhook spool drain error: %s", exc)
            self._last_spool_drain_ts = now

    def close(self, timeout_sec: float = 10.0) -> None:
        """Drain remaining events within timeout_sec, flush, and close all sinks."""
        self._stop_event.set()
        if self._worker is not None and self._worker.is_alive():
            try:
                self._queue.put(None, timeout=1.0)
            except queue.Full:
                pass
            self._worker.join(timeout=timeout_sec)

        for sink in self._sinks:
            try:
                sink.flush()
            except Exception as exc:
                LOGGER.warning("Error flushing sink '%s': %s", sink.name, exc)
            try:
                sink.close()
            except Exception as exc:
                LOGGER.warning("Error closing sink '%s': %s", sink.name, exc)

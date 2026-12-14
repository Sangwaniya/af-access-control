"""DPDP-23 redacting structlog configuration, scrubbing processors, and ring buffer."""

import logging
import re
from collections import deque
from collections.abc import Mapping, MutableMapping
from datetime import datetime
from threading import Lock
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import structlog

REDACTION_CHECK = True
REDACTED_MARKER = "[Aadhaar Redacted]"
_SECRET_REDACTED_MARKER = "[REDACTED]"  # noqa: S105
_SECRET_LOG_KEY_RE = re.compile(
    r"(?:password|passwd|secret|token|ticket|authorization|cookie|master_key|private_key)",
    re.IGNORECASE,
)

_SENSITIVE_SINGLE_TOKENS = frozenset({"aadhaar", "aadhar", "uidai", "rrn", "mynumber"})
_SENSITIVE_SUBSTRINGS = ("aadhaar", "aadhar", "uidai", "mynumber")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")

_UUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_ISO_TIMESTAMP_PATTERN = (
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_TAGGED_IDENTITY_PATTERN = (
    r"(?P<tag>(?:aadhaar|aadhar|uidai|rrn|my[-_ ]?number|national[-_ ]?id|govt[-_ ]?id|"
    r"identity[-_ ]?(?:no|num|number|id)?)\s*[:=\-]?\s*)"
    r"(?P<tagged_digits>\d{4}(?:[ -]\d{4}){2}|\d{12,16})(?![A-Za-z0-9])"
)
_STANDALONE_AADHAAR_PATTERN = (
    r"(?<![A-Za-z0-9-])(?P<standalone_digits>\d{4}(?:[ -]\d{4}){2}|\d{12})(?![A-Za-z0-9-])"
)

_SCRUB_TEXT_RE = re.compile(
    f"(?P<uuid>{_UUID_PATTERN})"
    f"|(?P<timestamp>{_ISO_TIMESTAMP_PATTERN})"
    f"|{_TAGGED_IDENTITY_PATTERN}"
    f"|{_STANDALONE_AADHAAR_PATTERN}",
    re.IGNORECASE,
)


def _is_sensitive_key(key: str) -> bool:
    """Return True when a mapping key names a DPDP-23 forbidden national identifier."""
    snake = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key).lower()
    if any(sub in snake for sub in _SENSITIVE_SUBSTRINGS):
        return True
    tokens = [token for token in _TOKEN_SPLIT_RE.split(snake) if token]
    if any(token in _SENSITIVE_SINGLE_TOKENS for token in tokens):
        return True
    return any(
        tokens[idx] == "my" and tokens[idx + 1] == "number" for idx in range(len(tokens) - 1)
    )


def scrub_text(text: str) -> str:
    """Scrub Aadhaar-like 12-digit sequences while preserving Service Numbers, dates, and UUIDs."""

    def _replace(match: re.Match[str]) -> str:
        if match.group("uuid") or match.group("timestamp"):
            return match.group(0)
        if match.group("tag") is not None:
            return f"{match.group('tag')}{REDACTED_MARKER}"
        return REDACTED_MARKER

    return _SCRUB_TEXT_RE.sub(_replace, text)


def _scrub_exception(exc: BaseException) -> BaseException:
    """Return a sanitized exception whose rendered message contains no sensitive digits."""
    if type(exc).__module__ == "builtins":
        scrubbed_args = tuple(scrub_value(arg) for arg in exc.args)
        try:
            candidate = type(exc)(*scrubbed_args)
            if scrub_text(str(candidate)) == str(candidate):
                return candidate
        except TypeError:
            pass
    return RuntimeError(scrub_text(str(exc)))


def scrub_value(value: Any) -> Any:
    """Recursively redact sensitive identifiers across mappings, sequences, strings, and errors."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, Mapping):
        scrubbed_dict: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and _is_sensitive_key(k):
                scrubbed_dict[k] = REDACTED_MARKER
            else:
                scrubbed_dict[k] = scrub_value(v)
        return scrubbed_dict
    if isinstance(value, list):
        return [scrub_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(scrub_value(item) for item in value)
    if isinstance(value, set):
        return {scrub_value(item) for item in value}
    if isinstance(value, frozenset):
        return frozenset(scrub_value(item) for item in value)
    if isinstance(value, BaseException):
        return _scrub_exception(value)
    return value


def scrub_sensitive_identifiers(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor that recursively scrubs DPDP-23 sensitive identifiers."""
    del logger, method_name
    scrubbed = scrub_value(event_dict)
    if not isinstance(scrubbed, MutableMapping):
        raise TypeError("scrub_value must return a MutableMapping for event_dict")
    return scrubbed


def _make_ist_timestamper(timezone_name: str) -> structlog.types.Processor:
    """Create a structlog processor stamping ISO-8601 time in the configured station timezone."""
    tz = ZoneInfo(timezone_name)

    def _stamp_ist(
        logger: Any,
        method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> MutableMapping[str, Any]:
        del logger, method_name
        event_dict["timestamp"] = datetime.now(tz).isoformat()
        return event_dict

    return _stamp_ist


def _sanitize_for_log_buffer(value: Any) -> Any:
    """Apply both DPDP-23 redaction and credential masking for UI log ring buffer."""
    dpdp_safe = scrub_value(value)
    if isinstance(dpdp_safe, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in dpdp_safe.items():
            key_str = str(key)
            if _SECRET_LOG_KEY_RE.search(key_str):
                sanitized[key_str] = _SECRET_REDACTED_MARKER
            else:
                sanitized[key_str] = _sanitize_for_log_buffer(item)
        return sanitized
    if isinstance(dpdp_safe, list):
        return [_sanitize_for_log_buffer(item) for item in dpdp_safe]
    if isinstance(dpdp_safe, tuple):
        return [_sanitize_for_log_buffer(item) for item in dpdp_safe]
    if isinstance(dpdp_safe, BaseException):
        return str(dpdp_safe)
    if isinstance(dpdp_safe, str | int | float | bool) or dpdp_safe is None:
        return dpdp_safe
    return str(dpdp_safe)


class BoundedLogBuffer:
    """Thread-safe in-memory ring buffer storing sanitized runtime logs for /logs."""

    def __init__(self, maxlen: int = 1000) -> None:
        self._lock = Lock()
        self._seq = 0
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def append(
        self,
        *,
        timestamp: str,
        level: str,
        logger_name: str,
        event: str,
        source: str,
        fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        safe_fields = _sanitize_for_log_buffer(dict(fields or {}))
        if not isinstance(safe_fields, dict):
            safe_fields = {}
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "timestamp": scrub_text(timestamp),
                "level": level.upper(),
                "logger": scrub_text(logger_name),
                "event": scrub_text(event),
                "source": source,
                "fields": safe_fields,
            }
            self._entries.append(entry)
            return entry

    def query(
        self,
        *,
        level: str | None = None,
        search: str | None = None,
        source: str | None = None,
        limit: int = 200,
    ) -> tuple[list[dict[str, Any]], int]:
        norm_level = level.strip().upper() if level and level.strip() else None
        norm_search = search.strip().lower() if search and search.strip() else None
        norm_source = source.strip().lower() if source and source.strip() else None
        with self._lock:
            snapshot = list(self._entries)
        total = len(snapshot)
        filtered: list[dict[str, Any]] = []
        for item in reversed(snapshot):
            if norm_level and norm_level != "ALL" and item["level"] != norm_level:
                continue
            if norm_source and norm_source != "ALL" and str(item["source"]).lower() != norm_source:
                continue
            if norm_search:
                haystack = (
                    f"{item['event']} {item['logger']} {item['source']} {item['fields']}"
                ).lower()
                if norm_search not in haystack:
                    continue
            filtered.append(item)
            if len(filtered) >= limit:
                break
        return (filtered, total)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_LOG_BUFFER = BoundedLogBuffer(maxlen=1000)
_ACTIVE_LOG_SOURCE = "core_server"
_ACTIVE_LOG_TZ = "Asia/Kolkata"


class _RingBufferStdlibHandler(logging.Handler):
    """Capture stdlib logging records (uvicorn/fastapi) into the sanitized ring buffer."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("structlog"):
            return
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        ts = datetime.now(ZoneInfo(_ACTIVE_LOG_TZ)).isoformat()
        _LOG_BUFFER.append(
            timestamp=ts,
            level=record.levelname,
            logger_name=record.name,
            event=msg[:500],
            source=_ACTIVE_LOG_SOURCE,
            fields={"module": record.module, "func": record.funcName},
        )


def _capture_to_ring_buffer(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    del logger
    ts = str(event_dict.get("timestamp") or datetime.now(ZoneInfo(_ACTIVE_LOG_TZ)).isoformat())
    level = str(event_dict.get("level") or method_name or "INFO").upper()
    logger_name = str(event_dict.get("logger") or "afs")
    event_text = str(event_dict.get("event") or "")
    extra = {
        k: v for k, v in event_dict.items() if k not in {"timestamp", "level", "logger", "event"}
    }
    _LOG_BUFFER.append(
        timestamp=ts,
        level=level,
        logger_name=logger_name,
        event=event_text,
        source=_ACTIVE_LOG_SOURCE,
        fields=extra,
    )
    return event_dict


def get_buffered_system_logs(
    *,
    level: str | None = None,
    search: str | None = None,
    source: str | None = None,
    limit: int = 200,
) -> tuple[list[dict[str, Any]], int]:
    """Query sanitized in-memory structured logs from the active service process."""
    return _LOG_BUFFER.query(level=level, search=search, source=source, limit=limit)


def clear_buffered_system_logs() -> None:
    """Clear in-memory log buffer (intended for isolated unit tests)."""
    _LOG_BUFFER.clear()


class LoggingConfigProtocol(Protocol):
    """Minimal configuration interface required to initialize DPDP-23 structlog logging."""

    LOG_LEVEL: str
    LOG_JSON: bool
    TIMEZONE: str


def configure_logging(
    settings: LoggingConfigProtocol,
    *,
    service_source: str | None = None,
) -> None:
    """Configure structlog and stdlib logging with mandatory DPDP-23 redaction."""
    global _ACTIVE_LOG_SOURCE, _ACTIVE_LOG_TZ
    _ACTIVE_LOG_TZ = settings.TIMEZONE
    if service_source:
        _ACTIVE_LOG_SOURCE = service_source
    else:
        _ACTIVE_LOG_SOURCE = (
            "edge_agent" if hasattr(settings, "WORKSTATION_CODE") else "core_server"
        )

    log_level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", level=log_level, force=True)
    root_logger = logging.getLogger()
    if not any(isinstance(h, _RingBufferStdlibHandler) for h in root_logger.handlers):
        ring_handler = _RingBufferStdlibHandler()
        ring_handler.setLevel(log_level)
        root_logger.addHandler(ring_handler)

    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer()
        if settings.LOG_JSON
        else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            _make_ist_timestamper(settings.TIMEZONE),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            scrub_sensitive_identifiers,
            _capture_to_ring_buffer,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )

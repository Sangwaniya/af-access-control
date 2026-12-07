"""DPDP-23 redacting structlog configuration and scrubbing processors."""

import logging
import re
from collections.abc import Mapping, MutableMapping
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import structlog

REDACTION_CHECK = True
REDACTED_MARKER = "[Aadhaar Redacted]"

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


class LoggingConfigProtocol(Protocol):
    """Minimal configuration interface required to initialize DPDP-23 structlog logging."""

    LOG_LEVEL: str
    LOG_JSON: bool
    TIMEZONE: str


def configure_logging(settings: LoggingConfigProtocol) -> None:
    """Configure structlog and stdlib logging with mandatory DPDP-23 redaction."""
    log_level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", level=log_level, force=True)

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
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )

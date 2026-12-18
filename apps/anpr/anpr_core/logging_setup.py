"""Logging setup and credential-safe formatting utilities."""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Literal

_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^:@/\s]+):([^@/\s]*)@")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)


def sanitize_url(value: str) -> str:
    """Redact username and password credentials embedded in URLs (e.g. RTSP)."""
    return _URL_CREDENTIALS_RE.sub(r"\1***:***@", value)


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Redact URL credentials, bearer tokens, and explicit secret substrings."""
    masked = sanitize_url(text)
    masked = _BEARER_RE.sub(r"\1***", masked)
    for secret in extra_secrets:
        if secret and len(secret) >= 3:
            masked = masked.replace(secret, "***")
    return masked


class SecretRedactingFilter(logging.Filter):
    """Logging filter that masks credentials and configured secrets in log records."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        """Sanitize formatted message text and string arguments before emission."""
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg, self._secrets)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v, self._secrets) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(arg, self._secrets) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        return True


def configure_logging(
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO",
    log_file: Path | None = None,
    max_bytes: int = 20 * 1024 * 1024,
    backup_count: int = 5,
    secrets: tuple[str, ...] = (),
) -> None:
    """Configure root logging to stderr and an optional rotating log file."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level))

    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03dZ %(levelname)s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    # Force UTC timestamps in log records regardless of host local timezone.
    import time

    formatter.converter = time.gmtime
    secret_filter = SecretRedactingFilter(secrets=secrets)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)
    stderr_handler.addFilter(secret_filter)
    root.addHandler(stderr_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            filename=str(log_file),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(secret_filter)
        root.addHandler(file_handler)

    # Silence noisy third-party loggers unless debugging.
    if level != "DEBUG":
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("onnxruntime").setLevel(logging.WARNING)

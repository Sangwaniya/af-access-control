"""Tests for DPDP-23 sensitive identifier scrubbing and structlog pipeline."""

import json

import pytest
import structlog

from core_server.config import Settings
from core_server.logging_guard import (
    REDACTED_MARKER,
    configure_logging,
    scrub_sensitive_identifiers,
    scrub_value,
)


def test_scrub_sensitive_keys_nested_dicts_and_lists() -> None:
    """Forbidden national ID keys are completely replaced across nested structures."""
    payload = {
        "aadhaar": "2345 6789 0123",
        "AadharNumber": "2345-6789-0123",
        "uidai_token": "9999888877776666",
        "userRrn": "12345678901234",
        "myNumber": "112233445566",
        "my_number": "998877665544",
        "nested": {
            "items": [
                {"aadhaar_ref": {"raw": "234567890123"}},
                "2345 6789 0123",
                "4567-8901-2345",
            ]
        },
        "service_number": "28491-F",
        "mes_id": "MES-88412091",
    }

    scrubbed = scrub_sensitive_identifiers(None, "info", payload)

    assert scrubbed["aadhaar"] == REDACTED_MARKER
    assert scrubbed["AadharNumber"] == REDACTED_MARKER
    assert scrubbed["uidai_token"] == REDACTED_MARKER
    assert scrubbed["userRrn"] == REDACTED_MARKER
    assert scrubbed["myNumber"] == REDACTED_MARKER
    assert scrubbed["my_number"] == REDACTED_MARKER
    assert scrubbed["nested"]["items"][0]["aadhaar_ref"] == REDACTED_MARKER
    assert scrubbed["nested"]["items"][1] == REDACTED_MARKER
    assert scrubbed["nested"]["items"][2] == REDACTED_MARKER
    assert scrubbed["service_number"] == "28491-F"
    assert scrubbed["mes_id"] == "MES-88412091"


def test_scrub_free_text_and_preserve_legitimate_identifiers() -> None:
    """Preserve Service Numbers, timestamps, and numeric-tailed UUIDs while redacting 12-digits."""
    uuid_with_digits = "550e8400-e29b-41d4-a716-446655440000"
    timestamp_ist = "2026-12-05T17:45:29+05:30"
    payload = {
        "event": "enrollment_error",
        "uuid": uuid_with_digits,
        "current_time": timestamp_ist,
        "service_no": "28491-F",
        "contractor_no": "MES-88412091",
        "free_text": (
            f"Operator 28491-F (MES-88412091) scanned at {timestamp_ist} "
            f"trace={uuid_with_digits} with aadhaar: 2345 6789 0123 and "
            "rrn=9876-5432-1098 and standalone 345678901234"
        ),
        "tuple_vals": ("2345-6789-0123", "28491-F"),
        "set_vals": frozenset({"234567890123"}),
        "error": ValueError("Bad UIDAI 2345 6789 0123"),
    }

    scrubbed = scrub_sensitive_identifiers(None, "warning", payload)

    assert scrubbed["uuid"] == uuid_with_digits
    assert scrubbed["current_time"] == timestamp_ist
    assert scrubbed["service_no"] == "28491-F"
    assert scrubbed["contractor_no"] == "MES-88412091"
    assert scrubbed["tuple_vals"] == (REDACTED_MARKER, "28491-F")
    assert scrubbed["set_vals"] == frozenset({REDACTED_MARKER})
    assert isinstance(scrubbed["error"], ValueError)
    assert REDACTED_MARKER in str(scrubbed["error"])
    assert "2345" not in str(scrubbed["error"])

    free_text = scrubbed["free_text"]
    assert "28491-F" in free_text
    assert "MES-88412091" in free_text
    assert timestamp_ist in free_text
    assert uuid_with_digits in free_text
    assert free_text.count(REDACTED_MARKER) == 3
    for leaked in ("2345 6789 0123", "9876-5432-1098", "345678901234"):
        assert leaked not in free_text


def test_scrub_value_handles_sets_and_nonstandard_exceptions() -> None:
    """Ensure sets and custom exceptions without multi-arg init scrub safely."""

    class CustomExc(Exception):
        def __init__(self, code: int) -> None:
            super().__init__(f"Error code {code} aadhaar=234567890123")
            self.code = code

        def __str__(self) -> str:
            return f"Error code {self.code} aadhaar=234567890123"

    scrubbed_set = scrub_value({"2345 6789 0123", "SAFE-1"})
    assert scrubbed_set == {REDACTED_MARKER, "SAFE-1"}

    scrubbed_exc = scrub_value(CustomExc(500))
    assert isinstance(scrubbed_exc, RuntimeError)
    assert REDACTED_MARKER in str(scrubbed_exc)
    assert "234567890123" not in str(scrubbed_exc)


def test_structlog_json_pipeline_end_to_end(
    test_settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify configured structlog emits scrubbed JSON with IST timestamp."""
    configure_logging(test_settings)
    logger = structlog.get_logger("test.redaction")
    logger.info(
        "pass_lookup",
        aadhaar="2345 6789 0123",
        service_no="28491-F",
        note="uidai=998877665544",
    )

    captured = capsys.readouterr()
    record = json.loads(captured.out.strip())
    assert record["aadhaar"] == REDACTED_MARKER
    assert record["service_no"] == "28491-F"
    assert record["note"] == f"uidai={REDACTED_MARKER}"
    assert record["timestamp"].endswith("+05:30")

    console_settings = test_settings.model_copy(update={"LOG_JSON": False})
    configure_logging(console_settings)
    structlog.get_logger("test.console").info("console_ok", service_no="MES-88412091")
    console_out = capsys.readouterr().out
    assert "MES-88412091" in console_out

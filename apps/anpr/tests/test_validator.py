"""Tests for plate normalization, confusion fixing, and format validation."""

from __future__ import annotations

import pytest

from anpr_core.config import ValidationConfig
from anpr_core.validator import normalize_and_validate


@pytest.mark.parametrize(
    ("raw", "expected_plate", "expected_type", "expected_valid"),
    [
        ("MH12AB1234", "MH12AB1234", "standard", True),
        ("mh 12-ab.1234", "MH12AB1234", "standard", True),
        ("KA01A9999", "KA01A9999", "standard", True),  # 1 series letter
        ("UP16ABC0001", "UP16ABC0001", "standard", True),  # 3 series letters
        ("22BH1234AB", "22BH1234AB", "bh", True),
        ("23 BH 5678 XY", "23BH5678XY", "bh", True),
        ("01D123456A", "01D123456A", "military", True),
        ("↑12B12345X", "12B12345X", "military", True),
        ("DL1CAB1234", "DL1CAB1234", "other", True),
        ("77CD1234", "77CD1234", "other", True),
        ("XX12AB1234", "XX12AB1234", "unknown", False),  # invalid state code
        ("DL1234", "DL1234", "unknown", False),  # too short
        ("WELCOME", "WELCOME", "unknown", False),  # non-plate word
    ],
)
def test_indian_plate_formats(
    raw: str,
    expected_plate: str,
    expected_type: str,
    expected_valid: bool,
) -> None:
    cfg = ValidationConfig()
    res = normalize_and_validate(raw, cfg)
    assert res.plate == expected_plate
    assert res.plate_type == expected_type
    assert res.valid_format is expected_valid
    assert res.raw_text == raw


@pytest.mark.parametrize(
    ("raw", "expected_plate", "expected_type", "expected_fixes"),
    [
        ("MHI2AB1234", "MH12AB1234", "standard", 1),  # I -> 1 in digit slot
        ("MHQ2AB1234", "MH02AB1234", "standard", 1),  # Q -> 0 in digit slot
        ("MH120B1234", "MH12OB1234", "standard", 1),  # 0 -> O in letter slot
        ("KA01AB123Z", "KA01AB1232", "standard", 1),  # Z -> 2 in digit slot
        ("KA01A8123S", "KA01AB1235", "standard", 2),  # 8 -> B in letter, S -> 5 in digit
        ("0D02AB1234", "OD02AB1234", "standard", 1),  # 0 -> O in state code
        ("228H1234A8", "22BH1234AB", "bh", 2),  # 8 -> B, 8 -> B in BH plate
        ("O1D123456A", "01D123456A", "military", 1),  # O -> 0 in military plate
    ],
)
def test_position_aware_confusion_fixes(
    raw: str,
    expected_plate: str,
    expected_type: str,
    expected_fixes: int,
) -> None:
    cfg = ValidationConfig()
    res = normalize_and_validate(raw, cfg)
    assert res.valid_format is True
    assert res.plate == expected_plate
    assert res.plate_type == expected_type
    assert res.fixes_applied == expected_fixes


def test_never_silently_fixes_valid_plate_or_invalid_state() -> None:
    cfg = ValidationConfig()
    # Valid plates must NEVER be altered.
    for valid_plate in ("OD02AB1234", "MH12OB1234", "DL01AB1234", "22BH1234AB"):
        res = normalize_and_validate(valid_plate, cfg)
        assert res.plate == valid_plate
        assert res.fixes_applied == 0

    # Invalid state code with digit typo must NOT be altered into another plate.
    bad = normalize_and_validate("XXI2AB1234", cfg)
    assert bad.valid_format is False
    assert bad.plate == "XXI2AB1234"
    assert bad.fixes_applied == 0


def test_military_and_other_flags_and_generic_country() -> None:
    cfg = ValidationConfig(allow_military=False, allow_other_formats=False)
    mil = normalize_and_validate("01D123456A", cfg)
    assert mil.plate_type == "military"
    assert mil.valid_format is False

    other = normalize_and_validate("DL1CAB1234", cfg)
    assert other.plate_type == "other"
    assert other.valid_format is False

    generic = normalize_and_validate("abc-1234", ValidationConfig(country="GENERIC"))
    assert generic.plate == "ABC1234"
    assert generic.valid_format is True
    assert generic.plate_type == "other"

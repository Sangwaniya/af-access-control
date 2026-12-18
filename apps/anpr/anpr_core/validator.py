"""Plate text normalization, position-aware confusion fixes, and format validation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from anpr_core.config import ValidationConfig

PlateType = Literal["standard", "bh", "military", "other", "unknown"]

_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]")
_IN_STANDARD_RE = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z]{1,3}[0-9]{4}$")
_IN_BH_RE = re.compile(r"^[0-9]{2}BH[0-9]{4}[A-Z]{2}$")
_IN_MILITARY_RE = re.compile(r"^[0-9]{2}[A-Z][0-9]{5,6}[A-Z]$")

_TO_DIGIT: dict[str, str] = {
    "O": "0",
    "Q": "0",
    "I": "1",
    "B": "8",
    "S": "5",
    "Z": "2",
}

_TO_LETTER: dict[str, str] = {
    "0": "O",
    "1": "I",
    "8": "B",
    "5": "S",
    "2": "Z",
}


@dataclass(frozen=True)
class ValidationResult:
    """Result of plate normalization and format validation."""

    raw_text: str
    plate: str
    valid_format: bool
    plate_type: PlateType
    fixes_applied: int = 0


def strip_plate_text(text: str) -> str:
    """Uppercase and remove all non-alphanumeric whitespace and symbols."""
    return _NON_ALNUM_RE.sub("", text.upper())


def _apply_slot_mask(text: str, mask: str) -> tuple[str, int]:
    """
    Apply position-aware confusion fixes using a slot mask of 'L' (letter),
    'D' (digit), or literal uppercase chars.
    """
    chars: list[str] = []
    fixes = 0
    for ch, expected in zip(text, mask, strict=True):
        if expected == "L":
            if ch.isalpha():
                chars.append(ch)
            elif ch in _TO_LETTER:
                chars.append(_TO_LETTER[ch])
                fixes += 1
            else:
                chars.append(ch)
        elif expected == "D":
            if ch.isdigit():
                chars.append(ch)
            elif ch in _TO_DIGIT:
                chars.append(_TO_DIGIT[ch])
                fixes += 1
            else:
                chars.append(ch)
        else:
            if ch == expected:
                chars.append(ch)
            elif expected.isalpha() and ch in _TO_LETTER and _TO_LETTER[ch] == expected:
                chars.append(expected)
                fixes += 1
            elif expected.isdigit() and ch in _TO_DIGIT and _TO_DIGIT[ch] == expected:
                chars.append(expected)
                fixes += 1
            else:
                chars.append(ch)
    return "".join(chars), fixes


def _check_exact_in(
    candidate: str,
    state_codes: set[str],
    other_regexes: list[re.Pattern[str]],
    allow_military: bool,
    allow_other_formats: bool,
) -> tuple[bool, PlateType] | None:
    """Check whether candidate matches any Indian plate format without character edits."""
    if _IN_STANDARD_RE.match(candidate) and candidate[:2] in state_codes:
        return True, "standard"
    if _IN_BH_RE.match(candidate):
        return True, "bh"
    if _IN_MILITARY_RE.match(candidate):
        return allow_military, "military"
    for regex in other_regexes:
        if regex.match(candidate):
            return allow_other_formats, "other"
    return None


def normalize_and_validate(raw_text: str, config: ValidationConfig) -> ValidationResult:
    """
    Normalize raw OCR plate text and validate against country-specific formats.

    Already-valid plates are never mutated. Confusion fixes (O/0, I/1, B/8, S/5, Z/2, Q/0)
    are applied only when invalid and only at positions with unambiguous expected character classes.
    """
    stripped = strip_plate_text(raw_text)
    if not stripped:
        return ValidationResult(
            raw_text=raw_text,
            plate="",
            valid_format=False,
            plate_type="unknown",
            fixes_applied=0,
        )

    if config.country == "GENERIC":
        valid = 4 <= len(stripped) <= 12 and stripped.isalnum()
        return ValidationResult(
            raw_text=raw_text,
            plate=stripped,
            valid_format=valid,
            plate_type="other" if valid else "unknown",
            fixes_applied=0,
        )

    state_codes = set(config.state_codes)
    other_regexes = [re.compile(pat) for pat in config.other_patterns]

    # 1. Exact check first: never alter an already-valid plate.
    exact = _check_exact_in(
        stripped,
        state_codes=state_codes,
        other_regexes=other_regexes,
        allow_military=config.allow_military,
        allow_other_formats=config.allow_other_formats,
    )
    if exact is not None:
        is_valid, ptype = exact
        return ValidationResult(
            raw_text=raw_text,
            plate=stripped,
            valid_format=is_valid,
            plate_type=ptype,
            fixes_applied=0,
        )

    # 2. Position-aware confusion fixes on unambiguous templates.
    if config.apply_confusion_fixes:
        n = len(stripped)

        # Standard Indian: SS NN X{1,3} NNNN (lengths 9, 10, 11)
        if n in (9, 10, 11):
            series_len = n - 8
            std_mask = f"LLDD{'L' * series_len}DDDD"
            std_fixed, std_fixes = _apply_slot_mask(stripped, std_mask)
            if _IN_STANDARD_RE.match(std_fixed) and std_fixed[:2] in state_codes:
                return ValidationResult(
                    raw_text=raw_text,
                    plate=std_fixed,
                    valid_format=True,
                    plate_type="standard",
                    fixes_applied=std_fixes,
                )

        # BH Series: NN BH NNNN XX (length 10)
        if n == 10:
            bh_fixed, bh_fixes = _apply_slot_mask(stripped, "DDBHDDDDLL")
            if _IN_BH_RE.match(bh_fixed):
                return ValidationResult(
                    raw_text=raw_text,
                    plate=bh_fixed,
                    valid_format=True,
                    plate_type="bh",
                    fixes_applied=bh_fixes,
                )

        # Military: NN X NNNNN[N] X (lengths 9 or 10)
        if n in (9, 10):
            mil_digits = n - 4
            mil_mask = f"DDL{'D' * mil_digits}L"
            mil_fixed, mil_fixes = _apply_slot_mask(stripped, mil_mask)
            if _IN_MILITARY_RE.match(mil_fixed):
                return ValidationResult(
                    raw_text=raw_text,
                    plate=mil_fixed,
                    valid_format=config.allow_military,
                    plate_type="military",
                    fixes_applied=mil_fixes,
                )

    return ValidationResult(
        raw_text=raw_text,
        plate=stripped,
        valid_format=False,
        plate_type="unknown",
        fixes_applied=0,
    )

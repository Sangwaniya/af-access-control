"""Tests for confidence-weighted temporal voting and cooldown deduplication."""

from __future__ import annotations

from datetime import datetime, timezone

from anpr_core.config import ValidationConfig, VoterConfig
from anpr_core.models import OcrReading
from anpr_core.tracker import TrackOcrObservation
from anpr_core.voter import CooldownRegistry, vote_observations


def _obs(text: str, probs: list[float], frame_idx: int = 1, sharpness: float = 100.0) -> TrackOcrObservation:
    avg = sum(probs) / len(probs)
    return TrackOcrObservation(
        reading=OcrReading(text=text, char_confidences=probs, avg_confidence=avg),
        sharpness=sharpness,
        det_confidence=0.9,
        bbox=(10, 10, 210, 70),
        frame_index=frame_idx,
        utc_ts=datetime.now(timezone.utc),
        monotonic_ts=float(frame_idx),
    )


def test_weighted_voting_outvotes_noisy_frame_and_picks_majority_length() -> None:
    voter_cfg = VoterConfig(
        min_votes=3,
        min_avg_confidence=0.75,
        min_char_confidence=0.45,
        min_char_consensus=0.55,
    )
    val_cfg = ValidationConfig()

    observations = [
        _obs("MH12AB1234", [0.95] * 10, 1),
        _obs("MH12AB1234", [0.92] * 10, 2),
        _obs("MH12A81234", [0.90, 0.90, 0.90, 0.90, 0.90, 0.52, 0.90, 0.90, 0.90, 0.90], 3),
        _obs("MH12AB123", [0.40] * 9, 4),  # truncated noisy frame should not pad or win length
    ]
    outcome = vote_observations(observations, min_votes_required=3, voter_cfg=voter_cfg, validation_cfg=val_cfg)
    assert outcome is not None
    assert outcome.validation.plate == "MH12AB1234"
    assert outcome.validation.valid_format is True
    assert outcome.frames_used == 3
    assert outcome.should_emit is True
    assert len(outcome.char_confidences) == 10


def test_never_fabricates_short_plate_and_rejects_tied_consensus() -> None:
    voter_cfg = VoterConfig(
        min_votes=2,
        min_avg_confidence=0.70,
        min_char_confidence=0.40,
        min_char_consensus=0.60,
    )
    val_cfg = ValidationConfig()

    # Short 6-char reading stays 6 chars (never padded).
    short_obs = [_obs("AB12CD", [0.9] * 6, 1), _obs("AB12CD", [0.9] * 6, 2)]
    short_out = vote_observations(short_obs, min_votes_required=2, voter_cfg=voter_cfg, validation_cfg=val_cfg)
    assert short_out is not None
    assert short_out.validation.plate == "AB12CD"
    assert short_out.validation.valid_format is False

    # Tied 50/50 split on character 6 -> consensus 0.5 < 0.6 -> unstable!
    tied_obs = [
        _obs("MH12AB1234", [0.9] * 10, 1),
        _obs("MH12AC1234", [0.9] * 10, 2),
    ]
    tied_out = vote_observations(tied_obs, min_votes_required=2, voter_cfg=voter_cfg, validation_cfg=val_cfg)
    assert tied_out is not None
    assert tied_out.is_stable is False
    assert tied_out.should_emit is False
    assert tied_out.is_low_confidence is True


def test_cooldown_suppression_reentry_and_pruning() -> None:
    reg = CooldownRegistry(cooldown_seconds=30.0, max_entries=5)
    key = "cam-01:MH12AB1234"

    assert reg.is_in_cooldown(key, 100.0) is False
    reg.record(key, 100.0)
    assert reg.is_in_cooldown(key, 115.0) is True
    assert reg.is_in_cooldown(key, 129.9) is True
    # After cooldown expires, re-entry is allowed.
    assert reg.is_in_cooldown(key, 130.0) is False

    # Bounded memory pruning removes expired entries and enforces max_entries.
    for i in range(10):
        reg.record(f"cam-01:PLATE{i}", 200.0 + i)
    assert len(reg) <= 5
    removed = reg.prune(300.0)
    assert removed >= 0
    assert len(reg) == 0

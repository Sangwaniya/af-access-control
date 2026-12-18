"""Confidence-weighted per-position temporal voter and cooldown deduplicator."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from anpr_core.config import ValidationConfig, VoterConfig
from anpr_core.tracker import TrackOcrObservation
from anpr_core.validator import ValidationResult, normalize_and_validate, strip_plate_text


@dataclass(frozen=True)
class VoteOutcome:
    """Aggregated temporal voting result for a tracked license plate."""

    validation: ValidationResult
    avg_confidence: float
    char_confidences: list[float]
    min_consensus: float
    frames_used: int
    total_observations: int
    is_stable: bool
    meets_confidence: bool
    should_emit: bool
    is_low_confidence: bool
    best_observation: TrackOcrObservation | None


def vote_observations(
    observations: list[TrackOcrObservation],
    min_votes_required: int,
    voter_cfg: VoterConfig,
    validation_cfg: ValidationConfig,
) -> VoteOutcome | None:
    """
    Aggregate OCR readings for a track via confidence-weighted per-character-position voting.

    Never fabricates or pads characters: length is chosen strictly from observed stripped lengths.
    """
    length_buckets: dict[int, list[tuple[TrackOcrObservation, str]]] = defaultdict(list)
    for obs in observations:
        stripped = strip_plate_text(obs.reading.text)
        if stripped:
            length_buckets[len(stripped)].append((obs, stripped))

    if not length_buckets:
        return None

    # Select winning character count by total confidence weight across observations.
    winning_length = max(
        length_buckets,
        key=lambda length: sum(obs.reading.avg_confidence for obs, _ in length_buckets[length]),
    )
    bucket = length_buckets[winning_length]
    frames_used = len(bucket)

    voted_chars: list[str] = []
    voted_char_confs: list[float] = []
    position_consensuses: list[float] = []

    for pos in range(winning_length):
        char_weight: dict[str, float] = defaultdict(float)
        char_probs_sum: dict[str, float] = defaultdict(float)
        char_counts: dict[str, int] = defaultdict(int)

        for obs, stripped in bucket:
            ch = stripped[pos]
            # Align confidence from raw OCR text positions when length matches, else fallback to avg_confidence.
            raw_no_ws = obs.reading.text.strip()
            if len(raw_no_ws) == len(stripped) and pos < len(obs.reading.char_confidences):
                prob = float(obs.reading.char_confidences[pos])
            elif pos < len(obs.reading.char_confidences) and len(obs.reading.char_confidences) >= len(stripped):
                prob = float(obs.reading.char_confidences[pos])
            else:
                prob = float(obs.reading.avg_confidence)

            weight = max(1e-4, prob)
            char_weight[ch] += weight
            char_probs_sum[ch] += prob
            char_counts[ch] += 1

        winner_ch = max(char_weight, key=lambda c: char_weight[c])
        total_w = sum(char_weight.values())
        consensus = char_weight[winner_ch] / total_w if total_w > 0 else 0.0
        winner_avg_prob = char_probs_sum[winner_ch] / max(1, char_counts[winner_ch])

        voted_chars.append(winner_ch)
        voted_char_confs.append(round(winner_avg_prob, 4))
        position_consensuses.append(consensus)

    voted_text = "".join(voted_chars)
    avg_confidence = sum(voted_char_confs) / len(voted_char_confs)
    min_char_conf = min(voted_char_confs)
    min_consensus = min(position_consensuses)

    # Pick representative raw_text from highest-confidence matching observation (or overall best in bucket).
    exact_matches = [obs for obs, stripped in bucket if stripped == voted_text]
    pool = exact_matches if exact_matches else [obs for obs, _ in bucket]
    best_obs = max(pool, key=lambda item: (item.reading.avg_confidence, item.sharpness))

    validation = normalize_and_validate(voted_text, validation_cfg)
    # Preserve the original OCR raw string on the validation result.
    validation = ValidationResult(
        raw_text=best_obs.reading.text,
        plate=validation.plate,
        valid_format=validation.valid_format,
        plate_type=validation.plate_type,
        fixes_applied=validation.fixes_applied,
    )

    is_stable = frames_used >= min_votes_required and min_consensus >= voter_cfg.min_char_consensus
    meets_confidence = (
        avg_confidence >= voter_cfg.min_avg_confidence
        and min_char_conf >= voter_cfg.min_char_confidence
    )
    should_emit = is_stable and meets_confidence
    return VoteOutcome(
        validation=validation,
        avg_confidence=round(avg_confidence, 4),
        char_confidences=voted_char_confs,
        min_consensus=round(min_consensus, 4),
        frames_used=frames_used,
        total_observations=len(observations),
        is_stable=is_stable,
        meets_confidence=meets_confidence,
        should_emit=should_emit,
        is_low_confidence=not should_emit,
        best_observation=best_obs,
    )


class CooldownRegistry:
    """
    Monotonic-time deduplication window per plate key with bounded memory pruning.
    """

    def __init__(self, cooldown_seconds: float, max_entries: int = 10000) -> None:
        self._cooldown_seconds = cooldown_seconds
        self._max_entries = max_entries
        self._last_emitted: dict[str, float] = {}
        self._prune_counter = 0

    def is_in_cooldown(self, key: str, now_monotonic: float) -> bool:
        """Return True if key was emitted within the active cooldown window."""
        if self._cooldown_seconds <= 0:
            return False
        last_ts = self._last_emitted.get(key)
        if last_ts is None:
            return False
        return (now_monotonic - last_ts) < self._cooldown_seconds

    def record(self, key: str, now_monotonic: float) -> None:
        """Record emission timestamp for key and periodically prune expired entries."""
        if self._cooldown_seconds <= 0:
            return
        self._last_emitted[key] = now_monotonic
        self._prune_counter += 1
        if self._prune_counter >= 100 or len(self._last_emitted) > self._max_entries:
            self.prune(now_monotonic)
            self._prune_counter = 0

    def prune(self, now_monotonic: float) -> int:
        """Remove expired cooldown entries and enforce hard upper bound."""
        if self._cooldown_seconds <= 0:
            removed = len(self._last_emitted)
            self._last_emitted.clear()
            return removed

        expired_keys = [
            k for k, ts in self._last_emitted.items() if (now_monotonic - ts) >= self._cooldown_seconds
        ]
        for k in expired_keys:
            del self._last_emitted[k]

        removed = len(expired_keys)
        if len(self._last_emitted) > self._max_entries:
            # Drop oldest entries if unusually high cardinality within one window.
            ordered = sorted(self._last_emitted.items(), key=lambda item: item[1])
            excess = len(self._last_emitted) - self._max_entries
            for k, _ in ordered[:excess]:
                del self._last_emitted[k]
            removed += excess
        return removed

    def __len__(self) -> int:
        return len(self._last_emitted)

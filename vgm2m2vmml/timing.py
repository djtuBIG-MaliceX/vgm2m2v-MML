"""Sample-exact and quantized musical timing."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
from typing import Any, Iterable

from .model import ControlPoint, Note, Track
from .optimize import detect_bpm
from .vgm import VGM_RATE

TICKS_PER_WHOLE = 1920
EXACT_CLOCK_COUNT = 88200
MAX_DIRECT_LENGTH = 65535
_MUSICAL_DENOMINATOR = 240 * VGM_RATE


@dataclass(frozen=True, slots=True)
class TimingConfig:
    mode: str
    bpm: int
    clock_count: int

    @classmethod
    def create(cls, mode: str, bpm: int | None, tracks: list[Track], duration_samples: int, recording_rate: int = 60) -> "TimingConfig":
        if mode == "exact":
            if bpm is not None:
                raise ValueError("BPM cannot be forced in exact timing mode")
            return cls("exact", 120, EXACT_CLOCK_COUNT)
        if mode != "musical":
            raise ValueError(f"unknown timing mode: {mode}")
        if bpm is not None:
            if not isinstance(bpm, int) or not 1 <= bpm <= 1200:
                raise ValueError("BPM must be an integer between 1 and 1200")
            return cls(mode, bpm, TICKS_PER_WHOLE)
        detected, _cost = detect_bpm(tracks, duration_samples, recording_rate)
        return cls(mode, detected, TICKS_PER_WHOLE)

    def ticks(self, samples: int) -> int:
        if self.mode == "exact":
            return samples
        return (samples * self.bpm * TICKS_PER_WHOLE + _MUSICAL_DENOMINATOR // 2) // _MUSICAL_DENOMINATOR

    def samples(self, ticks: int) -> float:
        if self.mode == "exact":
            return float(ticks)
        return ticks * _MUSICAL_DENOMINATOR / (self.bpm * TICKS_PER_WHOLE)


@dataclass(slots=True)
class QNote:
    start: int
    end: int
    pitch: Any
    voice: Any
    gain: float
    pan: int
    pitch_points: list[ControlPoint]
    gain_points: list[ControlPoint]
    pan_points: list[ControlPoint]
    wave_points: list[ControlPoint]
    operator_points: list[ControlPoint]
    sample_hit: Any
    tag: str
    sequence: int
    end_sequence: int
    source_start: int
    source_end: int
    macros: list[str] = field(default_factory=list)
    pitch_octave_scaling: bool = False


@dataclass(slots=True)
class QuantizedTrack:
    notes: list[QNote]
    onset_errors: list[float] = field(default_factory=list)
    collapsed_controls: int = 0


def _value_at(points: list[ControlPoint], initial: Any, sample: int) -> Any:
    value = initial
    for point in sorted(points, key=lambda p: (p.sample, p.sequence)):
        if point.sample > sample:
            break
        value = point.value
    return value


def _split_at_loop(note: Note, loop_sample: int) -> list[Note]:
    if loop_sample is None or not note.start < loop_sample < note.end:
        return [note]
    intro = replace(
        note, end=loop_sample,
        pitch_points=[p for p in note.pitch_points if p.sample < loop_sample],
        gain_points=[p for p in note.gain_points if p.sample < loop_sample],
        pan_points=[p for p in note.pan_points if p.sample < loop_sample],
        wave_points=[p for p in note.wave_points if p.sample < loop_sample],
        operator_points=[p for p in note.operator_points if p.sample < loop_sample],
    )
    post = replace(
        note, start=loop_sample,
        pitch=_value_at(note.pitch_points, note.pitch, loop_sample),
        gain=_value_at(note.gain_points, note.gain, loop_sample),
        pan=_value_at(note.pan_points, note.pan, loop_sample),
        pitch_points=[p for p in note.pitch_points if p.sample > loop_sample],
        gain_points=[p for p in note.gain_points if p.sample > loop_sample],
        pan_points=[p for p in note.pan_points if p.sample > loop_sample],
        wave_points=[p for p in note.wave_points if p.sample > loop_sample],
        operator_points=[p for p in note.operator_points if p.sample > loop_sample],
    )
    return [intro, post]


def _points(points: Iterable[ControlPoint], note: Note, start: int, end: int, timing: TimingConfig, kind: str) -> tuple[list[ControlPoint], int]:
    quantized: list[ControlPoint] = []
    collapsed = 0
    for point in sorted(points, key=lambda p: (p.sample, p.sequence)):
        if not (note.start <= point.sample < note.end if kind == "operator" else note.start < point.sample < note.end):
            continue
        tick = max(start, min(end, timing.ticks(point.sample)))
        if kind != "operator" and quantized and quantized[-1].sample == tick:
            quantized[-1] = ControlPoint(tick, point.value, point.sequence)
            collapsed += 1
        else:
            quantized.append(ControlPoint(tick, point.value, point.sequence))
    return quantized, collapsed


def quantize_track(track: Track, timing: TimingConfig, duration_samples: int, loop_sample: int | None) -> QuantizedTrack:
    end_tick = timing.ticks(duration_samples)
    source_notes = [segment for note in sorted(track.notes, key=lambda n: (n.start, n.sequence)) for segment in _split_at_loop(note, loop_sample)]
    result = QuantizedTrack([])
    previous: QNote | None = None
    for note in source_notes:
        if note.end <= note.start or note.start >= duration_samples:
            continue
        start = max(0, min(end_tick, timing.ticks(note.start)))
        end = max(0, min(end_tick, timing.ticks(min(note.end, duration_samples))))
        if previous is not None and start < previous.end:
            if start <= previous.start:
                start = previous.start + 1
            previous.end = min(previous.end, start)
        if (
            previous is not None
            and previous.tag == "rhythm"
            and start == previous.end
            and previous.end > previous.start
        ):
            # A same-sample off/on retrigger must become an off tick followed by
            # an on tick; mml2vgm otherwise coalesces both into one held note.
            previous.end -= 1
        if start >= end_tick:
            continue
        end = max(start + 1, end)
        end = min(end_tick, end)
        if end <= start:
            continue
        qnote = QNote(start, end, note.pitch, note.voice, note.gain, note.pan, [], [], [], [], [], note.sample_hit, note.tag, note.sequence, note.end_sequence, note.start, note.end)
        qnote.pitch_octave_scaling = bool(track.metadata.get("sn_arp_scaling"))
        for name in ("pitch", "gain", "pan", "wave", "operator"):
            points, collapsed = _points(getattr(note, f"{name}_points"), note, start, end, timing, name)
            setattr(qnote, f"{name}_points", points)
            result.collapsed_controls += collapsed
        result.notes.append(qnote)
        result.onset_errors.append(timing.samples(start) - note.start)
        previous = qnote
    return result


def quantization_stats(errors: Iterable[float]) -> dict[str, float]:
    values = list(errors)
    if not values:
        return {"max_onset_error_samples": 0.0, "rms_onset_error_samples": 0.0}
    return {
        "max_onset_error_samples": max(abs(value) for value in values),
        "rms_onset_error_samples": math.sqrt(sum(value * value for value in values) / len(values)),
    }


def length_suffix(ticks: int, clock_count: int = TICKS_PER_WHOLE) -> str:
    if ticks <= 0:
        raise ValueError("MML durations must be positive")
    pieces: list[str] = []
    remaining = ticks
    split_direct = ticks > MAX_DIRECT_LENGTH
    while remaining:
        piece = min(remaining, MAX_DIRECT_LENGTH)
        if not split_direct and clock_count == TICKS_PER_WHOLE and piece <= TICKS_PER_WHOLE and TICKS_PER_WHOLE % piece == 0:
            pieces.append(str(TICKS_PER_WHOLE // piece))
        else:
            pieces.append(f"#{piece}")
        remaining -= piece
    return "^".join(pieces)

"""Shared chip extractor results and ordered-write helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from ..model import ChipWrite, Track, Voice, WaveTable


@dataclass
class ExtractResult:
    tracks: list[Track] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, object] = field(default_factory=dict)
    waves: list[WaveTable] = field(default_factory=list)
    samples: list[object] = field(default_factory=list)


def sorted_writes(writes: list[ChipWrite], chip: str, instance: int) -> list[ChipWrite]:
    return sorted(
        (write for write in writes if write.chip == chip and write.instance == instance),
        key=lambda write: (write.sample, write.sequence),
    )


class WaveLibrary:
    def __init__(self) -> None:
        self.waves: list[WaveTable] = []
        self._ids: dict[bytes, int] = {}

    def add(self, data: bytes) -> WaveTable:
        if len(data) != 32:
            raise ValueError("SCC waveforms contain exactly 32 bytes")
        wave_id = self._ids.get(data)
        if wave_id is None:
            wave_id = len(self.waves)
            if wave_id >= 256:
                raise ValueError("waveform namespace exceeds 256 definitions")
            self._ids[data] = wave_id
            wave = WaveTable(data, wave_id)
            self.waves.append(wave)
            return wave
        return self.waves[wave_id]


class VoiceLibrary:
    def __init__(self) -> None:
        self.voices: list[Voice] = []
        self._ids: dict[tuple, int] = {}

    def add_factory(self, family: str, key: tuple, factory) -> Voice:
        full_key = (family, key)
        voice_id = self._ids.get(full_key)
        if voice_id is None:
            voice_id = sum(1 for existing in self._ids if existing[0] == family)
            if voice_id >= 256:
                raise ValueError(f"{family} instrument namespace exceeds 256 definitions")
            self._ids[full_key] = voice_id
            voice = Voice(family, factory(voice_id), voice_id)
            self.voices.append(voice)
            return voice
        return next(voice for voice in self.voices if voice.voice_id == voice_id)

    def add(self, family: str, key: tuple, definition: str) -> Voice:
        full_key = (family, key)
        voice_id = self._ids.get(full_key)
        if voice_id is None:
            voice_id = sum(1 for key in self._ids if key[0] == family)
            if voice_id >= 256:
                raise ValueError(f"{family} instrument namespace exceeds 256 definitions")
            self._ids[full_key] = voice_id
            voice = Voice(family, definition, voice_id)
            self.voices.append(voice)
            return voice
        return next(voice for voice in self.voices if voice.voice_id == voice_id)


def sn_target_level(attenuation: int, gain: float) -> tuple[int, float]:
    """Map source attenuation through gain to mml2vgm's 0..15 volume."""
    if attenuation >= 15 or gain <= 0:
        return 0, 0.0
    source_linear = 10.0 ** (-attenuation / 10.0)
    desired = source_linear * gain
    level = max(0, min(15, round(15 + 10 * math.log10(desired))))
    actual = 10.0 ** (-(15 - level) / 10.0)
    error_db = 20 * math.log10(actual / desired) if desired > 0 and actual > 0 else 0.0
    return level, abs(error_db)

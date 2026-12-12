"""Konami K051649/K052539 SCC wavetable reconstruction."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..model import ControlPoint, Note, Track, WaveTable
from ..pitch import scc_target_pitch
from ..vgm import VgmFile
from .common import ExtractResult, WaveLibrary, sorted_writes

SCC_VOICES = 5
SCC_MIN_PERIOD = 9
SCC_REFIT = 735


@dataclass
class _Voice:
    wave: bytearray = field(default_factory=lambda: bytearray(32))
    freq: int = 0
    volume: int = 0
    gate: bool = False
    note: Note | None = None


def extract_scc(vgm: VgmFile, instance: int, order: int, waves: WaveLibrary | None = None) -> ExtractResult:
    writes = sorted_writes(vgm.writes, "k051649", instance)
    result = ExtractResult()
    if not writes:
        return result
    clock = vgm.clock("k051649", instance)
    plus = bool(vgm.raw_clocks.get("k051649", 0) & 0x80000000)
    waves = waves or WaveLibrary()
    prefix = "K" if instance == 0 else "Ks"
    tracks = [Track("k051649", instance, channel, f"{prefix}{channel + 1}", order + channel) for channel in range(SCC_VOICES)]
    for track in tracks:
        track.metadata.update(volume_max=15, initial_volume=15, initial_pan=2, pan_supported=False)
    voices = [_Voice() for _ in range(SCC_VOICES)]
    test = 0
    stats = {"notes": 0, "wave_changes": 0, "test_writes": 0}

    def image(voice: _Voice) -> WaveTable:
        return waves.add(bytes(voice.wave))

    def audible(voice: _Voice) -> bool:
        return voice.gate and voice.volume > 0 and voice.freq >= SCC_MIN_PERIOD and any(voice.wave)

    def close(channel: int, sample: int, sequence: int) -> None:
        voice = voices[channel]
        if voice.note is not None:
            voice.note.end = sample
            voice.note.end_sequence = sequence
            tracks[channel].notes.append(voice.note)
            voice.note = None

    def start(channel: int, sample: int, sequence: int) -> None:
        voice = voices[channel]
        if voice.note is not None or not audible(voice):
            return
        note = Note(
            sample, sample, scc_target_pitch(voice.freq, clock), image(voice),
            voice.volume, 2, tag="scc", sequence=sequence,
        )
        voice.note = note
        stats["notes"] += 1

    def update(channel: int, sample: int, sequence: int) -> None:
        voice = voices[channel]
        if audible(voice):
            start(channel, sample, sequence)
        else:
            close(channel, sample, sequence)

    for write in writes:
        bank, addr, value, sample, sequence = write.reg >> 8, write.reg & 0xFF, write.val & 0xFF, write.sample, write.sequence
        if bank in (0x0, 0x4):
            if bank == 0 and test & 0x40:
                continue
            if bank == 0x4 and not plus:
                addr = 0x60 | (addr & 0x1F)
            elif plus and addr >= 0xA0:
                continue
            if plus and 0x80 <= addr <= 0x9F:
                targets = (4,)
            elif not plus and addr >= 0x60:
                targets = (3, 4)
            else:
                targets = (addr >> 5,)
            for channel in targets:
                voice = voices[channel]
                changed = voice.wave[addr & 0x1F] != value
                voice.wave[addr & 0x1F] = value
                if not changed or voice.note is None:
                    continue
                table = image(voice)
                note = voice.note
                if sample - note.start <= SCC_REFIT:
                    note.voice = table
                elif note.wave_points and note.wave_points[-1].sample == sample:
                    note.wave_points[-1] = ControlPoint(sample, table, sequence)
                    stats["wave_changes"] += 1
                else:
                    note.wave_points.append(ControlPoint(sample, table, sequence))
                    stats["wave_changes"] += 1
            continue
        if bank == 0x1:
            channel = (addr >> 1) % SCC_VOICES
            voice = voices[channel]
            if addr & 1:
                voice.freq = (voice.freq & 0x0FF) | ((value & 0x0F) << 8)
            else:
                voice.freq = (voice.freq & 0xF00) | value
            note = voice.note
            if note is not None and voice.freq >= SCC_MIN_PERIOD:
                pitch = scc_target_pitch(voice.freq, clock)
                if sample - note.start <= SCC_REFIT:
                    note.pitch = pitch
                elif note.pitch != pitch:
                    note.pitch_points.append(ControlPoint(sample, pitch, sequence))
            update(channel, sample, sequence)
            continue
        if bank == 0x2:
            channel = addr % SCC_VOICES
            voice = voices[channel]
            voice.volume = value & 0x0F
            note = voice.note
            if note is not None and voice.volume > 0:
                if sample - note.start <= SCC_REFIT:
                    note.gain = voice.volume
                elif note.gain != voice.volume:
                    note.gain_points.append(ControlPoint(sample, voice.volume, sequence))
            update(channel, sample, sequence)
            continue
        if bank == 0x3:
            for channel in range(SCC_VOICES):
                voices[channel].gate = bool(value & (1 << channel))
                update(channel, sample, sequence)
            continue
        if bank == 0x5:
            test = value
            stats["test_writes"] += 1
            if value & 0x03:
                result.warnings.append(f"K051649[{instance}] frequency test bits 0x{value:02X} use direct chip behavior; note periods may differ")
            continue
    for channel in range(SCC_VOICES):
        close(channel, vgm.duration_samples, 1 << 30)
    result.tracks = [track for track in tracks if track.notes]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    result.waves = waves.waves
    result.stats.update(stats)
    result.stats["scc_plus"] = plus
    if plus:
        result.warnings.append(f"K051649[{instance}] converted as K052539 SCC+ with five independent waveforms")
    return result

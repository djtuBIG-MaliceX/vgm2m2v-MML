"""Atari Pokey native-note conversion."""

from __future__ import annotations

from ..model import ControlPoint, Note, Track
from ..pitch import pokey_target_period
from ..vgm import VgmFile
from .common import ExtractResult, sorted_writes


def extract_pokey(vgm: VgmFile, instance: int, order: int) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "pokey", instance)
    if not writes:
        return result
    clock = vgm.clocks.get(("pokey", instance), 1_789_772) or 1_789_772
    periods = [0] * 4
    controls = [0] * 4
    tracks = [
        Track("pokey", instance, index, f"Pa{index + 1}" if instance == 0 else f"Pb{index + 1}", order + index)
        for index in range(4)
    ]
    for track in tracks:
        track.metadata.update(volume_max=15, initial_volume=15, pan_supported=False, noise=True)
    active: list[Note | None] = [None] * 4
    unpitched = 0

    def close(voice: int, sample: int) -> None:
        note = active[voice]
        if note is not None:
            note.end = max(note.start + 1, sample)
            active[voice] = None

    for write in writes:
        register, value = write.reg & 0x0F, write.val & 0xFF
        if register in (0, 2, 4, 6):
            voice = register // 2
            periods[voice] = value
            note = active[voice]
            if note is not None:
                pitch = pokey_target_period(value, clock)
                if pitch.register_value != getattr(note.pitch, "register_value", None):
                    note.pitch_points.append(ControlPoint(write.sample, pitch, write.sequence))
            continue
        if register in (1, 3, 5, 7):
            voice = register // 2
            old = controls[voice]
            controls[voice] = value
            volume = value & 0x0F
            mode = (value >> 4) & 0x07
            note = active[voice]
            if volume == 0:
                close(voice, write.sample)
                continue
            if note is None:
                pitch = pokey_target_period(periods[voice], clock)
                note = Note(
                    write.sample, vgm.duration_samples, pitch, voice=mode,
                    gain=volume / 15.0, sequence=write.sequence, tag="pokey",
                )
                active[voice] = note
                tracks[voice].notes.append(note)
            elif volume != (old & 0x0F):
                note.gain_points.append(ControlPoint(write.sample, volume / 15.0, write.sequence))
                if mode != note.voice:
                    note.voice = mode
            continue
        if register == 8 and value:
            unpitched += 1
    for voice in range(4):
        close(voice, vgm.duration_samples)
    result.tracks = [track for track in tracks if track.notes]
    result.stats.update(pokey_notes=sum(len(track.notes) for track in result.tracks))
    if unpitched:
        result.warnings.append(
            f"Pokey[{instance}] {unpitched} AUDCTL write(s) with linked/16-bit/high-pass modes are approximated"
        )
    return result

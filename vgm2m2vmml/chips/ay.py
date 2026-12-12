"""Standalone AY-3-8910/YM2149 tone, noise and envelope reconstruction."""

from __future__ import annotations

from ..model import ControlPoint, Note, RawWrite, Track
from ..pitch import AY_TARGET_CLOCK, ay_target_pitch
from ..vgm import VgmFile
from .common import ExtractResult, sorted_writes


def _last_value(points: list[ControlPoint], initial: object) -> object:
    return points[-1].value if points else initial


def extract_ay(vgm: VgmFile, instance: int, order: int) -> ExtractResult:
    writes = sorted_writes(vgm.writes, "ay8910", instance)
    result = ExtractResult()
    if not writes:
        return result
    clock = vgm.clock("ay8910", instance)
    flags = int(vgm.chip_flags.get("ay8910_flags", 0) or 0)
    pin26_low = bool(flags & 0x10)
    effective_clock = max(1, clock // 2) if pin26_low else clock
    clock_ratio = AY_TARGET_CLOCK / effective_clock
    prefix = "A" if instance == 0 else "As"
    tracks = [Track("ay8910", instance, channel, f"{prefix}{channel + 1}", order + channel) for channel in range(3)]
    for track in tracks:
        track.metadata.update(volume_max=15, initial_volume=0, initial_pan=2, pan_supported=False)
    values = [0] * 16
    active: list[Note | None] = [None] * 3
    raw_channels = [False] * 3
    stats = {"notes": 0, "envelope_fallbacks": 0}

    def period(channel: int) -> int:
        return values[channel * 2] | ((values[channel * 2 + 1] & 0x0F) << 8)

    def mixer(channel: int) -> int:
        return (0 if values[7] & (1 << channel) else 1) | (0 if values[7] & (8 << channel) else 2)

    def close(channel: int, sample: int, sequence: int) -> None:
        note = active[channel]
        if note is not None:
            note.end = sample
            note.end_sequence = sequence
            tracks[channel].notes.append(note)
            active[channel] = None

    def refresh(channel: int, sample: int, sequence: int) -> None:
        volume_reg = values[8 + channel]
        envelope = bool(volume_reg & 0x10)
        # mml2vgm emits this value directly as the AY attenuation level.
        level = volume_reg & 0x0F
        mix = mixer(channel)
        if envelope:
            if not raw_channels[channel]:
                stats["envelope_fallbacks"] += 1
            raw_channels[channel] = True
            close(channel, sample, sequence)
            target = ay_target_pitch(period(channel), effective_clock).register_value
            tracks[channel].raw_writes.extend((
                RawWrite(sample, channel * 2, target & 0xFF, sequence),
                RawWrite(sample, channel * 2 + 1, (target >> 8) & 0x0F, sequence),
                RawWrite(sample, 7, values[7], sequence),
                RawWrite(sample, 8 + channel, volume_reg, sequence),
            ))
            return
        if raw_channels[channel]:
            return
        audible = mix != 0 and period(channel) > 0
        note = active[channel]
        if not audible:
            close(channel, sample, sequence)
            return
        pitch = ay_target_pitch(period(channel), effective_clock)
        if note is None:
            note = Note(sample, sample, pitch, None, level, 2, tag="ay", sequence=sequence)
            active[channel] = note
            stats["notes"] += 1
        elif note.start == sample:
            note.pitch = pitch
            note.gain = level
        else:
            if _last_value(note.pitch_points, note.pitch) != pitch:
                note.pitch_points.append(ControlPoint(sample, pitch, sequence))
            if _last_value(note.gain_points, note.gain) != level:
                note.gain_points.append(ControlPoint(sample, level, sequence))

    for write in writes:
        reg, value, sample, sequence = write.reg & 0xFF, write.val & 0xFF, write.sample, write.sequence
        if reg == 7:
            values[7] = value
            for channel in range(3):
                tracks[channel].state_points.append(ControlPoint(sample, f"P{mixer(channel)}", sequence))
                if raw_channels[channel]:
                    tracks[channel].raw_writes.append(RawWrite(sample, 7, value, sequence))
                else:
                    close(channel, sample, sequence)
                    refresh(channel, sample, sequence)
            continue
        if reg < 6:
            values[reg] = value
            channel = reg // 2
            if raw_channels[channel]:
                target = ay_target_pitch(period(channel), effective_clock).register_value
                tracks[channel].raw_writes.append(RawWrite(sample, reg, (target >> (8 if reg & 1 else 0)) & 0xFF, sequence))
            elif active[channel] is not None:
                refresh(channel, sample, sequence)
            continue
        if reg == 6:
            values[6] = value
            noise = min(0x1F, round((value & 0x1F) * clock_ratio))
            tracks[0].raw_writes.append(RawWrite(sample, 6, noise, sequence))
            continue
        values[reg] = value
        if 8 <= reg <= 10:
            channel = reg - 8
            if raw_channels[channel]:
                tracks[channel].raw_writes.append(RawWrite(sample, reg, value, sequence))
            else:
                refresh(channel, sample, sequence)
        else:
            for channel in range(3):
                if raw_channels[channel]:
                    tracks[channel].raw_writes.append(RawWrite(sample, reg, value, sequence))
    for channel in range(3):
        close(channel, vgm.duration_samples, 1 << 30)
    result.tracks = [track for track in tracks if track.notes or track.raw_writes or track.state_points]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    if pin26_low:
        result.warnings.append(f"AY-3-8910[{instance}] YM2149 pin 26 low: source clock divided by 2 for pitch and noise rate")
    if clock != AY_TARGET_CLOCK:
        result.warnings.append(f"AY-3-8910[{instance}] source clock {clock} compensated to {AY_TARGET_CLOCK} target pitch")
    if stats["envelope_fallbacks"]:
        result.warnings.append(f"AY-3-8910[{instance}] {stats['envelope_fallbacks']} hardware-envelope channel update(s) use direct register playback")
    result.stats.update(notes=stats["notes"], envelope_fallbacks=stats["envelope_fallbacks"])
    return result

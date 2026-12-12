"""SN76489 serial register reconstruction and native DCSG tracks."""

from __future__ import annotations

from dataclasses import dataclass

from ..model import ChipWrite, ControlPoint, Note, RawWrite, Track
from ..pitch import SN_TARGET_CLOCK, TargetPitch, sn_target_period
from ..vgm import VgmFile
from .common import ExtractResult, sn_target_level, sorted_writes


@dataclass(slots=True)
class _Channel:
    divider: int = 0
    attenuation: int = 15
    noise_mode: int = 0


def _value(note: Note, points: list[ControlPoint], initial):
    return points[-1].value if points else initial


class _SnChip:
    def __init__(self, vgm: VgmFile, instance: int, order: int, native_starts: set[int]) -> None:
        self.instance = instance
        self.native_starts = native_starts
        self.clock = vgm.clock("sn76489", instance)
        self.gain = vgm.main_gain * vgm.chip_gain("sn76489", instance)
        self.channels = [_Channel() for _ in range(4)]
        self.latched_channel = 0
        self.latched_volume = False
        self.stereo_mask = 0xFF
        prefix = "S" if instance == 0 else "Ss"
        self.tracks = [Track("sn76489", instance, channel, f"{prefix}{channel + 1}", order + channel) for channel in range(4)]
        for track in self.tracks:
            track.metadata.update(volume_max=15, initial_volume=15, initial_pan=3, sn_arp_scaling=True)
        self.tracks[3].metadata["noise"] = True
        self.active: list[Note | None] = [None] * 4
        self.gain_error = 0.0
        self.pitch_error = 0.0

    def _pan(self, channel: int) -> int:
        left = bool(self.stereo_mask & (0x10 << channel))
        right = bool(self.stereo_mask & (1 << channel))
        return (2 if left else 0) | (1 if right else 0)

    def _pitch(self, channel: int) -> TargetPitch:
        if channel < 3:
            return sn_target_period(self.channels[channel].divider, self.clock)
        if self.channels[3].noise_mode & 3 == 3:
            return sn_target_period(self.channels[2].divider, self.clock)
        return TargetPitch(3, 0, 0, 0)

    def _volume(self, channel: int) -> int:
        level, error = sn_target_level(self.channels[channel].attenuation, self.gain)
        self.gain_error = max(self.gain_error, error)
        return level

    def _close(self, channel: int, sample: int, sequence: int) -> None:
        note = self.active[channel]
        if note is None:
            return
        note.end = sample
        note.end_sequence = sequence
        self.tracks[channel].notes.append(note)
        self.active[channel] = None

    def _refresh(self, channel: int, sample: int, sequence: int, attack: bool = False) -> None:
        state = self.channels[channel]
        pan = self._pan(channel)
        audible = state.attenuation < 15 and (channel == 3 or state.divider > 0)
        note = self.active[channel]
        if not audible:
            self._close(channel, sample, sequence)
            return
        pitch = self._pitch(channel)
        gain = self._volume(channel)
        mode = state.noise_mode if channel == 3 else None
        if note is None or (attack and note.gain > 0):
            self._close(channel, sample, sequence)
            tag = "sn-noise-tapped" if channel == 3 and mode is not None and mode & 3 == 3 else "sn-noise" if channel == 3 else "sn76489"
            note = Note(sample, sample, pitch, mode, gain, pan, tag=tag, sequence=sequence)
            self.active[channel] = note
            self.pitch_error = max(self.pitch_error, abs(pitch.frequency_error))
            return
        if sample == note.start and note.gain == 0:
            note.pitch = pitch
            note.gain = gain
            note.pan = pan
            note.voice = mode
            note.tag = "sn-noise-tapped" if channel == 3 and mode is not None and mode & 3 == 3 else "sn-noise" if channel == 3 else "sn76489"
            return
        if _value(note, note.pitch_points, note.pitch) != pitch:
            note.pitch_points.append(ControlPoint(sample, pitch, sequence))
            self.pitch_error = max(self.pitch_error, abs(pitch.frequency_error))
        if _value(note, note.gain_points, note.gain) != gain:
            note.gain_points.append(ControlPoint(sample, gain, sequence))
        if _value(note, note.pan_points, note.pan) != pan:
            note.pan_points.append(ControlPoint(sample, pan, sequence))
        if channel == 3 and _value(note, note.wave_points, note.voice) != mode:
            note.wave_points.append(ControlPoint(sample, mode, sequence))

    def write(self, write: ChipWrite) -> None:
        sample, sequence, value = write.sample, write.sequence, write.val & 0xFF
        if write.reg == 1:
            self.stereo_mask = value
            for channel in range(4):
                self._refresh(channel, sample, sequence)
            return
        attack = False
        target_channel = (value >> 5) & 3 if value & 0x80 else self.latched_channel
        volume_write = bool(value & 0x10) if value & 0x80 else self.latched_volume
        if not volume_write and sequence not in self.native_starts and self.active[target_channel] is None:
            state = self.channels[target_channel]
            if state.attenuation == 15 or self._pan(target_channel) == 0:
                self.tracks[target_channel].raw_writes.append(RawWrite(sample, 0, value, sequence))
        if value & 0x80:
            channel = (value >> 5) & 3
            self.latched_channel = channel
            self.latched_volume = bool(value & 0x10)
            data = value & 0x0F
            state = self.channels[channel]
            if self.latched_volume:
                old = state.attenuation
                state.attenuation = data
                attack = old >= 12 and data <= 4 and old - data >= 6
            elif channel == 3:
                state.noise_mode = data & 7
            else:
                state.divider = (state.divider & 0x3F0) | data
        else:
            channel = self.latched_channel
            state = self.channels[channel]
            data = value & 0x3F
            if self.latched_volume:
                old = state.attenuation
                state.attenuation = data & 0x0F
                attack = old >= 12 and state.attenuation <= 4 and old - state.attenuation >= 6
            elif channel == 3:
                state.noise_mode = data & 7
            else:
                state.divider = (state.divider & 0x0F) | (data << 4)
        self._refresh(channel, sample, sequence, attack)
        if sequence in self.native_starts and self.active[channel] is None:
            pitch = self._pitch(channel)
            mode = self.channels[channel].noise_mode if channel == 3 else None
            tag = "sn-noise-tapped" if channel == 3 and mode is not None and mode & 3 == 3 else "sn-noise" if channel == 3 else "sn76489"
            self.active[channel] = Note(sample, sample, pitch, mode, 0, self._pan(channel), tag=tag, sequence=sequence)
        if channel == 2 and self.channels[3].noise_mode & 3 == 3:
            self._refresh(3, sample, sequence)

    def finish(self, duration: int) -> None:
        for channel in range(4):
            self._close(channel, duration, 1 << 30)


def _silent_native_starts(writes: list[ChipWrite]) -> set[int]:
    starts: set[int] = set()
    attenuation = [15] * 4
    last_setup: list[int | None] = [None] * 4
    latched_channel = 0
    latched_volume = False
    for write in writes:
        if write.reg == 1:
            continue
        value = write.val & 0xFF
        if value & 0x80:
            latched_channel = (value >> 5) & 3
            latched_volume = bool(value & 0x10)
            channel = latched_channel
            is_volume = latched_volume
            new_level = value & 0x0F
        else:
            channel = latched_channel
            is_volume = latched_volume
            new_level = value & 0x0F
        if not is_volume:
            if attenuation[channel] == 15:
                last_setup[channel] = write.sequence
            continue
        old = attenuation[channel]
        if old == 15 and new_level < 15 and last_setup[channel] is not None:
            starts.add(last_setup[channel])
            last_setup[channel] = None
        attenuation[channel] = new_level
        if new_level == 15:
            last_setup[channel] = None
    return starts


def extract_sn76489(vgm: VgmFile, instance: int = 0, order: int = 0) -> ExtractResult:
    writes = sorted_writes(vgm.writes, "sn76489", instance)
    result = ExtractResult()
    if not writes:
        return result
    chip = _SnChip(vgm, instance, order, _silent_native_starts(writes))
    for write in writes:
        chip.write(write)
    chip.finish(vgm.duration_samples)
    result.tracks = [track for track in chip.tracks if track.notes]
    if chip.clock != SN_TARGET_CLOCK:
        result.warnings.append(
            f"SN76489[{instance}] clock {chip.clock} differs from mml2vgm target {SN_TARGET_CLOCK}; "
            "tone periods compensated, fixed noise rates use the target clock"
        )
    if chip.gain_error:
        result.warnings.append(f"SN76489[{instance}] maximum gain quantization/clamp error {chip.gain_error:.3f} dB")
    result.stats = {
        "notes": sum(len(track.notes) for track in result.tracks),
        "gain_error_db": chip.gain_error,
        "pitch_error_hz": chip.pitch_error,
    }
    return result

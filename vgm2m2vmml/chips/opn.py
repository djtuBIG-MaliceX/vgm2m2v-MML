"""YM2203/YM2608/YM2612 FM, SSG and YM2608 rhythm reconstruction."""

from __future__ import annotations

from dataclasses import dataclass, field
import copy
import math

from ..model import ChipWrite, ControlPoint, Note, RawWrite, Track
from ..pitch import OPN_TARGET_CLOCKS, opn_target_pitch, ssg_target_pitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

# mml2vgm patch rows use S1, S3, S2, S4; carriers are in that row order.
OPN_CARRIERS = {0: (3,), 1: (3,), 2: (3,), 3: (3,), 4: (1, 3), 5: (1, 2, 3), 6: (1, 2, 3), 7: (0, 1, 2, 3)}
SLOT_FOR_LOGICAL = (0, 2, 1, 3)
BURST_SAMPLES = 64


@dataclass(slots=True)
class _Operator:
    dt_mul: int = 0
    tl: int = 0x7F
    ks_ar: int = 0
    am_d1r: int = 0
    d2r: int = 0
    sl_rr: int = 0
    ssg_eg: int = 0

    def params(self) -> tuple[int, ...]:
        return (
            self.ks_ar & 0x1F, self.am_d1r & 0x1F, self.d2r & 0x1F, self.sl_rr & 0x0F,
            (self.sl_rr >> 4) & 0x0F, self.tl & 0x7F, (self.ks_ar >> 6) & 0x03,
            self.dt_mul & 0x0F, (self.dt_mul >> 4) & 0x07, self.am_d1r >> 7,
            self.ssg_eg & 0x0F,
        )


@dataclass
class _State:
    ops: list[list[_Operator]] = field(default_factory=lambda: [[_Operator() for _ in range(4)] for _ in range(6)])
    fnum: list[int] = field(default_factory=lambda: [0] * 6)
    block: list[int] = field(default_factory=lambda: [0] * 6)
    fb_alg: list[int] = field(default_factory=lambda: [0] * 6)
    pms_ams_pan: list[int] = field(default_factory=lambda: [0] * 6)
    special_ch3: bool = False
    dac_enable: bool = False

    def write(self, reg: int, value: int) -> None:
        bank = (reg >> 8) & 1
        low = reg & 0xFF
        if bank == 0 and low <= 0x2F:
            if low == 0x27:
                self.special_ch3 = bool(value & 0x40)
            elif low == 0x2B:
                self.dac_enable = bool(value & 0x80)
            return
        if 0x30 <= low <= 0x9F:
            channel = (low & 3) + (3 if bank else 0)
            operator = (low >> 2) & 3
            page = low & 0xF0
            target = self.ops[channel][operator]
            if page == 0x30:
                target.dt_mul = value
            elif page == 0x40:
                target.tl = value & 0x7F
            elif page == 0x50:
                target.ks_ar = value
            elif page == 0x60:
                target.am_d1r = value
            elif page == 0x70:
                target.d2r = value & 0x1F
            elif page == 0x80:
                target.sl_rr = value
            elif page == 0x90:
                target.ssg_eg = value & 0x0F
            return
        if 0xA0 <= low <= 0xA6:
            channel = (low & 3) + (3 if bank else 0)
            if low <= 0xA2:
                self.fnum[channel] = (self.fnum[channel] & 0x700) | value
            else:
                self.fnum[channel] = (self.fnum[channel] & 0xFF) | ((value & 7) << 8)
                self.block[channel] = (value >> 3) & 7
            return
        if 0xB0 <= low <= 0xB6:
            channel = (low & 3) + (3 if bank else 0)
            if low <= 0xB2:
                self.fb_alg[channel] = value
            elif low >= 0xB4:
                self.pms_ams_pan[channel] = value
            return

    def patch(self, channel: int) -> tuple:
        control = self.fb_alg[channel]
        operators = tuple(self.ops[channel][SLOT_FOR_LOGICAL[index]].params() for index in range(4))
        tl_writes = tuple((0x40 + channel + SLOT_FOR_LOGICAL[index] * 4, self.ops[channel][SLOT_FOR_LOGICAL[index]].tl & 0x7F) for index in range(4))
        return control & 7, (control >> 3) & 7, operators, tl_writes

    def pan(self, channel: int, kind: str) -> int:
        if kind == "ym2203":
            return 2
        field = (self.pms_ams_pan[channel] >> 6) & 3
        return {0: 0, 1: 1, 2: 2, 3: 3}.get(field, 2)

    def pitch(self, channel: int, kind: str, clock: int):
        return opn_target_pitch(self.block[channel], self.fnum[channel], clock, kind)


def _definition(patch: tuple, voice_id: object) -> str:
    algorithm, feedback, operators, _writes = patch
    lines = [f"'@ N {voice_id}", "   AR  DR  SR  RR  SL  TL  KS  ML  DT  AM  SSG-EG"]
    lines.extend("'@ " + ",".join(f"{value:03d}" for value in operator) for operator in operators)
    lines.extend(("   ALG FB", f"'@ {algorithm:03d},{feedback:03d}"))
    return "\n".join(lines)


def _floor(patch: tuple, mask: int) -> int:
    return min((patch[2][index][5] for index in OPN_CARRIERS[patch[0]] if mask & (1 << SLOT_FOR_LOGICAL[index])), default=0)


def _canonical(patch: tuple, mask: int) -> tuple:
    algorithm, feedback, operators, _writes = patch
    floor = _floor(patch, mask)
    carriers = set(OPN_CARRIERS[algorithm])
    return algorithm, feedback, tuple(
        operator[:5] + (
            0x7F if not mask & (1 << SLOT_FOR_LOGICAL[index])
            else max(0, operator[5] - floor) if index in carriers
            else operator[5],
        ) + operator[6:]
        for index, operator in enumerate(operators)
    ), patch[3]


def _gain_tl(gain: float) -> int:
    return max(0, round(-20.0 * math.log10(gain) / 0.75)) if gain > 0 else 127


def _burst(state: _State, writes: list[ChipWrite], start: int, channel: int) -> _State:
    snapshot = copy.deepcopy(state)
    sample = writes[start].sample
    bank = 1 if channel >= 3 else 0
    for write in writes[start + 1:]:
        if write.sample - sample > BURST_SAMPLES:
            break
        if ((write.reg >> 8) & 1) == bank and (write.reg & 3) == channel % 3:
            snapshot.write(write.reg, write.val)
    return snapshot


def _last_value(points: list[ControlPoint], initial: object) -> object:
    return points[-1].value if points else initial


def _key_channel(value: int, kind: str) -> int | None:
    raw = value & 7
    if raw < 3:
        return raw
    if raw == 3 or raw == 7:
        return None
    channel = raw - 1
    return channel if channel < (3 if kind == "ym2203" else 6) else None


def _ssg_extract(vgm: VgmFile, kind: str, instance: int, tracks: list[Track], start_order: int) -> dict[str, int]:
    writes = sorted_writes(vgm.writes, f"{kind}_ssg", instance)
    stats = {"ssg_notes": 0, "ssg_env_fallbacks": 0}
    if not writes:
        return stats
    clock = vgm.clock(kind, instance)
    target_clock = OPN_TARGET_CLOCKS[kind]
    values = [0] * 16
    active: list[Note | None] = [None] * 3
    raw_channels = [False] * 3
    gain = vgm.main_gain * vgm.chip_gain(kind, instance)

    def close_note(channel: int, sample: int, sequence: int) -> None:
        note = active[channel]
        if note is not None:
            note.end = sample
            note.end_sequence = sequence
            tracks[channel].notes.append(note)
            active[channel] = None

    def tone_period(channel: int) -> int:
        return values[channel * 2] | ((values[channel * 2 + 1] & 0x0F) << 8)

    def mixer(channel: int) -> int:
        return (0 if values[7] & (1 << channel) else 1) | (0 if values[7] & (8 << channel) else 2)

    def refresh(channel: int, sample: int, sequence: int) -> None:
        volume_reg = values[8 + channel]
        envelope = bool(volume_reg & 0x10)
        # mml2vgm writes the selected SSG level directly to the AY attenuation
        # register: 0 is loudest and 15 is silent.
        level = volume_reg & 0x0F
        mix = mixer(channel)
        tone_enabled = bool(mix & 1)
        noise_enabled = bool(mix & 2)
        audible = (mix != 0) or envelope
        if envelope:
            if not raw_channels[channel]:
                stats["ssg_env_fallbacks"] += 1
            raw_channels[channel] = True
            close_note(channel, sample, sequence)
            period = ssg_target_pitch(tone_period(channel), clock, target_clock).register_value
            tracks[channel].raw_writes.extend((
                RawWrite(sample, channel * 2, period & 0xFF, sequence),
                RawWrite(sample, channel * 2 + 1, (period >> 8) & 0x0F, sequence),
                RawWrite(sample, 7, values[7], sequence),
                RawWrite(sample, 8 + channel, volume_reg, sequence),
            ))
            return
        if raw_channels[channel]:
            # Preserve hardware-envelope and direct state exactly; pitch writes are
            # compensated below when the target clock differs.
            return
        note = active[channel]
        if not audible:
            close_note(channel, sample, sequence)
            return
        pitch = ssg_target_pitch(tone_period(channel), clock, target_clock)
        pan = 2
        if note is None:
            note = Note(sample, sample, pitch, None, level, pan, tag="opn-ssg", sequence=sequence)
            active[channel] = note
            stats["ssg_notes"] += 1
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
        if reg > 15:
            continue
        values[reg] = value
        if reg < 6:
            channel = reg // 2
            if raw_channels[channel]:
                period = ssg_target_pitch(tone_period(channel), clock, target_clock).register_value
                tracks[channel].raw_writes.append(RawWrite(sample, reg, (period >> (8 if reg & 1 else 0)) & 0xFF, sequence))
        elif reg == 6:
            tracks[0].raw_writes.append(RawWrite(sample, 6, value & 0x3F, sequence))
        elif reg == 7:
            for channel in range(3):
                tracks[channel].state_points.append(ControlPoint(sample, f"P{mixer(channel)}", sequence))
                if raw_channels[channel]:
                    tracks[channel].raw_writes.append(RawWrite(sample, 7, value, sequence))
                else:
                    close_note(channel, sample, sequence)
                    refresh(channel, sample, sequence)
        elif 8 <= reg <= 10:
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
        close_note(channel, vgm.duration_samples, 1 << 30)
    for channel, track in enumerate(tracks):
        track.metadata.update(volume_max=15, initial_volume=0, initial_pan=2, pan_supported=False)
        track.order = start_order + channel
    return stats


def extract_opn(vgm: VgmFile, library: VoiceLibrary, kind: str, instance: int, order: int) -> ExtractResult:
    writes = sorted_writes(vgm.writes, kind, instance)
    ssg_writes = sorted_writes(vgm.writes, f"{kind}_ssg", instance) if kind in ("ym2203", "ym2608") else []
    result = ExtractResult()
    if not writes and not ssg_writes:
        return result
    clock = vgm.clock(kind, instance)
    target_clock = OPN_TARGET_CLOCKS[kind]
    if clock != target_clock:
        result.warnings.append(f"{kind.upper()}[{instance}] source clock {clock} compensated to {target_clock} target pitch; timer/LFO rates use the target clock")
    fm_channels = 3 if kind == "ym2203" else 6
    fm_count = fm_channels + 3
    ssg_count = 3 if kind in ("ym2203", "ym2608") else 0
    rhythm_count = 6 if kind == "ym2608" else 0
    labels: list[str] = []
    if kind == "ym2203":
        labels = ["N1", "N2", "N3", "N4", "N5", "N6", "N7", "N8", "N9"]
    elif kind == "ym2608":
        labels = [f"P{index:02d}" for index in range(1, 20)]
    else:
        labels = ["F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9"]
    tracks = [Track(kind, instance, index, labels[index], order + index) for index in range(len(labels))]
    for track in tracks[:fm_count]:
        track.metadata.update(volume_max=127, initial_volume=127, initial_pan=2, pan_supported=kind != "ym2203", defer_initial_pan=True, operator_registers={reg: reg for reg in range(256)})
    state = _State()
    active: list[Note | None] = [None] * fm_channels
    masks = [0] * fm_channels
    grouped: list[list[ChipWrite]] = []
    for write in writes:
        if grouped and grouped[-1][0].sample == write.sample:
            grouped[-1].append(write)
        else:
            grouped.append([write])
    ordered = [write for group in grouped for write in sorted(group, key=lambda item: ((item.reg & 0xFF) == 0x28, item.sequence))]

    def close(channel: int, sample: int, sequence: int) -> None:
        note = active[channel]
        if note is not None:
            note.end = sample
            note.end_sequence = sequence
            tracks[channel].notes.append(note)
            active[channel] = None

    gain = vgm.main_gain * vgm.chip_gain(kind, instance)
    gain_tl = _gain_tl(gain)
    special_raw = 0
    dac_skips = 0
    for index, write in enumerate(ordered):
        reg, value, sample, sequence = write.reg, write.val & 0xFF, write.sample, write.sequence
        bank, low = (reg >> 8) & 1, reg & 0xFF
        if bank == 0 and low == 0x28:
            channel = _key_channel(value, kind)
            if channel is None:
                continue
            mask = (value >> 4) & 0x0F
            if channel == 5 and state.dac_enable:
                dac_skips += 1
                state.write(reg, value)
                continue
            if channel == 2 and state.special_ch3:
                tracks[2].raw_writes.append(RawWrite(sample, 0x28, value, sequence))
                special_raw += 1
                masks[channel] = mask
                close(channel, sample, sequence)
                continue
            if mask != masks[channel]:
                close(channel, sample, sequence)
                masks[channel] = mask
                if mask:
                    snapshot = _burst(state, ordered, index, channel)
                    patch = snapshot.patch(channel)
                    canonical = _canonical(patch, mask)
                    voice = library.add("opn", canonical, _definition(canonical, "{id}"))
                    floor = _floor(patch, mask)
                    note = Note(
                        sample, sample, snapshot.pitch(channel, kind, clock), voice,
                        max(0, min(127, 127 - floor - gain_tl)), snapshot.pan(channel, kind),
                        tag="opn", sequence=sequence,
                    )
                    pan_register = 0xB4 + (channel % 3)
                    note.operator_points.append(ControlPoint(sample, (pan_register, snapshot.pms_ams_pan[channel]), sequence))
                    active[channel] = note
            state.write(reg, value)
            continue
        old_special = state.special_ch3
        state.write(reg, value)
        if bank == 0 and low in (0x22, 0x27, 0x2B):
            tracks[0].raw_writes.append(RawWrite(sample, low, value, sequence))
            if low == 0x2B and state.dac_enable and active[5] is not None:
                close(5, sample, sequence)
            if low == 0x27 and state.special_ch3 != old_special:
                close(2, sample, sequence)
        if bank == 0 and state.special_ch3 and (0x30 <= low <= 0x9F or 0xA0 <= low <= 0xB6):
            if low == 0xB6:
                tracks[2].state_points.append(ControlPoint(sample, f"p{state.pan(2, kind)}", sequence))
            tracks[2].raw_writes.append(RawWrite(sample, low, value, sequence))
            continue
        if bank == 0 and 0x10 <= low <= 0x1F and kind == "ym2608":
            # Handled by the rhythm pass below.
            continue
        channel = (low & 3) + (3 if bank else 0)
        if channel >= fm_channels:
            continue
        note = active[channel]
        if bank == 0 and low == 0x28:
            continue
        if 0xA0 <= low <= 0xAF or 0xB0 <= low <= 0xB6:
            if note is not None:
                if 0xA0 <= low <= 0xA6:
                    point = state.pitch(channel, kind, clock)
                    if _last_value(note.pitch_points, note.pitch) != point:
                        note.pitch_points.append(ControlPoint(sample, point, sequence))
                elif 0xB0 <= low <= 0xB2:
                    note.operator_points.append(ControlPoint(sample, (low, value), sequence))
                else:
                    note.pan_points.append(ControlPoint(sample, state.pan(channel, kind), sequence))
                    note.operator_points.append(ControlPoint(sample, (low, value), sequence))
            continue
        if 0x30 <= low <= 0x9F and note is not None:
            adjusted = value
            if low & 0xF0 == 0x40:
                physical = (low >> 2) & 3
                logical = SLOT_FOR_LOGICAL.index(physical)
                if logical in OPN_CARRIERS[state.fb_alg[channel] & 7] and masks[channel] & (1 << physical):
                    adjusted = min(127, value + gain_tl)
            note.operator_points.append(ControlPoint(sample, (low, adjusted), sequence))
    for channel in range(fm_channels):
        close(channel, vgm.duration_samples, 1 << 30)

    ssg_tracks = tracks[fm_count:fm_count + ssg_count]
    ssg_stats = _ssg_extract(vgm, kind, instance, ssg_tracks, order + fm_count) if ssg_count else {}
    if ssg_stats.get("ssg_env_fallbacks"):
        result.warnings.append(
            f"{kind.upper()}[{instance}] {ssg_stats['ssg_env_fallbacks']} SSG hardware-envelope period update(s) use direct register playback"
        )
    if kind == "ym2608":
        rhythm_tracks = tracks[fm_count + ssg_count:fm_count + ssg_count + rhythm_count]
        for track in rhythm_tracks:
            track.metadata.update(volume_max=31, initial_volume=31, pan_supported=False)
        # Rhythm registers 0x18-0x1D are channel levels/pans, while 0x10
        # triggers all six pads. Keep every write on one part so same-sample
        # ordering is not changed by P13-P18 track scheduling.
        rhythm_writes = [write for write in writes if (write.reg >> 8) == 0 and 0x10 <= (write.reg & 0xFF) <= 0x1F]
        for write in rhythm_writes:
            low, value, sample, sequence = write.reg & 0xFF, write.val & 0xFF, write.sample, write.sequence
            rhythm_tracks[0].raw_writes.append(RawWrite(sample, low, value, sequence))

    if special_raw:
        result.warnings.append(f"{kind.upper()}[{instance}] channel-3 special mode preserved through direct register writes for {special_raw} key event(s); pitch is not clock-compensated")
    if dac_skips:
        result.warnings.append(f"YM2612[{instance}] {dac_skips} DAC-mode key-on(s) suppressed pending Phase 5 sample playback")
    result.tracks = [
        track for track in tracks
        if track.notes or track.raw_writes or track.state_points
    ]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    result.stats.update({
        "notes": sum(len(track.notes) for track in tracks[:fm_count]) + ssg_stats.get("ssg_notes", 0),
        "keyons": sum(len(track.notes) for track in tracks[:fm_count]),
        "ssg_notes": ssg_stats.get("ssg_notes", 0),
        "ssg_env_fallbacks": ssg_stats.get("ssg_env_fallbacks", 0),
        "dac_skips": dac_skips,
        "special_fallbacks": special_raw,
    })
    return result

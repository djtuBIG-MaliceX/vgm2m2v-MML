"""YM2151 register-state reconstruction and native OPM instruments."""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from ..model import ChipWrite, ControlPoint, Note, RawWrite, Track
from ..pitch import opm_target_pitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

CARRIERS = {0: (3,), 1: (3,), 2: (3,), 3: (3,), 4: (1, 3), 5: (1, 2, 3), 6: (1, 2, 3), 7: (0, 1, 2, 3)}
SLOT_FOR_LOGICAL = (0, 2, 1, 3)


@dataclass(slots=True)
class _Operator:
    dt_mul: int = 1
    tl: int = 0x7F
    ks_ar: int = 0x1F
    am_d1r: int = 0
    dt2_d2r: int = 0
    d1l_rr: int = 0xF7

    def params(self) -> tuple[int, ...]:
        return (
            self.ks_ar & 0x1F, self.am_d1r & 0x1F, self.dt2_d2r & 0x1F, self.d1l_rr & 15,
            (self.d1l_rr >> 4) & 15, self.tl & 0x7F, (self.ks_ar >> 6) & 3,
            self.dt_mul & 15, (self.dt_mul >> 4) & 7, (self.dt2_d2r >> 6) & 3,
            1 if self.am_d1r & 0x80 else 0,
        )


@dataclass
class _State:
    rl_fb_con: list[int] = field(default_factory=lambda: [0xC0] * 8)
    kc: list[int] = field(default_factory=lambda: [0] * 8)
    kf: list[int] = field(default_factory=lambda: [0] * 8)
    pms_ams: list[int] = field(default_factory=lambda: [0] * 8)
    ops: list[list[_Operator]] = field(default_factory=lambda: [[_Operator() for _ in range(4)] for _ in range(8)])

    def write(self, reg: int, value: int) -> None:
        if 0x20 <= reg <= 0x27:
            self.rl_fb_con[reg - 0x20] = value
        elif 0x28 <= reg <= 0x2F:
            self.kc[reg - 0x28] = value
        elif 0x30 <= reg <= 0x37:
            self.kf[reg - 0x30] = value
        elif 0x38 <= reg <= 0x3F:
            self.pms_ams[reg - 0x38] = value
        elif 0x40 <= reg <= 0xFF:
            channel = reg & 7
            operator = (reg >> 3) & 3
            target = self.ops[channel][operator]
            page = reg & 0xE0
            if page == 0x40:
                target.dt_mul = value
            elif page == 0x60:
                target.tl = value
            elif page == 0x80:
                target.ks_ar = value
            elif page == 0xA0:
                target.am_d1r = value
            elif page == 0xC0:
                target.dt2_d2r = value
            elif page == 0xE0:
                target.d1l_rr = value

    def patch(self, channel: int) -> tuple:
        control = self.rl_fb_con[channel]
        operators = tuple(self.ops[channel][SLOT_FOR_LOGICAL[index]].params() for index in range(4))
        tl_writes = tuple((0x60 + channel + SLOT_FOR_LOGICAL[index] * 8, self.ops[channel][SLOT_FOR_LOGICAL[index]].tl & 0x7F) for index in range(4))
        return control & 7, (control >> 3) & 7, operators, tl_writes

    def pan(self, channel: int) -> int:
        return (self.rl_fb_con[channel] >> 6) & 3


def _definition(patch: tuple, voice_id: object) -> str:
    algorithm, feedback, operators, _writes = patch
    lines = [f"'@ M {voice_id}", "   AR  DR  SR  RR  SL  TL  KS  ML  DT1 DT2 AME"]
    lines.extend("'@ " + ",".join(f"{value:03d}" for value in operator) for operator in operators)
    lines.extend(("   ALG FB", f"'@ {algorithm:03d},{feedback:03d}"))
    return "\n".join(lines)


def _canonical(patch: tuple, mask: int) -> tuple:
    algorithm, feedback, operators, _writes = patch
    carriers = set(CARRIERS[algorithm])
    floor = _floor(patch, mask)
    return algorithm, feedback, tuple(
        operator[:5] + (
            0x7F if not mask & (1 << SLOT_FOR_LOGICAL[index])
            else max(0, operator[5] - floor) if index in carriers
            else operator[5],
        ) + operator[6:]
        for index, operator in enumerate(operators)
    ), patch[3]


def _floor(patch: tuple, mask: int) -> int:
    algorithm = patch[0]
    return min((patch[2][index][5] for index in CARRIERS[algorithm] if mask & (1 << SLOT_FOR_LOGICAL[index])), default=0)


def extract_ym2151(vgm: VgmFile, library: VoiceLibrary, instance: int, order: int) -> ExtractResult:
    writes = sorted_writes(vgm.writes, "ym2151", instance)
    result = ExtractResult()
    if not writes:
        return result
    source_clock = vgm.clock("ym2151", instance)
    if source_clock != 3_579_545:
        result.warnings.append(f"YM2151[{instance}] source clock {source_clock} compensated to 3579545 target pitch; noise/LFO rates use the target clock")
    prefix = "X" if instance == 0 else "Xs"
    tracks = [Track("ym2151", instance, channel, f"{prefix}{channel + 1}", order + channel) for channel in range(8)]
    for track in tracks:
        track.metadata.update(volume_max=127, initial_volume=127, initial_pan=3, defer_initial_pan=True, operator_registers={reg: reg for reg in range(256)})
    state = _State()
    active: list[Note | None] = [None] * 8
    masks = [0] * 8
    grouped: list[list[ChipWrite]] = []
    for write in writes:
        if grouped and grouped[-1][0].sample == write.sample:
            grouped[-1].append(write)
        else:
            grouped.append([write])
    ordered = [write for group in grouped for write in sorted(group, key=lambda item: (item.reg == 0x08, item.sequence))]

    def close(channel: int, sample: int, sequence: int) -> None:
        note = active[channel]
        if note is not None:
            note.end, note.end_sequence = sample, sequence
            tracks[channel].notes.append(note)
            active[channel] = None

    for write in ordered:
        reg, value, sample, sequence = write.reg & 0xFF, write.val & 0xFF, write.sample, write.sequence
        channel = reg & 7
        if reg == 0x08:
            key_channel = value & 7
            mask = (value >> 3) & 15
            if mask != masks[key_channel]:
                close(key_channel, sample, sequence)
                masks[key_channel] = mask
                if mask:
                    patch = state.patch(key_channel)
                    canonical = _canonical(patch, mask)
                    voice = library.add("opm", canonical, _definition(canonical, "{id}"))
                    floor = _floor(patch, mask)
                    gain = vgm.main_gain * vgm.chip_gain("ym2151", instance)
                    gain_tl = max(0, round(-20 * math.log10(gain) / 0.75)) if gain > 0 else 127
                    tag = "opm" if mask == 15 else f"raw_mask:{(mask << 3) | key_channel}"
                    note = Note(sample, sample, opm_target_pitch(state.kc[key_channel], state.kf[key_channel], source_clock), voice, max(0, min(127, 127 - floor - gain_tl)), state.pan(key_channel), tag=tag, sequence=sequence)
                    active[key_channel] = note
            continue
        state.write(reg, value)
        if reg in (0x18, 0x19, 0x1B):
            tracks[0].raw_writes.append(RawWrite(sample, reg, value, sequence))
        elif reg == 0x0F:
            tracks[7].raw_writes.append(RawWrite(sample, reg, value, sequence))
            tracks[7].state_points.append(ControlPoint(sample, "P1" if value & 0x80 else "P0", sequence))
        elif 0x38 <= reg <= 0x3F:
            tracks[reg & 7].raw_writes.append(RawWrite(sample, reg, value, sequence))
        if active[channel] is None:
            continue
        note = active[channel]
        if 0x28 <= reg <= 0x37:
            note.pitch_points.append(ControlPoint(sample, opm_target_pitch(state.kc[channel], state.kf[channel], source_clock), sequence))
        elif reg == 0x20 + channel:
            note.pan_points.append(ControlPoint(sample, state.pan(channel), sequence))
        elif reg >= 0x40:
            note.operator_points.append(ControlPoint(sample, (reg, value), sequence))
    for channel in range(8):
        close(channel, vgm.duration_samples, 1 << 30)
    result.tracks = [track for track in tracks if track.notes or track.raw_writes or track.state_points]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    result.stats["notes"] = sum(len(track.notes) for track in tracks)
    result.stats["partial_masks"] = sum(mask not in (0, 15) for mask in masks)
    return result

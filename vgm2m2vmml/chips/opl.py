"""OPL/OPL2/OPL3 FM and native rhythm reconstruction."""

from __future__ import annotations

from dataclasses import dataclass, field
import copy
import math

from ..model import ChipWrite, ControlPoint, Note, Track, Voice
from ..pitch import opl_target_period
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

CHANNEL_SLOTS = ((0x00, 0x03), (0x01, 0x04), (0x02, 0x05), (0x08, 0x0B), (0x09, 0x0C), (0x0A, 0x0D), (0x10, 0x13), (0x11, 0x14), (0x12, 0x15))
SLOT_CHANNEL = {slot: channel for channel, slots in enumerate(CHANNEL_SLOTS) for slot in slots}
DRUMS = {0x10: ("BD", 6), 0x08: ("SD", 7), 0x04: ("TOM", 8), 0x02: ("CYM", 8), 0x01: ("HH", 7)}
TARGETS = {
    "ym3526": ("I", 3_579_545, False, False),
    "ym3812": ("J", 3_579_545, False, True),
    "y8950": ("B", 3_579_545, False, True),
    "ymf262": ("D", 14_318_180, True, True),
    "ymf278b": ("D", 14_318_180, True, True),
}


@dataclass(slots=True)
class _Operator:
    r20: int = 0
    r40: int = 0
    r60: int = 0
    r80: int = 0
    wave: int = 0

    def params(self, wave_select: bool) -> tuple[int, ...]:
        multiplier = self.r20 & 0x0F
        if multiplier in (11, 13):
            multiplier -= 1
        elif multiplier == 14:
            multiplier += 1
        return (
            (self.r60 >> 4) & 15, self.r60 & 15, (self.r80 >> 4) & 15, self.r80 & 15,
            (self.r40 >> 6) & 3, self.r40 & 0x3F, multiplier,
            int(bool(self.r20 & 0x80)), int(bool(self.r20 & 0x40)), int(bool(self.r20 & 0x20)),
            int(bool(self.r20 & 0x10)), self.wave & 7 if wave_select else 0,
        )


@dataclass
class _State:
    opl3: bool
    wave_select: bool
    regs: dict[int, int] = field(default_factory=dict)
    ops: dict[int, _Operator] = field(default_factory=dict)
    four_op_mask: int = 0
    rhythm: bool = False

    def write(self, reg: int, value: int) -> None:
        reg &= 0x1FF
        value &= 0xFF
        self.regs[reg] = value
        bank, low = reg >> 8, reg & 0xFF
        if not self.opl3:
            bank = 0
        if bank == 1 and low == 4:
            self.four_op_mask = value & 0x3F
            return
        if bank == 0 and low == 0xBD:
            self.rhythm = bool(value & 0x20)
            return
        slot = low & 0x1F
        page = low - slot
        if page not in (0x20, 0x40, 0x60, 0x80, 0xE0) or slot > 0x15:
            return
        op = self.ops.setdefault((bank << 8) | slot, _Operator())
        if page == 0x20:
            op.r20 = value
        elif page == 0x40:
            op.r40 = value
        elif page == 0x60:
            op.r60 = value
        elif page == 0x80:
            op.r80 = value
        else:
            op.wave = value

    def base(self, channel: int) -> int:
        return ((channel >= 9) << 8) | (channel % 9)

    def second(self, channel: int) -> bool:
        return channel % 9 in (3, 4, 5) and bool(self.four_op_mask & (1 << ((channel >= 9) * 3 + channel % 9 - 3)))

    def four(self, channel: int) -> bool:
        return channel % 9 in (0, 1, 2) and bool(self.four_op_mask & (1 << ((channel >= 9) * 3 + channel % 9)))

    def pitch(self, channel: int):
        base = self.base(channel)
        b0 = self.regs.get(base | 0xB0, 0)
        return (b0 >> 2) & 7, ((b0 & 3) << 8) | self.regs.get(base | 0xA0, 0)

    def pan(self, channel: int) -> int:
        if not self.opl3:
            return 3
        value = self.regs.get(self.base(channel) | 0xC0, 0)
        return (2 if value & 0x10 else 0) | (1 if value & 0x20 else 0)

    def patch(self, channel: int) -> tuple | None:
        if self.second(channel):
            return None
        if self.four(channel):
            other = channel + 3
            head, second = self.base(channel), self.base(other)
            hs, ss = CHANNEL_SLOTS[channel % 9], CHANNEL_SLOTS[other % 9]
            bank = head & 0x100
            ops = tuple(self.ops.get(bank | slot, _Operator()).params(self.wave_select) for slot in (*hs, *ss))
            tl_writes = tuple((bank | (0x40 | slot), self.ops.get(bank | slot, _Operator()).r40 & 0x3F) for slot in (*hs, *ss))
            return ("L4", (head | 0xC0) in self.regs and self.regs[head | 0xC0] & 1, (second | 0xC0) in self.regs and self.regs[second | 0xC0] & 1, (self.regs.get(head | 0xC0, 0) >> 1) & 7, ops, tl_writes)
        base = self.base(channel)
        slots = CHANNEL_SLOTS[channel % 9]
        bank = base & 0x100
        ops = tuple(self.ops.get(bank | slot, _Operator()).params(self.wave_select) for slot in slots)
        c0 = self.regs.get(base | 0xC0, 0)
        tl_writes = tuple((bank | (0x40 | slot), self.ops.get(bank | slot, _Operator()).r40) for slot in slots)
        return ("L", c0 & 1, None, (c0 >> 1) & 7, ops, tl_writes)


def _carriers(patch: tuple) -> tuple[int, ...]:
    kind = patch[0]
    if kind == "L":
        return (1,) if patch[1] == 0 else (0, 1)
    algorithm = (patch[1] << 1) | patch[2]
    return {0: (3,), 1: (0, 3), 2: (1, 3), 3: (0, 2, 3)}[algorithm]


def _canonical(patch: tuple) -> tuple:
    kind, cnt1, cnt2, feedback, operators, _tl_writes = patch
    carriers = set(_carriers(patch))
    normalized = [operator[:5] + (0 if index in carriers else operator[5],) + operator[6:] for index, operator in enumerate(operators)]
    return kind, cnt1, cnt2, feedback, tuple(normalized)


def _apply_burst(state: _State, writes: list[ChipWrite], start: int, channel: int) -> _State:
    snapshot = copy.deepcopy(state)
    initial_sample = writes[start].sample
    channels = {channel, channel + 3} if state.four(channel) else {channel}
    for write in writes[start + 1:]:
        if write.sample - initial_sample > 64 or _is_key(write):
            if write.sample - initial_sample > 64:
                break
            continue
        reg = write.reg & 0x1FF
        owner = (reg >> 8) * 9 + (reg & 0x0F)
        if owner in channels or reg & 0x1F in CHANNEL_SLOTS[channel % 9] or state.four(channel) and reg & 0x1F in CHANNEL_SLOTS[(channel + 3) % 9]:
            snapshot.write(reg, write.val)
    return snapshot


def _definition(patch: tuple, voice_id: object) -> str:
    kind, cnt1, cnt2, feedback, operators = patch
    lines = [f"'@ {kind} {voice_id}", "   AR  DR  SL  RR  KSL TL  MT  AM  VIB EGT KSR WS"]
    lines.extend("'@ " + " ".join(f"{value:03d}" for value in operator) for operator in operators)
    if kind == "L4":
        lines.extend(("   CN1 CN2 FB", f"'@ {cnt1:03d} {cnt2:03d} {feedback:03d}"))
    else:
        lines.extend(("   CNT FB", f"'@ {cnt1:03d} {feedback:03d}"))
    return "\n".join(lines)


def _is_key(write: ChipWrite) -> bool:
    reg = write.reg & 0xFF
    return 0xB0 <= reg <= 0xB8 and bool(write.val & 0x20) or reg == 0xBD


def _wave_keyons(writes: list[ChipWrite]) -> int:
    keys = [False] * 24
    count = 0
    for write in writes:
        if write.reg >> 8 != 2:
            continue
        reg = write.reg & 0xFF
        if not 0x08 <= reg <= 0xF7 or (reg - 8) // 24 != 4:
            continue
        slot = (reg - 8) % 24
        key = bool(write.val & 0x80)
        if key and not keys[slot]:
            count += 1
        keys[slot] = key
    return count


def extract_opl(vgm: VgmFile, library: VoiceLibrary, kind: str, instance: int, order: int) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, kind, instance)
    if not writes:
        return result
    prefix, target_clock, opl3, wave_select = TARGETS[kind]
    source_clock = vgm.clock(kind, instance)
    if source_clock != target_clock or kind == "ymf278b":
        result.warnings.append(f"{kind}[{instance}] source clock {source_clock} compensated to {target_clock} target pitch")
    if kind == "ymf278b":
        count = _wave_keyons(writes)
        if count:
            result.warnings.append(f"YMF278B wave channels unsupported: {count} key-ons skipped; only OPL3 FM converted to YMF262")
        writes = [write for write in writes if write.reg >> 8 != 2]
    state = _State(opl3, wave_select)
    channels = 18 if opl3 else 9
    secondary = "s" if instance else ""
    tracks = [Track(kind, instance, channel, f"{prefix}{secondary}{channel + 1:02d}", order + channel) for channel in range(channels)]
    rhythm_base = channels
    rhythm_tracks = {
        bit: Track(kind, instance, rhythm_base + index, f"{prefix}{secondary}{rhythm_base + index + 1:02d}", order + rhythm_base + index)
        for index, bit in enumerate((0x10, 0x08, 0x04, 0x02, 0x01))
    }
    for track in [*tracks, *rhythm_tracks.values()]:
        track.metadata.update(volume_max=63, initial_volume=63, initial_pan=3, pan_supported=False, raw_ports=opl3, operator_registers={reg: reg for reg in range(512)})
    active: list[Note | None] = [None] * channels
    drums: dict[int, Note | None] = {bit: None for bit in DRUMS}
    grouped: list[list[ChipWrite]] = []
    for write in writes:
        if grouped and grouped[-1][0].sample == write.sample:
            grouped[-1].append(write)
        else:
            grouped.append([write])
    ordered = [write for group in grouped for write in sorted(group, key=lambda item: (_is_key(item), item.sequence))]

    def close(channel: int, sample: int, sequence: int) -> None:
        note = active[channel]
        if note is not None:
            note.end, note.end_sequence = sample, sequence
            tracks[channel].notes.append(note)
            active[channel] = None

    def close_drum(bit: int, sample: int, sequence: int) -> None:
        note = drums[bit]
        if note is not None:
            note.end, note.end_sequence = sample, sequence
            rhythm_tracks[bit].notes.append(note)
            drums[bit] = None

    def open_note(channel: int, sample: int, sequence: int, rhythm: bool = False, bit: int = 0, snapshot: _State | None = None) -> None:
        source = snapshot or state
        patch = source.patch(channel)
        if patch is None:
            return
        identity = patch[:5] if rhythm else _canonical(patch)
        voice = library.add("opl", identity, _definition(identity, "{id}"))
        pitch = opl_target_period(*source.pitch(channel), source_clock, opl3=opl3, opl4=kind == "ymf278b")
        tag = "rhythm" if rhythm else "fm4" if patch[0] == "L4" else "fm"
        level_gain = vgm.main_gain * vgm.chip_gain(kind, instance)
        gain_tl = max(0, round(-20 * math.log10(level_gain) / 0.75)) if level_gain > 0 else 63
        note = Note(sample, sample, pitch, voice, 63, source.pan(channel), tag=tag, sequence=sequence)
        carriers = set(_carriers(patch))
        for index, (reg, level) in enumerate(patch[5]):
            if index in carriers:
                adjusted = (level & 0xC0) | max(0, min(63, (level & 0x3F) + gain_tl))
                if adjusted & 0x3F:
                    note.operator_points.append(ControlPoint(sample, (reg, adjusted), sequence))
        if opl3:
            head = source.base(channel)
            note.operator_points.append(ControlPoint(sample, (head | 0xC0, source.regs.get(head | 0xC0, 0)), sequence))
            if source.four(channel):
                second = source.base(channel + 3)
                note.operator_points.append(ControlPoint(sample, (second | 0xC0, source.regs.get(second | 0xC0, 0)), sequence))
        if rhythm:
            drums[bit] = note
        else:
            active[channel] = note

    def retarget(note: Note | None, channel: int, sample: int, sequence: int) -> None:
        if note is None:
            return
        pitch = opl_target_period(*state.pitch(channel), source_clock, opl3=opl3, opl4=kind == "ymf278b")
        if sample <= note.start:
            note.pitch = pitch
            note.pitch_points[:] = [point for point in note.pitch_points if point.sample > note.start]
        else:
            note.pitch_points.append(ControlPoint(sample, pitch, sequence))

    for write_index, write in enumerate(ordered):
        reg, value, sample, sequence = write.reg & 0x1FF, write.val & 0xFF, write.sample, write.sequence
        bank, low = reg >> 8, reg & 0xFF
        old = state.regs.get(reg, 0)
        if low == 0xBD and bank == 0:
            state.write(reg, value)
            if state.rhythm:
                for channel in (6, 7, 8):
                    close(channel, sample, sequence)
            else:
                for bit in DRUMS:
                    close_drum(bit, sample, sequence)
            for bit in DRUMS:
                if not value & bit:
                    close_drum(bit, sample, sequence)
                elif not old & bit and state.rhythm:
                    close_drum(bit, sample, sequence)
                    open_note(DRUMS[bit][1], sample, sequence, True, bit)
            continue
        if 0xB0 <= low <= 0xB8:
            channel = bank * 9 + low - 0xB0
            state.write(reg, value)
            if state.second(channel):
                continue
            on = bool(value & 0x20)
            was_on = bool(old & 0x20)
            if on and not was_on and not (state.rhythm and bank == 0 and channel >= 6):
                close(channel, sample, sequence)
                open_note(channel, sample, sequence, snapshot=_apply_burst(state, ordered, write_index, channel))
            elif not on and was_on:
                close(channel, sample, sequence)
            else:
                retarget(active[channel] if channel < channels else None, channel, sample, sequence)
                for bit, drum_channel in DRUMS.items():
                    retarget(drums[bit], drum_channel[1], sample, sequence)
            continue
        state.write(reg, value)
        if 0xA0 <= low <= 0xA8:
            channel = bank * 9 + low - 0xA0
            retarget(active[channel] if channel < channels else None, channel, sample, sequence)
            for bit, drum_channel in DRUMS.items():
                retarget(drums[bit], drum_channel[1], sample, sequence)
        elif 0xC0 <= low <= 0xC8 or low & 0x1F <= 0x15 and low - (low & 0x1F) in (0x20, 0x40, 0x60, 0x80, 0xE0):
            channel = bank * 9 + low - 0xC0 if 0xC0 <= low <= 0xC8 else SLOT_CHANNEL.get(low & 0x1F, -1) + bank * 9
            if 0 <= channel < channels:
                notes = [active[channel]] if active[channel] is not None else []
                notes.extend(drums[bit] for bit, drum_channel in DRUMS.items() if drums[bit] is not None and drum_channel[1] == channel)
                for note in notes:
                    note.operator_points.append(ControlPoint(sample, (reg, value), sequence))
                    if 0xC0 <= low <= 0xC8:
                        note.pan_points.append(ControlPoint(sample, state.pan(channel), sequence))
    for channel in range(channels):
        close(channel, vgm.duration_samples, 1 << 30)
    for bit in DRUMS:
        close_drum(bit, vgm.duration_samples, 1 << 30)
    result.tracks = [track for track in [*tracks, *rhythm_tracks.values()] if track.notes]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    result.stats["notes"] = sum(len(track.notes) for track in result.tracks)
    return result

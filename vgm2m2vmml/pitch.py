"""Source-frequency decoders and concrete mml2vgm target pitch maps."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math

NOTE_NAMES = ("c", "c+", "d", "d+", "e", "f", "f+", "g", "g+", "a", "a+", "b")
KC_SEMI = (1, 2, 3, 4, 4, 5, 6, 7, 7, 8, 9, 10, 10, 11, 12, 12)


def freq_to_midi(frequency: float) -> float:
    return 69.0 + 12.0 * math.log2(frequency / 440.0) if frequency > 0 else 0.0


def sn_freq(divider: int, clock: int) -> float:
    return clock / (32.0 * max(1, min(0x3FF, divider)))


def ay_freq(divider: int, clock: int) -> float:
    return clock / (16.0 * max(1, min(0xFFF, divider)))


def scc_freq(period: int, clock: int) -> float:
    return clock / (16.0 * (max(0, min(0xFFF, period)) + 1))


def opn_freq(block: int, fnum: int, clock: int, divisor: float = 144.0) -> float:
    return max(1, fnum) * clock / (divisor * 2.0 ** (21 - max(0, min(7, block))))


def opl_freq(block: int, fnum: int, clock: int, opl3: bool = False) -> float:
    divisor = 288.0 if opl3 else 72.0
    return max(1, fnum) * clock / (divisor * 2.0 ** (20 - max(0, min(7, block))))


def opm_midi_units(kc: int, kf: int, clock: int = 3_579_545) -> int:
    units = (12 * (((kc >> 4) & 7) + 1) + KC_SEMI[kc & 0x0F]) * 64 + ((kf >> 2) & 0x3F)
    if clock and clock != 3_579_545:
        units += round(768.0 * math.log2(clock / 3_579_545))
    return units


@dataclass(frozen=True, slots=True)
class TargetPitch:
    """One native note and raw target-register pitch shift."""

    octave: int
    note: int
    shift: int = 0
    register_value: int | None = None
    frequency_error: float = 0.0

    def token(self) -> str:
        suffix = f"\\{self.shift}\\" if self.shift else ""
        return f"{NOTE_NAMES[self.note % 12]}{suffix}"


# Current Corex64 FNUM_SN76489.txt, FNUM_00 rows in source order.
SN_FNUM_TABLE = (
    0x6AE, 0x64E, 0x5F4, 0x59F, 0x54D, 0x501, 0x4B9, 0x476, 0x435, 0x3F9, 0x3C0, 0x38A,
    0x357, 0x327, 0x2FA, 0x2CF, 0x2A7, 0x281, 0x25D, 0x23B, 0x21B, 0x1FC, 0x1E0, 0x1C5,
    0x1AC, 0x193, 0x17D, 0x167, 0x154, 0x140, 0x12E, 0x11D, 0x10E, 0x0FF, 0x0F0, 0x0E3,
    0x0D6, 0x0CA, 0x0BE, 0x0B4, 0x0A9, 0x0A0, 0x097, 0x08F, 0x086, 0x07F, 0x078, 0x071,
    0x06B, 0x065, 0x05F, 0x05A, 0x055, 0x050, 0x04C, 0x048, 0x044, 0x040, 0x03C, 0x039,
    0x036, 0x032, 0x030, 0x02D, 0x02A, 0x028, 0x026, 0x024, 0x022, 0x020, 0x01E, 0x01D,
    0x01B, 0x019, 0x018, 0x016, 0x015, 0x014, 0x013, 0x012, 0x011, 0x010, 0x00F, 0x00E,
    0x00D, 0x00D, 0x00C, 0x00B, 0x00B, 0x00A, 0x009, 0x008, 0x007, 0x006, 0x005, 0x004,
)
SN_TARGET_CLOCK = 3_579_545
OPL_FNUM_TABLE = (0x158, 0x16A, 0x180, 0x198, 0x1B0, 0x1CA, 0x1E4, 0x202, 0x220, 0x240, 0x262, 0x286, 0x2B0)
OPLL_FNUM_TABLE = (0x0AC, 0x0B5, 0x0C0, 0x0CC, 0x0D8, 0x0E5, 0x0F2, 0x101, 0x110, 0x120, 0x131, 0x143)
OPN_FM_TABLE_A = (0x26A, 0x28F, 0x2B6, 0x2DF, 0x30B, 0x339, 0x36A, 0x39E, 0x3D5, 0x410, 0x44E, 0x48F)
OPN_FM_TABLE_C = (0x283, 0x2A8, 0x2D2, 0x2FD, 0x32A, 0x35B, 0x38E, 0x3C4, 0x3FE, 0x43B, 0x47B, 0x4BF)
OPN_TARGET_CLOCKS = {"ym2203": 3_993_600, "ym2608": 7_987_200, "ym2612": 7_670_454}
AY_TARGET_CLOCK = 1_789_750
SCC_TARGET_CLOCK = 1_789_772
SEGA_TARGET_CLOCK = 4_026_987
AY_PERIODS = (
    0x0D5D, 0x0C9C, 0x0BE7, 0x0B3C, 0x0A9B, 0x0A02, 0x0973, 0x08EB, 0x086B, 0x07F2, 0x0780, 0x0714,
    0x06AF, 0x064E, 0x05F4, 0x059E, 0x054E, 0x0501, 0x04BA, 0x0476, 0x0436, 0x03F9, 0x03C0, 0x038A,
    0x0357, 0x0327, 0x02FA, 0x02CF, 0x02A7, 0x0281, 0x025D, 0x023B, 0x021B, 0x01FD, 0x01E0, 0x01C5,
    0x01AC, 0x0194, 0x017D, 0x0168, 0x0153, 0x0140, 0x012E, 0x011D, 0x010D, 0x00FE, 0x00F0, 0x00E3,
    0x00D6, 0x00CA, 0x00BE, 0x00B4, 0x00AA, 0x00A0, 0x0097, 0x008F, 0x0087, 0x007F, 0x0078, 0x0071,
    0x006B, 0x0065, 0x005F, 0x005A, 0x0055, 0x0050, 0x004C, 0x0047, 0x0043, 0x0040, 0x003C, 0x0039,
    0x0035, 0x0032, 0x0030, 0x002D, 0x002A, 0x0028, 0x0026, 0x0024, 0x0022, 0x0020, 0x001E, 0x001C,
    0x001B, 0x0019, 0x0018, 0x0016, 0x0015, 0x0014, 0x0013, 0x0012, 0x0011, 0x0010, 0x000F, 0x000E,
)
SCC_PERIODS = (
    0x0D5C, 0x0C9C, 0x0BE7, 0x0B3C, 0x0A9A, 0x0A02, 0x0972, 0x08EA, 0x086A, 0x07F1, 0x077F, 0x0713,
    0x06AE, 0x064E, 0x05F3, 0x059E, 0x054D, 0x0501, 0x04B9, 0x0475, 0x0435, 0x03F8, 0x03BF, 0x0389,
    0x0357, 0x0327, 0x02F9, 0x02CF, 0x02A6, 0x0280, 0x025C, 0x023A, 0x021A, 0x01FC, 0x01DF, 0x01C4,
    0x01AB, 0x0193, 0x017C, 0x0167, 0x0153, 0x0140, 0x012E, 0x011D, 0x010D, 0x00FE, 0x00EF, 0x00E2,
    0x00D5, 0x00C9, 0x00BE, 0x00B3, 0x00A9, 0x00A0, 0x0097, 0x008E, 0x0086, 0x007F, 0x0077, 0x0071,
    0x006A, 0x0064, 0x005F, 0x0059, 0x0054, 0x0050, 0x004B, 0x0047, 0x0043, 0x003F, 0x003B, 0x0038,
    0x0035, 0x0032, 0x002F, 0x002C, 0x002A, 0x0028, 0x0025, 0x0023, 0x0021, 0x001F, 0x001D, 0x001C,
    0x001A, 0x0019, 0x0017, 0x0016, 0x0015, 0x0014, 0x0012, 0x0011, 0x0010, 0x000F, 0x000E, 0x000E,
)
OPN_SSG_PERIODS = (
    0xEE8, 0xE12, 0xD48, 0xC89, 0xBD5, 0xB2B, 0xA8A, 0x9F3, 0x964, 0x8DD, 0x85E, 0x7E6,
    0x774, 0x709, 0x6A4, 0x645, 0x5EA, 0x595, 0x545, 0x4FA, 0x4B2, 0x46F, 0x42F, 0x3F3,
    0x3BA, 0x384, 0x352, 0x322, 0x2F5, 0x2CB, 0x2A3, 0x27D, 0x259, 0x237, 0x217, 0x1F9,
    0x1DD, 0x1C2, 0x1A9, 0x191, 0x17B, 0x165, 0x151, 0x13E, 0x12D, 0x11C, 0x10C, 0x0FD,
    0x0EF, 0x0E1, 0x0D4, 0x0C9, 0x0BD, 0x0B3, 0x0A9, 0x09F, 0x096, 0x08E, 0x086, 0x07E,
    0x077, 0x071, 0x06A, 0x064, 0x05F, 0x059, 0x054, 0x050, 0x04B, 0x047, 0x043, 0x03F,
    0x03C, 0x038, 0x035, 0x032, 0x02F, 0x02D, 0x02A, 0x028, 0x026, 0x023, 0x021, 0x020,
    0x01E, 0x01C, 0x01B, 0x019, 0x018, 0x016, 0x015, 0x014, 0x013, 0x012, 0x011, 0x010,
)


POKEY_TARGET_CLOCK = 1_789_772
POKEY_FNUM_TABLE = (
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    0xF3, 0xE4, 0xD8, 0xCC, 0xC1, 0xB5, 0xAC, 0xA2, 0x098, 0x090, 0x088, 0x080,
    0x079, 0x072, 0x06C, 0x066, 0x060, 0x05A, 0x055, 0x050, 0x04C, 0x047, 0x044, 0x040,
    0x03C, 0x039, 0x035, 0x032, 0x02F, 0x02D, 0x02A, 0x028, 0x025, 0x023, 0x021, 0x01F,
    0x01E, 0x01C, 0x01A, 0x019, 0x017, 0x016, 0x014, 0x013, 0x012, 0x011, 0x010, 0x00F,
    0x00F, 0x00E, 0x00D, 0x00C, 0x00C, 0x00B, 0x00A, 0x00A, 0x009, 0x008, 0x008, 0x008,
    0x007, 0x007, 0x006, 0x006, 0x005, 0x005, 0x005, 0x004, 0x004, 0x004, 0x004,
)


def pokey_target_period(period: int, source_clock: int) -> TargetPitch:
    wanted = max(0.0, (period + 1.0) * (source_clock or POKEY_TARGET_CLOCK) / POKEY_TARGET_CLOCK - 1.0)
    index = min(range(len(POKEY_FNUM_TABLE)), key=lambda item: abs(POKEY_FNUM_TABLE[item] - wanted))
    return TargetPitch(index // 12 + 1, index % 12, 0, POKEY_FNUM_TABLE[index])


def opm_target_pitch(kc: int, kf: int, source_clock: int) -> TargetPitch:
    units = max(768, min(9 * 768 - 1, opm_midi_units(kc, kf, source_clock)))
    return TargetPitch(units // 768, (units % 768) // 64, units % 64, max(0, units - 832))


def _opl_compiled_pitch(octave: int, note: int, detune: int) -> tuple[int, int]:
    """Reproduce mml2vgm's OPL GetFmFNum + SetFmFNum normalization."""
    octave = max(1, min(8, octave))
    detune = max(-0x3FF, min(0x3FF, detune))
    value = OPL_FNUM_TABLE[note] + detune
    base = OPL_FNUM_TABLE[0]
    while value < base:
        if octave == 1:
            break
        octave -= 1
        value += base
    while value >= base * 2:
        if octave == 8:
            break
        octave += 1
        value -= base * 2
    return octave - 1, max(0, min(0x3FF, value))


@lru_cache(maxsize=4096)
def opl_target_period(block: int, fnum: int, source_clock: int, *, opl3: bool, opl4: bool = False) -> TargetPitch:
    target_clock = 14_318_180 if opl3 else 3_579_545
    source_divisor = 684 if opl4 else 288 if opl3 else 72
    target_divisor = 288 if opl3 else 72
    source_frequency = fnum * source_clock / (source_divisor * 2.0 ** (20 - block))
    best: tuple[float, int, int, int, int, int] | None = None
    for octave in range(1, 9):
        target_block = octave - 1
        ideal = source_frequency * target_divisor * 2.0 ** (20 - target_block) / target_clock
        for note, base in enumerate(OPL_FNUM_TABLE[:12]):
            shift = max(-0x3FF, min(0x3FF, round(ideal - base)))
            final_block, value = _opl_compiled_pitch(octave, note, shift)
            actual = value * target_clock / (target_divisor * 2.0 ** (20 - final_block))
            candidate = (abs(actual - source_frequency), abs(shift), octave, note, shift, (final_block << 10) | value)
            if best is None or candidate < best:
                best = candidate
    assert best is not None
    error, _shift_abs, octave, note, shift, register = best
    return TargetPitch(octave, note, shift, register, error)


def opll_freq(block: int, fnum: int, clock: int) -> float:
    block = max(0, min(7, int(block)))
    fnum = max(1, min(0x1FF, int(fnum)))
    return fnum * clock / (72.0 * 2.0 ** (19 - block))


def _opll_compiled_pitch(octave: int, note: int, detune: int) -> tuple[int, int]:
    """Reproduce YM2413.GetFmFNum followed by SetFmFNum normalization."""
    octave = max(1, min(8, octave))
    detune = max(-0x1FF, min(0x1FF, detune))
    value = OPLL_FNUM_TABLE[note] + detune
    base = OPLL_FNUM_TABLE[0]
    while value < base:
        if octave == 1:
            break
        octave -= 1
        value += base
    while value >= base * 2:
        if octave == 8:
            break
        octave += 1
        value = value - base * 2 + base
    return octave - 1, max(0, min(0x1FF, value))


@lru_cache(maxsize=4096)
def opll_target_pitch(block: int, fnum: int, source_clock: int) -> TargetPitch:
    target_clock = 3_579_545
    source_frequency = opll_freq(block, fnum, source_clock)
    best: tuple[float, int, int, int, int, int] | None = None
    for octave in range(1, 9):
        target_block = octave - 1
        ideal = source_frequency * 72.0 * 2.0 ** (19 - target_block) / target_clock
        for note, base in enumerate(OPLL_FNUM_TABLE):
            shift = max(-0x1FF, min(0x1FF, round(ideal - base)))
            final_block, value = _opll_compiled_pitch(octave, note, shift)
            actual = value * target_clock / (72.0 * 2.0 ** (19 - final_block))
            candidate = (abs(actual - source_frequency), abs(shift), octave, note, shift, (final_block << 9) | value)
            if best is None or candidate < best:
                best = candidate
    assert best is not None
    error, _shift_abs, octave, note, shift, register = best
    return TargetPitch(octave, note, shift, register, error)


@lru_cache(maxsize=8192)
def opn_target_pitch(block: int, fnum: int, source_clock: int, kind: str) -> TargetPitch:
    target_clock = OPN_TARGET_CLOCKS[kind]
    table = OPN_FM_TABLE_C if kind == "ym2612" else OPN_FM_TABLE_A
    source_frequency = opn_freq(block, fnum, source_clock, 144.0)
    best: tuple[float, int, int, int, int, int] | None = None
    for octave in range(1, 9):
        block = octave - 1
        ideal = source_frequency * 144.0 * 2.0 ** (21 - block) / target_clock
        for note, base in enumerate(table):
            shift = round(ideal - base)
            final_block, final_fnum = block, base + shift
            while final_fnum < table[0] and final_block > 0:
                final_block -= 1
                final_fnum += table[0]
            while final_fnum >= table[0] * 2 and final_block < 7:
                final_block += 1
                final_fnum -= table[0]
            final_fnum = max(0, min(0x7FF, final_fnum))
            actual = final_fnum * target_clock / (144.0 * 2.0 ** (21 - final_block))
            candidate = (abs(actual - source_frequency), abs(shift), octave, note, shift, (final_block << 12) | final_fnum)
            if best is None or candidate < best:
                best = candidate
    assert best is not None
    error, _shift_abs, octave, note, shift, register = best
    return TargetPitch(octave, note, shift, register, (register & 0xFFF) * target_clock / (144.0 * 2.0 ** (21 - (register >> 12))) - source_frequency)


def _period_target(period: int, source_clock: int, target_clock: int, periods: tuple[int, ...]) -> TargetPitch:
    source_frequency = source_clock / (16.0 * max(1, period))
    ideal_period = target_clock / (16.0 * source_frequency)
    index = min(range(len(periods)), key=lambda i: (abs(periods[i] - ideal_period), i))
    target_period = periods[index]
    return TargetPitch(
        index // 12 + 1, index % 12, 0, target_period,
        target_clock / (16.0 * target_period) - source_frequency,
    )


@lru_cache(maxsize=8192)
def sega_target_pitch(freq: int, source_clock: int) -> TargetPitch:
    source_rate = source_clock * (freq & 0xFF) / 32768.0
    target_register = source_rate * 32768.0 / SEGA_TARGET_CLOCK
    table = (1.0, 1.05947557526183, 1.122467701246082, 1.189205718217262, 1.259918966439875, 1.334836786178427, 1.414226741074841, 1.498318171393624, 1.587416864154117, 1.681828606375659, 1.781820961700176, 1.887776163901842)
    best: tuple[float, int, int, int, int] | None = None
    for octave in range(1, 9):
        for note, multiplier in enumerate(table):
            base = int(64 * multiplier * 2.0 ** ((octave - 1) - 3)) + 1
            shift = round(target_register - base)
            value = max(0, min(0xFF, base + shift))
            actual = SEGA_TARGET_CLOCK * value / 32768.0
            candidate = (abs(actual - source_rate), abs(shift), octave, note, value)
            if best is None or candidate < best:
                best = candidate
    assert best is not None
    error, _shift_abs, octave, note, value = best
    shift = value - (int(64 * table[note] * 2.0 ** ((octave - 1) - 3)) + 1)
    return TargetPitch(octave, note, shift, value, SEGA_TARGET_CLOCK * value / 32768.0 - source_rate)


@lru_cache(maxsize=8192)
def ay_target_pitch(period: int, source_clock: int) -> TargetPitch:
    return _period_target(period, source_clock, AY_TARGET_CLOCK, AY_PERIODS)


@lru_cache(maxsize=8192)
def scc_target_pitch(period: int, source_clock: int) -> TargetPitch:
    return _period_target(period + 1, source_clock, SCC_TARGET_CLOCK, SCC_PERIODS)


@lru_cache(maxsize=8192)
def ssg_target_pitch(period: int, source_clock: int, target_clock: int) -> TargetPitch:
    source_frequency = source_clock / (64.0 * max(1, period))
    ideal_period = target_clock / (64.0 * source_frequency)
    index = min(range(len(OPN_SSG_PERIODS)), key=lambda i: (abs(OPN_SSG_PERIODS[i] - ideal_period), i))
    target_period = OPN_SSG_PERIODS[index]
    octave, note = index // 12 + 1, index % 12
    return TargetPitch(octave, note, 0, target_period, target_clock / (64.0 * target_period) - source_frequency)


@lru_cache(maxsize=4096)
def sn_target_period(source_period: int, source_clock: int, target_clock: int = SN_TARGET_CLOCK) -> TargetPitch:
    """Compensate source clock, then exactly realize the nearest target period."""
    if source_clock <= 0 or target_clock <= 0:
        raise ValueError("SN76489 clocks must be positive")
    source_period = max(1, min(0x3FF, source_period))
    ideal = source_period * target_clock / source_clock
    period = max(1, min(0x3FF, round(ideal)))
    index = min(range(len(SN_FNUM_TABLE)), key=lambda i: (abs(SN_FNUM_TABLE[i] - period), abs(period - SN_FNUM_TABLE[i]), -i))
    base = SN_FNUM_TABLE[index]
    actual = target_clock / (32.0 * period)
    source = source_clock / (32.0 * source_period)
    return TargetPitch(index // 12 + 1, index % 12, period - base, period, actual - source)


@lru_cache(maxsize=4096)
def sn_target_frequency(frequency: float, target_clock: int = SN_TARGET_CLOCK) -> TargetPitch:
    if frequency <= 0:
        raise ValueError("frequency must be positive")
    period = max(1, min(0x3FF, round(target_clock / (32.0 * frequency))))
    index = min(range(len(SN_FNUM_TABLE)), key=lambda i: abs(SN_FNUM_TABLE[i] - period))
    base = SN_FNUM_TABLE[index]
    return TargetPitch(index // 12 + 1, index % 12, period - base, period, target_clock / (32.0 * period) - frequency)

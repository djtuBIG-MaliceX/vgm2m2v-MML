"""Bounded VGM/VGZ 1.00+ command, memory, timing, and stream reader."""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import math
from pathlib import Path
from typing import Any

from .model import ChipWrite, DacPlay, PcmRamWrite, RomSlice

VGM_RATE = 44100


@dataclass(frozen=True, slots=True)
class CommandInfo:
    length: int
    kind: str


def _build_command_info() -> tuple[CommandInfo, ...]:
    entries = [CommandInfo(0, "invalid") for _ in range(256)]
    entries[0] = CommandInfo(1, "reserved")
    for command in range(0x30, 0x40):
        entries[command] = CommandInfo(2, "reserved" if 0x32 <= command <= 0x3E else "write")
    for command in range(0x40, 0x60):
        entries[command] = CommandInfo(2 if command in (0x4F, 0x50) else 3, "reserved" if 0x45 <= command <= 0x4E else "write")
    entries[0x61] = CommandInfo(3, "wait")
    entries[0x62] = entries[0x63] = CommandInfo(1, "wait")
    entries[0x66] = CommandInfo(0, "end")
    entries[0x67] = CommandInfo(0, "data")
    entries[0x68] = CommandInfo(12, "ram_copy")
    for command in range(0x70, 0x90):
        entries[command] = CommandInfo(1, "wait")
    for command, length in ((0x90, 5), (0x91, 5), (0x92, 6), (0x93, 11), (0x94, 2), (0x95, 5)):
        entries[command] = CommandInfo(length, "stream")
    for command in range(0xA0, 0xC0):
        entries[command] = CommandInfo(3, "write")
    for command in range(0xC0, 0xE0):
        entries[command] = CommandInfo(4, "reserved" if 0xCA <= command <= 0xCF or 0xD7 <= command <= 0xDF else "write")
    for command in range(0xE0, 0x100):
        entries[command] = CommandInfo(5, "reserved" if command >= 0xE2 else "write")
    return tuple(entries)


_CMD_INFO = _build_command_info()

# libvgm device IDs, main-header clock offsets, and default 8.8 volumes.
_CHIP_ROWS = (
    ("sn76489", 0x0C, 0x100, 0x80), ("ym2413", 0x10, 0x100, 0x200),
    ("ym2612", 0x2C, 0x110, 0x100), ("ym2151", 0x30, 0x110, 0x100),
    ("segapcm", 0x38, 0x151, 0x180), ("rf5c68", 0x40, 0x151, 0xB0),
    ("ym2203", 0x44, 0x140, 0x80), ("ym2608", 0x48, 0x151, 0x80),
    ("ym2610", 0x4C, 0x151, 0x80), ("ym3812", 0x50, 0x151, 0x100),
    ("ym3526", 0x54, 0x151, 0x100), ("y8950", 0x58, 0x151, 0x100),
    ("ymf262", 0x5C, 0x151, 0x100), ("ymf278b", 0x60, 0x151, 0x100),
    ("ymf271", 0x64, 0x151, 0x100), ("ymz280b", 0x68, 0x151, 0x98),
    ("rf5c164", 0x6C, 0x151, 0x80), ("pwm", 0x70, 0x151, 0xE0),
    ("ay8910", 0x74, 0x151, 0x100), ("dmg", 0x80, 0x161, 0xC0),
    ("nes", 0x84, 0x151, 0x100), ("multipcm", 0x88, 0x161, 0x40),
    ("upd7759", 0x8C, 0x161, 0x11E), ("okim6258", 0x90, 0x161, 0x1C0),
    ("okim6295", 0x98, 0x161, 0x100), ("k051649", 0x9C, 0x161, 0xA0),
    ("k054539", 0xA0, 0x151, 0x100), ("huc6280", 0xA4, 0x161, 0x100),
    ("c140", 0xA8, 0x151, 0x100), ("k053260", 0xAC, 0x161, 0x100),
    ("pokey", 0xB0, 0x150, 0x100), ("qsound", 0xB4, 0x151, 0x100),
    ("scsp", 0xB8, 0x161, 0x20), ("wonderswan", 0xC0, 0x171, 0x100),
    ("vsu", 0xC4, 0x171, 0x100), ("saa1099", 0xC8, 0x171, 0x100),
    ("es5503", 0xCC, 0x171, 0x40), ("es5506", 0xD0, 0x171, 0x20),
    ("x1_010", 0xD8, 0x171, 0x100), ("c352", 0xDC, 0x171, 0x40),
    ("ga20", 0xE0, 0x171, 0x280), ("mikey", 0xE4, 0x172, 0x100),
    ("k007232", 0xE8, 0x171, 0x100), ("k005289", 0xEC, 0x171, 0x100),
    ("msm5205", 0xF0, 0x172, 0x200), ("msm5232", 0xF4, 0x172, 0x40),
    ("bsmt2000", 0xF8, 0x172, 0x100), ("ics2115", 0xFC, 0x172, 0x200),
)
CHIP_IDS = {name: chip_id for chip_id, (name, _offset, _version, _volume) in enumerate(_CHIP_ROWS)}
HEADER_SPECS = {name: (offset, version) for name, offset, version, _volume in _CHIP_ROWS}
DEFAULT_VOLUMES = {name: volume for name, _offset, _version, volume in _CHIP_ROWS}
DEFAULT_CLOCKS = {
    "sn76489": 3_579_545, "ym2413": 3_579_545, "ym2612": 7_670_453,
    "ym2151": 3_579_545, "segapcm": 4_000_000, "rf5c68": 8_000_000,
    "ym2203": 3_579_545, "ym2608": 7_987_200, "ym2610": 8_000_000,
    "ym3812": 3_579_545, "ym3526": 3_579_545, "y8950": 3_579_545,
    "ymf262": 14_318_180, "ymf278b": 33_868_800, "rf5c164": 12_500_000,
    "ay8910": 1_789_772, "k051649": 1_789_772,
}
BASELINE_CHIPS = {
    "sn76489", "ym3526", "ym3812", "ymf262", "y8950", "ymf278b", "ym2151",
    "ym2203", "ym2203_ssg", "ym2608", "ym2608_ssg", "ym2612", "ay8910",
    "ay8910_stereo", "k051649", "segapcm", "nes", "dmg", "huc6280",
    "c140", "c352", "rf5c164", "ym2413", "pokey", "k053260", "k054539", "qsound", "ym2610",
    "okim6258", "okim6295",
}

_ROM_TYPES = {
    0x00: "segapcm", 0x01: "ym2608_deltat", 0x02: "ym2610_adpcm",
    0x03: "ym2610_deltat", 0x04: "ymf278b_rom", 0x05: "ymf271",
    0x06: "ymz280b", 0x07: "ymf278b_ram", 0x08: "y8950_deltat",
    0x09: "multipcm", 0x0A: "upd7759", 0x0B: "okim6295",
    0x0C: "k054539", 0x0D: "c140", 0x0E: "k053260", 0x0F: "qsound",
    0x10: "es5506", 0x11: "x1_010", 0x12: "c352", 0x13: "ga20",
    0x14: "k007232",
}
_RAM_TYPES = {0x00: "rf5c68_ram", 0x01: "rf5c164_ram", 0x02: "nes_dpcm", 0x03: "k005289"}
_RAM32_TYPES = {0x21: "es5503_ram"}
_BANK_CHIPS = ("ym2612", "rf5c68_ram", "rf5c164_ram", "pwm", "okim6258", "huc6280", "scsp", "nes_dpcm")

_PORTED = {
    0x51: ("ym2413", 0, 0), 0xA1: ("ym2413", 1, 0),
    0x52: ("ym2612", 0, 0), 0x53: ("ym2612", 0, 1), 0xA2: ("ym2612", 1, 0), 0xA3: ("ym2612", 1, 1),
    0x54: ("ym2151", 0, 0), 0xA4: ("ym2151", 1, 0),
    0x55: ("ym2203", 0, 0), 0xA5: ("ym2203", 1, 0),
    0x56: ("ym2608", 0, 0), 0x57: ("ym2608", 0, 1), 0xA6: ("ym2608", 1, 0), 0xA7: ("ym2608", 1, 1),
    0x58: ("ym2610", 0, 0), 0x59: ("ym2610", 0, 1), 0xA8: ("ym2610", 1, 0), 0xA9: ("ym2610", 1, 1),
    0x5A: ("ym3812", 0, 0), 0xAA: ("ym3812", 1, 0),
    0x5B: ("ym3526", 0, 0), 0xAB: ("ym3526", 1, 0),
    0x5C: ("y8950", 0, 0), 0xAC: ("y8950", 1, 0),
    0x5D: ("ymz280b", 0, 0), 0xAD: ("ymz280b", 1, 0),
    0x5E: ("ymf262", 0, 0), 0x5F: ("ymf262", 0, 1), 0xAE: ("ymf262", 1, 0), 0xAF: ("ymf262", 1, 1),
}
_GENERIC3 = {
    0x40: "mikey", 0x41: "k007232", 0x42: "k005289", 0x43: "msm5232", 0x44: "ics2115",
    0xB0: "rf5c68", 0xB1: "rf5c164", 0xB2: "pwm", 0xB3: "dmg", 0xB4: "nes",
    0xB5: "multipcm", 0xB6: "upd7759", 0xB7: "okim6258", 0xB8: "okim6295",
    0xB9: "huc6280", 0xBA: "k053260", 0xBB: "pokey", 0xBC: "wonderswan",
    0xBD: "saa1099", 0xBE: "es5506", 0xBF: "ga20",
}
_GENERIC4 = {
    0xC1: "rf5c68_mem", 0xC2: "rf5c164_mem", 0xC3: "multipcm_bank", 0xC4: "qsound",
    0xC5: "scsp", 0xC6: "wonderswan_mem", 0xC7: "vsu", 0xC8: "x1_010",
    0xC9: "bsmt2000", 0xD1: "ymf271", 0xD3: "k054539", 0xD4: "c140",
    0xD5: "es5503", 0xD6: "es5506",
}


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], "little")


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 4], "little")


def read_vgm_bytes(path: Path | str) -> bytes:
    source = Path(path)
    raw = source.read_bytes()
    if raw[:2] != b"\x1f\x8b":
        return raw
    try:
        return gzip.decompress(raw)
    except (OSError, EOFError) as exc:
        raise ValueError(f"{source}: damaged gzip stream: {exc}") from exc


def data_offset(buf: bytes) -> int:
    if len(buf) < 0x40 or buf[:4] != b"Vgm ":
        raise ValueError(f"not a VGM: {buf[:4]!r}")
    version = _u32(buf, 0x08)
    if version < 0x150:
        return 0x40
    relative = _u32(buf, 0x34)
    offset = 0x34 + relative if relative else 0x40
    if not 0x40 <= offset <= len(buf):
        raise ValueError(f"invalid VGM data offset 0x{offset:X}")
    return offset


def cmd_size(cmd: int) -> int:
    return _CMD_INFO[cmd].length


def _relative_offset(buf: bytes, field: int, *, limit: int, label: str) -> int | None:
    relative = _u32(buf, field)
    if not relative:
        return None
    offset = field + relative
    if not field < offset <= limit:
        raise ValueError(f"invalid {label} offset 0x{offset:X}")
    return offset


def parse_gd3(buf: bytes, offset: int | None = None) -> dict[str, str]:
    if offset is None:
        offset = _relative_offset(buf, 0x14, limit=len(buf), label="GD3")
    if offset is None:
        return {}
    if offset + 12 > len(buf) or buf[offset:offset + 4] != b"Gd3 ":
        raise ValueError("invalid GD3 chunk")
    length = _u32(buf, offset + 8)
    end = offset + 12 + length
    if end > len(buf):
        raise ValueError("truncated GD3 chunk")
    fields = ("title", "title_jp", "game", "game_jp", "system", "system_jp", "author", "author_jp", "date", "ripper", "notes")
    values = buf[offset + 12:end].decode("utf-16-le", "strict").split("\x00")
    return {name: values[index].strip() if index < len(values) else "" for index, name in enumerate(fields)}


def _parse_extra_header(buf: bytes) -> tuple[dict[int, int], dict[tuple[int, int], tuple[int, int]]]:
    clocks: dict[int, int] = {}
    volumes: dict[tuple[int, int], tuple[int, int]] = {}
    if len(buf) < 0xC0:
        return clocks, volumes
    extra = _relative_offset(buf, 0xBC, limit=len(buf), label="extra-header")
    if extra is None:
        return clocks, volumes
    if extra + 8 > len(buf):
        raise ValueError("truncated VGM extra header")
    size = _u32(buf, extra)
    if size < 8 or extra + size > len(buf):
        raise ValueError("invalid VGM extra-header size")
    clock_relative = _u32(buf, extra + 4)
    if clock_relative:
        position = extra + 4 + clock_relative
        if position >= len(buf):
            raise ValueError("invalid extra-header clock-list offset")
        count = buf[position]
        position += 1
        if position + count * 5 > len(buf):
            raise ValueError("truncated extra-header clock list")
        for _ in range(count):
            chip = buf[position]
            clocks.setdefault(chip, _u32(buf, position + 1))
            position += 5
    if size >= 12:
        volume_relative = _u32(buf, extra + 8)
        if volume_relative:
            position = extra + 8 + volume_relative
            if position >= len(buf):
                raise ValueError("invalid extra-header volume-list offset")
            count = buf[position]
            position += 1
            if position + count * 4 > len(buf):
                raise ValueError("truncated extra-header volume list")
            for _ in range(count):
                chip_type = buf[position]
                flags = buf[position + 1]
                volumes.setdefault((chip_type, flags & 1), (flags, _u16(buf, position + 2)))
                position += 4
    return clocks, volumes


@dataclass
class VgmFile:
    path: Path
    buf: bytes
    version: int
    data_offset: int
    data_end: int
    header_total_samples: int
    total_samples: int
    loop_samples: int
    loop_file_pos: int | None
    loop_sample: int | None
    gd3: dict[str, str]
    recording_rate: int
    main_volume_gain8x8: int
    writes: list[ChipWrite] = field(default_factory=list)
    clocks: dict[tuple[str, int], int] = field(default_factory=dict)
    raw_clocks: dict[str, int] = field(default_factory=dict)
    chip_flags: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    rom_slices: list[RomSlice] = field(default_factory=list)
    data_banks: dict[int, bytearray] = field(default_factory=dict)
    bank_offsets: dict[int, list[int]] = field(default_factory=dict)
    bank_sizes: dict[int, list[int]] = field(default_factory=dict)
    pcm_ram_writes: list[PcmRamWrite] = field(default_factory=list)
    dac_streams: list[DacPlay] = field(default_factory=list)
    dac_events: list[tuple[int, int, int]] = field(default_factory=list)
    stream_setups: int = 0
    write_counts: dict[tuple[str, int], int] = field(default_factory=dict)
    unsupported_counts: dict[tuple[str, int], int] = field(default_factory=dict)
    extra_clocks: dict[int, int] = field(default_factory=dict)
    extra_volumes: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)

    @property
    def duration_samples(self) -> int:
        return self.total_samples

    @property
    def duration_seconds(self) -> float:
        return self.total_samples / VGM_RATE

    @property
    def main_gain(self) -> float:
        return 2.0 ** (self.main_volume_gain8x8 / 256.0)

    @property
    def name(self) -> str:
        return self.gd3.get("title") or self.path.stem

    @property
    def roms(self) -> list[RomSlice]:
        return self.rom_slices

    @property
    def dac_stream_plays(self) -> list[DacPlay]:
        return self.dac_streams

    @property
    def dac_data(self) -> bytearray:
        return self.data_banks.setdefault(0, bytearray())

    def base_chip(self, chip: str) -> str:
        if chip.endswith("_ssg"):
            return chip[:-4]
        if chip == "ay8910_stereo":
            return "ay8910"
        return chip

    def clock(self, chip: str, instance: int = 0) -> int:
        base = self.base_chip(chip)
        return self.clocks.get((base, instance), DEFAULT_CLOCKS.get(base, 0))

    def chips_used(self) -> list[str]:
        return list(dict.fromkeys(write.chip for write in self.writes))

    def write_count(self, chip: str) -> int:
        return sum(count for (name, _instance), count in self.write_counts.items() if name == chip)

    def chip_gain(self, chip: str, instance: int = 0, linked: bool | None = None) -> float:
        base = self.base_chip(chip)
        chip_id = CHIP_IDS.get(base)
        if chip_id is None:
            return 1.0
        if linked is None:
            linked = chip.endswith("_ssg")
        raw = self.raw_clocks.get(base, 0)
        instances = 2 if raw & 0x40000000 else 1
        if base == "sn76489" and raw & 0x80000000:
            instances = 1
        default = DEFAULT_VOLUMES[base]
        if linked and base == "ym2203":
            default //= 2
        default //= instances
        value = default
        key = (chip_id | (0x80 if linked else 0), instance)
        entry = self.extra_volumes.get(key)
        if entry is not None:
            _flags, data = entry
            value = ((default * (data & 0x7FFF) + 128) >> 8) if data & 0x8000 else data
        # Core volume patches cancel in this ratio; retain the arithmetic for clarity.
        if base == "k051649":
            default = default * 8 // 5
            value = value * 8 // 5
        elif base == "c140":
            default = (default * 2 + 1) // 3
            value = (value * 2 + 1) // 3
        return value / default if default else 1.0

    def read_rom(self, chip: str, start: int, length: int, instance: int = 0, at_sample: int | None = None) -> bytes | None:
        if length < 0 or start < 0:
            raise ValueError("negative ROM range")
        if length == 0:
            return b""
        aliases = {"ym2608": "ym2608_deltat", "y8950": "y8950_deltat", "segapcm": "segapcm"}
        chip = aliases.get(chip, chip)
        candidates = [s for s in self.rom_slices if s.chip == chip and s.instance == instance]
        output = bytearray()
        position = start
        end = start + length
        while position < end:
            covering = [
                s for s in candidates
                if s.start <= position < s.end and (at_sample is None or not s.ram or s.sample <= at_sample)
            ]
            if not covering:
                return None
            source = max(covering, key=lambda s: (s.sample, s.index))
            offset = position - source.start
            count = min(end - position, len(source.data) - offset)
            output.extend(source.data[offset:offset + count])
            position += count
        return bytes(output)


def _header_raw(buf: bytes, offset: int, header_end: int) -> int:
    return _u32(buf, offset) if offset >= 0 and offset + 4 <= header_end else 0


def _legacy_fm_clocks(buf: bytes, version: int, start: int, end: int, raw: dict[str, int]) -> None:
    if version >= 0x110 or not raw.get("ym2413"):
        return
    position = start
    while position < end:
        command = buf[position]
        if command == 0x66:
            return
        if command == 0x67:
            if position + 7 > end:
                return
            position += 7 + (_u32(buf, position + 3) & 0x7FFFFFFF)
            continue
        if command in (0x52, 0x53, 0x54):
            target = "ym2612" if command in (0x52, 0x53) else "ym2151"
            raw[target] = raw["ym2413"]
            raw["ym2413"] = 0
            return
        if command == 0x51:
            return
        length = _CMD_INFO[command].length
        if not length:
            return
        position += length


def _decompress_data_block(typ: int, payload: bytes, table: tuple | None = None) -> bytes | None:
    if not 0x40 <= typ <= 0x7E or len(payload) < 10:
        return None
    compression = payload[0]
    decoded_size = _u32(payload, 1)
    bits_decoded, bits_compressed = payload[5], payload[6]
    if not 0 < bits_decoded <= 16 or not 0 < bits_compressed <= 16:
        return None
    value_size = (bits_decoded + 7) // 8
    count = decoded_size // value_size
    source = payload[10:]
    if count * bits_compressed > len(source) * 8:
        return None
    output = bytearray(count * value_size)
    bit_position = 0

    def read_bits() -> int:
        nonlocal bit_position
        raw = 0
        for _ in range(bits_compressed):
            bit = 7 - (bit_position & 7)
            raw = (raw << 1) | ((source[bit_position >> 3] >> bit) & 1)
            bit_position += 1
        if bits_compressed <= 8:
            return raw
        remaining = bits_compressed - 8
        return (raw >> remaining) | ((raw & ((1 << remaining) - 1)) << 8)

    entries: list[int] = []
    if table is not None:
        _comp, _sub, table_bd, table_bc, values = table
        if table_bd == bits_decoded and table_bc == bits_compressed:
            entries = list(values)
    mask = (1 << bits_compressed) - 1
    output_mask = (1 << bits_decoded) - 1
    if compression == 0:
        subtype = payload[7]
        add = _u16(payload, 8)
        if subtype == 2 and not entries:
            return None
        for index in range(count):
            value = read_bits()
            if subtype == 0:
                value &= mask
            elif subtype == 1:
                value = (value & mask) << (bits_decoded - bits_compressed)
            elif subtype == 2:
                if value >= len(entries):
                    return None
                value = entries[value]
            else:
                return None
            value = (value + add) & output_mask
            output[index * value_size:(index + 1) * value_size] = value.to_bytes(value_size, "little")
        return bytes(output)
    if compression == 1:
        if not entries:
            return None
        value = _u16(payload, 8) & output_mask
        for index in range(count):
            table_index = read_bits()
            if table_index >= len(entries):
                return None
            value = (value + entries[table_index]) & output_mask
            output[index * value_size:(index + 1) * value_size] = value.to_bytes(value_size, "little")
        return bytes(output)
    return None


def _parse_compression_table(payload: bytes) -> tuple | None:
    if len(payload) < 6:
        return None
    compression, subtype, bits_decoded, bits_compressed = payload[:4]
    count = _u16(payload, 4)
    value_size = (bits_decoded + 7) // 8
    if not 0 < bits_decoded <= 16 or not 0 < bits_compressed <= 16 or value_size > 2:
        return None
    if len(payload) != 6 + count * value_size:
        return None
    entries = [int.from_bytes(payload[6 + i * value_size:6 + (i + 1) * value_size], "little") for i in range(count)]
    return compression, subtype, bits_decoded, bits_compressed, entries


def _stream_position(play: DacPlay, sample: int) -> int:
    if play.rate <= 0 or play.commands <= 0:
        return play.offset
    elapsed = max(0, sample - play.sample)
    steps = elapsed * play.rate // VGM_RATE
    if play.loop:
        steps %= play.commands
    else:
        steps = min(steps, play.commands)
    distance = steps * play.step
    return play.offset - distance if play.reverse else play.offset + distance


def load_vgm(path: Path | str) -> VgmFile:
    path = Path(path)
    buf = read_vgm_bytes(path)
    start = data_offset(buf)
    version = _u32(buf, 0x08)
    eof = _relative_offset(buf, 0x04, limit=len(buf), label="EOF") or len(buf)
    if eof < start:
        raise ValueError("VGM EOF precedes command data")
    gd3_offset = _relative_offset(buf, 0x14, limit=len(buf), label="GD3")
    gd3 = parse_gd3(buf, gd3_offset)
    extra_clocks, extra_volumes = _parse_extra_header(buf) if version >= 0x170 and start >= 0xC0 else ({}, {})
    raw_clocks: dict[str, int] = {}
    for chip, (offset, minimum_version) in HEADER_SPECS.items():
        if version >= minimum_version:
            raw_clocks[chip] = _header_raw(buf, offset, start)
    _legacy_fm_clocks(buf, version, start, eof, raw_clocks)
    header_total = _u32(buf, 0x18)
    loop_samples = _u32(buf, 0x20)
    loop_relative = _u32(buf, 0x1C)
    loop_position = 0x1C + loop_relative if loop_relative else None
    recording_rate = _u32(buf, 0x24) if start >= 0x28 else 0
    main_byte = buf[0x7C] if version >= 0x150 and start >= 0x7D else 0
    main_gain8x8 = ((main_byte if main_byte <= 0xC0 else -0x40 if main_byte == 0xC1 else main_byte - 0x100) << 3)
    vgm = VgmFile(
        path=path, buf=buf, version=version, data_offset=start, data_end=eof,
        header_total_samples=header_total, total_samples=header_total,
        loop_samples=loop_samples, loop_file_pos=loop_position, loop_sample=None,
        gd3=gd3, recording_rate=recording_rate, main_volume_gain8x8=main_gain8x8,
        raw_clocks=raw_clocks, extra_clocks=extra_clocks, extra_volumes=extra_volumes,
    )
    if version > 0x171:
        vgm.warnings.append(f"VGM version 0x{version:X} is newer than the tested 1.71 format")
    if loop_position is not None and not start <= loop_position < eof:
        vgm.warnings.append("invalid structural loop offset ignored")
        loop_position = None
        vgm.loop_file_pos = None
    if loop_position is not None and loop_samples == 0:
        vgm.warnings.append("zero-length structural loop ignored")
        loop_position = None
        vgm.loop_file_pos = None
    if loop_position is None and loop_samples:
        vgm.warnings.append("loop-length metadata has no valid loop-command offset; no loop emitted")

    warned: set[str] = set()
    missing_clocks: set[tuple[str, int]] = set()
    sequence = 0

    def warn_once(key: str, text: str) -> None:
        if key not in warned:
            warned.add(key)
            vgm.warnings.append(text)

    def ensure_clock(chip: str, instance: int) -> None:
        base = vgm.base_chip(chip)
        key = (base, instance)
        if key in vgm.clocks:
            return
        raw = raw_clocks.get(base, 0)
        clock = raw & 0x3FFFFFFF
        if instance == 1:
            extra = extra_clocks.get(CHIP_IDS.get(base, -1), 0) & 0x3FFFFFFF
            clock = extra or clock or DEFAULT_CLOCKS.get(base, 0)
        else:
            clock = clock or DEFAULT_CLOCKS.get(base, 0)
        vgm.clocks[key] = clock
        if not (raw & 0x3FFFFFFF) and key not in missing_clocks:
            missing_clocks.add(key)
            if base in BASELINE_CHIPS:
                vgm.warnings.append(f"{base}[{instance}] clock missing; using {clock}")

    for chip, raw in raw_clocks.items():
        if raw & 0x3FFFFFFF:
            vgm.clocks[(chip, 0)] = raw & 0x3FFFFFFF
            if raw & 0x40000000:
                ensure_clock(chip, 1)
    vgm.chip_flags["ym2413_vrc7"] = bool(raw_clocks.get("ym2413", 0) & 0x80000000)
    if start >= 0x7A:
        vgm.chip_flags["ay8910_type"] = buf[0x78]
        vgm.chip_flags["ay8910_flags"] = buf[0x79]
    if start >= 0x2C:
        vgm.chip_flags["sn76489_noise_taps"] = _u16(buf, 0x28) or 0x09
        vgm.chip_flags["sn76489_shift_width"] = buf[0x2A] or 0x10
        vgm.chip_flags["sn76489_flags"] = buf[0x2B]
    if start >= 0x3F:
        vgm.chip_flags["segapcm_bankshift"] = buf[0x3C]
        vgm.chip_flags["segapcm_bankmask"] = buf[0x3E] or 0x70

    def append(chip: str, instance: int, reg: int, val: int, sample: int, offset: int) -> None:
        nonlocal sequence
        ensure_clock(chip, instance)
        write = ChipWrite(sample, chip, instance, reg, val, sequence, offset)
        sequence += 1
        vgm.writes.append(write)
        key = (chip, instance)
        vgm.write_counts[key] = vgm.write_counts.get(key, 0) + 1
        if chip not in BASELINE_CHIPS:
            vgm.unsupported_counts[key] = vgm.unsupported_counts.get(key, 0) + 1

    position = start
    sample = 0
    saw_end = False
    block_index = 0
    compression_table: tuple | None = None
    streams: dict[int, dict[str, Any]] = {}
    active: dict[int, DacPlay] = {}
    rf5c_banks: dict[tuple[str, int], int] = {}
    ym2612_cursor = 0

    def close_stream(stream_id: int, stop: int) -> None:
        play = active.pop(stream_id, None)
        if play is not None:
            play.stop_sample = stop

    while position < eof:
        if loop_position is not None and vgm.loop_sample is None:
            if position == loop_position:
                vgm.loop_sample = sample
            elif position > loop_position:
                vgm.warnings.append("structural loop offset is not a command boundary; no loop emitted")
                loop_position = None
                vgm.loop_file_pos = None
        command = buf[position]
        info = _CMD_INFO[command]
        if info.kind == "invalid":
            raise ValueError(f"invalid VGM opcode 0x{command:02X} at 0x{position:X}")
        if command == 0x66:
            saw_end = True
            position += 1
            break
        if command == 0x67:
            if position + 7 > eof or buf[position + 1] != 0x66:
                raise ValueError(f"truncated data-block header at 0x{position:X}")
            block_type = buf[position + 2]
            encoded_size = _u32(buf, position + 3)
            instance = (encoded_size >> 31) & 1
            size = encoded_size & 0x7FFFFFFF
            next_position = position + 7 + size
            if next_position > eof:
                raise ValueError(f"truncated data block at 0x{position:X}")
            payload = buf[position + 7:next_position]
            if block_type == 0x7F:
                compression_table = _parse_compression_table(payload)
                if compression_table is None:
                    raise ValueError(f"invalid compression table at 0x{position:X}")
            elif block_type < 0x80:
                bank = block_type & 0x3F
                data = bytes(payload) if block_type < 0x40 else _decompress_data_block(block_type, payload, compression_table)
                if data is None:
                    raise ValueError(f"unsupported or malformed compressed data block 0x{block_type:02X}")
                target = vgm.data_banks.setdefault(bank, bytearray())
                offsets = vgm.bank_offsets.setdefault(bank, [])
                sizes = vgm.bank_sizes.setdefault(bank, [])
                offsets.append(len(target))
                sizes.append(len(data))
                target.extend(data)
            else:
                chip = "unknown"
                ram = block_type >= 0xC0
                if not ram:
                    chip = _ROM_TYPES.get(block_type & 0x3F, f"rom_{block_type:02x}")
                    header_size = 8
                elif block_type < 0xE0:
                    chip = _RAM_TYPES.get(block_type & 0x3F, f"ram_{block_type:02x}")
                    header_size = 2
                else:
                    chip = _RAM32_TYPES.get(block_type & 0x3F, f"ram_{block_type:02x}")
                    header_size = 4
                if len(payload) < header_size:
                    raise ValueError(f"truncated ROM/RAM block at 0x{position:X}")
                rom_size = _u32(payload, 0) if not ram else 0
                address = _u32(payload, 4) if not ram else (_u16(payload, 0) if header_size == 2 else _u32(payload, 0))
                vgm.rom_slices.append(RomSlice(chip, instance, rom_size, address, bytes(payload[header_size:]), block_type, len(vgm.rom_slices), sample, ram))
            block_index += 1
            position = next_position
            continue
        if command == 0x68:
            if position + info.length > eof:
                raise ValueError(f"truncated opcode 0x{command:02X} at 0x{position:X}")
            encoded_type = buf[position + 2]
            bank = encoded_type & 0x7F
            instance = (encoded_type >> 7) & 1
            source = int.from_bytes(buf[position + 3:position + 6], "little")
            destination = int.from_bytes(buf[position + 6:position + 9], "little")
            length = int.from_bytes(buf[position + 9:position + 12], "little") or 0x1000000
            copied = False
            if bank < len(_BANK_CHIPS) and bank in vgm.data_banks:
                chip = _BANK_CHIPS[bank]
                if chip in ("rf5c68_ram", "rf5c164_ram"):
                    destination |= rf5c_banks.get((chip[:-4], instance), 0) << 12
                bank_data = vgm.data_banks[bank]
                if source < len(bank_data) and source + length <= len(bank_data):
                    vgm.rom_slices.append(RomSlice(chip, instance, 0, destination, bytes(bank_data[source:source + length]), bank, len(vgm.rom_slices), sample, True))
                    copied = True
                else:
                    warn_once(f"ram-copy-{position}", f"out-of-range PCM RAM copy at 0x{position:X} ignored")
            else:
                warn_once(f"ram-bank-{bank}", f"PCM RAM copy names unavailable bank 0x{bank:02X}; ignored")
            vgm.pcm_ram_writes.append(PcmRamWrite(sample, bank, instance, source, destination, length, copied))
            position += info.length
            continue
        if command == 0x61:
            if position + 3 > eof:
                raise ValueError(f"truncated wait at 0x{position:X}")
            sample += _u16(buf, position + 1)
            position += 3
            continue
        if command in (0x62, 0x63):
            sample += 735 if command == 0x62 else 882
            position += 1
            continue
        if 0x70 <= command <= 0x7F:
            sample += (command & 0x0F) + 1
            position += 1
            continue
        if 0x80 <= command <= 0x8F:
            bank = vgm.data_banks.get(0, bytearray())
            if ym2612_cursor < len(bank):
                append("ym2612", 0, 0x2A, bank[ym2612_cursor], sample, position)
                ym2612_cursor += 1
            else:
                vgm.stats["suppressed_bank_reads"] = vgm.stats.get("suppressed_bank_reads", 0) + 1
                warn_once("bank-read-range", "YM2612 PCM bank reads beyond the declared data were suppressed")
            vgm.dac_events.append((sample, 1, command & 0x0F))
            sample += command & 0x0F
            position += 1
            continue
        if command == 0xE0:
            if position + 5 > eof:
                raise ValueError(f"truncated YM2612 PCM seek at 0x{position:X}")
            ym2612_cursor = _u32(buf, position + 1)
            vgm.dac_events.append((sample, 0, ym2612_cursor))
            position += 5
            continue
        if position + info.length > eof:
            raise ValueError(f"truncated opcode 0x{command:02X} at 0x{position:X}")
        if info.kind == "reserved":
            warn_once(f"reserved-{command}", f"reserved VGM opcode 0x{command:02X} skipped using its fixed length")
            position += info.length
            continue
        if command in (0x50, 0x30):
            append("sn76489", 0 if command == 0x50 else 1, 0, buf[position + 1], sample, position)
        elif command in (0x4F, 0x3F):
            instance = 0 if command == 0x4F else 1
            append("sn76489", instance, 1, buf[position + 1], sample, position)
            vgm.chip_flags["game_gear_stereo"] = True
        elif command == 0x31:
            append("ay8910_stereo", 0, 0, buf[position + 1], sample, position)
            warn_once("ay-stereo", "AY stereo opcode 0x31 is unrepresentable in the target AY part; stereo mask ignored")
        elif command in _PORTED:
            chip, instance, port = _PORTED[command]
            reg = buf[position + 1] | (port << 8)
            if chip in ("ym2203", "ym2608", "ym2610") and not port and reg < 0x10:
                chip += "_ssg"
            append(chip, instance, reg, buf[position + 2], sample, position)
        elif command == 0xA0:
            reg = buf[position + 1]
            append("ay8910", (reg >> 7) & 1, reg & 0x7F, buf[position + 2], sample, position)
        elif command == 0xD0:
            port = buf[position + 1]
            append("ymf278b", (port >> 7) & 1, ((port & 0x7F) << 8) | buf[position + 2], buf[position + 3], sample, position)
        elif command == 0xD2:
            port = buf[position + 1]
            append("k051649", (port >> 7) & 1, ((port & 0x7F) << 8) | buf[position + 2], buf[position + 3], sample, position)
        elif command == 0xC0:
            address = _u16(buf, position + 1)
            append("segapcm", (address >> 15) & 1, address & 0x7FFF, buf[position + 3], sample, position)
        elif command == 0xE1:
            address = int.from_bytes(buf[position + 1:position + 3], "big")
            value = int.from_bytes(buf[position + 3:position + 5], "big")
            append("c352", (address >> 15) & 1, address & 0x7FFF, value, sample, position)
        elif command in _GENERIC3:
            chip = _GENERIC3[command]
            first, value = buf[position + 1], buf[position + 2]
            instance = (first >> 7) & 1
            reg = first & 0x7F
            if command == 0x42:
                reg = (first >> 4) & 0x0F
                value = ((first & 0x0F) << 8) | value
                instance = 0
            elif command == 0xB2:
                reg = (first >> 4) & 0x07
                value = ((first & 0x0F) << 8) | value
            elif command in (0xB0, 0xB1) and reg == 7 and not value & 0x40:
                rf5c_banks[(chip, instance)] = value & 0x0F
            append(chip, instance, reg, value, sample, position)
        elif command in _GENERIC4:
            chip = _GENERIC4[command]
            if command in (0xC1, 0xC2):
                address = _u16(buf, position + 1)
                base = chip[:-4]
                address |= rf5c_banks.get((base, 0), 0) << 12
                append(chip, 0, address, buf[position + 3], sample, position)
            elif command == 0xC3:
                control = buf[position + 1]
                append(chip, (control >> 7) & 1, control & 3, buf[position + 2], sample, position)
            elif command == 0xC4:
                append(chip, 0, buf[position + 3], int.from_bytes(buf[position + 1:position + 3], "big"), sample, position)
            elif command in (0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xD3, 0xD4):
                address = int.from_bytes(buf[position + 1:position + 3], "big")
                append(chip, (address >> 15) & 1, address & 0x7FFF, buf[position + 3], sample, position)
            else:
                port = buf[position + 1]
                append(chip, (port >> 7) & 1, buf[position + 2], buf[position + 3], sample, position)
        elif command == 0x90:
            stream_id = buf[position + 1]
            if stream_id != 0xFF:
                close_stream(stream_id, sample)
                chip_type = buf[position + 2]
                streams[stream_id] = {
                    "type": chip_type & 0x7F, "instance": (chip_type >> 7) & 1,
                    "port": buf[position + 3], "reg": buf[position + 4], "bank": 0xFF,
                    "step": 1, "step_base": 0, "rate": 0, "commands": 0, "pos": 0,
                }
                vgm.stream_setups += 1
        elif command == 0x91:
            stream_id = buf[position + 1]
            state = streams.get(stream_id)
            if state is not None:
                close_stream(stream_id, sample)
                state.update(bank=buf[position + 2], step=buf[position + 3] or 1, step_base=buf[position + 4])
        elif command == 0x92:
            stream_id = buf[position + 1]
            rate = _u32(buf, position + 2)
            state = streams.get(stream_id)
            if state is not None:
                state["rate"] = rate
                if stream_id in active:
                    active[stream_id].rate_points.append((sample, rate))
        elif command in (0x93, 0x95):
            stream_id = buf[position + 1]
            state = streams.get(stream_id)
            if state is None:
                warn_once(f"stream-setup-{stream_id}", f"DAC stream 0x{stream_id:02X} started without setup; ignored")
            else:
                previous = active.get(stream_id)
                if command == 0x93:
                    requested = _u32(buf, position + 2)
                    mode = buf[position + 6]
                    length = _u32(buf, position + 7)
                    block = -1
                    offset = _stream_position(previous, sample) if requested == 0xFFFFFFFF and previous is not None else (state["pos"] if requested == 0xFFFFFFFF else requested)
                    state["pos"] = offset
                else:
                    block = _u16(buf, position + 2)
                    flags = buf[position + 4]
                    bank = state["bank"]
                    offsets = vgm.bank_offsets.get(bank, [])
                    if block >= len(offsets):
                        warn_once(f"stream-block-{stream_id}-{block}", f"DAC stream 0x{stream_id:02X} names missing block {block}; ignored")
                        position += info.length
                        continue
                    offset = offsets[block]
                    length = vgm.bank_sizes[bank][block]
                    mode = 4 | (flags & 0x10) | ((flags & 1) << 7)
                close_stream(stream_id, sample)
                bank_data = vgm.data_banks.get(state["bank"], bytearray())
                data_step = state["step"]
                length_mode = mode & 0x0F
                if length_mode == 1:
                    commands = length
                elif length_mode == 2:
                    commands = 1000 * length // state["rate"] if state["rate"] else 0
                elif length_mode == 3:
                    commands = max(0, len(bank_data) - offset) // data_step
                elif length_mode == 4:
                    commands = length // data_step
                elif length_mode == 0:
                    commands = state["commands"]
                else:
                    commands = 0
                state["commands"] = commands
                rate = state["rate"]
                natural_end = sample + math.ceil(commands * VGM_RATE / rate) if rate and commands else 0
                play = DacPlay(sample, state["type"], state["instance"], stream_id, state["port"], state["reg"], state["bank"], offset, length, mode, rate, commands, state["step"], state["step_base"], block, 0, natural_end)
                vgm.dac_streams.append(play)
                active[stream_id] = play
        elif command == 0x94:
            stream_id = buf[position + 1]
            if stream_id == 0xFF:
                for key in list(active):
                    close_stream(key, sample)
            else:
                close_stream(stream_id, sample)
        else:
            raise ValueError(f"unhandled known VGM opcode 0x{command:02X} at 0x{position:X}")
        position += info.length

    if not saw_end:
        raise ValueError("VGM command stream has no 0x66 end command")
    if loop_position is not None and vgm.loop_sample is None:
        if loop_position == position - 1:
            vgm.loop_sample = sample
        else:
            vgm.warnings.append("structural loop offset did not resolve to a command; no loop emitted")
            vgm.loop_file_pos = None
    vgm.total_samples = sample
    if header_total and abs(header_total - sample) > VGM_RATE // 10:
        vgm.warnings.append(f"header duration {header_total} differs from stream duration {sample}; using stream duration")
    if vgm.unsupported_counts:
        for (chip, instance), count in sorted(vgm.unsupported_counts.items()):
            vgm.warnings.append(f"unsupported chip {chip}[{instance}]: {count} writes timed but not converted")
    return vgm

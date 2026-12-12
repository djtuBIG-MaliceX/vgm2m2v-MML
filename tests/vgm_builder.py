"""Small, deterministic VGM/VGZ fixture builders."""

from __future__ import annotations

import gzip
import struct
from pathlib import Path


def wait(samples: int) -> bytes:
    output = bytearray()
    while samples > 0xFFFF:
        output.extend(b"\x61\xFF\xFF")
        samples -= 0xFFFF
    if samples:
        output.extend((0x61, samples & 0xFF, samples >> 8))
    return bytes(output)


def sn(value: int, second: bool = False) -> bytes:
    return bytes((0x30 if second else 0x50, value & 0xFF))


def gg(mask: int, second: bool = False) -> bytes:
    return bytes((0x3F if second else 0x4F, mask & 0xFF))


def write(command: int, reg: int, value: int) -> bytes:
    return bytes((command, reg & 0xFF, value & 0xFF))


def data_block(block_type: int, payload: bytes, *, instance: int = 0) -> bytes:
    size = len(payload) | (instance << 31)
    return b"\x67\x66" + bytes((block_type,)) + size.to_bytes(4, "little") + payload


def rom_block(block_type: int, rom_size: int, start: int, data: bytes, *, instance: int = 0) -> bytes:
    return data_block(block_type, struct.pack("<II", rom_size, start) + data, instance=instance)


def ram_block(block_type: int, start: int, data: bytes, *, instance: int = 0) -> bytes:
    header = start.to_bytes(2, "little") if block_type < 0xE0 else start.to_bytes(4, "little")
    return data_block(block_type, header + data, instance=instance)


def _gd3(fields: dict[str, str]) -> bytes:
    names = ("title", "title_jp", "game", "game_jp", "system", "system_jp", "author", "author_jp", "date", "ripper", "notes")
    values = [fields.get(name, "") for name in names]
    payload = ("\x00".join(values) + "\x00").encode("utf-16-le")
    return b"Gd3 " + struct.pack("<II", 0x100, len(payload)) + payload


def make_vgm(
    commands: bytes,
    *,
    version: int = 0x171,
    header_size: int = 0x100,
    total_samples: int | None = None,
    loop_samples: int = 0,
    loop_command_offset: int | None = None,
    clocks: dict[int, int] | None = None,
    raw_clocks: dict[int, int] | None = None,
    recording_rate: int = 60,
    main_volume: int | None = None,
    gd3: dict[str, str] | None = None,
    extra_clocks: list[tuple[int, int]] | None = None,
    extra_volumes: list[tuple[int, int, int]] | None = None,
    ay8910_type: int | None = None,
    ay8910_flags: int | None = None,
    include_end: bool = True,
) -> bytes:
    if version < 0x150:
        header_size = 0x40
    header = bytearray(header_size)
    header[:4] = b"Vgm "
    struct.pack_into("<I", header, 8, version)
    for offset, value in (clocks or {}).items():
        struct.pack_into("<I", header, offset, value & 0x3FFFFFFF)
    for offset, value in (raw_clocks or {}).items():
        struct.pack_into("<I", header, offset, value & 0xFFFFFFFF)
    if header_size >= 0x7A:
        if ay8910_type is not None:
            header[0x78] = ay8910_type & 0xFF
        if ay8910_flags is not None:
            header[0x79] = ay8910_flags & 0xFF
    if version >= 0x150:
        struct.pack_into("<I", header, 0x34, header_size - 0x34)
    if recording_rate and header_size >= 0x28:
        struct.pack_into("<I", header, 0x24, recording_rate)
    if main_volume is not None and header_size >= 0x7D:
        header[0x7C] = main_volume
    stream = bytearray(commands)
    if include_end:
        stream.append(0x66)
    suffix = bytearray()
    if extra_clocks is not None or extra_volumes is not None:
        extra_position = header_size + len(stream)
        struct.pack_into("<I", header, 0xBC, extra_position - 0xBC)
        clock_entries = extra_clocks or []
        volume_entries = extra_volumes or []
        clock_list = bytes((len(clock_entries),)) + b"".join(bytes((chip,)) + struct.pack("<I", clock) for chip, clock in clock_entries)
        volume_list = bytes((len(volume_entries),)) + b"".join(bytes((chip, flags)) + struct.pack("<H", value) for chip, flags, value in volume_entries)
        extra = bytearray(struct.pack("<III", 12, 8, 4 + len(clock_list)))
        extra.extend(clock_list)
        extra.extend(volume_list)
        suffix.extend(extra)
    if gd3 is not None:
        gd3_position = header_size + len(stream) + len(suffix)
        struct.pack_into("<I", header, 0x14, gd3_position - 0x14)
        suffix.extend(_gd3(gd3))
    file_size = header_size + len(stream) + len(suffix)
    struct.pack_into("<I", header, 4, file_size - 4)
    struct.pack_into("<I", header, 0x18, file_size if total_samples is None else total_samples)
    if total_samples is None:
        struct.pack_into("<I", header, 0x18, 0)
    if loop_command_offset is not None:
        struct.pack_into("<I", header, 0x1C, header_size + loop_command_offset - 0x1C)
    struct.pack_into("<I", header, 0x20, loop_samples)
    return bytes(header) + bytes(stream) + bytes(suffix)


def write_vgm(path: Path, data: bytes, *, compress: bool = False) -> Path:
    path.write_bytes(gzip.compress(data) if compress else data)
    return path

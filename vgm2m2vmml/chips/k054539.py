"""Konami K054539 PCM/DPCM instruments for mml2vgm's W tracks."""

from __future__ import annotations

from ..assets import AssetContext, pcm_easy
from ..model import Note, RawWrite, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .arcade import _rom_reader, _wav8
from .common import ExtractResult, VoiceLibrary, sorted_writes

STEPS = (0, 1, 2, 4, 8, 16, 32, 64, 0, -64, -32, -16, -8, -4, -2, -1)


def _dpcm16(raw: bytes) -> list[int]:
    out: list[int] = []
    accumulator = 0
    for value in raw:
        for nibble in (value & 0x0F, value >> 4):
            accumulator = max(-32768, min(32767, accumulator + (STEPS[nibble] << 8)))
            out.append(accumulator >> 8)
    return out


def _body(read, start: int, fmt: int) -> list[int] | None:
    if fmt == 0:
        out: list[int] = []
        for offset in range(0x400000):
            byte = read(start + offset, 1)[0]
            if byte == 0x80:
                break
            out.append(byte - 256 if byte >= 128 else byte)
        return out or None
    if fmt == 1:
        out = []
        for offset in range(0, 0x400000, 2):
            raw = read(start + offset, 2)
            if raw == b"\x00\x80":
                break
            out.append(int.from_bytes(raw, "little", signed=True) >> 8)
        return out or None
    if fmt == 2:
        raw = bytearray()
        for offset in range(0x400000):
            byte = read(start + offset, 1)[0]
            if byte == 0x88:
                break
            raw.append(byte)
        return _dpcm16(raw) or None
    return None


def extract_k054539(
    vgm: VgmFile, instance: int, order: int, library: VoiceLibrary, assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "k054539", instance)
    if not writes:
        return result
    read, has_rom = _rom_reader(vgm, "k054539", instance, 0xFFFFFF)
    clock = vgm.clocks.get(("k054539", instance), 18_432_000) or 18_432_000
    regs = [0] * 0x230
    enabled = False
    tracks = [
        Track("k054539", instance, index, f"W{index + 1}" if instance == 0 else f"Ws{index + 1}", order + index)
        for index in range(8)
    ]
    for track in tracks:
        track.metadata.update(volume_max=127, initial_volume=127, pan_supported=False)
    active: list[Note | None] = [None] * 8

    def close(voice: int, at: int) -> None:
        note = active[voice]
        if note is not None:
            note.end = max(note.start + 1, at)
            active[voice] = None

    for write in writes:
        address, value = write.reg & 0xFFFF, write.val & 0xFF
        if 0x00 <= address < 0x100:
            voice, register = address >> 5, address & 0x1F
            base = voice * 0x20
            regs[address] = value
            if active[voice] is not None and register in (0, 1, 2, 3, 5):
                if register in (0, 1, 2):
                    for offset in range(3):
                        tracks[voice].raw_writes.append(
                            RawWrite(write.sample, base + offset, regs[base + offset], write.sequence)
                        )
                else:
                    tracks[voice].raw_writes.append(RawWrite(write.sample, address, value, write.sequence))
            continue
        regs[address] = value
        if address == 0x22F:
            enabled = bool(value & 0x01)
            continue
        if address == 0x214:
            for voice in range(8):
                if not value & (1 << voice):
                    continue
                close(voice, write.sample)
                if not enabled or not has_rom:
                    continue
                base = voice * 0x20
                start = regs[base + 0x0C] | (regs[base + 0x0D] << 8) | (regs[base + 0x0E] << 16)
                fmt = (regs[0x200 + voice * 2] >> 2) & 3
                reverse = bool(regs[0x200 + voice * 2] & 0x20)
                samples = _body(read, start, fmt)
                if not samples:
                    continue
                if reverse:
                    samples.reverse()
                delta = regs[base] | (regs[base + 1] << 8) | (regs[base + 2] << 16)
                rate = max(1000, round(clock * abs(delta) / (384 * 65536)))
                name = assets.add("k054539", _wav8(samples, 8000), "wav", {
                    "chip": "K054539", "source_start": start,
                    "source_format": fmt, "source_rate": rate,
                })
                voice_def = library.add_factory(
                    "pcm", ("k054539", tuple(samples)),
                    lambda voice_id: pcm_easy(voice_id, assets.reference(name), 8000, 100, "K054539", 0),
                )
                note = Note(
                    write.sample, vgm.duration_samples,
                    TargetPitch(4, 0, 0, delta), voice=voice_def,
                    sequence=write.sequence,
                )
                active[voice] = note
                tracks[voice].notes.append(note)
                at = write.sample + 1
                tracks[voice].raw_writes.extend((
                    RawWrite(at, base, delta & 0xFF, write.sequence),
                    RawWrite(at, base + 1, (delta >> 8) & 0xFF, write.sequence),
                    RawWrite(at, base + 2, (delta >> 16) & 0xFF, write.sequence),
                    RawWrite(at, base + 3, regs[base + 3], write.sequence),
                    RawWrite(at, base + 5, regs[base + 5], write.sequence),
                ))
            continue
        if address == 0x215:
            for voice in range(8):
                if value & (1 << voice):
                    close(voice, write.sample)
    for voice in range(8):
        close(voice, vgm.duration_samples)
    for track in tracks:
        track.raw_writes.sort(key=lambda item: (item.sample, item.sequence))
        if track.notes or track.raw_writes:
            result.tracks.append(track)
    result.stats.update(k054539_hits=sum(len(track.notes) for track in tracks))
    if not has_rom:
        result.warnings.append("K054539 ROM block 0x8C is missing; sample notes are skipped")
    return result

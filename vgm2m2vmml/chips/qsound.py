"""Capcom QSound PCM voices with native relocated sample instruments."""

from __future__ import annotations

from ..assets import AssetContext, pcm_easy
from ..model import Note, RawWrite, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .arcade import _rom_reader, _wav8
from .common import ExtractResult, VoiceLibrary, sorted_writes

QSOUND_OUT = 60_000_000 / (2 * 1248)


def _body(read, bank: int, start: int, end: int, loop: int) -> tuple[list[int], int] | None:
    start &= 0xFFFF
    end &= 0xFFFF
    loop_start = -1
    if loop > 16:
        if start < end:
            loop_start = end - loop - start
        else:
            start = (end - loop) & 0xFFFF
            loop_start = 0
            if start >= end:
                return None
    if start < end:
        raw = read(bank + start, end - start)
        data = [value - 256 if value >= 128 else value for value in raw]
        return data, loop_start
    # Hardware wraps the 16-bit address counter inside its 64 KiB bank.
    first = read(bank + start, 0x10000 - start)
    second = read(bank, end)
    raw = first + second
    data = [value - 256 if value >= 128 else value for value in raw]
    return data, loop_start


def extract_qsound(
    vgm: VgmFile, instance: int, order: int, library: VoiceLibrary, assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "qsound", instance)
    if not writes:
        return result
    read, has_rom = _rom_reader(vgm, "qsound", instance, 0xFFFFFF)
    regs = [[0] * 11 for _ in range(16)]
    tracks = [
        Track("qsound", instance, index, f"Q{index + 1:02d}" if instance == 0 else f"Qs{index + 1:02d}", order + index)
        for index in range(16)
    ]
    for track in tracks:
        track.metadata.update(volume_max=0x7FFF, initial_volume=0x7FFF, pan_supported=False)
    active: list[Note | None] = [None] * 16

    def close(voice: int, at: int) -> None:
        note = active[voice]
        if note is not None:
            note.end = max(note.start + 1, at)
            active[voice] = None

    for write in writes:
        address, value = write.reg & 0xFF, write.val & 0xFFFF
        voice, register = (address >> 3) & 0x0F, address & 7
        regs[voice][register] = value
        if register == 3:
            if value & 0x8000:
                close(voice, write.sample)
                if not has_rom:
                    continue
                bank = (regs[voice][8] & 0x7FFF) << 16
                body = _body(read, bank, regs[voice][1], regs[voice][5], regs[voice][4])
                if body is None:
                    continue
                samples, loop_start = body
                if not samples:
                    continue
                samples = samples[:65520]
                freq = max(1, regs[voice][2])
                rate = max(1000, round(QSOUND_OUT * freq / 4096))
                name = assets.add("qsound", _wav8(samples, 8000), "wav", {
                    "chip": "QSound", "source_start": regs[voice][1],
                    "source_end": regs[voice][5], "source_freq": freq,
                    "source_rate": rate, "loop_start": loop_start,
                })
                voice_def = library.add_factory(
                    "pcm", ("qsound", tuple(samples)),
                    lambda voice_id: pcm_easy(voice_id, assets.reference(name), 8000, 100, "QSound", 0),
                )
                duration = min(
                    vgm.duration_samples - write.sample,
                    max(1, round(len(samples) / max(1.0, QSOUND_OUT * freq / 4096) * 44100)),
                )
                note = Note(
                    write.sample, write.sample + duration,
                    TargetPitch(4, 0, 0, freq), voice=voice_def,
                    sequence=write.sequence,
                )
                active[voice] = note
                tracks[voice].notes.append(note)
                at = write.sample + 1
                tracks[voice].raw_writes.extend((
                    RawWrite(at, (voice << 3) + 2, freq, write.sequence),
                    RawWrite(at, (voice << 3) + 6, regs[voice][6], write.sequence),
                    RawWrite(at, (voice << 3) + 9, regs[voice][9], write.sequence),
                    RawWrite(at, (voice << 3) + 10, regs[voice][10], write.sequence),
                ))
                if loop_start >= 0:
                    result.warnings.append("QSound looped samples are played one-shot")
            else:
                close(voice, write.sample)
    for voice in range(16):
        close(voice, vgm.duration_samples)
    for track in tracks:
        track.raw_writes.sort(key=lambda item: (item.sample, item.sequence))
        if track.notes or track.raw_writes:
            result.tracks.append(track)
    result.stats.update(qsound_hits=sum(len(track.notes) for track in tracks))
    if not has_rom:
        result.warnings.append("QSound ROM block 0x8F is missing; sample notes are skipped")
    return result

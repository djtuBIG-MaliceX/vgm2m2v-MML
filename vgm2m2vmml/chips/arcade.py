"""Arcade sample chips with relocated native ``@P`` instruments."""

from __future__ import annotations

import io
import wave

from ..assets import AssetContext, pcm_easy
from ..model import Note, RawWrite, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

K053260_VOICES = 4
K053260_KADPCM = (0, 1, 2, 4, 8, 16, 32, 64, -128, -64, -32, -16, -8, -4, -2, -1)
K053260_DEFAULT_CLOCK = 3_579_545


def _wav8(samples: list[int], rate: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(max(1000, min(192000, rate)))
        handle.writeframes(bytes(max(0, min(255, value + 128)) for value in samples))
    return output.getvalue()


def _rom_reader(vgm: VgmFile, kind: str, instance: int, mask: int = 0x1FFFFF):
    slices = [item for item in vgm.rom_slices if item.chip == kind and item.instance == instance]
    def read(address: int, length: int, *, reverse: bool = False) -> bytes:
        out = bytearray()
        step = -1 if reverse else 1
        for offset in range(length):
            current = (address + offset * step) & mask
            value = 0
            for item in slices:
                index = current - item.start
                if 0 <= index < len(item.data):
                    value = item.data[index]
                    break
            out.append(value)
        return bytes(out)
    return read, bool(slices)


def _kadpcm(raw: bytes) -> list[int]:
    out: list[int] = []
    accumulator = 0
    for value in raw:
        for nibble in (value & 0x0F, value >> 4):
            accumulator = max(-32768, min(32767, accumulator + (K053260_KADPCM[nibble] << 8)))
            out.append(accumulator >> 8)
    return out


def _k053260_pitch(clock: int, pitch: int) -> int:
    period = max(1, 4096 - (pitch & 0xFFF))
    return max(1000, round(clock / period))


def extract_k053260(
    vgm: VgmFile, instance: int, order: int, library: VoiceLibrary, assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "k053260", instance)
    if not writes:
        return result
    read, has_rom = _rom_reader(vgm, "k053260", instance)
    clock = vgm.clocks.get(("k053260", instance), K053260_DEFAULT_CLOCK) or K053260_DEFAULT_CLOCK
    regs = [[0] * 8 for _ in range(K053260_VOICES)]
    key_mask = 0
    loop_mask = 0
    adpcm_mask = 0
    pan = [4] * 4
    control = 0x02
    tracks = [Track("k053260", instance, index, f"O{index + 1}" if instance == 0 else f"Os{index + 1}", order + index) for index in range(4)]
    for track in tracks:
        track.metadata.update(volume_max=127, initial_volume=127, pan_supported=False)
    active: list[Note | None] = [None] * 4

    def close(voice: int, at: int) -> None:
        note = active[voice]
        if note is not None:
            note.end = max(note.start + 1, at)
            active[voice] = None

    for write in writes:
        address, value = write.reg & 0xFF, write.val & 0xFF
        if 0x08 <= address < 0x28:
            voice, register = (address >> 3) - 1, address & 7
            if voice < 4:
                previous = regs[voice][register]
                regs[voice][register] = value
                note = active[voice]
                if note is not None and register in (0, 1):
                    pitch = regs[voice][0] | ((regs[voice][1] & 0x0F) << 8)
                    tracks[voice].raw_writes.append(RawWrite(write.sample, address, value, write.sequence))
                    tracks[voice].raw_writes.append(RawWrite(write.sample, address + 1, regs[voice][1], write.sequence))
                elif note is not None and register == 7:
                    tracks[voice].raw_writes.append(RawWrite(write.sample, address, value, write.sequence))
            continue
        if address == 0x28:
            previous = key_mask
            key_mask = value
            reverse_bits = value >> 4
            for voice in range(4):
                up = bool(value & (1 << voice))
                was = bool(previous & (1 << voice))
                if up and not was:
                    close(voice, write.sample)
                    start = regs[voice][4] | (regs[voice][5] << 8) | ((regs[voice][6] & 0x1F) << 16)
                    length = regs[voice][2] | (regs[voice][3] << 8)
                    pitch = regs[voice][0] | ((regs[voice][1] & 0x0F) << 8)
                    if not (control & 0x02) or length <= 0 or not has_rom:
                        continue
                    reverse = bool(reverse_bits & (1 << voice))
                    adpcm = bool(adpcm_mask & (1 << voice))
                    raw = read(start - length if reverse else start + 1, length, reverse=reverse)
                    samples = _kadpcm(raw) if adpcm else [byte - 256 if byte >= 128 else byte for byte in raw]
                    rate = _k053260_pitch(clock, pitch)
                    key = (tuple(samples), rate)
                    name = assets.add("k053260", _wav8(samples, 8000), "wav", {
                        "chip": "K053260", "source_start": start,
                        "source_length": length, "encoding": "kadpcm" if adpcm else "signed8",
                        "source_rate": rate,
                    })
                    voice_def = library.add_factory(
                        "pcm", ("k053260", key[0], name),
                        lambda voice_id: pcm_easy(voice_id, assets.reference(name), 8000, 100, "K053260", 0),
                    )
                    note = Note(write.sample, vgm.duration_samples, TargetPitch(4, 0, 0, pitch), voice=voice_def, sequence=write.sequence)
                    active[voice] = note
                    tracks[voice].notes.append(note)
                    # Native @P relocates the body; restore source pitch/level/pan after key-on.
                    at = write.sample + 1
                    tracks[voice].raw_writes.extend((
                        RawWrite(at, (voice + 1) * 8, pitch & 0xFF, write.sequence),
                        RawWrite(at, (voice + 1) * 8 + 1, (pitch >> 8) & 0x0F, write.sequence),
                        RawWrite(at, (voice + 1) * 8 + 7, regs[voice][7] & 0x7F, write.sequence),
                        RawWrite(at, 0x2C, (pan[0] & 7) | ((pan[1] & 7) << 3), write.sequence),
                        RawWrite(at, 0x2D, (pan[2] & 7) | ((pan[3] & 7) << 3), write.sequence),
                    ))
                elif not up and was:
                    close(voice, write.sample)
            continue
        if address == 0x2A:
            loop_mask, adpcm_mask = value & 0x0F, (value >> 4) & 0x0F
            continue
        if address in (0x2C, 0x2D):
            first = 0 if address == 0x2C else 2
            pan[first], pan[first + 1] = value & 7, (value >> 3) & 7
            for voice in (first, first + 1):
                track = tracks[voice]
                track.raw_writes.append(RawWrite(write.sample, address, value, write.sequence))
            continue
        if address == 0x2F:
            control = value
    for voice in range(4):
        close(voice, vgm.duration_samples)
    for track in tracks:
        track.raw_writes.sort(key=lambda item: (item.sample, item.sequence))
        if track.notes or track.raw_writes:
            result.tracks.append(track)
    result.stats.update(k053260_hits=sum(len(track.notes) for track in tracks), samples=sum(1 for voice in library.voices if voice.family == "pcm"))
    if any(loop_mask & (1 << voice) for voice in range(4)):
        result.warnings.append("K053260 looping samples are played one-shot")
    if not has_rom:
        result.warnings.append("K053260 ROM block 0x8E is missing; sample notes are skipped")
    return result

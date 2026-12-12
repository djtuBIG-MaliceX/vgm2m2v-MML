"""PSG volume-register PCM stream extraction.

Three target families expose different 8-bit-to-4-bit transforms:
SN76489 arithmetic attenuation, and the AY/SSG EmitTable nearest-level
quantizer.  The source volume timeline is rendered at a fixed frame rate and
split into attack-separated bodies.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..assets import AssetContext, pcm_easy
from ..model import Note, SampleBody, SampleHit, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

RATE = 22_050
MAX_GAP = 2048
MIN_WRITES = 64
MAX_MEDIAN_GAP = 256


def _emit_table() -> tuple[int, ...]:
    values = [0] * 16
    base = 0x4000 / 3.0
    for index in range(15, 0, -1):
        values[index] = int(base)
        base /= 1.189207115
        base /= 1.189207115
    top = values[15]
    return tuple(int(value / (top / 255.0)) for value in values)


EMIT_TABLE = _emit_table()


def _sn_preimage() -> tuple[int, ...]:
    output = []
    for wanted in range(16):
        for candidate in range(256):
            signed = candidate - 256 if candidate >= 128 else candidate
            nibble = ((signed >> 4) + 8) & 15
            if 15 - nibble == wanted:
                output.append(candidate)
                break
        else:
            output.append(0x80)
    return tuple(output)


SN_PREIMAGE = _sn_preimage()


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else 0


def _segments(points: list[tuple[int, int]], duration: int, base: int) -> list[tuple[int, int, list[int]]]:
    if not points:
        return []
    groups: list[list[tuple[int, int]]] = [[]]
    for point in points:
        if groups[-1] and point[0] - groups[-1][-1][0] > MAX_GAP:
            groups.append([])
        groups[-1].append(point)
    output = []
    for index, group in enumerate(groups):
        if len(group) < 8:
            continue
        start = group[0][0]
        end = group[-1][0] if index + 1 < len(groups) else min(duration, group[-1][0] + 32)
        frames = max(2, int(round((end - start) * RATE / 44_100)))
        values: list[int] = []
        cursor = 0
        current = base
        for frame in range(frames):
            time = start + frame * 44_100 / RATE
            while cursor < len(group) and group[cursor][0] <= time:
                current = group[cursor][1]
                cursor += 1
            values.append(current)
        if any(value != base for value in values):
            output.append((start, end, values))
    return output


def extract_sn_pcm(
    vgm: VgmFile, instance: int, order: int, library: VoiceLibrary, assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "sn76489", instance)
    if not writes:
        return result
    latch = 0
    latch_volume = False
    periods = [0, 0, 0]
    points: dict[int, list[tuple[int, int]]] = {0: [], 1: [], 2: []}
    for write in writes:
        value = write.val & 0xFF
        if value & 0x80:
            latch = (value >> 5) & 3
            latch_volume = bool(value & 0x10)
            if latch_volume and latch < 3 and periods[latch] == 0:
                points[latch].append((write.sample, value & 0x0F))
        elif latch_volume:
            if latch < 3 and periods[latch] == 0:
                points[latch].append((write.sample, value & 0x0F))
        elif latch < 3:
            periods[latch] = (periods[latch] & 0x0F) | ((value & 0x3F) << 4)
    prefix = "S" if instance == 0 else "Ss"
    for voice, values in points.items():
        if len(values) < MIN_WRITES:
            continue
        gaps = [b[0] - a[0] for a, b in zip(values, values[1:]) if b[0] > a[0]]
        if not gaps or _median(gaps) > MAX_MEDIAN_GAP:
            continue
        base = max(set(value for _time, value in values), key=lambda item: sum(1 for _t, v in values if v == item))
        track = Track("sn76489", instance, voice, f"{prefix}{voice + 1}", order + voice)
        track.metadata.update(volume_max=15, initial_volume=15, pan_supported=False)
        bodies: dict[bytes, SampleBody] = {}
        for begin, end, levels in _segments(values, vgm.duration_samples, base):
            raw = bytes(SN_PREIMAGE[level] for level in levels)
            if not any(level != base for level in levels):
                continue
            body = bodies.get(raw)
            if body is None:
                name = assets.add(f"sn-psg-pcm-{instance}-{voice}-{begin}", raw, "bin", {
                    "chip": "sn76489", "instance": instance, "encoding": "u8-sn-preimage", "rate": RATE,
                })
                voice_def = library.add("pcm", ("sn-pcm", instance, raw), pcm_easy("{id}", assets.reference(name), RATE, 100, "DCSG"))
                body = SampleBody("sn76489", instance, begin, raw, "u8-sn-preimage", body_id=voice_def.voice_id, asset_name=name, rates=(RATE,))
                bodies[raw] = body
            note_end = begin + round(len(raw) * 44_100 / RATE)
            hit = SampleHit(begin, note_end, body, RATE)
            track.notes.append(Note(begin, note_end, TargetPitch(4, 0, 0, None), None, 15, 2, sample_hit=hit, tag="psg-pcm", sequence=begin))
        if track.notes:
            result.tracks.append(track)
            result.samples.extend(bodies.values())
    result.stats["psg_pcm_tracks"] = len(result.tracks)
    return result


def extract_ay_pcm(
    vgm: VgmFile,
    chip: str,
    instance: int,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
    labels: list[str],
    target_chip: str,
    option: int | None,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, chip, instance)
    if not writes:
        return result
    mixer = 0x38
    envelope = [False, False, False]
    points: list[list[tuple[int, int]]] = [[], [], []]
    for write in writes:
        reg, value = write.reg & 0xFF, write.val & 0xFF
        if reg == 7:
            mixer = value
        elif 8 <= reg <= 10:
            voice = reg - 8
            envelope[voice] = bool(value & 0x10)
            tone_off = bool(mixer & (1 << voice))
            noise_off = bool(mixer & (8 << voice))
            if tone_off and noise_off and not envelope[voice]:
                points[voice].append((write.sample, value & 0x0F))
    for voice, values in enumerate(points):
        if len(values) < MIN_WRITES:
            continue
        gaps = [b[0] - a[0] for a, b in zip(values, values[1:]) if b[0] > a[0]]
        if not gaps or _median(gaps) > MAX_MEDIAN_GAP:
            continue
        base = max(set(value for _time, value in values), key=lambda item: sum(1 for _t, v in values if v == item))
        track = Track(chip, instance, voice, labels[voice], order + voice)
        track.metadata.update(volume_max=15, initial_volume=15, pan_supported=False)
        bodies: dict[bytes, SampleBody] = {}
        for begin, end, levels in _segments(values, vgm.duration_samples, base):
            raw = bytes(EMIT_TABLE[level] for level in levels)
            body = bodies.get(raw)
            if body is None:
                name = assets.add(f"{chip}-psg-pcm-{instance}-{voice}-{begin}", raw, "bin", {
                    "chip": chip, "instance": instance, "encoding": "u8-ay-preimage", "rate": RATE,
                })
                voice_def = library.add(
                    "pcm", (chip, instance, raw),
                    pcm_easy("{id}", assets.reference(name), RATE, 100, target_chip, option),
                )
                body = SampleBody(chip, instance, begin, raw, "u8-ay-preimage", body_id=voice_def.voice_id, asset_name=name, rates=(RATE,))
                bodies[raw] = body
            note_end = begin + round(len(raw) * 44_100 / RATE)
            hit = SampleHit(begin, note_end, body, RATE)
            track.notes.append(Note(begin, note_end, TargetPitch(4, 0, 0, None), None, 15, 2, sample_hit=hit, tag="psg-pcm", sequence=begin))
        if track.notes:
            result.tracks.append(track)
            result.samples.extend(bodies.values())
    result.stats["psg_pcm_tracks"] = len(result.tracks)
    return result

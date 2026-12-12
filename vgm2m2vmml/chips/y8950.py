"""Y8950 ADPCM-B extraction with exact encoder preimages."""

from __future__ import annotations

from dataclasses import dataclass
import io
import wave

from ..assets import AssetContext, pcm_easy
from ..model import Note, SampleBody, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes
from .samples import adpcm_preimage


@dataclass(slots=True)
class _Hit:
    begin: int
    finish: int
    start: int
    end: int
    rate: int
    loop: bool


def _wav16(data: bytes) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(data)
    return output.getvalue()


def extract_y8950_deltat(
    vgm: VgmFile,
    instance: int,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    slices = [item for item in vgm.rom_slices if item.chip == "y8950_deltat" and item.instance == instance]
    if slices:
        memory = bytearray(max(item.end for item in slices))
        for item in slices:
            memory[item.start:item.end] = item.data
    else:
        memory = bytearray()
    registers = [0] * 0x20
    active: tuple[int, int, int, int, bool] | None = None
    hits: list[_Hit] = []

    def close(at: int) -> None:
        nonlocal active
        if active is not None:
            start, end, rate, begin, loop = active
            hits.append(_Hit(begin, at, start, end, rate, loop))
            active = None

    for write in sorted_writes(vgm.writes, "y8950", instance):
        reg, value, sample = write.reg & 0xFF, write.val & 0xFF, write.sample
        if not 0x07 <= reg <= 0x12:
            continue
        registers[reg] = value
        if reg != 0x07:
            continue
        if active is not None and (not (value & 0x80) or value & 0x01):
            close(sample)
        if value & 0x80 and not (value & 0x01):
            start = (((registers[0x0A] << 8) | registers[0x09]) << 5)
            end = ((((registers[0x0C] << 8) | registers[0x0B]) << 5) | 0x1F)
            rate = registers[0x11] << 8 | registers[0x10]
            active = (start, end, rate, sample, bool(value & 0x10))
    close(vgm.duration_samples)
    hits = [hit for hit in hits if hit.start < hit.end and hit.rate]
    if not hits:
        return result
    clock = vgm.clock("y8950", instance)
    track = Track("y8950", instance, 14, "Bs15" if instance else "B15", order)
    track.metadata.update(volume_max=255, initial_volume=255, pan_supported=False)
    bodies: dict[tuple[bytes, int, bool], SampleBody] = {}
    for hit in hits:
        if not memory or hit.end >= len(memory):
            result.warnings.append(f"Y8950[{instance}] ADPCM range ${hit.start:06X}-${hit.end:06X} is outside available memory")
            continue
        start = hit.start & ~0x1F
        end = min(len(memory) - 1, (hit.end & ~0x1F) | 0x1F)
        body = bytes(memory[start:end + 1])
        if not any(value != 0x80 for value in body):
            continue
        preimage = adpcm_preimage(body)
        if preimage is None:
            result.warnings.append(f"Y8950[{instance}] ADPCM body ${start:06X}-${end:06X} has no exact encoder preimage")
            continue
        raw, sixteen = preimage
        rate = max(1, round(clock / 144 * hit.rate / 65535))
        key = (body, rate, hit.loop)
        sample_body = bodies.get(key)
        if sample_body is None:
            name = assets.add(
                f"y8950-adpcm-{instance}-{start:06x}",
                _wav16(raw) if sixteen else raw,
                "wav" if sixteen else "bin",
                {
                    "chip": "y8950",
                    "instance": instance,
                    "source_start": start,
                    "source_end": end,
                    "encoding": "adpcm-b",
                    "preimage": "s16le-wav" if sixteen else "u8-raw",
                    "rate": rate,
                    "loop": hit.loop,
                },
            )
            voice = library.add(
                "pcm",
                ("y8950", instance, body, rate, hit.loop),
                pcm_easy("{id}", assets.reference(name), rate, 100, "Y8950", 2 if hit.loop else 0),
            )
            sample_body = SampleBody("y8950", instance, start, body, "adpcm-b", body_id=voice.voice_id, asset_name=name)
            bodies[key] = sample_body
        track.notes.append(Note(
            hit.begin, max(hit.begin + 1, hit.finish),
            TargetPitch(4, 0, 0, None), sample_body.body_id,
            255, 2, tag="y8950-adpcm", sequence=hit.begin,
        ))
    if not track.notes:
        return result
    result.tracks = [track]
    result.samples = list(bodies.values())
    result.stats.update(y8950_hits=len(track.notes), samples=len(bodies))
    return result

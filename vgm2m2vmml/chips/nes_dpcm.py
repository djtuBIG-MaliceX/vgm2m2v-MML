"""NES 2A03 DPCM bodies as native ``@P`` sample instruments."""

from __future__ import annotations

import io
import wave

from ..assets import AssetContext, pcm_easy
from ..model import Note, RawWrite, SampleBody, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

RATE_PERIODS = (428, 380, 340, 320, 286, 254, 226, 214, 190, 160, 142, 128, 106, 84, 72, 54)


def _wav16(samples: list[int]) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"".join(int(value).to_bytes(2, "little", signed=True) for value in samples))
    return output.getvalue()


def _preimage(body: bytes) -> bytes | None:
    now = 0
    samples: list[int] = []
    for value in body:
        for bit in range(8):
            if value & (1 << bit):
                if now > 32767:
                    return None
                samples.append(now)
                now += 16
            else:
                if now <= -32768:
                    return None
                samples.append(now - 1)
                now -= 16
    return _wav16(samples)


def _rate_pitch(rate_index: int) -> TargetPitch:
    if rate_index <= 11:
        return TargetPitch(0, rate_index, 0, rate_index)
    return TargetPitch(1, rate_index - 12, 0, rate_index)


def extract_nes_dpcm(
    vgm: VgmFile,
    instance: int,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    slices = [item for item in vgm.rom_slices if item.chip == "nes_dpcm"]
    if not slices:
        return result
    rate = 0x0F
    address = 0
    length = 0
    enabled = False
    active: Note | None = None
    notes: list[Note] = []
    bodies: dict[bytes, object] = {}
    sample_bodies: list[SampleBody] = []
    skipped_loop = 0

    def finish(sample: int, sequence: int) -> None:
        nonlocal active
        if active is not None:
            active.end = max(active.start + 1, min(active.end, sample))
            active.end_sequence = sequence
            notes.append(active)
            active = None

    for write in sorted_writes(vgm.writes, "nes", instance):
        reg, value = write.reg & 0xFF, write.val & 0xFF
        if reg == 0x10:
            rate = value & 0x0F
            if value & 0x40:
                skipped_loop += 1
        elif reg == 0x12:
            address = 0xC000 + (value << 6)
        elif reg == 0x13:
            length = value * 16 + 1
        elif reg == 0x15:
            now_enabled = bool(value & 0x10)
            if enabled and not now_enabled:
                finish(write.sample, write.sequence)
            elif now_enabled and not enabled and length:
                finish(write.sample, write.sequence)
                candidates = [
                    item for item in slices
                    if item.sample <= write.sample
                    and item.start <= address
                    and address + length <= item.end
                ]
                data = b""
                if candidates:
                    item = max(candidates, key=lambda entry: (entry.sample, entry.index))
                    start = address - item.start
                    data = item.data[start:start + length]
                if not data:
                    result.warnings.append(
                        f"NES[{instance}] DPCM hit ${address:04X}+{length} is outside the uploaded sample RAM"
                    )
                else:
                    body = bodies.get(data)
                    if body is None:
                        image = _preimage(data)
                        if image is None:
                            result.warnings.append(
                                f"NES[{instance}] DPCM body ${address:04X}+{length} has no exact 16-bit encoder preimage"
                            )
                        else:
                            name = assets.add("nes_dpcm", image, "wav", {
                                "chip": "NES", "source_address": address, "source_length": length,
                                "encoding": "2a03-dpcm", "target_encoding": "16bit-wav-preimage",
                            })
                            definition = pcm_easy(len(bodies), assets.reference(name), 8000, 100, "NES")
                            body = library.add("pcm", ("nes_dpcm", image), definition)
                            bodies[data] = body
                            sample_bodies.append(SampleBody(
                                "nes_dpcm", instance, address, image, "wav",
                                body_id=body.voice_id, asset_name=name,
                                metadata={"source_length": length, "encoding": "2a03-dpcm"},
                            ))
                    if body is not None:
                        pitch = _rate_pitch(rate)
                        period = RATE_PERIODS[rate]
                        duration = max(1, round(length * 8 * period * 44100 / (vgm.clocks.get(("nes", instance), 1_789_773) or 1_789_773)))
                        active = Note(write.sample, min(vgm.duration_samples, write.sample + duration), pitch, voice=body, sequence=write.sequence, tag="nesdpcm")
            enabled = now_enabled
    if active is not None:
        finish(vgm.duration_samples, 1 << 30)
    if not notes:
        return result
    tracks = [Track("nes", instance, 4, "Na5" if instance == 0 else "Nb5", order)]
    tracks[0].metadata.update(
        volume_max=15, initial_volume=15, raw_replay=True, pan_supported=False,
        dpcm_native=True,
    )
    tracks[0].notes = notes
    result.tracks = tracks
    result.samples = sample_bodies
    result.stats.update(dpcm_samples=len(bodies), dpcm_hits=len(notes), samples=len(bodies))
    if skipped_loop:
        result.warnings.append(f"NES[{instance}] {skipped_loop} looped DPCM hit(s) are played one-shot")
    return result

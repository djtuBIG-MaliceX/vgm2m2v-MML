"""OKIM6258 sample transcoding to mml2vgm SegaPCM playback."""

from __future__ import annotations

from dataclasses import dataclass
import math

from ..assets import AssetContext, pcm_data, pcm_set
from ..model import Note, SampleBody, Track
from ..pitch import SEGA_TARGET_CLOCK, sega_target_pitch
from ..vgm import VGM_RATE, DacPlay, VgmFile
from .common import ExtractResult, VoiceLibrary

_OKIM6258_STREAM = 0x17
_DIVIDERS = (1024, 768, 512, 512)
_INDEX_SHIFT = (-1, -1, -1, -1, 2, 4, 6, 8)
_NIBBLE_BITS = (
    (1, 0, 0, 0), (1, 0, 0, 1), (1, 0, 1, 0), (1, 0, 1, 1),
    (1, 1, 0, 0), (1, 1, 0, 1), (1, 1, 1, 0), (1, 1, 1, 1),
    (-1, 0, 0, 0), (-1, 0, 0, 1), (-1, 0, 1, 0), (-1, 0, 1, 1),
    (-1, 1, 0, 0), (-1, 1, 0, 1), (-1, 1, 1, 0), (-1, 1, 1, 1),
)


def _difference_table() -> tuple[tuple[int, ...], ...]:
    table = []
    for step in range(49):
        step_value = int(math.floor(16.0 * (11.0 / 10.0) ** step))
        row = []
        for nibble in range(16):
            sign, bit2, bit1, bit0 = _NIBBLE_BITS[nibble]
            row.append(sign * (step_value * bit2 + step_value // 2 * bit1 + step_value // 4 * bit0 + step_value // 8))
        table.append(tuple(row))
    return tuple(table)


_DIFF = _difference_table()


def _reverse_nibbles(data: bytes) -> bytes:
    nibbles: list[int] = []
    for byte in data:
        nibbles.append(byte & 0x0F)
        nibbles.append(byte >> 4)
    nibbles.reverse()
    if len(nibbles) & 1:
        nibbles.append(0)
    return bytes(nibbles[index] | (nibbles[index + 1] << 4) for index in range(0, len(nibbles), 2))


def _decode_adpcm(data: bytes, output_bits: int) -> bytes:
    signal = -2
    step = 0
    mask = ~0 if output_bits >= 12 else ~3
    output = bytearray()
    for byte in data:
        for nibble in (byte & 0x0F, byte >> 4):
            difference = _DIFF[step][nibble]
            signal = ((difference << 8) + signal * 245) >> 8
            signal = max(-2048, min(2047, signal))
            step = max(0, min(48, step + _INDEX_SHIFT[nibble & 7]))
            value = ((signal & mask) >> 4) + 128
            output.append(max(0, min(255, value)))
    return bytes(output)


def _play_data(vgm: VgmFile, play: DacPlay) -> bytes:
    bank = vgm.data_banks.get(play.bank, b"")
    if not bank:
        return b""
    count = play.commands if play.commands > 0 else max(0, len(bank) - play.offset)
    if count <= 0:
        return b""
    if play.step <= 1 and play.step_base == 0:
        data = bytes(bank[play.offset:play.offset + count])
    else:
        data = bytearray()
        for index in range(count):
            offset = play.offset + index * play.step + play.step_base
            if not 0 <= offset < len(bank):
                break
            data.append(bank[offset])
        data = bytes(data)
    if play.reverse:
        data = _reverse_nibbles(data)
    return data


def _divider(clock: int, flags: int, byte_rate: int) -> int:
    header = _DIVIDERS[flags & 3]
    if byte_rate <= 0 or clock <= 0:
        return header
    return min(
        (1024, 768, 512),
        key=lambda div: abs(clock / div / 2 - byte_rate),
    )


def _sample_rate(clock: int, flags: int, byte_rate: int) -> tuple[int, int]:
    divider = _divider(clock, flags, byte_rate)
    return max(1, round(clock / divider)), divider


@dataclass(slots=True)
class _Body:
    raw: bytes
    pcm: bytes
    loop: bool
    rate: int
    target_start: int = 0
    voice_id: int = 0


def extract_okim6258(
    vgm: VgmFile,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    result = ExtractResult()
    plays = sorted(
        [play for play in vgm.dac_streams if play.chip_type == _OKIM6258_STREAM],
        key=lambda play: (play.sample, play.stream),
    )
    if not plays:
        if any(write.chip == "okim6258" for write in vgm.writes):
            result.warnings.append("OKIM6258 direct data-port playback is not yet transcoded; no sample tracks emitted")
        return result
    if any(write.chip == "segapcm" for write in vgm.writes):
        result.warnings.append("OKIM6258 samples were not transcoded because the source already uses SegaPCM")
        return result
    header = vgm.buf[0x94] if len(vgm.buf) > 0x94 else 0
    output_bits = 12 if header & 0x08 else 10
    clock = vgm.clock("okim6258", 0)
    bodies: dict[tuple[bytes, bool], _Body] = {}
    tracks: dict[int, Track] = {}
    cursor = 0
    over_budget = False
    for play in plays:
        raw = _play_data(vgm, play)
        if not raw:
            continue
        rate, _divider_value = _sample_rate(clock, header, play.rate)
        key = (raw, play.loop)
        body = bodies.get(key)
        if body is None:
            pcm = _decode_adpcm(raw, output_bits)
            if len(pcm) > 0x10000:
                result.warnings.append(
                    f"OKIM6258 body at sample {play.sample} is {len(pcm)} bytes; SegaPCM 64 KiB bank limit skipped it"
                )
                continue
            target_start = cursor
            if (target_start >> 16) != ((target_start + len(pcm) - 1) >> 16):
                target_start = (target_start + 0xFFFF) & ~0xFFFF
            if target_start + len(pcm) > 0x200000:
                over_budget = True
                break
            cursor = target_start + len(pcm)
            name = assets.add(
                "okim6258", pcm, "bin",
                {
                    "chip": "OKIM6258", "encoding": "okim6258-4bit-adpcm",
                    "target_encoding": "u8", "source_bytes": len(raw),
                    "sample_rate": rate, "output_bits": output_bits,
                },
            )
            definitions.append(pcm_data(assets.reference(name), "SPCM", 0, target_start, len(pcm)))
            loop_offset = target_start if play.loop else None
            voice = library.add(
                "pcm", ("okim6258", pcm, play.loop),
                pcm_set("{id}", "SPCM", 8000, target_start, target_start + len(pcm) - 1, loop_offset),
            )
            body = _Body(raw, pcm, play.loop, rate, target_start, voice.voice_id)
            bodies[key] = body
        frequency = max(1, min(255, round(rate * 32768 / SEGA_TARGET_CLOCK)))
        pitch = sega_target_pitch(frequency, SEGA_TARGET_CLOCK)
        natural_end = play.sample + math.ceil(len(body.pcm) * VGM_RATE / rate)
        if play.loop:
            end = play.stop_sample if play.stop_sample > play.sample else vgm.duration_samples
        else:
            end = natural_end
            if play.stop_sample > play.sample:
                end = min(end, play.stop_sample)
        end = max(play.sample + 1, min(vgm.duration_samples, end))
        if play.instance not in tracks:
            track = Track("segapcm", play.instance, 0, "Z01" if play.instance == 0 else "Z02", order + len(tracks))
            track.metadata.update(volume_max=127, initial_volume=127, pan_supported=True, pan_pair=True)
            tracks[play.instance] = track
        tracks[play.instance].notes.append(Note(
            play.sample, end, pitch, body.voice_id, 127, 3,
            tag="segapcm", sequence=play.sample,
        ))
    if over_budget:
        result.warnings.append("OKIM6258 transcoding exceeded the 2 MiB SegaPCM target image; later bodies were skipped")
    result.tracks = [track for track in tracks.values() if track.notes]
    result.samples = [
        SampleBody("segapcm", 0, body.target_start, body.pcm, "u8", body_id=body.voice_id,
                   rates=(body.rate,), loop_start=0 if body.loop else None)
        for body in bodies.values()
    ]
    result.stats.update({
        "okim6258_hits": len(plays),
        "okim6258_samples": len(bodies),
        "samples": len(bodies),
    })
    if result.tracks:
        result.warnings.append(
            f"OKIM6258 transcoded to SegaPCM: {len(plays)} hit(s), {len(bodies)} deduplicated sample(s)"
        )
    return result

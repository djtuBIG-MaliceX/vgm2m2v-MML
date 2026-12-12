"""Delta-T sample extraction and target data-block preparation."""

from __future__ import annotations

from dataclasses import dataclass

from ..assets import AssetContext, pcm_data, pcm_easy
from ..model import Note, RawWrite, SampleBody, SampleHit, Track
from ..pitch import TargetPitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes


_ADPCM_STEPS = (57, 57, 57, 57, 77, 102, 128, 153, 57, 57, 57, 57, 77, 102, 128, 153)


def _adpcm_step(xn: int, step: int, source: int) -> tuple[int, int, int]:
    dn = source - xn
    magnitude = min(7, (abs(dn) << 16) // (step << 14))
    nibble = magnitude | (8 if dn < 0 else 0)
    delta = (magnitude * 2 + 1) * step // 8
    xn = xn - delta if dn < 0 else xn + delta
    step = max(127, min(24576, _ADPCM_STEPS[nibble] * step // 64))
    return nibble, xn, step


def _encode_byte_input(data: bytes) -> bytes:
    xn, step, packed, high = 0, 127, 0, True
    output = bytearray()
    for value in data:
        nibble, xn, step = _adpcm_step(xn, step, (value - 128) << 8)
        if high:
            packed = nibble << 4
        else:
            output.append(packed | nibble)
        high = not high
    return bytes(output)


def _find_sixteen_bit(xn: int, step: int, nibble: int) -> int | None:
    negative = bool(nibble & 8)
    low, high = 0, 32768

    def at(distance: int) -> int:
        source = max(-32768, min(32767, xn - distance if negative else xn + distance))
        return _adpcm_step(xn, step, source)[0]

    while low < high:
        middle = (low + high) // 2
        if at(middle) >= nibble:
            high = middle
        else:
            low = middle + 1
    if at(low) == nibble:
        return max(-32768, min(32767, xn - low if negative else xn + low))
    return None


def _encode_sixteen_input(samples: list[int]) -> bytes:
    xn, step, packed, high = 0, 127, 0, True
    output = bytearray()
    for source in samples:
        nibble, xn, step = _adpcm_step(xn, step, source)
        if high:
            packed = nibble << 4
        else:
            output.append(packed | nibble)
        high = not high
    return bytes(output)


def adpcm_preimage(body: bytes) -> tuple[bytes, bool] | None:
    nibbles = [nibble for value in body for nibble in (value >> 4, value & 0x0F)]
    eight = bytearray()
    xn, step = 0, 127
    for wanted in nibbles:
        match = None
        for candidate in range(256):
            produced, next_xn, next_step = _adpcm_step(xn, step, (candidate - 128) << 8)
            if produced == wanted:
                match = (candidate, next_xn, next_step)
                break
        if match is None:
            break
        eight.append(match[0])
        xn, step = match[1], match[2]
    else:
        if _encode_byte_input(bytes(eight))[:len(body)] == body:
            return bytes(eight), False

    samples: list[int] = []
    xn, step = 0, 127
    for wanted in nibbles:
        source = _find_sixteen_bit(xn, step, wanted)
        if source is None:
            return None
        samples.append(source)
        _, xn, step = _adpcm_step(xn, step, source)
    raw = b"".join((sample & 0xFFFF).to_bytes(2, "little") for sample in samples)
    if _encode_sixteen_input(samples)[:len(body)] != body:
        return None
    return raw, True


@dataclass(slots=True)
class _DeltaHit:
    sample: int
    end: int
    start: int
    end_address: int
    rate: int
    loop: bool
    instance: int


def _memory(vgm: VgmFile, alias: str, instance: int) -> bytearray:
    slices = [item for item in vgm.rom_slices if item.chip == alias and item.instance == instance]
    if not slices:
        return bytearray()
    size = max(item.end for item in slices)
    memory = bytearray(size)
    for item in slices:
        memory[item.start:item.end] = item.data
    return memory


def _replay_external_memory(vgm: VgmFile, instance: int, memory: bytearray) -> bytearray:
    if not memory:
        memory = bytearray()
    registers = [0] * 16
    control2 = 0
    shift = 5
    start = end = 0
    now = 0
    port_state = 0
    for write in sorted_writes(vgm.writes, "ym2608", instance):
        if (write.reg & 0x100) == 0 or (write.reg & 0xFF) > 0x0F:
            continue
        reg, value = write.reg & 0x0F, write.val & 0xFF
        registers[reg] = value
        if reg == 0x00:
            port_state = value & (0x80 | 0x40 | 0x20 | 0x10 | 0x01)
            now = start << 1 if port_state & 0x20 else 0
        elif reg == 0x01:
            if (value & 3) != (control2 & 3):
                shift = 2 if (value & 3) == 0 else 5
                start = ((registers[3] << 8) | registers[2]) << shift
                end = (((registers[5] << 8) | registers[4]) << shift) | ((1 << shift) - 1)
            control2 = value
        elif reg in (0x02, 0x03):
            start = ((registers[3] << 8) | registers[2]) << shift
        elif reg in (0x04, 0x05):
            end = (((registers[5] << 8) | registers[4]) << shift) | ((1 << shift) - 1)
        elif reg == 0x08 and (port_state & 0xE0) == 0x60:
            index = now >> 1
            if index >= len(memory):
                memory.extend(b"\x00" * (index - len(memory) + 1))
            memory[index] = value
            now += 2
    return memory


def _deltat_state(vgm: VgmFile, instance: int) -> tuple[list[_DeltaHit], bytearray, list[str]]:
    warnings: list[str] = []
    memory = _replay_external_memory(vgm, instance, _memory(vgm, "ym2608_deltat", instance))
    registers = [0] * 16
    shift = 5
    control2 = 0
    start = end = rate = 0
    volume = 0xFF
    pan = 3
    active: _DeltaHit | None = None
    hits: list[_DeltaHit] = []

    def close(at: int) -> None:
        nonlocal active
        if active is not None:
            active.end = at
            hits.append(active)
            active = None

    for write in sorted_writes(vgm.writes, "ym2608", instance):
        if (write.reg & 0x100) == 0 or (write.reg & 0xFF) > 0x0F:
            continue
        reg, value, sample = write.reg & 0x0F, write.val & 0xFF, write.sample
        registers[reg] = value
        if reg == 0x00:
            start_bit, reset = bool(value & 0x80), bool(value & 0x01)
            if active is not None and (not start_bit or reset):
                close(sample)
                continue
            if start_bit and not reset:
                close(sample)
                low = start << shift
                high = (end << shift) | ((1 << shift) - 1)
                if high < low:
                    high = low + ((1 << shift) - 1)
                active = _DeltaHit(sample, vgm.total_samples, low, high, rate, bool(value & 0x10), instance)
            continue
        elif reg == 0x01:
            new_shift = 2 if (value & 3) == 0 else 5
            if new_shift != shift:
                shift = new_shift
                start = ((registers[3] << 8) | registers[2])
                end = (registers[5] << 8) | registers[4]
            control2 = value
            pan = (value >> 6) & 3
        elif reg in (0x02, 0x03):
            start = (registers[3] << 8) | registers[2]
        elif reg in (0x04, 0x05):
            end = (registers[5] << 8) | registers[4]
        elif reg == 0x09:
            rate = (rate & 0xFF00) | value
        elif reg == 0x0A:
            rate = (rate & 0x00FF) | (value << 8)
        elif reg == 0x0B:
            volume = value
        if active is not None and rate == 0 and sample - active.sample > 64:
            close(sample)
    close(vgm.duration_samples)
    hits = [hit for hit in hits if hit.rate]
    for hit in hits:
        if hit.start >= hit.end_address:
            warnings.append(f"YM2608[{instance}] ADPCM-B range ${hit.start:06X}-${hit.end_address:06X} is empty")
        elif hit.end_address >= len(memory):
            warnings.append(
                f"YM2608[{instance}] ADPCM-B range ${hit.start:06X}-${hit.end_address:06X} is outside the available delta-T memory"
            )
    return hits, memory, warnings


def extract_opna_deltat(
    vgm: VgmFile,
    instance: int,
    order: int,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    writes = [write for write in vgm.writes if write.chip == "ym2608" and write.instance == instance and (write.reg & 0x100)]
    result = ExtractResult()
    if not writes:
        return result
    hits, memory, warnings = _deltat_state(vgm, instance)
    result.warnings.extend(warnings)
    if not hits:
        return result
    source_clock = vgm.clock("ym2608", instance)
    target_clock = 7_987_200
    prefix = "P" if instance == 0 else "Ps"
    track = Track("ym2608_deltat", instance, 18, f"{prefix}19", order)
    track.metadata.update(volume_max=31, initial_volume=31, pan_supported=False)
    uploaded: dict[tuple[int, int], SampleBody] = {}
    skip_controls: set[tuple[int, int]] = set()
    source_start = source_end = 0
    shift = 5
    control2 = 0
    rate_registers = [0, 0]
    for write in sorted_writes(vgm.writes, "ym2608", instance):
        if (write.reg & 0x100) == 0 or (write.reg & 0xFF) > 0x0F:
            continue
        reg, value, sample, sequence = write.reg & 0x0F, write.val & 0xFF, write.sample, write.sequence
        if reg == 0x01:
            new_shift = 2 if (value & 3) == 0 else 5
            if new_shift != shift:
                shift = new_shift
                source_start = 0
                source_end = 0
            control2 = value
            track.raw_writes.append(RawWrite(sample, 0x01, value, sequence))
        elif reg == 0x02:
            source_start = (source_start & 0xFF00) | value
            track.raw_writes.append(RawWrite(sample, 0x02, value, sequence))
        elif reg == 0x03:
            source_start = (source_start & 0x00FF) | (value << 8)
            track.raw_writes.append(RawWrite(sample, 0x03, value, sequence))
        elif reg == 0x04:
            source_end = (source_end & 0xFF00) | value
            track.raw_writes.append(RawWrite(sample, 0x04, value, sequence))
        elif reg == 0x05:
            source_end = (source_end & 0x00FF) | (value << 8)
            track.raw_writes.append(RawWrite(sample, 0x05, value, sequence))
        elif reg in (0x09, 0x0A):
            rate_registers[reg - 0x09] = value
            rate = rate_registers[1] << 8 | rate_registers[0]
            adjusted = max(0, min(0xFFFF, round(rate * target_clock / source_clock)))
            track.raw_writes.append(RawWrite(sample, 0x09, adjusted & 0xFF, sequence))
            track.raw_writes.append(RawWrite(sample, 0x0A, adjusted >> 8, sequence))
        elif reg == 0x0B:
            track.raw_writes.append(RawWrite(sample, 0x0B, value, sequence))
        elif reg == 0x00:
            start_bit = bool(value & 0x80)
            if start_bit and not (value & 0x01):
                low = source_start << shift
                high = (source_end << shift) | ((1 << shift) - 1)
                valid = 0 <= low < high < len(memory)
                if valid and (low, high) not in uploaded:
                    data = bytes(memory[low:high + 1])
                    name = assets.add(
                        f"opna-adpcm-{instance}-{low:06x}", data, "bin",
                        {
                            "chip": "ym2608",
                            "instance": instance,
                            "source_start": low,
                            "source_end": high,
                            "target_start": low,
                            "encoding": "adpcm-b",
                            "loop": bool(value & 0x10),
                        },
                    )
                    body = SampleBody("ym2608", instance, low, data, "adpcm-b", loop_start=low if value & 0x10 else None)
                    body.target_start = low
                    body.target_end = high
                    body.metadata["asset"] = name
                    uploaded[(low, high)] = body
                    definitions.append(pcm_data(assets.reference(name), "OPNA" if instance == 0 else "OPNASecondary", 0, low, len(data)))
                if not valid:
                    skip_controls.add((sample, sequence))
            if (sample, sequence) not in skip_controls:
                track.raw_writes.append(RawWrite(sample, 0x00, value, sequence))
    track.raw_writes.sort(key=lambda item: (item.sample, item.sequence))
    bodies = list(uploaded.values())
    for body in bodies:
        body.body_id = None
    result.tracks = [track]
    result.tracks[0].order = order
    result.stats["deltat_hits"] = len(hits)
    result.stats["deltat_bodies"] = len(bodies)
    result.stats["samples"] = len(bodies)
    result.stats["deltat_missing"] = len(skip_controls)
    result.samples = list(bodies)
    if source_clock != target_clock:
        result.warnings.append(f"YM2608[{instance}] ADPCM-B delta rates compensated from {source_clock} Hz to {target_clock} Hz")
    return result


def extract_ym2612_dac(
    vgm: VgmFile,
    instance: int,
    library: VoiceLibrary,
    assets: AssetContext,
) -> ExtractResult:
    result = ExtractResult()
    writes = [write for write in vgm.writes if write.chip == "ym2612" and write.instance == instance]
    if not writes:
        return result
    runs: list[list[object]] = []
    current: list[object] = []
    enabled = False
    previous = -1

    def flush() -> None:
        nonlocal current
        if current:
            runs.append(current)
            current = []

    for write in writes:
        reg, value, sample = write.reg & 0xFF, write.val & 0xFF, write.sample
        if not (write.reg & 0x100) and reg == 0x2B:
            new_enabled = bool(value & 0x80)
            if enabled and not new_enabled:
                flush()
            enabled = new_enabled
            continue
        if write.reg != 0x2A or not enabled:
            continue
        if current and sample - previous > 512:
            flush()
        current.append(write)
        previous = sample
    flush()
    if not runs:
        return result
    prefix = "F" if instance == 0 else "Fs"
    track = Track("ym2612", instance, 5, f"{prefix}6", 0)
    track.metadata.update(volume_max=127, initial_volume=127, initial_pan=2, pan_supported=False)
    bodies: dict[tuple[int, bytes, int], SampleBody] = {}
    accepted = 0
    for run in runs:
        first, last = run[0].sample, run[-1].sample
        span = last - first
        data = bytes(write.val & 0xFF for write in run)
        if len(data) < 2:
            continue
        peak = max(max(value, 256 - value) if value & 0x80 else value for value in data)
        if peak <= 2 or not any(value != data[0] for value in data[1:]):
            continue
        rate = 44_100 if span <= 0 else max(1, min(192_000, round((len(data) - 1) * 44_100 / span)))
        key = (instance, data, rate)
        body = bodies.get(key)
        if body is None:
            name = assets.add(
                f"ym2612-dac-{instance}",
                data,
                "bin",
                {
                    "chip": "ym2612",
                    "instance": instance,
                    "source_start": first,
                    "source_end": last,
                    "encoding": "u8-dac",
                    "rate": rate,
                },
            )
            reference = assets.reference(name)
            voice = library.add(
                "pcm",
                ("ym2612", instance, data, rate),
                pcm_easy("{id}", reference, rate, 100, "" if instance == 0 else "OPN2Secondary"),
            )
            body = SampleBody(
                "ym2612", instance, first, data, "u8-dac",
                rates=(rate,), body_id=voice.voice_id, asset_name=name,
            )
            body.target_start = voice.voice_id
            bodies[key] = body
        duration = round(len(data) * 44_100 / rate)
        end = min(vgm.duration_samples, first + max(1, duration))
        hit = SampleHit(first, end, body, rate)
        note = Note(
            first, end, TargetPitch(4, 0, 0, None), None, 127, 2,
            sample_hit=hit, tag="dac", sequence=run[0].sequence,
        )
        note.end_sequence = run[-1].sequence
        track.notes.append(note)
        accepted += 1
    if not track.notes:
        return result
    result.tracks = [track]
    result.samples = list(bodies.values())
    result.stats.update(dac_runs=accepted, dac_bodies=len(bodies), samples=len(bodies))
    return result

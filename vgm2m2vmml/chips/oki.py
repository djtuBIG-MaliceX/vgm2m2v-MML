"""OKIM6258 and OKIM6295 sample transcoding to mml2vgm SegaPCM playback."""

from __future__ import annotations

from dataclasses import dataclass
import math

from ..assets import AssetContext, pcm_data, pcm_set
from ..model import Note, SampleBody, Track
from ..pitch import SEGA_TARGET_CLOCK, sega_target_pitch
from ..vgm import VGM_RATE, DacPlay, VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

_OKIM6258_STREAM = 0x17
_DIVIDERS = (1024, 768, 512, 512)
_INDEX_SHIFT = (-1, -1, -1, -1, 2, 4, 6, 8)
_NIBBLE_BITS = (
    (1, 0, 0, 0), (1, 0, 0, 1), (1, 0, 1, 0), (1, 0, 1, 1),
    (1, 1, 0, 0), (1, 1, 0, 1), (1, 1, 1, 0), (1, 1, 1, 1),
    (-1, 0, 0, 0), (-1, 0, 0, 1), (-1, 0, 1, 0), (-1, 0, 1, 1),
    (-1, 1, 0, 0), (-1, 1, 0, 1), (-1, 1, 1, 0), (-1, 1, 1, 1),
)
_OKIM6295_VOLUME = (0x20, 0x16, 0x10, 0x0B, 0x08, 0x06, 0x04, 0x03, 0x02, 0, 0, 0, 0, 0, 0, 0)
_OKIM6295_DIVISORS = (165, 132)
_SEGA_VOICES = 16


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


def _decode_okim6258(data: bytes, output_bits: int) -> bytes:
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


def _decode_okim6295(data: bytes) -> bytes:
    signal = -2
    step = 0
    output = bytearray()
    for byte in data:
        for nibble in (byte >> 4, byte & 0x0F):
            signal += _DIFF[step][nibble]
            signal = max(-2048, min(2047, signal))
            step = max(0, min(48, step + _INDEX_SHIFT[nibble & 7]))
            output.append(max(0, min(255, (signal >> 4) + 128)))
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
    target_start: int
    voice_id: int
    sample: SampleBody


class _SegaPacker:
    """One target SegaPCM image shared by all transcoded OKIM chips."""

    def __init__(self, library: VoiceLibrary, assets: AssetContext, definitions: list[str]) -> None:
        self.library = library
        self.assets = assets
        self.definitions = definitions
        self.bodies: dict[tuple, _Body] = {}
        self.samples: list[SampleBody] = []
        self.cursor = 0
        self.next_voice = 0
        self.over_budget = False

    def allocate_voice(self, warnings: list[str]) -> int | None:
        if self.next_voice >= _SEGA_VOICES:
            warnings.append("OKIM transcoding needs more than 16 SegaPCM voices; later voices skipped")
            return None
        voice = self.next_voice
        self.next_voice += 1
        return voice

    def add(
        self,
        key: tuple,
        raw: bytes,
        pcm: bytes,
        *,
        loop: bool,
        rate: int,
        stem: str,
        metadata: dict,
        warnings: list[str],
    ) -> _Body | None:
        cached = self.bodies.get(key)
        if cached is not None:
            return cached
        if not pcm:
            warnings.append(f"{stem.upper()} empty sample body skipped")
            return None
        if len(pcm) > 0x10000:
            warnings.append(
                f"{stem.upper()} body is {len(pcm)} bytes; SegaPCM 64 KiB bank limit skipped it"
            )
            return None
        target_start = self.cursor
        if (target_start >> 16) != ((target_start + len(pcm) - 1) >> 16):
            target_start = (target_start + 0xFFFF) & ~0xFFFF
        if target_start + len(pcm) > 0x200000:
            if not self.over_budget:
                warnings.append("OKIM transcoding exceeded the 2 MiB SegaPCM target image; later bodies were skipped")
            self.over_budget = True
            return None
        self.cursor = target_start + len(pcm)
        name = self.assets.add(
            stem, pcm, "bin",
            {
                **metadata,
                "target_encoding": "u8",
                "source_bytes": len(raw),
                "sample_rate": rate,
                "target_start": target_start,
            },
        )
        reference = self.assets.reference(name)
        for offset in range(0, len(pcm), 0x10000):
            length = min(0x10000, len(pcm) - offset)
            self.definitions.append(
                pcm_data(reference, "SPCM", offset, target_start + offset, length)
            )
        body_voice = self.library.add(
            "pcm", key,
            pcm_set(
                "{id}", "SPCM", 8000, target_start, target_start + len(pcm) - 1,
                target_start if loop else None,
            ),
        )
        sample = SampleBody(
            "segapcm", 0, target_start, pcm, "u8",
            body_id=body_voice.voice_id,
            rates=(rate,),
            loop_start=0 if loop else None,
            loop_end=len(pcm) if loop else None,
        )
        self.samples.append(sample)
        body = _Body(raw, pcm, loop, rate, target_start, body_voice.voice_id, sample)
        self.bodies[key] = body
        return body


def _sega_frequency(rate: int) -> int:
    return max(1, min(255, round(rate * 32768 / SEGA_TARGET_CLOCK)))


def _sega_note(vgm: VgmFile, sample: int, end: int, body: _Body, rate: int, gain: int, sequence: int) -> Note:
    return Note(
        sample, max(sample + 1, min(vgm.duration_samples, end)),
        sega_target_pitch(_sega_frequency(rate), SEGA_TARGET_CLOCK),
        body.voice_id, gain, 3, tag="segapcm", sequence=sequence,
    )


def _new_track(
    packer: _SegaPacker,
    tracks: dict[tuple[int, int], Track],
    instance: int,
    source_voice: int,
    order: int,
    warnings: list[str],
) -> Track | None:
    key = (instance, source_voice)
    track = tracks.get(key)
    if track is not None:
        return track
    target_voice = packer.allocate_voice(warnings)
    if target_voice is None:
        return None
    track = Track("segapcm", instance, target_voice, f"Z{target_voice + 1:02d}", order + len(tracks))
    track.metadata.update(
        volume_max=127, initial_volume=127, pan_supported=True, pan_pair=True,
        source_chip="okim", source_voice=source_voice,
    )
    tracks[key] = track
    return track


def _extract_okim6258(
    vgm: VgmFile,
    order: int,
    packer: _SegaPacker,
    warnings: list[str],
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
    header = vgm.buf[0x94] if len(vgm.buf) > 0x94 else 0
    output_bits = 12 if header & 0x08 else 10
    clock = vgm.clock("okim6258", 0)
    tracks: dict[tuple[int, int], Track] = {}
    emitted = 0
    for play in plays:
        raw = _play_data(vgm, play)
        if not raw:
            continue
        rate, _divider_value = _sample_rate(clock, header, play.rate)
        body = packer.add(
            ("okim6258", raw, play.loop), raw, _decode_okim6258(raw, output_bits),
            loop=play.loop, rate=rate, stem="okim6258",
            metadata={
                "chip": "OKIM6258", "encoding": "okim6258-4bit-adpcm",
                "source_instance": play.instance, "output_bits": output_bits,
            },
            warnings=warnings,
        )
        if body is None:
            continue
        track = _new_track(packer, tracks, play.instance, play.instance, order, warnings)
        if track is None:
            continue
        natural_end = play.sample + math.ceil(len(body.pcm) * VGM_RATE / rate)
        if play.loop:
            end = play.stop_sample if play.stop_sample > play.sample else vgm.duration_samples
        else:
            end = natural_end
            if play.stop_sample > play.sample:
                end = min(end, play.stop_sample)
        track.notes.append(_sega_note(vgm, play.sample, end, body, rate, 127, play.sample))
        emitted += 1
    result.tracks = [track for track in tracks.values() if track.notes]
    result.stats.update({
        "okim6258_hits": emitted,
        "okim6258_samples": sum(1 for key in packer.bodies if key[0] == "okim6258"),
    })
    if result.tracks:
        warnings.append(
            f"OKIM6258 transcoded to SegaPCM: {emitted} hit(s), "
            f"{sum(1 for key in packer.bodies if key[0] == 'okim6258')} deduplicated sample(s)"
        )
    return result


def _assemble_okim6295_rom(vgm: VgmFile, instance: int) -> tuple[bytearray, bytearray]:
    slices = [item for item in vgm.rom_slices if item.chip == "okim6295" and item.instance == instance]
    if not slices:
        return bytearray(), bytearray()
    size = max(max((item.rom_size for item in slices), default=0), max(item.end for item in slices))
    memory = bytearray(size)
    covered = bytearray(size)
    for item in slices:
        start = min(size, item.start)
        end = min(size, item.start + len(item.data))
        memory[start:end] = item.data[:end - start]
        covered[start:end] = b"\x01" * (end - start)
    return memory, covered


def _okim6295_physical(addr: int, mode: int, banks: list[int], bank_offset: int) -> int:
    addr &= 0x3FFFF
    if mode:
        if addr < 0x400 and mode & 0x80:
            return (banks[(addr >> 8) & 3] << 16) | (addr & 0x3FF)
        return (banks[(addr >> 16) & 3] << 16) | (addr & 0xFFFF)
    return bank_offset | addr


def _read_okim6295(memory: bytearray, covered: bytearray, addr: int, mode: int, banks: list[int], bank_offset: int) -> int | None:
    physical = _okim6295_physical(addr, mode, banks, bank_offset)
    if physical >= len(memory) or not covered[physical]:
        return None
    return memory[physical]


def _window_changes(active_ranges: list[tuple[int, int] | None], bank: int) -> bool:
    for item in active_ranges:
        if item is None:
            continue
        start, stop = item
        if any(window & 3 == bank for window in range(start >> 16, (stop >> 16) + 1)):
            return True
    return False


def _extract_okim6295(
    vgm: VgmFile,
    order: int,
    packer: _SegaPacker,
    warnings: list[str],
) -> ExtractResult:
    result = ExtractResult()
    instances = sorted({
        write.instance for write in vgm.writes if write.chip == "okim6295"
    } | {
        item.instance for item in vgm.rom_slices if item.chip == "okim6295" and item.data
    })
    if not instances:
        return result
    tracks: dict[tuple[int, int], Track] = {}
    total_hits = 0
    invalid = missing = dynamic_bank = busy = 0
    for instance in instances:
        memory, covered = _assemble_okim6295_rom(vgm, instance)
        raw_clock = (
            vgm.raw_clocks.get("okim6295", 0) if instance == 0
            else vgm.extra_clocks.get(0x17, vgm.raw_clocks.get("okim6295", 0))
        )
        clock = raw_clock & 0x3FFFFFFF
        pin7 = bool(raw_clock & 0x80000000)
        if not clock:
            clock = 1_056_000
            warnings.append(f"OKIM6295[{instance}] clock missing; using {clock}")
        if not memory:
            warnings.append(f"OKIM6295[{instance}] no ROM block; sample hits skipped")
        mode = 0
        banks = [0, 0, 0, 0]
        bank_offset = 0
        latch: int | None = None
        active: list[Note | None] = [None] * 4
        active_ranges: list[tuple[int, int] | None] = [None] * 4
        clock_buffer = bytearray(4)
        rate = max(1, round(clock / _OKIM6295_DIVISORS[1 if pin7 else 0]))
        for write in sorted_writes(vgm.writes, "okim6295", instance):
            while True:
                expired = False
                for voice, note in enumerate(active):
                    if note is not None and write.sample >= note.end:
                        active[voice] = None
                        active_ranges[voice] = None
                        expired = True
                if not expired:
                    break
            reg, value = write.reg, write.val
            if reg == 0x0E:
                mode = value
                continue
            if reg == 0x0F:
                bank_offset = value << 18
                continue
            if 0x10 <= reg <= 0x13:
                bank = reg - 0x10
                if mode and banks[bank] != value and _window_changes(active_ranges, bank):
                    dynamic_bank += 1
                banks[bank] = value
                continue
            if reg in (0x08, 0x09, 0x0A, 0x0B):
                clock_buffer[reg & 3] = value
                if reg == 0x0B:
                    configured = int.from_bytes(clock_buffer, "little")
                    if configured:
                        clock = configured
                        rate = max(1, round(clock / _OKIM6295_DIVISORS[1 if pin7 else 0]))
                continue
            if reg == 0x0C:
                pin7 = bool(value)
                rate = max(1, round(clock / _OKIM6295_DIVISORS[1 if pin7 else 0]))
                continue
            if reg != 0:
                continue
            if latch is not None:
                phrase = latch
                latch = None
                voice_mask = (value >> 4) & 0x0F
                volume = _OKIM6295_VOLUME[value & 0x0F]
                header = [
                    _read_okim6295(memory, covered, phrase * 8 + index, mode, banks, bank_offset)
                    for index in range(6)
                ]
                if any(byte is None for byte in header):
                    invalid += 1
                    continue
                start = ((header[0] << 16) | (header[1] << 8) | header[2]) & 0x3FFFF
                stop = ((header[3] << 16) | (header[4] << 8) | header[5]) & 0x3FFFF
                if start >= stop:
                    invalid += 1
                    continue
                data: list[int] = []
                valid = True
                for address in range(start, stop + 1):
                    byte = _read_okim6295(memory, covered, address, mode, banks, bank_offset)
                    if byte is None:
                        missing += 1
                        valid = False
                        break
                    data.append(byte)
                if not valid:
                    continue
                raw = bytes(data)
                pcm = _decode_okim6295(raw)
                body = packer.add(
                    ("okim6295", pcm, False), raw, pcm,
                    loop=False, rate=rate, stem="okim6295",
                    metadata={
                        "chip": "OKIM6295", "encoding": "okim6295-4bit-adpcm",
                        "source_instance": instance, "phrase": phrase,
                        "phrase_start": start, "phrase_stop": stop,
                        "nmk112_mode": mode, "pin7": int(pin7),
                    },
                    warnings=warnings,
                )
                if body is None:
                    continue
                gain = round(volume / 0x20 * 127)
                for voice in range(4):
                    if not voice_mask & (1 << voice):
                        continue
                    if active[voice] is not None:
                        busy += 1
                        continue
                    track = _new_track(packer, tracks, instance, voice, order, warnings)
                    if track is None:
                        continue
                    duration = math.ceil(2 * len(raw) * VGM_RATE / rate)
                    note = _sega_note(vgm, write.sample, write.sample + duration, body, rate, gain, write.sequence)
                    active[voice] = note
                    active_ranges[voice] = (start, stop)
                    track.notes.append(note)
                    total_hits += 1
                continue
            if value & 0x80:
                latch = value & 0x7F
                continue
            for voice in range(4):
                if (value >> (3 + voice)) & 1:
                    note = active[voice]
                    if note is not None:
                        note.end = max(note.start + 1, min(note.end, write.sample))
                        active[voice] = None
                        active_ranges[voice] = None
    result.tracks = [track for track in tracks.values() if track.notes]
    result.stats.update({
        "okim6295_hits": total_hits,
        "okim6295_samples": sum(1 for key in packer.bodies if key[0] == "okim6295"),
    })
    if invalid:
        warnings.append(f"OKIM6295 skipped {invalid} invalid or unreadable phrase header(s)")
    if missing:
        warnings.append(f"OKIM6295 skipped phrase data missing from ROM")
    if busy:
        warnings.append(f"OKIM6295 ignored {busy} retrigger(s) on voices already playing")
    if dynamic_bank:
        warnings.append(
            "OKIM6295 NMK112 banks changed while a phrase was active; source bytes use the trigger-time mapping"
        )
    if result.tracks:
        warnings.append(
            f"OKIM6295 transcoded to SegaPCM: {total_hits} hit(s), "
            f"{sum(1 for key in packer.bodies if key[0] == 'okim6295')} deduplicated sample(s)"
        )
    return result


def _merge(result: ExtractResult, part: ExtractResult) -> None:
    result.tracks.extend(part.tracks)
    result.warnings.extend(part.warnings)
    result.samples.extend(part.samples)
    for key, value in part.stats.items():
        result.stats[key] = result.stats.get(key, 0) + value if isinstance(value, int) else value


def extract_okim(
    vgm: VgmFile,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    result = ExtractResult()
    wants_6258 = any(play.chip_type == _OKIM6258_STREAM for play in vgm.dac_streams) or any(
        write.chip == "okim6258" for write in vgm.writes
    )
    wants_6295 = any(write.chip == "okim6295" for write in vgm.writes) or any(
        item.chip == "okim6295" for item in vgm.rom_slices
    )
    if not wants_6258 and not wants_6295:
        return result
    if any(write.chip == "segapcm" for write in vgm.writes):
        result.warnings.append("OKIM samples were not transcoded because the source already uses SegaPCM")
        return result
    packer = _SegaPacker(library, assets, definitions)
    if wants_6258:
        part = _extract_okim6258(vgm, order, packer, result.warnings)
        _merge(result, part)
    if wants_6295:
        part = _extract_okim6295(vgm, order + len(result.tracks), packer, result.warnings)
        _merge(result, part)
    result.samples = packer.samples
    if result.tracks:
        result.stats["samples"] = len(packer.samples)
    return result


def extract_okim6258(
    vgm: VgmFile,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    warnings: list[str] = []
    packer = _SegaPacker(library, assets, definitions)
    result = _extract_okim6258(vgm, order, packer, warnings)
    result.warnings = warnings + result.warnings
    result.samples = packer.samples
    return result


def extract_okim6295(
    vgm: VgmFile,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    warnings: list[str] = []
    packer = _SegaPacker(library, assets, definitions)
    result = _extract_okim6295(vgm, order, packer, warnings)
    result.warnings = warnings + result.warnings
    result.samples = packer.samples
    return result

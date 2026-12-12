"""SegaPCM extraction, target packing and PI playback."""

from __future__ import annotations

from dataclasses import dataclass

from ..assets import AssetContext, pcm_data, pcm_set
from ..model import Note, SampleBody, Track
from ..pitch import sega_target_pitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary

SEGA_VOICES = 16
SEGA_TARGET_CLOCK = 4_026_987


@dataclass(slots=True)
class _Voice:
    addr: int = 0xFFFF00
    loop: int = 0xFFFF
    end: int = 0xFF
    freq: int = 0xFF
    left: int = 0xFF
    right: int = 0xFF
    control: int = 0xFF


@dataclass(slots=True)
class _Hit:
    begin: int
    finish: int
    start: int
    end: int
    loop: int | None
    freq: int
    left: int
    right: int
    looped: bool
    voice: int


def _memory(vgm: VgmFile, instance: int) -> bytearray:
    items = [item for item in vgm.rom_slices if item.chip == "segapcm" and item.instance == instance]
    if not items:
        return bytearray()
    memory = bytearray(max(item.end for item in items))
    for item in items:
        memory[item.start:item.end] = item.data
    return memory


def _bankmask(shift: int, mask: int) -> int:
    mask = mask & 0xFF or 0x70
    return mask & (0x1FFFFF >> shift if shift < 21 else 0)


def extract_segapcm(
    vgm: VgmFile,
    instance: int,
    order: int,
    library: VoiceLibrary,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    wants = [
        write for write in vgm.writes
        if write.chip == "segapcm" and write.instance == instance
    ]
    result = ExtractResult()
    if not wants:
        return result
    memory = _memory(vgm, instance)
    clock = vgm.clock("segapcm", instance)
    shift = int(vgm.chip_flags.get("segapcm_bankshift", 0)) & 0xFF
    mask = _bankmask(shift, int(vgm.chip_flags.get("segapcm_bankmask", 0)))
    voices = [_Voice() for _ in range(SEGA_VOICES)]
    active: list[_Hit | None] = [None] * SEGA_VOICES
    hits: list[_Hit] = []
    groups: list[list[object]] = []
    for write in wants:
        if groups and write.sample - groups[-1][-1].sample > 4:
            groups.append([write])
        elif groups:
            groups[-1].append(write)
        else:
            groups.append([write])

    def close(voice: int, sample: int) -> None:
        hit = active[voice]
        if hit is not None:
            hit.finish = sample
            hits.append(hit)
            active[voice] = None

    for group in groups:
        first, last = group[0].sample, group[-1].sample
        states: list[tuple[int, _Voice]] = []
        for write in group:
            off, value = write.reg & 0x7FF, write.val & 0xFF
            voice = (off >> 3) & 0x0F
            register = (off & 7) | (off & 0x80)
            state = voices[voice]
            if register in (0x84, 0x85):
                bit = 8 if register == 0x84 else 16
                state.addr = (state.addr & ~(0xFF << bit)) | (value << bit)
            elif register == 0x86:
                old = state.control
                state.control = value
                if not (old & 1) and (value & 1):
                    close(voice, first)
                elif (old & 1) and not (value & 1):
                    close(voice, first)
            elif register == 0x02:
                state.left = value & 0x7F
            elif register == 0x03:
                state.right = value & 0x7F
            elif register == 0x04:
                state.loop = (state.loop & 0xFF00) | value
            elif register == 0x05:
                state.loop = (state.loop & 0x00FF) | (value << 8)
            elif register == 0x06:
                state.end = value
            elif register == 0x07:
                state.freq = value
            states.append((voice, state))
        for voice, state in {voice: state for voice, state in states}.items():
            if state.control & 1:
                continue
            window = (state.addr >> 8) & 0xFFFF
            bank = (state.control & mask) << shift
            start = bank | window
            stop = (state.end + 1) & 0xFF
            end = bank + (stop << 8) if stop else bank | 0xFFFF
            if end <= start:
                end = start + 2
            loop = None
            looped = not (state.control & 2)
            if looped and window <= state.loop < ((stop << 8) or 0x10000):
                loop = start + (state.loop - window)
            previous = active[voice]
            if previous is None or previous.start != start or previous.looped != looped:
                close(voice, first)
                active[voice] = _Hit(first, vgm.duration_samples, start, end, loop, state.freq, state.left, state.right, looped, voice)
            else:
                previous.freq = state.freq
                previous.left, previous.right = state.left, state.right
        if not any(not state.control & 1 for _voice, state in states):
            for voice, _state in states:
                close(voice, last)
    for voice in range(SEGA_VOICES):
        close(voice, vgm.duration_samples)
    if not memory:
        result.warnings.append(f"SEGAPCM[{instance}] no ROM block (0x80); sample playback skipped")
        return result
    if not hits:
        return result
    prefix = "Z" if instance == 0 else "Zs"
    tracks = [Track("segapcm", instance, voice, f"{prefix}{voice + 1:02d}", order + voice) for voice in range(SEGA_VOICES)]
    for track in tracks:
        track.metadata.update(volume_max=127, initial_volume=127, pan_supported=True, pan_pair=True)
    bodies: dict[tuple[int, int, int | None], SampleBody] = {}
    target_cursor = 0
    over_budget = False

    def make_body(raw: bytes, source_start: int, loop_offset: int | None) -> SampleBody:
        nonlocal target_cursor
        key = (source_start, len(raw), loop_offset)
        body = bodies.get(key)
        if body is not None:
            return body
        target_start = target_cursor
        if (target_start >> 16) != ((target_start + len(raw) - 1) >> 16):
            target_start = (target_start + 0xFFFF) & ~0xFFFF
        if target_start + len(raw) > 0x200000:
            raise MemoryError
        target_cursor = target_start + len(raw)
        name = assets.add(
            f"segapcm-{instance}-{source_start:06x}",
            raw,
            "bin",
            {
                "chip": "segapcm",
                "instance": instance,
                "source_start": source_start,
                "target_start": target_start,
                "bytes": len(raw),
            },
        )
        definitions.append(pcm_data(
            assets.reference(name), "SPCM" if instance == 0 else "SPCMSecondary",
            0, target_start, len(raw),
        ))
        voice = library.add(
            "pcm",
            ("segapcm", instance, raw, loop_offset),
            pcm_set(
                "{id}", "SPCM" if instance == 0 else "SPCMSecondary", 8000,
                target_start, target_start + len(raw) - 1,
                None if loop_offset is None else target_start + loop_offset,
            ),
        )
        body = SampleBody(
            "segapcm", instance, source_start, raw, "u8",
            loop_start=loop_offset, body_id=voice.voice_id,
            rates=(0,),
        )
        body.target_start = target_start
        body.target_end = target_start + len(raw) - 1
        bodies[key] = body
        return body

    for hit in hits:
        if hit.start >= len(memory) or hit.end <= hit.start:
            result.warnings.append(f"SEGAPCM[{instance}] voice range ${hit.start:06X}-${hit.end:06X} is outside ROM")
            continue
        end = min(hit.end, len(memory))
        raw = bytes(memory[hit.start:end])
        if not raw:
            continue
        loop_offset = None
        if hit.loop is not None and hit.start <= hit.loop < hit.start + len(raw):
            loop_offset = hit.loop - hit.start
        pitch = sega_target_pitch(hit.freq, clock)
        gain = max(hit.left, hit.right)
        pan = 3 if hit.left and hit.right else 2 if hit.left else 1 if hit.right else 0
        try:
            if len(raw) <= 0x10000:
                body = make_body(raw, hit.start, loop_offset)
                body.rates = (round(clock * hit.freq / 32768),)
                tracks[hit.voice].notes.append(Note(
                    hit.begin, max(hit.begin + 1, hit.finish), pitch,
                    body.body_id, min(127, gain), pan, tag="segapcm", sequence=hit.begin,
                ))
                continue
            byte_rate = max(1.0, clock * hit.freq / 32768.0)
            position = 0
            time = hit.begin
            while position < len(raw) and time < hit.finish:
                stop = min(len(raw), position + 0x10000)
                chunk = raw[position:stop]
                body = make_body(chunk, hit.start + position, None)
                body.rates = (round(byte_rate),)
                duration = max(1, round(len(chunk) * 44_100 / byte_rate))
                following = min(hit.finish, time + duration)
                tracks[hit.voice].notes.append(Note(
                    time, following, pitch, body.body_id,
                    min(127, gain), pan, tag="segapcm", sequence=time,
                ))
                time = following
                position = stop
                if position >= len(raw):
                    if loop_offset is None:
                        break
                    position = loop_offset
        except MemoryError:
            over_budget = True
            break
    if over_budget:
        result.warnings.append(f"SEGAPCM[{instance}] target image exceeds 2 MiB; remaining samples were skipped")
    result.tracks = [track for track in tracks if track.notes]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    result.samples = list(bodies.values())
    result.stats.update(segapcm_hits=len(hits), samples=len(bodies))
    return result

"""YM2413 (OPLL) and Konami VRC7 note reconstruction.

mml2vgm exposes YM2413 parts only. VRC7 is present in its NSF player and IDE,
but not in the GWI compiler or ZGM ChipFactory, so VRC7 logs are transcoded to
six normal YM2413 FM parts and retain the source instrument numbers.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..model import ControlPoint, Note, RawWrite, Track, Voice
from ..pitch import opll_target_pitch
from ..vgm import VgmFile
from .common import ExtractResult, VoiceLibrary, sorted_writes

OPLL_CHANNELS = 9
VRC7_CHANNELS = 6
OPLL_REFIT = 150
OPLL_DRUM_DURATION = 17_640
OPLL_DRUM_HAT_DURATION = 8_820

# hardware channel, target label suffix, level register, nibble shift,
# trigger bit, target rhythm part, natural duration.
DRUMS = (
    (6, "BD", 0x36, 0, 0x10, 10, OPLL_DRUM_DURATION),
    (7, "SD", 0x37, 0, 0x08, 11, OPLL_DRUM_DURATION),
    (8, "TOM", 0x38, 4, 0x04, 12, OPLL_DRUM_DURATION),
    (8, "CYM", 0x38, 0, 0x02, 13, OPLL_DRUM_DURATION),
    (7, "HH", 0x37, 4, 0x01, 14, OPLL_DRUM_HAT_DURATION),
)


def _op_fields(dump: bytes, index: int) -> tuple[int, ...]:
    amvib = dump[index]
    ksl_tl = dump[2 + index]
    ardr = dump[4 + index]
    slrr = dump[6 + index]
    dt = 1 if dump[3] & (0x08 << index) else 0
    return (
        (ardr >> 4) & 0x0F,
        ardr & 0x0F,
        (slrr >> 4) & 0x0F,
        slrr & 0x0F,
        (ksl_tl >> 6) & 0x03,
        amvib & 0x0F,
        (amvib >> 7) & 1,
        (amvib >> 6) & 1,
        (amvib >> 5) & 1,
        (amvib >> 4) & 1,
        dt,
    )


def _patch_definition(dump: bytes, voice_id: object) -> str:
    modulator = _op_fields(dump, 0)
    carrier = _op_fields(dump, 1)
    modulator_tl = dump[2] & 0x3F
    feedback = dump[3] & 0x07
    rows = ["   AR  DR  SL  RR  KL  MT  AM  VB  EG  KR  DT"]
    rows.append("'@ " + " ".join(f"{value:03d}" for value in modulator))
    rows.append("'@ " + " ".join(f"{value:03d}" for value in carrier))
    rows.append("   TL  FB")
    rows.append(f"'@ {modulator_tl:03d} {feedback:03d}")
    return "\n".join(["'@ LL " + str(voice_id), *rows])


def _custom_patch(regs: list[int]) -> bytes:
    return bytes(value & 0xFF for value in regs[:8])


@dataclass
class _Voice:
    index: int
    fnum: int = 0
    block: int = 0
    keyed: bool = False
    preset: int = 0
    volume: int = 0
    note: Note | None = None
    refit_until: int = 0


def extract_opll(
    vgm: VgmFile,
    instance: int,
    order: int,
    library: VoiceLibrary,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "ym2413", instance)
    if not writes:
        return result
    vrc7 = bool(vgm.chip_flags.get("ym2413_vrc7"))
    channels = VRC7_CHANNELS if vrc7 else OPLL_CHANNELS
    clock = vgm.clock("ym2413", instance) or 3_579_545
    secondary = "s" if instance else ""
    tracks = [
        Track("ym2413", instance, channel, f"L{secondary}{channel + 1:02d}", order + channel)
        for channel in range(channels)
    ]
    drum_tracks = {
        entry[5]: Track("ym2413", instance, entry[5] - 1, f"L{secondary}{entry[5]:02d}", order + channels + index)
        for index, entry in enumerate(DRUMS)
    }
    for track in [*tracks, *drum_tracks.values()]:
        track.metadata.update(volume_max=15, initial_volume=15, pan_supported=False)

    states = [_Voice(channel) for channel in range(channels)]
    regvals = [0] * 0x40
    custom = [0] * 8
    rhythm = False
    rhythm_trig = 0
    last_drum_sample = {entry[4]: -1 for entry in DRUMS}
    custom_voice_keys: dict[bytes, Voice] = {}
    preset_voices = {
        preset: Voice("opll_preset", None, preset)
        for preset in range(1, 16)
    }
    stats = {
        "notes": 0,
        "drums": 0,
        "preset_notes": 0,
        "custom_notes": 0,
        "rhythm_skips": 0,
        "custom_changes": 0,
    }
    custom_raw: list[RawWrite] = []

    def pitch(voice: _Voice):
        return opll_target_pitch(voice.block, voice.fnum, clock)

    def voice_for(preset: int) -> Voice:
        if preset >= 1:
            return preset_voices[preset]
        dump = _custom_patch(custom)
        voice = custom_voice_keys.get(dump)
        if voice is None:
            voice = library.add("opl", ("opll-custom", dump), _patch_definition(dump, "{id}"))
            custom_voice_keys[dump] = voice
        return voice

    def close(voice: _Voice, sample: int, sequence: int) -> None:
        note = voice.note
        if note is None:
            return
        note.end = max(note.start + 1, min(sample, vgm.total_samples))
        note.end_sequence = sequence
        tracks[voice.index].notes.append(note)
        voice.note = None

    def start(voice: _Voice, sample: int, sequence: int) -> None:
        close(voice, sample, sequence)
        note = Note(
            sample,
            sample,
            pitch(voice),
            voice_for(voice.preset),
            max(0, min(15, 15 - voice.volume)),
            2,
            tag="fm",
            sequence=sequence,
        )
        voice.note = note
        voice.refit_until = sample + OPLL_REFIT
        stats["notes"] += 1
        stats["custom_notes" if voice.preset == 0 else "preset_notes"] += 1

    def update_pitch(voice: _Voice, sample: int, sequence: int) -> None:
        if voice.note is None:
            return
        value = pitch(voice)
        if sample <= voice.refit_until:
            voice.note.pitch = value
            voice.note.pitch_points[:] = [point for point in voice.note.pitch_points if point.sample > voice.note.start]
        else:
            voice.note.pitch_points.append(ControlPoint(sample, value, sequence))

    def target_volume(volume: int) -> int:
        return max(0, min(15, 15 - volume))

    def update_volume(voice: _Voice, sample: int, sequence: int) -> None:
        if voice.note is None:
            return
        value = target_volume(voice.volume)
        if sample <= voice.refit_until:
            voice.note.gain = value
            voice.note.gain_points[:] = [point for point in voice.note.gain_points if point.sample > voice.note.start]
        else:
            voice.note.gain_points.append(ControlPoint(sample, value, sequence))

    def drum_pitch(hw: int):
        voice = states[hw]
        return opll_target_pitch(voice.block, voice.fnum, clock)

    def update_drum_pitch(hw: int, sample: int, sequence: int) -> None:
        value = drum_pitch(hw)
        for track_index, entry in enumerate(DRUMS):
            if entry[0] != hw:
                continue
            for note in drum_tracks[entry[5]].notes:
                if note.end <= sample:
                    continue
                if sample <= note.start + OPLL_REFIT:
                    note.pitch = value
                else:
                    note.pitch_points.append(ControlPoint(sample, value, sequence))

    def drum_note(entry, sample: int, sequence: int) -> None:
        hw, _label, level_reg, shift, _bit, part, duration = entry
        level = (regvals[level_reg] >> shift) & 0x0F
        note = Note(
            sample,
            min(vgm.total_samples, sample + duration),
            drum_pitch(hw),
            None,
            target_volume(level),
            2,
            tag="rhythm",
            sequence=sequence,
        )
        drum_tracks[part].notes.append(note)
        stats["drums"] += 1

    for write in writes:
        reg, value, sample, sequence = write.reg & 0x3F, write.val & 0xFF, write.sample, write.sequence
        regvals[reg] = value
        if reg < 0x08:
            custom[reg] = value
            custom_raw.append(RawWrite(sample, reg, value, sequence))
            stats["custom_changes"] += 1
            continue
        if reg == 0x0E:
            if vrc7:
                continue
            was = rhythm
            rhythm = bool(value & 0x20)
            trigger = value & 0x1F if rhythm else 0
            if rhythm and not was:
                for channel in range(6, min(9, channels)):
                    close(states[channel], sample, sequence)
            if rhythm:
                for entry in DRUMS:
                    bit = entry[4]
                    if trigger & bit and not rhythm_trig & bit and last_drum_sample[bit] != sample:
                        last_drum_sample[bit] = sample
                        drum_note(entry, sample, sequence)
            rhythm_trig = trigger
            continue

        if 0x10 <= reg <= 0x18:
            channel = reg - 0x10
            if channel >= channels:
                continue
            voice = states[channel]
            voice.fnum = (voice.fnum & 0x100) | value
            if rhythm and channel >= 6:
                update_drum_pitch(channel, sample, sequence)
            else:
                update_pitch(voice, sample, sequence)
            continue

        if 0x20 <= reg <= 0x28:
            channel = reg - 0x20
            if channel >= channels:
                continue
            voice = states[channel]
            voice.fnum = (voice.fnum & 0xFF) | ((value & 1) << 8)
            voice.block = (value >> 1) & 7
            keyed = bool(value & 0x10)
            if rhythm and channel >= 6:
                if keyed and not voice.keyed:
                    stats["rhythm_skips"] += 1
                voice.keyed = keyed
                update_drum_pitch(channel, sample, sequence)
                continue
            if keyed and not voice.keyed:
                start(voice, sample, sequence)
            elif not keyed and voice.keyed:
                close(voice, sample, sequence)
            voice.keyed = keyed
            update_pitch(voice, sample, sequence)
            continue

        if 0x30 <= reg <= 0x38:
            channel = reg - 0x30
            if channel >= channels:
                continue
            voice = states[channel]
            preset = (value >> 4) & 0x0F
            changed = preset != voice.preset
            voice.preset = preset
            voice.volume = value & 0x0F
            if rhythm and channel >= 6:
                update_volume(voice, sample, sequence)
                continue
            if voice.note is not None:
                if changed and sample > voice.refit_until:
                    start(voice, sample, sequence)
                else:
                    update_volume(voice, sample, sequence)

    if custom_raw:
        tracks[0].raw_writes = sorted(custom_raw, key=lambda item: (item.sample, item.sequence))
    for voice in states:
        close(voice, vgm.total_samples, 1 << 30)
    for track in drum_tracks.values():
        track.notes = [note for note in track.notes if note.end > note.start]
    result.tracks = [track for track in [*tracks, *drum_tracks.values()] if track.notes]
    for index, track in enumerate(result.tracks):
        track.order = order + index
    result.stats.update(stats)
    result.stats["notes"] = stats["notes"] + stats["drums"]
    result.stats["tracks"] = len(result.tracks)
    if vrc7:
        result.warnings.append(
            "VRC7 mode has no mml2vgm MML/ZGM target; converted as six normal YM2413 channels "
            "using the YM2413 factory instrument bank"
        )
    if rhythm:
        result.warnings.append("YM2413 rhythm mode converted to the five native L10-L14 drum parts")
    return result

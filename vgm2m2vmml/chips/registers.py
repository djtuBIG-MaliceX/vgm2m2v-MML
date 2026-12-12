"""Exact register replay for chips whose state is fully register-addressed.

NES/FDS, Game Boy DMG and HuC6280 have no independent sample-ROM interface in
these logs. Writing each source register at its source time through the target
``y<reg>,<value>`` command preserves the chip state, including sweep/noise/
envelope/wave-RAM behavior, without inventing higher-level notes.
"""

from __future__ import annotations

from ..assets import AssetContext, pcm_data
from ..model import RawWrite, Track
from ..vgm import VgmFile
from .common import ExtractResult, sorted_writes

_TARGET_CLOCKS = {
    "nes": 1_789_772,
    "dmg": 4_194_304,
    "huc6280": 3_579_545,
}


def _tracks(kind: str, instance: int, order: int, count: int) -> list[Track]:
    if kind == "nes":
        prefix = "Na" if instance == 0 else "Nb"
        maximum = [15, 15, 15, 15, 15, 63]
    elif kind == "dmg":
        prefix = "Ga" if instance == 0 else "Gb"
        maximum = [15, 15, 15, 15]
    else:
        prefix = "H" if instance == 0 else "Hs"
        maximum = [31] * 6
    tracks = [Track(kind, instance, index, f"{prefix}{index + 1}", order + index) for index in range(count)]
    for index, track in enumerate(tracks):
        track.metadata.update(
            volume_max=maximum[index], initial_volume=maximum[index],
            raw_replay=True, pan_supported=False,
        )
    return tracks


def extract_register_chip(
    vgm: VgmFile, kind: str, instance: int, order: int,
) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, kind, instance)
    if kind == "nes":
        tracks = _tracks(kind, instance, order, 6)
    elif kind == "dmg":
        tracks = _tracks(kind, instance, order, 4)
    else:
        tracks = _tracks(kind, instance, order, 6)

    selected = 0
    dpcm_writes = 0
    fds_writes = 0
    for write in writes:
        reg, value = write.reg & 0xFF, write.val & 0xFF
        if kind == "nes":
            if reg >= 0x3F:
                track = 5
                fds_writes += 1
            elif reg <= 0x03:
                track = 0
            elif reg <= 0x07:
                track = 1
            elif reg <= 0x0B:
                track = 2
            elif reg <= 0x0F:
                track = 3
            elif reg <= 0x13:
                track = 4
                if reg in (0x10, 0x11, 0x12, 0x13) and value:
                    dpcm_writes += 1
            else:
                track = 0
                if reg == 0x15 and value & 0x10:
                    dpcm_writes += 1
        elif kind == "dmg":
            if 0x10 <= reg <= 0x14:
                track = 0
            elif 0x16 <= reg <= 0x19:
                track = 1
            elif 0x1A <= reg <= 0x1E:
                track = 2
            elif 0x20 <= reg <= 0x23:
                track = 3
            else:
                track = 0
        else:
            if reg == 0x00:
                selected = value & 7
            track = min(selected, 5)

        tracks[track].raw_writes.append(RawWrite(write.sample, reg, value, write.sequence, 0))

    for track in tracks:
        track.raw_writes.sort(key=lambda item: (item.sample, item.sequence))
        if track.raw_writes:
            result.tracks.append(track)
    clock = vgm.clocks.get((kind, instance), 0)
    target = _TARGET_CLOCKS[kind]
    if clock and abs(clock - target) > 2:
        result.warnings.append(
            f"{kind.upper()}[{instance}] source clock {clock} replayed directly; target {target} is not clock-compensated"
        )
    if kind == "nes" and dpcm_writes:
        result.warnings.append(
            f"NES[{instance}] {dpcm_writes} DPCM register write(s) replayed; DPCM sample RAM upload is not implemented"
        )
    if kind == "nes" and fds_writes:
        result.stats["fds_writes"] = fds_writes
    result.stats.update(raw_register_writes=len(writes), tracks=len(result.tracks))
    return result


def extract_nes(vgm: VgmFile, instance: int, order: int) -> ExtractResult:
    return extract_register_chip(vgm, "nes", instance, order)


def extract_dmg(vgm: VgmFile, instance: int, order: int) -> ExtractResult:
    return extract_register_chip(vgm, "dmg", instance, order)


def extract_huc6280(vgm: VgmFile, instance: int, order: int) -> ExtractResult:
    return extract_register_chip(vgm, "huc6280", instance, order)


_SIMPLE = {
    "ym2413": ("L01", "Ls01", 3_579_545),
}


def extract_simple_register_chip(vgm: VgmFile, kind: str, instance: int, order: int) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, kind, instance)
    if not writes:
        return result
    primary, secondary, target = _SIMPLE[kind]
    track = Track(kind, instance, 0, primary if instance == 0 else secondary, order)
    track.metadata.update(volume_max=15, initial_volume=15, raw_replay=True, pan_supported=False)
    track.raw_writes = [RawWrite(write.sample, write.reg & 0xFF, write.val & 0xFF, write.sequence, 0) for write in writes]
    result.tracks = [track]
    clock = vgm.clocks.get((kind, instance), 0)
    if clock and abs(clock - target) > 2:
        result.warnings.append(
            f"{kind.upper()}[{instance}] source clock {clock} replayed directly; target {target} is not clock-compensated"
        )
    result.stats.update(raw_register_writes=len(writes))
    return result


_RAW_ROM = {
    "c140": ("C140", "Y01", "Ys01"),
    "c352": ("C352", "G01", "Gs01"),
    "rf5c164": ("RF5C164", "R1", "Rs1"),
}


def extract_raw_rom_chip(
    vgm: VgmFile,
    instance: int,
    order: int,
    kind: str,
    assets: AssetContext,
    definitions: list[str],
) -> ExtractResult:
    """Upload source sample memory unchanged and replay all chip registers."""
    result = ExtractResult()
    token, primary, secondary = _RAW_ROM[kind]
    slices = [
        item for item in vgm.rom_slices
        if item.instance == instance and item.chip.removesuffix("_ram") == kind
    ]
    for item in slices:
        name = assets.add(f"{kind}_rom", item.data, "bin", {
            "chip": kind.upper(), "source_start": item.start,
            "target_start": item.start, "encoding": "raw",
        })
        definitions.append(pcm_data(
            assets.reference(name), token, 0, item.start, len(item.data), 0,
        ))
    writes = sorted_writes(vgm.writes, kind, instance)
    if not writes:
        return result
    label = primary if instance == 0 else secondary
    track = Track(kind, instance, 0, label, order)
    track.metadata.update(volume_max=15, initial_volume=15, raw_replay=True, pan_supported=False)
    track.raw_writes = [RawWrite(write.sample, write.reg & 0xFFFF, write.val & 0xFF, write.sequence, 0) for write in writes]
    result.tracks = [track]
    result.stats.update(raw_register_writes=len(writes), rom_bytes=sum(len(item.data) for item in slices))
    return result

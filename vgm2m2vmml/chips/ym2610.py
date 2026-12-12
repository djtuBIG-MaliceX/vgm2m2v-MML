"""YM2610B register-port replay for FM and SSG tracks."""

from __future__ import annotations

from ..model import RawWrite, Track
from ..vgm import VgmFile
from .common import ExtractResult, sorted_writes


def extract_ym2610(vgm: VgmFile, instance: int, order: int) -> ExtractResult:
    result = ExtractResult()
    writes = sorted_writes(vgm.writes, "ym2610", instance)
    if not writes:
        return result
    labels = ("T01", "T04") if instance == 0 else ("Ts01", "Ts04")
    tracks = [Track("ym2610", instance, index, labels[index], order + index) for index in range(2)]
    for track in tracks:
        track.metadata.update(volume_max=127, initial_volume=127, raw_replay=True, pan_supported=False)
    adpcm = 0
    for write in writes:
        port = (write.reg >> 8) & 1
        register = write.reg & 0xFF
        if register >= 0x10 and write.val:
            adpcm += 1
        tracks[port].raw_writes.append(RawWrite(write.sample, register, write.val & 0xFF, write.sequence, 0))
    for track in tracks:
        if track.raw_writes:
            result.tracks.append(track)
    result.stats.update(raw_register_writes=len(writes))
    if adpcm:
        result.warnings.append(
            f"YM2610B[{instance}] {adpcm} ADPCM/Delta-T register write(s) replayed; sample ROM extraction is not implemented"
        )
    clock = vgm.clocks.get(("ym2610", instance), 8_000_000)
    if clock and abs(clock - 8_000_000) > 2:
        result.warnings.append(
            f"YM2610B[{instance}] source clock {clock} replayed directly; target 8000000 is not clock-compensated"
        )
    return result

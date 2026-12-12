"""VGM source model to native mml2vgm conversion pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .assets import AssetContext
from .chips import extract_ay, extract_ay_pcm, extract_dmg, extract_huc6280, extract_k053260, extract_k054539, extract_nes, extract_nes_dpcm, extract_okim, extract_opl, extract_opn, extract_opna_deltat, extract_pokey, extract_qsound, extract_raw_rom_chip, extract_scc, extract_segapcm, extract_simple_register_chip, extract_sn76489, extract_sn_pcm, extract_ym2151, extract_ym2610, extract_ym2612_dac, extract_y8950_deltat
from .chips.common import VoiceLibrary, WaveLibrary
from .mml import render_mml
from .model import ConversionResult, Song
from .timing import TimingConfig
from .vgm import VgmFile, load_vgm


class ConversionError(RuntimeError):
    pass


_HANDLED = {"sn76489", "ym3526", "ym3812", "ymf262", "y8950", "ymf278b", "ym2151", "ym2203", "ym2203_ssg", "ym2608", "ym2608_ssg", "ym2612", "ay8910", "ay8910_stereo", "k051649", "nes", "dmg", "huc6280", "c140", "c352", "rf5c164", "ym2413", "pokey", "k053260", "k054539", "qsound", "ym2610", "okim6258", "okim6295"}
_OPL_KINDS = ("ym3526", "ym3812", "ymf262", "y8950", "ymf278b")


def convert_vgm(
    vgm: VgmFile,
    *,
    timing: str = "musical",
    bpm: int | None = None,
    optimize: bool = True,
    loop: bool = True,
    title: str | None = None,
    asset_prefix: str | None = None,
) -> ConversionResult:
    warnings = list(vgm.warnings)
    sn_flags = int(vgm.chip_flags.get("sn76489_flags", 0))
    if any(write.chip == "sn76489" for write in vgm.writes):
        taps = int(vgm.chip_flags.get("sn76489_noise_taps", 0x09))
        width = int(vgm.chip_flags.get("sn76489_shift_width", 0x10))
        if sn_flags & 0x02:
            warnings.append("SN76489 output-negate flag 0x02 is not representable in mml2vgm; noise polarity will differ")
        special = sn_flags & ~0x02
        if special or taps != 0x09 or width != 0x10:
            warnings.append(f"SN76489 variant flags 0x{sn_flags:02X}, taps 0x{taps:X}, width {width} are not representable in mml2vgm")
    tracks = []
    extraction_stats: dict[str, Any] = {"source_writes": len(vgm.writes)}
    library = VoiceLibrary()
    wave_library = WaveLibrary()
    assets = AssetContext(asset_prefix or vgm.path.stem)
    sample_definitions: list[str] = []
    samples: list[Any] = []
    def merge_psg_pcm(extracted: Any) -> None:
        if not extracted.tracks:
            return
        labels = {track.label for track in extracted.tracks}
        tracks[:] = [track for track in tracks if track.label not in labels]
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
        samples.extend(extracted.samples)
    instances = sorted({write.instance for write in vgm.writes if write.chip == "sn76489"})
    for instance in instances:
        extracted = extract_sn76489(vgm, instance, len(tracks))
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
        merge_psg_pcm(extract_sn_pcm(vgm, instance, len(tracks), library, assets))
    for kind in _OPL_KINDS:
        for instance in sorted({write.instance for write in vgm.writes if write.chip == kind}):
            extracted = extract_opl(vgm, library, kind, instance, len(tracks))
            tracks.extend(extracted.tracks)
            warnings.extend(extracted.warnings)
            extraction_stats.update(extracted.stats)
            if kind == "y8950":
                extracted = extract_y8950_deltat(vgm, instance, len(tracks), library, assets)
                tracks.extend(extracted.tracks)
                warnings.extend(extracted.warnings)
                extraction_stats.update(extracted.stats)
                samples.extend(extracted.samples)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "ym2151"}):
        extracted = extract_ym2151(vgm, library, instance, len(tracks))
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for kind in ("ym2203", "ym2608", "ym2612"):
        for instance in sorted({write.instance for write in vgm.writes if write.chip in (kind, f"{kind}_ssg")}):
            extracted = extract_opn(vgm, library, kind, instance, len(tracks))
            tracks.extend(extracted.tracks)
            warnings.extend(extracted.warnings)
            extraction_stats.update(extracted.stats)
            if kind in ("ym2203", "ym2608"):
                labels = ["N7", "N8", "N9"] if kind == "ym2203" else ["P10", "P11", "P12"]
                merge_psg_pcm(extract_ay_pcm(
                    vgm, f"{kind}_ssg", instance, len(tracks), library, assets,
                    labels, "OPN" if kind == "ym2203" else "OPNA", 1,
                ))
            if kind == "ym2608":
                extracted = extract_opna_deltat(vgm, instance, len(tracks), assets, sample_definitions)
                tracks.extend(extracted.tracks)
                warnings.extend(extracted.warnings)
                extraction_stats.update(extracted.stats)
                samples.extend(extracted.samples)
            elif kind == "ym2612":
                extracted = extract_ym2612_dac(vgm, instance, library, assets)
                if extracted.tracks:
                    label = "F6" if instance == 0 else "Fs6"
                    target = next((track for track in tracks if track.chip == "ym2612" and track.label == label), None)
                    dac_track = extracted.tracks[0]
                    if target is None:
                        tracks.extend(extracted.tracks)
                    else:
                        target.notes.extend(dac_track.notes)
                        target.raw_writes.extend(dac_track.raw_writes)
                        target.metadata.update(dac_track.metadata)
                    warnings[:] = [
                        warning for warning in warnings
                        if "DAC-mode key-on(s) suppressed pending Phase 5 sample playback" not in warning
                    ]
                extraction_stats.update(extracted.stats)
                samples.extend(extracted.samples)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "ay8910"}):
        extracted = extract_ay(vgm, instance, len(tracks))
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
        prefix = "A" if instance == 0 else "As"
        merge_psg_pcm(extract_ay_pcm(
            vgm, "ay8910", instance, len(tracks), library, assets,
            [f"{prefix}1", f"{prefix}2", f"{prefix}3"], "AY10", None,
        ))
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "k051649"}):
        extracted = extract_scc(vgm, instance, len(tracks), wave_library)
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "nes"}):
        extracted = extract_nes(vgm, instance, len(tracks))
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
        extracted = extract_nes_dpcm(vgm, instance, len(tracks), library, assets)
        if extracted.tracks:
            label = "Na5" if instance == 0 else "Nb5"
            target = next((track for track in tracks if track.chip == "nes" and track.label == label), None)
            if target is None:
                tracks.extend(extracted.tracks)
            else:
                target.notes.extend(extracted.tracks[0].notes)
                target.raw_writes = [write for write in target.raw_writes if write.reg not in (0x10, 0x11, 0x12, 0x13)]
                target.metadata.update(extracted.tracks[0].metadata)
            warnings[:] = [
                warning for warning in warnings
                if "DPCM sample RAM upload is not implemented" not in warning
            ]
            extraction_stats.update(extracted.stats)
            samples.extend(extracted.samples)
    for kind in ("c140", "c352", "rf5c164"):
        for instance in sorted({write.instance for write in vgm.writes if write.chip == kind}):
            extracted = extract_raw_rom_chip(vgm, instance, len(tracks), kind, assets, sample_definitions)
            tracks.extend(extracted.tracks)
            warnings.extend(extracted.warnings)
            extraction_stats.update(extracted.stats)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "k053260"}):
        extracted = extract_k053260(vgm, instance, len(tracks), library, assets)
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "k054539"}):
        extracted = extract_k054539(vgm, instance, len(tracks), library, assets)
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "qsound"}):
        extracted = extract_qsound(vgm, instance, len(tracks), library, assets)
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "ym2610"}):
        extracted = extract_ym2610(vgm, instance, len(tracks))
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "pokey"}):
        extracted = extract_pokey(vgm, instance, len(tracks))
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
    for kind in ("ym2413",):
        for instance in sorted({write.instance for write in vgm.writes if write.chip == kind}):
            extracted = extract_simple_register_chip(vgm, kind, instance, len(tracks))
            tracks.extend(extracted.tracks)
            warnings.extend(extracted.warnings)
            extraction_stats.update(extracted.stats)
    for kind, extractor in (("dmg", extract_dmg), ("huc6280", extract_huc6280)):
        for instance in sorted({write.instance for write in vgm.writes if write.chip == kind}):
            extracted = extractor(vgm, instance, len(tracks))
            tracks.extend(extracted.tracks)
            warnings.extend(extracted.warnings)
            extraction_stats.update(extracted.stats)
    if any(play.chip_type == 0x17 for play in vgm.dac_streams) or any(
        write.chip in {"okim6258", "okim6295"} for write in vgm.writes
    ) or any(item.chip == "okim6295" for item in vgm.rom_slices):
        extracted = extract_okim(vgm, len(tracks), library, assets, sample_definitions)
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
        samples.extend(extracted.samples)
        if extracted.tracks:
            warnings[:] = [
                warning for warning in warnings
                if not (
                    any(name in warning.lower() for name in ("okim6258", "okim6295"))
                    and "unsupported" in warning.lower()
                )
            ]
    for instance in sorted({write.instance for write in vgm.writes if write.chip == "segapcm"}):
        extracted = extract_segapcm(vgm, instance, len(tracks), library, assets, sample_definitions)
        tracks.extend(extracted.tracks)
        warnings.extend(extracted.warnings)
        extraction_stats.update(extracted.stats)
        samples.extend(extracted.samples)
    for (chip, instance), count in sorted(vgm.write_counts.items()):
        if chip not in _HANDLED and chip in {
            "ym3526", "ym3812", "ymf262", "y8950", "ymf278b", "ym2151", "ym2203",
            "ym2203_ssg", "ym2608", "ym2608_ssg", "ym2612", "ay8910", "k051649", "segapcm",
            "nes", "dmg", "huc6280", "c140", "c352", "rf5c164", "ym2413", "pokey", "k053260", "k054539", "qsound", "ym2610",
}:
            warnings.append(f"{chip}[{instance}]: {count} writes not converted by the completed phases")
    pcm_ids = [voice.voice_id for voice in library.voices if voice.family == "pcm"]
    if pcm_ids and any(getattr(sample, "chip", None) == "ym2612" for sample in samples):
        opn_count = sum(1 for voice in library.voices if voice.family == "opn")
        shadow = (
            "'@ N {id}\n   AR  DR  SR  RR  SL  TL  KS  ML  DT  AM  SSG-EG\n"
            "'@ 031,000,000,007,015,127,000,001,000,000,000\n"
            "'@ 031,000,000,007,015,127,000,001,000,000,000\n"
            "'@ 031,000,000,007,015,127,000,001,000,000,000\n"
            "'@ 031,000,000,007,015,127,000,001,000,000,000\n"
            "   ALG FB\n'@ 000,000"
        )
        for identifier in range(opn_count, max(pcm_ids) + 1):
            library.add("opn", ("pcm-shadow", identifier), shadow)
    for index, track in enumerate(tracks):
        track.order = index
    song = Song(
        source=vgm.path,
        title=title if title is not None else vgm.name,
        duration_samples=vgm.duration_samples,
        loop_sample=vgm.loop_sample,
        gd3=vgm.gd3,
        tracks=tracks,
        voices=library.voices,
        waves=wave_library.waves,
        samples=samples,
        warnings=warnings,
        flags={
            "game_gear_stereo": bool(vgm.chip_flags.get("game_gear_stereo")),
            "scc_plus": bool(vgm.raw_clocks.get("k051649", 0) & 0x80000000),
            "definitions": sample_definitions,
        },
        stats=extraction_stats,
    )
    song.assets = assets.assets
    song.manifest = assets.manifest
    config = TimingConfig.create(timing, bpm, tracks, vgm.duration_samples, vgm.recording_rate)
    text, render_stats = render_mml(song, config, loop=loop, optimize=optimize)
    stats = dict(extraction_stats)
    stats.update(render_stats)
    stats["bpm"] = config.bpm
    stats["timing"] = config.mode
    return ConversionResult(text, dict(song.assets), dict(song.manifest), warnings, stats)


def convert_file(path: Path | str, **options: Any) -> ConversionResult:
    return convert_vgm(load_vgm(path), **options)

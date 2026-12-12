"""Command-line interface and transactional output writing."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
from typing import Any

_SUFFIXES = {".vgm", ".vgz"}


def _integer_bpm(value: str) -> int:
    try:
        bpm = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("BPM must be an integer") from exc
    if not 1 <= bpm <= 1200:
        raise argparse.ArgumentTypeError("BPM must be between 1 and 1200")
    return bpm


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vgm2m2vmml",
        description="Convert VGM/VGZ chiptune logs to kuma-mml2vgm MML.",
    )
    subcommands = parser.add_subparsers(dest="command")
    convert = subcommands.add_parser("convert", help="convert a file or directory")
    convert.add_argument("input", type=Path)
    convert.add_argument("-o", "--output", type=Path, help="output .gwi file or directory")
    convert.add_argument("--timing", choices=("musical", "exact"), default="musical")
    convert.add_argument("--bpm", type=_integer_bpm, help="force integer musical BPM")
    convert.add_argument("--no-optimize", action="store_true")
    convert.add_argument("--no-loop", action="store_true")
    convert.add_argument("--title")
    convert.add_argument("--strict", action="store_true", help="warnings fail and suppress outputs")
    convert.add_argument("--quiet", action="store_true", help="suppress success output")
    report = subcommands.add_parser("report", help="inspect VGM/VGZ without writing files")
    report.add_argument("input", type=Path)
    return parser


def _iter_inputs(path: Path) -> list[Path]:
    if path.is_file():
        return [path] if path.suffix.lower() in _SUFFIXES else []
    if not path.is_dir():
        return []
    return sorted(
        (child for child in path.iterdir() if child.is_file() and child.suffix.lower() in _SUFFIXES),
        key=lambda child: (child.name.casefold(), child.name),
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _asset_path(output: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if relative.is_absolute() or not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
        raise ValueError(f"unsafe asset path: {name!r}")
    return output.parent / f"{output.stem}_assets" / Path(*relative.parts)


def _write_result(output: Path, result: Any) -> None:
    asset_bytes = dict(result.assets)
    for name, data in asset_bytes.items():
        _atomic_write(_asset_path(output, name), data)
    if asset_bytes:
        manifest = json.dumps(result.manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        _atomic_write(output.parent / f"{output.stem}_assets" / "manifest.json", manifest)
    _atomic_write(output, result.text.encode("utf-8"))


def _print_warnings(source: Path, warnings: list[str]) -> None:
    for warning in warnings:
        print(f"warning {source}: {warning}", file=sys.stderr)


def _convert_one(args: argparse.Namespace, source: Path, output: Path) -> int:
    from .convert import ConversionError, convert_file

    try:
        result = convert_file(
            source,
            timing=args.timing,
            bpm=args.bpm,
            optimize=not args.no_optimize,
            loop=not args.no_loop,
            title=args.title,
            asset_prefix=output.stem,
        )
        _print_warnings(source, result.warnings)
        if args.strict and result.warnings:
            print(f"ERROR {source}: strict conversion produced warnings; no output written", file=sys.stderr)
            return 1
        _write_result(output, result)
    except (ConversionError, ValueError, OSError) as exc:
        print(f"ERROR {source}: {exc}", file=sys.stderr)
        return 1
    if not args.quiet:
        stats = result.stats
        print(
            f"{source} -> {output} ({stats.get('tracks', 0)} tracks, "
            f"{stats.get('notes', 0)} notes, {stats.get('voices', 0)} voices, "
            f"{stats.get('samples', 0)} samples)"
        )
    return 0


def _report_one(source: Path) -> int:
    from .vgm import load_vgm

    try:
        vgm = load_vgm(source)
    except (ValueError, OSError) as exc:
        print(f"ERROR {source}: {exc}", file=sys.stderr)
        return 1
    print(source)
    print(f"  version: 0x{vgm.version:08X}")
    print(f"  duration: {vgm.duration_samples} samples ({vgm.duration_samples / 44100:.6f}s)")
    print(f"  header duration: {vgm.header_total_samples} samples")
    print(f"  structural loop: {vgm.loop_sample}")
    if vgm.recording_rate:
        print(f"  recording rate: {vgm.recording_rate} Hz")
    for key, value in vgm.gd3.items():
        if value:
            print(f"  GD3 {key}: {value}")
    for (chip, instance), clock in sorted(vgm.clocks.items()):
        print(
            f"  chip {chip}[{instance}]: clock={clock}, "
            f"writes={vgm.write_counts.get((chip, instance), 0)}"
        )
    if vgm.rom_slices:
        print(f"  ROM/RAM slices: {len(vgm.rom_slices)}")
    if vgm.dac_streams:
        print(f"  DAC streams: {len(vgm.dac_streams)}")
    if vgm.chip_flags.get("ym2413_vrc7"):
        print("  YM2413 mode: VRC7 source (6 channels, converted as normal YM2413)")
    for (chip, instance), count in sorted(vgm.unsupported_counts.items()):
        print(f"  unsupported {chip}[{instance}]: {count} writes")
    _print_warnings(source, vgm.warnings)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    if not args.input.exists():
        print(f"ERROR: no such file or directory: {args.input}", file=sys.stderr)
        return 2
    if args.command == "convert" and args.bpm is not None and args.timing == "exact":
        print("ERROR: --bpm is invalid with --timing exact", file=sys.stderr)
        return 2

    inputs = _iter_inputs(args.input)
    if not inputs:
        print(f"ERROR: no .vgm/.vgz files at {args.input}", file=sys.stderr)
        return 2
    if args.command == "report":
        return 1 if any(_report_one(source) for source in inputs) else 0

    if args.output is None:
        outputs = [source.with_suffix(".gwi") for source in inputs]
    elif args.input.is_file() and args.output.suffix.lower() in (".gwi", ".mml"):
        outputs = [args.output]
    else:
        outputs = [args.output / f"{source.stem}.gwi" for source in inputs]
    failures = sum(_convert_one(args, source, output) for source, output in zip(inputs, outputs))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

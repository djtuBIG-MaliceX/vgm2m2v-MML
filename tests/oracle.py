"""Optional mvcx64 and libvgm integration helpers."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

from vgm2m2vmml.vgm import VgmFile, load_vgm

MVC_DLL = Path("D:/Projects/Forks/mml2vgm/mml2vgm/mvcx64/bin/Release/net10.0/mvcx64.dll")
VGM2WAV = Path("D:/Projects/Forks/libvgm/build-mingw/bin/vgm2wav.exe")


def mvc_available() -> bool:
    return bool(os.environ.get("MVC")) or (MVC_DLL.is_file() and shutil.which("dotnet") is not None)


def mvc_command() -> list[str]:
    configured = os.environ.get("MVC")
    if configured:
        return [configured]
    return ["dotnet", str(MVC_DLL)]


def compile_mml(text: str, workdir: Path, name: str = "song", assets: dict[str, bytes] | None = None) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    source = workdir / f"{name}.gwi"
    output = workdir / f"{name}.vgm"
    with source.open("w", encoding="utf-8", newline="") as stream:
        stream.write(text)
    for relative, data in (assets or {}).items():
        destination = workdir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    process = subprocess.run(
        [*mvc_command(), "-t+", str(source), str(output)],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if process.returncode != 0 or not output.is_file():
        raise AssertionError(f"mvcx64 failed ({process.returncode}):\n{process.stdout}\n{process.stderr}")
    return output


def canonical_writes(vgm: VgmFile) -> list[tuple[int, str, int, int, int, int]]:
    return [(write.sample, write.chip, write.instance, write.reg, write.val, write.sequence) for write in vgm.writes]


def compiled_writes(path: Path) -> list[tuple[int, str, int, int, int, int]]:
    return canonical_writes(load_vgm(path))

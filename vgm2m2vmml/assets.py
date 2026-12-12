"""Content-addressed sample assets and mml2vgm PCM definition text."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import PurePosixPath
from typing import Any


@dataclass
class AssetContext:
    prefix: str
    assets: dict[str, bytes] = field(default_factory=dict)
    manifest: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, stem: str, data: bytes, extension: str, metadata: dict[str, Any]) -> str:
        digest = hashlib.sha256(data).hexdigest()[:16]
        safe = "".join(character if character.isalnum() or character in "._-" else "_" for character in stem).strip("._") or "sample"
        name = f"{safe}.{digest}.{extension.lstrip('.')}"
        self.assets[name] = data
        self.manifest[name] = {
            **metadata,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
        return name

    def reference(self, name: str) -> str:
        return f"{self.prefix}_assets/{PurePosixPath(name).as_posix()}"


def _number(value: int) -> str:
    return str(value)


def pcm_easy(identifier: int, reference: str, base_frequency: int, volume: int, chip: str, option: int | None = None) -> str:
    tail = f",{option}" if option is not None else ""
    return f"'@ P {identifier},\"{reference}\",{base_frequency},{volume},{chip}{tail}"


def pcm_set(
    identifier: int,
    chip: str,
    base_frequency: int,
    start: int,
    end: int,
    loop: int | None = None,
    option: int | None = None,
) -> str:
    line = f"'@ PI {identifier},{chip},{base_frequency},${start:06X},${end:06X}"
    if loop is not None:
        line += f",${loop:06X}"
    elif option is not None:
        line += ","
    if option is not None:
        line += f",{option}"
    return line


def pcm_data(
    reference: str,
    chip: str,
    source_start: int,
    destination_start: int,
    length: int,
    option: int | None = None,
) -> str:
    tail = f",{option}" if option is not None else ""
    return f"'@ PD \"{reference}\",{chip},{source_start},{destination_start},{length}{tail}"

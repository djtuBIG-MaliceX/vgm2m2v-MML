"""Source-accurate and target-neutral conversion data structures."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ChipWrite:
    sample: int
    chip: str
    instance: int
    reg: int
    val: int
    sequence: int = 0
    source_offset: int = 0

    @property
    def chip_id(self) -> int:
        return self.instance


@dataclass(slots=True)
class RomSlice:
    chip: str
    instance: int
    rom_size: int
    start: int
    data: bytes
    block_type: int
    index: int
    sample: int = 0
    ram: bool = False

    @property
    def end(self) -> int:
        return self.start + len(self.data)

    @property
    def kind(self) -> str:
        return self.chip

    @property
    def chip_id(self) -> int:
        return self.instance


@dataclass(slots=True)
class PcmRamWrite:
    sample: int
    bank: int
    instance: int
    src: int
    dest: int
    length: int
    copied: bool = False


@dataclass(slots=True)
class DacPlay:
    sample: int
    chip_type: int
    instance: int
    stream: int
    port: int
    reg: int
    bank: int
    offset: int
    length: int
    mode: int
    rate: int
    commands: int
    step: int = 1
    step_base: int = 0
    block: int = -1
    stop_sample: int = 0
    natural_end_sample: int = 0
    rate_points: list[tuple[int, int]] = field(default_factory=list)

    @property
    def loop(self) -> bool:
        return bool(self.mode & 0x80)

    @property
    def reverse(self) -> bool:
        return bool(self.mode & 0x10)

    @property
    def length_mode(self) -> int:
        return self.mode & 0x0F


@dataclass(frozen=True, slots=True)
class ControlPoint:
    sample: int
    value: Any
    sequence: int = 0


@dataclass(slots=True)
class SampleBody:
    chip: str
    instance: int
    start: int
    data: bytes
    encoding: str
    block_indices: tuple[int, ...] = ()
    declared_end: int | None = None
    loop_start: int | None = None
    loop_end: int | None = None
    rates: tuple[int, ...] = ()
    body_id: int | None = None
    asset_name: str | None = None
    target_start: int | None = None
    target_end: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def end(self) -> int:
        return self.declared_end if self.declared_end is not None else self.start + len(self.data)


@dataclass(slots=True)
class SampleHit:
    start: int
    end: int
    body: SampleBody
    rate: int
    loop: bool = False
    body_offset: int = 0
    body_length: int | None = None
    pitch_points: list[ControlPoint] = field(default_factory=list)
    gain_points: list[ControlPoint] = field(default_factory=list)
    pan_points: list[ControlPoint] = field(default_factory=list)
    direct: bool = False


@dataclass(slots=True)
class Note:
    start: int
    end: int
    pitch: float
    voice: Any = None
    gain: float = 1.0
    pan: int = 2
    pitch_points: list[ControlPoint] = field(default_factory=list)
    gain_points: list[ControlPoint] = field(default_factory=list)
    pan_points: list[ControlPoint] = field(default_factory=list)
    wave_points: list[ControlPoint] = field(default_factory=list)
    operator_points: list[ControlPoint] = field(default_factory=list)
    sample_hit: SampleHit | None = None
    tag: str = ""
    sequence: int = 0
    end_sequence: int = 0

    @property
    def duration(self) -> int:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class Voice:
    family: str
    content: Any
    voice_id: int


@dataclass(frozen=True, slots=True)
class WaveTable:
    data: bytes
    wave_id: int

    def __post_init__(self) -> None:
        if len(self.data) != 32:
            raise ValueError("SCC wavetables contain exactly 32 bytes")


@dataclass(slots=True)
class RawWrite:
    sample: int
    reg: int
    val: int
    sequence: int = 0
    port: int = 0


@dataclass(slots=True)
class Track:
    chip: str
    instance: int
    channel: int
    label: str
    order: int
    notes: list[Note] = field(default_factory=list)
    raw_writes: list[RawWrite] = field(default_factory=list)
    state_points: list[ControlPoint] = field(default_factory=list)
    initial_state: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Song:
    source: Path
    title: str
    duration_samples: int
    loop_sample: int | None
    gd3: dict[str, str]
    tracks: list[Track] = field(default_factory=list)
    voices: list[Voice] = field(default_factory=list)
    waves: list[WaveTable] = field(default_factory=list)
    samples: list[SampleBody] = field(default_factory=list)
    assets: dict[str, bytes] = field(default_factory=dict)
    manifest: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    flags: dict[str, Any] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ConversionResult:
    text: str
    assets: dict[str, bytes]
    manifest: dict[str, Any]
    warnings: list[str]
    stats: dict[str, Any]

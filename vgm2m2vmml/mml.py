"""kuma-mml2vgm source renderer with a structured token stream."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .model import ControlPoint, RawWrite, Song, Track, Voice, WaveTable
from .pitch import TargetPitch
from .timing import QNote, TimingConfig, length_suffix, quantize_track, quantization_stats
from .optimize import optimize_quantized, optimize_token_tracks

MAX_MML_LINE = 200


@dataclass(slots=True)
class Token:
    kind: str
    text: str
    duration: int = 0
    state_key: str | None = None
    sequence: int = 0
    use_default: bool = False

    def render(self, clock_count: int) -> str:
        if self.kind in ("note", "rest", "extend"):
            if self.use_default and self.kind in ("note", "rest"):
                return self.text
            return self.text + length_suffix(self.duration, clock_count)
        return self.text


def _sanitize(value: Any) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split()).replace("{", "(").replace("}", ")").replace(";", ",")


def _wrap_definition(definition: str, limit: int = MAX_MML_LINE) -> list[str]:
    lines: list[str] = []
    for source_line in definition.splitlines():
        if len(source_line) <= limit:
            lines.append(source_line)
            continue
        if source_line.startswith("'%m"):
            raise ValueError("alias definition exceeds the 200-column limit")
        first = source_line
        continuation = "'@ "
        current = first
        while len(current) > limit:
            split = current.rfind(",", 0, limit + 1)
            if split < 0:
                split = current.rfind(" ", 0, limit + 1)
            if split <= 0:
                raise ValueError("cannot wrap MML definition within 200 columns")
            lines.append(current[:split + 1])
            current = continuation + current[split + 1:]
        if current:
            lines.append(current)
    return lines


def _track_lines(track: Track, tokens: list[Token], clock_count: int) -> list[str]:
    prefix = f"'{track.label} "
    lines: list[str] = []
    current = prefix
    for token in tokens:
        rendered = token.render(clock_count)
        separator = "" if current == prefix else " "
        if len(current) + len(separator) + len(rendered) > MAX_MML_LINE and current != prefix:
            lines.append(current)
            current = prefix + rendered
        else:
            current += separator + rendered
    if current != prefix:
        lines.append(current)
    return lines


def _definition(item: Voice | WaveTable) -> str:
    if isinstance(item, WaveTable):
        values = ",".join(str(byte) for byte in item.data)
        return f"'@ H{item.wave_id} {values}"
    content = item.content
    if hasattr(content, "mml"):
        return str(content.mml(item.voice_id))
    return str(content).format(id=item.voice_id)


class MmlRenderer:
    def __init__(self, song: Song, timing: TimingConfig, *, loop: bool = True, optimize: bool = True) -> None:
        self.song = song
        self.timing = timing
        self.loop = loop
        self.optimize = optimize
        self.end_tick = timing.ticks(song.duration_samples)
        self.loop_tick = timing.ticks(song.loop_sample) if loop and song.loop_sample is not None else None
        self.raw_fallbacks = 0
        self._raw: dict[int, list[RawWrite]] = {}
        self._states: dict[int, list[ControlPoint]] = {}
        self._tokens: list[Token] = []
        self._state: dict[str, Any] = {}
        self._max_volume = 15

    def _add(self, kind: str, text: str, duration: int = 0, state_key: str | None = None, sequence: int = 0) -> None:
        if state_key is not None:
            self._state[state_key] = text
        self._tokens.append(Token(kind, text, duration, state_key, sequence))

    def _pitch(self, pitch: Any) -> TargetPitch:
        if not isinstance(pitch, TargetPitch):
            raise ValueError(f"pitch was not mapped to a concrete target: {pitch!r}")
        return pitch

    def _octave(self, pitch: TargetPitch, sequence: int = 0) -> None:
        octave = f"o{pitch.octave}"
        if self._state.get("octave") != octave:
            self._add("state", octave, state_key="octave", sequence=sequence)

    def _volume(self, value: float, sequence: int = 0) -> None:
        level = max(0, min(self._max_volume, round(value)))
        self._add("state", f"v{level}", state_key="volume", sequence=sequence)

    def _pan(self, value: int, sequence: int = 0) -> None:
        if not self._pan_supported:
            return
        if self._pan_pair:
            left, right = {0: (0, 0), 1: (0, 127), 2: (127, 0), 3: (127, 127)}[max(0, min(3, round(value)))]
            self._add("state", f"p{left},{right}", state_key="pan", sequence=sequence)
        else:
            self._add("state", f"p{max(0, min(3, round(value)))}", state_key="pan", sequence=sequence)

    def _voice(self, voice: Any, sequence: int = 0) -> None:
        if voice is None:
            return
        if self._noise:
            self._add("state", f"w{int(voice) & 7}", state_key="noise", sequence=sequence)
            return
        if isinstance(voice, Voice) and voice.family == "opll_preset":
            self._add("state", f"@I{max(1, min(15, voice.voice_id))}", state_key="instrument", sequence=sequence)
            return
        voice_id = voice.voice_id if isinstance(voice, Voice) else voice.wave_id if isinstance(voice, WaveTable) else int(voice)
        self._add("state", f"@{voice_id}", state_key="instrument", sequence=sequence)

    def _raw_token(self, write: RawWrite) -> None:
        self.raw_fallbacks += 1
        if self._raw_ports:
            self._add("direct", f"y${write.port:02X},${write.reg & 0xFF:02X},${write.val:02X}", sequence=write.sequence)
        else:
            register = f"${write.reg:02X}" if write.reg <= 0xFF else str(write.reg)
            value = f"${write.val:02X}" if write.val <= 0xFF else str(write.val)
            self._add("direct", f"y{register},{value}", sequence=write.sequence)

    def _emit_raw(self, tick: int) -> None:
        for point in self._states.pop(tick, []):
            self._add("state", str(point.value), sequence=point.sequence)
        for write in self._raw.pop(tick, []):
            self._raw_token(write)

    def _control_events(self, note: QNote) -> dict[int, list[tuple[str, Any, int]]]:
        events: dict[int, list[tuple[str, Any, int]]] = {}
        for kind in ("pitch", "gain", "pan", "wave", "operator"):
            for point in getattr(note, f"{kind}_points"):
                if note.start < point.sample < note.end:
                    events.setdefault(point.sample, []).append((kind, point.value, point.sequence))
        for tick, writes in self._raw.items():
            if note.start < tick < note.end:
                for write in writes:
                    events.setdefault(tick, []).append(("raw", write, write.sequence))
        for tick, points in self._states.items():
            if note.start < tick < note.end:
                for point in points:
                    events.setdefault(tick, []).append(("state", str(point.value), point.sequence))
        priority = {"wave": 0, "operator": 1, "gain": 2, "pan": 3, "pitch": 4, "state": 5, "raw": 6}
        for values in events.values():
            values.sort(key=lambda event: (event[2], priority[event[0]], event[0]))
        return events

    def _event(self, event: tuple[str, Any, int]) -> bool:
        kind, value, sequence = event
        if kind == "pitch":
            if self._noise_tapped:
                pitch = self._pitch(value)
                self._add("state", f"wf{pitch.register_value}", state_key="tapped_period", sequence=sequence)
                return False
            return True
        if kind == "gain":
            self._volume(value, sequence)
        elif kind == "pan":
            self._pan(value, sequence)
        elif kind == "wave":
            self._voice(value, sequence)
            if self._noise:
                self._noise_tapped = int(value) & 3 == 3
                if self._noise_tapped:
                    self._add("state", f"wf{self._active_pitch.register_value}", state_key="tapped_period", sequence=sequence)
        elif kind == "operator":
            operator, level = value
            registers = self._operator_registers
            if operator not in registers:
                raise ValueError(f"no target register for operator {operator}")
            reg = registers[operator]
            self._raw_token(RawWrite(0, reg & 0xFF, level, sequence, reg >> 8))
        elif kind == "state":
            self._add("state", str(value), sequence=sequence)
        elif kind == "raw":
            self._raw_token(value)
        return False

    def _emit_note(self, note: QNote) -> None:
        pitch = self._pitch(note.pitch)
        self._active_pitch = pitch
        if self._noise:
            self._noise_tapped = note.tag == "sn-noise-tapped"
        self._octave(pitch, note.sequence)
        if note.tag in ("rhythm", "fm4"):
            self._add("state", "m1", state_key="mode", sequence=note.sequence)
        elif note.tag == "fm":
            self._add("state", "m0", state_key="mode", sequence=note.sequence)
        self._voice(note.voice, note.sequence)
        if note.sample_hit is not None:
            self._add("state", "m1", state_key="pcm_mode", sequence=note.sequence)
            self._voice(note.sample_hit.body.body_id, note.sequence)
        if self._noise_tapped:
            self._add("state", f"wf{pitch.register_value}", state_key="tapped_period", sequence=note.sequence)
        for point in note.operator_points:
            if point.sample == note.start:
                self._event(("operator", point.value, point.sequence))
        for macro in note.macros:
            self._add("state", macro, state_key=f"macro:{macro[:2]}", sequence=note.sequence)
        self._volume(note.gain, note.sequence)
        self._pan(note.pan, note.sequence)
        if note.tag.startswith("raw_mask:"):
            value = int(note.tag.split(":", 1)[1])
            target = pitch.register_value
            octave, note_index, fraction = target // 768, (target % 768) // 64, target % 64
            code = note_index if note_index < 3 else note_index + 1 if note_index < 6 else note_index + 2 if note_index < 9 else note_index + 3
            self._raw_token(RawWrite(0, 0x28 + (value & 7), ((octave & 7) << 4) | (code & 15), note.sequence))
            self._raw_token(RawWrite(0, 0x30 + (value & 7), (fraction & 63) << 2, note.sequence))
            self._raw_token(RawWrite(0, 0x08, value, note.sequence))
            self._add("rest", "r", note.end - note.start, sequence=note.sequence)
            self._raw_token(RawWrite(0, 0x08, value & 7, note.end_sequence))
            return
        events = self._control_events(note)
        boundaries = sorted(events)
        first_end = boundaries[0] if boundaries else note.end
        self._add("note", pitch.token(), first_end - note.start, sequence=note.sequence)
        cursor = first_end
        current_pitch = pitch
        for boundary in boundaries:
            for tick in list(self._raw):
                if tick == boundary:
                    self._raw.pop(tick)
            for tick in list(self._states):
                if tick == boundary:
                    self._states.pop(tick)
            self._add("tie", "&", sequence=events[boundary][0][2])
            pitch_change = False
            for event in events[boundary]:
                if event[0] == "pitch":
                    current_pitch = self._pitch(event[1])
                    self._active_pitch = current_pitch
                pitch_change = self._event(event) or pitch_change
            following = [value for value in boundaries if value > boundary]
            next_tick = following[0] if following else note.end
            self._octave(current_pitch, events[boundary][0][2])
            self._add("extend", current_pitch.token(), next_tick - boundary, sequence=events[boundary][0][2])
            cursor = next_tick
        if cursor < note.end:
            self._add("tie", "&", sequence=note.end_sequence)
            self._add("extend", current_pitch.token(), note.end - cursor, sequence=note.end_sequence)
        for macro in note.macros:
            self._add("macro_off", f"{macro[:2]}OF", sequence=note.end_sequence)

    def _render_track(self, track: Track, quantized: Any) -> list[Token]:
        self._raw = {}
        self._states = {}
        for write in track.raw_writes:
            tick = max(0, min(self.end_tick, self.timing.ticks(write.sample)))
            self._raw.setdefault(tick, []).append(write)
        for writes in self._raw.values():
            writes.sort(key=lambda write: write.sequence)
        for point in track.state_points:
            tick = max(0, min(self.end_tick, self.timing.ticks(point.sample)))
            self._states.setdefault(tick, []).append(point)
        for points in self._states.values():
            points.sort(key=lambda point: point.sequence)
        self._tokens = []
        self._state = {}
        self._max_volume = int(track.metadata.get("volume_max", 15))
        self._operator_registers = track.metadata.get("operator_registers", {})
        self._noise = bool(track.metadata.get("noise"))
        self._noise_tapped = False
        self._pan_supported = bool(track.metadata.get("pan_supported", True))
        self._pan_pair = bool(track.metadata.get("pan_pair"))
        self._raw_ports = bool(track.metadata.get("raw_ports"))
        self._add("state", "o4", state_key="octave")
        self._add("state", "l4", state_key="default_length")
        self._add("state", "q0", state_key="gate")
        self._volume(float(track.metadata.get("initial_volume", self._max_volume)))
        if not track.metadata.get("defer_initial_pan"):
            self._pan(int(track.metadata.get("initial_pan", 3)))
        for command in track.initial_state.get("commands", ()):
            self._add("state", str(command))
        cursor = 0
        for note in quantized.notes:
            while cursor < note.start:
                future = [tick for tick in set(self._raw) | set(self._states) if cursor <= tick <= note.start]
                next_raw = min(future) if future else note.start
                if next_raw == cursor:
                    self._emit_raw(cursor)
                    if cursor == note.start:
                        break
                    future.remove(cursor)
                    next_raw = min(future) if future else note.start
                if next_raw > cursor:
                    self._add("rest", "r", next_raw - cursor)
                    cursor = next_raw
                if cursor < note.start:
                    self._emit_raw(cursor)
            if note.start == cursor:
                self._emit_raw(cursor)
            self._emit_note(note)
            cursor = note.end
        while cursor < self.end_tick:
            future = [tick for tick in set(self._raw) | set(self._states) if cursor <= tick <= self.end_tick]
            next_raw = min(future) if future else self.end_tick
            if next_raw == cursor:
                self._emit_raw(cursor)
                future = [tick for tick in set(self._raw) | set(self._states) if tick > cursor]
                next_raw = min(future) if future else self.end_tick
                if next_raw == cursor:
                    break
            self._add("rest", "r", next_raw - cursor)
            cursor = next_raw
        self._emit_raw(self.end_tick)
        if not any(token.duration for token in self._tokens) and self.end_tick:
            self._add("rest", "r", self.end_tick)
        return self._tokens

    def _header_value(self, key: str, value: Any) -> str:
        return f"{key}={_sanitize(value)[:MAX_MML_LINE - len(key) - 1]}"

    def _header(self) -> list[str]:
        gd3 = self.song.gd3
        lines = [
            "'{",
            self._header_value("TitleName", self.song.title),
            self._header_value("GameName", gd3.get("game")),
            self._header_value("SystemName", gd3.get("system")),
            self._header_value("Composer", gd3.get("author")),
            self._header_value("ReleaseDate", gd3.get("date")),
            "Converted=vgm2m2vmml",
            self._header_value("Notes", gd3.get("notes")),
            "Format=VGM",
            "Version=1.71",
            f"ClockCount={self.timing.clock_count}",
            "ModeBeforeSend=None",
            "Octave-Rev=FALSE",
        ]
        if self.song.flags.get("scc_plus"):
            lines.append("IsK052539=TRUE")
        if self.song.flags.get("game_gear_stereo"):
            lines.append("EnableGGStereoDCSG=TRUE")
        lines.append("}")
        return lines

    def _conductor(self) -> list[Token]:
        tokens = [Token("state", f"T{self.timing.bpm}")]
        if self.loop_tick is not None and 0 < self.loop_tick < self.end_tick:
            tokens.append(Token("rest", "r", self.loop_tick))
            tokens.append(Token("loop", "L"))
            tokens.append(Token("rest", "r", self.end_tick - self.loop_tick))
        elif self.loop_tick == 0 and self.end_tick:
            tokens.append(Token("loop", "L"))
            tokens.append(Token("rest", "r", self.end_tick))
        elif self.end_tick:
            tokens.append(Token("rest", "r", self.end_tick))
        return tokens

    def render(self) -> tuple[str, dict[str, Any]]:
        self._quantization_errors: list[float] = []
        self._collapsed_controls = 0
        lines = self._header()
        for definition in self.song.flags.get("definitions", ()):
            lines.extend(str(definition).splitlines())
        for voice in self.song.voices:
            lines.extend(_definition(voice).splitlines())
        for wave in self.song.waves:
            lines.extend(_definition(wave).splitlines())
        lines = [line for source in lines for line in _wrap_definition(source) if len(line) <= MAX_MML_LINE]
        lines.append("'Cn1 " + " ".join(token.render(self.timing.clock_count) for token in self._conductor()))
        track_count = 0
        note_count = 0
        prepared = []
        for track in sorted(self.song.tracks, key=lambda item: item.order):
            if not track.notes and not track.raw_writes:
                continue
            quantized = quantize_track(track, self.timing, self.song.duration_samples, self.song.loop_sample if self.loop else None)
            self._quantization_errors.extend(quantized.onset_errors)
            self._collapsed_controls += quantized.collapsed_controls
            prepared.append((track, quantized))
        macro_definitions: list[str] = []
        macro_count = 0
        if self.optimize:
            macro_definitions, macro_count = optimize_quantized([quantized for _track, quantized in prepared])
        rendered = []
        for track, quantized in prepared:
            tokens = self._render_track(track, quantized)
            if any(token.kind in ("note", "direct") for token in tokens):
                rendered.append((track, tokens))
        alias_definitions: list[str] = []
        token_stats = {"aliases": 0, "repeats": 0, "default_lengths": 0, "redundant_states": 0}
        unoptimized_body = sum(sum(len(token.render(self.timing.clock_count)) for token in tokens) + max(0, len(tokens) - 1) for _track, tokens in rendered)
        if self.optimize:
            rendered, alias_definitions, token_stats = optimize_token_tracks(rendered, self.timing.clock_count)
        # Alias definitions belong before the conductor and tracks.
        conductor_index = next(index for index, line in enumerate(lines) if line.startswith("'Cn1 "))
        wrapped_definitions = [line for definition in macro_definitions + alias_definitions for line in _wrap_definition(definition)]
        lines[conductor_index:conductor_index] = wrapped_definitions
        for track, tokens in rendered:
            track_count += 1
            note_count += sum(token.kind == "note" for token in tokens)
            lines.extend(_track_lines(track, tokens, self.timing.clock_count))
        text = "\ufeff" + "\r\n".join(lines) + "\r\n"
        optimized_body = sum(sum(len(token.render(self.timing.clock_count)) for token in tokens) + max(0, len(tokens) - 1) for _track, tokens in rendered)
        optimized_body += sum(len(definition) + 1 for definition in macro_definitions + alias_definitions)
        stats = {
            "tracks": track_count, "notes": note_count, "voices": len(self.song.voices),
            "samples": len(self.song.samples), "raw_fallbacks": self.raw_fallbacks,
            "collapsed_controls": self._collapsed_controls, "original_chars": max(len(text), len(text) + unoptimized_body - optimized_body),
            "optimized_chars": len(text), "aliases": token_stats["aliases"], "repeats": token_stats["repeats"],
            "default_lengths": token_stats["default_lengths"], "redundant_states": token_stats["redundant_states"],
            "control_macros": macro_count,
        }
        stats.update(quantization_stats(self._quantization_errors))
        return text, stats


def render_mml(song: Song, timing: TimingConfig, *, loop: bool = True, optimize: bool = True) -> tuple[str, dict[str, Any]]:
    return MmlRenderer(song, timing, loop=loop, optimize=optimize).render()

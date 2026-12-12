"""Integer tempo inference; token transforms are layered on this module."""

from __future__ import annotations

from collections import Counter
import math

from .model import Note, Track
from .vgm import VGM_RATE

MIN_TEMPO_BPM = 30
MAX_TEMPO_BPM = 300
_MAX_UNIT_SAMPLES = 20000
_MIN_UNIT_SAMPLES = 64
_PRESELECT_EVENTS = 4000
_SHAPE_NOTES_PER_TRACK = 1200
_MAX_CONTROL_POINTS = 128
_DIVISORS = tuple(1920 // n for n in (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 120, 160, 192, 240, 320, 384, 480, 640, 960, 1920) if 1920 % n == 0)


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _bucketed_mode(values: list[int], bucket: int = 4) -> float:
    return float(Counter(int(round(value / bucket)) * bucket for value in values).most_common(1)[0][0])


def _onset_deltas(tracks: list[Track]) -> tuple[list[list[int]], list[int]]:
    per_track: list[list[int]] = []
    pooled: list[int] = []
    for track in tracks:
        starts = sorted(note.start for note in track.notes)
        deltas = [b - a for a, b in zip(starts, starts[1:]) if 0 < b - a <= _MAX_UNIT_SAMPLES]
        if deltas:
            per_track.append(deltas)
            pooled.extend(deltas)
    return per_track, pooled


def _refine_unit(deltas: list[int], guess: float) -> float:
    usable = [delta for delta in deltas if delta >= 0.6 * guess] or deltas
    weights = tuple(Counter(usable).items())

    def cost(unit: float) -> float:
        total = 0.0
        for delta, count in weights:
            multiple = max(1, round(delta / unit))
            residual = delta - multiple * unit
            total += count * residual * residual / multiple
        return total

    best = guess
    best_cost = cost(best)
    for low, high, steps in ((guess * 0.9, guess * 1.1, 240), (best * 0.995, best * 1.005, 120)):
        for index in range(steps + 1):
            unit = low + (high - low) * index / steps
            value = cost(unit)
            if value < best_cost:
                best, best_cost = unit, value
    return best


def _unit_candidates(per_track: list[list[int]], pooled: list[int]) -> list[float]:
    raw = {_bucketed_mode(pooled), _median([float(value) for value in pooled])}
    for deltas in per_track:
        if len(deltas) >= 8:
            raw.add(_bucketed_mode(deltas))
            raw.add(_median([float(value) for value in deltas]))
    scored: list[tuple[float, float]] = []
    for candidate in sorted(raw):
        if candidate <= 0:
            continue
        unit = _refine_unit(pooled, candidate)
        if not _MIN_UNIT_SAMPLES <= unit <= _MAX_UNIT_SAMPLES:
            continue
        coverage = sum(abs(delta - max(1, round(delta / unit)) * unit) <= 0.06 * max(1, round(delta / unit)) * unit for delta in pooled) / len(pooled)
        if any(abs(unit - old) <= 0.015 * old for _coverage, old in scored):
            continue
        scored.append((coverage, unit))
    if not scored:
        return []
    best = max(coverage for coverage, _unit in scored)
    near = [unit for coverage, unit in scored if coverage >= best - 0.15]
    return [max(near)]


def _tempo_candidates(units: list[float], rate: int) -> tuple[list[int], set[int]]:
    candidates = {120}
    lattice: set[int] = set()
    for unit in units:
        for factor in (0.5, 1.0, 2.0):
            pulse = unit * factor
            for ticks in _DIVISORS:
                if ticks < 60:
                    continue
                exact = 5512.5 * ticks / pulse
                bpm = round(exact)
                if MIN_TEMPO_BPM <= bpm <= MAX_TEMPO_BPM:
                    candidates.add(bpm)
                    lattice.add(bpm)
    if rate:
        for bpm in range(MIN_TEMPO_BPM, MAX_TEMPO_BPM + 1):
            if abs(8.0 * bpm / rate - round(8.0 * bpm / rate)) < 1e-7:
                candidates.add(bpm)
    return sorted(candidates), lattice


def _sampled_events(tracks: list[Track]) -> list[int]:
    events = [note.start for track in tracks for note in track.notes]
    if len(events) > _PRESELECT_EVENTS:
        events = events[::max(1, len(events) // _PRESELECT_EVENTS)]
    return events


def _preselect(candidates: list[int], events: list[int]) -> list[int]:
    if len(candidates) <= 48 or not events:
        return candidates
    scored = []
    for bpm in candidates:
        scale = bpm / 5512.5
        error = sum(abs(sample * scale - round(sample * scale)) for sample in events) / len(events)
        scored.append((error, bpm))
    scored.sort()
    keep = {bpm for _error, bpm in scored[:48]}
    keep.add(120)
    return sorted(keep)


def _control_times(note: Note) -> list[int]:
    times = [point.sample for name in ("pitch", "gain", "pan", "wave", "operator") for point in getattr(note, f"{name}_points")]
    ordered = sorted(set(times))
    if len(ordered) > _MAX_CONTROL_POINTS:
        ordered = ordered[::max(1, len(ordered) // _MAX_CONTROL_POINTS)]
    return ordered


def _duration_cost(ticks: int) -> float:
    ticks = max(1, ticks)
    if ticks <= 1920 and 1920 % ticks == 0:
        return float(len(str(1920 // ticks)))
    return float(len(str(min(ticks, 65535))) + 1 + max(0, (ticks - 1) // 65535) * 4)


def _shape_cost(sampled: list[list[Note]], bpm: int, total_samples: int) -> float:
    scale = bpm / 5512.5
    end_tick = round(total_samples * scale)
    total_cost = 0.0
    alignment_sum = 0.0
    alignment_count = 0
    units = 0
    for notes in sampled:
        previous_end = None
        for note in notes:
            start = max(0, min(end_tick, round(note.start * scale)))
            end = max(start + 1, min(end_tick, round(note.end * scale)))
            controls = sorted({round(sample * scale) for sample in _control_times(note) if start < round(sample * scale) < end})
            boundaries = [start, *controls, end]
            for left, right in zip(boundaries, boundaries[1:]):
                duration = max(1, right - left)
                total_cost += _duration_cost(duration) + 8.0 * (right != end)
                if duration < 24:
                    total_cost += 12.0 * (24 - duration) / 24
            for sample in (note.start, note.end, *_control_times(note)):
                value = sample * scale
                alignment_sum += abs(value - round(value))
                alignment_count += 1
            if previous_end is not None and start > previous_end:
                total_cost += _duration_cost(start - previous_end) + 1
            previous_end = end
            units += 1
        if previous_end is not None and end_tick > previous_end:
            total_cost += _duration_cost(end_tick - previous_end) + 1
    alignment = alignment_sum / alignment_count if alignment_count else 0.0
    return (total_cost + 10.0 * alignment) / max(1, units)


def detect_bpm(tracks: list[Track], total_samples: int, rate: int = 60) -> tuple[int, float]:
    per_track, pooled = _onset_deltas(tracks)
    if len(pooled) < 24:
        return 120, 0.0
    units = _unit_candidates(per_track, pooled)
    candidates, lattice = _tempo_candidates(units, rate)
    candidates = _preselect(candidates, _sampled_events(tracks))
    sampled: list[list[Note]] = []
    for track in tracks:
        notes = sorted(track.notes, key=lambda note: (note.start, note.sequence))
        if len(notes) > _SHAPE_NOTES_PER_TRACK:
            step = len(notes) / _SHAPE_NOTES_PER_TRACK
            notes = [notes[round(index * step)] for index in range(_SHAPE_NOTES_PER_TRACK)]
        sampled.append(notes)
    best_bpm = 120
    best_cost = math.inf
    for bpm in candidates:
        cost = _shape_cost(sampled, bpm, total_samples)
        if bpm not in lattice:
            cost += 0.5
        cost += abs(bpm - 120) * 1e-6
        if cost < best_cost:
            best_bpm, best_cost = bpm, cost
    return best_bpm, best_cost


def _note_series(note, kind: str) -> tuple[list[int], int, int] | None:
    if kind == "pitch" and not note.pitch_octave_scaling:
        return None
    if kind == "pitch":
        initial = getattr(note.pitch, "register_value", None)
        points = note.pitch_points
    else:
        initial = round(note.gain)
        points = note.gain_points
    if initial is None or not points or note.end <= note.start:
        return None
    duration = note.end - note.start
    offsets = [point.sample - note.start for point in points]
    if any(offset <= 0 or offset >= duration for offset in offsets):
        return None
    step = duration
    for offset in offsets:
        step = math.gcd(step, offset)
    if step <= 0:
        return None
    count = duration // step
    if count < 4 or count > 1024:
        return None
    values = [int(initial)]
    event_map = {point.sample - note.start: point.value for point in points}
    current = int(initial)
    for index in range(1, count):
        event = event_map.get(index * step)
        if event is not None:
            current = event.register_value if kind == "pitch" else round(event)
            if current is None:
                return None
        values.append(int(current))
    if len(set(values)) < 2:
        return None
    return values, step, int(initial)


def _cycle_body(values: list[int]) -> tuple[int, int] | None:
    count = len(values)
    best: tuple[int, int, int] | None = None
    for start in range(0, min(count - 3, 128)):
        for period in range(2, min(128, (count - start) // 2) + 1):
            if all(values[index] == values[start + (index - start) % period] for index in range(start, count)):
                candidate = (start + period, start, period)
                if best is None or candidate < best:
                    best = candidate
    return None if best is None else (best[1], best[2])


def _macro_operations(values: list[int], step: int, cycle: tuple[int, int] | None) -> tuple[list[tuple], int] | None:
    count = len(values)
    loop_start: int | None = None
    body = values
    if cycle is not None:
        loop_start, period = cycle
        body = values[:loop_start + period + 1]
        loop_start += 1
    else:
        final = values[-1]
        first_final = count - 1
        while first_final > 0 and values[first_final - 1] == final:
            first_final -= 1
        if count - first_final < 4 or first_final < 3:
            return None
        body = values[:first_final + 1]
    if len(set(body)) < 2:
        return None
    deltas: list[int] = []
    previous = values[0]
    for index, value in enumerate(body):
        deltas.append(value - previous if index else 0)
        previous = value
    operations: list[tuple] = [("clock", step)]
    index = 0
    while index < len(deltas):
        if loop_start is not None and index == loop_start:
            operations.append(("loop",))
        if deltas[index] == 0:
            end = index + 1
            while end < len(deltas) and deltas[end] == 0 and (loop_start is None or end != loop_start):
                end += 1
            run = end - index
            if run >= 3 and step * run <= 65535:
                operations.append(("clock", step * run))
                operations.append(("delta", 0))
                operations.append(("clock", step))
                index = end
                continue
        operations.append(("delta", deltas[index]))
        index += 1
    if loop_start is None:
        operations.append(("end",))
    return operations, len(body)


def _simulate_macro(operations: list[tuple], count: int, initial: int, sign: int, step: int, scale: int = 1) -> list[int] | None:
    output: list[int] = []
    value = initial
    pointer = 0
    loop_pointer: int | None = None
    clock = 1
    transitions = 0
    while len(output) < count and transitions < count * 8 + 32:
        transitions += 1
        if pointer >= len(operations):
            if loop_pointer is None:
                return None
            pointer = loop_pointer
        operation = operations[pointer]
        pointer += 1
        kind = operation[0]
        if kind == "clock":
            clock = operation[1]
        elif kind == "loop":
            loop_pointer = pointer
        elif kind == "delta":
            value += math.trunc(sign * operation[1] / scale)
            output.extend([value] * max(1, clock // step))
        elif kind == "end":
            output.extend([value] * (count - len(output)))
            return output
    return output[:count] if len(output) >= count else None


def optimize_quantized(tracks: list) -> tuple[list[str], int]:
    """Emit only ARP/VAR definitions whose forward values are exactly equal."""
    definitions: list[str] = []
    registry: dict[tuple, int] = {}
    next_ids = {"pitch": 0, "gain": 0}
    for track in tracks:
        for note in track.notes:
            for kind in ("pitch", "gain"):
                series = _note_series(note, kind)
                if series is None:
                    continue
                values, step, initial = series
                cycle = _cycle_body(values)
                encoded = _macro_operations(values, step, cycle)
                if encoded is None:
                    continue
                operations, body_length = encoded
                if body_length >= len(values) and len(values) < 8:
                    continue
                scale = 1
                if kind == "pitch" and note.pitch_octave_scaling:
                    scale = 1 << max(0, note.pitch.octave - 1)
                if kind == "pitch":
                    operations = [(operation[0], -operation[1] * scale) if operation[0] == "delta" else operation for operation in operations]
                sign = -1 if kind == "pitch" else 1
                expected = _simulate_macro(operations, len(values), initial, sign, step, scale)
                if expected != values:
                    continue
                key = (kind, tuple(operations))
                macro_id = registry.get(key)
                if macro_id is None:
                    if next_ids[kind] >= 256:
                        continue
                    macro_id = next_ids[kind]
                    next_ids[kind] += 1
                    registry[key] = macro_id
                    prefix = "ARP" if kind == "pitch" else "VAR"
                    mode = 3 if kind == "pitch" else 0
                    pieces = []
                    for operation in operations:
                        if operation[0] == "clock":
                            pieces.append(f"#{operation[1]}")
                        elif operation[0] == "loop":
                            pieces.append("|")
                        elif operation[0] == "delta":
                            pieces.append(str(operation[1]))
                        else:
                            pieces.append("e")
                    definitions.append(f"'@ {prefix} {macro_id},{mode}," + ",".join(pieces))
                note.macros.append(f"{'AP' if kind == 'pitch' else 'VP'}{macro_id}")
                if kind == "pitch":
                    note.pitch_points = []
                else:
                    note.gain_points = []
    return definitions, len(definitions)


def _token_identity(token) -> tuple:
    return token.kind, token.text, token.duration, token.state_key, token.use_default


def _text_length(tokens: list) -> int:
    return sum(len(token.render(1920)) for token in tokens) + max(0, len(tokens) - 1)


def _default_lengths(rendered: list[tuple], clock_count: int) -> int:
    from .timing import length_suffix

    applied = 0
    for _track, tokens in rendered:
        counts = Counter(token.duration for token in tokens if token.kind in ("note", "rest") and 0 < token.duration <= 65535)
        if not counts:
            continue
        duration, count = min(counts.items(), key=lambda item: (-item[1], len(length_suffix(item[0], clock_count)), item[0]))
        if count < 4:
            continue
        suffix = length_suffix(duration, clock_count)
        if count * len(suffix) - len(suffix) - 1 <= 0:
            continue
        for token in tokens:
            if token.kind == "state" and token.state_key == "default_length":
                token.text = "l" + suffix
            elif token.kind in ("note", "rest") and token.duration == duration:
                token.use_default = True
        applied += 1
    return applied


def _remove_redundant_states(rendered: list[tuple]) -> int:
    removed = 0
    for track_index, (_track, tokens) in enumerate(rendered):
        state: dict[str, str] = {}
        output = []
        for token in tokens:
            if token.kind in ("direct", "loop"):
                state.clear()
                output.append(token)
                continue
            if token.kind == "state" and token.state_key:
                if state.get(token.state_key) == token.text:
                    removed += 1
                    continue
                state[token.state_key] = token.text
            output.append(token)
        rendered[track_index] = (_track, output)
    return removed


def _safe_phrase(tokens: list) -> bool:
    return bool(tokens) and all(token.kind in ("note", "rest") and token.duration > 0 for token in tokens) and sum(token.kind == "note" for token in tokens) >= 3


def _contexts(tokens: list) -> list[tuple | None]:
    contexts: list[tuple | None] = []
    state: dict[str, str] = {}
    safe = True
    for token in tokens:
        contexts.append(tuple(sorted(state.items())) if safe else None)
        if token.kind in ("direct", "loop"):
            safe = False
        elif token.kind == "state" and token.state_key:
            state[token.state_key] = token.text
    return contexts


def _aliases(rendered: list[tuple], clock_count: int) -> tuple[list[str], int]:
    occurrences: dict[tuple, list[tuple[int, int]]] = {}
    contexts = [_contexts(tokens) for _track, tokens in rendered]
    for track_index, (_track, tokens) in enumerate(rendered):
        for size in (4, 6, 8, 12, 16, 24, 32):
            for start in range(0, len(tokens) - size + 1):
                body = tokens[start:start + size]
                if not _safe_phrase(body) or contexts[track_index][start] is None:
                    continue
                key = tuple(_token_identity(token) for token in body)
                occurrences.setdefault(key, []).append((track_index, start))
    ranked = []
    for body, places in occurrences.items():
        if len(places) < 2:
            continue
        context = {contexts[track][start] for track, start in places}
        if len(context) != 1:
            continue
        body_text = " ".join(token.render(clock_count) for token in rendered[places[0][0]][1][places[0][1]:places[0][1] + len(body)])
        if len(body_text) + 4 > 200:
            continue
        saving = len(places) * (len(body_text) - 3) - len(body_text) - 4
        if saving > 0:
            ranked.append((saving, len(body), body_text, body))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    definitions: list[str] = []
    for _saving, _size, body_text, body in ranked:
        pattern = tuple(body)
        replaced = 0
        candidate = []
        for track_index, (_track, tokens) in enumerate(rendered):
            output = []
            index = 0
            while index < len(tokens):
                if tuple(_token_identity(token) for token in tokens[index:index + len(pattern)]) == pattern:
                    block = tokens[index:index + len(pattern)]
                    alias = type(block[0])("alias", "", sum(token.duration for token in block))
                    output.append(alias)
                    index += len(pattern)
                    replaced += 1
                else:
                    output.append(tokens[index])
                    index += 1
            candidate.append((rendered[track_index][0], output))
        if replaced < 2 or replaced * (len(body_text) - 3) - len(body_text) - 4 <= 0:
            continue
        name = f"%m{len(definitions)}"
        for _track, tokens in candidate:
            for token in tokens:
                if token.kind == "alias" and not token.text:
                    token.text = name
        rendered[:] = candidate
        definitions.append(f"'{name} {body_text}")
    return definitions, len(definitions)


def _repeats(rendered: list[tuple]) -> int:
    count = 0
    for track_index, (track, tokens) in enumerate(rendered):
        output = []
        index = 0
        while index < len(tokens):
            best = None
            for size in range(min(32, (len(tokens) - index) // 2), 0, -1):
                block = tokens[index:index + size]
                if not _safe_phrase(block):
                    continue
                identity = [_token_identity(token) for token in block]
                repetitions = 1
                while [_token_identity(token) for token in tokens[index + repetitions * size:index + (repetitions + 1) * size]] == identity:
                    repetitions += 1
                if repetitions >= 2:
                    body_length = _text_length(block)
                    if repetitions * body_length - (body_length + repetitions + 4) > 0:
                        best = (block, repetitions)
                        break
            if best is None:
                output.append(tokens[index])
                index += 1
                continue
            block, repetitions = best
            output.append(type(block[0])("repeat_start", "["))
            output.extend(block)
            output.append(type(block[0])("repeat_end", f"]{repetitions}"))
            index += len(block) * repetitions
            count += 1
        rendered[track_index] = (track, output)
    return count


def optimize_token_tracks(rendered: list[tuple], clock_count: int) -> tuple[list[tuple], list[str], dict[str, int]]:
    default_lengths = _default_lengths(rendered, clock_count)
    redundant = _remove_redundant_states(rendered)
    definitions, aliases = _aliases(rendered, clock_count)
    repeats = _repeats(rendered)
    return rendered, definitions, {"aliases": aliases, "repeats": repeats, "default_lengths": default_lengths, "redundant_states": redundant}

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.model import ControlPoint, Note, Song, Track
from vgm2m2vmml.mml import render_mml
from vgm2m2vmml.pitch import TargetPitch
from vgm2m2vmml.timing import TimingConfig, quantize_track
from vgm2m2vmml.optimize import optimize_quantized
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import gg, make_vgm, sn, wait


def load(data: bytes):
    temporary = tempfile.TemporaryDirectory()
    path = Path(temporary.name) / "song.vgm"
    path.write_bytes(data)
    vgm = load_vgm(path)
    temporary.cleanup()
    return vgm


def exact_fixture() -> bytes:
    commands = sn(0x8E) + sn(0x0F) + wait(100) + sn(0x90) + wait(37) + sn(0x8E) + sn(0x10) + wait(70000 - 137) + sn(0x9F)
    return make_vgm(commands, raw_clocks={0x0C: 3_579_545}, loop_samples=70000 - 100, loop_command_offset=7)


class Sn76489Tests(unittest.TestCase):
    def test_exact_key_pitch_and_loop_reconstruction(self) -> None:
        result = convert_vgm(load(exact_fixture()), timing="exact", optimize=False)
        self.assertEqual(result.stats["notes"], 2)
        self.assertIn("r#100", result.text)
        self.assertIn("a\\-1", result.text)
        self.assertIn("L", result.text)
        self.assertEqual(result.warnings, [])
        vgm = load(exact_fixture())
        from vgm2m2vmml.chips import extract_sn76489
        extracted = extract_sn76489(vgm)
        note = extracted.tracks[0].notes[0]
        self.assertEqual((note.start, note.end), (0, 70000))
        self.assertEqual(note.pitch.register_value, 254)
        self.assertEqual(note.gain_points[0].sample, 100)
        self.assertEqual(note.pitch_points[0].sample, 137)
        self.assertEqual(note.pitch_points[0].value.register_value, 270)

    def test_musical_mode_has_bounded_onset_error(self) -> None:
        result = convert_vgm(load(exact_fixture()), timing="musical", bpm=120, optimize=False)
        self.assertIn("ClockCount=1920", result.text)
        self.assertLessEqual(result.stats["max_onset_error_samples"], 5512.5 / 120 / 2)

    def test_second_instance_and_game_gear_pan(self) -> None:
        commands = gg(0xEF) + sn(0x8E) + sn(0x0F) + sn(0x90)
        commands += sn(0x8E, second=True) + sn(0x0F, second=True) + sn(0x90, second=True) + wait(100) + sn(0x9F) + sn(0x9F, second=True)
        vgm = load(make_vgm(commands, raw_clocks={0x0C: 3_579_545 | 0x40000000}, extra_clocks=[(0, 1_789_772)]))
        result = convert_vgm(vgm, timing="exact", optimize=False)
        self.assertIn("'S1", result.text)
        self.assertIn("'Ss1", result.text)
        self.assertIn(" p1 ", result.text)
        self.assertIn("a#", result.text)

    def test_noise_mode_and_tapped_period(self) -> None:
        commands = sn(0xCE) + sn(0x0F) + sn(0xE7) + sn(0xF0) + wait(100) + sn(0xE4) + wait(100) + sn(0xFF)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x0C: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("'S4", result.text)
        self.assertIn("w7 wf254", result.text)
        self.assertIn("w4", result.text)

    def test_unrepresentable_noise_polarity_warns(self) -> None:
        data = bytearray(exact_fixture())
        data[0x2B] = 0x02
        result = convert_vgm(load(bytes(data)), timing="exact", optimize=False)
        self.assertTrue(any("noise polarity will differ" in warning for warning in result.warnings))

    def test_exact_cycle_becomes_arp_but_near_cycle_does_not(self) -> None:
        timing = TimingConfig.create("exact", None, [], 64)
        track = Track("sn76489", 0, 0, "S1", 0)
        track.metadata["sn_arp_scaling"] = True
        first = TargetPitch(3, 9, 0, 254)
        second = TargetPitch(3, 9, 0, 270)
        note = Note(0, 64, first)
        note.pitch_points = [ControlPoint(tick, second if (tick // 8) % 2 else first, tick) for tick in range(8, 64, 8)]
        track.notes = [note]
        quantized = quantize_track(track, timing, 64, None)
        definitions, count = optimize_quantized([quantized])
        self.assertEqual(count, 1)
        self.assertIn("'@ ARP 0,3,#8,0,|", definitions[0])
        self.assertEqual(quantized.notes[0].macros, ["AP0"])
        self.assertEqual(quantized.notes[0].pitch_points, [])

        note.pitch_points[-1] = ControlPoint(56, TargetPitch(3, 9, 0, 280), 56)
        quantized = quantize_track(track, timing, 64, None)
        definitions, count = optimize_quantized([quantized])
        self.assertEqual(count, 0)
        self.assertTrue(quantized.notes[0].pitch_points)

    def test_default_lengths_aliases_and_repeats_reduce_text(self) -> None:
        tracks = []
        for index in range(2):
            track = Track("sn76489", 0, index, f"S{index + 1}", index)
            track.notes = [Note(t * 100, (t + 1) * 100, TargetPitch(3, 9, 0), sequence=t) for t in range(8)]
            tracks.append(track)
        song = Song(Path("x.vgm"), "x", 800, None, {}, tracks=tracks)
        timing = TimingConfig.create("exact", None, [], 800)
        plain, _ = render_mml(song, timing, optimize=False)
        optimized, stats = render_mml(song, timing, optimize=True)
        self.assertIn("l#100", optimized)
        self.assertIn("'%m0", optimized)
        self.assertLess(len(optimized), len(plain))
        self.assertGreaterEqual(stats["aliases"], 1)


if __name__ == "__main__":
    unittest.main()

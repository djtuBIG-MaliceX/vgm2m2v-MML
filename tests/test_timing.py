from __future__ import annotations

import unittest

from vgm2m2vmml.model import ControlPoint, Note, Track
from vgm2m2vmml.optimize import detect_bpm
from vgm2m2vmml.pitch import sn_target_period
from vgm2m2vmml.timing import TimingConfig, length_suffix, quantize_track


def track_with_notes(starts: list[int], duration: int) -> Track:
    track = Track("sn76489", 0, 0, "S1", 0)
    track.notes = [Note(start, start + duration, None, sequence=index) for index, start in enumerate(starts)]
    return track


class TimingTests(unittest.TestCase):
    def test_exact_and_musical_tick_formulas(self) -> None:
        exact = TimingConfig.create("exact", None, [], 1000)
        self.assertEqual(exact.clock_count, 88200)
        self.assertEqual(exact.ticks(137), 137)
        musical = TimingConfig.create("musical", 120, [], 1000)
        self.assertEqual(musical.clock_count, 1920)
        self.assertEqual(musical.ticks(11025), 240)
        self.assertEqual(musical.ticks(22050), 480)
        with self.assertRaises(ValueError):
            TimingConfig.create("exact", 120, [], 1000)

    def test_tempo_detection_requires_24_deltas_and_prefers_120(self) -> None:
        sparse = track_with_notes([index * 22050 for index in range(23)], 1000)
        self.assertEqual(detect_bpm([sparse], 24 * 22050)[0], 120)
        regular = track_with_notes([index * 22050 for index in range(25)], 22050)
        self.assertEqual(detect_bpm([regular], 26 * 22050)[0], 120)

    def test_sn_clock_compensation_uses_raw_pitch_shift(self) -> None:
        default = sn_target_period(0xFE, 3_579_545)
        self.assertEqual(default.register_value, 254)
        self.assertEqual(default.token(), "a\\-1\\")
        self.assertEqual((default.octave, default.note), (3, 9))
        half_clock = sn_target_period(0xFE, 1_789_772)
        self.assertEqual(half_clock.register_value, 508)
        self.assertEqual(half_clock.token(), "a")

    def test_duration_limits_and_conventional_lengths(self) -> None:
        self.assertEqual(length_suffix(480), "4")
        self.assertEqual(length_suffix(100), "#100")
        self.assertEqual(length_suffix(65536), "#65535^#1")
        self.assertEqual(length_suffix(480, 88200), "#480")

    def test_quantization_collapses_controls_and_preserves_retrigger(self) -> None:
        timing = TimingConfig.create("exact", None, [], 1000)
        track = Track("sn76489", 0, 0, "S1", 0)
        note = Note(0, 100, None)
        note.gain_points = [ControlPoint(10, 4, 0), ControlPoint(10, 5, 1)]
        track.notes = [note]
        quantized = quantize_track(track, timing, 1000, None)
        self.assertEqual(len(quantized.notes[0].gain_points), 1)
        self.assertEqual(quantized.notes[0].gain_points[0].value, 5)
        self.assertEqual(quantized.collapsed_controls, 1)

        musical = TimingConfig.create("musical", 1, [], 100000)
        track.notes = [Note(0, 50000, None, sequence=0), Note(1, 50000, None, sequence=1)]
        quantized = quantize_track(track, musical, 100000, None)
        self.assertEqual(len(quantized.notes), 2)
        self.assertEqual(quantized.notes[0].end, quantized.notes[1].start)
        self.assertEqual(quantized.notes[1].start, quantized.notes[0].start + 1)

        track.notes = [Note(0, 50000, None, sequence=0), Note(1, 50000, None, sequence=1), Note(2, 50000, None, sequence=2)]
        quantized = quantize_track(track, musical, 100000, None)
        self.assertEqual([note.start for note in quantized.notes], [0, 1, 2])
        self.assertTrue(all(note.end > note.start for note in quantized.notes))


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

from pathlib import Path
import unittest

from vgm2m2vmml.mml import render_mml
from vgm2m2vmml.model import ControlPoint, Note, RawWrite, Song, Track
from vgm2m2vmml.pitch import TargetPitch, sn_target_period
from vgm2m2vmml.timing import TimingConfig


def make_song(*, loop: int | None = None, duration: int = 200) -> tuple[Song, Track]:
    track = Track("sn76489", 0, 0, "S1", 0)
    song = Song(Path("source.vgm"), "Title;{x}", duration, loop, {"game": "Game", "notes": "one\ntwo"}, tracks=[track])
    return song, track


class MmlTests(unittest.TestCase):
    def test_header_encoding_tempo_and_sanitizing(self) -> None:
        song, track = make_song()
        track.notes = [Note(0, 100, sn_target_period(0xFE, 3_579_545))]
        song.flags["game_gear_stereo"] = True
        text, stats = render_mml(song, TimingConfig.create("exact", None, [], 200))
        self.assertTrue(text.startswith("\ufeff'{\r\n"))
        self.assertIn("TitleName=Title,(x)", text)
        self.assertIn("Notes=one two", text)
        self.assertIn("ClockCount=88200", text)
        self.assertIn("EnableGGStereoDCSG=TRUE", text)
        self.assertIn("'Cn1 T120 r#200", text)
        self.assertIn("a\\-1\\#100", text)
        self.assertIn(" o3 ", text)
        self.assertEqual(stats["notes"], 1)

    def test_loop_splits_held_note_and_pads_conductor(self) -> None:
        song, track = make_song(loop=100)
        track.notes = [Note(0, 200, TargetPitch(3, 9, 0))]
        text, _stats = render_mml(song, TimingConfig.create("exact", None, [], 200))
        self.assertIn("'Cn1 T120 r#100 L r#100", text)
        track_line = next(line for line in text.splitlines() if line.startswith("'S1"))
        self.assertEqual(track_line.count(" a#100"), 2)
        no_loop, _stats = render_mml(song, TimingConfig.create("exact", None, [], 200), loop=False)
        self.assertNotIn(" L ", no_loop)

    def test_mid_note_pitch_gain_and_raw_write_do_not_retrigger(self) -> None:
        song, track = make_song(duration=100)
        first = TargetPitch(3, 9, 0)
        second = TargetPitch(3, 10, 0)
        note = Note(0, 100, first)
        note.pitch_points = [ControlPoint(50, second, 1)]
        note.gain_points = [ControlPoint(50, 7, 2)]
        track.notes = [note]
        track.raw_writes = [RawWrite(50, 1, 2, 3)]
        text, stats = render_mml(song, TimingConfig.create("exact", None, [], 100))
        self.assertIn("a#50 & v7 y$01,$02 a+#50", text)
        self.assertEqual(stats["notes"], 1)
        self.assertEqual(stats["raw_fallbacks"], 1)

    def test_every_line_stays_within_200_columns(self) -> None:
        song, track = make_song(duration=1000)
        song.title = "x" * 400
        track.notes = [Note(index * 10, index * 10 + 10, TargetPitch(3, 9, -index), sequence=index) for index in range(100)]
        text, _stats = render_mml(song, TimingConfig.create("exact", None, [], 1000))
        self.assertTrue(all(len(line) <= 200 for line in text.splitlines()))
        self.assertTrue(sum(line.startswith("'S1 ") for line in text.splitlines()) > 1)
        self.assertTrue(all(len(line) <= 200 for line in text.splitlines()))

    def test_long_duration_uses_direct_clock_pieces(self) -> None:
        song, track = make_song(duration=70000)
        track.notes = [Note(0, 70000, TargetPitch(3, 9, 0))]
        text, _stats = render_mml(song, TimingConfig.create("exact", None, [], 70000))
        self.assertIn("a#65535^#4465", text)


if __name__ == "__main__":
    unittest.main()

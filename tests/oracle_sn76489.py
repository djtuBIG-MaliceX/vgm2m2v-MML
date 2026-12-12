from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.model import ControlPoint, Note, Song, Track
from vgm2m2vmml.mml import render_mml
from vgm2m2vmml.pitch import TargetPitch
from vgm2m2vmml.timing import TimingConfig
from vgm2m2vmml.vgm import load_vgm
from oracle import compiled_writes, compile_mml, mvc_available
from vgm_builder import gg, make_vgm, sn, wait


def fixture() -> bytes:
    commands = sn(0x8E) + sn(0x0F) + wait(100) + sn(0x90) + wait(37) + sn(0x8E) + sn(0x10) + wait(70000 - 137) + sn(0x9F)
    return make_vgm(commands, raw_clocks={0x0C: 3_579_545})


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class Sn76489OracleTests(unittest.TestCase):
    def convert(self, optimize: bool):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        source = Path(temporary.name) / "source.vgm"
        source.write_bytes(fixture())
        return convert_vgm(load_vgm(source), timing="exact", optimize=optimize)

    def test_compile_reparse_and_optimized_equality(self) -> None:
        plain = self.convert(False)
        optimized = self.convert(True)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "space ü"
            plain_vgm = compile_mml(plain.text, root, "plain")
            optimized_vgm = compile_mml(optimized.text, root, "optimized")
            plain_writes = compiled_writes(plain_vgm)
            optimized_writes = compiled_writes(optimized_vgm)
            self.assertEqual(plain_writes, optimized_writes)
            sn_writes = [write for write in plain_writes if write[1] == "sn76489" and write[2] == 0 and write[3] == 0]
            self.assertIn((100, "sn76489", 0, 0, 0x90, mock.ANY), sn_writes)
            self.assertIn((137, "sn76489", 0, 0, 0x10, mock.ANY), sn_writes)
            self.assertIn((70000, "sn76489", 0, 0, 0x9F, mock.ANY), sn_writes)

    def test_noise_dual_instance_and_stereo_roundtrip(self) -> None:
        commands = gg(0xEF) + sn(0x8E) + sn(0x0F) + sn(0x90) + sn(0xCE) + sn(0x0F) + sn(0xE7) + sn(0xF0)
        commands += sn(0x8E, second=True) + sn(0x0F, second=True) + sn(0x90, second=True)
        commands += wait(64) + sn(0xE4) + sn(0x9F) + sn(0x9F, second=True) + wait(64) + sn(0xFF)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x0C: 3_579_545 | 0x40000000}, extra_clocks=[(0, 3_579_545)]))
            vgm = load_vgm(source)
            plain = convert_vgm(vgm, timing="exact", optimize=False)
            optimized = convert_vgm(vgm, timing="exact", optimize=True)
            plain_vgm = compile_mml(plain.text, Path(directory), "plain")
            optimized_vgm = compile_mml(optimized.text, Path(directory), "optimized")
            self.assertEqual(compiled_writes(plain_vgm), compiled_writes(optimized_vgm))
            writes = compiled_writes(optimized_vgm)
            self.assertTrue(any(write[1] == "sn76489" and write[2] == 1 for write in writes))
            self.assertTrue(any(write[3] == 1 and write[4] == 0xEF for write in writes))
            self.assertTrue(any(write[4] == 0xE7 for write in writes))

    def test_structural_loop_offset_roundtrip(self) -> None:
        commands = sn(0x8E) + sn(0x0F) + wait(100) + sn(0x90) + wait(100) + sn(0x9F)
        data = make_vgm(commands, raw_clocks={0x0C: 3_579_545}, loop_samples=100, loop_command_offset=7)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.vgm"
            source.write_bytes(data)
            result = convert_vgm(load_vgm(source), timing="exact")
            output = compile_mml(result.text, Path(directory), "loop")
            self.assertEqual(load_vgm(output).loop_sample, 100)

    def test_arp_and_var_macros_match_explicit_controls(self) -> None:
        commands = sn(0x8E) + sn(0x0F) + sn(0x90)
        for tick in range(8, 64, 8):
            commands += wait(8)
            if tick % 16 == 0:
                commands += sn(0x8E) + sn(0x0F)
            else:
                commands += sn(0x8E) + sn(0x10)
            if tick in (16, 48):
                commands += sn(0x91)
            elif tick == 32:
                commands += sn(0x90)
        commands += wait(8) + sn(0x9F)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x0C: 3_579_545}))
            vgm = load_vgm(source)
            plain = convert_vgm(vgm, timing="exact", optimize=False)
            optimized = convert_vgm(vgm, timing="exact", optimize=True)
            self.assertIn("'@ ARP", optimized.text)
            self.assertIn("'@ VAR", optimized.text)
            plain_vgm = compile_mml(plain.text, Path(directory), "plain")
            optimized_vgm = compile_mml(optimized.text, Path(directory), "optimized")
            plain_writes = compiled_writes(plain_vgm)
            optimized_writes = compiled_writes(optimized_vgm)
            # Corex64 restores macro-base pitch/volume immediately before key-off.
            # Those same-tick cleanup writes have no audible interval; compare through
            # the final control tick and require the key-off itself separately.
            self.assertEqual([w for w in plain_writes if w[0] < 64], [w for w in optimized_writes if w[0] < 64])
            for writes in (plain_writes, optimized_writes):
                self.assertTrue(any(w[0] == 64 and w[1] == "sn76489" and w[4] == 0x9F for w in writes))

    def test_musical_raw_shift_does_not_absorb_length(self) -> None:
        track = Track("sn76489", 0, 0, "S1", 0)
        track.notes = [Note(0, 11025, TargetPitch(3, 9, -1))]
        song = Song(Path("x.vgm"), "x", 11025, None, {}, tracks=[track])
        text, _ = render_mml(song, TimingConfig.create("musical", 120, [], 11025), optimize=False)
        self.assertIn("a\\-1\\8", text)
        with tempfile.TemporaryDirectory() as directory:
            output = compile_mml(text, Path(directory), "musical")
            self.assertEqual(load_vgm(output).duration_samples, 11025)

    def test_long_macro_definitions_wrap_and_compile(self) -> None:
        track = Track("sn76489", 0, 0, "S1", 0)
        track.metadata["sn_arp_scaling"] = True
        first = TargetPitch(3, 9, 0, 254)
        note = Note(0, 400, first)
        note.pitch_points = [
            ControlPoint(tick, TargetPitch(3, 9, 0, 254 + (tick * tick) % 101), tick)
            for tick in range(4, 380, 4)
        ]
        note.pitch_points.extend(
            ControlPoint(tick, TargetPitch(3, 9, 0, 300), tick)
            for tick in range(384, 400, 4)
        )
        track.notes = [note]
        song = Song(Path("x.vgm"), "x", 400, None, {}, tracks=[track])
        text, _ = render_mml(song, TimingConfig.create("exact", None, [], 400), optimize=True)
        self.assertIn("'@ ARP", text)
        self.assertTrue(all(len(line) <= 200 for line in text.splitlines()))
        with tempfile.TemporaryDirectory() as directory:
            output = compile_mml(text, Path(directory), "long_macro")
            self.assertEqual(load_vgm(output).duration_samples, 400)

    def test_alias_definition_compiles_with_identical_events(self) -> None:
        tracks = []
        for index in range(2):
            track = Track("sn76489", 0, index, f"S{index + 1}", index)
            track.notes = [Note(t * 100, (t + 1) * 100, TargetPitch(3, 9, 0), sequence=t) for t in range(8)]
            tracks.append(track)
        song = Song(Path("x.vgm"), "x", 800, None, {}, tracks=tracks)
        timing = TimingConfig.create("exact", None, [], 800)
        plain, _ = render_mml(song, timing, optimize=False)
        optimized, _ = render_mml(song, timing, optimize=True)
        self.assertIn("'%m0", optimized)
        with tempfile.TemporaryDirectory() as directory:
            plain_vgm = compile_mml(plain, Path(directory), "plain")
            optimized_vgm = compile_mml(optimized, Path(directory), "optimized")
            self.assertEqual(compiled_writes(plain_vgm), compiled_writes(optimized_vgm))


if __name__ == "__main__":
    unittest.main()

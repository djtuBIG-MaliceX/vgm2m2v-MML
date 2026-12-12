from __future__ import annotations

from pathlib import Path
import math
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.pitch import opl_freq
from vgm2m2vmml.vgm import load_vgm
from oracle import compile_mml, mvc_available
from test_opl import patch, opl4
from vgm_builder import make_vgm, wait, write


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class OplOracleTests(unittest.TestCase):
    def test_family_compile_roundtrip(self) -> None:
        cases = (("ym3526", 0x5B, 0x54, "I01"), ("ym3812", 0x5A, 0x50, "J01"), ("y8950", 0x5C, 0x58, "B01"), ("ymf262", 0x5E, 0x5C, "D01"))
        for kind, command, clock_offset, label in cases:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                commands = patch(command, opl3=kind == "ymf262") + wait(100) + write(command, 0xB0, 0x12)
                source = Path(directory) / "source.vgm"
                source.write_bytes(make_vgm(commands, raw_clocks={clock_offset: 14_318_180 if kind == "ymf262" else 3_579_545}))
                result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
                output = compile_mml(result.text, Path(directory), "song")
                rebuilt = load_vgm(output)
                self.assertEqual(rebuilt.duration_samples, 100)
                self.assertTrue(any(write.chip == kind and write.reg == 0xA0 and write.val == 0x40 for write in rebuilt.writes))
                self.assertTrue(any(write.chip == kind and write.reg == 0xB0 and write.val & 0x1F == 0x12 for write in rebuilt.writes))

    def test_four_op_and_rhythm_compile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands = write(0x5F, 4, 1) + patch(0x5E, 0, True) + patch(0x5E, 3, True) + wait(100) + write(0x5E, 0xB0, 0x12)
            source = Path(directory) / "four.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x5C: 14_318_180}))
            result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
            self.assertIn("'@ L4 0", result.text)
            compile_mml(result.text, Path(directory), "four")
        with tempfile.TemporaryDirectory() as directory:
            commands = patch(0x5B, 6) + write(0x5B, 0xBD, 0x30) + wait(100) + write(0x5B, 0xBD, 0x20)
            source = Path(directory) / "rhythm.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x54: 3_579_545}))
            result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
            rebuilt = compile_mml(result.text, Path(directory), "rhythm")
            self.assertTrue(any(write.reg == 0xBD and write.val & 0x10 for write in load_vgm(rebuilt).writes))

    def test_high_fnum_and_same_tick_pitch_compile(self) -> None:
        commands = patch(0x5A, 2)
        commands += write(0x5A, 0xA2, 0x92) + write(0x5A, 0xB2, 0x2F) + wait(100)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "high.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x50: 3_579_545}))
            result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
            rebuilt = load_vgm(compile_mml(result.text, Path(directory), "high"))
            last_a = 0
            frequencies = []
            for item in rebuilt.writes:
                register = item.reg & 0xFF
                if register == 0xA2:
                    last_a = item.val
                elif register == 0xB2 and item.val & 0x20:
                    frequencies.append(opl_freq((item.val >> 2) & 7, ((item.val & 3) << 8) | last_a, 3_579_545))
            expected = opl_freq(3, 914, 3_579_545)
            self.assertTrue(frequencies)
            self.assertTrue(any(abs(1200 * math.log2(actual / expected)) < 5 for actual in frequencies))

    def test_opl4_fm_only_compiles_without_wave_assets(self) -> None:
        commands = bytearray()
        for reg, value in ((0x20, 1), (0x40, 0), (0x60, 0xF0), (0x80, 0), (0xE0, 0), (0x23, 1), (0x43, 0), (0x63, 0xF0), (0x83, 0), (0xE3, 0), (0xC0, 0x30), (0xA0, 0x40), (0xB0, 0x32)):
            commands += opl4(0, reg, value)
        commands += opl4(2, 0x68, 0x80) + wait(100) + opl4(0, 0xB0, 0x12)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "opl4.vgm"
            source.write_bytes(make_vgm(bytes(commands), raw_clocks={0x60: 33_868_800}))
            result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
            self.assertEqual(result.assets, {})
            output = compile_mml(result.text, Path(directory), "opl4")
            self.assertFalse(any(write.chip == "ymf278b" and write.reg >> 8 == 2 for write in load_vgm(output).writes))


if __name__ == "__main__":
    unittest.main()

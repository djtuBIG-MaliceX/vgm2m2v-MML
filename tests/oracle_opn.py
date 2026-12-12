from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.vgm import load_vgm
from oracle import compile_mml, mvc_available
from test_opn import CLOCK_OFFSETS, CLOCKS, convert, fm_patch, key
from vgm_builder import make_vgm, wait, write


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class OpnOracleTests(unittest.TestCase):
    def test_fm_patch_registers_and_pitch_compile(self) -> None:
        for kind in ("ym2203", "ym2608", "ym2612"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                commands = fm_patch(kind, 0) + key(kind, 0, 15) + wait(100) + key(kind, 0, 0)
                source = Path(directory) / "source.vgm"
                source.write_bytes(make_vgm(commands, raw_clocks={CLOCK_OFFSETS[kind]: CLOCKS[kind]}))
                result = convert(kind=kind, commands=commands)
                output = compile_mml(result.text, Path(directory), "song")
                rebuilt = load_vgm(output)
                expected = {
                    0x30: 0x01, 0x34: 0x02, 0x38: 0x03, 0x3C: 0x04,
                    0x40: 0x0A, 0x44: 0x14, 0x48: 0x1E, 0x4C: 0x28,
                    0x50: 0x1F, 0x54: 0x1F, 0x58: 0x1F, 0x5C: 0x1F,
                    0x60: 0x00, 0x64: 0x00, 0x68: 0x00, 0x6C: 0x00,
                    0x80: 0xF7, 0x84: 0xF7, 0x88: 0xF7, 0x8C: 0xF7,
                }
                for register, value in expected.items():
                    self.assertTrue(
                        any(write.reg == register and write.val == value for write in rebuilt.writes),
                        f"{kind} register {register:02X} was not restored with {value:02X}",
                    )
                self.assertTrue(any(write.reg == 0x28 and write.val == 0xF0 for write in rebuilt.writes))

    def test_channel_three_special_registers_compile(self) -> None:
        commands = (
            write(0x55, 0x27, 0x40)
            + write(0x55, 0xA4, 0x2A) + write(0x55, 0xA0, 0x80)
            + write(0x55, 0xA8, 0x7A) + write(0x55, 0xAC, 0x11)
            + write(0x55, 0xA9, 0x1A) + write(0x55, 0xAD, 0x0E)
            + write(0x55, 0xAA, 0x0D) + write(0x55, 0xAE, 0x13)
            + write(0x55, 0x28, 0xF2) + wait(100) + write(0x55, 0x28, 0x02)
        )
        with tempfile.TemporaryDirectory() as directory:
            result = convert(commands, "ym2203")
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            expected = {0xA8: 0x7A, 0xAC: 0x11, 0xA9: 0x1A, 0xAD: 0x0E, 0xAA: 0x0D, 0xAE: 0x13, 0x28: 0xF2}
            for register, value in expected.items():
                self.assertTrue(any(write.reg == register and write.val == value for write in rebuilt.writes), f"register {register:02X}")

    def test_nondefault_clock_reaches_source_frequency(self) -> None:
        commands = fm_patch("ym2612", 0) + key("ym2612", 0, 15) + wait(100) + key("ym2612", 0, 0)
        with tempfile.TemporaryDirectory() as directory:
            result = convert(commands, "ym2612", 2_000_000)
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            a4 = [write.val for write in rebuilt.writes if write.reg == 0xA4][-1]
            a0 = [write.val for write in rebuilt.writes if write.reg == 0xA0][-1]
            block, fnum = (a4 >> 3) & 7, ((a4 & 7) << 8) | a0
            target = fnum * 7_670_454 / (144.0 * 2.0 ** (21 - block))
            source = 0x280 * 2_000_000 / (144.0 * 2.0 ** (21 - 5))
            self.assertLess(abs(target - source) / source, 0.001)

    def test_ssg_tone_and_mixer_compile(self) -> None:
        commands = (
            write(0x55, 0x00, 0x00) + write(0x55, 0x01, 0x01)
            + write(0x55, 0x07, 0x3E) + write(0x55, 0x08, 0x0A)
            + wait(100) + write(0x55, 0x07, 0x3F)
        )
        with tempfile.TemporaryDirectory() as directory:
            result = convert(commands, "ym2203")
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            self.assertEqual(rebuilt.duration_samples, 100)
            self.assertTrue(any(write.reg == 0x07 and write.val in (0x3E, 0x3F) for write in rebuilt.writes))

    def test_rhythm_register_writes_compile(self) -> None:
        commands = write(0x56, 0x10, 0x81) + write(0x56, 0x18, 0x1F) + wait(100) + write(0x56, 0x10, 0x01)
        with tempfile.TemporaryDirectory() as directory:
            result = convert(commands, "ym2608")
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            self.assertEqual(rebuilt.duration_samples, 100)
            self.assertTrue(any(write.reg == 0x10 and write.val == 0x81 for write in rebuilt.writes))


if __name__ == "__main__":
    unittest.main()

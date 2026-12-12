from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from oracle import compile_mml, mvc_available
from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.pitch import opll_freq
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class OpllOracleTests(unittest.TestCase):
    def _compile(self, commands: bytes, *, raw_clock: int = 3_579_545):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "song.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x10: raw_clock}))
            result = convert_vgm(load_vgm(source), timing="exact", optimize=False, asset_prefix="song")
            output = compile_mml(result.text, Path(directory), "song")
            return load_vgm(output)

    def test_factory_preset_and_a4_pitch_compile(self) -> None:
        rebuilt = self._compile(
            write(0x51, 0x30, 0x10)
            + write(0x51, 0x10, 0x21)
            + write(0x51, 0x20, 0x19)
            + wait(44100)
            + write(0x51, 0x20, 0x09)
        )
        self.assertTrue(any(item.reg == 0x30 and item.val == 0x10 for item in rebuilt.writes))
        lows = {}
        frequencies = []
        for item in rebuilt.writes:
            if item.chip != "ym2413":
                continue
            if item.reg == 0x10:
                lows[0] = item.val
            elif item.reg == 0x20 and item.val & 0x10:
                fnum = ((item.val & 1) << 8) | lows.get(0, 0)
                frequencies.append(opll_freq((item.val >> 1) & 7, fnum, 3_579_545))
        self.assertTrue(frequencies)
        self.assertAlmostEqual(min(frequencies), 440.0, delta=2.0)

    def test_custom_patch_and_live_register_change_compile(self) -> None:
        registers = (0x01, 0x05, 0x0C, 0x02, 0x80, 0xD2, 0x0F, 0x0F)
        commands = bytearray()
        for register, value in enumerate(registers):
            commands += write(0x51, register, value)
        commands += write(0x51, 0x30, 0x00)
        commands += write(0x51, 0x10, 0x21) + write(0x51, 0x20, 0x19)
        commands += wait(1000) + write(0x51, 0x02, 0x1C)
        commands += wait(1000) + write(0x51, 0x20, 0x09)
        rebuilt = self._compile(bytes(commands))
        values = {}
        for item in rebuilt.writes:
            if item.chip == "ym2413" and item.reg < 8:
                values[item.reg] = item.val
        self.assertEqual(values.get(0x02), 0x1C)


if __name__ == "__main__":
    unittest.main()

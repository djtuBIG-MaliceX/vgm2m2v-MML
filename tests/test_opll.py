import unittest
from pathlib import Path
import tempfile

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write


class OpllTests(unittest.TestCase):
    def _convert(self, commands: bytes, *, raw_clock: int = 3_579_545):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks={0x10: raw_clock}))
            return convert_vgm(load_vgm(path), timing="exact", asset_prefix="song")

    def test_factory_preset_note_uses_native_ym2413_preset(self) -> None:
        commands = (
            write(0x51, 0x30, 0x10)
            + write(0x51, 0x10, 0x21)
            + write(0x51, 0x20, 0x19)
            + wait(44100)
            + write(0x51, 0x20, 0x09)
        )
        result = self._convert(commands)
        self.assertEqual(result.stats["preset_notes"], 1)
        self.assertIn("@I1", result.text)
        self.assertIn("'L01", result.text)

    def test_custom_patch_is_an_opll_definition_and_live_change(self) -> None:
        registers = (0x01, 0x05, 0x0C, 0x02, 0x80, 0xD2, 0x0F, 0x0F)
        commands = bytearray()
        for register, value in enumerate(registers):
            commands += write(0x51, register, value)
        commands += write(0x51, 0x30, 0x00)
        commands += write(0x51, 0x10, 0x21) + write(0x51, 0x20, 0x19)
        commands += wait(1000) + write(0x51, 0x02, 0x1C)
        commands += wait(1000) + write(0x51, 0x20, 0x09)
        result = self._convert(bytes(commands))
        self.assertEqual(result.stats["custom_notes"], 1)
        self.assertIn("'@ LL 0", result.text)
        self.assertIn("y$02,$1C", result.text)

    def test_rhythm_bd_targets_native_drum_part(self) -> None:
        commands = (
            write(0x51, 0x0E, 0x20)
            + write(0x51, 0x16, 0x21)
            + write(0x51, 0x26, 0x1B)
            + write(0x51, 0x36, 0x00)
            + write(0x51, 0x0E, 0x30)
            + wait(20000)
            + write(0x51, 0x0E, 0x20)
        )
        result = self._convert(commands)
        self.assertEqual(result.stats["drums"], 1)
        self.assertIn("'L10", result.text)

    def test_vrc7_uses_six_channels_and_warns(self) -> None:
        commands = (
            write(0x51, 0x30, 0x10)
            + write(0x51, 0x16, 0x21)
            + write(0x51, 0x26, 0x19)
            + wait(1000)
            + write(0x51, 0x26, 0x09)
        )
        result = self._convert(commands, raw_clock=3_579_545 | 0x80000000)
        self.assertTrue(any("VRC7 mode has no mml2vgm" in warning for warning in result.warnings))
        self.assertNotIn("'L07", result.text)


if __name__ == "__main__":
    unittest.main()

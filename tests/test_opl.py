from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.pitch import opl_target_period
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write


def patch(command: int, channel: int = 0, opl3: bool = False) -> bytes:
    slots = ((0, 3), (1, 4), (2, 5), (8, 11), (9, 12), (10, 13), (16, 19), (17, 20), (18, 21))[channel % 9]
    bank = 0x100 if channel >= 9 else 0
    output = bytearray()
    for index, slot in enumerate(slots):
        output += write(command + (bank >> 8), slot | 0x20, 1)
        output += write(command + (bank >> 8), slot | 0x40, 20 if index == 0 else 0)
        output += write(command + (bank >> 8), slot | 0x60, 0xF0)
        output += write(command + (bank >> 8), slot | 0x80, 0)
        output += write(command + (bank >> 8), slot | 0xE0, 0)
    output += write(command + (bank >> 8), channel % 9 | 0xC0, 0x30 if opl3 else 0)
    output += write(command + (bank >> 8), channel % 9 | 0xA0, 0x40)
    output += write(command + (bank >> 8), channel % 9 | 0xB0, 0x32)
    return bytes(output)


def opl4(port: int, reg: int, value: int) -> bytes:
    return bytes((0xD0, port, reg & 0xFF, value & 0xFF))


def load(data: bytes):
    temporary = tempfile.TemporaryDirectory()
    path = Path(temporary.name) / "song.vgm"
    path.write_bytes(data)
    vgm = load_vgm(path)
    temporary.cleanup()
    return vgm


class OplTests(unittest.TestCase):
    def test_two_op_a4_for_every_variant(self) -> None:
        cases = (("ym3526", 0x5B, 0x54, "I01"), ("ym3812", 0x5A, 0x50, "J01"), ("y8950", 0x5C, 0x58, "B01"), ("ymf262", 0x5E, 0x5C, "D01"))
        for kind, command, clock_offset, label in cases:
            with self.subTest(kind=kind):
                commands = patch(command, opl3=kind == "ymf262") + wait(100) + write(command, 0xB0, 0x12)
                result = convert_vgm(load(make_vgm(commands, raw_clocks={clock_offset: 14_318_180 if kind == "ymf262" else 3_579_545})), timing="exact", optimize=False)
                self.assertIn(f"'{label}", result.text)
                self.assertIn("'@ L 0", result.text)
                self.assertIn(" o4 ", result.text)
                self.assertIn(" a#100", result.text)
                self.assertEqual(result.warnings, [])

    def test_opl3_four_op_uses_l4_and_head_only(self) -> None:
        commands = write(0x5F, 4, 1) + patch(0x5E, 0, True) + patch(0x5E, 3, True) + wait(100) + write(0x5E, 0xB0, 0x12)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x5C: 14_318_180})), timing="exact", optimize=False)
        self.assertIn("'@ L4 0", result.text)
        self.assertIn("'D01", result.text)
        self.assertNotIn("'D04", result.text)

    def test_rhythm_uses_native_parts_and_ownership(self) -> None:
        commands = patch(0x5B, 6) + write(0x5B, 0xBD, 0x30) + wait(100) + write(0x5B, 0xBD, 0x20)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x54: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("'I10", result.text)
        self.assertIn("m1", result.text)
        self.assertNotIn("'I07", result.text)

    def test_rhythm_keeps_same_tick_operator_levels(self) -> None:
        commands = patch(0x5B, 6) + write(0x5B, 0xC6, 0x31)
        commands += write(0x5B, 0x50, 0x65) + write(0x5B, 0x53, 0x46)
        commands += write(0x5B, 0xBD, 0x30) + wait(100)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x54: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("y$50,$65", result.text)
        self.assertIn("y$53,$46", result.text)

    def test_high_fnum_pitch_uses_compilable_octave(self) -> None:
        pitch = opl_target_period(3, 914, 3_579_545, opl3=False)
        self.assertEqual((pitch.octave, pitch.note, pitch.shift), (5, 5, -1))
        self.assertEqual(pitch.frequency_error, 0.0)

    def test_opl4_converts_fm_only_and_warns_for_wave(self) -> None:
        commands = bytearray()
        for reg, value in ((0x20, 1), (0x40, 0), (0x60, 0xF0), (0x80, 0), (0xE0, 0), (0x23, 1), (0x43, 0), (0x63, 0xF0), (0x83, 0), (0xE3, 0), (0xC0, 0x30), (0xA0, 0x40), (0xB0, 0x32)):
            commands += opl4(0, reg, value)
        commands += opl4(2, 0x68, 0x80)
        commands += wait(100) + opl4(0, 0xB0, 0x12)
        result = convert_vgm(load(make_vgm(bytes(commands), raw_clocks={0x60: 33_868_800})), timing="exact", optimize=False)
        self.assertIn("'D01", result.text)
        self.assertTrue(any("YMF278B wave channels unsupported: 1 key-ons" in warning for warning in result.warnings))
        self.assertEqual(result.assets, {})
        self.assertNotIn("wave", result.text.lower().replace("wave channels unsupported", ""))


if __name__ == "__main__":
    unittest.main()

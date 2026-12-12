from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write


def opm_patch(channel: int = 0) -> bytes:
    output = bytearray()
    for operator in range(4):
        base = channel + operator * 8
        output += write(0x54, 0x40 + base, 1)
        output += write(0x54, 0x60 + base, 10 + operator * 10)
        output += write(0x54, 0x80 + base, 0x1F)
        output += write(0x54, 0xA0 + base, 0)
        output += write(0x54, 0xC0 + base, 0)
        output += write(0x54, 0xE0 + base, 0xF7)
    output += write(0x54, 0x20 + channel, 0xC4)
    output += write(0x54, 0x28 + channel, 0x4A)
    output += write(0x54, 0x30 + channel, 0x80)
    return bytes(output)


def load(data: bytes):
    temporary = tempfile.TemporaryDirectory()
    path = Path(temporary.name) / "song.vgm"
    path.write_bytes(data)
    vgm = load_vgm(path)
    temporary.cleanup()
    return vgm


class OpmTests(unittest.TestCase):
    def test_full_mask_native_note_and_patch(self) -> None:
        commands = opm_patch() + write(0x54, 0x08, 0x78) + wait(100) + write(0x54, 0x08, 0)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x30: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("'X1", result.text)
        self.assertIn("'@ M 0", result.text)
        self.assertNotIn("raw_mask", result.text)
        self.assertEqual(result.warnings, [])

    def test_all_eight_key_channels_route_to_their_tracks(self) -> None:
        commands = bytearray()
        for channel in range(8):
            commands += opm_patch(channel)
            commands += write(0x54, 0x08, (15 << 3) | channel)
            commands += wait(10)
            commands += write(0x54, 0x08, channel)
        result = convert_vgm(load(make_vgm(bytes(commands), raw_clocks={0x30: 3_579_545})), timing="exact", optimize=False)
        for channel in range(8):
            self.assertIn(f"'X{channel + 1} ", result.text)

    def test_partial_mask_uses_direct_key_mask(self) -> None:
        commands = opm_patch() + write(0x54, 0x08, 0x48) + wait(100) + write(0x54, 0x08, 0)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x30: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("y$08,$48", result.text)
        self.assertIn("y$08,$00", result.text)

    def test_nondefault_clock_and_second_instance(self) -> None:
        commands = opm_patch() + write(0x54, 0x08, 0x78) + wait(100) + write(0x54, 0x08, 0)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x30: 1_789_772})), timing="exact", optimize=False)
        self.assertTrue(any("compensated" in warning for warning in result.warnings))
        commands = opm_patch() + write(0xA4, 0x08, 0x78) + wait(100) + write(0xA4, 0x08, 0)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x30: 3_579_545 | 0x40000000}, extra_clocks=[(3, 3_579_545)])), timing="exact", optimize=False)
        self.assertIn("'Xs1", result.text)

    def test_disabled_noise_does_not_enable_noise_mixer(self) -> None:
        commands = opm_patch(7) + write(0x54, 0x0F, 0x00) + write(0x54, 0x08, 0x7F) + wait(100) + write(0x54, 0x08, 7)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x30: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("y$0F,$00", result.text)
        self.assertIn("P0", result.text)
        self.assertNotIn("P1", result.text)

    def test_noise_and_lfo_writes_are_preserved(self) -> None:
        commands = opm_patch() + write(0x54, 0x0F, 0x8C) + write(0x54, 0x18, 0x20) + write(0x54, 0x19, 0x81) + write(0x54, 0x1B, 1) + write(0x54, 0x08, 0x78) + wait(100) + write(0x54, 0x08, 0)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x30: 3_579_545})), timing="exact", optimize=False)
        self.assertIn("P1", result.text)
        self.assertIn("y$0F,$8C", result.text)
        self.assertIn("y$18,$20", result.text)
        self.assertIn("y$19,$81", result.text)
        self.assertIn("y$1B,$01", result.text)


if __name__ == "__main__":
    unittest.main()

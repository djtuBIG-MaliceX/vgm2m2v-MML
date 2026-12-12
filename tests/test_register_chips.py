import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vgm_builder import make_vgm, ram_block, rom_block, wait, write
from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm


class RegisterChipTests(unittest.TestCase):
    def convert(self, commands, clocks):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks=clocks))
            return convert_vgm(load_vgm(path), timing="exact", optimize=False)

    def test_nes_apu_and_fds_use_native_tracks(self) -> None:
        commands = bytearray()
        for index, register in enumerate((0x00, 0x02, 0x03)):
            commands += write(0xB4, register, 0x40 + index)
        commands += write(0xB4, 0x3F, 0x83)
        commands += write(0xB4, 0x40, 0x12)
        commands += wait(100)
        result = self.convert(bytes(commands), {0x84: 1_789_773})
        self.assertIn("'Na1 ", result.text)
        self.assertIn("'Na6 ", result.text)
        self.assertIn("y$3F,$83", result.text)
        self.assertNotIn("not converted", " ".join(result.warnings))

    def test_dmg_and_huc_raw_registers(self) -> None:
        commands = write(0xB3, 0x24, 0x80) + write(0xB3, 0x16, 0x87) + wait(20)
        commands += write(0xB9, 0x00, 0x02) + write(0xB9, 0x02, 0x34) + write(0xB9, 0x04, 0x9F)
        result = self.convert(commands, {0x80: 4_194_304, 0xA4: 3_579_545})
        for label in ("Ga1", "Ga2", "H3"):
            self.assertIn(f"'{label} ", result.text)
        self.assertIn("y$16,$87", result.text)
        self.assertIn("y$04,$9F", result.text)

    def test_nes_dpcm_body_becomes_native_sample(self) -> None:
        memory = bytes(range(32))
        commands = ram_block(0xC2, 0xC000, memory) + write(0xB4, 0x10, 0x0F)
        commands += write(0xB4, 0x12, 0x00) + write(0xB4, 0x13, 0x01)
        commands += write(0xB4, 0x15, 0x0F) + write(0xB4, 0x15, 0x1F) + wait(5000)
        commands += write(0xB4, 0x15, 0x0F) + write(0xB4, 0x15, 0x1F) + wait(5000)
        result = self.convert(commands, {0x84: 1_789_773})
        self.assertIn("'@ P 0", result.text)
        self.assertIn("'Na5 ", result.text)
        self.assertEqual(result.stats["dpcm_samples"], 1)
        self.assertEqual(result.stats["dpcm_hits"], 2)
        self.assertEqual(len(result.assets), 1)
        self.assertTrue(any(name.endswith(".wav") for name in result.assets))

    def test_raw_rom_chips_upload_and_replay(self) -> None:
        memory = bytes(range(64))
        commands = (
            rom_block(0x8D, 0x100, 0x1000, memory)
            + rom_block(0x92, 0x100, 0x2000, memory)
            + ram_block(0xC1, 0x3000, memory)
            + bytes((0xD4, 0x00, 0x00, 0x11))
            + bytes((0xE1, 0x00, 0x00, 0x00, 0x22))
            + write(0xB1, 0x00, 0x33) + wait(50)
        )
        result = self.convert(commands, {0xA8: 8_000_000, 0xDC: 24_192_000, 0x6C: 12_500_000})
        for label in ("Y01", "G01", "R1"):
            self.assertIn(f"'{label} ", result.text)
        self.assertEqual(result.text.count("'@ PD "), 3)
        self.assertEqual(len(result.assets), 3)

    def test_ym2413_native_preset_and_pokey_register_replay(self) -> None:
        commands = write(0x51, 0x30, 0x10) + write(0x51, 0x20, 0x15)
        commands += write(0xBB, 0x00, 0x80) + write(0xBB, 0x01, 0x0A) + wait(30)
        result = self.convert(commands, {0x10: 3_579_545, 0xB0: 1_789_772})
        self.assertIn("'L01 ", result.text)
        self.assertIn("'Pa1 ", result.text)
        self.assertIn("@I1", result.text)
        self.assertIn("w0", result.text)

    def test_k053260_body_becomes_native_sample(self) -> None:
        memory = bytes([1, 2, 3, 4, 5, 6, 7, 8] * 8)
        commands = rom_block(0x8E, 0x100, 0x1000, memory)
        for address, value in (
            (0x08, 0x00), (0x09, 0x08), (0x0A, 16), (0x0B, 0),
            (0x0C, 0x00), (0x0D, 0x10), (0x0E, 0x00),
            (0x0F, 0x40), (0x2C, 0x24), (0x28, 0x01),
        ):
            commands += write(0xBA, address, value)
        commands += wait(100) + write(0xBA, 0x28, 0x00)
        result = self.convert(commands, {0xAC: 3_579_545})
        self.assertIn("'O1 ", result.text)
        self.assertIn("'@ P 0", result.text)
        self.assertTrue(any(name.endswith(".wav") for name in result.assets))
        self.assertEqual(result.stats["k053260_hits"], 1)

    def test_k054539_body_becomes_native_sample(self) -> None:
        memory = bytes([1, 2, 3, 4, 5, 0x80]) + bytes(0x3A)
        commands = rom_block(0x8C, 0x100, 0x1000, memory)
        for address, value in ((0x22F, 0x01), (0x03, 0x20), (0x05, 0x1F),
                               (0x0C, 0x00), (0x0D, 0x10), (0x0E, 0x00),
                               (0x200, 0x00)):
            commands += bytes((0xD3, address >> 8, address & 0xFF, value))
        commands += bytes((0xD3, 0x02, 0x14, 0x01)) + wait(100)
        commands += bytes((0xD3, 0x02, 0x15, 0x01))
        result = self.convert(commands, {0xA0: 18_432_000})
        self.assertIn("'W1 ", result.text)
        self.assertIn("'@ P 0", result.text)
        self.assertEqual(result.stats["k054539_hits"], 1)

    def test_qsound_body_becomes_native_sample(self) -> None:
        memory = bytes([1, 2, 3, 4, 5, 6, 7, 8] * 2)
        commands = rom_block(0x8F, 0x100, 0x1000, memory)
        for value, register in (
            (0x1000, 1), (0x1010, 5), (0x1000, 2),
            (0x0100, 6), (0x001F, 9), (0x8000, 3),
        ):
            commands += bytes((0xC4, value >> 8, value & 0xFF, register))
        commands += wait(100) + bytes((0xC4, 0x00, 0x00, 0x03))
        result = self.convert(commands, {0xB4: 4_000_000})
        self.assertIn("'Q01 ", result.text)
        self.assertIn("'@ P 0", result.text)
        self.assertEqual(result.stats["qsound_hits"], 1)

    def test_ym2610b_uses_separate_port_tracks(self) -> None:
        commands = write(0x58, 0x28, 0x01) + write(0x59, 0x28, 0x02)
        commands += write(0x58, 0x08, 0x0A) + wait(10)
        result = self.convert(commands, {0x4C: 8_000_000})
        self.assertIn("'T01 ", result.text)
        self.assertIn("'T04 ", result.text)
        self.assertIn("y$28,$01", result.text)
        self.assertIn("y$28,$02", result.text)

    def test_nondefault_clock_warns(self) -> None:
        result = self.convert(write(0xB4, 0x00, 0x40), {0x84: 1_700_000})
        self.assertTrue(any("not clock-compensated" in warning for warning in result.warnings))


if __name__ == "__main__":
    unittest.main()

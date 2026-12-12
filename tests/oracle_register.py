import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oracle import compile_mml, mvc_available
from test_opl import patch
from vgm_builder import make_vgm, ram_block, rom_block, wait, write
from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class RegisterOracleTests(unittest.TestCase):
    def test_k053260_native_sample_compiles(self) -> None:
        memory = bytes([1, 2, 3, 4, 5, 6, 7, 8] * 8)
        commands = rom_block(0x8E, 0x100, 0x1000, memory)
        for address, value in ((0x08, 0), (0x09, 8), (0x0A, 16), (0x0B, 0),
                               (0x0C, 0), (0x0D, 0x10), (0x0E, 0), (0x0F, 0x40),
                               (0x2C, 0x24), (0x28, 1)):
            commands += write(0xBA, address, value)
        commands += wait(100) + write(0xBA, 0x28, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks={0xAC: 3_579_545}))
            result = convert_vgm(load_vgm(path), timing="exact", optimize=False)
            asset_dir = root / "song_assets"
            asset_dir.mkdir()
            for name, data in result.assets.items():
                (asset_dir / name).write_bytes(data)
            rebuilt = load_vgm(compile_mml(result.text, root, "song"))
            self.assertTrue(any(write.chip == "k053260" for write in rebuilt.writes))

    def test_c352_and_rf5c164_rom_blocks_compile(self) -> None:
        memory = bytes(range(64))
        commands = rom_block(0x92, 0x100, 0x2000, memory) + ram_block(0xC1, 0x3000, memory)
        commands += bytes((0xE1, 0x00, 0x00, 0x00, 0x22)) + write(0xB1, 0x00, 0x33) + wait(20)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks={0xDC: 24_192_000, 0x6C: 12_500_000}))
            result = convert_vgm(load_vgm(path), timing="exact", optimize=False)
            asset_dir = root / "song_assets"
            asset_dir.mkdir()
            for name, data in result.assets.items():
                (asset_dir / name).write_bytes(data)
            rebuilt = load_vgm(compile_mml(result.text, root, "song"))
            self.assertTrue(any(slice.chip == "c352" for slice in rebuilt.rom_slices))
            self.assertTrue(any(slice.chip == "rf5c164_ram" for slice in rebuilt.rom_slices))

    def test_opl_rhythm_same_sample_retrigger_compiles(self) -> None:
        commands = (
            patch(0x5A, 6) + write(0x5A, 0xBD, 0x30) + wait(100)
            + write(0x5A, 0xBD, 0x20) + write(0x5A, 0xBD, 0x30) + wait(100)
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks={0x50: 3_579_545}))
            result = convert_vgm(load_vgm(path), timing="exact", optimize=False)
            rebuilt = load_vgm(compile_mml(result.text, Path(directory), "song"))
            values = [write.val for write in rebuilt.writes if write.chip == "ym3812" and write.reg == 0xBD]
            self.assertGreaterEqual(values.count(0x30), 2)
            self.assertIn(0x20, values)

    def test_ym2413_and_ym2610_replay_compile(self) -> None:
        commands = write(0x51, 0x30, 0x10) + write(0x51, 0x20, 0x15)
        commands += write(0x58, 0x28, 0x01) + write(0x59, 0x28, 0x02) + wait(20)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks={0x10: 3_579_545, 0x4C: 8_000_000}))
            result = convert_vgm(load_vgm(path), timing="exact", optimize=False)
            rebuilt = load_vgm(compile_mml(result.text, Path(directory), "song"))
            self.assertTrue(any(write.chip == "ym2413" for write in rebuilt.writes))
            self.assertTrue(any(write.chip == "ym2610" for write in rebuilt.writes))

    def test_nes_dmg_huc_replay_compiles(self) -> None:
        commands = (
            write(0xB4, 0x00, 0xBF) + write(0xB4, 0x02, 0xFD) + write(0xB4, 0x03, 0x08)
            + write(0xB4, 0x15, 0x01)
            +             write(0xB3, 0x24, 0x80) + write(0xB3, 0x16, 0x87) + write(0xB3, 0x17, 0x83)
            + write(0xB9, 0x00, 0x00) + write(0xB9, 0x02, 0x34) + write(0xB9, 0x04, 0x9F)
            + wait(50)
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.vgm"
            path.write_bytes(make_vgm(commands, raw_clocks={0x84: 1_789_773, 0x80: 4_194_304, 0xA4: 3_579_545}))
            result = convert_vgm(load_vgm(path), timing="exact", optimize=False)
            rebuilt = load_vgm(compile_mml(result.text, Path(directory), "mixed"))
            self.assertTrue(any(write.chip == "nes" and write.reg == 0x02 for write in rebuilt.writes))
            self.assertTrue(any(write.chip == "dmg" and write.reg == 0x16 for write in rebuilt.writes))
            self.assertTrue(any(write.chip == "huc6280" and write.reg == 0x04 for write in rebuilt.writes))


if __name__ == "__main__":
    unittest.main()

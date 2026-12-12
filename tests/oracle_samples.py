from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from oracle import compile_mml, mvc_available
from test_samples import deltat_vgm, load
from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import data_block, make_vgm, ram_block, rom_block, wait, write


def compile_result(result, directory: Path):
    assets = {f"song_assets/{name}": data for name, data in result.assets.items()}
    output = compile_mml(result.text, directory, "song", assets)
    return load_vgm(output)


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class SampleOracleTests(unittest.TestCase):
    def test_ym2608_deltat_data_block_compiles(self) -> None:
        result = convert_vgm(load(deltat_vgm()), timing="exact", optimize=False, asset_prefix="song")
        body = next(iter(result.assets.values()))
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(any(write.reg == 0x100 and write.val == 0x90 for write in rebuilt.writes))
            self.assertTrue(any(write.reg == 0x109 for write in rebuilt.writes))
            self.assertTrue(any(body in slice.data for slice in rebuilt.rom_slices))

    def test_ym2612_dac_stream_compiles(self) -> None:
        body = bytes(range(40, 120))
        stream = (
            data_block(0x00, body)
            + write(0x52, 0x2B, 0x80)
            + bytes((0x82,)) * len(body)
            + write(0x52, 0x2B, 0x00)
        )
        result = convert_vgm(load(make_vgm(stream, raw_clocks={0x2C: 7_670_453})), timing="exact", optimize=False, asset_prefix="song")
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(rebuilt.dac_streams)
            self.assertTrue(any(write.reg == 0x12A or write.reg == 0x2A for write in rebuilt.writes) or rebuilt.dac_streams)

    def test_psg_volume_pcm_compiles(self) -> None:
        commands = bytearray()
        commands += bytes((0x50, 0x80)) + bytes((0x50, 0x00)) + bytes((0x50, 0x90))
        for index in range(100):
            commands += bytes((0x50, 0x10 | (index % 16)))
            commands += wait(1)
        result = convert_vgm(load(make_vgm(bytes(commands), raw_clocks={0x50: 3_579_545})), timing="exact", optimize=False, asset_prefix="song")
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(rebuilt.rom_slices or rebuilt.data_banks)
            self.assertTrue(any(write.chip == "sn76489" for write in rebuilt.writes))

    def test_segapcm_packing_compiles(self) -> None:
        memory = bytes((index * 3) & 0xFF for index in range(0x400))
        def sega_write(address: int, value: int) -> bytes:
            return bytes((0xC0, address & 0xFF, address >> 8, value))
        commands = (
            sega_write(0x84, 0x00) + sega_write(0x85, 0x01)
            + sega_write(0x04, 0x20) + sega_write(0x05, 0x03)
            + sega_write(0x06, 0x02) + sega_write(0x07, 0x40)
            + sega_write(0x02, 0x7F) + sega_write(0x03, 0x7F)
            + sega_write(0x86, 0x00) + wait(200)
            + sega_write(0x86, 0x01)
        )
        data = make_vgm(rom_block(0x80, 0x1000, 0, memory) + commands, raw_clocks={0x38: 4_000_000})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        source_body = memory[0x100:0x300]
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(any(source_body in slice.data for slice in rebuilt.rom_slices))
            self.assertTrue(any(write.reg == 0x86 for write in rebuilt.writes))

    def test_okim6258_pcm_transcode_compiles(self) -> None:
        adpcm = bytes((0x12, 0x34, 0x56, 0x78))
        stream = (
            data_block(0x04, adpcm)
            + bytes((0x90, 0, 0x17, 0, 1)) + bytes((0x91, 0, 4, 1, 0))
            + bytes((0x92, 0)) + (7813).to_bytes(4, "little")
            + bytes((0x95, 0, 0, 0, 0)) + wait(1000) + bytes((0x94, 0))
        )
        data = make_vgm(stream, raw_clocks={0x90: 8_000_000})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        body = next(iter(result.assets.values()))
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(any(body in slice.data for slice in rebuilt.rom_slices))
            self.assertTrue(any(write.chip == "segapcm" for write in rebuilt.writes))

    def test_okim6295_nmk112_pcm_compiles(self) -> None:
        body = bytes((0x12, 0x34, 0x56, 0x78))
        start, stop = 0x14000, 0x14003
        header = start.to_bytes(3, "big") + stop.to_bytes(3, "big")
        memory = (
            rom_block(0x8B, 0x50000, 0x10008, header)
            + rom_block(0x8B, 0x50000, 0x24000, body)
        )
        commands = (
            write(0xB8, 0x0E, 0x81)
            + write(0xB8, 0x10, 0x01) + write(0xB8, 0x11, 0x02)
            + write(0xB8, 0x00, 0x81) + write(0xB8, 0x00, 0x10)
            + wait(100) + write(0xB8, 0x00, 0x08)
        )
        data = make_vgm(memory + commands, version=0x161, raw_clocks={0x98: 0x80000000 | 3_200_000})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        compiled = next(iter(result.assets.values()))
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(any(compiled in slice.data for slice in rebuilt.rom_slices))
            self.assertTrue(any(write.chip == "segapcm" for write in rebuilt.writes))

    def test_nes_dpcm_retriggers_compile_to_exact_source_body(self) -> None:
        memory = bytes((index * 37) & 0xFF for index in range(32))
        body = memory[:17]
        commands = ram_block(0xC2, 0xC000, memory) + write(0xB4, 0x10, 0x0F)
        commands += write(0xB4, 0x12, 0x00) + write(0xB4, 0x13, 0x01)
        commands += write(0xB4, 0x15, 0x0F) + write(0xB4, 0x15, 0x1F) + wait(2000)
        commands += write(0xB4, 0x15, 0x0F) + write(0xB4, 0x15, 0x1F) + wait(2000)
        data = make_vgm(commands, raw_clocks={0x84: 1_789_773})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        self.assertEqual(result.stats["dpcm_hits"], 2)
        self.assertEqual(len(result.assets), 1)
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(any(body in slice.data for slice in rebuilt.rom_slices))
            self.assertGreaterEqual(sum(1 for w in rebuilt.writes if w.chip == "nes" and w.reg == 0x15 and w.val == 0x1F), 2)

    def test_y8950_preimage_data_block_reencodes_to_source(self) -> None:
        memory = bytes([0x00, 0x80] * 0x200)
        source_body = memory[0x200:]
        commands = (
            write(0x5C, 0x09, 0x10) + write(0x5C, 0x0A, 0x00)
            + write(0x5C, 0x0B, 0x1F) + write(0x5C, 0x0C, 0x00)
            + write(0x5C, 0x10, 0x00) + write(0x5C, 0x11, 0x10)
            + write(0x5C, 0x12, 0xF0) + write(0x5C, 0x07, 0x80)
            + wait(100) + write(0x5C, 0x07, 0x01)
        )
        data = make_vgm(rom_block(0x88, 0x1000, 0, memory) + commands, raw_clocks={0x58: 3_579_545})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = compile_result(result, Path(directory))
            self.assertTrue(any(source_body in slice.data for slice in rebuilt.rom_slices))


if __name__ == "__main__":
    unittest.main()

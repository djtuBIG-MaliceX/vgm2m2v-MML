from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.chips.oki import _decode_okim6295
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import data_block, make_vgm, rom_block, wait, write


def deltat_commands(rate: int = 0x1000, control: int = 0x90, start: int = 0x10, end: int = 0x1F) -> bytes:
    return (
        write(0x57, 0x01, 0x01)
        + write(0x57, 0x02, start & 0xFF) + write(0x57, 0x03, start >> 8)
        + write(0x57, 0x04, end & 0xFF) + write(0x57, 0x05, end >> 8)
        + write(0x57, 0x09, rate & 0xFF) + write(0x57, 0x0A, rate >> 8)
        + write(0x57, 0x0B, 0x7F)
        + write(0x57, 0x00, control)
        + wait(100) + write(0x57, 0x00, 0x01)
    )


def deltat_vgm(*, clock: int = 7_987_200, rate: int = 0x1000) -> bytes:
    memory = bytes((index * 7) & 0xFF for index in range(0x400))
    stream = rom_block(0x81, 0x1000, 0, memory) + deltat_commands(rate)
    return make_vgm(stream, raw_clocks={0x48: clock})


def load(data: bytes):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "song.vgm"
        path.write_bytes(data)
        return load_vgm(path)


class DeltaTTests(unittest.TestCase):
    def test_ym2608_deltat_uploads_original_body_and_uses_p19(self) -> None:
        result = convert_vgm(load(deltat_vgm()), timing="exact", optimize=False, asset_prefix="song")
        self.assertIn("'P19 ", result.text)
        self.assertIn("'@ PD", result.text)
        self.assertIn("OPNA", result.text)
        self.assertEqual(result.stats["samples"], 1)
        self.assertIn("y$00,$90", result.text)
        self.assertIn("y$00,$01", result.text)
        asset_name, data = next(iter(result.assets.items()))
        self.assertEqual(len(data), 0x200)
        source = bytes((index * 7) & 0xFF for index in range(0x400))
        self.assertEqual(data, source[0x200:0x400])
        self.assertIn(f"song_assets/{asset_name}", result.text)

    def test_delta_rate_is_clock_compensated(self) -> None:
        result = convert_vgm(load(deltat_vgm(clock=3_993_600, rate=0x1000)), timing="exact", optimize=False)
        self.assertIn("y$09,$00", result.text)
        self.assertIn("y$0A,$20", result.text)

    def test_sn76489_volume_stream_becomes_pcm(self) -> None:
        commands = bytearray()
        commands += bytes((0x50, 0x80)) + bytes((0x50, 0x00)) + bytes((0x50, 0x90))
        for index in range(100):
            commands += bytes((0x50, 0x10 | (index % 16)))
            commands += wait(1)
        result = convert_vgm(load(make_vgm(bytes(commands), raw_clocks={0x50: 3_579_545})), timing="exact", optimize=False, asset_prefix="song")
        self.assertIn("'S1 ", result.text)
        self.assertIn("DCSG", result.text)
        self.assertIn("m1 @", result.text)
        self.assertGreaterEqual(result.stats["samples"], 1)

    def test_ay_volume_stream_becomes_pcm(self) -> None:
        commands = bytearray()
        commands += write(0xA0, 7, 0x3F)
        for index in range(100):
            commands += write(0xA0, 8, index % 16)
            commands += wait(1)
        result = convert_vgm(load(make_vgm(bytes(commands), raw_clocks={0x74: 1_789_750})), timing="exact", optimize=False, asset_prefix="song")
        self.assertIn("'A1 ", result.text)
        self.assertIn("AY10", result.text)
        self.assertIn("m1 @", result.text)

    def test_segapcm_body_packs_and_loops(self) -> None:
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
        stream = rom_block(0x80, 0x1000, 0, memory) + commands
        result = convert_vgm(load(make_vgm(stream, raw_clocks={0x38: 4_000_000})), timing="exact", optimize=False, asset_prefix="song")
        self.assertIn("'Z01 ", result.text)
        self.assertIn("'@ PI 0,SPCM", result.text)
        self.assertEqual(result.stats["samples"], 1)
        body = next(iter(result.assets.values()))
        self.assertEqual(len(body), 0x200)

    def test_okim6258_stream_transcodes_to_segapcm(self) -> None:
        adpcm = bytes((0x12, 0x34, 0x56, 0x78))
        stream = (
            data_block(0x04, adpcm)
            + bytes((0x90, 0, 0x17, 0, 1)) + bytes((0x91, 0, 4, 1, 0))
            + bytes((0x92, 0)) + (7813).to_bytes(4, "little")
            + bytes((0x95, 0, 0, 0, 0)) + wait(1000) + bytes((0x94, 0))
        )
        data = make_vgm(stream, raw_clocks={0x90: 8_000_000})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        self.assertEqual(result.stats["okim6258_hits"], 1)
        self.assertEqual(result.stats["okim6258_samples"], 1)
        self.assertIn("'Z01 ", result.text)
        self.assertIn("'@ PD", result.text)
        self.assertIn("SPCM", result.text)
        body = next(iter(result.assets.values()))
        self.assertEqual(len(body), 8)

    def test_okim6295_nmk112_phrases_transcode_to_segapcm(self) -> None:
        body = bytes((0x12, 0x34, 0x56, 0x78))
        wrong_page = b"\xFF" * 4
        start, stop = 0x14000, 0x14003
        header = start.to_bytes(3, "big") + stop.to_bytes(3, "big")
        memory = (
            rom_block(0x8B, 0x50000, 0x10008, header)
            + rom_block(0x8B, 0x50000, 0x14000, wrong_page)
            + rom_block(0x8B, 0x50000, 0x24000, body)
        )
        commands = (
            write(0xB8, 0x0E, 0x81)
            + write(0xB8, 0x10, 0x01) + write(0xB8, 0x11, 0x02)
            + write(0xB8, 0x00, 0x81) + write(0xB8, 0x00, 0x30)
            + wait(100) + write(0xB8, 0x00, 0x18)
        )
        data = make_vgm(memory + commands, version=0x161, raw_clocks={0x98: 0x80000000 | 3_200_000})
        result = convert_vgm(load(data), timing="exact", optimize=False, asset_prefix="song")
        self.assertEqual(result.stats["okim6295_hits"], 2)
        self.assertEqual(result.stats["okim6295_samples"], 1)
        self.assertIn("'Z01 ", result.text)
        self.assertIn("'Z02 ", result.text)
        self.assertEqual(next(iter(result.assets.values())), _decode_okim6295(body))
        self.assertTrue(any("OKIM6295 transcoded to SegaPCM: 2 hit" in warning for warning in result.warnings))

    def test_y8950_adpcm_uses_exact_preimage_asset(self) -> None:
        memory = bytes([0x00, 0x80] * 0x200)
        commands = (
            write(0x5C, 0x09, 0x10) + write(0x5C, 0x0A, 0x00)
            + write(0x5C, 0x0B, 0x1F) + write(0x5C, 0x0C, 0x00)
            + write(0x5C, 0x10, 0x00) + write(0x5C, 0x11, 0x10)
            + write(0x5C, 0x12, 0xF0) + write(0x5C, 0x07, 0x80)
            + wait(100) + write(0x5C, 0x07, 0x01)
        )
        stream = rom_block(0x88, 0x1000, 0, memory) + commands
        result = convert_vgm(load(make_vgm(stream, raw_clocks={0x58: 3_579_545})), timing="exact", optimize=False, asset_prefix="song")
        self.assertIn("'B15 ", result.text)
        self.assertIn("Y8950", result.text)
        self.assertEqual(result.stats["samples"], 1)
        self.assertTrue(result.assets)
        self.assertIn("song_assets/", result.text)

    def test_ym2612_dac_bank_run_becomes_one_sample(self) -> None:
        body = bytes(range(40, 80))
        stream = (
            data_block(0x00, body)
            + write(0x52, 0x2B, 0x80)
            + bytes((0x82,)) * len(body)
            + write(0x52, 0x2B, 0x00)
        )
        result = convert_vgm(load(make_vgm(stream, raw_clocks={0x2C: 7_670_453})), timing="exact", optimize=False, asset_prefix="song")
        self.assertEqual(result.stats["samples"], 1)
        self.assertIn("m1", result.text)
        self.assertIn("'F6 ", result.text)
        self.assertIn("'@ P 0,", result.text)
        asset_name, data = next(iter(result.assets.items()))
        self.assertEqual(data, body)
        self.assertIn(f"song_assets/{asset_name}", result.text)
        self.assertNotIn("DAC-mode", " ".join(result.warnings))


    def test_one_bit_dram_uses_four_byte_addresses(self) -> None:
        commands = (
            write(0x57, 0x01, 0x00)
            + write(0x57, 0x02, 0x40) + write(0x57, 0x03, 0x00)
            + write(0x57, 0x04, 0x7F) + write(0x57, 0x05, 0x00)
            + write(0x57, 0x09, 0x00) + write(0x57, 0x0A, 0x08)
            + write(0x57, 0x0B, 0x7F) + write(0x57, 0x00, 0x80)
            + wait(100) + write(0x57, 0x00, 0x01)
        )
        memory = bytes(range(256)) * 4
        stream = rom_block(0x81, 0x1000, 0, memory) + commands
        result = convert_vgm(load(make_vgm(stream, raw_clocks={0x48: 7_987_200})), timing="exact", optimize=False)
        self.assertEqual(result.stats["samples"], 1)
        self.assertEqual(len(next(iter(result.assets.values()))), 0x100)


if __name__ == "__main__":
    unittest.main()

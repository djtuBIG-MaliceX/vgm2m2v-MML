from __future__ import annotations

import gzip
import math
from pathlib import Path
import struct
import tempfile
import unittest

from vgm2m2vmml.vgm import _CMD_INFO, _decompress_data_block, load_vgm
from vgm_builder import data_block, make_vgm, ram_block, rom_block, sn, wait, write


class VgmParserTests(unittest.TestCase):
    def load(self, data: bytes, *, compress: bool = False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / ("song.vgz" if compress else "song.vgm")
        path.write_bytes(gzip.compress(data) if compress else data)
        return load_vgm(path)

    def test_vgz_gd3_duration_and_structural_loop(self) -> None:
        commands = sn(0x81) + wait(100) + sn(0x82) + wait(37) + sn(0x9F)
        data = make_vgm(commands, total_samples=137, loop_samples=37, loop_command_offset=5, gd3={"title": "Loop", "author": "Composer"})
        vgm = self.load(data, compress=True)
        self.assertEqual(vgm.name, "Loop")
        self.assertEqual(vgm.gd3["author"], "Composer")
        self.assertEqual(vgm.duration_samples, 137)
        self.assertEqual(vgm.loop_sample, 100)
        self.assertEqual([(w.sample, w.val, w.sequence) for w in vgm.writes], [(0, 0x81, 0), (100, 0x82, 1), (137, 0x9F, 2)])

    def test_loop_requires_a_valid_command_boundary(self) -> None:
        data = make_vgm(wait(100) + sn(0x9F), loop_samples=1)
        vgm = self.load(data)
        self.assertIsNone(vgm.loop_sample)
        self.assertTrue(any("no valid loop-command offset" in warning for warning in vgm.warnings))
        data = make_vgm(wait(100) + sn(0x9F), loop_samples=1, loop_command_offset=1)
        vgm = self.load(data)
        self.assertIsNone(vgm.loop_sample)
        self.assertTrue(any("not a command boundary" in warning for warning in vgm.warnings))

    def test_invalid_and_reserved_opcodes_are_distinct(self) -> None:
        for opcode in (0x01, 0x2A, 0x60, 0x96):
            with self.subTest(opcode=opcode), self.assertRaisesRegex(ValueError, "invalid VGM opcode"):
                self.load(make_vgm(bytes((opcode,))))
        vgm = self.load(make_vgm(b"\xCA\x01\x02\x03" + sn(0x9F)))
        self.assertEqual(vgm.writes[0].val, 0x9F)
        self.assertTrue(any("reserved VGM opcode 0xCA" in warning for warning in vgm.warnings))
        self.assertEqual(_CMD_INFO[0xCA].length, 4)
        self.assertEqual(_CMD_INFO[0xE2].length, 5)
        self.assertEqual(_CMD_INFO[0x93].length, 11)

    def test_truncated_commands_and_data_blocks_fail(self) -> None:
        for commands in (b"\x61\x01", b"\x67\x66\x00\x10\x00\x00\x00\x01", b"\x90\x00\x02"):
            with self.subTest(commands=commands), self.assertRaises(ValueError):
                self.load(make_vgm(commands, include_end=False))

    def test_second_instance_uses_only_extra_header_clock(self) -> None:
        data = make_vgm(sn(0x81) + sn(0x82, second=True), raw_clocks={0x0C: 4_000_000 | 0x40000000}, extra_clocks=[(0, 5_000_000)])
        vgm = self.load(data)
        self.assertEqual(vgm.clock("sn76489", 0), 4_000_000)
        self.assertEqual(vgm.clock("sn76489", 1), 5_000_000)
        self.assertEqual([write.instance for write in vgm.writes], [0, 1])

    def test_main_and_chip_gain_match_libvgm(self) -> None:
        data = make_vgm(sn(0x9F), main_volume=0x20, raw_clocks={0x0C: 4_000_000}, extra_volumes=[(0, 0, 0x40)])
        vgm = self.load(data)
        self.assertEqual(vgm.main_gain, 2.0)
        self.assertEqual(vgm.chip_gain("sn76489"), 0.5)
        data = make_vgm(sn(0x9F), main_volume=0xC1, raw_clocks={0x0C: 4_000_000}, extra_volumes=[(0, 0, 0x8080)])
        vgm = self.load(data)
        self.assertEqual(vgm.main_gain, 0.25)
        self.assertEqual(vgm.chip_gain("sn76489"), 0.5)
        data = make_vgm(write(0x55, 8, 0), raw_clocks={0x44: 3_579_545}, extra_volumes=[(0x86, 0, 0x20)])
        vgm = self.load(data)
        self.assertEqual(vgm.chip_gain("ym2203_ssg"), 0.5)

    def test_sparse_rom_never_materializes_declared_size(self) -> None:
        block = rom_block(0x80, 0xFFFFFFFF, 0x10000, b"abcdef")
        vgm = self.load(make_vgm(block + sn(0x9F)))
        self.assertEqual(len(vgm.rom_slices), 1)
        self.assertEqual(vgm.read_rom("segapcm", 0x10001, 3), b"bcd")
        self.assertIsNone(vgm.read_rom("segapcm", 0x0FFFF, 2))

    def test_nbit_and_delta_compression(self) -> None:
        nbit = bytes((0,)) + (4).to_bytes(4, "little") + bytes((8, 4, 0)) + (0).to_bytes(2, "little") + b"\x12\x34"
        self.assertEqual(_decompress_data_block(0x40, nbit), b"\x01\x02\x03\x04")
        table_payload = bytes((1, 0, 8, 4)) + (2).to_bytes(2, "little") + b"\xFF\x02"
        delta = bytes((1,)) + (3).to_bytes(4, "little") + bytes((8, 4, 0)) + (10).to_bytes(2, "little") + b"\x01\x00"
        vgm = self.load(make_vgm(data_block(0x7F, table_payload) + data_block(0x41, delta) + sn(0x9F)))
        self.assertEqual(bytes(vgm.data_banks[1]), b"\x09\x0B\x0A")

    def test_pcm_bank_write_precedes_short_wait(self) -> None:
        commands = data_block(0, b"abc") + b"\xE0\x01\x00\x00\x00\x80\x82\x80" + wait(3)
        vgm = self.load(make_vgm(commands))
        writes = [write for write in vgm.writes if write.reg == 0x2A]
        self.assertEqual([(write.sample, write.val) for write in writes], [(0, ord("b")), (0, ord("c"))])
        self.assertEqual(vgm.total_samples, 5)
        self.assertEqual(vgm.stats["suppressed_bank_reads"], 1)

    def test_dac_stream_units_reverse_and_interruption(self) -> None:
        commands = bytearray()
        commands.extend(data_block(0, b"abcdef"))
        commands.extend(b"\x90\x01\x02\x00\x2A")
        commands.extend(b"\x91\x01\x00\x02\x00")
        commands.extend(b"\x92\x01" + (22050).to_bytes(4, "little"))
        commands.extend(b"\x93\x01\x00\x00\x00\x00\x94\x04\x00\x00\x00")
        commands.append(0x71)
        commands.extend(b"\x94\x01")
        vgm = self.load(make_vgm(bytes(commands)))
        self.assertEqual(len(vgm.dac_streams), 1)
        play = vgm.dac_streams[0]
        self.assertEqual(play.commands, 2)
        self.assertEqual(play.natural_end_sample, 4)
        self.assertEqual(play.stop_sample, 2)
        self.assertTrue(play.loop)
        self.assertTrue(play.reverse)

    def test_ay_stereo_and_unsupported_chip_are_reported(self) -> None:
        vgm = self.load(make_vgm(b"\x31\x55" + write(0xBC, 1, 2) + sn(0x9F)))
        self.assertTrue(any("AY stereo" in warning for warning in vgm.warnings))
        self.assertEqual(vgm.unsupported_counts[("wonderswan", 0)], 1)
        self.assertTrue(any("unsupported chip wonderswan[0]" in warning for warning in vgm.warnings))

    def test_legacy_fm_clock_is_assigned_by_first_write(self) -> None:
        data = make_vgm(write(0x54, 8, 0), version=0x101, raw_clocks={0x10: 3_000_000})
        vgm = self.load(data)
        self.assertEqual(vgm.clock("ym2151"), 3_000_000)
        self.assertEqual(vgm.raw_clocks["ym2413"], 0)

    def test_actual_stream_duration_replaces_large_header_error(self) -> None:
        vgm = self.load(make_vgm(wait(100) + sn(0x9F), total_samples=10000))
        self.assertEqual(vgm.duration_samples, 100)
        self.assertEqual(vgm.header_total_samples, 10000)
        self.assertTrue(any("using stream duration" in warning for warning in vgm.warnings))

    def test_reserved_tails_and_new_known_writes_stay_synchronized(self) -> None:
        commands = b"\xD7\x01\x02\x03\xE2\x01\x02\x03\x04" + write(0x40, 1, 2) + b"\xC9\x00\x01\x02" + sn(0x9F)
        vgm = self.load(make_vgm(commands))
        self.assertEqual(vgm.unsupported_counts[("mikey", 0)], 1)
        self.assertEqual(vgm.unsupported_counts[("bsmt2000", 0)], 1)
        self.assertEqual(vgm.writes[-1].chip, "sn76489")
        self.assertEqual(vgm.duration_samples, 0)

    def test_ram_blocks_and_rf5c_bank_copy(self) -> None:
        commands = ram_block(0xC0, 0x10, b"ab") + ram_block(0xE1, 0x10000, b"cd")
        commands += data_block(1, b"xy") + write(0xB0, 7, 2)
        commands += b"\x68\x00\x01\x00\x00\x00\x01\x00\x00\x02\x00\x00"
        commands += b"\x68\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00" + sn(0x9F)
        vgm = self.load(make_vgm(commands))
        self.assertEqual(vgm.read_rom("rf5c68_ram", 0x10, 2), b"ab")
        self.assertEqual(vgm.read_rom("es5503_ram", 0x10000, 2), b"cd")
        copied = next(s for s in vgm.rom_slices if s.data == b"xy")
        self.assertEqual(copied.start, 0x2001)
        self.assertEqual(vgm.pcm_ram_writes[0].length, 2)
        self.assertTrue(vgm.pcm_ram_writes[0].copied)
        self.assertEqual(vgm.pcm_ram_writes[1].length, 0x1000000)
        self.assertFalse(vgm.pcm_ram_writes[1].copied)

    def test_dac_all_length_units_and_rate_points(self) -> None:
        cases = ((1, 4, 4), (2, 50, 50), (3, 0, 3), (4, 4, 2))
        for mode, length, expected in cases:
            with self.subTest(mode=mode):
                commands = data_block(0, b"abcdef")
                commands += b"\x90\x01\x02\x00\x2A\x91\x01\x00\x02\x00"
                commands += b"\x92\x01" + (1000).to_bytes(4, "little")
                commands += b"\x93\x01\x00\x00\x00\x00" + bytes((mode,)) + length.to_bytes(4, "little")
                commands += b"\x92\x01" + (2000).to_bytes(4, "little")
                vgm = self.load(make_vgm(commands))
                play = vgm.dac_streams[0]
                self.assertEqual(play.commands, expected)
                self.assertEqual(play.rate_points, [(0, 2000)])

    def test_dac_block_items_and_stop_all(self) -> None:
        commands = data_block(0, b"abcd") + data_block(0, b"EF")
        commands += b"\x90\x02\x02\x00\x2A\x91\x02\x00\x01\x00"
        commands += b"\x92\x02" + (44100).to_bytes(4, "little")
        commands += b"\x95\x02\x01\x00\x00" + wait(1) + b"\x94\xFF"
        vgm = self.load(make_vgm(commands))
        play = vgm.dac_streams[0]
        self.assertEqual((play.block, play.offset, play.commands), (1, 4, 2))
        self.assertEqual(play.natural_end_sample, 2)
        self.assertEqual(play.stop_sample, 1)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from oracle import compile_mml, mvc_available
from test_opm import opm_patch
from vgm_builder import make_vgm, wait, write


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class OpmOracleTests(unittest.TestCase):
    def test_full_and_partial_mask_compile(self) -> None:
        for mask in (0x78, 0x48):
            with self.subTest(mask=mask), tempfile.TemporaryDirectory() as directory:
                commands = opm_patch() + write(0x54, 0x08, mask) + wait(100) + write(0x54, 0x08, 0)
                source = Path(directory) / "source.vgm"
                source.write_bytes(make_vgm(commands, raw_clocks={0x30: 3_579_545}))
                result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
                output = compile_mml(result.text, Path(directory), "song")
                rebuilt = load_vgm(output)
                self.assertEqual(rebuilt.duration_samples, 100)
                self.assertTrue(any(write.reg == 0x28 and write.val == 0x4A for write in rebuilt.writes))
                self.assertTrue(any(write.reg == 0x30 and write.val == 0x80 for write in rebuilt.writes))
                self.assertTrue(any(write.reg == 0x08 and write.val == mask for write in rebuilt.writes))
                if mask == 0x78:
                    expected = {
                        0x40: 0x01, 0x48: 0x01, 0x50: 0x01, 0x58: 0x01,
                        0x60: 0x0A, 0x68: 0x14, 0x70: 0x1E, 0x78: 0x28,
                        0x80: 0x1F, 0x88: 0x1F, 0x90: 0x1F, 0x98: 0x1F,
                        0xA0: 0x00, 0xA8: 0x00, 0xB0: 0x00, 0xB8: 0x00,
                        0xC0: 0x00, 0xC8: 0x00, 0xD0: 0x00, 0xD8: 0x00,
                        0xE0: 0xF7, 0xE8: 0xF7, 0xF0: 0xF7, 0xF8: 0xF7,
                    }
                    for register, value in expected.items():
                        self.assertTrue(
                            any(write.reg == register and write.val == value for write in rebuilt.writes),
                            f"register {register:02X} was not restored with {value:02X}",
                        )
                else:
                    self.assertTrue(any(write.reg == 0x60 and write.val == 0x0A for write in rebuilt.writes))
                    self.assertTrue(any(write.reg == 0x68 and write.val == 0x7F for write in rebuilt.writes))
                    self.assertTrue(any(write.reg == 0x70 and write.val == 0x7F for write in rebuilt.writes))
                    self.assertTrue(any(write.reg == 0x78 and write.val == 0x28 for write in rebuilt.writes))

    def test_noise_lfo_and_second_instance_compile(self) -> None:
        commands = opm_patch() + write(0x54, 0x0F, 0x8C) + write(0x54, 0x18, 0x20) + write(0x54, 0x19, 0x81) + write(0x54, 0x1B, 1) + write(0x54, 0x08, 0x78)
        commands += opm_patch() + write(0xA4, 0x08, 0x78) + wait(100) + write(0x54, 0x08, 0) + write(0xA4, 0x08, 0)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.vgm"
            source.write_bytes(make_vgm(commands, raw_clocks={0x30: 3_579_545 | 0x40000000}, extra_clocks=[(3, 3_579_545)]))
            result = convert_vgm(load_vgm(source), timing="exact", optimize=False)
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            self.assertTrue(any(write.reg == 0x0F and write.val == 0x8C for write in rebuilt.writes))
            self.assertTrue(any(write.reg == 0x18 and write.val == 0x20 for write in rebuilt.writes))
            self.assertTrue(any(write.instance == 1 for write in rebuilt.writes))


if __name__ == "__main__":
    unittest.main()

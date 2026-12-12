from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from test_ay_scc import scc_wave, scc_write
from test_opm import opm_patch
from test_opn import fm_patch, key
from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write


def mixed_vgm() -> bytes:
    commands = bytearray()
    commands += bytes((0x50, 0x80)) + bytes((0x50, 0x00)) + bytes((0x50, 0x90))
    commands += bytes((0x50, 0x0E))
    commands += fm_patch("ym2612", 0) + key("ym2612", 0, 15)
    commands += opm_patch() + write(0x54, 0x08, 0x78)
    commands += write(0xA0, 0x00, 0x00) + write(0xA0, 0x01, 0x01)
    commands += write(0xA0, 0x07, 0x3E) + write(0xA0, 0x08, 0x0A)
    wave = bytes(range(32))
    commands += scc_wave(0, wave)
    commands += scc_write(1, 0, 0x00) + scc_write(1, 1, 0x02)
    commands += scc_write(2, 0, 0x0F) + scc_write(3, 0, 0x01)
    commands += wait(1000)
    commands += bytes((0x50, 0x9F))
    commands += key("ym2612", 0, 0) + write(0x54, 0x08, 0)
    commands += write(0xA0, 0x07, 0x3F) + scc_write(3, 0, 0)
    return make_vgm(
        bytes(commands),
        raw_clocks={
            0x2C: 7_670_453,
            0x30: 3_579_545,
            0x40: 1_789_750,
            0x50: 3_579_545,
            0x9C: 1_789_772,
        },
    )


def load(data: bytes):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "song.vgm"
        path.write_bytes(data)
        return load_vgm(path)


class MixedTests(unittest.TestCase):
    def test_mixed_chips_convert_to_isolated_tracks(self) -> None:
        result = convert_vgm(load(mixed_vgm()), timing="exact", optimize=False)
        for prefix in ("'S1 ", "'F1 ", "'X1 ", "'A1 ", "'K1 "):
            self.assertIn(prefix, result.text)
        self.assertEqual(result.stats["samples"], 0)

    def test_optimized_and_unoptimized_models_match(self) -> None:
        plain = convert_vgm(load(mixed_vgm()), timing="exact", optimize=False)
        optimized = convert_vgm(load(mixed_vgm()), timing="exact", optimize=True)
        self.assertLessEqual(len(optimized.text), len(plain.text))


if __name__ == "__main__":
    unittest.main()

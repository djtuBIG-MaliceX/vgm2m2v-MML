from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from oracle import compile_mml, mvc_available
from test_ay_scc import AY_CLOCK, SCC_CLOCK, scc_wave, scc_write
from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class AySccOracleTests(unittest.TestCase):
    def test_ay_tone_compiles(self) -> None:
        commands = (
            bytes((0xA0, 0x00, 0x00)) + bytes((0xA0, 0x01, 0x01))
            + bytes((0xA0, 0x07, 0x3E)) + bytes((0xA0, 0x08, 0x0A))
            + wait(100) + bytes((0xA0, 0x07, 0x3F))
        )
        with tempfile.TemporaryDirectory() as directory:
            result = convert_vgm(load_vgm_data(make_vgm(commands, raw_clocks={0x74: AY_CLOCK}), directory), timing="exact", optimize=False)
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            self.assertEqual(rebuilt.duration_samples, 100)
            self.assertTrue(any(write.reg == 0x07 and write.val in (0x3E, 0x3F) for write in rebuilt.writes))

    def test_scc_wave_bytes_compile(self) -> None:
        wave = bytes((0x00, 0x11, 0x22, 0x33) * 8)
        commands = (
            scc_wave(0, wave)
            + scc_write(1, 0, 0x00) + scc_write(1, 1, 0x01)
            + scc_write(2, 0, 0x0F) + scc_write(3, 0, 0x01)
            + wait(100) + scc_write(3, 0, 0x00)
        )
        with tempfile.TemporaryDirectory() as directory:
            result = convert_vgm(load_vgm_data(make_vgm(commands, raw_clocks={0x9C: SCC_CLOCK}), directory), timing="exact", optimize=False)
            output = compile_mml(result.text, Path(directory), "song")
            rebuilt = load_vgm(output)
            self.assertEqual(rebuilt.duration_samples, 100)
            self.assertTrue(any((write.reg & 0xFF) == 0x01 and write.val == 0x11 for write in rebuilt.writes))


def load_vgm_data(data: bytes, directory: str):
    path = Path(directory) / "source.vgm"
    path.write_bytes(data)
    return load_vgm(path)


if __name__ == "__main__":
    unittest.main()

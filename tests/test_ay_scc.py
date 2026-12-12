from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write

AY_CLOCK = 1_789_750
SCC_CLOCK = 1_789_772


def scc_write(port: int, register: int, value: int) -> bytes:
    return bytes((0xD2, port & 0xFF, register & 0xFF, value & 0xFF))


def scc_wave(port: int, data: bytes, address: int = 0) -> bytes:
    return b"".join(scc_write(port, address + index, value) for index, value in enumerate(data))


def load(data: bytes):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "song.vgm"
        path.write_bytes(data)
        return load_vgm(path)


class AySccTests(unittest.TestCase):
    def test_ay_tone_noise_and_envelope(self) -> None:
        tone = bytes((0xA0, 0x00, 0x00)) + bytes((0xA0, 0x01, 0x01))
        mixer = bytes((0xA0, 0x07, 0x3E))
        volume = bytes((0xA0, 0x08, 0x0A))
        off = bytes((0xA0, 0x07, 0x3F))
        commands = tone + mixer + volume + wait(100) + off
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x74: AY_CLOCK})), timing="exact", optimize=False)
        self.assertIn("'A1 ", result.text)
        self.assertIn("P1", result.text)
        self.assertIn("P0", result.text)
        self.assertIn("v10", result.text)
        envelope = bytes((0xA0, 0x08, 0x1D)) + bytes((0xA0, 0x0B, 0x10)) + bytes((0xA0, 0x0D, 0x0A))
        result = convert_vgm(load(make_vgm(commands + envelope, raw_clocks={0x74: AY_CLOCK})), timing="exact", optimize=False)
        self.assertTrue(any("hardware-envelope" in warning for warning in result.warnings))
        repeats = commands + wait(100) + bytes((0xA0, 0x07, 0x3E))
        repeats += bytes((0xA0, 0x08, 0x03)) + wait(100) + bytes((0xA0, 0x08, 0x0F))
        repeats += wait(100) + bytes((0xA0, 0x08, 0x0A)) + wait(100)
        result = convert_vgm(load(make_vgm(repeats, raw_clocks={0x74: AY_CLOCK})), timing="exact", optimize=False)
        self.assertGreaterEqual(result.text.count("v10"), 2)
        self.assertIn("v15", result.text)

    def test_ym2149_pin26_low_transposes_one_octave_down(self) -> None:
        commands = (
            bytes((0xA0, 0x00, 0x00)) + bytes((0xA0, 0x01, 0x01))
            + bytes((0xA0, 0x07, 0x3E)) + bytes((0xA0, 0x08, 0x00)) + wait(100)
        )
        plain = convert_vgm(load(make_vgm(commands, raw_clocks={0x74: AY_CLOCK})), timing="exact", optimize=False)
        pinned = convert_vgm(load(make_vgm(
            commands, raw_clocks={0x74: AY_CLOCK}, ay8910_type=0x10, ay8910_flags=0x10,
        )), timing="exact", optimize=False)
        plain_line = next(line for line in plain.text.splitlines() if line.startswith("'A1 "))
        pinned_line = next(line for line in pinned.text.splitlines() if line.startswith("'A1 "))
        self.assertIn(" o4 ", plain_line)
        self.assertIn(" o3 ", pinned_line)
        self.assertTrue(any("pin 26 low" in warning for warning in pinned.warnings))

    def test_scc_wave_gate_and_wave_dedup(self) -> None:
        wave = bytes((0x00, 0x11, 0x22, 0x33) * 8)
        commands = (
            scc_wave(0, wave)
            + scc_write(1, 0, 0x00) + scc_write(1, 1, 0x01)
            + scc_write(2, 0, 0x0F) + scc_write(3, 0, 0x01)
            + wait(100) + scc_write(3, 0, 0x00)
        )
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x9C: SCC_CLOCK})), timing="exact", optimize=False)
        self.assertIn("'K1 ", result.text)
        self.assertIn("'@ H0 ", result.text)
        self.assertEqual(result.text.count("'@ H0 "), 1)

    def test_scc_plus_channel_five_has_independent_wave(self) -> None:
        wave = bytes(range(32))
        commands = scc_wave(4, wave, 0x80)
        commands += scc_write(1, 8, 0x00) + scc_write(1, 9, 0x01)
        commands += scc_write(2, 4, 0x0F) + scc_write(3, 0x0F, 0x1F) + wait(100) + scc_write(3, 0x0F, 0)
        result = convert_vgm(load(make_vgm(commands, raw_clocks={0x9C: SCC_CLOCK | 0x80000000})), timing="exact", optimize=False)
        self.assertTrue(any("SCC+" in warning for warning in result.warnings))
        self.assertIn("'K5 ", result.text)
        self.assertIn("'@ H0 ", result.text)


if __name__ == "__main__":
    unittest.main()

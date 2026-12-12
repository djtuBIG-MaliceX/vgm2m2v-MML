from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vgm2m2vmml.convert import convert_vgm
from vgm2m2vmml.vgm import load_vgm
from vgm_builder import make_vgm, wait, write

COMMANDS = {"ym2203": 0x55, "ym2608": 0x56, "ym2612": 0x52}
BANKS = {"ym2203": 0x55, "ym2608": 0x57, "ym2612": 0x53}
CLOCK_OFFSETS = {"ym2203": 0x44, "ym2608": 0x48, "ym2612": 0x2C}
CLOCKS = {"ym2203": 3_993_600, "ym2608": 7_987_200, "ym2612": 7_670_454}


def fm_patch(kind: str, channel: int) -> bytes:
    command = COMMANDS[kind] if channel < 3 else BANKS[kind]
    low = channel % 3
    output = bytearray()
    for operator in range(4):
        base = low + operator * 4
        output += write(command, 0x30 + base, 1 + operator)
        output += write(command, 0x40 + base, 10 + operator * 10)
        output += write(command, 0x50 + base, 0x1F)
        output += write(command, 0x60 + base, 0)
        output += write(command, 0x70 + base, 0)
        output += write(command, 0x80 + base, 0xF7)
        output += write(command, 0x90 + base, 0)
    output += write(command, 0xA4 + low, 0x2A)
    output += write(command, 0xA0 + low, 0x80)
    output += write(command, 0xB0 + low, (1 << 3) | 4)
    if kind != "ym2203":
        output += write(command, 0xB4 + low, 0xC0)
    return bytes(output)


def key(kind: str, channel: int, mask: int, command: int | None = None) -> bytes:
    raw = channel if channel < 3 else channel + 1
    return write(command or COMMANDS[kind], 0x28, (mask << 4) | raw)


def load(data: bytes):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "song.vgm"
        path.write_bytes(data)
        return load_vgm(path)


def convert(commands: bytes, kind: str, clock: int | None = None):
    data = make_vgm(commands, raw_clocks={CLOCK_OFFSETS[kind]: clock or CLOCKS[kind]})
    return convert_vgm(load(data), timing="exact", optimize=False)


class OpnTests(unittest.TestCase):
    def test_ym2203_note_patch_and_clock(self) -> None:
        commands = fm_patch("ym2203", 0) + key("ym2203", 0, 15) + wait(100) + key("ym2203", 0, 0)
        result = convert(commands, "ym2203")
        self.assertIn("'N1 ", result.text)
        self.assertIn("'@ N 0", result.text)
        self.assertIn("'@ 004,001", result.text)
        self.assertIn("v97", result.text)
        slower = convert(commands, "ym2203", 2_000_000)
        self.assertTrue(any("compensated" in warning for warning in slower.warnings))

    def test_ym2608_six_fm_channels_use_their_parts(self) -> None:
        commands = bytearray()
        for channel in range(6):
            commands += fm_patch("ym2608", channel)
            commands += key("ym2608", channel, 15)
            commands += wait(10)
            commands += key("ym2608", channel, 0)
        result = convert(bytes(commands), "ym2608")
        for channel in range(6):
            self.assertIn(f"'P{channel + 1:02d} ", result.text)

    def test_initial_pan_writes_use_the_channel_register(self) -> None:
        commands = bytearray()
        for channel, pan in ((0, 0x40), (1, 0x80), (2, 0xC0)):
            commands += fm_patch("ym2608", channel)
            commands += write(0x56, 0xB4 + channel, pan)
            commands += key("ym2608", channel, 15)
            commands += wait(20)
            commands += key("ym2608", channel, 0)
            commands += wait(1)
        result = convert(bytes(commands), "ym2608")
        lines = {line.split()[0][1:]: line for line in result.text.splitlines() if line.startswith("'P0")}
        self.assertIn("y$B4,$40", lines["P01"])
        self.assertIn("y$B5,$80", lines["P02"])
        self.assertIn("y$B6,$C0", lines["P03"])
        self.assertNotIn("y$B4,$C0", "\n".join(value for key, value in lines.items() if key != "P01"))

    def test_ym2612_bank_one_routes_to_f4(self) -> None:
        commands = fm_patch("ym2612", 3) + key("ym2612", 3, 15) + wait(100) + key("ym2612", 3, 0)
        result = convert(commands, "ym2612")
        self.assertIn("'F4 ", result.text)
        self.assertEqual(result.warnings, [])

    def test_ssg_tone_noise_and_envelope_fallback(self) -> None:
        commands = (
            write(0x55, 0x00, 0x00) + write(0x55, 0x01, 0x01)
            + write(0x55, 0x07, 0x3E) + write(0x55, 0x08, 0x0A)
            + wait(100) + write(0x55, 0x07, 0x3F)
        )
        result = convert(commands, "ym2203")
        self.assertIn("'N7 ", result.text)
        self.assertIn("P1", result.text)
        self.assertIn("P0", result.text)
        self.assertIn("v10", result.text)
        envelope = write(0x55, 0x08, 0x1D) + write(0x55, 0x0B, 0x10) + write(0x55, 0x0D, 0x0A)
        result = convert(commands + envelope, "ym2203")
        self.assertTrue(any("hardware-envelope" in warning or "envelope" in warning for warning in result.warnings))
        repeats = commands + wait(100) + write(0x55, 0x07, 0x3E)
        repeats += write(0x55, 0x08, 0x03) + wait(100) + write(0x55, 0x08, 0x0F)
        repeats += wait(100) + write(0x55, 0x08, 0x0A) + wait(100)
        result = convert(repeats, "ym2203")
        self.assertGreaterEqual(result.text.count("v10"), 2)
        self.assertIn("v15", result.text)

    def test_channel_three_special_mode_is_preserved(self) -> None:
        commands = (
            write(0x55, 0x27, 0x40)
            + write(0x55, 0xA4, 0x2A) + write(0x55, 0xA0, 0x80)
            + write(0x55, 0xA8, 0x7A) + write(0x55, 0xAC, 0x11)
            + write(0x55, 0xA9, 0x1A) + write(0x55, 0xAD, 0x0E)
            + write(0x55, 0xAA, 0x0D) + write(0x55, 0xAE, 0x13)
            + write(0x55, 0x28, 0xF2) + wait(100) + write(0x55, 0x28, 0x02)
        )
        result = convert(commands, "ym2203")
        self.assertTrue(any("special mode" in warning for warning in result.warnings))
        self.assertIn("'N3 ", result.text)
        self.assertIn("y$A8,$7A", result.text)
        self.assertIn("y$AE,$13", result.text)
        self.assertIn("y$28,$F2", result.text)

    def test_special_mode_frequencies_do_not_overwrite_fm1_or_fm2_pan(self) -> None:
        commands = (
            write(0x56, 0xB4, 0xC0) + write(0x56, 0xB5, 0xC0)
            + write(0x56, 0xA8, 0x7A) + write(0x56, 0xAC, 0x11)
            + write(0x56, 0xA9, 0x6A) + write(0x56, 0xAD, 0x2B)
            + fm_patch("ym2608", 0) + key("ym2608", 0, 15)
            + fm_patch("ym2608", 1) + key("ym2608", 1, 15)
            + wait(20) + key("ym2608", 0, 0) + key("ym2608", 1, 0)
        )
        result = convert(commands, "ym2608")
        lines = {line.split()[0][1:]: line for line in result.text.splitlines() if line.startswith("'P0")}
        for part in ("P01", "P02"):
            self.assertIn("p3", lines[part])
            self.assertNotIn("p0", lines[part])
            self.assertNotIn("p1", lines[part])
            self.assertNotIn("p2", lines[part])

    def test_special_mode_channel_pan_is_visible_on_p03(self) -> None:
        commands = (
            write(0x56, 0x27, 0x40)
            + write(0x56, 0xB6, 0x80)
            + write(0x56, 0xA8, 0x7A) + write(0x56, 0xAC, 0x11)
            + write(0x56, 0x28, 0xF2)
            + wait(20) + write(0x56, 0x28, 0x02)
        )
        result = convert(commands, "ym2608")
        lines = {line.split()[0][1:]: line for line in result.text.splitlines() if line.startswith("'P0")}
        self.assertIn("p2", lines["P03"])
        self.assertIn("y$B6,$80", lines["P03"])

    def test_ym2608_special_mode_does_not_flatten_bank_one_into_p03(self) -> None:
        commands = (
            write(0x56, 0x27, 0x40)
            + write(0x56, 0xA4, 0x2A) + write(0x56, 0xA0, 0x80)
            + write(0x56, 0xA8, 0x7A) + write(0x56, 0xAC, 0x11)
            + write(0x56, 0xA9, 0x1A) + write(0x56, 0xAD, 0x0E)
            + write(0x56, 0xAA, 0x0D) + write(0x56, 0xAE, 0x13)
            + write(0x56, 0x28, 0xF2)
            + wait(10)
            + fm_patch("ym2608", 5) + key("ym2608", 5, 15)
            + wait(10)
            + write(0x56, 0x28, 0x32)
            + wait(10) + write(0x56, 0x28, 0x02)
        )
        result = convert(commands, "ym2608")
        lines = {line.split()[0][1:]: line for line in result.text.splitlines() if line.startswith("'P0")}
        self.assertIn("y$A8,$7A", lines["P03"])
        self.assertIn("y$28,$F2", lines["P03"])
        self.assertNotIn("y$A5,$23", lines["P03"])
        self.assertNotIn("y$A1,$2A", lines["P03"])
        self.assertIn("'P06 ", result.text)

    def test_ym2608_rhythm_is_preserved_by_register_timing(self) -> None:
        commands = write(0x56, 0x10, 0x81) + write(0x56, 0x11, 0x20) + write(0x56, 0x18, 0x1F) + wait(100) + write(0x56, 0x10, 0x01)
        result = convert(commands, "ym2608")
        self.assertIn("'P13 ", result.text)
        self.assertIn("y$10,$81", result.text)
        self.assertIn("y$18,$1F", result.text)

    def test_ym2608_rhythm_level_writes_precede_trigger_in_source_order(self) -> None:
        commands = (
            write(0x56, 0x18, 0xDF) + write(0x56, 0x19, 0xDC)
            + write(0x56, 0x1B, 0xD0) + write(0x56, 0x10, 0x08)
            + wait(10) + write(0x56, 0x10, 0x88)
        )
        result = convert(commands, "ym2608")
        line = next(line for line in result.text.splitlines() if line.startswith("'P13 "))
        ordered = ["y$18,$DF", "y$19,$DC", "y$1B,$D0", "y$10,$08", "y$10,$88"]
        positions = [line.index(token) for token in ordered]
        self.assertEqual(positions, sorted(positions))
        self.assertFalse(any(line.startswith("'P14 ") for line in result.text.splitlines()))


if __name__ == "__main__":
    unittest.main()

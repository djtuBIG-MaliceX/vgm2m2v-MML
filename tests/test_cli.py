from __future__ import annotations

import argparse
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from vgm2m2vmml.cli import _atomic_write, _iter_inputs, build_parser, main
from vgm_builder import make_vgm, sn


class CliTests(unittest.TestCase):
    def test_inputs_are_immediate_sorted_vgm_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("z.VGZ", "A.vgm", "ignore.txt", "b.vgm"):
                (root / name).write_bytes(b"")
            (root / "nested").mkdir()
            (root / "nested" / "c.vgm").write_bytes(b"")
            self.assertEqual([path.name for path in _iter_inputs(root)], ["A.vgm", "b.vgm", "z.VGZ"])
            self.assertEqual(_iter_inputs(root / "ignore.txt"), [])

    def test_bpm_must_be_integer_in_range(self) -> None:
        parser = build_parser()
        self.assertEqual(parser.parse_args(["convert", "in.vgm", "--bpm", "137"]).bpm, 137)
        for value in ("137.5", "0", "1201"):
            with self.subTest(value=value), self.assertRaises(SystemExit) as raised:
                parser.parse_args(["convert", "in.vgm", "--bpm", value])
            self.assertEqual(raised.exception.code, 2)

    def test_exact_rejects_bpm_before_loading_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "in.vgm"
            source.write_bytes(b"not parsed")
            with mock.patch("sys.stderr") as stderr:
                self.assertEqual(main(["convert", str(source), "--timing", "exact", "--bpm", "120"]), 2)
            self.assertIn("--bpm is invalid", "".join(str(call.args[0]) for call in stderr.write.call_args_list))

    def test_atomic_write_replaces_without_leaving_temporaries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested" / "song.mml"
            _atomic_write(output, b"first")
            _atomic_write(output, b"second")
            self.assertEqual(output.read_bytes(), b"second")
            self.assertEqual([path.name for path in output.parent.iterdir()], ["song.mml"])

    def test_convert_writes_output_and_strict_suppresses_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "song.vgm"
            output = Path(directory) / "out.gwi"
            source.write_bytes(make_vgm(sn(0x9F), raw_clocks={0x0C: 3_579_545}))
            self.assertEqual(main(["convert", str(source), "-o", str(output), "--timing", "exact", "--quiet"]), 0)
            self.assertTrue(output.read_bytes().startswith(b"\xef\xbb\xbf"))
            output.unlink()
            source.write_bytes(make_vgm(sn(0x9F)))
            self.assertEqual(main(["convert", str(source), "-o", str(output), "--strict", "--quiet"]), 1)
            self.assertFalse(output.exists())

    def test_report_prints_metadata_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "song.vgm"
            source.write_bytes(make_vgm(sn(0x9F), gd3={"title": "Read only"}))
            before = {path.name for path in Path(directory).iterdir()}
            with mock.patch("sys.stdout") as stdout:
                self.assertEqual(main(["report", str(source)]), 0)
            output = "".join(str(call.args[0]) for call in stdout.write.call_args_list)
            self.assertIn("Read only", output)
            self.assertIn("sn76489", output)
            self.assertEqual({path.name for path in Path(directory).iterdir()}, before)


if __name__ == "__main__":
    unittest.main()

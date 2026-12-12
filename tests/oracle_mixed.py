from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from oracle import compile_mml, compiled_writes, mvc_available
from test_mixed import load, mixed_vgm
from vgm2m2vmml.convert import convert_vgm


@unittest.skipUnless(mvc_available(), "mvcx64/.NET unavailable")
class MixedOracleTests(unittest.TestCase):
    def test_optimized_and_unoptimized_compile_to_identical_events(self) -> None:
        plain = convert_vgm(load(mixed_vgm()), timing="exact", optimize=False)
        optimized = convert_vgm(load(mixed_vgm()), timing="exact", optimize=True)
        with tempfile.TemporaryDirectory() as directory:
            plain_vgm = compile_mml(plain.text, Path(directory), "plain")
            optimized_vgm = compile_mml(optimized.text, Path(directory), "optimized")
            plain_events = [(sample, chip, instance, reg, value) for sample, chip, instance, reg, value, _sequence in compiled_writes(plain_vgm)]
            optimized_events = [(sample, chip, instance, reg, value) for sample, chip, instance, reg, value, _sequence in compiled_writes(optimized_vgm)]
            self.assertEqual(plain_events, optimized_events)


if __name__ == "__main__":
    unittest.main()

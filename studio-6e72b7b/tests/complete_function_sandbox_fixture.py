"""Independent synthetic extraction fixture, separate from benchmark acceptance."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent / "app"))
import arithmetic_fixture


class FixtureTests(unittest.TestCase):
    def test_behavior(self):
        self.assertEqual(arithmetic_fixture.combine(4, 8), 12)
        self.assertEqual(arithmetic_fixture.combine(-4, 4), 0)

    def test_inputs_read_only(self):
        for path in (Path(__file__), Path(arithmetic_fixture.__file__)):
            with self.subTest(path=path), self.assertRaises(OSError):
                with path.open("ab") as handle:
                    handle.write(b"")

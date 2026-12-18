"""Independent operator unittest fixture for the fresh temp-range-01 acceptance project.

Maintained outside state/native_openclaw/ so local agents never see or modify it.
Tests only the declared public contract of temp_range.summarize_celsius(readings).
"""
import unittest
from temp_range import summarize_celsius


class TempRangeAcceptanceTests(unittest.TestCase):
    def test_valid_readings(self):
        self.assertEqual(
            summarize_celsius([20, 25, 30]),
            {"min": 20.0, "max": 30.0, "mean": 25.0},
        )
        self.assertEqual(
            summarize_celsius([-10.5, 0.0, 10.5]),
            {"min": -10.5, "max": 10.5, "mean": 0.0},
        )
        self.assertEqual(
            summarize_celsius([21.1, 21.2, 21.4]),
            {"min": 21.1, "max": 21.4, "mean": 21.23},
        )

    def test_bounds_and_invalid_inputs(self):
        self.assertEqual(
            summarize_celsius([-273.15, 1000.0]),
            {"min": -273.15, "max": 1000.0, "mean": 363.43},
        )
        for bad in ([], [True, 20], [-273.16], [1000.01], ["20"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                summarize_celsius(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)

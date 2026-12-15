"""Contracts for the small helpers promoted out of feature modules."""

import unittest

from data.number_utils import clamp, clamp01, clamp_float


class NumberUtilsTests(unittest.TestCase):
    def test_clamp_preserves_the_requested_bounds(self):
        self.assertEqual(clamp(-2, 0, 5), 0)
        self.assertEqual(clamp(7, 0, 5), 5)
        self.assertEqual(clamp(3, 0, 5), 3)

    def test_float_clamping_handles_persisted_values(self):
        self.assertEqual(clamp01(1.2), 1.0)
        self.assertEqual(clamp_float("0.25", 0.0, 1.0, 0.5), 0.25)
        self.assertEqual(clamp_float("not a number", 0.0, 1.0, 0.5), 0.5)


if __name__ == "__main__":
    unittest.main()

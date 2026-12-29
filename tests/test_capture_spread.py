"""Captured land changes color outward from the new owner's border."""

import unittest

import numpy as np

from ui.rendering.capture_spread import SlotPixels, capture_delays

A, B = 1, 2


def delays(columns, old, new, group, loop_map=False, entries=()):
    """Delays along a map strip. columns gives the province slot of each column."""
    slots = np.repeat(np.array(columns)[:, None], 3, axis=1)
    captured = SlotPixels(slots, len(group)).of(np.flatnonzero(group))
    result = capture_delays(slots, captured, np.array(old), np.array(new), np.array(group), loop_map, entries)
    return result[:, 1]


class CaptureDelayTests(unittest.TestCase):
    def test_neighboring_captures_spread_as_one_group(self):
        # Slot 0 belongs to A, which captures slots 1 and 2.
        row = delays([0] * 4 + [1] * 5 + [2] * 5, [A, B, B], [A, A, A], [0, 1, 1])
        captured = row[4:]
        # The first pixel changes as long after the first turn as the last pixel before the next one.
        self.assertGreater(captured[0], 0)
        self.assertAlmostEqual(captured[0], 1 - captured[-1])
        self.assertTrue((np.diff(captured) > 0).all())

    def test_a_capture_without_a_border_grows_from_its_middle(self):
        row = delays([0] * 4 + [1] * 9 + [0] * 4, [B, B], [B, A], [0, 1])
        captured = row[4:13]
        self.assertEqual(captured.argmin(), 4)
        np.testing.assert_allclose(captured, captured[::-1])

    def test_a_capture_without_a_border_starts_where_the_units_entered(self):
        columns, owners = [0] * 4 + [1] * 9 + [2] * 4, ([B, B, B], [B, A, B], [0, 1, 0])
        for origin, first in ((0, 0), (2, 8)):
            with self.subTest(origin=origin):
                captured = delays(columns, *owners, entries=[(1, origin)])[4:13]
                self.assertEqual(captured.argmin(), first)
                self.assertEqual(captured.argmax(), 8 - first)

    def test_a_capture_with_a_border_starts_at_the_border(self):
        columns, owners = [0] * 4 + [1] * 9 + [2] * 4, ([A, B, B], [A, A, B], [0, 1, 0])
        np.testing.assert_array_equal(delays(columns, *owners, entries=[(1, 2)]), delays(columns, *owners))

    def test_only_a_looping_map_spreads_across_its_edge(self):
        columns = [1] * 6 + [2] * 6 + [0] * 4
        owners = [A, B, B], [A, A, B], [0, 1, 0]
        self.assertEqual(delays(columns, *owners, loop_map=True)[:6].argmin(), 0)
        self.assertGreater(delays(columns, *owners)[:6].argmin(), 0)

    def test_only_captured_land_has_a_delay(self):
        row = delays([0] * 30 + [1] * 4, [A, B], [A, A], [0, 1])
        self.assertEqual(np.isnan(row).tolist(), [True] * 30 + [False] * 4)
        self.assertTrue(np.isnan(delays([0] * 4, [A], [A], [0])).all())


class SlotPixelsTests(unittest.TestCase):
    def test_each_slot_lists_all_its_pixels(self):
        slots = np.array([[0, 2, 2], [3, 0, 2]], dtype=np.uint16)
        # Slot 1 has no pixels.
        pixels = SlotPixels(slots, 4)
        for chosen in ([], [0], [1], [2, 3], [0, 1, 2, 3]):
            with self.subTest(slots=chosen):
                found = sorted(zip(*(part.tolist() for part in pixels.of(chosen))))
                self.assertEqual(found, [tuple(place) for place in np.argwhere(np.isin(slots, chosen)).tolist()])


if __name__ == "__main__":
    unittest.main()

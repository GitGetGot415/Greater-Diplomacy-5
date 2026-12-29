"""Captured land changes color outward from the new owner's border."""

import unittest

import numpy as np

from ui.rendering.capture_spread import MAX_SHIFT, SlotPixels, capture_delays, smooth_delays, smooth_timings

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


class SmoothBorderTests(unittest.TestCase):
    LINEAR = np.linspace(0, 1, 101)

    def times(self, turns, links=(), areas=None, last_turn=20):
        """The times when the border passes the parts of each capture, in turns from turn 0."""
        timings = smooth_timings(turns, areas or [100] * len(turns), links, last_turn)
        return [turn + smooth_delays(self.LINEAR, timing) for turn, timing in zip(turns, timings)]

    def test_no_captures_have_no_timings(self):
        self.assertEqual(smooth_timings([], [], [], 5), [])

    def test_a_capture_alone_starts_and_stops_slowly_around_its_turn(self):
        times, = self.times([5])
        steps = np.diff(times)
        self.assertLess(times[0], 5)
        self.assertGreater(times[-1], 6)
        self.assertAlmostEqual(times[50], 5.5)
        self.assertGreater(min(steps[0], steps[-1]), 2 * steps[50])

    def test_separate_captures_on_each_turn_keep_the_map_moving_evenly(self):
        moved = np.sort(np.concatenate(self.times(range(20))))
        # Look at the middle turns, because the first and last ones have captures on one side only.
        counts = np.histogram(moved, np.arange(50, 151) / 10)[0]
        self.assertGreater(counts.min(), 0.5 * counts.mean())

    def test_a_border_moves_through_linked_captures_without_a_stop(self):
        # The last two of these captures have a turn between them where the country waits.
        for turns in ((5, 6), (5, 6, 7), tuple(range(5, 14)), (5, 7), (5, 6, 8)):
            with self.subTest(turns=turns):
                parts = self.times(turns, [(number, number + 1) for number in range(len(turns) - 1)])
                for earlier, later in zip(parts, parts[1:]):
                    self.assertAlmostEqual(earlier[-1], later[0])
                steps = np.diff(np.concatenate([parts[0]] + [part[1:] for part in parts[1:]]))
                self.assertTrue((steps > 0).all())
                # The border is slow only at its start and its end.
                self.assertGreater(min(steps[0], steps[-1]), 2 * steps[10:-10].max())

    def test_a_border_keeps_its_speed_on_the_map_in_a_larger_capture(self):
        areas = [100, 400, 100]
        parts = self.times([5, 6, 7], [(0, 1), (1, 2)], areas)
        # The width of the land is the square root of its area.
        steps = [np.diff(part) / area ** 0.5 for part, area in zip(parts, areas)]
        for earlier, later in zip(steps, steps[1:]):
            self.assertAlmostEqual(earlier[-1] / later[0], 1, delta=0.1)
        # The wider land takes longer.
        self.assertGreater(np.ptp(parts[1]), max(np.ptp(parts[0]), np.ptp(parts[2])))

    def test_smooth_captures_stay_near_their_turn_and_in_the_recorded_time(self):
        random = np.random.default_rng(1)
        for _ in range(30):
            last_turn = int(random.integers(1, 9))
            turns = [turn for turn in range(last_turn) for _ in range(random.integers(0, 5))]
            areas = [int(area) for area in random.integers(1, 100000, len(turns))]
            links = [(first, second) for first, turn in enumerate(turns) for second, other in enumerate(turns)
                     if other == turn + 1 and random.random() < 0.4]
            parts = self.times(turns, links, areas, last_turn)
            for first, second in links:
                self.assertAlmostEqual(parts[first][-1], parts[second][0])
            for turn, times in zip(turns, parts):
                with self.subTest(turns=turns, links=links, areas=areas):
                    self.assertTrue((np.diff(times) > 0).all())
                    self.assertGreaterEqual(times[0], 0)
                    self.assertLessEqual(times[-1], last_turn)
                    self.assertLessEqual(abs(times[[0, -1]] - (turn, turn + 1)).max(), MAX_SHIFT + 1e-9)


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

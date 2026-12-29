"""Captured land changes color outward from the new owner's border."""

import unittest

import numpy as np

from ui.rendering.capture_spread import SINGLE_TURN, SlotPixels, capture_delays, smooth_delays, smooth_timings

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

    def times(self, links, areas):
        """The times when the border passes the parts of each group, in turns from the first turn."""
        timings = smooth_timings(links, areas)
        return [{group: turn + smooth_delays(self.LINEAR, timings[turn].get(group, SINGLE_TURN)) for group in groups}
                for turn, groups in enumerate(areas)]

    def test_a_capture_of_one_turn_starts_and_stops_slowly(self):
        (times,), = [turn.values() for turn in self.times([], [{1: 9}])]
        steps = np.diff(times)
        self.assertEqual((times[0], times[-1]), (0, 1))
        self.assertAlmostEqual(times[50], 0.5)
        self.assertGreater(steps[0], steps[50])
        self.assertGreater(steps[-1], steps[50])

    def test_a_border_moves_through_several_turns_without_a_stop(self):
        for count in (2, 3, 4, 9):
            with self.subTest(turns=count):
                turns = self.times([{(1, 1)}] * (count - 1), [{1: 9}] * count)
                times = np.concatenate([turns[0][1]] + [turn[1][1:] for turn in turns[1:]])
                steps = np.diff(times)
                self.assertAlmostEqual(times[0], 0)
                self.assertAlmostEqual(times[-1], count)
                self.assertTrue((steps > 0).all())
                # The border is slow only at its start and its end.
                joints = steps[99:-1:100]
                self.assertLess(joints.max(), 2 * steps.min())
                self.assertGreater(min(steps[0], steps[-1]), 2 * joints.max())
                self.assertLessEqual(abs(times[::100] - np.arange(count + 1)).max(), 0.5)

    def test_the_middle_of_three_turns_is_the_fastest(self):
        lengths = [np.ptp(turn[1]) for turn in self.times([{(1, 1)}] * 2, [{1: 9}] * 3)]
        self.assertLess(lengths[1], min(lengths[0], lengths[2]))

    def test_a_border_enters_a_large_group_at_its_own_speed(self):
        small, large = 100, 400
        first, second = self.times([{(1, 1)}], [{1: small}, {1: large}])
        # The width of the land is the square root of its area.
        speeds = small ** 0.5 / np.diff(first[1])[-1], large ** 0.5 / np.diff(second[1])[0]
        self.assertAlmostEqual(speeds[0] / speeds[1], 1, delta=0.1)

    def test_groups_that_split_and_join_stay_connected(self):
        # Group 1 continues into 1 and 2. Group 3 starts later, and joins group 2 on the last turn.
        areas = [{1: 9}, {1: 5, 2: 30, 3: 9}, {1: 9}]
        links = [{(1, 1), (1, 2)}, {(2, 1), (3, 1)}]
        turns = self.times(links, areas)
        for turn, pairs in enumerate(links):
            for earlier, later in pairs:
                self.assertAlmostEqual(turns[turn][earlier][-1], turns[turn + 1][later][0])
        for turn, groups in enumerate(turns):
            for group, times in groups.items():
                with self.subTest(turn=turn, group=group):
                    self.assertTrue((np.diff(times) > 0).all())
        # These start or stop alone, so they do so exactly on a turn.
        self.assertEqual((turns[1][3][0], turns[1][1][-1]), (1, 2))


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

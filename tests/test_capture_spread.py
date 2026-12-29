"""Captured land changes color outward from the new owner's border."""

import unittest

import numpy as np

from ui.rendering.capture_spread import MAX_SHIFT, SlotPixels, capture_delays, front_delays, turn_weights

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


class TurnWeightTests(unittest.TestCase):
    def test_the_first_and_last_turn_are_exact(self):
        for last_turn in (1, 2, 3, 20):
            with self.subTest(last_turn=last_turn):
                values = np.random.default_rng(last_turn).random(last_turn + 1)
                turns, weights = turn_weights(np.array([0.0, last_turn]), last_turn)
                self.assertTrue(((turns >= 0) & (turns <= last_turn)).all())
                np.testing.assert_allclose(weights @ values[turns], values[[0, -1]], atol=1e-9)

    def test_an_even_movement_stays_even(self):
        times = np.linspace(0, 12, 121)
        turns, weights = turn_weights(times, 12)
        np.testing.assert_allclose(weights @ turns, times, atol=0.02)


class SmoothFrontTests(unittest.TestCase):
    WIDTH = 10

    def times(self, owned, loop_map=False, shift=0, delays=None):
        """When the front of A passes each column that it takes, as {turn: times}.

        owned has the slots of A on each turn. The slots are in a row, and slot 0 is no province.
        shift moves the row around a looping map.
        """
        count = max(max(slots) for slots in owned) + 1
        slots = np.repeat(np.roll(np.repeat(np.arange(count + 1), self.WIDTH), shift)[:, None], 3, axis=1)
        has = [np.isin(np.arange(count + 1), list(slots_of_a)) for slots_of_a in owned]
        land = np.arange(count + 1) > 0
        result = {}
        for turn, (before, after) in enumerate(zip(has, has[1:])):
            if (after & ~before).any():
                xs, ys = np.nonzero((after & ~before)[slots])
                order = np.argsort((xs - shift) % len(slots), kind="stable")
                xs, ys = xs[order], ys[order]
                linear = np.linspace(0.01, 0.99, len(xs)) if delays is None else delays(len(xs))
                found = front_delays(slots, (xs, ys), linear, turn, len(owned) - 1, has.__getitem__, land, loop_map)
                result[turn] = turn + found[ys == 1]
        return result

    def test_a_front_starts_and_stops_slowly(self):
        times = self.times([{1}] * 6 + [{1, 2}] * 6)[5]
        steps = np.diff(times)
        self.assertTrue((steps > 0).all())
        self.assertGreater(min(steps[0], steps[-1]), 1.5 * steps[len(steps) // 2])
        self.assertGreaterEqual(times[0], 5 - MAX_SHIFT)
        self.assertLessEqual(times[-1], 6 + MAX_SHIFT)

    def test_a_front_does_not_stop_between_captures(self):
        # A takes one slot on each turn. In the second case, it waits for a turn in the middle.
        for owned in ([4, 4, 4, 5, 6, 7, 8, 9, 9, 9], [4, 4, 4, 5, 6, 6, 7, 8, 8, 8]):
            with self.subTest(owned=owned):
                times = np.concatenate(list(self.times([set(range(1, count)) for count in owned]).values()))
                steps = np.diff(times)
                self.assertTrue((steps > 0).all())
                # The speed changes a little from each pixel to the next one, also between two captures.
                middle = steps[self.WIDTH // 2:-self.WIDTH // 2]
                self.assertLess(np.maximum(middle[1:] / middle[:-1], middle[:-1] / middle[1:]).max(), 1.5)

    def test_captures_stay_in_the_recorded_time(self):
        for last_turn in (1, 2, 5):
            times = self.times([set(range(1, turn + 2)) for turn in range(last_turn + 1)])
            self.assertGreater(min(part.min() for part in times.values()), 0)
            self.assertLessEqual(max(part.max() for part in times.values()), last_turn)

    def test_land_that_is_lost_and_taken_again_has_two_captures(self):
        times = self.times([{1}, {1}, {1, 2}, {1}, {1, 2}, {1, 2}])
        self.assertEqual(list(times), [1, 3])
        for turn, part in times.items():
            self.assertLessEqual(abs(part - turn - 0.5).max(), MAX_SHIFT + 0.5)

    def test_a_capture_without_a_border_keeps_its_direction(self):
        # A has slot 1, and takes slot 4 far from it.
        owned = [{1}] * 5 + [{1, 4}] * 5
        for name, delays in (("from the left", lambda count: np.linspace(0.01, 0.99, count)),
                             ("from the right", lambda count: np.linspace(0.99, 0.01, count))):
            with self.subTest(name):
                times = self.times(owned, delays=delays)[4]
                self.assertTrue((np.diff(times) * (1 if name == "from the left" else -1) > 0).all())

    def test_a_front_crosses_the_edge_of_a_looping_map(self):
        owned = [{1, 2}] * 5 + [{1, 2, 3}] * 5
        expected = self.times(owned, loop_map=True)[4]
        # The captured slot is now on both sides of the map edge.
        np.testing.assert_allclose(self.times(owned, loop_map=True, shift=self.WIDTH // 2)[4], expected, atol=1e-5)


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

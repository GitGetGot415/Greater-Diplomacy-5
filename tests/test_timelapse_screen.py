"""Timelapse and History show recorded turns before a player exports or loads one."""

import itertools
import math
import os
import shutil
import tempfile
import unittest
from unittest import mock

import pygame

import data.constants as c
from tests import app_harness

COLORS = {"A": (200, 20, 20), "B": (20, 20, 200)}
LEFT, RIGHT = (1, 0, 0), (2, 0, 0)


def two_province_map(owners, line=None):
    """A timelapse of a map with a left and a right province. owners lists (left, right) per turn.

    line is the column of a black line between the provinces, as in the maps of the game.
    """
    from ui.rendering import timelapse

    id_map = pygame.Surface((64, 32))
    id_map.fill(LEFT)
    if line is None:
        id_map.fill(RIGHT, (32, 0, 32, 32))
    else:
        id_map.fill(RIGHT, (line + 1, 0, 63 - line, 32))
        id_map.fill((0, 0, 0), (line, 0, 1, 32))
    provinces = {
        LEFT: {"json_key": "left", "id": 1, "terrain": "Plains", "center": (16, 16), "neighbors": [2]},
        RIGHT: {"json_key": "right", "id": 2, "terrain": "Plains", "center": (48, 16), "neighbors": [1]},
    }
    turns = {str(turn): {"date_str": f"Date {turn}", "nation_data": {name: {"color": color} for name, color in COLORS.items()},
                         "provinces": {"left": {"owner": left}, "right": {"owner": right}}}
             for turn, (left, right) in enumerate(owners, 9)}
    return timelapse.TimelapseMap(turns, provinces, id_map, False)


def strip_map(owned, count=4):
    """A timelapse of provinces in a row. owned is the number that country A has on each turn. B has the others."""
    from ui.rendering import timelapse

    id_map = pygame.Surface((32 * count, 32))
    provinces = {}
    for number in range(count):
        color = (number + 1, 0, 0)
        id_map.fill(color, (32 * number, 0, 32, 32))
        neighbors = [near for near in (number - 1, number + 1) if 0 <= near < count]
        provinces[color] = {"json_key": str(number), "id": number, "terrain": "Plains",
                            "center": (32 * number + 16, 16), "neighbors": neighbors}
    nations = {name: {"color": color} for name, color in COLORS.items()}
    return timelapse.TimelapseMap(
        {str(turn): {"date_str": "", "nation_data": nations,
                     "provinces": {str(number): {"owner": "A" if number < first else "B"} for number in range(count)}}
         for turn, first in enumerate(owned)}, provinces, id_map, False)


def button_named(screen, text):
    return next(element for element in screen.elements if getattr(element, "text", None) == text)


class TimelapseTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controller, cls.surface = app_harness.boot()

    def setUp(self):
        gaps = mock.patch.object(c, "SHOW_PROVINCE_GAPS", True)
        gaps.start()
        self.addCleanup(gaps.stop)

    def viewer(self, turns=3, **options):
        from screens.game.timelapse_screen import TimelapseScreen
        return TimelapseScreen(two_province_map([("A", "B")] * turns), "Save", **options)

    def history(self, on_load=None):
        from screens.game.timelapse_screen import HistoryScreen
        return HistoryScreen(two_province_map([("A", "B"), ("A", "A"), ("B", "A")]), "Save", on_load or mock.Mock())


class TimelapseMapTests(TimelapseTestCase):
    # The map is 64 by 32 pixels, so one map pixel is 10 picture pixels wide.
    SIZE = (640, 360)
    LEFT_POINT, RIGHT_POINT = (160, 170), (480, 170)

    def test_each_frame_shows_the_owners_of_its_own_turn(self):
        turn_map = two_province_map([("A", "A"), ("A", "B")])
        frames = [turn_map.frame(index, self.SIZE, show_names=False) for index in (0, 1, 0)]

        self.assertEqual(frames[0].get_at(self.RIGHT_POINT), frames[0].get_at(self.LEFT_POINT))
        self.assertNotEqual(frames[1].get_at(self.RIGHT_POINT), frames[1].get_at(self.LEFT_POINT))
        self.assertEqual(frames[2].get_at(self.RIGHT_POINT), frames[0].get_at(self.RIGHT_POINT))

    def test_a_capture_spreads_from_the_border_of_the_new_owner(self):
        turn_map = two_province_map([("A", "B"), ("A", "A")])
        near, far = (400, 170), (600, 170)
        start, middle, end = (turn_map.frame(position, self.SIZE, show_names=False) for position in (0, 0.5, 1))
        self.assertEqual(middle.get_at(near), end.get_at(near))
        self.assertEqual(middle.get_at(far), start.get_at(far))
        self.assertNotEqual(start.get_at(far), end.get_at(far))

    def test_a_capture_from_foreign_land_spreads_from_the_side_of_the_units(self):
        near, far = (340, 170), (600, 170)
        # A has no land. Its units attack B from the land of C. An ally of A can also take the land for A.
        for unit_owner, origin, from_the_side in (("A", 1, True), ("C", 1, True), ("B", 1, False), ("A", None, False)):
            with self.subTest(unit_owner=unit_owner, origin=origin):
                turn_map = two_province_map([("C", "B"), ("C", "A")])
                units = [{"owner": unit_owner, "_previous_province_id": origin}]
                turn_map.turns[1][1]["provinces"]["right"]["units"] = units
                start, early = (turn_map.frame(position, self.SIZE, show_names=False) for position in (0, 0.3))
                changed = [early.get_at(place) != start.get_at(place) for place in (near, far)]
                self.assertEqual(changed, [from_the_side, False])

    def test_the_spread_starts_and_ends_on_the_recorded_turns(self):
        turn_map = two_province_map([("A", "B"), ("A", "A")])
        view = pygame.Rect((0, 0), (self.SIZE[0], 340))

        def pixels(position):
            return pygame.surfarray.array3d(turn_map.frame(position, self.SIZE, show_names=False).subsurface(view)).astype(int)

        for turn, close in ((0, 1e-6), (1, 1 - 1e-6)):
            with self.subTest(turn=turn):
                self.assertLessEqual(abs(pixels(turn) - pixels(close)).max(), 1)

    def border(self, turn_map, position, smooth=True):
        """The share of a strip_map that A has in the picture."""
        picture = turn_map.frame(position, self.SIZE, show_names=False, smooth=smooth)
        return sum(color.r > color.b for color in (picture.get_at((x, 170)) for x in range(self.SIZE[0]))) / self.SIZE[0]

    def test_a_smooth_border_moves_on_while_its_country_waits_for_one_turn(self):
        turn_map = strip_map((1, 2, 2, 3))
        self.assertLess(self.border(turn_map, 1.2), self.border(turn_map, 1.8))
        self.assertEqual(self.border(turn_map, 1.2, smooth=False), self.border(turn_map, 1.8, smooth=False))

    def test_smooth_borders_and_names_are_exact_on_the_first_and_last_turn(self):
        turn_map = strip_map((1, 2, 3, 4))
        for turn in (0, 3):
            with self.subTest(turn=turn):
                smooth, recorded = (turn_map.frame(turn, self.SIZE, smooth=smooth) for smooth in (True, False))
                self.assertEqual(pygame.image.tobytes(smooth, "RGB"), pygame.image.tobytes(recorded, "RGB"))

    def test_the_name_of_one_province_does_not_flash_with_smooth_borders(self):
        turn_map = strip_map((1,) * 6)
        counts = set()
        for step in range(101):
            turn_map.frame(step / 20, (64, 36), smooth=True)
            counts.update(blob["count"] for blob in turn_map.names.country_text_blobs if blob["owner"] == "A")
        # The label code hides a name with less than one province.
        self.assertEqual(counts, {1})

    def test_a_smooth_name_has_no_sudden_change_at_a_turn(self):
        def speed_changes(smooth):
            turn_map = strip_map((1, 1, 2, 2, 3, 3, 4, 4))
            places = []
            for step in range(71):
                turn_map.frame(step / 10, self.SIZE, smooth=smooth)
                places.append(next(blob["cx"] for blob in turn_map.names.country_text_blobs if blob["owner"] == "A"))
            return max(abs(after - 2 * now + before) for before, now, after in zip(places, places[1:], places[2:]))

        self.assertLess(speed_changes(True), speed_changes(False) / 4)

    def test_a_smooth_border_moves_through_the_turns_without_a_jump(self):
        turn_map = strip_map((1, 2, 3, 4))

        def border(position, shown_by=turn_map):
            return self.border(shown_by, position)

        places = [border(turn / 4) for turn in range(13)]
        self.assertEqual(places, sorted(places))
        self.assertEqual((places[0], places[-1]), (0.25, 1))
        # The border has no jump at a turn, and an earlier picture does not change a later one.
        for turn in (1, 2, 3):
            with self.subTest(turn=turn):
                self.assertAlmostEqual(border(turn - 1e-6), border(turn), delta=0.01)
                self.assertEqual(border(turn - 0.5, strip_map((1, 2, 3, 4))), border(turn - 0.5))
        # The same map still shows the exact turns without smooth borders.
        self.assertEqual([self.border(turn_map, turn, smooth=False) for turn in range(4)], [0.25, 0.5, 0.75, 1])

    def test_a_moving_border_looks_like_a_normal_border(self):
        turn_map = two_province_map([("A", "B"), ("A", "A")], line=31)
        # The line between the two provinces stays, so look only at the captured province.
        view = pygame.Rect(330, 0, 310, 340)
        # A captures 32 columns of land. Go back too, because the slider can.
        for columns in (1, 2, 16, 30, 31, 5):
            with self.subTest(columns=columns):
                moving = turn_map.frame(columns / 32, self.SIZE, show_names=False).subsurface(view)
                normal = two_province_map([("A", "B")], line=31 + columns).frame(0, self.SIZE, show_names=False).subsurface(view)
                self.assertEqual(pygame.image.tobytes(moving, "RGB"), pygame.image.tobytes(normal, "RGB"))

    def test_hidden_province_gaps_leave_no_black_lines(self):
        def black_pixels(turn_map, position):
            picture = pygame.surfarray.array3d(turn_map.frame(position, self.SIZE, show_names=False).subsurface((0, 0, 640, 340)))
            return int((picture.max(axis=2) == 0).sum())

        owners = [("A", "B"), ("A", "A")]
        for position in (0, 0.5, 1):
            with self.subTest(position=position):
                self.assertGreater(black_pixels(two_province_map(owners, line=31), position), 0)
                with mock.patch.object(c, "SHOW_PROVINCE_GAPS", False):
                    self.assertEqual(black_pixels(two_province_map(owners, line=31), position), 0)

    def test_a_new_country_color_fades_during_the_turn(self):
        turn_map = two_province_map([("A", "B")] * 2)
        turn_map.turns[1][1]["nation_data"]["A"] = {"color": (20, 200, 20)}
        reds = [turn_map.frame(position, self.SIZE, show_names=False).get_at(self.LEFT_POINT).r for position in (0, 0.5, 1)]
        self.assertGreater(reds[0], reds[1])
        self.assertGreater(reds[1], reds[2])

    def test_an_area_shows_the_same_place_at_every_size(self):
        turn_map = two_province_map([("A", "B")])
        for area, owner in (((4, 8, 16), self.LEFT_POINT), ((44, 8, 16), self.RIGHT_POINT)):
            expected = turn_map.frame(0, self.SIZE, show_names=False).get_at(owner)
            for size in (self.SIZE, (1280, 720)):
                with self.subTest(area=area, size=size):
                    frame = turn_map.frame(0, size, area, show_names=False)
                    self.assertEqual(frame.get_size(), size)
                    self.assertEqual(frame.get_at((size[0] // 2, size[1] // 2)), expected)

    def test_names_move_with_their_country_and_fade_when_it_is_gone(self):
        turn_map = two_province_map([("A", "B"), ("A", "A")])
        turn_map.frame(0.5, self.SIZE)
        names = {blob["owner"]: blob for blob in turn_map.names.country_text_blobs}
        # A moves from the middle of the left province to the middle of the map.
        self.assertEqual(names["A"]["cx"], 24)
        self.assertEqual(names["A"]["opacity"], 255)
        self.assertEqual(names["B"]["opacity"], 128)

    def transfer_map(self, owners, wars=((), ()), units=(), left_units=()):
        """A two-province map with a new owner of the right province. wars has the pairs at war on each turn."""
        turn_map = two_province_map(owners)
        for (_turn, snapshot), pairs in zip(turn_map.turns, wars):
            for first, second in pairs:
                snapshot["nation_data"].setdefault(first, {})["at_war_with"] = [second]
        provinces = turn_map.turns[1][1]["provinces"]
        provinces["right"]["units"], provinces["left"]["units"] = list(units), list(left_units)
        return turn_map

    def test_only_land_that_units_captured_is_not_an_event_transfer(self):
        war = ("A", "B"),
        attacker = {"owner": "A", "_previous_province_id": 1}
        cases = {
            "capture": ([("A", "B"), ("A", "A")], (war, ()), [attacker], [], False),
            "capture from an enemy that lives": ([("B", "B"), ("B", "A")], (war, war), [attacker], [], False),
            "capture by an ally": ([("B", "B"), ("B", "A")], (war, war), [{"owner": "C", "_previous_province_id": 1}], [], False),
            "capture on the way": ([("B", "B"), ("B", "A")], (war, war), [], [{"owner": "A", "_previous_province_id": 2}], False),
            "land without an owner": ([("A", "Unclaimed"), ("A", "A")], ((), ()), [attacker], [], False),
            "peace deal": ([("B", "B"), ("B", "A")], (war, ()), [attacker], [], True),
            "trade": ([("B", "B"), ("B", "A")], ((), ()), [], [], True),
            "trade with old units there": ([("B", "B"), ("B", "A")], ((), ()), [attacker], [], True),
            "annexation": ([("A", "B"), ("A", "A")], ((), ()), [attacker], [], True),
            "rebellion": ([("B", "B"), ("B", "A")], ((), war), [{"owner": "A"}], [], True),
            "only units of the loser": ([("B", "B"), ("B", "A")], (war, war), [{"owner": "B", "_previous_province_id": 1}], [], True),
        }
        for name, (owners, wars, units, left_units, event) in cases.items():
            with self.subTest(name):
                turn_map = self.transfer_map(owners, wars, units, left_units)
                found = turn_map._event_transfers(0, turn_map._owners(0), turn_map._owners(1))
                self.assertEqual(found, {RIGHT} if event else set())

    def test_event_transfers_change_at_once_on_their_turn(self):
        view = pygame.Rect((0, 0), (self.SIZE[0], 340))

        def picture(turn_map, position, smooth, instant):
            frame = turn_map.frame(position, self.SIZE, show_names=False, smooth=smooth, instant_events=instant)
            # A failed check then prints a number, not a full picture.
            return hash(pygame.image.tobytes(frame.subsurface(view), "RGB"))

        war = ("A", "B"),
        attacker = {"owner": "A", "_previous_province_id": 1}
        trade = self.transfer_map([("A", "B"), ("A", "A")])
        capture = self.transfer_map([("A", "B"), ("A", "A")], (war, ()), [attacker])
        for smooth in (False, True):
            with self.subTest(smooth=smooth):
                start, end = (picture(trade, turn, smooth, True) for turn in (0, 1))
                self.assertNotEqual(start, end)
                for position in (0.1, 0.5, 0.99):
                    self.assertEqual(picture(trade, position, smooth, True), start)
                # Without the option, the land changes step by step. A capture always does.
                self.assertNotIn(picture(trade, 0.1, smooth, False), (start, end))
                self.assertNotIn(picture(capture, 0.1, smooth, True), (start, end))
                self.assertEqual(picture(capture, 0.1, smooth, True), picture(capture, 0.1, smooth, False))

    def test_names_change_at_once_with_an_event_transfer(self):
        def names(turn_map, position, smooth, instant=True):
            turn_map.frame(position, self.SIZE, smooth=smooth, instant_events=instant)
            return {blob["owner"]: (round(blob["cx"], 3), blob["opacity"]) for blob in turn_map.names.country_text_blobs
                    if blob["opacity"]}

        war = ("A", "B"),
        attacker = {"owner": "A", "_previous_province_id": 1}
        for smooth in (False, True):
            with self.subTest(smooth=smooth):
                # A gets the land of B, so the name of A moves and the name of B goes away.
                trade = self.transfer_map([("A", "B"), ("A", "A")])
                start, end = names(trade, 0, smooth), names(trade, 1, smooth)
                self.assertEqual([set(start), set(end)], [{"A", "B"}, {"A"}])
                self.assertNotEqual(start["A"], end["A"])
                for position in (0.1, 0.5, 0.999):
                    self.assertEqual(names(trade, position, smooth), start)
                    self.assertNotEqual(names(trade, position, smooth, instant=False), start)
                # A releases B, which has no name before.
                release = self.transfer_map([("A", "A"), ("A", "B")])
                self.assertEqual(set(names(release, 0.999, smooth)), {"A"})
                self.assertEqual({opacity for _x, opacity in names(release, 1, smooth).values()}, {255})
                # The name still moves with captured land.
                capture = self.transfer_map([("A", "B"), ("A", "A")], (war, ()), [attacker])
                self.assertEqual(names(capture, 0.5, smooth), names(capture, 0.5, smooth, instant=False))
                self.assertNotEqual(names(capture, 0.5, smooth), names(capture, 0, smooth))

    def test_a_name_moves_on_smoothly_around_an_event_transfer(self):
        # A captures land on turns 1 and 5, and gets land in a trade on turn 3.
        turn_map = strip_map((1, 2, 2, 3, 3, 4, 4))
        for turn in (1, 5):
            snapshot = turn_map.turns[turn][1]
            snapshot["nation_data"] = {**snapshot["nation_data"], "A": {"color": COLORS["A"], "at_war_with": ["B"]}}
            number = {1: 1, 5: 3}[turn]
            snapshot["provinces"][str(number)]["units"] = [{"owner": "A", "_previous_province_id": number - 1}]
        # B is gone on turn 5, so it must be an enemy before.
        turn_map.turns[4][1]["nation_data"] = turn_map.turns[5][1]["nation_data"]
        places = []
        for step in range(601):
            turn_map.frame(step / 100, (64, 36), smooth=True, instant_events=True)
            places.append(next(blob["cx"] for blob in turn_map.names.country_text_blobs if blob["owner"] == "A"))
        steps = [abs(after - before) for before, after in zip(places, places[1:])]
        jump = steps.index(max(steps))
        self.assertEqual(jump, 299)
        self.assertGreater(steps.pop(jump), 10 * max(steps))

    def test_frontline_numbers_show_from_the_start_to_the_end_of_a_war(self):
        # The war starts on turn 1 and ends on turn 3.
        turn_map = two_province_map([("A", "B")] * 5)
        for turn, soldiers in ((1, 50), (2, 100)):
            snapshot = turn_map.turns[turn][1]
            snapshot["nation_data"]["A"]["at_war_with"] = ["B"]
            snapshot["provinces"]["left"]["units"] = [{"owner": "A", "type": "Infantry", "health": soldiers, "max_health": 100}]

        def picture(position, **options):
            frame = turn_map.frame(position, self.SIZE, show_names=False, **options)
            return hash(pygame.image.tobytes(frame.subsurface((0, 0, 640, 340)), "RGB"))

        with mock.patch("data.queries.get_unit_library", return_value={"Infantry": {"cost_manpower": 1000}}):
            for smooth in (False, True):
                for position in (0, 0.5, 0.99, 1, 1.5, 2, 2.99, 3, 3.5, 4):
                    with self.subTest(smooth=smooth, position=position):
                        numbers = picture(position, smooth=smooth, short_turns=0, show_fronts=True)
                        self.assertEqual(numbers != picture(position, smooth=smooth), 1 <= position < 3)
                        flags = picture(position, smooth=smooth, short_turns=0, show_fronts=True, front_flags=True)
                        self.assertEqual(flags != numbers, 1 <= position < 3)

    def test_the_factions_view_uses_the_colors_and_names_of_the_factions(self):
        from ui.rendering import country_names, refresh_map

        turn_map = two_province_map([("A", "B")] * 3)
        # B joins the faction of A on the second turn, and A leaves it on the third.
        members = [{"A": True}, {"A": True, "B": False}, {"B": True}]
        for (_turn, snapshot), leads in zip(turn_map.turns, members):
            snapshot["nation_data"] = {name: {**nation, "name": name, **({"faction": "Pact", "is_faction_leader": leads[name]} if name in leads else {})}
                                       for name, nation in snapshot["nation_data"].items()}
        neutral = refresh_map.faction_view_colors({"A": {}}, COLORS)("A")
        expected = [(COLORS["A"], neutral), (COLORS["A"], COLORS["A"]), (neutral, COLORS["B"])]
        for turn, colors in enumerate(expected):
            with self.subTest(turn=turn):
                self.assertEqual([turn_map._colors(turn, True)[name] for name in "AB"], list(colors))
                picture = turn_map.frame(turn, self.SIZE, show_names=False, factions=True)
                self.assertEqual(picture.get_at(self.LEFT_POINT) == picture.get_at(self.RIGHT_POINT), colors[0] == colors[1])
        # The view changes back at once, also between turns.
        for position in (0, 0.5, 1):
            political, factions, again = (turn_map.frame(position, self.SIZE, show_names=False, factions=shown) for shown in (False, True, False))
            pixels = [pygame.image.tobytes(picture, "RGB") for picture in (political, factions, again)]
            self.assertEqual(pixels[0], pixels[2])
            self.assertNotEqual(pixels[0], pixels[1])
        with mock.patch.object(country_names, "draw_country_names") as draw:
            layers = []
            draw.side_effect = lambda names, *_args, **_options: layers.append(names.base_layer)
            for shown in (True, False):
                turn_map.frame(0, self.SIZE, factions=shown)
        self.assertEqual(layers, ["FACTIONS", "POLITICAL"])

    @staticmethod
    def declare_war(turn_map, *turns):
        """A is at war with B on these turns only."""
        for turn in turns:
            nations = turn_map.turns[turn][1]["nation_data"]
            turn_map.turns[turn][1]["nation_data"] = {**nations, "A": {**nations["A"], "at_war_with": ["B"]}}
        turn_map.wars = turn_map._find_wars()

    def glow(self, turn_map, position, **options):
        """Return the map points that glow at a time."""
        from ui.rendering import frontline_glow

        with mock.patch.object(frontline_glow, "draw") as draw:
            turn_map.frame(position, self.SIZE, show_names=False, front_glow=True, **options)
        return sorted(map(tuple, draw.call_args.args[2].tolist()))

    def test_the_frontline_numbers_use_the_soldiers_for_each_manpower(self):
        turn_map = two_province_map([("A", "B")] * 2)
        self.declare_war(turn_map, 0, 1)
        for _turn, snapshot in turn_map.turns:
            snapshot["provinces"]["left"]["units"] = [{"owner": "A", "type": "Infantry", "health": 100, "max_health": 100}]
        with mock.patch("data.queries.get_unit_library", return_value={"Infantry": {"cost_manpower": 1000}}), \
                mock.patch("ui.rendering.front_numbers.FrontNumbers.draw") as draw:
            for soldiers in (2, 0.5, 100):
                turn_map.frame(0, self.SIZE, show_fronts=True, short_turns=0, soldiers_per_manpower=soldiers)
                shown = [label.soldiers for front in draw.call_args.args[2] for label in front.labels]
                self.assertEqual(shown, [1000 * soldiers])

    def test_the_glow_is_on_the_border_from_the_start_to_the_end_of_a_war(self):
        turn_map = two_province_map([("A", "B")] * 5)
        self.declare_war(turn_map, 1, 2)
        border = [(32, y + 0.5) for y in range(32)]
        for smooth in (False, True):
            for position in (0, 0.5, 0.99, 1, 1.5, 2, 2.99, 3, 3.5, 4):
                with self.subTest(smooth=smooth, position=position):
                    self.assertEqual(self.glow(turn_map, position, smooth=smooth), border if 1 <= position < 3 else [])
                    plain, lit = (turn_map.frame(position, self.SIZE, show_names=False, smooth=smooth, front_glow=glow)
                                  for glow in (False, True))
                    self.assertEqual(plain.get_at((320, 170)) != lit.get_at((320, 170)), 1 <= position < 3)
                    self.assertEqual(plain.get_at(self.LEFT_POINT), lit.get_at(self.LEFT_POINT))

    def test_the_glow_moves_with_the_border(self):
        for smooth in (False, True):
            with self.subTest(smooth=smooth):
                turn_map = strip_map([1, 2, 3])
                self.declare_war(turn_map, 0, 1, 2)
                places = []
                for step in range(9):
                    points = self.glow(turn_map, step / 4, smooth=smooth)
                    # The border goes from the top to the bottom of the map at all times.
                    self.assertEqual({math.floor(y) for _x, y in points}, set(range(32)))
                    places.append(sum(x for x, _y in points) / len(points))
                self.assertEqual(places, sorted(set(places)))
                self.assertEqual((places[0], places[-1]), (32, 96))

    def test_the_numbers_and_the_glow_of_a_war_start_and_stop_with_its_moving_border(self):
        # The war is recorded on turns 4 and 5. A takes one province before each of its turns, and one before the peace.
        owned = [1, 1, 1, 1, 2, 3, 4, 4, 4, 4]
        for smooth in (False, True):
            with self.subTest(smooth=smooth):
                turn_map = strip_map(owned, 6)
                self.declare_war(turn_map, 4, 5)
                for _turn, snapshot in turn_map.turns:
                    snapshot["provinces"]["0"]["units"] = snapshot["provinces"]["1"]["units"] = [
                        {"owner": "A", "type": "Infantry", "health": 100, "max_health": 100}]
                shown = []
                with mock.patch("data.queries.get_unit_library", return_value={"Infantry": {"cost_manpower": 1000}}), \
                        mock.patch("ui.rendering.front_numbers.FrontNumbers.draw") as draw:
                    for step in range(10 * (len(owned) - 1) + 1):
                        position = step / 10
                        glow = bool(self.glow(turn_map, position, smooth=smooth, short_turns=0, show_fronts=True))
                        self.assertEqual(bool(draw.call_args.args[2]), glow, position)
                        picture = turn_map.frame(position, (192, 34), show_names=False, smooth=smooth)
                        row = [tuple(picture.get_at((x, 16)))[:3] for x in range(192)]
                        border = sum(red > blue for red, _green, blue in row)
                        if glow:
                            shown.append(position)
                        else:
                            # Without the glow, the border does not move: it is at its first or last place.
                            self.assertLess(min(abs(border - 32), abs(border - 128)), 6, position)
                self.assertLess(shown[0], 4)
                self.assertGreaterEqual(shown[-1], 5.9)
                self.assertEqual(shown, [step / 10 for step in range(round(shown[0] * 10), round(shown[-1] * 10) + 1)])

    def test_the_glow_after_a_jump_can_need_a_country_that_is_gone(self):
        # C has land and a war with A only on the first turn. The jump did not show that turn.
        turn_map = strip_map([1, 1, 1], 3)
        first = turn_map.turns[0][1]
        first["provinces"]["2"]["owner"] = "C"
        first["nation_data"] = {**first["nation_data"], "A": {"color": COLORS["A"], "at_war_with": ["B", "C"]}, "C": {"color": (0, 99, 0)}}
        turn_map.wars = turn_map._find_wars()
        turn_map.prepares_ahead = False
        self.assertEqual({x for x, _y in self.glow(turn_map, 1.25, front_fade=1)}, {32})

    def test_the_glow_fades_with_the_frontline_fade(self):
        from ui.rendering import frontline_glow

        turn_map = two_province_map([("A", "B")] * 6)
        self.declare_war(turn_map, 1, 2)
        for position, opacity in ((0.9, None), (1.25, 0.5), (1.5, 1), (2.9, 1), (3.25, 0.5), (3.5, None)):
            with self.subTest(position=position), mock.patch.object(frontline_glow, "draw") as draw:
                turn_map.frame(position, self.SIZE, front_glow=True, front_fade=0.5)
                self.assertEqual({round(float(value), 3) for value in draw.call_args.args[3]}, {opacity} - {None})
        pictures = [turn_map.frame(position, self.SIZE, show_names=False, front_glow=True, front_fade=0.5).get_at((320, 170))
                    for position in (0.9, 1.25, 1.5)]
        self.assertTrue(pictures[0].r < pictures[1].r < pictures[2].r)

    def test_the_glow_crosses_the_map_edge_only_on_a_looping_map(self):
        for loop_map in (False, True):
            with self.subTest(loop_map=loop_map):
                turn_map = strip_map([1, 2])
                turn_map.world.loop_map = loop_map
                self.declare_war(turn_map, 0, 1)
                for position in (0, 0.5, 1):
                    self.assertEqual(any(x == 128 for x, _y in self.glow(turn_map, position)), loop_map)

    def test_a_name_near_vertical_keeps_its_reading_direction(self):
        from ui.rendering.country_names import MAX_NAME_LEAN, readable_angle

        limit = 90 + MAX_NAME_LEAN
        for previous, angle, expected in ((-89, 82, -98), (89, -82, 98), (10, 40, 40), (-60, 60 - 1, 59),
                                          # A name past vertical returns, or turns around at the limit.
                                          (-98, -80, -80), (-limit, 90 - MAX_NAME_LEAN - 1, 89 - MAX_NAME_LEAN)):
            with self.subTest(previous=previous, angle=angle):
                self.assertEqual(readable_angle(angle, previous), expected)

    def test_a_name_turns_with_its_country_and_does_not_fade(self):
        from ui.rendering import country_names

        def landmasses(turn_map, _owner):
            # The country leans over vertical on the second turn, and turns far on the third.
            angle = {"A": -89, "B": 82, "Unclaimed": 20}[turn_map.world.map_data[RIGHT]["owner"]]
            return [{"owner": "A", "cx": 32, "cy": 16, "length": 40, "thickness": 20, "spread": 9, "count": 5, "angle": angle}]

        with mock.patch.object(country_names, "landmass_blobs", landmasses):
            turn_map = two_province_map([("A", "A"), ("A", "B"), ("A", "Unclaimed")])
            # Jump to the last turns first. The angle must not depend on what was shown before.
            for position, expected in ((1.5, (20 - 98) / 2), (2, 20), (1, -98), (0.5, -93.5), (0, -89)):
                with self.subTest(position=position):
                    turn_map.frame(position, self.SIZE)
                    names = turn_map.names.country_text_blobs
                    self.assertEqual([(name["angle"], name["opacity"]) for name in names], [(expected, 255)])

    def test_the_days_between_two_turns_take_the_same_time(self):
        turn_map = two_province_map([("A", "B")] * 3)
        for (_turn, snapshot), date in zip(turn_map.turns, ("28 December, 5 AD", "3 January, 6 AD", "Unknown")):
            snapshot["date_str"] = date
        # Months have 30 days, so these turns are five days apart.
        times = [turn_map._date_and_time(0, share / 10) for share in range(10)]
        self.assertEqual(times, [(date, time) for date in ("28 December, 5 AD", "29 December, 5 AD", "30 December, 5 AD",
                                                           "1 January, 6 AD", "2 January, 6 AD") for time in ("00:00", "12:00")])
        # The time is exact to the minute.
        self.assertEqual(turn_map._date_and_time(0, (1 + (18 * 60 + 53.5) / (24 * 60)) / 5), ("29 December, 5 AD", "18:53"))
        # A date that the game cannot read stays as recorded and has no time.
        self.assertEqual(turn_map._date_and_time(1, 0.5), ("3 January, 6 AD", ""))
        self.assertEqual(turn_map._date_and_time(2, 0), ("Unknown", ""))

    def test_the_caption_shows_only_the_selected_parts(self):
        turn_map = two_province_map([("A", "B")] * 2)
        for (_turn, snapshot), date in zip(turn_map.turns, ("3 April, 1939 AD", "4 April, 1939 AD")):
            snapshot["date_str"] = date
        pictures = set()
        for parts in itertools.product((False, True), repeat=3):
            options = dict(zip(("show_turn", "show_date", "show_time"), parts))
            picture = turn_map.frame(0.5, self.SIZE, **options)
            caption = pygame.surfarray.array3d(picture.subsurface((0, 344, 640, 16)))
            with self.subTest(**options):
                self.assertEqual(bool((caption != caption[0, 0]).any()), any(parts))
            pictures.add(caption.tobytes())
        self.assertEqual(len(pictures), 8)

    def test_turns_are_in_number_order(self):
        turn_map = two_province_map([("A", "B")] * 3)
        self.assertEqual([turn_map.turn_number(index) for index in range(len(turn_map))], [9, 10, 11])

    def test_the_video_sizes_suit_the_video_encoder(self):
        from ui.rendering import timelapse
        for size in timelapse.VIDEO_SIZES.values():
            self.assertEqual([length % 2 for length in size], [0, 0])

    def test_a_saved_timelapse_uses_the_saved_provinces(self):
        from data.map import history_io, load_map
        from ui.rendering import timelapse

        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        id_map = pygame.Surface((4, 4))
        id_map.fill(LEFT)
        pygame.image.save(id_map, os.path.join(directory, "id_map.png"))
        history_io.write(directory, {"5": {"date_str": "Date", "nation_data": {"A": {"color": COLORS["A"]}},
                                           "provinces": {str(LEFT): {"owner": "A", "units": []}}}})
        provinces = {str(LEFT): {"id": 1, "terrain": "Plains", "center": [2, 2], "neighbors": []}}
        with mock.patch.object(load_map, "_read_save_metadata", return_value={"loop_map": True}), \
                mock.patch.object(load_map, "_read_saved_provinces", return_value=provinces):
            turn_map = timelapse.saved_timelapse(directory)
        turn_map.frame(0, (64, 32))
        self.assertEqual(turn_map.turn_number(0), 5)
        self.assertEqual(turn_map.world.map_data[LEFT]["owner"], "A")
        self.assertTrue(turn_map.world.loop_map)


class TimelapseScreenTests(TimelapseTestCase):
    def test_history_starts_on_the_latest_turn_and_loads_the_shown_turn(self):
        loaded = mock.Mock()
        screen = self.history(loaded)
        self.assertEqual(screen.index, screen.last_index)
        button_named(screen, "<").callback()
        button_named(screen, "Load This Turn").callback()
        loaded.assert_called_once_with(10)
        self.assertTrue(screen.done)

    def test_a_long_title_gets_more_lines_before_smaller_text(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        full_size = screen.title_font.get_height()
        self.assertEqual(screen.title_lines, ["Save"])
        heights = []
        for words in range(1, 60):
            screen.name = " ".join(["Campaign"] * words)
            font, lines = screen.fit_title()
            with self.subTest(words=words):
                self.assertLessEqual(len(lines) * font.get_height(), timelapse_screen.TITLE_HEIGHT)
                self.assertTrue(all(font.size(line)[0] <= screen.title_max_width for line in lines))
                if len(lines) == 1:
                    self.assertEqual(font.get_height(), full_size)
                if not lines[-1].endswith(c.ELLIPSIS):
                    self.assertEqual(" ".join(lines), screen.name)
            heights.append(font.get_height())
        # A longer title never has larger text.
        self.assertEqual(heights, sorted(heights, reverse=True))
        # The running game has no name.
        screen.name = ""
        self.assertEqual(screen.get_title(), screen.menu_name)

    def test_history_has_no_playback_and_only_the_map_options(self):
        screen = self.history()
        labels = [getattr(element, "text", "") for element in screen.elements]
        self.assertEqual([label.split(":")[0] for label in labels if label.endswith((": ON", ": OFF"))], ["Factions", "Names"])
        self.assertNotIn("Play", labels)
        for label, option in (("Names", "show_names"), ("Factions", "show_factions")):
            before = getattr(screen, option)
            next(element for element in screen.elements if element.text.startswith(label)).callback()
            self.assertNotEqual(getattr(screen, option), before)
        self.assertEqual(screen.picture_options()[1:], (screen.show_names, screen.show_factions))

    def test_history_shows_only_exact_recorded_turns(self):
        screen = self.history()
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            self.drag_slider(screen, 0.6)
            screen.draw(self.surface)
        self.assertEqual((screen.position, screen.slider.value), (1, 1))
        self.assertEqual(frame.call_args.args[0], 1)
        exact = screen.turn_map.frame(1, screen.preview.get_size(), screen.turn_map.shown_area(), screen.show_names)
        self.assertEqual(hash(pygame.image.tobytes(screen.preview, "RGB")), hash(pygame.image.tobytes(exact, "RGB")))

    def test_play_shows_every_time_at_the_typed_speed_and_stops_at_the_end(self):
        screen = self.viewer(turns=4)
        screen.seconds_field.set_text("0.5")
        with mock.patch.object(pygame.time, "get_ticks") as ticks:
            ticks.return_value = 1000
            screen.toggle_play()
            shown = []
            for ticks.return_value in (1400, 1500, 2100, 9000):
                screen.update()
                shown.append((round(screen.position, 3), screen.index))
            self.assertEqual(shown, [(0.8, 0), (1, 1), (2.2, 2), (3, 3)])
            self.assertFalse(screen.playing)
            # Play at the end starts again from the first turn.
            screen.toggle_play()
        self.assertEqual((screen.position, screen.playing), (0, True))

    def test_pause_keeps_the_scene_and_the_step_buttons_show_recorded_turns(self):
        screen = self.viewer(turns=4)
        for action, expected in ((screen.toggle_play, 1.5), (lambda: screen.step(1), 2), (lambda: screen.step(-1), 1)):
            screen.playing = True
            screen.show_position(1.5)
            action()
            self.assertEqual((screen.position, screen.playing), (expected, False))

    def test_a_speed_that_is_not_a_usable_number_keeps_a_valid_one(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        for text, expected in (("0.75", 0.75), ("abc", 0.75), ("", 0.75), ("nan", 0.75), ("inf", 0.75),
                               ("0", timelapse_screen.MIN_TURN_SECONDS), ("9999", timelapse_screen.MAX_TURN_SECONDS)):
            with self.subTest(text=text):
                screen.seconds_field.set_text(text)
                self.assertEqual(screen.turn_seconds, expected)
                screen.update()
                self.assertEqual(float(screen.seconds_field.text), expected)

    def test_the_wheel_zooms_only_over_the_map(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        camera = screen.turn_map.camera
        full = camera.target_zoom
        wheel = pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=1)
        for position, zooms in (((5, 5), False), (screen.map_rect.center, True)):
            # The full view of this tiny map can be larger than the normal zoom limit.
            with self.subTest(position=position), mock.patch.object(timelapse_screen.c, "MAX_CAMERA_ZOOM", full * 4), \
                    mock.patch("pygame.mouse.get_pos", return_value=position):
                screen.handle_events([wheel])
                self.assertEqual(camera.target_zoom > full, zooms)

    def test_zoom_keeps_the_place_under_the_pointer(self):
        screen = self.viewer()
        camera, view = screen.turn_map.camera, screen.map_rect
        # A zoomed map fills the view, so no edge moves the camera.
        camera.zoom = camera.target_zoom = 60
        camera.pos.update(24, 10)
        camera.target_pos = pygame.Vector2(camera.pos)
        pointer = view.x + 600, view.y + 200

        def place():
            return pygame.Vector2(600, 200) / camera.zoom + camera.pos

        before = place()
        camera.target_zoom = 80
        with mock.patch("pygame.mouse.get_pos", return_value=pointer):
            screen.update()
        self.assertGreater(camera.zoom, 60)
        self.assertLess(before.distance_to(place()), 0.02)

    def test_playing_keeps_the_same_buttons_so_a_press_is_not_lost(self):
        screen = self.viewer()
        before = list(screen.elements)
        screen.toggle_play()
        screen.show_position(1)
        self.assertEqual(screen.elements, before)

    def drag_slider(self, screen, turn):
        """Drag the slider handle to a time with real pointer events."""
        slider = screen.slider
        start = slider.handle_rect.center
        end = slider.rect.x + round(slider.rect.width * turn / slider.visual_max), slider.rect.centery
        for event in (pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=start),
                      pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(1, 0), buttons=(1, 0, 0), mobile_touch=True),
                      pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=end)):
            slider.handle_event(event)

    def test_dragging_the_slider_shows_the_scenes_between_turns(self):
        screen = self.viewer()
        screen.toggle_play()
        self.drag_slider(screen, 1.6)
        self.assertAlmostEqual(screen.position, 1.6, places=2)
        self.assertFalse(screen.playing)

    def test_snap_stops_the_slider_and_playback_only_at_turns(self):
        screen = self.viewer(turns=4)
        self.drag_slider(screen, 1.6)
        button_named(screen, "Snap to Turns: OFF").callback()
        self.assertEqual((screen.position, screen.slider.value), (1, 1))
        self.drag_slider(screen, 1.6)
        self.assertEqual((screen.position, screen.slider.value), (2, 2))
        with mock.patch.object(pygame.time, "get_ticks", return_value=0) as ticks:
            screen.toggle_play()
            shown = []
            for ticks.return_value in (400, 900, 1000):
                screen.update()
                shown.append((screen.position, screen.playing))
        self.assertEqual(shown, [(2, True), (2, True), (3, False)])

    def test_smooth_borders_show_unless_the_view_snaps_to_turns(self):
        screen = self.viewer()
        screen.smooth_border_changes = False
        screen.refresh_ui()
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            for button in (None, "Smooth Border Changes: OFF", "Snap to Turns: OFF", "Snap to Turns: ON"):
                if button:
                    button_named(screen, button).callback()
                screen.draw(self.surface)
        self.assertEqual([call.args[5] for call in frame.call_args_list], [False, True, False, True])

    def test_the_event_transfer_option_changes_the_picture(self):
        screen = self.viewer()
        screen.instant_event_transfers = False
        screen.refresh_ui()
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            screen.draw(self.surface)
            for state in ("OFF", "ON"):
                button_named(screen, f"Instant Event Transfers: {state}").callback()
                screen.draw(self.surface)
        self.assertEqual([call.args[6] for call in frame.call_args_list], [False, True, False])

    def test_the_glow_option_changes_the_picture_without_frontline_numbers(self):
        # Fog of war hides troops, but not borders and wars.
        screen = self.viewer(can_show_fronts=False)
        before = screen.frontline_glow
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            screen.draw(self.surface)
            button = next(element for element in screen.elements if getattr(element, "text", "").startswith("Frontline Glow"))
            self.assertFalse(button.disabled)
            button.callback()
            screen.draw(self.surface)
        self.assertEqual([call.args[11] for call in frame.call_args_list], [before, not before])

    def test_the_frontline_option_changes_the_picture(self):
        screen = self.viewer()
        before = screen.frontline_numbers
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            screen.draw(self.surface)
            next(element for element in screen.elements if getattr(element, "text", "").startswith("Frontline Numbers")).callback()
            screen.draw(self.surface)
        self.assertEqual([call.args[7] for call in frame.call_args_list], [before, not before])

    def test_the_caption_options_change_the_picture(self):
        screen = self.viewer()
        for index, label in enumerate(("Turn", "Date", "Time"), 11):
            with self.subTest(label=label):
                before = screen.picture_options()
                next(element for element in screen.elements
                     if getattr(element, "text", "") in (f"{label}: ON", f"{label}: OFF")).callback()
                self.assertEqual(screen.picture_options(), (*before[:index], not before[index], *before[index + 1:]))

    def test_the_fade_slider_needs_the_glow_or_the_numbers(self):
        screen = self.viewer()
        for screen.frontline_glow in (False, True):
            for screen.frontline_numbers in (False, True):
                screen.refresh_ui()
                self.assertEqual(screen.fade_slider.disabled, not (screen.frontline_glow or screen.frontline_numbers))

    def test_the_fade_slider_uses_seconds_at_any_speed_and_snap_shows_exact_turns(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        screen.frontline_numbers = True
        screen.refresh_ui()
        # The slider goes to the closest step.
        step = timelapse_screen.FRONT_FADE_STEP
        for value, seconds in ((3.2 * step, 3 * step), (0.8 * step, step), (0, 0)):
            screen.fade_slider.callback(value)
            self.assertAlmostEqual(screen.front_fade, seconds)
            self.assertEqual(screen.fade_slider.value, screen.front_fade)
        screen.fade_slider.callback(5 * step)
        for turn_seconds in (0.25, 1, 2):
            screen.turn_seconds = turn_seconds
            self.assertAlmostEqual(screen.picture_options()[6] * turn_seconds, 5 * step)
        screen.toggle_snap()
        self.assertEqual(screen.picture_options()[6], 0)

    def test_the_soldiers_field_changes_the_frontline_numbers_after_the_player_leaves_it(self):
        from data import queries
        from screens.game import timelapse_screen

        screen = self.viewer()
        for screen.frontline_numbers in (False, True):
            screen.refresh_ui()
            self.assertEqual(screen.soldiers_field.disabled, not screen.frontline_numbers)
        self.assertEqual(screen.picture_options()[14], queries.SOLDIERS_PER_MANPOWER)
        for text, expected in (("7.5", 7.5), ("abc", 7.5), ("", 7.5), ("0", timelapse_screen.MIN_SOLDIERS_PER_MANPOWER),
                               ("99999", timelapse_screen.MAX_SOLDIERS_PER_MANPOWER)):
            with self.subTest(text=text):
                before = screen.picture_options()
                screen.soldiers_field.active = True
                screen.soldiers_field.set_text(text)
                screen.update()
                self.assertEqual(screen.picture_options(), before)
                # Back leaves the field first, not the screen.
                screen.handle_back_key()
                self.assertFalse(screen.done or screen.soldiers_field.active)
                screen.update()
                self.assertEqual((screen.picture_options()[14], float(screen.soldiers_field.text)), (expected, expected))

    def test_the_flag_option_needs_frontline_numbers(self):
        screen = self.viewer()

        def button():
            return next(element for element in screen.elements if getattr(element, "text", "").startswith("Frontline Flags"))

        for numbers in (False, True):
            screen.frontline_numbers = numbers
            screen.refresh_ui()
            self.assertEqual(button().disabled, not numbers)
        before = screen.frontline_flags
        button().callback()
        self.assertEqual((screen.frontline_flags, screen.picture_options()[7]), (not before, not before))

    def test_the_empty_side_option_needs_frontline_numbers(self):
        screen = self.viewer()

        def button():
            return next(element for element in screen.elements if getattr(element, "text", "").startswith("Hide Empty Sides"))

        for screen.frontline_numbers in (False, True):
            screen.refresh_ui()
            self.assertEqual(button().disabled, not screen.frontline_numbers)
        before = screen.hide_empty_sides
        button().callback()
        self.assertEqual((screen.hide_empty_sides, screen.picture_options()[8]), (not before, not before))

    def test_the_short_front_slider_changes_the_picture_after_the_drag(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        for screen.frontline_numbers in (False, True):
            screen.refresh_ui()
            self.assertEqual(screen.short_slider.disabled, not screen.frontline_numbers)
        slider, before = screen.short_slider, screen.picture_options()[10]
        for right, turns in ((True, timelapse_screen.MAX_SHORT_TURNS), (False, 0)):
            place = (slider.rect.right - 1 if right else slider.rect.left, slider.rect.centery)
            slider.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=place, button=1))
            screen.update()
            self.assertEqual((screen.short_turns, slider.value, screen.picture_options()[10]), (turns, turns, before))
            slider.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=place, button=1))
            screen.update()
            before = screen.picture_options()[10]
            self.assertEqual(before, turns)

    def test_fog_of_war_in_the_running_game_disables_frontline_numbers(self):
        from screens.game import timelapse_screen

        game = mock.Mock()
        for visible, can_show in ((None, True), ({1, 2}, False), (set(), False)):
            with self.subTest(visible=visible), \
                    mock.patch.object(timelapse_screen.queries, "get_map_fog_visibility", return_value=(visible, visible)), \
                    mock.patch.object(timelapse_screen, "open_timelapse") as opened:
                timelapse_screen.open_live_timelapse(game)
                self.assertEqual(opened.call_args.kwargs["can_show_fronts"], can_show)
                screen = self.viewer(can_show_fronts=can_show)
                button = next(element for element in screen.elements if getattr(element, "text", "").startswith("Frontline Numbers"))
                self.assertEqual(button.disabled, not can_show)

    def test_the_picture_is_drawn_once_for_each_shown_turn(self):
        screen = self.viewer()
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            for _ in range(3):
                screen.draw(self.surface)
            screen.step(1)
            screen.draw(self.surface)
        self.assertEqual([call.args[0] for call in frame.call_args_list], [0, 1])

    def test_export_writes_the_full_time_with_the_preview_settings(self):
        from screens.game import timelapse_screen
        from ui.rendering import timelapse

        screen = self.viewer()
        screen.seconds_field.set_text("0.7")
        screen.show_names, screen.smooth_border_changes, screen.instant_event_transfers = False, True, True
        screen.frontline_numbers, screen.front_fade, screen.frontline_flags = True, 0.35, True
        screen.frontline_glow = screen.show_factions = True
        screen.hide_empty_sides = False
        screen.show_turn, screen.show_date, screen.show_time = False, True, False
        screen.drag_short(4)
        screen.soldiers_field.set_text("25")
        screen.update()
        screen.turn_map.camera.pos.x += 3
        area = screen.turn_map.shown_area()
        with mock.patch.object(timelapse_screen.file_exchange, "export_file") as export:
            button_named(screen, "Export Video").callback()
        file_name, produce = export.call_args.args
        self.assertEqual(os.path.splitext(file_name)[1], ".mp4")
        with mock.patch.object(timelapse_screen.video_export, "export_steps") as steps, \
                mock.patch.object(screen.turn_map, "frame") as frame:
            self.assertIs(produce("chosen.mp4"), steps.return_value)
            path, count, size, draw = steps.call_args.args
            for picture in range(count):
                draw(picture)
        rate = timelapse_screen.video_export.VIDEO_FPS
        self.assertEqual((path, count), ("chosen.mp4", round(3 * 0.7 * rate)))
        self.assertEqual(size, timelapse.VIDEO_SIZES[screen.video_size])
        self.assertEqual({call.args[1:] for call in frame.call_args_list}, {(size, area, False, True, True, True, True, 0.35 / 0.7, True, False, True, 4, False, True, False, 25)})
        # Each turn starts at its exact time, and the last turn stays for a full turn.
        positions = [call.args[0] for call in frame.call_args_list]
        self.assertAlmostEqual(positions[rate], 1 / 0.7)
        self.assertEqual(sum(position >= 2 - 1e-9 for position in positions), round(0.7 * rate))

    def test_export_with_snap_shows_each_turn_without_scenes_between_them(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        screen.seconds_field.set_text("0.5")
        screen.toggle_snap()
        with mock.patch.object(timelapse_screen.file_exchange, "export_file") as export:
            button_named(screen, "Export Video").callback()
        with mock.patch.object(timelapse_screen.video_export, "export_steps") as steps, \
                mock.patch.object(screen.turn_map, "frame") as frame:
            export.call_args.args[1]("chosen.mp4")
            _path, count, _size, draw = steps.call_args.args
            # A change after the export starts must not change the video.
            screen.toggle_snap()
            for picture in range(count):
                draw(picture)
        each = timelapse_screen.video_export.VIDEO_FPS // 2
        self.assertEqual([call.args[0] for call in frame.call_args_list], [turn for turn in range(3) for _ in range(each)])

    def test_export_is_disabled_when_the_device_cannot_make_a_video(self):
        self.assertTrue(button_named(self.viewer(export_problem="No encoder."), "Export Video").disabled)
        self.assertFalse(button_named(self.viewer(), "Export Video").disabled)

    def open_viewer(self, under):
        """Open a timelapse over a main screen, as the game does. Return the viewer."""
        from ui.navigation import modal_stack, screen_runner

        while modal_stack.active() is not None:
            modal_stack.pop()
        self.addCleanup(lambda: [modal_stack.pop() for _ in iter(modal_stack.active, None)])
        active = mock.patch.object(self.controller, "active_state", under)
        active.start()
        self.addCleanup(active.stop)
        screen = self.viewer(turns=4, controller=self.controller)
        screen_runner.run_screen(screen)
        return screen

    def test_settings_and_music_return_to_the_same_turn_and_view(self):
        from ui.navigation import modal_stack

        for state in ("SETTINGS", "MUSIC_PLAYER"):
            with self.subTest(state=state):
                under = mock.Mock()
                screen = self.open_viewer(under)
                viewer = modal_stack.active()
                screen.turn_map.camera.pos.x += 2
                screen.toggle_play()
                screen.show_position(1.5)
                area = screen.turn_map.shown_area()

                screen.open_overlay(state)
                shown = self.controller.states[state]
                self.assertIs(modal_stack.active().screen, shown)
                self.assertIs(self.controller.active_state, under)
                shown.exit_screen()
                modal_stack.active().update()

                self.assertIs(modal_stack.active(), viewer)
                self.assertFalse(shown.done or screen.done)
                self.assertEqual((screen.position, screen.playing, screen.turn_map.shown_area()), (1.5, False, area))
                # Only Settings can change what the screen under the viewer shows.
                self.assertEqual(under.on_enter.called, state == "SETTINGS")

    def test_settings_sub_screens_return_to_settings_over_the_timelapse(self):
        from ui.navigation import modal_stack

        screen = self.open_viewer(mock.Mock())
        viewer = modal_stack.active()
        screen.open_overlay("SETTINGS")
        overlay = modal_stack.active()
        for state in ("KEYBINDS", "MOUSE_SETTINGS", "UNIT_ART"):
            with self.subTest(state=state):
                overlay.screen.go_to(state)
                overlay.update()
                self.assertIs(overlay.screen, self.controller.states[state])
                overlay.screen.exit_screen()
                overlay.update()
                self.assertIs(overlay.screen, self.controller.states["SETTINGS"])
                self.assertIs(modal_stack.active(), overlay)
        overlay.screen.exit_screen()
        overlay.update()
        self.assertIs(modal_stack.active(), viewer)

    def test_a_new_water_color_shows_after_settings(self):
        from ui.navigation import modal_stack

        screen = self.open_viewer(mock.Mock())
        screen.draw(self.surface)
        # The tiny map is wide, so water fills the top of the picture.
        before = screen.preview.get_at((5, 5))[:3]
        new_color = tuple(255 - value for value in before)
        screen.open_overlay("SETTINGS")
        with mock.patch("data.constants.OCEAN_DARK_BLUE", new_color):
            modal_stack.active().screen.exit_screen()
            modal_stack.active().update()
            screen.draw(self.surface)
            self.assertEqual(screen.preview.get_at((5, 5))[:3], new_color)

    def test_hidden_province_gaps_show_after_settings(self):
        from ui.navigation import modal_stack

        screen = self.open_viewer(mock.Mock())
        screen.show_position(0.5)
        screen.draw(self.surface)
        screen.open_overlay("SETTINGS")
        with mock.patch.object(c, "SHOW_PROVINCE_GAPS", False), \
                mock.patch.object(screen.turn_map, "clear_pictures", wraps=screen.turn_map.clear_pictures) as clear:
            modal_stack.active().screen.exit_screen()
            modal_stack.active().update()
            screen.draw(self.surface)
            clear.assert_called_once_with()

    def test_the_map_button_needs_two_recorded_turns(self):
        from screens.game import map_buttons

        game = app_harness.boot_map()
        for history, enabled in (({}, False), ({"1": {}}, False), ({"1": {}, "2": {}}, True)):
            with self.subTest(turns=len(history)), \
                    app_harness.patch_map(game, history=history, selection_mode=False):
                map_buttons.update_button_states(game)
                self.assertEqual(game.btn_gp_timelapse.disabled, not enabled)


if __name__ == "__main__":
    unittest.main()

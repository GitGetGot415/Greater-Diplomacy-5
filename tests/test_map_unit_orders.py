"""Regression coverage for map-level unit routing without a live display."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pygame


from data import queries
import data.constants as c
from tests.stub_map_screen import MapDouble, bare_orders_screen, fill_state_defaults, map_double
from ui.camera import camera_handler
from ui import sound_effects
from ui.rendering import overlay_renderer
from screens.game.map import Map
from screens.game import map as map_module
from screens.game.orders import _OrdersRowHitbox
from screens.game import map_input
from screens.setup import player_setup
from map_logic.system32.time_handler import TimeHandler
from data.session_state import LOCAL_PLAY, REALTIME


def province(province_id, neighbors):
    return {"id": province_id, "neighbors": neighbors, "owner": "Unclaimed",
            "terrain": "Plains", "units": []}


class RouteFindingTests(unittest.TestCase):
    def setUp(self):
        self.p1 = province(1, [2])
        self.p2 = province(2, [1, 3, 4])
        self.p3 = province(3, [2])
        self.p4 = province(4, [2, 5])
        self.p5 = province(5, [4])
        self.by_id = {p["id"]: p for p in (self.p1, self.p2, self.p3, self.p4, self.p5)}
        self.nations = {"A": {"at_war_with": []}}

    def test_shortest_legal_path_is_deterministic(self):
        unit = {"owner": "A", "type": "Infantry"}
        self.assertEqual(queries.find_unit_move_path(unit, self.p1, 3, self.by_id, self.nations),
                         [2, 3])

    def test_unreachable_destination_returns_none(self):
        unit = {"owner": "A", "type": "Infantry"}
        self.p2["neighbors"].remove(4)
        self.p4["neighbors"].remove(2)
        self.assertIsNone(queries.find_unit_move_path(unit, self.p1, 5, self.by_id, self.nations))


class MapOrderTests(unittest.TestCase):
    def make_map(self):
        game = object.__new__(Map)
        p1, p2, p3 = province(1, [2]), province(2, [1, 3]), province(3, [2])
        slow = {"owner": "A", "type": "Infantry", "speed": 1, "unit_id": "slow"}
        fast = {"owner": "A", "type": "Infantry", "speed": 2, "unit_id": "fast"}
        p1["units"] = [slow]
        p2["units"] = [fast]
        game.world.map_data = {"one": p1, "two": p2, "three": p3}
        game.world.id_to_province = {1: p1, 2: p2, 3: p3}
        game.world.nation_data = {"A": {"at_war_with": []}}
        game.session.player_country = "A"
        game.session.mode = LOCAL_PLAY
        game.session.selection_mode = game.session.viewing_ai_moves = game.session.ai_is_thinking = False
        game.session.tactical_mode = False
        game.world.time_manager = TimeHandler()
        game.world.unit_event_log = {"turn": game.world.time_manager.total_turns, "events": []}
        game.session.unit_event_read_turns = {}
        game.selected_unit_ids = {slow["unit_id"], fast["unit_id"]}
        game.unit_selection_drag = None
        game._presentation_cache_revision = 0
        game._supply_presentation_drops = None
        game.selected_province = game.hovered_province = None
        game._tooltip_building_stamp = None
        game.secondary_mode = "UNITS"
        game.show_feedback = lambda _text: None
        return game, slow, fast, p3

    def test_each_selected_unit_gets_its_own_route(self):
        game, slow, fast, destination = self.make_map()
        self.assertTrue(game.issue_selected_move_orders(destination))
        self.assertEqual(slow["order"]["path"], [2, 3])
        self.assertEqual(fast["order"]["path"], [3])

    def test_shift_destination_appends_after_existing_waypoint(self):
        game, slow, fast, destination = self.make_map()
        self.assertTrue(game.issue_selected_move_orders(game.world.id_to_province[2]))
        self.assertTrue(game.issue_selected_move_orders(destination, append=True))
        self.assertEqual(slow["order"]["path"], [2, 3])
        self.assertEqual(fast["order"]["path"], [3])

    def test_unreachable_member_keeps_all_orders_unchanged(self):
        game, slow, fast, destination = self.make_map()
        fast["type"] = "Battleship I"
        self.assertFalse(game.issue_selected_move_orders(destination))
        self.assertNotIn("order", slow)
        self.assertNotIn("order", fast)

    def test_selection_rectangle_draws_when_dragged_up_and_left(self):
        """pygame.Rect.normalize mutates; it must never be used as a return value."""
        game = object.__new__(Map)
        game.unit_selection_drag = {"start": (200, 200), "current": (100, 100)}
        with patch("screens.game.map.map_renderer.draw_map_screen"):
            Map.additional_draw(game, pygame.Surface((400, 300)))

    def test_plain_click_focuses_one_member_and_shift_click_adds_another(self):
        game, slow, fast, _destination = self.make_map()

        self.assertTrue(game.click_select_map_units([slow]))
        self.assertEqual([unit for unit, _province in game.selected_unit_records()], [slow])
        self.assertFalse(game.click_select_map_units([slow]))
        self.assertEqual(game.selected_unit_records(), [])

        game.selected_unit_ids = {slow["unit_id"]}
        self.assertTrue(game.click_select_map_units([fast], additive=True))
        self.assertEqual({id(unit) for unit, _province in game.selected_unit_records()},
                         {id(slow), id(fast)})

    def test_unit_selection_sound_plays_once_for_single_and_group_selection(self):
        game, slow, fast, _destination = self.make_map()
        game.clear_map_unit_selection()
        with patch.object(sound_effects, "play_ui_sound") as sound:
            self.assertTrue(game.click_select_map_units([slow]))
            sound.assert_called_once_with("select_unit")
            sound.reset_mock()
            self.assertFalse(game.click_select_map_units([slow]))
            sound.assert_not_called()
            game.select_map_units([slow, fast])
            sound.assert_called_once_with("select_unit")
            sound.reset_mock()
            game.select_map_units([slow, fast])
            sound.assert_not_called()
            game.select_map_units([slow])
            sound.assert_called_once_with("select_unit")
            sound.reset_mock()
            game.select_map_units([fast], additive=True)
            sound.assert_called_once_with("select_unit")

    def test_empty_and_blocked_selection_do_not_play_unit_selection_sound(self):
        game, slow, _fast, _destination = self.make_map()
        with patch.object(sound_effects, "play_ui_sound") as sound:
            game.select_map_units([])
            game.select_map_units([{"owner": "B"}])
            game.session.viewing_ai_moves = True
            game.select_map_units([slow])
            sound.assert_not_called()

    def test_selecting_an_army_refocuses_the_orders_target(self):
        unit = {"unit_id": "unit-a", "owner": "A", "type": "Infantry"}
        second_unit = {"unit_id": "unit-b", "owner": "A", "type": "Infantry"}
        origin = province(1, [])
        second_origin = province(2, [])
        origin["center"] = (100, 100)
        second_origin["center"] = (300, 200)
        origin["units"] = [unit]
        second_origin["units"] = [second_unit]
        game = object.__new__(Map)
        game.session.player_country = "A"
        game.world.nation_data = {"A": {"armies": [{
            "id": "army-a", "unit_ids": ["unit-a", "unit-b"]}]}}
        game.world.map_data = {"origin": origin, "second": second_origin}
        game.can_select_map_units = lambda: True
        game.select_map_units = Mock()
        game.focus_camera_on_army = Mock()
        game.refresh_ui = Mock()

        self.assertTrue(Map.select_army(game, "army-a", open_orders=False))

        game.select_map_units.assert_called_once_with([unit, second_unit])
        game.refresh_ui.assert_called_once_with()
        self.assertIs(game.selected_province, origin)
        game.focus_camera_on_army.assert_called_once_with([
            (unit, origin), (second_unit, second_origin)])

    def test_army_camera_focus_uses_the_average_member_position(self):
        first = {"owner": "A"}
        second = {"owner": "A"}
        first_province = {"center": (100, 100)}
        second_province = {"center": (300, 200)}
        game = object.__new__(Map)
        game.world.loop_map = False
        game.world.map_w = 1000
        game.camera = camera_handler.MapCamera(1.0)
        game.total_ui_h = 120

        with patch("screens.game.map.camera_handler.center_camera_on_province") as center:
            self.assertTrue(Map.focus_camera_on_army(
                game, [(first, first_province), (second, second_province)]))

        center.assert_called_once_with(
            game.camera, (200, 150), c.SCREEN_WIDTH, c.SCREEN_HEIGHT,
            game.total_ui_h, x_offset=map_module.ORDERS_PANEL_CAMERA_X_OFFSET)

    def test_unit_camera_focus_centers_during_a_zoom_and_near_the_map_edge(self):
        game = object.__new__(Map)
        game.world.map_w, game.world.map_h = 2000, 1000
        game.total_ui_h = 120
        game.top_ui_height = 60
        game.hide_raised_rect = True
        view_h = c.SCREEN_HEIGHT - game.total_ui_h
        unit = {"owner": "A"}
        middle, near_top, near_left = (1000, 500), (1000, 120), (250, 500)
        # Each case: loop, unit position, zoom, zoom still easing toward, whether the edge needs more zoom.
        for loop_map, center, zoom, target_zoom, zooms_in in (
                (True, middle, 2.0, 2.0, False), (True, middle, 2.0, 3.0, False), (True, middle, 3.0, 2.0, False),
                (True, near_top, 1.0, 1.0, True), (False, near_left, 1.0, 1.0, True)):
            with self.subTest(loop_map=loop_map, center=center, zoom=zoom, target_zoom=target_zoom):
                game.world.loop_map = loop_map
                game.camera = camera = camera_handler.MapCamera(zoom)
                camera.target_zoom = target_zoom
                self.assertTrue(Map.focus_camera_on_unit(game, unit, {"center": center}))
                for _ in range(60):
                    camera.update(game, c.SCREEN_HEIGHT)
                self.assertAlmostEqual(camera.pos.x + c.SCREEN_WIDTH / camera.zoom / 2, center[0], delta=0.1)
                self.assertAlmostEqual(camera.pos.y + view_h / camera.zoom / 2, center[1], delta=0.1)
                if zooms_in:
                    self.assertGreater(camera.zoom, target_zoom)
                else:
                    self.assertEqual(camera.zoom, target_zoom)


class CombatBubbleClickTests(unittest.TestCase):
    def setUp(self):
        self.tile = province(1, [])
        self.unit = {"owner": "A"}
        self.tile["units"] = [self.unit]
        self.position = (200, 200)
        self.game = fill_state_defaults(map_double(
            id_to_province={1: self.tile}, viewing_ai_moves=False,
            unit_selection_drag=None, secondary_mode="UNITS",
            player_country="A", map_data={"tile": self.tile},
            selected_unit_ids=set(), show_feedback=Mock(), change_state=Mock(),
            click_select_map_units=Mock(),
            unit_stack_hitboxes=[{"rect": pygame.Rect(180, 180, 40, 40),
                                 "province": self.tile, "units": [self.unit]}]))
        self.game.can_select_map_units = Map.can_select_map_units.__get__(self.game)
        self.game.select_map_units = Map.select_map_units.__get__(self.game)
        self.enterContext(patch.object(overlay_renderer, "combat_bubble_at_screen_pos",
                                      return_value={"orders_province_id": 1}))
        self.sound = self.enterContext(patch.object(sound_effects, "play_ui_sound"))
        self.enterContext(patch.object(pygame.mouse, "get_pos", return_value=self.position))

    def test_map_bubble_takes_priority_over_an_overlapping_unit_stack(self):
        for name in ("_handle_blocking_state", "_handle_flag_button",
                     "_map_position_is_on_ui", "_handle_panel_scrolling",
                     "_handle_camera", "_handle_editor_undo"):
            self.enterContext(patch.object(map_input, name, return_value=False))
        self.enterContext(patch.object(map_input.diplomatic_popups, "handle_events", return_value=False))
        self.enterContext(patch.object(map_input, "_update_map_hover"))
        self.game.session.mode = LOCAL_PLAY
        self.game.session.selection_mode = False
        for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            map_input.handle_map_events(self.game, pygame.event.Event(
                kind, pos=self.position, button=1))

        self.game.change_state.assert_called_once_with("ORDERS")
        self.assertEqual(self.game.selected_unit_ids, {self.unit["unit_id"]})
        self.sound.assert_called_once_with("click_province")
        self.game.click_select_map_units.assert_not_called()
        self.assertIsNone(self.game.unit_selection_drag)
        self.assertFalse(self.game._ignore_left_until_release)

    def test_orders_bubble_selects_tile_units_and_consumes_release(self):
        screen = bare_orders_screen()
        screen.map_screen = self.game
        screen.panel_rect = pygame.Rect(500, 0, 100, 300)
        screen.scroll.bar_drag = False
        screen.inspect_province = Mock()
        screen.open_battle_panel = Mock()
        self.enterContext(patch.object(map_input, "map_ui_bar_at_position", return_value=False))
        for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            screen.additional_events(pygame.event.Event(kind, pos=self.position, button=1))

        screen.inspect_province.assert_called_once_with(self.tile)
        screen.open_battle_panel.assert_called_once_with()
        self.assertEqual(self.game.selected_unit_ids, {self.unit["unit_id"]})
        self.sound.assert_called_once_with("click_province")
        self.game.click_select_map_units.assert_not_called()
        self.assertIsNone(self.game.unit_selection_drag)
        self.assertFalse(self.game._ignore_left_until_release)

    def test_bubble_selects_all_own_troops_even_outside_the_fighting_countries(self):
        second = {"owner": "A", "unit_id": "second", "combat_stance": "RESERVE"}
        remote = {"owner": "A", "unit_id": "remote"}
        self.game.world.map_data["remote"] = {"units": [remote]}
        self.game.selected_unit_ids = {"remote"}
        self.tile["units"].extend([second, {"owner": "B"}, {"owner": "C"}])
        self.game.world.nation_data = {"A": {"at_war_with": []},
                                 "B": {"at_war_with": ["C"]},
                                 "C": {"at_war_with": ["B"]}}
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=self.position, button=1)

        self.assertTrue(map_input._handle_combat_bubble_click(self.game, event, False))

        expected = {self.unit["unit_id"], second["unit_id"]}
        self.assertEqual(self.game.selected_unit_ids, expected)
        self.game._ignore_left_until_release = False
        self.assertTrue(map_input._handle_combat_bubble_click(self.game, event, False))
        self.assertEqual(self.game.selected_unit_ids, expected)

    def test_bubble_without_commandable_troops_preserves_selection(self):
        for owner, tactical in (("B", False), ("A", True)):
            with self.subTest(owner=owner, tactical=tactical):
                self.unit["owner"] = owner
                self.game.session.tactical_mode = tactical
                self.game.session.player_unit = {"owner": "A", "unit_id": "remote"}
                self.game.selected_unit_ids = {"remote"}
                self.game._ignore_left_until_release = False
                event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=self.position, button=1)
                self.assertTrue(map_input._handle_combat_bubble_click(self.game, event, False))
                self.assertEqual(self.game.selected_unit_ids, {"remote"})

    def test_tactical_bubble_selects_only_the_controlled_division(self):
        self.game.session.tactical_mode = True
        self.game.session.player_unit = self.unit
        self.tile["units"].append({"owner": "A"})
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=self.position, button=1)

        self.assertTrue(map_input._handle_combat_bubble_click(self.game, event, False))

        self.assertEqual(self.game.selected_unit_ids, {self.unit["unit_id"]})

    def test_bubble_respects_spectator_and_closed_realtime_selection(self):
        for player, realtime, submitted in (("Spectator", False, False),
                                            (c.TOURNAMENT_SPECTATOR, False, False),
                                            ("A", True, False), ("A", True, True)):
            with self.subTest(player=player, realtime=realtime, submitted=submitted):
                self.game.session.player_country = player
                self.game.session.mode = REALTIME if realtime else LOCAL_PLAY
                self.game.realtime_player_id = "player"
                self.game.realtime_session = SimpleNamespace(
                    phase="TURN" if submitted else "PROCESSING",
                    players={"player": SimpleNamespace(submitted=submitted, eliminated=False)})
                self.game.selected_unit_ids = {"remote"}
                self.game._ignore_left_until_release = False
                event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=self.position, button=1)
                self.assertTrue(map_input._handle_combat_bubble_click(self.game, event, False))
                self.assertEqual(self.game.selected_unit_ids, {"remote"})

    def test_opened_battle_panel_does_not_receive_the_bubble_release(self):
        screen = bare_orders_screen()
        screen.map_screen = self.game
        screen.battle_screen = Mock(panel_rect=pygame.Rect(100, 100, 300, 300))
        self.game._ignore_left_until_release = True
        screen.handle_events([pygame.event.Event(
            pygame.MOUSEBUTTONUP, pos=self.position, button=1)])

        screen.battle_screen.handle_events.assert_not_called()
        self.assertFalse(self.game._ignore_left_until_release)


class OrdersSelectionRowsTests(unittest.TestCase):
    def test_portrait_hover_uses_the_visible_row_after_scrolling(self):
        screen = bare_orders_screen()
        first, second = object(), object()
        screen._roster_rows = [(0, None, None, 0), ((2, 0), None, None, 0)]
        screen._row_portrait_tooltips = {0: (first,), (2, 0): (second,)}
        screen.panel_top = 100
        screen.row_height = 40
        screen.scroll.value = -20
        screen.scroll.content_rect = pygame.Rect(screen.PANEL_X, screen.panel_top, screen.PANEL_WIDTH, 80)
        top = screen.panel_top + screen.scroll.value
        first_portrait = screen._unit_row_icon_rect(top)
        second_portrait = screen._unit_row_icon_rect(top + screen.row_height)

        self.assertEqual(screen._hovered_portrait_tooltip((first_portrait.centerx, screen.panel_top)), (first,))
        self.assertEqual(screen._hovered_portrait_tooltip(second_portrait.center), (second,))
        self.assertFalse(screen._hovered_portrait_tooltip((first_portrait.centerx, screen.panel_top - 1)))
        self.assertFalse(screen._hovered_portrait_tooltip((second_portrait.right + 10, second_portrait.centery)))

    def test_right_clicking_an_orders_row_toggles_only_that_unit(self):
        selected_unit = {"owner": "A", "type": "Infantry"}
        other_selected_unit = {"owner": "A", "type": "Infantry"}

        class MapStub(MapDouble):
            unit_view_buttons = {}
            invalidate_map_presentation_cache = lambda self, **_: None
            def __init__(self):
                self.selected_ids = {id(other_selected_unit)}
                self.session.tactical_mode = False
                self.last_selection_additive = None

            focus_camera_on_unit = Mock()

            def is_unit_selected(self, unit):
                return id(unit) in self.selected_ids

            def can_select_map_units(self):
                return True

            def select_map_units(self, units, additive=False):
                self.last_selection_additive = additive
                self.selected_ids.update(id(unit) for unit in units)

            def deselect_map_units(self, units):
                self.selected_ids.difference_update(id(unit) for unit in units)

        map_stub = MapStub()
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.read_only = False
        screen.selected_unit_index = 0
        screen.bombarding_unit_index = None
        screen._command_blocked = lambda _unit: False
        screen.refresh_ui = lambda: None

        screen.toggle_selected_unit(selected_unit, additive=True)
        self.assertEqual(map_stub.selected_ids,
                         {id(selected_unit), id(other_selected_unit)})
        self.assertTrue(map_stub.last_selection_additive)
        # Only a left-click centers the camera.
        map_stub.focus_camera_on_unit.assert_not_called()

        screen.toggle_selected_unit(selected_unit, additive=True)
        self.assertEqual(map_stub.selected_ids, {id(other_selected_unit)})

    def test_orders_row_right_click_dispatches_its_secondary_action(self):
        pygame.font.init()
        callback = Mock()
        row = _OrdersRowHitbox(
            pygame.Rect(10, 10, 100, 40), Mock(), secondary_callback=callback)
        screen = bare_orders_screen()
        screen.battle_screen = None
        screen.map_screen = map_double()
        screen.elements = [row]

        with patch("screens.game.orders.army_panel.handle_event",
                   return_value=False):
            screen.handle_events([pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, button=3, pos=(20, 20))])

        callback.assert_called_once_with()

    def test_roster_keeps_each_selected_unit_and_its_own_origin(self):
        """The Orders panel must not collapse a cross-province group to one tile."""
        first = province(1, [])
        second = province(2, [])
        unit_a = {"owner": "A", "type": "Infantry"}
        unit_b = {"owner": "A", "type": "Infantry"}
        first["units"] = [unit_a]
        second["units"] = [unit_b]

        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "selected_unit_records": lambda self: [(unit_a, first), (unit_b, second)],
        })())
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.target_province = first

        rows = screen._visible_rows()

        self.assertEqual([(unit, origin, index) for _key, unit, origin, index in rows],
                         [(unit_a, first, 0), (unit_b, second, 0)])
        self.assertEqual(rows[0][0], 0)
        self.assertEqual(rows[1][0], (2, 0))

    def test_clicking_another_army_member_preserves_roster_scroll(self):
        origin = province(1, [])
        first = {"unit_id": "first", "owner": "A", "type": "Infantry"}
        second = {"unit_id": "second", "owner": "A", "type": "Infantry"}
        origin["units"] = [first, second]

        class MapStub(MapDouble):
            unit_view_buttons = {}
            invalidate_map_presentation_cache = lambda self, **_: None
            player_country = "A"
            tactical_mode = False

            def __init__(self):
                self.selected_ids = {id(first)}
                self.selected_province = None
                self.world.nation_data = {"A": {"armies": [{
                    "id": "army", "unit_ids": ["first", "second"]}]}}
                self.world.map_data = {1: origin}

            def click_select_map_units(self, units, additive=False):
                unit_ids = {id(unit) for unit in units}
                self.selected_ids = (self.selected_ids | unit_ids
                                     if additive else unit_ids)
                return bool(self.selected_ids & unit_ids)

            def is_unit_selected(self, unit):
                return id(unit) in self.selected_ids

            def selected_unit_records(self):
                return [(unit, origin) for unit in origin["units"]
                        if id(unit) in self.selected_ids]

        screen = bare_orders_screen()
        screen.map_screen = MapStub()
        screen.target_province = origin
        screen.read_only = False
        screen.scroll.value = -80
        screen.selected_unit_index = 0
        screen.bombarding_unit_index = None
        screen.refresh_ui = lambda: None

        self.assertEqual([unit for _key, unit, _province, _index in screen._visible_rows()],
                         [first, second])
        with (patch("screens.game.orders.pygame.key.get_mods", return_value=0),
              patch.object(c, "CENTER_ON_CLICKED_UNIT", False)):
            screen.toggle_selected_unit(second, origin)

        self.assertEqual(screen.scroll.value, -80)
        self.assertIs(screen.target_province, origin)
        self.assertEqual(screen.map_screen.selected_ids, {id(second)})
        self.assertEqual([unit for _key, unit, _province, _index in screen._visible_rows()],
                         [first, second])

    def test_select_all_uses_every_owned_unit_and_clears_the_selection(self):
        """Select All is map-wide; clearing it leaves no stale Orders rows."""
        first = province(1, [])
        second = province(2, [])
        unit_a = {"owner": "A", "type": "Infantry"}
        unit_b = {"owner": "A", "type": "Infantry"}
        first["units"] = [unit_a]
        second["units"] = [unit_b]

        class MapStub(MapDouble):
            unit_view_buttons = {}
            invalidate_map_presentation_cache = lambda self, **_: None
            player_country = "A"
            tactical_mode = False
            map_data = {1: first, 2: second}

            def __init__(self):
                self.selected_ids = {id(unit_a)}

            def selected_unit_records(self):
                return [(unit, province)
                        for province in self.world.map_data.values()
                        for unit in province["units"] if id(unit) in self.selected_ids]

            def is_unit_selected(self, unit):
                return id(unit) in self.selected_ids

            def select_map_units(self, units, additive=False):
                if not additive:
                    self.selected_ids.clear()
                self.selected_ids.update(id(unit) for unit in units)

            def deselect_map_units(self, units):
                self.selected_ids.difference_update(id(unit) for unit in units)

        screen = bare_orders_screen()
        screen.map_screen = MapStub()
        screen.target_province = first
        screen.read_only = False
        screen.selected_unit_index = None
        screen.bombarding_unit_index = None
        screen.refresh_ui = lambda: None

        screen.select_unit("ALL")
        self.assertEqual(screen.map_screen.selected_ids, {id(unit_a), id(unit_b)})

        screen.select_unit("ALL")
        self.assertEqual(screen.map_screen.selected_ids, set())
        self.assertEqual(screen._visible_rows(), [])

    def test_per_unit_action_can_target_a_selected_unit_on_another_tile(self):
        """A row action must never fall back to the panel's focused province."""
        focused = province(1, [])
        remote = province(2, [])
        focused_unit = {"owner": "A", "type": "Infantry"}
        remote_unit = {"owner": "A", "type": "Infantry"}
        focused["units"] = [focused_unit]
        remote["units"] = [remote_unit]

        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "player_country": "A",
            "tactical_mode": False,
            "show_feedback": lambda self, _message: None,
            "invalidate_map_presentation_cache": lambda self, **_: None,
        })())
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.target_province = focused
        screen.refresh_ui = lambda: None

        screen.unit_library = {}
        screen.disband_unit(0, remote)

        self.assertNotIn("order", focused_unit)
        self.assertEqual(remote_unit["order"]["type"], "DISBAND")


class OrdersBatchCommandsTests(unittest.TestCase):
    def _screen(self, first, second):
        origin = province(1, [])
        remote = province(2, [])
        origin["buildings"] = ["Basic Factory"]
        remote["buildings"] = ["Basic Factory"]
        origin["units"] = [first]
        remote["units"] = [second]
        feedback = []
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "player_country": "A",
            "tactical_mode": False,
            "nation_data": {"A": {"materials": 1000, "manpower": 1000,
                                    "fuel": 1000, "research": {}}},
            "scenario_settings": {"free_repairs": False},
            "selected_unit_records": lambda self: [(first, origin), (second, remote)],
            "show_feedback": lambda self, message: feedback.append(message),
        })())
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.unit_library = {"Infantry": {"cost_materials": 100,
                                             "cost_manpower": 50,
                                             "cost_fuel": 0}}
        self.enterContext(patch.object(queries, "get_unit_library", return_value=screen.unit_library))
        screen.refresh_ui = lambda: None
        screen._mark_draft_changed = Mock()
        return screen, map_stub, feedback

    def test_disband_selected_orders_every_ready_selected_unit(self):
        first = {"owner": "A", "type": "Infantry"}
        second = {"owner": "A", "type": "Infantry"}
        screen, _map_stub, feedback = self._screen(first, second)

        screen.disband_selected_units()

        self.assertEqual(first["order"]["type"], "DISBAND")
        self.assertEqual(second["order"]["type"], "DISBAND")
        self.assertIn("2 selected units", feedback[-1])

    def test_disband_selected_replaces_existing_movement_orders(self):
        first = {"owner": "A", "type": "Infantry", "order": {"path": [2]}}
        second = {"owner": "A", "type": "Infantry", "order": {"path": [3]}}
        screen, _map_stub, _feedback = self._screen(first, second)

        screen.disband_selected_units()

        self.assertEqual(first["order"]["type"], "DISBAND")
        self.assertEqual(second["order"]["type"], "DISBAND")

    def test_repair_selected_is_atomic_when_the_group_is_unaffordable(self):
        first = {"owner": "A", "type": "Infantry", "health": 0, "max_health": 100}
        second = {"owner": "A", "type": "Infantry", "health": 0, "max_health": 100}
        screen, map_stub, feedback = self._screen(first, second)
        map_stub.world.nation_data["A"]["materials"] = 150

        screen.repair_selected_units()

        self.assertNotIn("order", first)
        self.assertNotIn("order", second)
        self.assertEqual(map_stub.world.nation_data["A"]["materials"], 150)
        self.assertIn("Cannot afford repairs", feedback[-1])

    def test_repair_selected_replaces_existing_movement_orders(self):
        first = {"owner": "A", "type": "Infantry", "health": 0, "max_health": 100,
                 "order": {"path": [2]}}
        second = {"owner": "A", "type": "Infantry", "health": 0, "max_health": 100,
                  "order": {"path": [3]}}
        screen, map_stub, _feedback = self._screen(first, second)

        screen.repair_selected_units()

        self.assertEqual(first["order"]["type"], "REPAIR")
        self.assertEqual(second["order"]["type"], "REPAIR")
        self.assertEqual(map_stub.world.nation_data["A"]["materials"], 800)

    def test_upgrade_selected_uses_each_units_legal_upgrade_target(self):
        first = {"owner": "A", "type": "Infantry", "order": {"path": [2]}}
        second = {"owner": "A", "type": "Infantry", "order": {"path": [3]}}
        screen, _map_stub, feedback = self._screen(first, second)

        from tests.research_fixtures import fixture_metadata
        screen.unit_library["Infantry"]["metadata"] = fixture_metadata(tier=1)
        screen.unit_library["Fixture upgraded infantry"] = {"metadata": fixture_metadata(tier=2, level=2)}
        _map_stub.world.nation_data["A"]["research"] = {"fixture_track": 2}
        screen.upgrade_selected_units()

        self.assertEqual(first["order"]["target_type"], "Fixture upgraded infantry")
        self.assertEqual(second["order"]["target_type"], "Fixture upgraded infantry")
        self.assertIn("2 selected units", feedback[-1])

    def test_taken_puppet_division_accepts_roster_and_group_actions(self):
        first = {"owner": "B", "puppet_commander": "A", "type": "Fixture", "health": 50, "max_health": 100}
        second = {"owner": "B", "type": "Fixture", "health": 50, "max_health": 100}
        screen, game, _feedback = self._screen(first, second)
        game.world.nation_data["A"]["puppets"] = ["B"]
        game.world.nation_data["B"] = {"master": "A", "puppet_type": c.PUPPET_TYPE_INTEGRATED,
                                       "research": {"fixture_track": 2}}
        from tests.research_fixtures import fixture_metadata
        from ui.widgets.ui_elements import MainTextField
        screen.unit_library["Fixture"] = dict(screen.unit_library["Infantry"], metadata=fixture_metadata())
        screen.unit_library["Fixture II"] = {"metadata": fixture_metadata(tier=2, level=2)}
        origin = game.selected_unit_records()[0][1]

        screen.rename_field = MainTextField(0, 0, 100, 20)
        screen.start_renaming(0, origin)
        screen.rename_text = "Puppet Division"
        screen.save_unit_name(0, origin)
        self.assertEqual(first["custom_name"], "Puppet Division")
        screen.repair_selected_units()
        self.assertEqual(first["order"]["type"], "REPAIR")
        self.assertEqual(game.world.nation_data["A"]["materials"], 950)
        screen.upgrade_selected_units()
        self.assertEqual(first["order"]["target_type"], "Fixture II")
        self.assertEqual(game.world.nation_data["A"]["materials"], 1000)
        screen.disband_selected_units()
        self.assertEqual(first["order"]["type"], "DISBAND")
        self.assertNotIn("order", second)

    def test_cancel_selected_disband_removes_every_selected_disband_order(self):
        first = {"owner": "A", "type": "Infantry", "order": {"type": "DISBAND"}}
        second = {"owner": "A", "type": "Infantry", "order": {"type": "DISBAND"}}
        screen, _map_stub, feedback = self._screen(first, second)

        with patch.object(sound_effects, "play_ui_sound") as sound:
            screen.cancel_selected_batch_orders("DISBAND")
            sound.assert_called_once_with("cancel_orders")
            sound.reset_mock()
            screen.cancel_selected_batch_orders("DISBAND")
            sound.assert_not_called()

        self.assertNotIn("order", first)
        self.assertNotIn("order", second)
        self.assertIn("Cancelled disband", feedback[-1])

    def test_cancel_selected_repair_refunds_every_selected_repair_order(self):
        refund = {"cost_materials": 100, "cost_manpower": 50, "cost_fuel": 0}
        first = {"owner": "A", "type": "Infantry",
                 "order": {"type": "REPAIR", "refund": refund}}
        second = {"owner": "A", "type": "Infantry",
                  "order": {"type": "REPAIR", "refund": refund}}
        screen, map_stub, _feedback = self._screen(first, second)
        map_stub.world.nation_data["A"]["materials"] = 800
        map_stub.world.nation_data["A"]["manpower"] = 900

        screen.cancel_selected_batch_orders("REPAIR")

        self.assertNotIn("order", first)
        self.assertNotIn("order", second)
        self.assertEqual(map_stub.world.nation_data["A"]["materials"], 1000)
        self.assertEqual(map_stub.world.nation_data["A"]["manpower"], 1000)

    def test_cancel_selected_upgrade_removes_every_selected_upgrade_order(self):
        first = {"owner": "A", "type": "Infantry", "order": {"type": "UPGRADE"}}
        second = {"owner": "A", "type": "Infantry", "order": {"type": "UPGRADE"}}
        screen, _map_stub, _feedback = self._screen(first, second)

        screen.cancel_selected_batch_orders("UPGRADE")

        self.assertNotIn("order", first)
        self.assertNotIn("order", second)

    def test_cancel_one_and_clear_group_play_once_and_ignore_empty_orders(self):
        first = {"owner": "A", "type": "Infantry", "order": {"type": "DISBAND"}}
        second = {"owner": "A", "type": "Infantry", "order": {"type": "DISBAND"}}
        screen, game, _feedback = self._screen(first, second)
        records = game.selected_unit_records()
        game.world.map_data = {str(province["id"]): province for _unit, province in records}
        with patch.object(sound_effects, "play_ui_sound") as sound:
            screen.cancel_unit_order(0, records[0][1])
            sound.assert_called_once_with("cancel_orders")
            sound.reset_mock()
            screen.cancel_unit_order(0, records[0][1])
            sound.assert_not_called()
            first["order"] = {"type": "DISBAND"}
            screen.clear_all_orders()
            sound.assert_called_once_with("cancel_orders")
            sound.reset_mock()
            screen.clear_all_orders()
            sound.assert_not_called()
        self.assertNotIn("order", first)
        self.assertNotIn("order", second)


class MapOrderGestureTests(unittest.TestCase):
    def test_province_selection_sound_requires_a_visible_valid_selection(self):
        tile = {"id": 1, "owner": "A", "center": (10, 10)}
        game = map_double(viewing_ai_moves=False, player_country="A",
            extreme_hidden_provinces=set(), camera=None, total_ui_h=0,
            nation_data={}, secondary_mode="BLANK")
        with (patch.object(map_input, "map_ui_bar_at_position", return_value=False),
              patch.object(queries, "get_clicked_province", return_value=tile) as clicked,
              patch.object(map_input.sidebar_info, "prepare_province_sidebar"),
              patch.object(camera_handler, "center_camera_on_province"),
              patch.object(queries, "get_message_draft", return_value=""),
              patch.object(sound_effects, "play_ui_sound") as sound):
            self.assertTrue(map_input._select_map_province(game, (10, 10), navigate=False))
            sound.assert_called_once_with("click_province")
            sound.reset_mock()
            game.extreme_hidden_provinces = {1}
            self.assertFalse(map_input._select_map_province(game, (10, 10)))
            clicked.return_value = None
            self.assertFalse(map_input._select_map_province(game, (10, 10)))
            sound.assert_not_called()

    def test_orders_move_release_on_a_map_bar_does_not_target_a_tile(self):
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "top_bar_rect": pygame.Rect(0, 0, 800, 60),
            "bot_bar_rect": pygame.Rect(0, 540, 800, 60),
            "selection_mode": False,
            "hide_raised_rect": False,
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [],
            "selected_unit_records": lambda self: [(object(), object())],
        })())
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.panel_rect = pygame.Rect(800, 100, 200, 300)
        screen.scroll.bar_drag = False
        screen.is_content_dragging = lambda _scroll=None: False
        screen.read_only = False

        with (patch("screens.game.orders.map_input.resolve_map_mouse_gesture_conflict"),
              patch("screens.game.orders.map_input.mouse_button_has_action",
                    return_value=True),
              patch("screens.game.orders.pygame.mouse.get_pos",
                    return_value=(400, 300)),
              patch("screens.game.orders.queries.get_clicked_province") as hit_test):
            screen.additional_events(pygame.event.Event(
                pygame.MOUSEBUTTONUP, pos=(400, 550), button=3))

        hit_test.assert_not_called()

    def test_armed_bombardment_click_sets_target_before_selection_gesture(self):
        origin = province(1, [2])
        destination = province(2, [1])
        gun = {"owner": "A", "type": "Artillery I"}
        origin["units"] = [gun]
        screen = bare_orders_screen()
        screen.panel_rect = pygame.Rect(0, 0, 100, 100)
        screen.bombarding_unit_index = 0
        screen.bombarding_unit_actual_index = 0
        screen.bombarding_unit_province = origin
        screen.exit_screen = Mock()
        screen.refresh_ui = lambda: None
        screen.map_screen = fill_state_defaults(type("MapStub", (MapDouble,), {
            "player_country": "A",
            "tactical_mode": False,
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [],
            "id_to_province": {1: origin, 2: destination},
            "invalidate_map_presentation_cache": lambda self, **_: None,
            "show_feedback": lambda self, _message: None,
        })())

        with (patch("screens.game.orders.map_input.resolve_map_mouse_gesture_conflict"),
              patch("screens.game.orders.pygame.mouse.get_pos",
                    return_value=(150, 150)),
              patch("screens.game.orders.queries.get_clicked_province",
                    return_value=destination)):
            screen.additional_events(
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(150, 150)))
            screen.additional_events(
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(150, 150)))

        self.assertEqual(gun["order"], {"type": "BOMBARD", "target_id": 2})
        screen.exit_screen.assert_not_called()
        self.assertIsNone(screen.map_screen.unit_selection_drag)
        self.assertFalse(screen._consume_bombard_target_release)

    def test_unit_hover_prefers_the_topmost_visible_stack(self):
        lower = {"rect": pygame.Rect(10, 10, 30, 30), "units": []}
        upper = {"rect": pygame.Rect(10, 10, 30, 30), "units": []}
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {"unit_hover_hitboxes": [lower, upper]})())

        self.assertIs(map_input._unit_stack_at(map_stub, (20, 20)), upper)
        self.assertIsNone(map_input._unit_stack_at(map_stub, (100, 100)))

    def test_tactical_country_selection_can_click_a_rendered_unit_box(self):
        unit = {"owner": "A", "type": "Infantry"}
        origin = province(1, [])
        origin["units"] = [unit]
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "unit_hover_hitboxes": [{
                "rect": pygame.Rect(10, 10, 20, 20),
                "province": origin,
                "units": [unit],
            }],
        })())

        with patch("screens.game.map_input.player_setup.select_tactical_unit") as select_unit:
            self.assertTrue(map_input._select_tactical_unit_stack(map_stub, (15, 15)))

        select_unit.assert_called_once_with(map_stub, origin, candidate_units=[unit])

    def test_short_right_click_orders_selected_units(self):
        unit = {"owner": "A", "type": "Infantry"}
        destination = province(2, [])
        calls = []
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "secondary_mode": "UNITS",
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [],
            "selected_unit_ids": {id(unit)},
            "can_select_map_units": lambda self: True,
            "selected_unit_records": lambda self: [(unit, province(1, []))],
            "issue_selected_move_orders": lambda self, dest, append=False: calls.append((dest, append)),
        })())

        with (patch("screens.game.map_input.queries.get_clicked_province", return_value=destination),
              patch("screens.game.map_input.pygame.key.get_mods", return_value=0)):
            self.assertTrue(map_input._handle_map_unit_selection(
                map_stub, pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(20, 20), button=3), False))
            self.assertTrue(map_input._handle_map_unit_selection(
                map_stub, pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(20, 20), button=3), False))

        self.assertEqual(calls, [(destination, False)])

    def test_left_drag_box_selects_unit_stacks(self):
        first = {"owner": "A", "type": "Infantry"}
        second = {"owner": "A", "type": "Infantry"}
        selected, opened = [], []
        origin = province(1, [])
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "secondary_mode": "UNITS",
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [
                {"rect": pygame.Rect(10, 10, 20, 20), "province": origin, "units": [first]},
                {"rect": pygame.Rect(50, 10, 20, 20), "province": origin, "units": [second]},
            ],
            "can_select_map_units": lambda self: True,
            "select_map_units": lambda self, units, additive=False: selected.extend(units),
            "open_orders_for_unit_stack": lambda self, prov, units: opened.append((prov, units)),
        })())

        with patch("screens.game.map_input.pygame.key.get_mods", return_value=0):
            self.assertTrue(map_input._handle_map_unit_selection(
                map_stub, pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(15, 15), button=1), False))
            self.assertTrue(map_input._handle_map_unit_selection(
                map_stub, pygame.event.Event(pygame.MOUSEMOTION, pos=(75, 35)), False))
            self.assertTrue(map_input._handle_map_unit_selection(
                map_stub, pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(75, 35), button=1), False))

        self.assertEqual(selected, [first, second])
        self.assertEqual(opened, [(origin, [first, second])])

    def test_left_click_on_a_member_of_a_group_focuses_it_and_opens_orders(self):
        unit = {"owner": "A", "type": "Infantry"}
        other = {"owner": "A", "type": "Infantry"}
        origin = province(1, [])
        other_origin = province(2, [])
        origin["units"] = [unit]
        other_origin["units"] = [other]
        map_stub = object.__new__(Map)
        map_stub.secondary_mode = "UNITS"
        map_stub.unit_selection_drag = None
        map_stub.unit_stack_hitboxes = [{
            "rect": pygame.Rect(10, 10, 20, 20),
            "province": origin, "units": [unit],
        }]
        map_stub.world.map_data = {"one": origin, "two": other_origin}
        map_stub.world.nation_data = {"A": {"at_war_with": []}}
        map_stub.session.player_country = "A"
        map_stub.session.mode = LOCAL_PLAY
        map_stub.session.selection_mode = False
        map_stub.session.viewing_ai_moves = map_stub.session.ai_is_thinking = False
        map_stub.session.tactical_mode = False
        map_stub.show_feedback = lambda _text: None
        opened = []
        map_stub.open_orders_for_unit_stack = lambda prov, units: opened.append((prov, units))
        map_stub.focus_camera_on_unit = focus = Mock()

        # Only a plain click with the setting on centers the camera. Shift-click keeps the group.
        for enabled, modifiers, selected, centers in (
                (True, 0, [unit], True), (False, 0, [unit], False), (True, pygame.KMOD_SHIFT, [unit, other], False)):
            with self.subTest(enabled=enabled, modifiers=modifiers):
                map_stub.selected_unit_ids = {id(unit), id(other)}
                opened.clear()
                focus.reset_mock()
                with (patch.object(c, "CENTER_ON_CLICKED_UNIT", enabled),
                      patch("screens.game.map_input.pygame.key.get_mods", return_value=modifiers)):
                    for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                        self.assertTrue(map_input._handle_map_unit_selection(
                            map_stub, pygame.event.Event(kind, pos=(15, 15), button=1), False))

                self.assertEqual([member for member, _province in map_stub.selected_unit_records()], selected)
                self.assertEqual(opened, [(origin, [unit])])
                if centers:
                    focus.assert_called_once_with(unit, origin)
                else:
                    focus.assert_not_called()

    def test_right_press_cancels_an_unfinished_left_drag_rectangle(self):
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "secondary_mode": "UNITS",
            "unit_selection_drag": {"start": (10, 10), "current": (80, 80)},
            "unit_stack_hitboxes": [],
            "selected_unit_ids": set(),
            "can_select_map_units": lambda self: True,
            "_ignore_right_until_release": False,
        })())

        map_input.resolve_map_mouse_gesture_conflict(
            map_stub, pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(20, 20), button=3))

        self.assertIsNone(map_stub.unit_selection_drag)
        self.assertTrue(map_stub._ignore_right_until_release)

    def test_middle_press_cancels_a_left_drag_without_selecting_on_release(self):
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "unit_selection_drag": {"start": (10, 10), "current": (80, 80)},
            "_ignore_left_until_release": False,
        })())

        map_input.resolve_map_mouse_gesture_conflict(
            map_stub, pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(20, 20), button=2))

        self.assertIsNone(map_stub.unit_selection_drag)
        self.assertTrue(map_stub._ignore_left_until_release)

        map_stub.secondary_mode = "UNITS"
        map_stub.can_select_map_units = lambda: True
        self.assertTrue(map_input._handle_map_unit_selection(
            map_stub, pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(40, 40), button=1), False))
        self.assertFalse(map_stub._ignore_left_until_release)

    def test_orders_map_click_returns_to_the_clicked_province_menu(self):
        screen = bare_orders_screen()
        screen.panel_rect = pygame.Rect(100, 100, 200, 200)
        screen.bombarding_unit_index = None
        screen.scroll.bar_drag = False
        screen.is_content_dragging = lambda _scroll=None: False
        screen.exit_screen = Mock()
        screen.return_to_province_menu = False
        screen.entered_from_combat_bubble = True
        screen.map_screen = fill_state_defaults(type("MapStub", (MapDouble,), {
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [],
        })())

        with (patch("screens.game.orders.map_input.resolve_map_mouse_gesture_conflict"),
              patch("screens.game.orders.map_input._select_map_province",
                    return_value=True) as select_province,
              patch("screens.game.orders.pygame.key.get_mods", return_value=0),
              patch("screens.game.orders.pygame.mouse.get_pos", return_value=(5, 5))):
            screen.additional_events(
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(5, 5), button=1))
            screen.additional_events(
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(5, 5), button=1))

        screen.exit_screen.assert_called_once_with()
        select_province.assert_called_once_with(screen.map_screen, (5, 5), navigate=False)
        self.assertTrue(screen.return_to_province_menu)
        self.assertFalse(screen.entered_from_combat_bubble)
        self.assertIsNone(screen.map_screen.unit_selection_drag)

    def test_orders_left_drag_can_begin_on_open_map_space(self):
        first = {"owner": "A", "type": "Infantry"}
        second = {"owner": "A", "type": "Infantry"}
        selected = []
        origin = province(1, [])
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [
                {"rect": pygame.Rect(20, 20, 20, 20), "province": origin, "units": [first]},
                {"rect": pygame.Rect(60, 20, 20, 20), "province": origin, "units": [second]},
            ],
            "unit_hover_hitboxes": [],
            "_ignore_left_until_release": False,
            "_ignore_right_until_release": False,
            "is_unit_selected": lambda self, unit: False,
            "select_map_units": lambda self, units, additive=False: selected.extend(units),
            "selected_unit_records": lambda self: [(unit, origin) for unit in selected],
        })())
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.panel_rect = pygame.Rect(100, 100, 200, 200)
        screen.scroll.bar_drag = False
        screen.is_content_dragging = lambda _scroll=None: False
        screen.selected_unit_index = None
        screen.read_only = False
        screen._replace_roster_with_selection = lambda: None
        screen.refresh_ui = lambda: None

        with (patch("screens.game.orders.pygame.key.get_mods", return_value=0),
              patch("screens.game.orders.pygame.mouse.get_pos", return_value=(5, 5))):
            screen.additional_events(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=(5, 5), button=1))
            screen.additional_events(pygame.event.Event(
                pygame.MOUSEMOTION, pos=(90, 50)))
            screen.additional_events(pygame.event.Event(
                pygame.MOUSEBUTTONUP, pos=(90, 50), button=1))

        self.assertEqual(selected, [first, second])

    def test_orders_stack_click_centers_unless_shift_is_held_or_the_setting_is_off(self):
        unit = {"owner": "A", "type": "Infantry"}
        origin = province(1, [])
        origin["units"] = [unit]
        focus = Mock()
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "unit_selection_drag": None,
            "unit_stack_hitboxes": [{
                "rect": pygame.Rect(10, 10, 20, 20),
                "province": origin,
                "units": [unit],
            }],
            "_ignore_left_until_release": False,
            "_ignore_right_until_release": False,
            "player_country": "A",
            "click_select_map_units": lambda self, _units, additive=False: True,
            "is_unit_selected": lambda self, candidate: candidate is unit,
            "selected_unit_records": lambda self: [(unit, origin)],
            "focus_camera_on_unit": focus,
        })())
        screen = bare_orders_screen()
        screen.map_screen = map_stub
        screen.panel_rect = pygame.Rect(100, 100, 200, 200)
        screen.scroll.bar_drag = False
        screen.is_content_dragging = lambda _scroll=None: False
        screen.bombarding_unit_index = None
        screen.refresh_ui = lambda: None

        for enabled, modifiers, centers in ((True, 0, True), (True, pygame.KMOD_SHIFT, False), (False, 0, False)):
            with self.subTest(enabled=enabled, modifiers=modifiers):
                focus.reset_mock()
                screen.target_province = None
                with (patch.object(c, "CENTER_ON_CLICKED_UNIT", enabled),
                      patch("screens.game.orders.pygame.key.get_mods", return_value=modifiers),
                      patch("screens.game.orders.pygame.mouse.get_pos", return_value=(15, 15))):
                    for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                        screen.additional_events(pygame.event.Event(kind, pos=(15, 15), button=1))

                self.assertIs(screen.target_province, origin)
                if centers:
                    focus.assert_called_once_with(unit, origin)
                else:
                    focus.assert_not_called()


class MapViewDefaultTests(unittest.TestCase):
    def test_play_view_defaults_keep_country_selection_presentation_separate(self):
        map_screen = object.__new__(Map)
        map_screen.secondary_modes = ["UNITS", "ECONOMY", "BLANK"]
        map_screen.secondary_mode = "BLANK"
        map_screen.show_country_names = True

        Map.set_play_view_defaults(map_screen)

        self.assertEqual(map_screen.secondary_mode, "UNITS")
        self.assertFalse(map_screen.show_country_names)

    def test_country_selection_defaults_show_names_without_unit_overlay(self):
        map_screen = object.__new__(Map)
        map_screen.secondary_modes = ["UNITS", "ECONOMY", "BLANK"]
        map_screen.secondary_mode = "BLANK"
        map_screen.show_country_names = False

        Map.set_country_selection_view_defaults(map_screen)

        self.assertEqual(map_screen.secondary_mode, "BLANK")
        self.assertTrue(map_screen.show_country_names)

    def test_tactical_view_defaults_show_units_without_country_names(self):
        map_screen = object.__new__(Map)
        map_screen.secondary_modes = ["UNITS", "ECONOMY", "BLANK"]
        map_screen.secondary_mode = "BLANK"
        map_screen.show_country_names = True

        Map.set_tactical_view_defaults(map_screen)

        self.assertEqual(map_screen.secondary_mode, "UNITS")
        self.assertFalse(map_screen.show_country_names)

    def test_confirming_a_country_applies_the_play_view_defaults(self):
        applied = []
        focused = []
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "pending_selection": "A",
            "active_players": [],
            "tactical_mode": False,
            "selected_province": None,
            "hovered_province": None,
            "hover_glow_surf": None,
            "num_players": 1,
            "set_play_view_defaults": lambda self: applied.append(True),
            "focus_camera_on_country": lambda self, country_id, animate=False: focused.append(
                (country_id, animate)),
            "show_feedback": lambda self, _message: None,
            "refresh_map_layers": lambda self, *_layers: None,
        })())

        with patch("screens.game.map_buttons.render_buttons"):
            player_setup.confirm_player_country(map_stub)

        self.assertEqual(map_stub.session.player_country, "A")
        self.assertFalse(map_stub.session.selection_mode)
        self.assertEqual(applied, [True])
        self.assertEqual(focused, [("A", True)])

    def test_confirming_a_tactical_unit_focuses_its_tile_instead_of_its_country(self):
        unit = {"type": "Fixture", "owner": "A", "_is_tactical_ghost": True}
        tile = {"center": (700, 300), "units": [unit]}
        map_stub = map_double(pending_selection="A", pending_unit=unit, selected_province=tile,
                                   active_players=[], num_players=1, tactical_mode=True,
                                   set_play_view_defaults=Mock(), focus_camera_on_position=Mock(),
                                   focus_camera_on_country=Mock(), show_feedback=Mock(), refresh_map_layers=Mock())
        with (patch.object(player_setup.queries, "get_unit_library", return_value={"Fixture": {}}),
              patch("screens.game.map_buttons.render_buttons")):
            player_setup.confirm_player_country(map_stub)
        map_stub.focus_camera_on_position.assert_called_once_with(tile["center"], animate=True)
        map_stub.focus_camera_on_country.assert_not_called()
        self.assertIs(map_stub.session.player_unit, unit)
        self.assertNotIn("_is_tactical_ghost", unit)
        self.assertIsNone(map_stub.selected_province)
        self.assertFalse(map_stub.session.selection_mode)

    def test_starting_spectator_applies_the_play_view_defaults(self):
        applied = []
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "active_players": [],
            "selection_mode": True,
            "pending_selection": None,
            "pending_unit": None,
            "selected_province": None,
            "hovered_province": None,
            "hover_glow_surf": None,
            "set_play_view_defaults": lambda self: applied.append(True),
            "show_feedback": lambda self, _message: None,
            "refresh_map_layers": lambda self, *_layers: None,
        })())

        with patch("screens.game.map_buttons.render_buttons"):
            player_setup.start_spectator(map_stub)

        self.assertEqual(map_stub.session.player_country, "Spectator")
        self.assertFalse(map_stub.session.selection_mode)
        self.assertEqual(applied, [True])

    def test_country_focus_uses_core_center_and_unit_visible_zoom(self):
        map_screen = object.__new__(Map)
        map_screen.world.map_data = {
            "first": {"owner": "A", "cores": ["A"], "center": (100, 100)},
            "second": {"owner": "A", "cores": ["A"], "center": (300, 200)},
        }
        map_screen.world.loop_map = False
        map_screen.world.map_w = 1000
        map_screen.min_zoom = 0.5
        map_screen.total_ui_h = 120
        map_screen.camera = type("CameraStub", (), {
            "zoom": 0.5,
            "target_zoom": 0.5,
            "pos": pygame.Vector2(),
            "target_pos": pygame.Vector2(),
            "tilt_factor": 1.0,
            "focus_animation": False,
        })()

        self.assertTrue(Map.focus_camera_on_country(map_screen, "A", animate=True))
        self.assertTrue(map_screen.camera.focus_animation)
        expected_zoom = overlay_renderer.ARMY_GROUP_ICON_MAX_ZOOM + 0.1
        self.assertEqual(map_screen.camera.target_zoom, expected_zoom)
        self.assertAlmostEqual(
            map_screen.camera.target_pos.x,
            200 - c.SCREEN_WIDTH / expected_zoom / 2,
        )
        self.assertAlmostEqual(
            map_screen.camera.target_pos.y,
            150 - (c.SCREEN_HEIGHT - map_screen.total_ui_h) / expected_zoom / 2,
        )

    def test_animated_focus_keeps_its_destination_while_zooming(self):
        camera = camera_handler.MapCamera(0.5)
        camera_handler.focus_camera_on_position(
            camera, (2500, 1500), c.SCREEN_WIDTH, c.SCREEN_HEIGHT,
            120, 2.1, animate=True)
        expected_target = pygame.Vector2(camera.target_pos)
        map_stub = fill_state_defaults(type("MapStub", (MapDouble,), {
            "loop_map": False,
            "map_w": 5000,
            "map_h": 5000,
            "top_ui_height": 60,
            "total_ui_h": 120,
            "selection_mode": False,
            "hide_raised_rect": False,
        })())

        camera.update(map_stub, c.SCREEN_HEIGHT)

        self.assertEqual(camera.target_pos, expected_target)
        self.assertGreater(camera.zoom, 0.5)
        self.assertLess(camera.zoom, camera.target_zoom)


if __name__ == "__main__":
    unittest.main()

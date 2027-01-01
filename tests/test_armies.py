"""Regression coverage for army state, permissions, input, and caches."""

import unittest
import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pygame

import data.constants as c
from data import queries
from data.queries import movement
from ui.rendering import army_markers, combat_bubbles, overlay_renderer, unit_boxes, unit_render_index
from ui.rendering import country_names
from ui.rendering import symbol_loader
from ui.navigation import screen_runner
from ui.panels import army_editor, army_panel, map_top_right_layout, minimap
from tests.stub_map_screen import state_owner, bare_orders_screen, map_double
from data.session_state import LOCAL_PLAY, MAP_EDITOR


class CountryMapCenterTests(unittest.TestCase):
    def test_country_name_transform_cache_reuses_settled_camera_pixels(self):
        map_screen = map_double(
            camera=SimpleNamespace(zoom=1.0, tilt_factor=1.0))
        source = pygame.Surface((40, 12), pygame.SRCALPHA)
        shadow = pygame.Surface((40, 12), pygame.SRCALPHA)
        blob = {"length": 100, "thickness": 100, "angle": 0}

        with patch.object(country_names.pygame.transform, "scale",
                          wraps=pygame.transform.scale) as scale:
            first = country_names._transformed_name_surfaces(
                map_screen, source, shadow, blob)
            second = country_names._transformed_name_surfaces(
                map_screen, source, shadow, blob)

        self.assertIs(first[0], second[0])
        self.assertIs(first[1], second[1])
        self.assertEqual(scale.call_count, 2)

        map_screen.camera.zoom = 1.5
        third = country_names._transformed_name_surfaces(
            map_screen, source, shadow, blob)
        self.assertIsNot(first[0], third[0])

    def test_core_tiles_define_country_center_before_owned_tiles(self):
        world = {
            "core_a": {"owner": "A", "cores": ["A"], "center": (20, 40)},
            "core_b": {"owner": "B", "cores": ["A"], "center": (80, 60)},
            "owned_not_core": {"owner": "A", "cores": [], "center": (400, 400)},
        }

        self.assertEqual(queries.get_country_map_center("A", world), (50, 50))

    def test_owned_tiles_are_used_when_country_has_no_cores(self):
        world = {
            "first": {"owner": "A", "cores": [], "center": (20, 40)},
            "second": {"owner": "A", "cores": [], "center": (80, 60)},
            "foreign": {"owner": "B", "cores": [], "center": (400, 400)},
        }

        self.assertEqual(queries.get_country_map_center("A", world), (50, 50))

    def test_looping_country_center_wraps_across_map_edges(self):
        world = {
            "west": {"owner": "A", "cores": ["A"], "center": (5, 40)},
            "east": {"owner": "A", "cores": ["A"], "center": (95, 60)},
        }

        self.assertEqual(queries.get_country_map_center("A", world, True, 100), (0, 50))


class ArmyQueryTests(unittest.TestCase):
    def setUp(self):
        self.first = {"id": 1, "owner": "A", "units": [
            {"owner": "A", "type": "Infantry"},
            {"owner": "A", "type": "Infantry"},
        ]}
        self.second = {"id": 2, "owner": "A", "units": [
            {"owner": "A", "type": "Tank"},
        ]}
        self.world = {"one": self.first, "two": self.second}
        self.countries = {"A": {"armies": []}, "B": {"armies": []}}

    def test_batched_routes_keep_shortest_path_ties_and_destination_order(self):
        provinces = {tile: {"id": tile, "neighbors": neighbors} for tile, neighbors in
                     ((1, [2, 10]), (2, [3, 4]), (10, [3]), (3, []), (4, []), (5, []))}
        destinations = [4, 3, 4, 1, 5, 99]
        expected = {4: [2, 4], 3: [10, 3], 1: []}
        with patch.object(movement, "unit_move_step_check") as prepare_check:
            can_move = prepare_check.return_value
            routes = movement.find_unit_move_paths_to_destinations(
                {}, provinces[1], destinations, provinces, {})
            self.assertEqual(can_move.call_count, 4)
            self.assertEqual(list(routes.items()), list(expected.items()))
            for target in destinations:
                self.assertEqual(movement.find_unit_move_path(
                    {}, provinces[1], target, provinces, {}), expected.get(target))

    def test_unassigned_contains_all_owned_unit_types_outside_real_armies(self):
        self.second["owner"] = "B"
        self.second["units"].extend([
            {"owner": "A", "type": "Biplane Fighter I"},
            {"owner": "A", "type": "Convoy (Infantry)"},
            {"owner": "B", "type": "Infantry"},
        ])
        queries.normalize_armies(self.countries, self.world)
        assigned = self.first["units"][0]
        queries.create_army("A", [assigned["unit_id"]], self.countries, self.world)
        before = copy.deepcopy(self.countries)

        unassigned = queries.get_unassigned_army("A", self.countries, self.world)

        expected = {unit["unit_id"] for province in self.world.values()
                    for unit in province["units"]
                    if unit["owner"] == "A" and unit is not assigned}
        self.assertEqual(set(unassigned["unit_ids"]), expected)
        self.assertEqual(unassigned["name"], "Unassigned")
        self.assertEqual(unassigned["symbol_color"], list(c.UNASSIGNED_ARMY_COLOR))
        self.assertEqual(unassigned["symbol"], "")
        self.assertIsNone(unassigned["custom_symbol"])
        self.assertEqual(unassigned["defense_area"], [])
        self.assertEqual(self.countries, before)
        for province in self.world.values():
            for unit in province["units"]:
                if unit["unit_id"] in expected:
                    self.assertIsNone(queries.army_for_unit(unit, self.countries))
                    self.assertIsNone(queries.army_color_for_unit(unit, self.countries))
        self.assertEqual(queries.group_units_by_army(
            [self.second["units"][0]], self.countries), [(None, [self.second["units"][0]])])

    def test_unassigned_rejects_every_army_mutation_and_target_orders(self):
        queries.normalize_armies(self.countries, self.world)
        unit_id = self.first["units"][0]["unit_id"]
        queries.create_army("A", [unit_id], self.countries, self.world)
        before = copy.deepcopy((self.countries, self.world))
        reserved = c.UNASSIGNED_ARMY_ID
        self.assertFalse(queries.assign_units_to_army(
            "A", reserved, [unit_id], self.countries, self.world))
        self.assertFalse(queries.disband_army("A", reserved, self.countries, self.world))
        self.assertFalse(queries.move_army("A", reserved, 1, self.countries, self.world))
        self.assertIsNone(queries.update_army_presentation(
            "A", reserved, "Changed", "", [1, 2, 3], 0, False, None,
            self.countries, self.world))
        self.assertIsNone(queries.set_army_defense_area(
            "A", reserved, [2], self.countries, self.world))
        map_stub = map_double(map_data=self.world, nation_data=self.countries)
        self.assertEqual(queries.queue_army_defense_orders(map_stub, "A", reserved), 0)
        self.assertEqual((self.countries, self.world), before)

    def test_saved_reserved_entry_does_not_claim_units_during_normalization(self):
        queries.ensure_unit_ids(self.world)
        unit_id = self.first["units"][0]["unit_id"]
        self.countries["A"]["armies"] = [
            {"id": c.UNASSIGNED_ARMY_ID, "name": "Forged", "unit_ids": [unit_id]},
            {"id": "real", "name": "Army 1", "unit_ids": [unit_id]},
        ]
        queries.normalize_armies(self.countries, self.world)
        self.assertEqual([army["id"] for army in self.countries["A"]["armies"]], ["real"])
        self.assertEqual(self.countries["A"]["armies"][0]["unit_ids"], [unit_id])

    def test_legacy_units_gain_ids_and_armies_are_exclusive(self):
        queries.normalize_armies(self.countries, self.world)
        ids = [unit["unit_id"] for province in self.world.values()
               for unit in province["units"]]
        self.assertEqual(len(set(ids)), 3)
        first_army = queries.create_army("A", ids[:2], self.countries, self.world)
        self.assertEqual(first_army["unit_ids"], ids[:2])
        self.assertTrue(queries.assign_units_to_army(
            "A", first_army["id"], [ids[2]], self.countries, self.world))
        first_army = self.countries["A"]["armies"][0]
        self.assertEqual(set(first_army["unit_ids"]), set(ids))
        self.assertTrue(queries.ungroup_units("A", [ids[1]], self.countries, self.world))
        first_army = self.countries["A"]["armies"][0]
        self.assertNotIn(ids[1], first_army["unit_ids"])
        self.assertTrue(queries.disband_army("A", first_army["id"], self.countries, self.world))
        self.assertEqual(self.countries["A"]["armies"], [])
        self.assertEqual(sum(len(p["units"]) for p in self.world.values()), 3)

    def test_normalization_drops_foreign_missing_and_empty_armies(self):
        queries.ensure_unit_ids(self.world)
        own_id = self.first["units"][0]["unit_id"]
        self.countries["A"]["armies"] = [
            {"id": "keep", "name": "Army 1", "unit_ids": [own_id, "missing"]},
            {"id": "bad", "name": "Army 2", "unit_ids": ["foreign"]},
        ]
        queries.normalize_armies(self.countries, self.world)
        self.assertEqual(self.countries["A"]["armies"], [
            {"id": "keep", "name": "Army 1", "unit_ids": [own_id],
             "symbol": "", "symbol_color": list(c.DEFAULT_ARMY_SYMBOL_COLOR),
             "symbol_rotation": c.DEFAULT_ARMY_SYMBOL_ROTATION,
             "symbol_flipped": c.DEFAULT_ARMY_SYMBOL_FLIPPED,
             "custom_symbol": None,
             "defense_area": []}])

    def test_normalization_discards_retired_frontline_fields(self):
        queries.ensure_unit_ids(self.world)
        unit_id = self.first["units"][0]["unit_id"]
        self.countries["A"]["armies"] = [{
            "id": "keep", "name": "Army 1", "unit_ids": [unit_id],
            "frontline_country": "B", "offensive_area": [self.second["id"]],
            "order_mode": "OFFENSIVE",
        }]

        queries.normalize_armies(self.countries, self.world)

        army = self.countries["A"]["armies"][0]
        self.assertNotIn("frontline_country", army)
        self.assertNotIn("offensive_area", army)
        self.assertNotIn("order_mode", army)

    def test_army_presentation_round_trips_and_invalid_legacy_art_is_removed(self):
        queries.normalize_armies(self.countries, self.world)
        unit_id = self.first["units"][0]["unit_id"]
        army = queries.create_army("A", [unit_id], self.countries, self.world)
        symbol = queries.army_symbol_choices()[0]
        custom_symbol = ([c.ARMY_CUSTOM_SYMBOL_RED + c.ARMY_CUSTOM_SYMBOL_EMPTY * 19]
                         + [c.ARMY_CUSTOM_SYMBOL_EMPTY * 20] * 19)
        updated = queries.update_army_presentation(
            "A", army["id"], "Northern Command", symbol, [12, 90, 230], 90,
            True, custom_symbol, self.countries, self.world)
        self.assertEqual(updated["name"], "Northern Command")
        self.assertEqual(updated["symbol"], "")
        self.assertEqual(updated["symbol_color"], [12, 90, 230])
        self.assertEqual(updated["symbol_rotation"], 90)
        self.assertTrue(updated["symbol_flipped"])
        self.assertEqual(updated["custom_symbol"], custom_symbol)
        updated["symbol"] = "No Longer Installed"
        updated["symbol_color"] = [999, 0, 0]
        updated["symbol_rotation"] = 45
        updated["symbol_flipped"] = "yes"
        updated["custom_symbol"] = ["invalid"]
        queries.normalize_armies(self.countries, self.world)
        normalized = self.countries["A"]["armies"][0]
        self.assertEqual(normalized["symbol"], "")
        self.assertEqual(normalized["symbol_color"], list(c.DEFAULT_ARMY_SYMBOL_COLOR))
        self.assertEqual(normalized["symbol_rotation"], c.DEFAULT_ARMY_SYMBOL_ROTATION)
        self.assertFalse(normalized["symbol_flipped"])
        self.assertIsNone(normalized["custom_symbol"])

    @patch("data.queries.random_army_symbol", return_value="Star")
    @patch("random.choice", return_value=(12, 90, 230))
    def test_new_army_uses_a_random_persistent_color_for_member_bands(
            self, choose_color, choose_symbol):
        queries.normalize_armies(self.countries, self.world)
        member, ungrouped = self.first["units"]
        army = queries.create_army("A", [member["unit_id"]], self.countries, self.world)

        choose_symbol.assert_called_once_with()
        choose_color.assert_called_once_with(c.ARMY_SYMBOL_COLOR_CHOICES)
        self.assertEqual(army["symbol"], "Star")
        self.assertEqual(army["symbol_color"], [12, 90, 230])
        self.assertFalse(army["symbol_flipped"])
        self.assertEqual(queries.army_color_for_unit(member, self.countries), (12, 90, 230))
        self.assertIsNone(queries.army_color_for_unit(ungrouped, self.countries))

    def test_map_stack_groups_each_army_and_keeps_ungrouped_units_together(self):
        queries.normalize_armies(self.countries, self.world)
        first, second = self.first["units"]
        third = self.second["units"][0]
        first_army = queries.create_army("A", [first["unit_id"]],
                                         self.countries, self.world)
        second_army = queries.create_army("A", [second["unit_id"]],
                                          self.countries, self.world)

        groups = queries.group_units_by_army([first, second, third], self.countries)

        self.assertEqual([(army.get("id") if army else None, members)
                          for army, members in groups], [
                              (first_army["id"], [first]),
                              (second_army["id"], [second]),
                              (None, [third]),
                          ])

    @patch("data.queries.army_symbol_choices", return_value=["Banner", "Crown"])
    @patch("random.choice", return_value="Crown")
    def test_random_army_symbol_chooses_only_installed_emblems(self, choose, choices):
        self.assertEqual(queries.random_army_symbol(), "Crown")
        choose.assert_called_once_with(["Banner", "Crown"])
        choices.assert_called_once_with()

    def test_orders_shows_unselected_peers_without_selecting_them(self):
        queries.normalize_armies(self.countries, self.world)
        first_unit, second_unit = self.first["units"]
        # The army's saved order is intentionally the reverse of its map
        # order, so a selected member proves it is not promoted to row one.
        queries.create_army("A", [second_unit["unit_id"], first_unit["unit_id"]],
                            self.countries, self.world)
        selected_ids = {first_unit["unit_id"]}
        map_stub = map_double(
            player_country="A", nation_data=self.countries, map_data=self.world,
            selected_unit_records=lambda: [(first_unit, self.first)])
        orders = bare_orders_screen()
        orders.map_screen = map_stub
        orders.target_province = self.first
        orders.read_only = False
        rows = orders._visible_rows()
        self.assertEqual([unit["unit_id"] for _key, unit, _province, _index in rows],
                         [second_unit["unit_id"], first_unit["unit_id"]])
        self.assertEqual(selected_ids, {first_unit["unit_id"]})

    def test_orders_heading_uses_the_selected_army_name_and_portrait(self):
        queries.normalize_armies(self.countries, self.world)
        first_unit, second_unit = self.first["units"]
        army = queries.create_army(
            "A", [first_unit["unit_id"], second_unit["unit_id"]],
            self.countries, self.world)
        army["name"] = "Northern Command"
        orders = bare_orders_screen()
        orders.map_screen = map_double(nation_data=self.countries)

        title, portrait = orders._panel_heading([first_unit])
        self.assertIn(army["name"], title)
        self.assertIsNone(portrait)
        army["general"] = {"name": "Mira Hale", "portrait_data": queries.encode_rgba_to_b64(bytes(16), (2, 2))}
        for selected in ([first_unit], [first_unit, second_unit]):
            title, portrait = orders._panel_heading(selected)
            self.assertIn(army["name"], title)
            self.assertIsInstance(portrait, pygame.Surface)
        self.assertEqual(orders._panel_heading([first_unit, self.second["units"][0]]), orders._panel_heading([]))

    def test_army_order_is_player_managed_and_persistent(self):
        queries.normalize_armies(self.countries, self.world)
        first_id = self.first["units"][0]["unit_id"]
        second_id = self.second["units"][0]["unit_id"]
        first_army = queries.create_army("A", [first_id], self.countries, self.world)
        second_army = queries.create_army("A", [second_id], self.countries, self.world)
        self.assertTrue(queries.move_army("A", second_army["id"], -1,
                                          self.countries, self.world))
        self.assertEqual([army["id"] for army in self.countries["A"]["armies"]],
                         [second_army["id"], first_army["id"]])
        self.assertFalse(queries.move_army("A", second_army["id"], -1,
                                           self.countries, self.world))

    def test_defense_area_queues_routes_now_and_only_returns_idle_units_later(self):
        self.first["neighbors"] = [self.second["id"]]
        self.second["neighbors"] = [self.first["id"]]
        queries.normalize_armies(self.countries, self.world)
        unit = self.first["units"][0]
        army = queries.create_army("A", [unit["unit_id"]], self.countries, self.world)
        saved = queries.set_army_defense_area(
            "A", army["id"], [self.second["id"], self.second["id"], 999],
            self.countries, self.world)
        self.assertEqual(saved["defense_area"], [self.second["id"]])

        map_ref = map_double(
            nation_data=self.countries, map_data=self.world,
            id_to_province={province["id"]: province for province in self.world.values()},
            _units_with_move_order_this_turn=set())
        self.assertEqual(queries.queue_army_defense_orders(map_ref, "A", army["id"]), 1)
        self.assertEqual(unit["order"], {"type": "MOVE", "path": [self.second["id"]]})

        # A submitted route must not be replaced after its resolution, even if
        # movement stopped before reaching the area.  An idle later turn may.
        unit.pop("order")
        map_ref.session._units_with_move_order_this_turn = {id(unit)}
        self.assertEqual(queries.queue_idle_army_defense_orders(map_ref), 0)
        self.assertNotIn("order", unit)
        self.assertEqual(queries.queue_idle_army_defense_orders(map_ref), 1)
        self.assertEqual(unit["order"]["path"], [self.second["id"]])

    def test_defense_area_fills_gaps_before_balancing_reinforcements(self):
        third = {"id": 3, "owner": "A", "units": [], "neighbors": [1, 2]}
        fourth = {"id": 4, "owner": "A", "units": [], "neighbors": [1, 2]}
        self.first["neighbors"] = [third["id"], fourth["id"]]
        self.second["neighbors"] = [third["id"], fourth["id"]]
        self.world.update({"three": third, "four": fourth})
        queries.normalize_armies(self.countries, self.world)
        members = self.first["units"] + self.second["units"]
        army = queries.create_army(
            "A", [unit["unit_id"] for unit in members], self.countries, self.world)
        queries.set_army_defense_area(
            "A", army["id"], [third["id"], fourth["id"]], self.countries, self.world)
        map_ref = map_double(
            nation_data=self.countries, map_data=self.world,
            id_to_province={province["id"]: province for province in self.world.values()})

        self.assertEqual(queries.queue_army_defense_orders(map_ref, "A", army["id"]), 3)
        destinations = [unit["order"]["path"][-1] for unit in members]
        self.assertEqual(set(destinations), {third["id"], fourth["id"]})
        self.assertLessEqual(abs(destinations.count(third["id"])
                                 - destinations.count(fourth["id"])), 1)

class ArmyControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.font.init()

    def _open_name_editor(self, map_stub, army):
        with patch.object(army_editor.screen_runner, "_run_pygame_sub_screen") as launch:
            army_editor.open_army_editor(map_stub, army)
        map_stub.army_modal = launch.call_args.args[1]

    def _editor_event(self, map_stub, event):
        map_stub.army_modal.handle_events([event])
        map_stub.army_modal.update()

    def _click(self, map_stub, text):
        button = next(element for element in map_stub.army_modal.elements if element.text == text)
        for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            self._editor_event(map_stub, pygame.event.Event(event_type, pos=button.rect.center, button=1))

    def _name_editor_map(self):
        pygame.display.init()
        army = {"id": "army", "name": "Army 1", "unit_ids": []}
        map_stub = map_double(player_country="A", nation_data={"A": {"armies": [army]}},
                                   map_data={})
        self._open_name_editor(map_stub, army)
        return map_stub

    def _focus_name(self, map_stub):
        self._editor_event(map_stub, pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=map_stub.army_modal.army_name.rect.center))
        self.assertTrue(map_stub.army_modal.army_name.active)

    def test_general_tab_keeps_army_draft_and_saves_both_tabs(self):
        game = self._name_editor_map()
        army = game.world.nation_data["A"]["armies"][0]
        unit = {"unit_id": "member", "owner": "A", "type": "Fixture"}
        game.world.map_data["home"] = {"id": 1, "owner": "A", "units": [unit]}
        army["unit_ids"] = [unit["unit_id"]]
        game.show_feedback = Mock()
        game.invalidate_map_presentation_cache = Mock()
        editor = game.army_modal

        self._focus_name(game)
        self._editor_event(game, pygame.event.Event(pygame.KEYDOWN, key=pygame.K_x, mod=0, unicode="x"))
        self._click(game, "General")
        with patch.object(c, "PORTRAIT_SIZE", (4, 4)):
            for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                self._editor_event(game, pygame.event.Event(event_type, pos=editor.canvas_rect.center, button=1))
            portrait = editor.draft["general_portrait"]
            self.assertEqual(portrait.get_at((0, 0)).a, 0)
            self.assertEqual(portrait.get_at((2, 2)).a, 255)
            editor.undo()
            self.assertIsNone(editor.draft["general_portrait"])
            editor.redo()
            with patch.object(army_editor.dialogs, "show_warning") as show_warning:
                self._editor_event(game, pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, mod=0))
            show_warning.assert_called_once()
            self.assertEqual(show_warning.call_args.kwargs["opening_sound"], "info")
            game.show_feedback.assert_not_called()
            self.assertFalse(editor.done)
            editor.general_name.set_text("Mira Hale")
            self._click(game, "Army")
            self._click(game, "General")
            self.assertEqual(editor.general_name.text, "Mira Hale")
            self.assertEqual(army["name"], "Army 1")
            self.assertNotIn("general", army)
            self._editor_event(game, pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, mod=0))
            self.assertTrue(editor.done)
            queries.normalize_armies(game.world.nation_data, game.world.map_data)

        saved = game.world.nation_data["A"]["armies"][0]
        self.assertEqual(saved["name"], "Army 1x")
        self.assertEqual(saved["general"], {"name": "Mira Hale", "portrait_data": queries.encode_surf_to_b64(portrait)})
        self.assertEqual(saved["unit_ids"], ["member"])

    def test_imported_general_portrait_keeps_transparent_pixels(self):
        from tests import app_harness

        app_harness.boot()
        game = self._name_editor_map()
        source = pygame.Surface((2, 2), pygame.SRCALPHA)
        source.set_at((1, 1), (90, 60, 30, 128))
        with patch.object(c, "PORTRAIT_SIZE", source.get_size()), patch.object(pygame.image, "load", return_value=source):
            game.army_modal.load_portrait("fixture.png")
        portrait = game.army_modal.draft["general_portrait"]
        self.assertEqual(portrait.get_at((0, 0)).a, 0)
        self.assertEqual(portrait.get_at((1, 1)), (90, 60, 30, 128))
        self.assertEqual(game.army_modal.general_name.text, "fixture")

    def test_general_portrait_exports_the_current_draft_as_png(self):
        from tests import app_harness

        app_harness.boot()
        game = self._name_editor_map()
        editor = game.army_modal
        editor.select_tab("General")
        self.assertTrue(editor.export_portrait_button.disabled)
        source = pygame.Surface((2, 2), pygame.SRCALPHA)
        source.set_at((1, 1), (90, 60, 30, 128))
        with patch.object(c, "PORTRAIT_SIZE", source.get_size()), patch.object(pygame.image, "load", return_value=source):
            editor.load_portrait("Mira Hale.png")
        editor.update()
        self.assertFalse(editor.export_portrait_button.disabled)

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "Mira Hale.png"

            def choose_destination(default_path, on_ready, **_kwargs):
                self.assertEqual(Path(default_path).name, target.name)
                on_ready(str(target), False)

            with (patch.object(army_editor.file_exchange, "choose_save_destination", side_effect=choose_destination),
                  patch.object(army_editor.file_exchange.dialogs, "show_success")):
                editor.export_portrait_button.callback()

            self.assertTrue(target.read_bytes().startswith(queries.PNG_SIGNATURE))
            exported = pygame.image.load(target)
            self.assertEqual(exported.get_at((0, 0)).a, 0)
            self.assertEqual(exported.get_at((1, 1)), (90, 60, 30, 128))
        self.assertNotIn("general", game.world.nation_data["A"]["armies"][0])

    def test_general_name_follows_the_portrait_until_renamed(self):
        game = self._name_editor_map()
        army = game.world.nation_data["A"]["armies"][0]
        unit = {"unit_id": "member", "owner": "A", "type": "Fixture"}
        game.world.map_data["home"] = {"id": 1, "owner": "A", "units": [unit]}
        army["unit_ids"] = [unit["unit_id"]]
        game.show_feedback = Mock()
        source = pygame.Surface((2, 2), pygame.SRCALPHA)
        editor = game.army_modal
        with (patch.object(c, "PORTRAIT_SIZE", source.get_size()),
              patch.object(army_editor.pixel_art, "load_canvas_image", return_value=source)):
            editor.load_portrait("Mira Hale.png")
            self.assertEqual(editor.general_name.text, "Mira Hale")
            editor.load_portrait("Ren Ward.png")
            self.assertEqual(editor.general_name.text, "Ren Ward")
            editor.undo()
            self.assertEqual(editor.general_name.text, "Mira Hale")
            editor.redo()
            self.assertEqual(editor.general_name.text, "Ren Ward")
            editor.save()
            self.assertTrue(editor.done)
            saved = game.world.nation_data["A"]["armies"][0]
            self.assertEqual(saved["general"]["portrait_name"], "Ren Ward")

            self._open_name_editor(game, saved)
            editor = game.army_modal
            editor.load_portrait("Alex Gibson.png")
            self.assertEqual(editor.general_name.text, "Alex Gibson")
            editor.general_name.set_text("My General")
            editor.load_portrait("Sam Noble.png")
            self.assertEqual(editor.general_name.text, "My General")
            editor.undo()
            self.assertEqual(editor.general_name.text, "My General")

    def test_canceling_the_general_tab_discards_removal(self):
        game = self._name_editor_map()
        army = game.world.nation_data["A"]["armies"][0]
        army["general"] = {"name": "Mira Hale"}
        self._open_name_editor(game, army)
        editor = game.army_modal
        next(el for el in editor.elements if el.text == "General").callback()
        next(el for el in editor.elements if el.text == "Remove General").callback()
        self.assertEqual(editor.general_name.text, "")
        editor.handle_back_key()
        self.assertEqual(army["general"], {"name": "Mira Hale"})

    def test_army_name_requires_focus_for_typing_and_clipboard_shortcuts(self):
        map_stub = self._name_editor_map()
        self.assertFalse(map_stub.army_modal.army_name.active)
        keys = ((pygame.K_x, 0, "x"), (pygame.K_BACKSPACE, 0, ""),
                (pygame.K_a, pygame.KMOD_CTRL, "a"), (pygame.K_c, pygame.KMOD_CTRL, "c"),
                (pygame.K_v, pygame.KMOD_CTRL, "v"), (pygame.K_INSERT, pygame.KMOD_SHIFT, ""),
                (pygame.K_a, pygame.KMOD_GUI, "a"), (pygame.K_c, pygame.KMOD_GUI, "c"),
                (pygame.K_v, pygame.KMOD_GUI, "v"))
        with patch("ui.widgets.ui_elements._clipboard_text") as paste, \
                patch("ui.widgets.ui_elements._copy_to_clipboard") as copy:
            for key, modifiers, text in keys:
                with self.subTest(key=key, modifiers=modifiers):
                    self._editor_event(map_stub, pygame.event.Event(
                        pygame.KEYDOWN, key=key, mod=modifiers, unicode=text))
                    self.assertEqual(map_stub.army_modal.draft["name"], "Army 1")
        paste.assert_not_called()
        copy.assert_not_called()

    def test_name_focus_tracks_clicks_without_changing_the_saved_army(self):
        map_stub = self._name_editor_map()
        self._focus_name(map_stub)
        self._editor_event(map_stub, pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_x, mod=0, unicode="x"))
        self.assertEqual(map_stub.army_modal.draft["name"], "Army 1x")
        self.assertEqual(map_stub.world.nation_data["A"]["armies"][0]["name"], "Army 1")

        self._click(map_stub, "Flip")
        self.assertTrue(map_stub.army_modal.draft["symbol_flipped"])
        self.assertFalse(map_stub.army_modal.army_name.active)
        self._editor_event(map_stub, pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_BACKSPACE, mod=0, unicode=""))
        self.assertEqual(map_stub.army_modal.draft["name"], "Army 1x")

        self._focus_name(map_stub)
        self._editor_event(map_stub, pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=(-1, -1)))
        self.assertFalse(map_stub.army_modal.army_name.active)

    def test_reopening_army_editor_requires_another_name_click(self):
        map_stub = self._name_editor_map()
        self._focus_name(map_stub)
        map_stub.army_modal.handle_back_key()
        self._open_name_editor(map_stub, map_stub.world.nation_data["A"]["armies"][0])
        self.assertFalse(map_stub.army_modal.army_name.active)

    def test_enter_and_escape_keep_editor_shortcuts_with_or_without_name_focus(self):
        for focused in (False, True):
            for key in (pygame.K_RETURN, pygame.K_ESCAPE):
                with self.subTest(focused=focused, key=key):
                    map_stub = self._name_editor_map()
                    if focused:
                        self._focus_name(map_stub)
                    with patch.object(map_stub.army_modal, "save") as save:
                        self._editor_event(map_stub, pygame.event.Event(
                            pygame.KEYDOWN, key=key, mod=0, unicode=""))
                    if key == pygame.K_RETURN:
                        save.assert_called_once_with()
                    else:
                        save.assert_not_called()
                        self.assertTrue(map_stub.army_modal.done)

    def test_army_name_editor_accepts_clipboard_shortcuts(self):
        for key, modifiers in ((pygame.K_v, pygame.KMOD_CTRL),
                               (pygame.K_v, pygame.KMOD_GUI),
                               (pygame.K_INSERT, pygame.KMOD_SHIFT)):
            with self.subTest(key=key, modifiers=modifiers):
                map_stub = self._name_editor_map()
                self._focus_name(map_stub)
                paste = pygame.event.Event(pygame.KEYDOWN, key=key, mod=modifiers, unicode="")
                with patch("ui.widgets.ui_elements._clipboard_text", return_value=" Northern\nCommand"), \
                     patch("ui.widgets.ui_elements.pygame.key.get_mods", return_value=0):
                    self._editor_event(map_stub, paste)
                self.assertEqual(map_stub.army_modal.draft["name"], "Army 1 NorthernCommand")
                self.assertEqual(map_stub.world.nation_data["A"]["armies"][0]["name"], "Army 1")

    def test_army_name_editor_limits_pasted_text(self):
        map_stub = self._name_editor_map()
        self._focus_name(map_stub)
        paste = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_v,
                                   mod=pygame.KMOD_CTRL, unicode="")
        with patch("ui.widgets.ui_elements._clipboard_text", return_value="x" * 100), \
             patch("ui.widgets.ui_elements.pygame.key.get_mods", return_value=0):
            self._editor_event(map_stub, paste)
        self.assertEqual(map_stub.army_modal.draft["name"], "Army 1" + "x" * (80 - len("Army 1")))

    def test_army_name_editor_copies_the_selected_name(self):
        for modifiers in (pygame.KMOD_CTRL, pygame.KMOD_GUI):
            with self.subTest(modifiers=modifiers):
                map_stub = self._name_editor_map()
                self._focus_name(map_stub)
                with patch("ui.widgets.ui_elements._copy_to_clipboard", return_value=True) as clipboard:
                    for key, text in ((pygame.K_a, "a"), (pygame.K_c, "c")):
                        self._editor_event(map_stub, pygame.event.Event(pygame.KEYDOWN, key=key, mod=modifiers, unicode=text))
                clipboard.assert_called_once_with("Army 1")
                self.assertEqual(map_stub.army_modal.draft["name"], "Army 1")

    def test_undo_in_the_general_tab_belongs_to_the_field_or_the_portrait(self):
        map_stub = self._name_editor_map()
        editor = map_stub.army_modal
        editor.select_tab("General")
        undo = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, mod=pygame.KMOD_CTRL, unicode="")
        editor.general_name.active = True
        self._editor_event(map_stub, pygame.event.Event(pygame.KEYDOWN, key=pygame.K_x, mod=0, unicode="x"))
        with patch.object(editor, "undo") as undo_portrait:
            self._editor_event(map_stub, undo)
            undo_portrait.assert_not_called()
            self.assertEqual(map_stub.army_modal.draft["general_name"], "")
            editor.general_name.active = False
            self._editor_event(map_stub, undo)
            undo_portrait.assert_called_once_with()

    def test_army_flip_button_updates_the_editor_draft(self):
        army = {"id": "army", "name": "Army 1", "unit_ids": ["unit"],
                "symbol": "", "symbol_color": [210, 70, 70],
                "symbol_rotation": 0, "symbol_flipped": False,
                "custom_symbol": None}
        map_stub = map_double(player_country="A", nation_data={"A": {"armies": [army]}},
                                   map_data={})
        self._open_name_editor(map_stub, army)
        self._click(map_stub, "Flip")
        self.assertTrue(map_stub.army_modal.draft["symbol_flipped"])

    def test_custom_emblem_cache_separates_requested_colors(self):
        size = c.ARMY_CUSTOM_SYMBOL_SIZE
        custom_symbol = [
            c.ARMY_CUSTOM_SYMBOL_RED + c.ARMY_CUSTOM_SYMBOL_BLACK
            + c.ARMY_CUSTOM_SYMBOL_EMPTY * (size - 2),
            *([c.ARMY_CUSTOM_SYMBOL_EMPTY * size] * (size - 1)),
        ]
        first = symbol_loader.get_custom_army_symbol(custom_symbol, size, (25, 120, 225))
        repeated = symbol_loader.get_custom_army_symbol(custom_symbol, size, (25, 120, 225))
        other = symbol_loader.get_custom_army_symbol(custom_symbol, size, (230, 45, 35))
        self.assertIs(first, repeated)
        self.assertIsNot(first, other)
    def test_back_closes_army_name_editor_before_its_parent_screen(self):
        army = {"id": "army", "name": "Army 1", "unit_ids": ["unit"],
                "symbol": "", "symbol_color": [210, 70, 70],
                "symbol_rotation": 0, "symbol_flipped": False,
                "custom_symbol": None}
        map_stub = map_double(player_country="A", nation_data={"A": {"armies": [army]}},
                                   map_data={})
        self._open_name_editor(map_stub, army)

        map_stub.army_modal.handle_back_key()
        self.assertTrue(map_stub.army_modal.done)

    def test_custom_emblem_back_restores_the_army_draft(self):
        from tests import app_harness
        from ui.navigation import modal_stack

        app_harness.boot()
        army = {"id": "army", "name": "Army 1", "unit_ids": []}
        game = map_double(player_country="A", nation_data={"A": {"armies": [army]}}, map_data={})
        army_editor.open_army_editor(game, army)
        editor = modal_stack.active()
        self.addCleanup(lambda: modal_stack.pop() if modal_stack.active() is editor else None)
        self.assertIsNone(editor.screen.touch_map_at((0, 0)))
        editor.screen.draft["name"] = "Draft Name"
        editor.screen.draw_custom_emblem()
        emblem = modal_stack.active()
        self.addCleanup(lambda: modal_stack.pop() if modal_stack.active() is emblem else None)
        emblem.screen.canvas.set_at((3, 4), c.COLOR_BLACK)
        emblem.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE)])
        emblem.update()
        self.assertIs(modal_stack.active(), editor)
        self.assertIsNone(editor.screen.draft["custom_symbol"])
        self.assertEqual(editor.screen.draft["name"], "Draft Name")
        self.assertEqual(army["name"], "Army 1")

    def test_custom_emblem_strokes_undo_and_done(self):
        game, used = self._name_editor_map(), []
        editor = army_editor.CustomEmblemEditor(game, None, used.append)
        self.assertIsNone(editor.rows())

        def stroke():
            for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                editor.handle_events([pygame.event.Event(event_type, pos=editor.canvas_rect.center, button=1)])

        stroke()
        red = editor.rows()
        self.assertEqual("".join(red).count(c.ARMY_CUSTOM_SYMBOL_RED), 1)
        editor.brush_color = c.COLOR_BLACK
        stroke()
        self.assertEqual("".join(editor.rows()).count(c.ARMY_CUSTOM_SYMBOL_BLACK), 1)
        editor.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, mod=pygame.KMOD_CTRL)])
        self.assertEqual(editor.rows(), red)
        editor._clear()
        self.assertIsNone(editor.rows())
        editor.undo()
        editor.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, mod=0)])
        self.assertTrue(editor.done)
        self.assertEqual(used, [red])
        self.assertEqual(army_editor.CustomEmblemEditor(game, red, used.append).rows(), red)

    def test_color_sliders_change_only_their_channel(self):
        game = self._name_editor_map()
        editor = game.army_modal
        before = list(editor.draft["symbol_color"])
        red = next(element for element in editor.elements if element.text == "Red")
        red.callback(1.0)
        self.assertEqual(editor.draft["symbol_color"], [255, *before[1:]])

    def test_map_army_bands_show_each_player_member_but_never_foreign_members(self):
        first = {"owner": "A", "unit_id": "first"}
        second = {"owner": "A", "unit_id": "second"}
        foreign = {"owner": "B", "unit_id": "foreign"}
        countries = {
            "A": {"armies": [
                {"id": "one", "unit_ids": ["first"], "symbol_color": [220, 60, 70]},
                {"id": "two", "unit_ids": ["second"], "symbol_color": [50, 140, 230]},
            ]},
            "B": {"armies": [
                {"id": "other", "unit_ids": ["foreign"], "symbol_color": [70, 190, 100]},
            ]},
        }
        surface = pygame.Surface((100, 100))
        surface.fill((0, 0, 0))
        box = pygame.Rect(40, 30, 40, 20)

        band_left = unit_boxes.draw_army_unit_bands(
            surface, [first, second], "A", "A", countries, box, box.width)
        self.assertLess(band_left, box.left)

        foreign_surface = pygame.Surface((100, 100))
        foreign_surface.fill((0, 0, 0))
        self.assertEqual(unit_boxes.draw_army_unit_bands(
            foreign_surface, [foreign], "B", "A", countries, box, box.width), box.left)
        self.assertEqual(foreign_surface.get_at((box.left - 3, box.centery))[:3], (0, 0, 0))

    def test_map_renders_armies_as_distinct_stacks_with_one_emblem_each(self):
        first = {"owner": "A", "unit_id": "first", "type": "Infantry"}
        second = {"owner": "A", "unit_id": "second", "type": "Infantry"}
        third = {"owner": "A", "unit_id": "third", "type": "Tank"}
        first_army = {"id": "one", "unit_ids": ["first", "second"],
                       "symbol": "Star", "symbol_color": [220, 60, 70]}
        second_army = {"id": "two", "unit_ids": ["third"],
                        "symbol": "Crown", "symbol_color": [50, 140, 230]}
        nation_data = {"A": {"armies": [first_army, second_army]}}
        map_screen = map_double(
            camera=SimpleNamespace(zoom=4, tilt_factor=1), player_country="A",
            nation_data=nation_data, country_colors={"A": (220, 60, 70)},
            tactical_mode=False, player_unit=None, hovered_unit_stack=None,
            unit_hover_hitboxes=[], unit_stack_hitboxes=[],
            unit_selection_drag=None, is_unit_selected=lambda _unit: False)
        province = {"units": [first, second, third]}
        map_screen.world.map_data = {"one": province}
        surface = pygame.Surface((200, 200), pygame.SRCALPHA)

        with (patch.object(unit_boxes, "unit_box",
                           side_effect=lambda *_args, **kwargs: pygame.Surface(
                               kwargs.get("size", _args[4]), pygame.SRCALPHA)) as boxes,
              patch.object(unit_boxes, "draw_army_unit_bands",
                           side_effect=lambda _surface, _units, _owner, _player,
                                              _countries, box, _width, army=None: box.left),
              patch.object(unit_boxes, "draw_army_emblem") as emblems):
            overlay_renderer.draw_unit_icon(
                map_screen, surface, 100, 100, province, units_are_visible=True)

        self.assertEqual([call.args[2] for call in boxes.call_args_list], [2, 1])
        self.assertEqual([call.args[1]["id"] for call in emblems.call_args_list],
                         ["one", "two"])
        self.assertEqual([stack["units"] for stack in map_screen.unit_stack_hitboxes],
                         [[first, second], [third]])

    def test_map_splits_selected_members_from_their_unselected_stack_mates(self):
        first_tile_units = [{"owner": "A", "unit_id": f"first-{index}",
                             "type": "Infantry"} for index in range(9)]
        second_tile_units = [{"owner": "A", "unit_id": f"second-{index}",
                              "type": "Infantry"} for index in range(6)]
        selected_ids = {unit["unit_id"] for unit in first_tile_units[:5]}
        selected_ids.update(unit["unit_id"] for unit in second_tile_units[:3])
        map_screen = map_double(
            camera=SimpleNamespace(zoom=4, tilt_factor=1), player_country="A",
            nation_data={"A": {"armies": []}}, country_colors={"A": (220, 60, 70)},
            tactical_mode=False, player_unit=None, hovered_unit_stack=None,
            unit_hover_hitboxes=[], unit_stack_hitboxes=[], unit_selection_drag=None,
            is_unit_selected=lambda unit: unit["unit_id"] in selected_ids)
        surface = pygame.Surface((200, 200), pygame.SRCALPHA)
        first_province = {"units": first_tile_units}
        second_province = {"units": second_tile_units}
        map_screen.world.map_data = {"one": first_province, "two": second_province}

        with (patch.object(unit_boxes, "unit_box",
                           side_effect=lambda *_args, **kwargs: pygame.Surface(
                               kwargs.get("size", _args[4]), pygame.SRCALPHA)) as boxes,
              patch.object(unit_boxes, "draw_army_unit_bands",
                           side_effect=lambda _surface, _units, _owner, _player,
                                              _countries, box, _width, army=None: box.left),
              patch.object(unit_boxes, "draw_army_emblem")):
            overlay_renderer.draw_unit_icon(
                map_screen, surface, 50, 50, first_province,
                units_are_visible=True)
            overlay_renderer.draw_unit_icon(
                map_screen, surface, 150, 50, second_province,
                units_are_visible=True)

        self.assertEqual([call.args[2] for call in boxes.call_args_list], [5, 4, 3, 3])
        self.assertEqual(
            [{unit["unit_id"] for unit in stack["units"]}
             for stack in map_screen.unit_stack_hitboxes],
            [selected_ids.intersection(unit["unit_id"] for unit in first_tile_units),
             {unit["unit_id"] for unit in first_tile_units[5:]},
             selected_ids.intersection(unit["unit_id"] for unit in second_tile_units),
             {unit["unit_id"] for unit in second_tile_units[3:]}])

    def test_zoomed_out_map_compresses_an_army_to_one_average_position_icon(self):
        first = {"owner": "A", "unit_id": "first", "type": "Infantry"}
        second = {"owner": "A", "unit_id": "second", "type": "Tank"}
        army = {"id": "one", "unit_ids": ["first", "second"], "symbol": "Star"}
        first_province = {"center": (20, 20), "units": [first]}
        second_province = {"center": (80, 40), "units": [second]}
        map_screen = map_double(
            camera=SimpleNamespace(zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM,
                                   tilt_factor=1),
            player_country="A", nation_data={"A": {"armies": [army]}},
            map_data={"first": first_province, "second": second_province},
            map_w=100, loop_map=False,
            country_colors={"A": (220, 60, 70)}, tactical_mode=False,
            player_unit=None, hovered_unit_stack=None, unit_hover_hitboxes=[],
            unit_stack_hitboxes=[], unit_selection_drag=None,
            is_unit_selected=lambda _unit: False)
        surface = pygame.Surface((200, 200), pygame.SRCALPHA)

        with (patch.object(army_markers, "compact_army_group_icon",
                           return_value=pygame.Surface((20, 20), pygame.SRCALPHA)) as icons,
              patch.object(queries, "world_to_screen", side_effect=lambda center, *_args:
                           center)):
            groups = army_markers.compact_army_groups(map_screen, set())
            army_markers.draw_compact_army_groups(map_screen, surface, groups)
            map_screen.is_unit_selected = lambda unit: unit is first
            partial_groups = army_markers.compact_army_groups(map_screen, set())

        self.assertEqual([call.args[0]["id"] for call in icons.call_args_list], ["one", "one"])
        self.assertEqual(icons.call_args_list[0].args[4],
                         unit_boxes.unit_box_size(map_screen)[:2])
        self.assertEqual(groups[0]["center"], (50, 30))
        self.assertEqual([stack["units"] for stack in map_screen.unit_stack_hitboxes],
                         [[first, second]])
        self.assertEqual(partial_groups[0]["units"], [second])
        self.assertEqual(partial_groups[0]["center"], (50, 30))

    def test_army_group_zoom_hides_partial_fog_unit_markers(self):
        map_screen = map_double(
            camera=SimpleNamespace(
                zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM,
                tilt_factor=1),
            tactical_mode=False, player_country="A", nation_data={})
        surface = pygame.Surface((100, 100), pygame.SRCALPHA)
        unit = {"owner": "B", "type": "Infantry"}

        with patch.object(unit_boxes, "unknown_box") as unknown:
            overlay_renderer.draw_unit_icon(
                map_screen, surface, 50, 50, {"units": [unit]},
                is_partial=True, units=[unit], units_are_visible=True)

        unknown.assert_not_called()

        map_screen.camera.zoom = army_markers.ARMY_GROUP_ICON_MAX_ZOOM + 0.1
        with patch.object(unit_boxes, "unknown_box",
                          return_value=pygame.Surface((10, 10), pygame.SRCALPHA)) as unknown:
            overlay_renderer.draw_unit_icon(
                map_screen, surface, 50, 50, {"units": [unit]},
                is_partial=True, units=[unit], units_are_visible=True)

        unknown.assert_called_once()

        map_screen.is_unit_selected = lambda _unit: True
        self.assertEqual(army_markers.compact_army_groups(map_screen, set()), [])

    def test_strategic_zoom_groups_unorganized_and_foreign_units_by_visible_area(self):
        organized = {"owner": "A", "unit_id": "organized", "type": "Infantry"}
        unorganized_one = {"owner": "A", "unit_id": "unorganized-one", "type": "Infantry"}
        unorganized_two = {"owner": "A", "unit_id": "unorganized-two", "type": "Tank"}
        foreign = {"owner": "B", "unit_id": "foreign", "type": "Infantry"}
        province = {"id": 1, "center": (20, 20), "units": [
            organized, unorganized_one, foreign]}
        nearby_province = {"id": 2, "center": (50, 20), "units": [unorganized_two]}
        map_screen = map_double(
            camera=SimpleNamespace(zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM,
                                   tilt_factor=1),
            player_country="A", nation_data={"A": {"armies": [
                {"id": "one", "unit_ids": ["organized"]}]}, "B": {}},
            map_data={"province": province, "nearby": nearby_province},
            map_w=100, loop_map=False,
            country_colors={"A": (220, 60, 70), "B": (70, 120, 220)})

        self.assertEqual(unit_render_index.index_for(map_screen).army_unit_object_ids(map_screen), {id(organized)})

        marker = pygame.Surface((20, 20), pygame.SRCALPHA)
        with patch.object(army_markers, "compact_army_group_icon", return_value=marker):
            groups = army_markers.compact_area_unit_groups(
                map_screen, set(), {id(organized)})

        self.assertEqual([group["units"] for group in groups], [
            [unorganized_one, unorganized_two], [foreign]])
        self.assertEqual(groups[0]["presentation_id"], ("area", "A", 1))
        self.assertEqual(groups[0]["center"], (35, 20))
        self.assertEqual(groups[1]["center"], (20, 20))

        map_screen.camera.zoom = 0.5
        with patch.object(army_markers, "compact_army_group_icon", return_value=marker):
            zoomed_out_groups = army_markers.compact_area_unit_groups(
                map_screen, set(), {id(organized)})
        self.assertEqual(
            [(group["units"], group["center"]) for group in zoomed_out_groups],
            [(group["units"], group["center"]) for group in groups])

        map_screen.visible_provinces = set()
        self.assertEqual(army_markers.compact_area_unit_groups(
            map_screen, set(), {id(organized)}), [])

    def test_strategic_zoom_keeps_a_selected_unorganized_local_stack_expanded(self):
        selected_unit = {"owner": "A", "unit_id": "selected", "type": "Infantry"}
        other_local = {"owner": "A", "unit_id": "other", "type": "Tank"}
        foreign = {"owner": "B", "unit_id": "foreign", "type": "Infantry"}
        map_screen = map_double(
            camera=SimpleNamespace(zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM,
                                   tilt_factor=1),
            player_country="A", nation_data={"A": {"armies": []}, "B": {}},
            map_data={"province": {"id": 1, "center": (20, 20), "units": [
                selected_unit, other_local, foreign]}}, map_w=100, loop_map=False,
            country_colors={"A": (220, 60, 70), "B": (70, 120, 220)},
            is_unit_selected=lambda unit: unit is selected_unit)

        marker = pygame.Surface((20, 20), pygame.SRCALPHA)
        with patch.object(army_markers, "compact_army_group_icon", return_value=marker):
            groups = army_markers.compact_area_unit_groups(map_screen, set(), set())

        self.assertEqual([group["units"] for group in groups], [[foreign]])

    def test_tactical_zoom_never_compacts_units(self):
        local = {"owner": "A", "unit_id": "local", "type": "Infantry"}
        foreign = {"owner": "B", "unit_id": "foreign", "type": "Infantry"}
        map_screen = map_double(
            camera=SimpleNamespace(zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM),
            player_country="A", nation_data={"A": {"armies": []}, "B": {}},
            map_data={"province": {"units": [local, foreign]}}, tactical_mode=True)

        self.assertFalse(army_markers.uses_compact_army_icons(map_screen))

    def test_tactical_country_name_cache_follows_selection_and_toggle(self):
        surface = pygame.Surface((100, 100))

        for selection_mode, show_names, expected_calls in ((True, True, 0), (True, False, 0), (False, False, 0), (False, True, 1)):
            with self.subTest(selection_mode=selection_mode, show_names=show_names):
                map_screen = map_double(show_country_names=show_names, tactical_mode=True, selection_mode=selection_mode, nation_data={}, country_text_blobs=[], core_text_blobs=[], base_layer="POLITICAL")
                with patch.object(country_names.fonts, "get") as get_font:
                    country_names.draw_country_names(map_screen, surface)

                self.assertEqual(get_font.call_count, expected_calls)

    def test_army_group_transition_moves_units_to_the_average_marker(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"center": (20, 20), "units": [first]}
        second_province = {"center": (80, 40), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100)
        desired = [{"army": {"id": "one"}, "units": [first, second],
                    "province": first_province, "center": (50, 30),
                    "icon": pygame.Surface((20, 20), pygame.SRCALPHA)}]
        transition_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)
        halfway_ms = transition_ms // 2

        with patch.object(pygame.time, "get_ticks", side_effect=[
                0, halfway_ms, transition_ms + 1, transition_ms + 1,
                transition_ms + 1 + halfway_ms]):
            groups, moving, suppressed = army_markers.army_group_presentation(
                map_screen, desired, set())
            halfway_groups, halfway_moving, _suppressed = (
                army_markers.army_group_presentation(map_screen, desired, set()))
            _finished_groups, finished_moving, _suppressed = (
                army_markers.army_group_presentation(map_screen, desired, set()))
            expanding_groups, expanding_moving, _suppressed = (
                army_markers.army_group_presentation(map_screen, [], set()))
            halfway_expanding_groups, halfway_expanding_moving, _suppressed = (
                army_markers.army_group_presentation(map_screen, [], set()))

        self.assertEqual(suppressed, {id(first), id(second)})
        self.assertEqual([record["position"] for record in moving], [(20, 20), (80, 40)])
        self.assertEqual([record["position"] for record in halfway_moving],
                         [(35, 25), (65, 35)])
        self.assertEqual(groups[0]["alpha"], 0)
        self.assertEqual(halfway_groups[0]["alpha"], 128)
        self.assertEqual(finished_moving, [])
        self.assertEqual([record["position"] for record in expanding_moving],
                         [(50, 30), (50, 30)])
        self.assertEqual([record["position"] for record in halfway_expanding_moving],
                         [(35, 25), (65, 35)])
        self.assertEqual(expanding_groups[0]["alpha"], 255)
        self.assertEqual(halfway_expanding_groups[0]["alpha"], 128)

    def test_marker_that_returns_while_it_opens_animates_again_the_next_time(self):
        unit = {"unit_id": "first"}
        province = {"center": (20, 20), "units": [unit]}
        map_screen = map_double(map_data={"first": province}, loop_map=False, map_w=100)
        desired = [{"army": {"id": "one"}, "units": [unit], "province": province, "center": (50, 30),
                    "icon": pygame.Surface((20, 20), pygame.SRCALPHA)}]
        step = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000) + 1
        with patch.object(pygame.time, "get_ticks", side_effect=[0, step, step, step + 1, 5 * step]):
            for groups in (desired, desired, [], desired):
                army_markers.army_group_presentation(map_screen, groups, set())
            self.assertFalse(army_markers.transitions_are_running(map_screen))
            _groups, moving, _suppressed = army_markers.army_group_presentation(map_screen, [], set())
        self.assertEqual([record["position"] for record in moving], [(50, 30)])

    def test_disabling_army_group_animations_switches_markers_immediately(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"center": (20, 20), "units": [first]}
        second_province = {"center": (80, 40), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100,
            army_group_transition_states={"stale": {"phase": "compress"}})
        desired = [{"army": {"id": "one"}, "units": [first, second],
                    "province": first_province, "center": (50, 30),
                    "icon": pygame.Surface((20, 20), pygame.SRCALPHA)}]
        previous_setting = c.ARMY_GROUP_ANIMATIONS
        self.addCleanup(setattr, c, "ARMY_GROUP_ANIMATIONS", previous_setting)
        c.ARMY_GROUP_ANIMATIONS = False

        with patch.object(pygame.time, "get_ticks") as get_ticks:
            groups, moving, suppressed = army_markers.army_group_presentation(
                map_screen, desired, set())

        self.assertEqual(groups, desired)
        self.assertEqual(moving, [])
        self.assertEqual(suppressed, {id(first), id(second)})
        self.assertEqual(map_screen.army_group_transition_states, {})
        get_ticks.assert_not_called()

    def test_nearby_unit_area_uses_the_same_compression_animation(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"id": 1, "center": (20, 20), "units": [first]}
        second_province = {"id": 2, "center": (50, 20), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100)
        desired = [{"army": None, "presentation_id": ("area", "A", 1),
                    "units": [first, second], "province": first_province,
                    "center": (35, 20),
                    "icon": pygame.Surface((20, 20), pygame.SRCALPHA)}]
        transition_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)
        halfway_ms = transition_ms // 2

        with patch.object(pygame.time, "get_ticks", side_effect=[0, halfway_ms]):
            groups, moving, suppressed = army_markers.army_group_presentation(
                map_screen, desired, set())
            halfway_groups, halfway_moving, _suppressed = (
                army_markers.army_group_presentation(map_screen, desired, set()))

        self.assertEqual(suppressed, {id(first), id(second)})
        self.assertEqual(groups[0]["alpha"], 0)
        self.assertEqual([record["position"] for record in moving], [(20, 20), (50, 20)])
        self.assertEqual(halfway_groups[0]["alpha"], 128)
        self.assertEqual([record["position"] for record in halfway_moving],
                         [(27.5, 20), (42.5, 20)])

    def test_nearby_area_member_changes_restart_its_animation_without_departures(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"id": 1, "center": (20, 20), "units": [first]}
        second_province = {"id": 2, "center": (50, 20), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100)
        icon = pygame.Surface((20, 20), pygame.SRCALPHA)
        combined_area = [{"army": None, "presentation_id": ("area", "A", 1),
                          "units": [first, second], "province": first_province,
                          "center": (35, 20), "icon": icon}]
        remaining_area = [{"army": None, "presentation_id": ("area", "A", 1),
                           "units": [first], "province": first_province,
                           "center": (20, 20), "icon": icon}]
        transition_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)

        with patch.object(pygame.time, "get_ticks", side_effect=[
                0, transition_ms + 1, transition_ms + 1]):
            army_markers.army_group_presentation(map_screen, combined_area, set())
            army_markers.army_group_presentation(map_screen, combined_area, set())
            _groups, moving, suppressed = army_markers.army_group_presentation(
                map_screen, remaining_area, set())

        self.assertEqual(suppressed, {id(first)})
        self.assertEqual([record["unit"] for record in moving], [first])

    def test_deleted_army_departure_is_discarded_before_its_transition_draws(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"center": (20, 20), "units": [first]}
        second_province = {"center": (80, 40), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100)
        icon = pygame.Surface((20, 20), pygame.SRCALPHA)
        combined_group = [{"army": {"id": "one"}, "units": [first, second],
                           "province": first_province, "center": (50, 30),
                           "icon": icon}]
        first_only_group = [{"army": {"id": "one"}, "units": [first],
                             "province": first_province, "center": (50, 30),
                             "icon": icon}]
        transition_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)

        with patch.object(pygame.time, "get_ticks", side_effect=[
                0, transition_ms + 1, transition_ms + 1, transition_ms + 2]):
            army_markers.army_group_presentation(map_screen, combined_group, set())
            army_markers.army_group_presentation(map_screen, combined_group, set())
            army_markers.army_group_presentation(map_screen, first_only_group, set())
            second_province["units"].remove(second)
            map_screen._presentation_cache_revision += 1
            _groups, moving, _suppressed = army_markers.army_group_presentation(
                map_screen, first_only_group, set())

        self.assertNotIn(second, [record["unit"] for record in moving])

    def test_selecting_one_member_only_animates_that_member_out_of_marker(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"center": (20, 20), "units": [first]}
        second_province = {"center": (80, 40), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100)
        icon = pygame.Surface((20, 20), pygame.SRCALPHA)
        combined_group = [{"army": {"id": "one"}, "units": [first, second],
                           "province": first_province, "center": (50, 30),
                           "icon": icon}]
        remaining_group = [{"army": {"id": "one"}, "units": [second],
                            "province": second_province, "center": (80, 40),
                            "icon": icon}]
        transition_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)
        halfway_ms = transition_ms // 2

        with patch.object(pygame.time, "get_ticks", side_effect=[
                0, transition_ms + 1, transition_ms + 1,
                transition_ms + 1 + halfway_ms]):
            army_markers.army_group_presentation(map_screen, combined_group, set())
            army_markers.army_group_presentation(map_screen, combined_group, set())
            groups, moving, suppressed = army_markers.army_group_presentation(
                map_screen, remaining_group, set())
            _groups, halfway_moving, _suppressed = army_markers.army_group_presentation(
                map_screen, remaining_group, set())

        self.assertEqual(groups[0]["units"], [second])
        self.assertEqual(groups[0].get("alpha", 255), 255)
        self.assertEqual(suppressed, {id(first), id(second)})
        self.assertEqual([record["unit"] for record in moving], [first])
        self.assertEqual([record["position"] for record in moving], [(50, 30)])
        self.assertEqual([record["unit"] for record in halfway_moving], [first])
        self.assertEqual([record["position"] for record in halfway_moving], [(35, 25)])

    def test_switching_selected_member_only_animates_the_new_selection(self):
        first = {"unit_id": "first"}
        second = {"unit_id": "second"}
        first_province = {"center": (20, 20), "units": [first]}
        second_province = {"center": (80, 40), "units": [second]}
        map_screen = map_double(
            map_data={"first": first_province, "second": second_province},
            loop_map=False, map_w=100)
        icon = pygame.Surface((20, 20), pygame.SRCALPHA)
        combined_group = [{"army": {"id": "one"}, "units": [first, second],
                           "province": first_province, "center": (50, 30),
                           "icon": icon}]
        first_selected = [{"army": {"id": "one"}, "units": [second],
                           "province": first_province, "center": (50, 30),
                           "icon": icon}]
        second_selected = [{"army": {"id": "one"}, "units": [first],
                            "province": first_province, "center": (50, 30),
                            "icon": icon}]
        transition_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)
        halfway_ms = transition_ms // 2

        with patch.object(pygame.time, "get_ticks", side_effect=[
                0, transition_ms + 1, transition_ms + 1,
                transition_ms + 1, transition_ms + 1 + halfway_ms]):
            army_markers.army_group_presentation(map_screen, combined_group, set())
            army_markers.army_group_presentation(map_screen, combined_group, set())
            army_markers.army_group_presentation(map_screen, first_selected, set())
            army_markers.army_group_presentation(map_screen, second_selected, set())
            groups, moving, suppressed = army_markers.army_group_presentation(
                map_screen, second_selected, set())

        self.assertEqual(groups[0]["center"], (50, 30))
        self.assertEqual(suppressed, {id(first), id(second)})
        self.assertEqual([record["unit"] for record in moving], [second])
        self.assertEqual([record["position"] for record in moving], [(65, 35)])

    def test_overlay_hides_every_compacted_army_member_from_its_provinces(self):
        first = {"owner": "A", "unit_id": "first", "type": "Infantry"}
        second = {"owner": "A", "unit_id": "second", "type": "Tank"}
        army = {"id": "one", "unit_ids": ["first", "second"], "symbol": "Star"}
        first_province = {"id": 1, "center": (20, 20), "units": [first]}
        second_province = {"id": 2, "center": (80, 40), "units": [second]}
        map_screen = map_double(
            secondary_mode="UNITS", visible_provinces=None,
            camera=SimpleNamespace(zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM,
                                   tilt_factor=1),
            player_country="A", nation_data={"A": {"armies": [army]}},
            map_data={"first": first_province, "second": second_province},
            map_w=100, loop_map=False, country_colors={"A": (220, 60, 70)},
            hovered_unit_stack=None, unit_hover_hitboxes=[], unit_stack_hitboxes=[],
            unit_selection_drag=None, is_unit_selected=lambda _unit: False)
        surface = pygame.Surface((200, 200), pygame.SRCALPHA)

        with (patch.object(combat_bubbles, "combat_bubble_records", return_value=[]),
              patch.object(army_markers, "compact_army_group_icon",
                           return_value=pygame.Surface((20, 20), pygame.SRCALPHA)),
              patch.object(queries, "world_to_screen", side_effect=lambda center, *_args:
                           center),
              patch.object(overlay_renderer, "draw_unit_icon") as unit_stacks,
              patch.object(army_markers, "draw_compact_army_groups") as groups):
            overlay_renderer.draw_overlay_content(map_screen, surface)

        self.assertEqual([call.kwargs["units"] for call in unit_stacks.call_args_list],
                         [[first], [second]])
        self.assertEqual(groups.call_args.args[2][0]["units"], [first, second])
        self.assertEqual(map_screen.compact_army_unit_object_ids, {id(first), id(second)})

    def test_orders_tray_creates_armies_and_right_click_assigns_selection(self):
        world = {
            "one": {"id": 1, "owner": "A", "units": [
                {"owner": "A", "type": "Infantry"},
                {"owner": "A", "type": "Tank"},
            ]},
        }
        countries = {"A": {"armies": []}}
        queries.normalize_armies(countries, world)
        first_id, second_id = [unit["unit_id"] for unit in world["one"]["units"]]
        army = queries.create_army("A", [first_id], countries, world)
        selected_ids = [second_id]
        map_stub = map_double(
            player_country="A", nation_data=countries, map_data=world,
            selected_province=world["one"], army_panel_visible_in_orders=True,
            selection_mode=False, mode=LOCAL_PLAY, tactical_mode=False, map_w=1000, map_h=500,
            selected_map_unit_ids=lambda: selected_ids,
            can_select_map_units=lambda: True,
            assign_selection_to_army=lambda army_id: queries.assign_units_to_army(
                "A", army_id, selected_ids, countries, world),
            create_army_from_selection=lambda: queries.create_army(
                "A", selected_ids, countries, world),
            select_army=lambda *_args, **_kwargs: True,
        )
        def assign_selection(army_id):
            queries.assign_units_to_army("A", army_id, selected_ids, countries, world)
            army_panel.prepare(map_stub)
        map_stub.assign_selection_to_army = assign_selection
        army_panel.prepare(map_stub)
        orders = SimpleNamespace(read_only=False, battle_screen=None, refresh_ui=Mock())
        tray, armies = army_panel._layout(map_stub, show_create=True)
        army_index = next(index for index, item in enumerate(armies) if item["id"] == army["id"])
        card = map_top_right_layout.card_rect(tray, army_index, map_stub.scroll_state("army_panel").value)
        army_panel.handle_event(
            map_stub, pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=3, pos=card.center),
            orders_screen=orders)
        self.assertEqual(set(countries["A"]["armies"][0]["unit_ids"]), {first_id, second_id})
        orders.refresh_ui.assert_called_once()
        self.assertTrue(army_panel.handle_event(
            map_stub, pygame.event.Event(pygame.MOUSEBUTTONUP, button=3, pos=card.center),
            orders_screen=orders))
        self.assertFalse(map_stub._army_tray_right_click_active)

        selected_ids[:] = [first_id]
        tray, armies = army_panel._layout(map_stub, show_create=True)
        create = army_panel._create_rect(tray, armies, map_stub.scroll_state("army_panel").value)
        army_panel.handle_event(
            map_stub, pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=create.center),
            orders_screen=orders)
        self.assertEqual(len(countries["A"]["armies"]), 2)

    def test_province_view_hides_the_army_tray_until_orders_open(self):
        map_ref = map_double(mode=LOCAL_PLAY, selected_province=None,
                                  selection_mode=False,
                                  player_country="A", tactical_mode=False,
                                  map_w=1000, map_h=500)
        self.assertTrue(army_panel._visible(map_ref))
        map_ref.selected_province = {"id": 1}
        self.assertFalse(army_panel._visible(map_ref))
        map_ref.army_panel_visible_in_orders = True
        self.assertTrue(army_panel._visible(map_ref))

    def test_the_turn_loading_screen_hides_the_army_tray(self):
        """The loading screen covers the map, so the tray must neither draw
        nor take clicks while the turn is processed."""
        map_ref = map_double(mode=LOCAL_PLAY, selected_province=None,
                             selection_mode=False,
                             player_country="A", tactical_mode=False,
                             map_w=1000, map_h=500)
        self.assertTrue(army_panel._visible(map_ref))
        for flag in ("ai_is_thinking", "is_refreshing"):
            with self.subTest(flag=flag):
                setattr(state_owner(map_ref, flag), flag, True)
                self.assertFalse(army_panel._visible(map_ref))
                setattr(state_owner(map_ref, flag), flag, False)

class UnassignedArmyPanelTests(unittest.TestCase):
    def setUp(self):
        self.show_unclaimed = patch.object(c, "SHOW_UNCLAIMED", True)
        self.show_unclaimed.start()
        self.addCleanup(self.show_unclaimed.stop)
        self.world = {"home": {"id": 1, "owner": "A", "units": [
            {"owner": "A", "type": "Infantry"},
            {"owner": "A", "type": "Tank"},
        ]}}
        self.countries = {"A": {"armies": []}}
        self.map = map_double(
            player_country="A", nation_data=self.countries, map_data=self.world,
            selected_province=None, selection_mode=False, mode=LOCAL_PLAY,
            tactical_mode=False, map_w=1000, map_h=500,
            selected_map_unit_ids=lambda: [], can_select_map_units=lambda: True,
            select_army=Mock(), show_feedback=Mock(),
            assign_selection_to_army=Mock())
        army_panel.prepare(self.map)
        self.ids = [unit["unit_id"] for unit in self.world["home"]["units"]]

    def test_show_unclaimed_only_controls_the_fixed_card_and_updates_immediately(self):
        army = queries.create_army("A", [self.ids[0]], self.countries, self.world)
        army_panel.prepare(self.map)
        cached = self.map.unassigned_army_card
        before = copy.deepcopy((self.countries, self.world))
        orders = SimpleNamespace(read_only=False, battle_screen=None)
        with patch.object(queries, "get_unassigned_army", side_effect=AssertionError("frame scan")):
            for context in (None, orders):
                c.apply_runtime_settings({"show_unclaimed": False})
                self.assertEqual(army_panel._armies(self.map, context), [army])
                c.apply_runtime_settings({"show_unclaimed": True})
                self.assertEqual(army_panel._armies(self.map, context), [cached, army])
        self.assertEqual((self.countries, self.world), before)
        self.assertIs(self.map.unassigned_army_card, cached)

    def test_fixed_entry_hides_only_when_no_owned_units_are_unassigned(self):
        self.assertEqual([army["id"] for army in army_panel._armies(self.map)],
                         [c.UNASSIGNED_ARMY_ID])
        army = queries.create_army("A", self.ids, self.countries, self.world)
        army_panel.prepare(self.map)
        self.assertEqual(army_panel._armies(self.map), [army])

        queries.ungroup_units("A", [self.ids[0]], self.countries, self.world)
        army_panel.prepare(self.map)
        self.assertEqual(army_panel._armies(self.map)[0]["unit_ids"], [self.ids[0]])
        queries.assign_units_to_army("A", army["id"], self.ids, self.countries, self.world)
        self.world["home"]["units"].append({"owner": "A", "type": "Infantry"})
        army_panel.prepare(self.map)
        new_id = self.world["home"]["units"][-1]["unit_id"]
        self.assertEqual(army_panel._armies(self.map)[0]["unit_ids"], [new_id])

        queries.disband_army("A", army["id"], self.countries, self.world)
        army_panel.prepare(self.map)
        self.assertEqual(set(army_panel._armies(self.map)[0]["unit_ids"]),
                         {*self.ids, new_id})
        self.world["home"]["units"].clear()
        army_panel.prepare(self.map)
        self.assertEqual(army_panel._armies(self.map), [])

    def test_commanded_puppet_division_can_be_selected_and_added_from_unassigned(self):
        from screens.game.map import Map

        countries = self.map.world.nation_data
        map_data = self.map.world.map_data
        countries["A"]["puppets"] = ["P"]
        countries["P"] = {"master": "A", "puppet_type": c.PUPPET_TYPE_INTEGRATED}
        division = {"owner": "P", "unit_id": "attached", "type": "Fixture"}
        map_data["home"]["units"].append(division)
        self.assertIsNotNone(queries.create_army("P", ["attached"], countries, map_data))
        army = queries.create_army("A", self.ids, countries, map_data)
        division["puppet_commander"] = "A"
        queries.normalize_armies(countries, map_data)
        army_panel.prepare(self.map)

        with patch.object(c, "SHOW_UNCLAIMED", False):
            self.assertEqual([item["id"] for item in army_panel._armies(self.map)], [army["id"]])
        card, _army = army_panel._armies(self.map)
        self.assertEqual(card["unit_ids"], ["attached"])
        self.assertEqual(queries.get_armies("P", countries), [])
        self.map.select_map_units = Mock()
        self.map.refresh_ui = Mock()
        self.map.focus_camera_on_army = Mock()
        self.assertTrue(Map.select_army(self.map, card["id"], open_orders=False))
        self.map.select_map_units.assert_called_once_with([division])
        self.map.army_panel_visible_in_orders = True
        self.map.selected_unit_records = lambda: [(division, map_data["home"])]
        self.map.selected_map_unit_ids = lambda: Map.selected_map_unit_ids(self.map)
        self.map.invalidate_map_presentation_cache = lambda **_: army_panel.prepare(self.map)
        self.assertTrue(Map.assign_selection_to_army(self.map, army["id"]))
        self.assertEqual(queries.army_for_unit(division, countries)["id"], army["id"])
        self.assertEqual(army_panel._armies(self.map), queries.get_armies("A", countries))

        division.pop("puppet_commander")
        queries.normalize_armies(countries, map_data)
        self.assertEqual(queries.get_armies("A", countries)[0]["unit_ids"], self.ids)
        self.assertEqual(queries.get_unassigned_army("P", countries, map_data)["unit_ids"], ["attached"])

    def test_virtual_card_has_no_editor_target_reorder_or_delete_controls(self):
        tray, _armies = army_panel._layout(self.map)
        card = map_top_right_layout.card_rect(tray, 0, self.map.scroll_state("army_panel").value)
        for control in (army_panel._edit_rect, army_panel._close_rect,
                        army_panel._move_up_rect, army_panel._move_down_rect,
                        army_panel._target_area_rect):
            with self.subTest(control=control.__name__):
                event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                           pos=control(card).center)
                with (patch.object(queries, "disband_army") as disband,
                      patch.object(queries, "move_army") as move,
                      patch.object(army_panel, "open_army_editor") as edit,
                      patch.object(army_panel, "_open_target_area") as target):
                    self.assertTrue(army_panel.handle_event(self.map, event))
                disband.assert_not_called()
                move.assert_not_called()
                edit.assert_not_called()
                target.assert_not_called()
        self.map.select_army.assert_called_with(c.UNASSIGNED_ARMY_ID, open_orders=True)
        with patch.object(screen_runner, "_run_pygame_sub_screen") as launch:
            army_editor.open_army_editor(self.map, self.map.unassigned_army_card)
            army_panel._open_target_area(self.map, self.map.unassigned_army_card)
        launch.assert_not_called()

        orders = SimpleNamespace(read_only=False, battle_screen=None, refresh_ui=Mock())
        self.map.selected_map_unit_ids = lambda: self.ids
        self.assertTrue(army_panel.handle_event(self.map, pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=3, pos=card.center), orders))
        self.map.assign_selection_to_army.assert_not_called()
        self.assertTrue(army_panel.handle_event(self.map, pygame.event.Event(
            pygame.MOUSEBUTTONUP, button=3, pos=card.center), orders))

    def test_virtual_card_uses_cached_members_and_has_no_mutation_controls(self):
        pygame.font.init()
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        font = pygame.font.Font(None, 18)
        self.map.selected_map_unit_ids = lambda: self.ids
        with (patch.object(army_panel.fonts, "get", return_value=font),
              patch.object(queries, "get_unassigned_army", side_effect=AssertionError("frame scan")),
              patch.object(army_panel, "draw_emblem") as emblem,
              patch.object(army_panel, "_edit_rect") as edit,
              patch.object(army_panel, "_close_rect") as close,
              patch.object(army_panel, "_target_area_rect") as target,
              patch.object(army_panel, "_move_up_rect") as move):
            army_panel.draw(self.map, surface)
            army_panel.draw(self.map, surface)
        for control in (emblem, edit, close, target, move):
            control.assert_not_called()

    def test_unassigned_stays_first_after_real_armies_move_or_are_deleted(self):
        self.world["home"]["units"].append({"owner": "A", "type": "Infantry"})
        first = queries.create_army("A", [self.ids[0]], self.countries, self.world)
        second = queries.create_army("A", [self.ids[1]], self.countries, self.world)
        queries.move_army("A", second["id"], -1, self.countries, self.world)
        army_panel.prepare(self.map)
        self.assertEqual([army["id"] for army in army_panel._armies(self.map)],
                         [c.UNASSIGNED_ARMY_ID, second["id"], first["id"]])
        tray, armies = army_panel._layout(self.map)
        card = map_top_right_layout.card_rect(tray, len(armies) - 1,
                                             self.map.scroll_state("army_panel").value)
        self.assertTrue(army_panel.handle_event(self.map, pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=army_panel._close_rect(card).center)))
        self.assertEqual([army["id"] for army in army_panel._armies(self.map)],
                         [c.UNASSIGNED_ARMY_ID, second["id"]])
        self.assertIn(self.ids[0], army_panel._armies(self.map)[0]["unit_ids"])

    def test_selecting_unassigned_selects_its_current_units_and_checks_permissions(self):
        from screens.game.map import Map
        queries.create_army("A", [self.ids[0]], self.countries, self.world)
        self.map.select_map_units = Mock()
        self.map.refresh_ui = Mock()
        self.map.focus_camera_on_army = Mock()
        self.map.change_state = Mock()
        with patch("ui.panels.sidebar_info.prepare_unit_roster"):
            self.assertTrue(Map.select_army(self.map, c.UNASSIGNED_ARMY_ID))
        self.map.select_map_units.assert_called_once_with([self.world["home"]["units"][1]])
        self.map.change_state.assert_called_once_with("ORDERS")
        self.map.can_select_map_units = lambda: False
        self.map.select_map_units.reset_mock()
        self.assertFalse(Map.select_army(self.map, c.UNASSIGNED_ARMY_ID))
        self.map.select_map_units.assert_not_called()

    def test_cached_unassigned_members_are_private_to_the_prepared_player(self):
        self.countries["B"] = {"armies": []}
        self.world["home"]["units"].append({"owner": "B", "type": "Infantry"})
        self.map.session.player_country = "B"
        self.assertEqual(army_panel._armies(self.map), [])
        army_panel.prepare(self.map)
        self.assertEqual(army_panel._armies(self.map)[0]["unit_ids"],
                         [self.world["home"]["units"][-1]["unit_id"]])
        for field, value in (("player_country", "Spectator"), ("mode", MAP_EDITOR),
                             ("tactical_mode", True), ("selection_mode", True)):
            original = getattr(state_owner(self.map, field), field)
            setattr(state_owner(self.map, field), field, value)
            self.assertEqual(army_panel._armies(self.map), [])
            setattr(state_owner(self.map, field), field, original)


class MinimapTests(unittest.TestCase):
    def test_an_ocean_color_change_recolors_the_water_without_rescaling_the_map(self):
        water = (255, 0, 255)
        source = pygame.Surface((40, 20))
        source.fill(water)
        source.fill((35, 140, 210), (0, 0, 13, 20))
        source.set_colorkey(water)
        fog = pygame.Surface((40, 20), pygame.SRCALPHA)
        fog.fill((0, 0, 0, 180), (0, 0, 40, 7))
        map_ref = map_double(active_map=source, fog_map=fog)
        size = (9, 5)
        minimap._map_image(map_ref, size, c.OCEAN_DARK_BLUE)
        for ocean in ((10, 60, 120), (90, 160, 230)):
            expected = minimap._composite(source, fog, size, ocean)
            with patch.object(pygame.transform, "smoothscale", side_effect=AssertionError("rescaled")):
                image = minimap._map_image(map_ref, size, ocean)
            for x in range(size[0]):
                for y in range(size[1]):
                    for actual, wanted in zip(image.get_at((x, y))[:3], expected.get_at((x, y))[:3]):
                        self.assertAlmostEqual(actual, wanted, delta=2)

    def test_minimap_composites_the_same_fog_layer_as_the_main_map(self):
        active_map = pygame.Surface((40, 20))
        active_map.fill((35, 140, 210))
        fog = pygame.Surface((40, 20), pygame.SRCALPHA)
        fog.fill((0, 0, 0, 180))
        map_ref = map_double(
            map_w=40, map_h=20, active_map=active_map, fog_map=fog,
            camera=SimpleNamespace(pos=SimpleNamespace(x=0, y=0), zoom=20, tilt_factor=1),
            total_ui_h=c.TOTAL_UI_HEIGHT)
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        minimap.draw_minimap(map_ref, surface, c.SCREEN_WIDTH, c.SCREEN_HEIGHT)
        rect = minimap.minimap_rect(map_ref, c.SCREEN_WIDTH, c.SCREEN_HEIGHT)
        pixel = surface.get_at((rect.centerx, rect.centery))[:3]
        self.assertLess(pixel[0], 35)
        self.assertLess(pixel[1], 140)
        self.assertLess(pixel[2], 210)

"""Check bulk setup changes, cancellation, permissions, and persistence."""

import copy
import json
import unittest
from unittest import mock

import pygame

from data import queries
from map_logic.diplomacy import faction_records, volunteers
from screens.editors import menus
from screens.editors.brush_screens import Bulk_Edit_Screen, Clear_Map_Screen, Unit_Transfer_Screen
from tests.stub_map_screen import state_owner, map_double
from data.session_state import LOCAL_PLAY, MAP_EDITOR, REALTIME, TOURNAMENT
from ui.navigation import modal_stack


def equipment(family, tier, requirement, health, extra=()):
    return {
        "health": health, "attack": tier * 3, "defense": tier * 2,
        "speed": tier, "naval_unit": False,
        "metadata": {"family": family, "tier_order": tier,
                     "research": requirement, "requirements": [requirement, *extra],
                     "recruitment": {"industry": "none", "coastal": False}},
    }


def editor():
    provinces = {
        "a": {"id": 1, "json_key": "a", "owner": "A", "cores": ["A"],
              "buildings": ["Basic Factory", "Other"], "units": [], "neighbors": [2]},
        "b": {"id": 2, "json_key": "b", "owner": "B", "cores": ["B"],
              "buildings": ["Factory Lvl 4"], "units": [], "neighbors": [1]},
        "empty": {"id": 3, "json_key": "empty", "owner": "A", "cores": [], "units": []},
    }
    return map_double(
        mode=MAP_EDITOR, map_data=provinces, id_to_province={p["id"]: p for p in provinces.values()},
        nation_data={"A": {"research": {"fixture": 1}, "materials": 17}, "B": {}},
        queue_editor_visual_refresh=mock.Mock(), refresh_all_maps=mock.Mock(),
        refresh_diplomacy_maps=mock.Mock(), show_feedback=mock.Mock(), refresh_nation_data=mock.Mock())


class BulkEditTests(unittest.TestCase):
    def setUp(self):
        self.game = editor()
        self.library = {
            "Early": equipment("Ground", 10, {"tech": "ground", "year": 1810}, 120),
            "Late": equipment("Ground", 30, {"tech": "ground", "year": 1850}, 300),
            "Engine I": equipment("Engine", 1, {"tech": "engine", "level": 1}, 90),
            "Engine II": equipment("Engine", 2, {"tech": "engine", "level": 2}, 150),
            "Vehicle": equipment("Vehicle", 10, {"tech": "gate", "level": 1}, 80,
                                 [{"tech": "ground", "minimum_year": 1840}]),
        }
        self.tree = {"ground": {"years": [1810, 1850]}, "engine": {"years": [1820, 1860]},
                     "gate": {"years": [1830]}}
        self.enterContext(mock.patch.object(queries, "get_unit_library", return_value=self.library))
        self.enterContext(mock.patch.object(queries, "get_tech_tree", return_value=self.tree))
        self.buildings = {
            "Basic Factory": {"group": "industry"},
            "Factory Lvl 2": {"group": "industry"},
            "Factory Lvl 4": {"group": "industry"},
            "Recruitment Start": {"group": "recruitment"},
            "Recruitment Target": {"group": "recruitment"},
            **{f"Recruitment Building Lvl {level}": {"group": "recruitment"} for level in (1, 2, 4, 5)},
            "Fort Start": {"group": "fortification"},
            "Fort Target": {"group": "fortification"},
            "Other": {"group": "other"},
        }
        self.enterContext(mock.patch.object(queries, "get_building_library", return_value=self.buildings))

    def test_each_building_group_changes_only_existing_matching_buildings(self):
        for group in queries.EDITOR_BUILDING_GROUPS:
            with self.subTest(group=group):
                game = editor()
                source, *_, target = [name for name, data in self.buildings.items() if data["group"] == group]
                other_buildings = [name for name, data in self.buildings.items() if data["group"] != group]
                game.world.map_data["a"]["buildings"] = [source, *other_buildings]
                game.world.map_data["a"]["building_queue"] = [{"type": source, "turns_left": 3}]
                game.world.map_data["b"]["buildings"] = [target]
                game.world.map_data["other"] = {"id": 4, "owner": "B", "buildings": other_buildings.copy()}
                before = copy.deepcopy(game.world.map_data)
                self.assertEqual(queries.set_editor_buildings(game, group, target), 1)
                self.assertEqual(game.world.map_data["a"]["buildings"], [target, *other_buildings])
                self.assertEqual(game.world.map_data["b"], before["b"])
                self.assertEqual(game.world.map_data["other"], before["other"])
                self.assertEqual(game.world.map_data["empty"], before["empty"])
                self.assertEqual(game.world.map_data["a"]["building_queue"], before["a"]["building_queue"])
                self.assertEqual(len(game.session.editor_history), 1)
                queries.restore_editor_state(game)
                self.assertEqual(game.world.map_data["a"]["buildings"], before["a"]["buildings"])
                queries.redo_editor_state(game)
                self.assertEqual(game.world.map_data["a"]["buildings"], [target, *other_buildings])

    def test_building_group_validation_and_no_matching_tiles_have_no_side_effects(self):
        for group in queries.EDITOR_BUILDING_GROUPS:
            expected = [name for name, data in self.buildings.items() if data["group"] == group]
            self.assertEqual(queries.editor_building_targets(self.game, group), expected)
            with self.subTest(group=group), self.assertRaises(ValueError):
                queries.set_editor_buildings(self.game, group, "Other")
        with self.assertRaises(ValueError):
            queries.set_editor_buildings(self.game, "unknown", "Other")
        with self.assertRaises(ValueError):
            queries.set_editor_buildings(self.game, "fortification", "Basic Factory")
        before = copy.deepcopy(self.game.world.map_data)
        self.assertEqual(queries.set_editor_buildings(self.game, "fortification", "Fort Target"), 0)
        self.assertEqual(self.game.world.map_data, before)
        self.assertEqual(self.game.session.editor_history, [])

    def test_factories_change_across_owners_and_support_undo_redo(self):
        self.assertEqual(queries.editor_building_targets(self.game, "industry"),
                         ["Basic Factory", "Factory Lvl 2", "Factory Lvl 4"])
        self.assertEqual(queries.set_editor_buildings(self.game, "industry", "Factory Lvl 2"), 2)
        self.assertEqual(self.game.world.map_data["a"]["buildings"], ["Factory Lvl 2", "Other"])
        self.assertNotIn("buildings", self.game.world.map_data["empty"])
        self.assertEqual(len(self.game.session.editor_history), 1)
        queries.restore_editor_state(self.game)
        self.assertEqual(self.game.world.map_data["a"]["buildings"], ["Basic Factory", "Other"])
        queries.redo_editor_state(self.game)
        self.assertEqual(self.game.world.map_data["b"]["buildings"], ["Factory Lvl 2"])

    def test_invalid_and_unchanged_factories_do_not_create_history(self):
        with self.assertRaises(ValueError):
            queries.set_editor_buildings(self.game, "industry", "Other")
        self.game.world.map_data["b"]["buildings"] = []
        self.assertEqual(queries.set_editor_buildings(self.game, "industry", "Basic Factory"), 0)
        self.assertEqual(self.game.session.editor_history, [])

    def test_add_recruitment_buildings_uses_factory_levels_and_active_limit(self):
        self.buildings.update({"Workshop": {"group": "industry"}, "Basic Recruitment Center": {"group": "recruitment"}})
        for mode, level, expected_levels in (("same", None, (1, 4)), ("double", None, (2, 5)), ("fixed", 2, (2, 2))):
            with self.subTest(mode=mode):
                game = editor()
                provinces = game.world.map_data
                provinces["b"]["buildings"].append("Factory Lvl 2")
                provinces["existing"] = {"owner": "A", "buildings": ["Factory Lvl 4", "Basic Recruitment Center"]}
                provinces["workshop"] = {"owner": "A", "buildings": ["Workshop"]}
                provinces["queued"] = {"owner": "A", "building_queue": [{"item_name": "Basic Factory"}]}
                before = copy.deepcopy(provinces)

                self.assertEqual(queries.add_editor_recruitment_buildings(game, mode, level), 2)
                expected = copy.deepcopy(before)
                for province, expected_level in zip(("a", "b"), expected_levels):
                    expected[province]["buildings"].append(f"Recruitment Building Lvl {expected_level}")
                self.assertEqual(provinces, expected)
                self.assertEqual(queries.add_editor_recruitment_buildings(game, mode, level), 0)
                self.assertEqual(len(game.session.editor_history), 1)
                game.queue_editor_visual_refresh.assert_called_once_with()

                saved = json.loads(json.dumps({key: queries.build_saved_province_data(p) for key, p in provinces.items()}))
                loaded = copy.deepcopy(before)
                queries.overlay_saved_province_data(loaded, saved)
                for key in provinces:
                    self.assertEqual(loaded[key]["buildings"], provinces[key].get("buildings", []))
                queries.restore_editor_state(game)
                for key in provinces:
                    self.assertEqual(provinces[key]["buildings"], before[key].get("buildings", []))
                queries.redo_editor_state(game)
                for key in provinces:
                    self.assertEqual(provinces[key]["buildings"], expected[key].get("buildings", []))

    def test_add_recruitment_buildings_rejects_unavailable_levels(self):
        before = copy.deepcopy(self.game.world.map_data)
        for mode, level in (("other", None), ("fixed", True), ("fixed", 6)):
            with self.subTest(mode=mode, level=level), self.assertRaises(ValueError):
                queries.add_editor_recruitment_buildings(self.game, mode, level)
        with mock.patch.object(queries, "get_building_library", return_value={}), self.assertRaises(ValueError):
            queries.add_editor_recruitment_buildings(self.game, "same")
        self.assertEqual(self.game.world.map_data, before)
        self.assertEqual(self.game.session.editor_history, [])

    def test_year_uses_equipment_and_numbered_research_dates_inclusively(self):
        for year, expected in ((1800, {}), (1820, {"Ground": "Early", "Engine": "Engine I"}),
                               (1840, {"Ground": "Early", "Engine": "Engine I", "Vehicle": "Vehicle"}),
                               (1850, {"Ground": "Late", "Engine": "Engine I", "Vehicle": "Vehicle"}),
                               (1860, {"Ground": "Late", "Engine": "Engine II", "Vehicle": "Vehicle"})):
            with self.subTest(year=year):
                self.assertEqual(queries.editor_unit_targets(self.game, "year", year), expected)

    def test_family_level_orders_metadata_tiers_and_clamps_each_family(self):
        self.assertEqual(queries.editor_unit_targets(self.game, "level", 1),
                         {"Ground": "Early", "Engine": "Engine I", "Vehicle": "Vehicle"})
        self.assertEqual(queries.editor_unit_targets(self.game, "level", 8),
                         {"Ground": "Late", "Engine": "Engine II", "Vehicle": "Vehicle"})
        for mode, value in (("other", 1), ("year", True), ("level", 0), ("year", "1850")):
            with self.subTest(mode=mode, value=value), self.assertRaises(ValueError):
                queries.set_editor_units(self.game, mode, value)
        self.assertEqual(self.game.session.editor_history, [])

    def test_units_keep_identity_damage_cargo_and_transport_with_undo(self):
        unit = {"type": "Early", "owner": "A", "id": "division", "custom_name": "Keep",
                "army_id": "army", "health": 30, "max_health": 120, "order": {"old": True}}
        cargo = copy.deepcopy(unit)
        cargo["id"] = "cargo"
        transport = {"type": "Convoy (Early)", "original_type": "Early", "health": 50,
                     "max_health": 100, "owner": "B", "id": "transport"}
        carrier = {"type": "Unknown carrier", "air_cargo": [cargo]}
        self.game.world.map_data["a"]["units"] = [unit, carrier]
        self.game.world.map_data["b"]["units"] = [transport]
        before = copy.deepcopy(self.game.world.map_data)
        research = copy.deepcopy(self.game.world.nation_data)
        self.assertEqual(queries.set_editor_units(self.game, "year", 1850), (3, 1))
        for changed in (unit, cargo):
            self.assertEqual(changed["type"], "Late")
            self.assertEqual(changed["health"], 75)
            self.assertEqual(changed["custom_name"], "Keep")
            self.assertEqual(changed["army_id"], "army")
            self.assertEqual(changed["order"], {})
        self.assertEqual(unit["id"], "division")
        self.assertEqual(transport["type"], "Convoy (Late)")
        self.assertEqual(transport["original_max_health"], 300)
        self.assertEqual(transport["health"] / transport["max_health"], .5)
        self.assertEqual(self.game.world.nation_data, research)
        queries.restore_editor_state(self.game)
        for key in before:
            self.assertEqual(self.game.world.map_data[key]["units"], before[key]["units"])

    def test_unavailable_year_keeps_units_and_does_not_create_history(self):
        self.game.world.map_data["a"]["units"] = [{"type": "Late"}]
        self.assertEqual(queries.set_editor_units(self.game, "year", 1800), (0, 1))
        self.assertEqual(self.game.world.map_data["a"]["units"][0]["type"], "Late")
        self.assertEqual(self.game.session.editor_history, [])

    def test_all_mutations_recheck_modes_and_processing_state(self):
        for field, value in (("mode", LOCAL_PLAY), ("tactical_mode", True),
                             ("mode", TOURNAMENT), ("mode", REALTIME),
                             ("ai_is_thinking", True), ("viewing_ai_moves", True),
                             ("is_saving", True), ("is_refreshing", True)):
            with self.subTest(field=field), mock.patch.object(state_owner(self.game, field), field, value):
                actions = [(queries.set_editor_buildings, (group, queries.editor_building_targets(self.game, group)[0]))
                           for group in queries.EDITOR_BUILDING_GROUPS]
                actions.extend(((queries.add_editor_recruitment_buildings, ("same",)),
                                (queries.set_editor_units, ("year", 1850)),
                                (queries.reset_editor_diplomacy, ())))
                for action, args in actions:
                    with self.assertRaises(ValueError):
                        action(self.game, *args)
        self.assertEqual(self.game.session.editor_history, [])

    def test_diplomacy_reset_clears_both_directions_and_pending_treaties(self):
        game = self.game
        for country, other in (("A", "B"), ("B", "A")):
            game.world.nation_data[country].update({
                "at_war_with": [other], "master": other if country == "B" else "",
                "puppets": [other] if country == "A" else [], "puppet_type": "Integrated",
                "military_access": [other], "military_access_reasons": {other: "war"},
                "guarantees": [other], "military_attaches": [other],
                "pending_diplomacy": {other: {"action": "WAR_DECLARATION"}},
                "diplo_responses": {other: {}}, "draft_lists": {other: ["message"]},
                "pending_treaty": {"awaiting": [other]}, "pending_ratification": {"from": other},
                "temp_modifiers": {other: {"fixture": -9}}, "truces": {other: 4},
                "war_durations": {other: 8}, "inbox": [{"content": "Keep history"}],
                "return_queue": [{"prov_id": 1, "recipient": other}],
                "faction_pressure": 7, "is_created_integrated_puppet": True,
            })
        faction_records.restore(game, {"fixture": {"name": "Fixture", "leader": "A",
                                                   "members": ["A", "B"], "pre_war_borders": {"1": "A"}}})
        held = {"id": "held", "owner": "A", "type": "Early", "volunteer_host": "B"}
        deployed = {"id": "deployed", "owner": "A", "type": "Early",
                    "volunteer_host": "B", "volunteer_origin_id": 1}
        game.world.map_data["b"]["units"] = [deployed]
        game.world.nation_data["A"]["volunteer_missions"] = {"B": {
            "state": volunteers.DEPLOYED, "held_units": []}}
        game.world.nation_data["B"]["volunteer_missions"] = {"A": {
            "state": volunteers.OUTBOUND, "held_units": [{"unit": held, "origin_id": 2}]}}
        # The outbound fixture belongs to its donor and returns to that donor's origin.
        held["owner"] = "B"
        game.world.nation_data["GLOBAL_EVENTS"] = {"log": ["Keep event"]}
        game.world.nation_data["WAR_PRE_MAPS"] = {"A": {"1": "B"}}
        game.session.editor_history = ["old"]
        game.session.editor_redo_history = ["old"]
        queries.reset_editor_diplomacy(game)
        self.assertEqual(game.world.factions, {})
        self.assertEqual(game.world.faction_membership, {})
        self.assertNotIn("FACTION_WAR_MAPS", game.world.nation_data)
        self.assertNotIn("WAR_PRE_MAPS", game.world.nation_data)
        for country in ("A", "B"):
            data = game.world.nation_data[country]
            for key in ("at_war_with", "puppets", "guarantees", "military_access", "military_attaches"):
                self.assertEqual(data[key], [])
            for key in ("pending_diplomacy", "diplo_responses", "draft_lists", "temp_modifiers",
                        "military_access_reasons", "truces", "volunteer_missions"):
                self.assertEqual(data[key], {})
            for key in ("pending_treaty", "pending_ratification", "is_created_integrated_puppet"):
                self.assertNotIn(key, data)
            self.assertEqual(data["master"], "")
            self.assertEqual(queries.get_country_faction(country, game.world.nation_data), "")
            self.assertEqual(data["inbox"], [{"content": "Keep history"}])
        self.assertEqual(game.world.map_data["a"]["units"], [deployed])
        self.assertEqual(game.world.map_data["b"]["units"], [held])
        self.assertNotIn("volunteer_host", deployed)
        self.assertNotIn("volunteer_host", held)
        self.assertEqual(game.world.nation_data["A"]["materials"], 17)
        self.assertEqual(game.world.nation_data["GLOBAL_EVENTS"]["log"], ["Keep event"])
        self.assertEqual(game.session.editor_history, [])
        self.assertEqual(game.session.editor_redo_history, [])

    def test_edited_equipment_and_buildings_survive_existing_save_overlay(self):
        self.game.world.map_data["a"]["units"] = [{"type": "Early", "owner": "A", "health": 60, "max_health": 120}]
        self.game.world.map_data["a"]["buildings"].extend(["Recruitment Start", "Fort Start"])
        for group in queries.EDITOR_BUILDING_GROUPS:
            targets = queries.editor_building_targets(self.game, group)
            queries.set_editor_buildings(self.game, group, targets[-1])
        queries.set_editor_units(self.game, "year", 1850)
        saved = json.loads(json.dumps({key: queries.build_saved_province_data(p)
                                      for key, p in self.game.world.map_data.items()}))
        loaded = editor()
        queries.overlay_saved_province_data(loaded.world.map_data, saved)
        for key in saved:
            self.assertEqual(loaded.world.map_data[key]["units"], self.game.world.map_data[key]["units"])
            self.assertEqual(loaded.world.map_data[key]["buildings"], self.game.world.map_data[key].get("buildings", []))

    def test_diplomacy_reset_refunds_actual_escrow_once(self):
        self.game.world.nation_data["A"].update({
            "pending_diplomacy": {"B": {"escrow": {"materials": 12},
                                         "parameters": {"promised_materials": 999}}},
            "pending_treaty": {"escrow": {"materials": 4}},
        })
        queries.reset_editor_diplomacy(self.game)
        self.assertEqual(self.game.world.nation_data["A"]["materials"], 17 + 12 + 4)
        queries.reset_editor_diplomacy(self.game)
        self.assertEqual(self.game.world.nation_data["A"]["materials"], 17 + 12 + 4)


class BulkEditorNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if pygame.display.get_surface() is None:
            pygame.display.set_mode((1280, 720))
            cls.addClassCleanup(pygame.display.quit)
        if not pygame.font.get_init():
            pygame.font.init()
            cls.addClassCleanup(pygame.font.quit)

    def setUp(self):
        self.enterContext(mock.patch.object(modal_stack, "_stack", []))
        self.enterContext(mock.patch.object(queries, "get_keybind", side_effect=lambda action, default: default))
        self.game = editor()
        menus.open_bulk_editor(self.game)
        self.bulk = modal_stack.active().screen

    def click(self, callback):
        screen = modal_stack.active().screen
        next(button for button in screen.elements if button.callback == callback).callback()
        return modal_stack.active().screen

    def select(self, value):
        picker = modal_stack.active().screen
        picker.select(next(item for item in picker.items if picker._item_value(item) == value))
        return modal_stack.active().screen

    def press(self, key):
        modal_stack.active().handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, unicode="", mod=0, scancode=0)])
        while modal_stack.active().screen.done:
            modal_stack.active().update()
        return modal_stack.active().screen

    def test_declining_building_configuration_returns_to_the_same_level_picker(self):
        for group in queries.EDITOR_BUILDING_GROUPS:
            with self.subTest(group=group), \
                    mock.patch.object(queries, "editor_building_targets", return_value=["chosen"]) as targets, \
                    mock.patch.object(queries, "set_editor_buildings", return_value=2) as apply:
                group_picker = self.click(self.bulk.pick_buildings)
                self.assertEqual({value for _, value in group_picker.items}, set(queries.EDITOR_BUILDING_GROUPS))
                level_picker = self.select(group)
                targets.assert_called_once_with(self.game, group)
                level_picker.search_text = "cho"
                self.select("chosen")
                self.assertIs(self.press(pygame.K_n), level_picker)
                self.assertEqual(level_picker.search_text, "cho")
                apply.assert_not_called()
                self.press(pygame.K_ESCAPE)
                self.assertIs(self.press(pygame.K_ESCAPE), group_picker)
                self.select(group)
                self.select("chosen")
                self.assertIs(self.press(pygame.K_y), self.bulk)
                apply.assert_called_once_with(self.game, group, "chosen")

    def test_declining_fixed_recruitment_returns_to_the_same_level_picker(self):
        with mock.patch.object(queries, "editor_recruitment_building_levels", return_value={1: "First", 4: "Fourth"}), \
                mock.patch.object(queries, "add_editor_recruitment_buildings", return_value=2) as apply:
            modes = self.click(self.bulk.pick_recruitment_buildings)
            self.assertEqual([mode for _, mode in modes.items], ["same", "double", "fixed"])
            levels = self.select("fixed")
            self.assertEqual([level for _, level in levels.items], [1, 4])
            self.select(4)
            self.assertIs(self.press(pygame.K_n), levels)
            self.assertIs(self.press(pygame.K_ESCAPE), modes)
            apply.assert_not_called()
            self.select("fixed")
            self.select(4)
            self.assertIs(self.press(pygame.K_y), self.bulk)
            apply.assert_called_once_with(self.game, "fixed", 4)

    def test_declining_matching_recruitment_returns_to_the_mode_picker(self):
        with mock.patch.object(queries, "editor_recruitment_building_levels", return_value={1: "First"}), \
                mock.patch.object(queries, "add_editor_recruitment_buildings", return_value=2) as apply:
            for mode in ("same", "double"):
                with self.subTest(mode=mode):
                    apply.reset_mock()
                    modes = self.click(self.bulk.pick_recruitment_buildings)
                    self.select(mode)
                    self.assertIs(self.press(pygame.K_ESCAPE), modes)
                    apply.assert_not_called()
                    self.select(mode)
                    self.assertIs(self.press(pygame.K_y), self.bulk)
                    apply.assert_called_once_with(self.game, mode, None)

    def test_declining_army_confirmation_restores_the_entered_year(self):
        with mock.patch.object(queries, "set_editor_units", return_value=(2, 1)) as apply, mock.patch.object(self.bulk, "draw"):
            entry = self.click(self.bulk.pick_units)
            entry._set_text("1837")
            self.press(pygame.K_RETURN)
            entry = self.press(pygame.K_n)
            self.assertEqual(entry.text, "1837")
            self.assertIs(self.press(pygame.K_ESCAPE), self.bulk)
            apply.assert_not_called()
            entry = self.click(self.bulk.pick_units)
            entry._set_text("1842")
            self.press(pygame.K_RETURN)
            self.assertIs(self.press(pygame.K_y), self.bulk)
            apply.assert_called_once_with(self.game, "year", 1842)


class BulkEditorCallbackTests(unittest.TestCase):
    def test_refresh_waits_for_confirmation_and_rechecks_permission(self):
        game = editor()
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            menus.confirm_editor_data_refresh(game)
        game.refresh_nation_data.assert_not_called()
        confirmed = ask.call_args.args[2]
        confirmed(False)
        game.refresh_nation_data.assert_not_called()
        game.session.mode = TOURNAMENT
        confirmed(True)
        game.refresh_nation_data.assert_not_called()
        game.session.mode = MAP_EDITOR
        confirmed(True)
        game.refresh_nation_data.assert_called_once_with()

    def test_bulk_confirmation_cancel_has_no_side_effects(self):
        screen = object.__new__(Bulk_Edit_Screen)
        screen.map_screen = editor()
        action = mock.Mock(return_value="Changed")
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            screen.confirm_change("Confirm", action)
        action.assert_not_called()
        ask.call_args.args[2](False)
        action.assert_not_called()
        ask.call_args.args[2](True)
        action.assert_called_once_with()


class EditorUnitTransferTests(unittest.TestCase):
    def transfer_fixture(self):
        game = editor()
        cargo = {"unit_id": "cargo", "type": "Early", "owner": "A", "order": {"type": "MOVE", "path": [2]}}
        moved = {"unit_id": "moved", "type": "Early", "owner": "A", "order": {"type": "MOVE", "path": [2]},
                 "air_cargo": [cargo]}
        kept = {"unit_id": "kept", "type": "Early", "owner": "A", "order": {"type": "MOVE", "path": [2]}}
        game.world.map_data["a"]["units"] = [moved, kept]
        game.world.nation_data["A"]["armies"] = [{"id": "army", "name": "First", "unit_ids": ["moved", "kept"]}]
        return game, moved, kept, cargo

    def test_transfer_changes_owner_with_cargo_clears_orders_and_rosters(self):
        game, moved, kept, cargo = self.transfer_fixture()
        queries.transfer_editor_units(game, [moved], "B")
        self.assertEqual((moved["owner"], cargo["owner"], kept["owner"]), ("B", "B", "A"))
        self.assertEqual(moved["order"], {})
        self.assertEqual(kept["order"], {"type": "MOVE", "path": [2]})
        self.assertEqual(game.world.nation_data["A"]["armies"][0]["unit_ids"], ["kept"])
        game.queue_editor_visual_refresh.assert_called_once_with()

    def test_transfer_rejects_missing_and_unplayable_countries(self):
        for country_id in ("Missing", "Unclaimed"):
            with self.subTest(country=country_id):
                game, moved, _kept, _cargo = self.transfer_fixture()
                game.world.nation_data.setdefault("Unclaimed", {})
                with self.assertRaises(ValueError):
                    queries.transfer_editor_units(game, [moved], country_id)
                self.assertEqual(moved["owner"], "A")

    def test_owner_choices_return_only_playable_country_ids(self):
        game = editor()
        game.world.nation_data["Unclaimed"] = {}
        self.assertEqual({value for _label, value in queries.editor_unit_owner_choices(game)}, {"A", "B"})

    def test_screen_transfers_only_selected_units_after_country_pick(self):
        game, moved, kept, _cargo = self.transfer_fixture()
        screen = object.__new__(Unit_Transfer_Screen)
        screen.map_screen, screen.province, screen.done = game, game.world.map_data["a"], False
        screen.selected = {0}
        with mock.patch("screens.editors.brush_screens.pickers.open_listbox_selector") as picker:
            screen.pick_country()
        self.assertEqual(moved["owner"], "A")
        picker.call_args.args[4]("B")
        self.assertEqual((moved["owner"], kept["owner"]), ("B", "A"))
        self.assertTrue(screen.done)

    def test_screen_without_selection_does_not_open_country_picker(self):
        game, *_ = self.transfer_fixture()
        screen = object.__new__(Unit_Transfer_Screen)
        screen.map_screen, screen.province, screen.selected = game, game.world.map_data["a"], set()
        with mock.patch("screens.editors.brush_screens.pickers.open_listbox_selector") as picker:
            screen.pick_country()
        picker.assert_not_called()


class ClearUnitsOutsideLandTests(unittest.TestCase):
    def test_clears_country_units_only_on_other_land(self):
        game = editor()
        game.world.map_data["sea"] = {"id": 4, "owner": "Ocean", "units": []}
        home, abroad, other, ship = ({"owner": "A", "type": "home"}, {"owner": "A", "type": "abroad"},
                                     {"owner": "B", "type": "other"}, {"owner": "A", "type": "ship"})
        game.world.map_data["a"]["units"] = [home]
        game.world.map_data["b"]["units"] = [abroad, other]
        game.world.map_data["sea"]["units"] = [ship]
        screen = object.__new__(Clear_Map_Screen)
        screen.map_screen, screen.done = game, False
        screen.selected_option = "all units from (x) country outside its land"
        screen.selected_country = "A"
        screen.selected_unit_type = screen.selected_resource_type = ""
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            screen.confirm_clear()
        ask.call_args.args[2](True)
        self.assertEqual(game.world.map_data["a"]["units"], [home])
        self.assertEqual(game.world.map_data["b"]["units"], [other])
        self.assertEqual(game.world.map_data["sea"]["units"], [ship])


if __name__ == "__main__":
    unittest.main()

"""Mod events must run on every map, once for each country, and every event for Python mods must happen."""

import asyncio
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from tests import app_harness

import mod_loader
import modding
from data import mod_changes, queries
from data.map import load_map, save_map
from map_logic.ai import scripted_events
from map_logic.system32 import turn_processor
from screens.menus.credits import Credits
from screens.menus.load_game import Load_Game
from ui import dialogs

MOD = "event_mod"
ALWAYS = [{"chain": "AND", "type": "True"}]


def grant(amount):
    return {"type": "grant_resources", "rule_parameters": {"resource": "materials", "percentage": False, "quantity": amount}}


class ModEventCase(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.context = load_map.load_backend_state(app_harness.SCENARIO_PATH, is_scenario=True, scenario_settings={"ai_disabled": True})
        self.world = self.context.world
        self.countries = sorted(queries.get_living_nations(self.world.map_data))
        for data in self.world.nation_data.values():
            data["scripted_events"] = []
        patcher = mock.patch.object(modding, "stop_mod")
        self.stop_mod = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(modding.notices.clear)
        self.addCleanup(mod_changes.reload_content)

    def use(self, **data):
        mod = mod_loader.Mod(MOD, "", {"name": "Event Mod", "version": "2"}, data=data)
        patcher = mock.patch.object(mod_loader, "active_mods", return_value=[mod])
        patcher.start()
        self.addCleanup(patcher.stop)
        mod_changes.load_events()
        return mod

    def materials(self):
        return {country: self.world.nation_data[country].get("materials", 0) for country in self.countries}

    def run_events(self):
        scripted_events.process_scripted_events(self.context)


class DataEventTests(ModEventCase):
    def test_an_event_for_every_country_runs_once_for_each(self):
        self.use(events={"gift": {"country": "", "trigger_type": "Both", "conditions": ALWAYS, "actions": [grant(7)]}})
        before = self.materials()
        self.run_events()
        self.run_events()
        self.assertEqual(self.materials(), {country: amount + 7 for country, amount in before.items()})
        self.assertEqual(sorted(self.world.fired_mod_events[MOD]["gift"]), self.countries)

    def test_an_event_of_one_country_repeats_when_it_can(self):
        country = self.countries[0]
        self.use(events={"gift": {"country": country, "trigger_type": "Both", "fire_once": False,
                                  "conditions": ALWAYS, "actions": [grant(7)]}})
        before = self.materials()
        self.run_events()
        self.run_events()
        self.assertEqual({name: amount - before[name] for name, amount in self.materials().items() if amount != before[name]},
                         {country: 14})

    def test_new_events_do_not_disturb_the_ones_that_ran(self):
        first = {"country": "", "trigger_type": "Both", "conditions": ALWAYS, "actions": [grant(7)]}
        mod = self.use(events={"first": first})
        self.run_events()
        mod.data["events"] = {"second": {**first, "actions": [grant(1)]}, "first": first}
        mod_changes.load_events()
        before = self.materials()
        self.run_events()
        self.assertEqual(self.materials(), {country: amount + 1 for country, amount in before.items()})

    def test_a_forecast_uses_mod_events_and_changes_nothing(self):
        sender, receiver = self.countries[:2]
        self.use(events={"yes": {"country": receiver, "trigger_type": "Both", "conditions": ALWAYS,
                                 "actions": [{"type": "Accept Proposal", "target": sender}]}})
        answer = scripted_events.process_scripted_events(self.context, preview_request=(receiver, sender, "CEASEFIRE"))
        self.assertEqual(answer, "YES")
        self.assertEqual(self.world.fired_mod_events, {})
        self.assertTrue(scripted_events.has_events(self.world, receiver))

    def test_a_malformed_event_is_skipped_and_a_failing_one_stops_only_its_mod(self):
        self.use(events={"no_rows": {"conditions": [], "actions": [grant(1)]}, "text": "event",
                         "bad": {"trigger_type": "Both", "conditions": [{"type": "Turn Number", "operator": 5}],
                                 "actions": [grant(1)]}})
        self.assertEqual([event_id for _mod, event_id, _event in mod_changes.events()], ["bad"])
        self.assertEqual(len(mod_changes.problems(MOD)), 2)
        with mock.patch.object(scripted_events, "_conditions_met", side_effect=TypeError("bad value")):
            self.run_events()
        self.stop_mod.assert_called_once()
        self.assertEqual(mod_changes.events(), [])


class PythonEventTests(ModEventCase):
    """Every name in modding.EVENTS is a promise, so the game must emit each one."""

    def setUp(self):
        super().setUp()
        self.seen = []
        patcher = mock.patch.dict(modding._listeners, {
            name: [modding.Patch(MOD, "on", lambda *args, event=name: self.seen.append((event, args)))] for name in modding.EVENTS})
        patcher.start()
        self.addCleanup(patcher.stop)

    def names(self):
        return [name for name, _args in self.seen]

    def test_a_turn_emits_its_stages_in_order(self):
        with mock.patch.object(queries, "get_ai_threads", return_value=1):
            asyncio.run(turn_processor.prepare_turn(self.context))
            asyncio.run(turn_processor.resolve_turn_logic(self.context))
        self.assertEqual(self.names(), ["turn_started", "combat_started", "combat_ended", "economy_ended", "turn_ended"])
        self.assertTrue(all(args == (self.context,) for _name, args in self.seen))

    def test_loading_and_saving_emit(self):
        game = app_harness.boot_map()
        self.seen.clear()
        load_map.load_backend_state(app_harness.SCENARIO_PATH, is_scenario=True)
        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(save_map.save_map_data(game, save_path=os.path.join(folder, "save")))
        self.assertEqual(self.names(), ["map_loaded", "game_saved"])

    def test_a_screen_emits_once_for_each_refresh(self):
        for make in (Credits, Load_Game):
            screen = make()
            self.assertEqual(self.seen, [("screen_built", (screen,))])
            self.seen.clear()
        screen.refresh_ui()
        self.assertEqual(self.seen, [("screen_built", (screen,))])

    def test_the_other_events_are_known(self):
        # main.py emits game_started after it makes the controller. test_mod_loader_security starts the real game with mods.
        tested = {"turn_started", "combat_started", "combat_ended", "economy_ended", "turn_ended", "map_loaded", "game_saved", "screen_built"}
        self.assertEqual(set(modding.EVENTS) - tested, {"game_started"})


class HelperTests(ModEventCase):
    def mod_function(self, source):
        """A function whose code belongs to MOD, as the loader registers it."""
        module = types.ModuleType(f"{modding.MOD_PACKAGE}.{MOD}.main")
        patcher = mock.patch.dict(modding.mod_ids, {f"{modding.MOD_PACKAGE}.{MOD}": MOD})
        patcher.start()
        self.addCleanup(patcher.stop)
        exec("import modding\n" + source, vars(module))
        return module.run

    def test_a_mod_button_is_added_once_and_its_error_stops_only_the_mod(self):
        run = self.mod_function("def run(screen):\n"
                                "    return modding.add_button(screen, 20, 200, 'Mod Button', lambda: 1 / 0, width=240)")
        screen = Credits()
        first, second = run(screen), run(screen)
        self.assertNotIn(first, screen.elements)
        self.assertIn(second, screen.elements)
        self.assertEqual(second.rect.width, 240)
        second.callback()
        self.assertEqual(self.stop_mod.call_args.args[0], MOD)

    def test_a_mods_data_and_events_survive_a_save_without_the_mod(self):
        run = self.mod_function("def run(game, value):\n    modding.saved_data(game)['count'] = value")
        run(self.context, [1, 2])
        self.world.fired_mod_events = {MOD: {"gift": [self.countries[0]]}}
        self.context.session.selection_mode = False
        self.use()
        saved = json.loads(json.dumps(queries.build_save_dict(self.context)))
        self.assertEqual(saved["mod_data"], {MOD: {"count": [1, 2]}})
        self.world.mod_data = self.world.fired_mod_events = None
        load_map._restore_session_properties(self.context, saved)
        self.assertEqual(self.world.mod_data, {MOD: {"count": [1, 2]}})
        self.assertEqual(self.world.fired_mod_events, {MOD: {"gift": [self.countries[0]]}})

    def test_data_that_a_save_cannot_hold_stops_the_mod_and_not_the_save(self):
        self.mod_function("def run(game):\n    modding.saved_data(game)['bad'] = {1, 2}")(self.context)
        self.world.mod_data["good_mod"] = {"kept": True}
        self.context.session.selection_mode = False
        self.assertEqual(queries.build_save_dict(self.context)["mod_data"], {"good_mod": {"kept": True}})
        self.assertEqual(self.stop_mod.call_args.args[0], MOD)

    def test_other_players_do_not_receive_mod_data(self):
        self.world.mod_data = {MOD: {"secret": 1}}
        self.context.session.selection_mode = False
        snapshot = queries.build_save_dict(self.context)
        projection = queries.player_snapshot_projection(self.context, snapshot, self.countries[0])
        self.assertIn("mod_data", snapshot)
        self.assertNotIn("mod_data", projection)

    def test_only_mod_code_has_saved_data(self):
        with self.assertRaises(modding.ModError):
            modding.saved_data(self.context)


class MissingModTests(ModEventCase):
    def save(self, folder, mods):
        with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"mods": mods}, f)

    def test_a_save_names_the_mods_that_are_not_on(self):
        self.use(units={"Infantry": {"attack": 1}})
        saved = [*mod_loader.gameplay_mods(), {"id": "gone", "name": "Gone Mod", "version": "3"}]
        with tempfile.TemporaryDirectory() as folder:
            self.save(folder, saved)
            message = load_map.missing_mods_message(folder)
            self.assertIn("Gone Mod 3", message)
            self.assertNotIn("Event Mod", message)
            for damaged in ([], "text", [5], [{}]):
                self.save(folder, damaged)
                self.assertIsNone(load_map.missing_mods_message(folder))
        self.assertIsNone(load_map.missing_mods_message("missing folder"))

    def test_the_player_can_load_the_save_or_stop(self):
        screen = Load_Game()
        with mock.patch("screens.menus.load_game.missing_mods_message", return_value="Missing"), \
                mock.patch("screens.menus.load_game.newer_version_message", return_value=None), \
                mock.patch.object(screen, "go_to") as go_to:
            for answer in (False, True):
                with mock.patch.object(dialogs, "ask_yes_no", lambda *args, **options: args[2](answer)):
                    screen.load_specific_save("save")
                self.assertEqual(go_to.called, answer)

    def test_cosmetic_mods_are_not_listed(self):
        self.use(text={"TIMEOUT": "No answer."})
        self.assertEqual(mod_loader.gameplay_mods(), [])


if __name__ == "__main__":
    unittest.main()

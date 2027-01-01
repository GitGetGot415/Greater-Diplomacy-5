"""Every event for Python mods must happen, and games must keep what mods store."""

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
from data import migrations, mod_changes, queries
from data.map import load_map, save_map, save_mods
from map_logic.system32 import turn_processor
from screens.menus.credits import Credits
from screens.menus.load_game import MAX_LISTED_MODS, Load_Game, different_mods_text
from ui import dialogs

MOD = "event_mod"


class ModEventCase(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.context = load_map.load_backend_state(app_harness.SCENARIO_PATH, is_scenario=True, scenario_settings={"ai_disabled": True})
        self.world = self.context.world
        self.countries = sorted(queries.get_living_countries(self.world.map_data))
        patcher = mock.patch.object(modding, "stop_mod")
        self.stop_mod = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(modding.notices.clear)
        self.addCleanup(mod_changes.reload_content)

    def use(self, **data):
        mod = mod_loader.Mod(MOD, "", data=data)
        patcher = mock.patch.object(mod_loader, "active_mods", return_value=[mod])
        patcher.start()
        self.addCleanup(patcher.stop)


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

    def test_a_mods_data_survives_a_save_without_the_mod(self):
        run = self.mod_function("def run(game, value):\n    modding.saved_data(game)['count'] = value")
        run(self.context, [1, 2])
        self.context.session.selection_mode = False
        self.use()
        saved = json.loads(json.dumps(queries.build_save_dict(self.context)))
        self.assertEqual(saved["mod_data"], {MOD: {"count": [1, 2]}})
        self.world.mod_data = None
        load_map._restore_session_properties(self.context, saved)
        self.assertEqual(self.world.mod_data, {MOD: {"count": [1, 2]}})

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

    def notes(self, folder):
        """({mod in the save: its note}, {mod that is on now: its note})"""
        _newer_version, different_mods = load_map.load_warnings(folder)
        return tuple({mod["id"]: mod["note"] for mod in mods} for mods in different_mods[:2])

    def test_a_save_names_the_mods_that_are_not_on(self):
        self.use(units={"Infantry": {"attack": 1}})
        saved = [*mod_loader.gameplay_mods(), {"id": "Gone Mod"}]
        with tempfile.TemporaryDirectory() as folder:
            self.save(folder, saved)
            self.assertEqual(self.notes(folder), ({MOD: "same, no copy in this save", "Gone Mod": "not installed, no copy in this save"}, {MOD: None}))
            with mock.patch.object(mod_loader, "mod_folders", return_value=["Gone Mod"]):
                self.assertEqual(self.notes(folder)[0]["Gone Mod"], "off now, no copy in this save")
            for damaged in ("text", [5], [{}]):
                self.save(folder, damaged)
                self.assertEqual(load_map.load_warnings(folder), (None, None))
        self.assertEqual(load_map.load_warnings("missing folder"), (None, None))

    def test_a_save_names_the_mods_that_are_new_or_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            self.save(folder, [])
            self.assertEqual(load_map.load_warnings(folder), (None, None))
            self.use(units={"Infantry": {"attack": 1}})
            new = {}, {MOD: "not in this save"}
            self.assertEqual(self.notes(folder), new)
            saved = mod_loader.gameplay_mods()
            self.save(folder, saved)
            self.assertEqual(load_map.load_warnings(folder), (None, None))
            self.use(units={"Infantry": {"attack": 2}})
            self.assertEqual(self.notes(folder), ({MOD: "changed since this save, no copy in this save"}, {MOD: "changed since this save"}))
            self.save(folder, [{"id": "Gone Mod"}])
            self.assertEqual(self.notes(folder), ({"Gone Mod": "not installed, no copy in this save"}, new[1]))
            # A save from before mods has no list.
            with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
                json.dump({}, f)
            self.assertEqual(self.notes(folder), new)

    def test_the_popup_shows_both_lists_and_never_hides_a_difference(self):
        same = [{"id": f"Same {index}", "note": None} for index in range(MAX_LISTED_MODS)]
        text = different_mods_text(save_mods.DifferentMods([*same, {"id": "Gone Mod", "note": "not installed"}], []))
        self.assertIn("Gone Mod (not installed)", text)
        self.assertIn("and 1 more", text)
        self.assertIn("None", text)

    def test_only_a_save_from_a_newer_game_names_its_version(self):
        newer = f"v{migrations.CURRENT_VERSION + 1}"
        with tempfile.TemporaryDirectory() as folder:
            for version, wanted in ((newer, newer), (f"v{migrations.CURRENT_VERSION}", None), ("v1", None), (None, None), ([], None)):
                with self.subTest(version=version), open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
                    json.dump({"version": version, "mods": "damaged"}, f)
                self.assertEqual(load_map.load_warnings(folder), (wanted, None))

    def test_a_save_finds_a_mod_that_has_a_new_name(self):
        self.use(units={"Infantry": {"attack": 1}})
        mod = mod_loader.active_mods()[0]
        mod.manifest["old_names"] = ["old_folder"]
        with tempfile.TemporaryDirectory() as folder:
            self.save(folder, [{"id": "old_folder"}])
            self.assertEqual(load_map.load_warnings(folder), (None, None))
        data, other = {"count": 1}, {"count": 2}
        self.assertEqual(mod_loader.with_current_ids({"old_folder": data, "other": other}), {mod.id: data, "other": other})
        self.assertEqual(mod_loader.with_current_ids({"old_folder": data, mod.id: other}), {"old_folder": data, mod.id: other})

    def test_the_player_can_load_the_save_or_stop(self):
        screen = Load_Game()
        mods, newer = "Different Mods", "Newer Save"
        gone = save_mods.DifferentMods([{"id": "Gone Mod", "note": "not installed"}], [])
        for warnings, answers in (((None, None), []), ((None, gone), [(mods, True)]), ((None, gone), [(mods, False)]),
                                  (("v999", None), [(newer, True)]), (("v999", None), [(newer, False)]),
                                  (("v999", gone), [(newer, True), (mods, True)]),
                                  (("v999", gone), [(newer, True), (mods, False)]),
                                  (("v999", gone), [(newer, False)])):
            asked, replies = [], iter(answers)

            def ask(title, text, on_result, **_options):
                asked.append((title, text))
                on_result(next(replies)[1])

            def choose(title, text, choices, **_options):
                asked.append((title, text))
                wanted = "Load" if next(replies)[1] else "Cancel"
                callback = next(choice.callback for choice in choices if choice.label == wanted)
                if callback:
                    callback()

            with self.subTest(warnings=warnings, answers=answers), mock.patch.object(screen, "go_to") as go_to, \
                    mock.patch.object(dialogs, "ask_choice", choose), \
                    mock.patch("screens.menus.load_game.load_warnings", return_value=warnings), \
                    mock.patch.object(dialogs, "ask_yes_no", ask):
                screen.load_specific_save("save")
                self.assertEqual([title for title, _text in asked], [title for title, _answer in answers])
                self.assertEqual(go_to.called, all(answer for _title, answer in answers))
                for title, text in asked:
                    self.assertIn("v999" if title == newer else "Gone Mod", text)

    def test_cosmetic_mods_are_not_listed(self):
        self.use(text={"TIMEOUT": "No answer."})
        self.assertEqual(mod_loader.gameplay_mods(), [])


if __name__ == "__main__":
    unittest.main()

"""Guards the persisted settings format.

Two contracts are load-bearing and neither is checked by anything else:

- the JSON key set written to data/json/settings_config.json

Both used to be restated five times across keybind_io, queries and main. They
are derived from one table now, which means a careless edit to that table could
silently shuffle every player's saved settings. The golden lists below are
written out by hand on purpose: they have to fail loudly if the table moves.
"""

import unittest
from types import SimpleNamespace
from unittest import mock


import data.constants as c
from tests.stub_map_screen import MapDouble, map_double
from data.io import settings_schema
from data import migrations

# Current keys written to the settings file.
GOLDEN_JSON_KEYS = {
    "sfx_volume", "music_volume", "num_players", "ai_mode",
    "gemini_api_key", "chatgpt_api_key", "claude_api_key", "ollama_base_url",
    "gemini_model", "chatgpt_model", "claude_model", "ollama_model",
    "ai_immersion_level", "music_pitch", "sfx_pitch", "target_fps",
    "ai_threads", "show_fps", "show_turn_counter", "disable_popup_confirmations", "autosave_interval_turns", "show_strategic_intro_popup", "saves_dir",
    "custom_scenarios_dir", "ocean_light_color", "ocean_dark_color",
    "tournament_saves_dir", "checkerboard_water",
    "deepseek_api_key", "kimi_api_key", "deepseek_model", "kimi_model",
    "unit_art_style", "map_navigation_mode",
    "orders_key_changes_screen", "economy_key_changes_screen",
    "battle_display_mode",
    "mouse_button_actions",
    "army_group_animations",
    "compact_unit_markers", "compact_unit_marker_zoom",
    "music_pitch_timeline",
    "show_unclaimed",
    "center_on_clicked_unit",
    "openrouter_api_key", "openrouter_model",
    "custom_base_url", "custom_api_key", "custom_model",
    "checkerboard_gradient_strength",
    "checkerboard_scroll_speed",
    "tactical_infantry_songs", "tactical_tank_songs",
    "control_mode",
    "show_tactical_intro_popup",
    "prompt_injection_protection",
}


class SchemaContractTests(unittest.TestCase):
    def test_json_keys_use_current_names(self):
        """Writers use current names. Legacy reader tests protect older files."""
        on_disk = {field.json_key for field in settings_schema.SETTINGS_FIELDS}
        self.assertEqual(on_disk, GOLDEN_JSON_KEYS)

    def test_autosave_interval_stays_within_the_slider_range(self):
        default = settings_schema.defaults()["autosave_interval_turns"]
        low, high = c.MIN_AUTOSAVE_INTERVAL_TURNS, c.MAX_AUTOSAVE_INTERVAL_TURNS
        self.assertEqual(settings_schema.from_json_dict({})["autosave_interval_turns"], default)
        for saved, expected in ((low - 1, low), (high + 1, high), (high, high), ("bad", default), (True, default)):
            with self.subTest(saved=saved):
                loaded = settings_schema.from_json_dict({"autosave_interval_turns": saved})
                self.assertEqual(loaded["autosave_interval_turns"], expected)

    def test_obsolete_turn_budget_is_not_written(self):
        loaded = settings_schema.from_json_dict({"ai_turn_budget_seconds": 10})
        self.assertNotIn("ai_turn_budget_seconds", settings_schema.to_json_dict(loaded))

    def test_every_field_has_a_usable_default(self):
        for name, value in settings_schema.defaults().items():
            with self.subTest(setting=name):
                self.assertIsNotNone(value)


class RoundTripTests(unittest.TestCase):
    def test_compact_unit_marker_preferences_load_old_settings_and_round_trip(self):
        names = ("compact_unit_markers", "compact_unit_marker_zoom")
        legacy = settings_schema.from_json_dict({})
        self.assertTrue(legacy[names[0]])
        self.assertEqual(legacy[names[1]], c.DEFAULT_COMPACT_UNIT_MARKER_ZOOM)

        saved = settings_schema.to_json_dict(dict(compact_unit_markers=False, compact_unit_marker_zoom=3.4))
        loaded = settings_schema.from_json_dict(saved)
        self.assertEqual([loaded[name] for name in names], [False, 3.4])
        malformed = settings_schema.from_json_dict(dict(compact_unit_markers="false", compact_unit_marker_zoom=float("nan")))
        self.assertEqual([malformed[name] for name in names], [legacy[name] for name in names])

    def test_tutorial_preferences_round_trip_independently(self):
        for strategic in (False, True):
            for tactical in (False, True):
                with self.subTest(strategic=strategic, tactical=tactical):
                    choices = {"show_strategic_intro_popup": strategic, "show_tactical_intro_popup": tactical}
                    saved = settings_schema.to_json_dict(choices)
                    loaded = settings_schema.from_json_dict(saved)
                    self.assertEqual({key: loaded[key] for key in choices}, choices)
                    self.assertNotIn("show_intro_popup", saved)
                    self.assertEqual(settings_schema.read_setting(loaded, settings_schema.intro_popup_setting(False)), strategic)
                    self.assertEqual(settings_schema.read_setting(loaded, settings_schema.intro_popup_setting(True)), tactical)

    def test_older_tutorial_preference_supplies_both_modes_without_overriding_current_choices(self):
        for enabled in (False, True):
            for current in ({}, {"show_strategic_intro_popup": not enabled}, {"show_tactical_intro_popup": not enabled}):
                with self.subTest(enabled=enabled, current=current):
                    legacy = dict(current, show_intro_popup=enabled, future_setting="preserved")
                    expected = dict(show_strategic_intro_popup=enabled, show_tactical_intro_popup=enabled)
                    expected.update(current)
                    loaded = settings_schema.from_json_dict(legacy)
                    migrated = migrations.migrate_setting_names(dict(legacy))
                    for name, value in expected.items():
                        self.assertEqual(loaded[name], value)
                        self.assertEqual(migrated[name], value)
                    self.assertNotIn("show_intro_popup", migrated)
                    self.assertEqual(migrated["future_setting"], "preserved")
                    self.assertEqual(migrations.migrate_setting_names(dict(migrated)), migrated)
                    self.assertEqual(settings_schema.from_json_dict(settings_schema.to_json_dict(legacy)), loaded)

    def test_controller_writer_saves_fields_declared_only_in_the_schema(self):
        from types import SimpleNamespace
        from data import queries

        field = settings_schema.SettingField("fixture_setting", "fixture_setting", lambda: "default", None)
        controller = SimpleNamespace(keybinds={"BACK": None}, fixture_setting="selected")
        with mock.patch.object(settings_schema, "SETTINGS_FIELDS", (*settings_schema.SETTINGS_FIELDS, field)), \
                mock.patch.object(queries, "save_cached_json") as save:
            queries.save_global_settings(controller)

        cache_name, saved = save.call_args.args
        self.assertEqual(cache_name, "settings")
        self.assertEqual(saved["fixture_setting"], "selected")
        self.assertEqual(saved["keybinds"], {"BACK": None})

    def test_older_tutorial_settings_load_and_save_independent_choices_on_disk(self):
        import json
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from data import queries
        from data.io import keybind_io
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary, "settings.json")
            path.write_text(json.dumps({"show_intro_popup": False}), encoding="utf-8")
            entry = {"path": str(path), "data": None}
            with mock.patch.dict(queries._JSON_CACHE, {"settings": entry}), mock.patch.object(keybind_io, "CONFIG_PATH", str(path)):
                loaded = keybind_io.load_settings_result({}).values
                self.assertFalse(loaded["show_strategic_intro_popup"])
                self.assertFalse(loaded["show_tactical_intro_popup"])
                controller = SimpleNamespace(**loaded, keybinds={})
                controller.show_tactical_intro_popup = True
                queries.save_global_settings(controller)
                entry["data"] = None
                self.assertEqual(keybind_io.load_settings_result({}).values, settings_schema.from_controller(controller))
                self.assertNotIn("show_intro_popup", json.loads(path.read_text(encoding="utf-8")))

    def test_control_mode_round_trip_and_older_settings_default(self):
        for mode in c.CONTROL_MODES:
            saved = settings_schema.to_json_dict({"control_mode": mode})
            self.assertEqual(settings_schema.from_json_dict(saved)["control_mode"], mode)
        for saved in ({}, {"control_mode": "UNKNOWN"}, {"control_mode": None}):
            self.assertEqual(settings_schema.from_json_dict(saved)["control_mode"],
                             settings_schema.defaults()["control_mode"])

    def test_tactical_song_lists_round_trip_and_older_settings_default(self):
        for name in ("tactical_infantry_songs", "tactical_tank_songs"):
            with self.subTest(setting=name):
                values = settings_schema.defaults()
                values[name] = ["assets/music/Fixture/one.ogg", "assets/music/Fixture/two.json"]
                saved = settings_schema.to_json_dict(values)
                self.assertEqual(settings_schema.from_json_dict(saved)[name], values[name])
                controller = SimpleNamespace()
                with mock.patch.object(c, "MUSIC_DIR", "assets/local/music"):
                    settings_schema.apply_to_controller(controller, settings_schema.from_json_dict(saved))
                self.assertEqual(getattr(controller, name), ["assets/local/music/Fixture/one.ogg", "assets/local/music/Fixture/two.json"])
                self.assertEqual(settings_schema.to_json_dict(settings_schema.from_controller(controller))[name], values[name])
                saved.pop(name)
                self.assertEqual(settings_schema.from_json_dict(saved)[name],
                                 settings_schema.defaults()[name])

    def test_malformed_tactical_song_lists_keep_only_song_paths(self):
        saved = {"tactical_infantry_songs": ["assets\\music\\Fixture\\one.ogg", 3, "", None],
                 "tactical_tank_songs": "assets/music/Fixture/not-a-list.ogg"}
        loaded = settings_schema.from_json_dict(saved)
        self.assertEqual(loaded["tactical_infantry_songs"], ["assets/music/Fixture/one.ogg"])
        self.assertEqual(loaded["tactical_tank_songs"], [])

    def sample(self):
        values = settings_schema.defaults()
        values.update({"num_players": 3, "ai_mode": "OPENROUTER", "target_fps": 144,
                       "checkerboard_scroll_speed": 37,
                       "openrouter_api_key": "test-key", "openrouter_model": "inclusionai/test-ling-model",
                       "show_fps": False, "show_unclaimed": False, "saves_dir": "elsewhere",
                       "ocean_light_color": (1, 2, 3)})
        return values

    def test_json_round_trip(self):
        values = self.sample()
        self.assertEqual(settings_schema.from_json_dict(settings_schema.to_json_dict(values)),
                         values)

    def test_colors_come_back_as_tuples(self):
        """JSON has no tuple type, so a color saved as a list has to be
        coerced or it stops comparing equal to the constants."""
        values = settings_schema.from_json_dict({"ocean_light_color": [4, 5, 6]})
        self.assertEqual(values["ocean_light_color"], (4, 5, 6))

    def test_conversation_colors_are_not_global_settings(self):
        saved = {"conversation_colors": {"A": [1, 2, 3]}}
        self.assertNotIn("conversation_colors", settings_schema.from_json_dict(saved))
        self.assertNotIn("conversation_colors", settings_schema.to_json_dict(saved))

    def test_missing_keys_fall_back_to_defaults(self):
        values = settings_schema.from_json_dict({})
        self.assertEqual(values, settings_schema.defaults())

    def test_mouse_actions_normalize_partial_or_invalid_saved_data(self):
        values = settings_schema.from_json_dict({
            "mouse_button_actions": {
                "left": {"box_select_units": False, "pan_map": True, "exclude_orders": True, "unknown": True},
                "middle": "not an action mapping",
                "right": {"pan_map": False, "exclude_orders": True},
            }})
        actions = values["mouse_button_actions"]
        defaults = c.default_mouse_button_actions()
        self.assertFalse(actions["left"]["box_select_units"])
        self.assertEqual(actions["left"]["select_units"], defaults["left"]["select_units"])
        self.assertTrue(actions["left"]["pan_map"])
        self.assertTrue(actions["left"]["exclude_orders"])
        self.assertNotIn("unknown", actions["left"])
        self.assertEqual(actions["middle"], defaults["middle"])
        self.assertFalse(actions["right"]["pan_map"])
        self.assertFalse(actions["right"]["exclude_orders"])

    def test_legacy_key_names_are_still_read(self):
        """Settings files in the wild still use these older names."""
        values = settings_schema.from_json_dict(
            {"api_key": "legacy-gemini", "music_speed": 0.9, "sfx_speed": 0.1})
        self.assertEqual(values["gemini_api_key"], "legacy-gemini")
        self.assertEqual(values["music_pitch"], 0.9)
        self.assertEqual(values["sfx_pitch"], 0.1)

    def test_invalid_music_pitch_timeline_falls_back_to_static(self):
        values = settings_schema.from_json_dict({"music_pitch_timeline": "FAST"})
        self.assertEqual(values["music_pitch_timeline"], c.MUSIC_PITCH_TIMELINE_STATIC)


class ControllerTests(unittest.TestCase):
    class Fake:
        pass

    def test_apply_then_read_back(self):
        controller = self.Fake()
        values = settings_schema.defaults()
        values["num_players"] = 4
        settings_schema.apply_to_controller(controller, values)
        self.assertEqual(controller.num_players, 4)
        self.assertEqual(settings_schema.from_controller(controller), values)

    def test_reading_a_bare_controller_gives_defaults(self):
        self.assertEqual(settings_schema.from_controller(self.Fake()),
                         settings_schema.defaults())


class LegacyNamingTests(unittest.TestCase):
    LEGACY_SETTINGS = {
        "ai_mode": "LING", "ling_api_key": "old-key", "ling_model": "vendor/old-model",
        "ollama_api_key": "http://localhost:12345/api/chat",
    }

    def test_legacy_json_loads_and_writes_current_names(self):
        values = settings_schema.from_json_dict(self.LEGACY_SETTINGS)
        self.assertEqual(values["ai_mode"], "OPENROUTER")
        self.assertEqual(values["openrouter_api_key"], "old-key")
        self.assertEqual(values["openrouter_model"], "vendor/old-model")
        self.assertEqual(values["ollama_base_url"], self.LEGACY_SETTINGS["ollama_api_key"])
        saved = settings_schema.to_json_dict(values)
        for key in self.LEGACY_SETTINGS.keys() - {"ai_mode"}:
            self.assertNotIn(key, saved)
        self.assertEqual(settings_schema.from_json_dict(saved), values)
        self.assertEqual(settings_schema.to_json_dict(self.LEGACY_SETTINGS), saved)

    def test_current_keys_win_even_when_empty(self):
        mixed = dict(self.LEGACY_SETTINGS, ai_mode="OLLAMA", openrouter_api_key="",
                     openrouter_model="vendor/current-model", ollama_base_url="")
        values = settings_schema.from_json_dict(mixed)
        self.assertEqual(values["ai_mode"], "OLLAMA")
        self.assertEqual(values["openrouter_api_key"], "")
        self.assertEqual(values["openrouter_model"], "vendor/current-model")
        self.assertEqual(values["ollama_base_url"], "")
        settings_schema.migrate_setting_names(mixed)
        self.assertEqual(settings_schema.from_json_dict(mixed), values)

    def test_a_saved_claude_model_is_kept(self):
        """The player's choice stands, including the older default, which a
        settings file cannot tell apart from a model the player picked."""
        for model in ("claude-3-haiku-20240307", "vendor-chosen-model"):
            with self.subTest(model=model):
                saved = {"claude_model": model}
                self.assertEqual(settings_schema.from_json_dict(saved)["claude_model"], model)
                self.assertEqual(settings_schema.to_json_dict(saved)["claude_model"], model)

    def test_new_settings_use_the_current_claude_default(self):
        self.assertEqual(settings_schema.from_json_dict({})["claude_model"],
                         c.DEFAULT_CLAUDE_MODEL)

    def test_cache_migration_preserves_unknown_fields_and_runs_once(self):
        import json
        import tempfile
        from pathlib import Path
        from data import queries
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "settings.json"
            legacy = dict(self.LEGACY_SETTINGS, future_setting={"enabled": False}, keybinds={"BACK": None})
            path.write_text(json.dumps(legacy), encoding="utf-8")
            with mock.patch.dict(queries._JSON_CACHE, {"settings": {"path": str(path), "data": None}}), \
                    mock.patch.object(migrations.settings, "migrate_setting_names",
                                      wraps=migrations.settings.migrate_setting_names) as migrate:
                settings = queries.get_settings()
                self.assertIs(queries.get_settings(), settings)
                migrate.assert_called_once()
                self.assertEqual(settings["ai_mode"], "OPENROUTER")
                self.assertEqual(settings["future_setting"], legacy["future_setting"])
                self.assertEqual(settings["keybinds"], legacy["keybinds"])
                expected = dict(settings)
                self.assertIs(settings_schema.migrate_setting_names(settings), settings)
                self.assertEqual(settings, expected)
                queries.save_cached_json("settings", settings)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)


class SaveSignatureTests(unittest.TestCase):
    def test_from_controller_supplies_every_parameter(self):
        controller = ControllerTests.Fake()
        settings_schema.apply_to_controller(controller, settings_schema.defaults())
        self.assertEqual(set(settings_schema.from_controller(controller)),
                         {field.name for field in settings_schema.SETTINGS_FIELDS})


class RuntimeMirrorTests(unittest.TestCase):
    """data.constants mirrors a few settings for code too low-level to reach
    the Controller. Six call sites used to copy them across by hand."""

    def test_only_the_named_settings_are_mirrored(self):
        for name in c.RUNTIME_SETTINGS:
            with self.subTest(setting=name):
                self.assertIn(name, GOLDEN_JSON_KEYS)

    def test_every_mirrored_constant_exists(self):
        for constant in c.RUNTIME_SETTINGS.values():
            with self.subTest(constant=constant):
                self.assertTrue(hasattr(c, constant))

    def test_applying_writes_the_constants(self):
        originals = {n: getattr(c, n) for n in c.RUNTIME_SETTINGS.values()}
        try:
            c.apply_runtime_settings({"saves_dir": "somewhere",
                                      "checkerboard_water": not originals["CHECKERBOARD_WATER"]})
            self.assertEqual(c.SAVES_DIR, "somewhere")
            self.assertEqual(c.CHECKERBOARD_WATER, not originals["CHECKERBOARD_WATER"])
        finally:
            for name, value in originals.items():
                setattr(c, name, value)

    def test_settings_it_was_not_given_are_left_alone(self):
        """A screen that changed one setting passes just that one."""
        before = c.SCENARIOS_CUSTOM_DIR
        c.apply_runtime_settings({"saves_dir": c.SAVES_DIR})
        self.assertEqual(c.SCENARIOS_CUSTOM_DIR, before)


class SettingsCategoryTests(unittest.TestCase):
    def setUp(self):
        import pygame
        from types import SimpleNamespace
        from screens.menus import settings
        pygame.font.init()
        self.pygame = pygame
        self.settings = settings
        self.controller = SimpleNamespace(**settings_schema.defaults(), keybinds={}, touch_input=mock.Mock())
        for constant in c.RUNTIME_SETTINGS.values():
            self.addCleanup(setattr, c, constant, getattr(c, constant))
        settings_cache = mock.patch.object(settings.queries, "get_settings", return_value={})
        save = mock.patch.object(settings.queries, "save_cached_json")
        images = mock.patch.object(settings.ui_bars, "get_ui_image", return_value=pygame.Surface((20, 20)))
        for patch in (settings_cache, save, images):
            patch.start()
            self.addCleanup(patch.stop)
        self.save = settings.queries.save_cached_json
        self.screen = settings.Settings(self.controller)

    def find(self, matches):
        """Return a matching control, scrolling the General list until its center is inside the list."""
        scroll = self.screen.scroll
        while True:
            for element in self.screen.elements:
                if matches(element) and (not getattr(element, "is_scrollable", False) or scroll.content_rect.collidepoint(element.rect.center)):
                    return element
            self.assertGreater(scroll.value, scroll.limit, "The control is not on this page")
            self.screen.handle_list_scroll(self.pygame.event.Event(self.pygame.MOUSEWHEEL, x=0, y=-1))

    def click(self, label):
        self.screen.scroll.value = 0
        self.screen.refresh_ui()
        self.press(self.find(lambda element: element.text == label).rect.center)

    def press(self, position):
        with mock.patch.object(self.pygame.mouse, "get_pos", return_value=position):
            for kind in (self.pygame.MOUSEBUTTONDOWN, self.pygame.MOUSEBUTTONUP):
                self.screen.handle_events([self.pygame.event.Event(kind, button=1, pos=position)])

    def test_general_list_scrolls_to_every_option_and_keeps_its_position(self):
        seen = set()
        scroll = self.screen.scroll
        while True:
            seen.update(element.callback for element in self.screen.elements if getattr(element, "is_scrollable", False) and element.text != "?")
            if scroll.value == scroll.limit:
                break
            self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEWHEEL, x=0, y=-1)])
        for callback in (self.screen.toggle_turn_counter, self.screen.toggle_popup_confirmations, self.screen.cycle_control_mode,
                         self.screen.toggle_map_navigation_mode, self.screen.toggle_center_on_clicked_unit, self.screen.toggle_show_unclaimed,
                         self.screen.toggle_army_group_animations, self.screen.toggle_battle_display_mode, self.screen.toggle_compact_unit_markers,
                         self.screen.toggle_full, self.screen.toggle_fps, self.screen.toggle_checkerboard_water):
            self.assertIn(callback, seen)

        from types import SimpleNamespace
        self.assertLess(scroll.value, 0)
        before = scroll.value
        states = {name: object() for name in ("MAP", "MENU", "REALTIME_LOBBY", "REALTIME_REMOTE_LOBBY", "KEYBINDS")}
        self.screen.on_enter(SimpleNamespace(states=states), states["KEYBINDS"])
        self.assertEqual(scroll.value, before)

    def test_slider_drag_does_not_scroll_the_general_list(self):
        slider = self.screen.fps_slider
        start = slider.handle_rect.center
        inside_list = self.screen.scroll.content_rect.center
        self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEBUTTONDOWN, button=1, pos=start)])
        self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEMOTION, pos=inside_list, rel=(-300, -100), mobile_touch=True)])
        self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEWHEEL, x=0, y=-1)])
        self.assertTrue(slider.dragging)
        self.assertEqual(self.screen.scroll.value, 0)
        self.assertEqual(self.controller.target_fps, c.MIN_TARGET_FPS)

    def test_dragging_the_general_list_scrolls_without_pressing_an_option(self):
        before = settings_schema.from_controller(self.controller)
        start = self.find(lambda element: element.callback == self.screen.toggle_show_unclaimed).rect.center
        end = (start[0], start[1] - 60)
        with mock.patch.object(self.pygame.mouse, "get_pos", return_value=start):
            self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEBUTTONDOWN, button=1, pos=start)])
        with mock.patch.object(self.pygame.mouse, "get_pos", return_value=end):
            self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEMOTION, pos=end, rel=(0, -60), buttons=(1, 0, 0))])
            self.screen.handle_events([self.pygame.event.Event(self.pygame.MOUSEBUTTONUP, button=1, pos=end)])
        self.assertLess(self.screen.scroll.value, 0)
        self.assertEqual(settings_schema.from_controller(self.controller), before)

    def test_center_on_clicked_unit_starts_on_and_can_be_saved_and_reset(self):
        self.assertTrue(settings_schema.from_json_dict({"show_fps": False})["center_on_clicked_unit"])
        for enabled in (False, True, False):
            self.press(self.find(lambda element: element.callback == self.screen.toggle_center_on_clicked_unit).rect.center)
            saved = self.save.call_args.args[1]
            self.assertEqual(settings_schema.from_json_dict(saved)["center_on_clicked_unit"], enabled)
            self.assertEqual(c.CENTER_ON_CLICKED_UNIT, enabled)
        self.screen.reset_category_defaults()
        self.assertTrue(self.save.call_args.args[1]["center_on_clicked_unit"])
        self.assertTrue(c.CENTER_ON_CLICKED_UNIT)

    def test_tutorial_controls_save_independent_choices_and_reset_both(self):
        for tactical_mode, label in ((False, "Show Strategic Tutorial"), (True, "Show Tactical Tutorial")):
            with self.subTest(tactical_mode=tactical_mode):
                name = settings_schema.intro_popup_setting(tactical_mode)
                other = settings_schema.intro_popup_setting(not tactical_mode)
                before = getattr(self.controller, name)
                other_before = getattr(self.controller, other)
                self.click(f"{label}: {'ON' if before else 'OFF'}")
                saved = self.save.call_args.args[1]
                self.assertEqual(saved[name], not before)
                self.assertEqual(saved[other], other_before)
                self.assertEqual(getattr(self.screen, name), not before)
                self.assertEqual(getattr(self.controller, name), not before)
        self.screen.reset_category_defaults()
        for name in ("show_strategic_intro_popup", "show_tactical_intro_popup"):
            self.assertEqual(getattr(self.controller, name), settings_schema.defaults()[name])

    def test_general_includes_interface_controls_and_display_options(self):
        self.assertEqual(self.screen.sub_state, "GENERAL")
        self.assertEqual(dict(self.screen.categories())[self.screen.sub_state], "General")
        self.assertNotIn("GAME", dict(self.screen.categories()))
        self.assertNotIn("CONTROLS", dict(self.screen.categories()))
        before_unclaimed = self.controller.show_unclaimed
        before_mode = self.controller.control_mode
        before_fps = self.controller.show_fps
        self.click(f"Show Unassigned: {'ON' if before_unclaimed else 'OFF'}")
        self.click(f"Controls: {before_mode.title()}")
        self.assertEqual(self.controller.show_unclaimed, not before_unclaimed)
        self.assertNotEqual(self.controller.control_mode, before_mode)
        self.click(f"Show FPS: {'ON' if before_fps else 'OFF'}")
        self.assertEqual(self.controller.show_fps, not before_fps)
        self.assertIsNotNone(self.screen.checkerboard_gradient_slider)
        self.assertIsNotNone(self.screen.checkerboard_speed_slider)
        self.assertEqual(self.screen.sub_state, "GENERAL")
        self.click("Keybinds")
        self.assertEqual(self.screen.next_state, "KEYBINDS")

    def test_turn_counter_starts_off_and_can_be_saved_and_reset(self):
        self.assertFalse(settings_schema.from_json_dict({})["show_turn_counter"])
        for enabled in (True, False, True):
            button = self.find(lambda element: element.callback == self.screen.toggle_turn_counter)
            self.click(button.text)
            saved = self.save.call_args.args[1]
            self.assertEqual(settings_schema.from_json_dict(saved)["show_turn_counter"], enabled)
            self.assertEqual(c.SHOW_TURN_COUNTER, enabled)
        self.screen.reset_category_defaults()
        self.assertFalse(self.save.call_args.args[1]["show_turn_counter"])
        self.assertFalse(c.SHOW_TURN_COUNTER)

    def test_only_disabling_popup_confirmations_asks_twice(self):
        self.assertFalse(settings_schema.from_json_dict({})["disable_popup_confirmations"])

        def toggle():
            button = self.find(lambda element: element.callback == self.screen.toggle_popup_confirmations)
            self.click(button.text)

        with mock.patch.object(self.settings.dialogs, "ask_yes_no") as ask, mock.patch.object(self.screen, "draw"):
            for answers in ((False,), (True, False), (True, True)):
                self.assertFalse(c.DISABLE_POPUP_CONFIRMATIONS)
                ask.reset_mock()
                toggle()
                for answer in answers:
                    ask.call_args.args[2](answer)
                self.assertEqual(ask.call_count, 2 if answers[0] else 1)
            self.assertTrue(c.DISABLE_POPUP_CONFIRMATIONS)
            self.assertTrue(self.save.call_args.args[1]["disable_popup_confirmations"])
            ask.reset_mock()
            toggle()
            ask.assert_not_called()
        self.assertFalse(c.DISABLE_POPUP_CONFIRMATIONS)
        self.assertFalse(self.save.call_args.args[1]["disable_popup_confirmations"])
        self.screen._set_popup_confirmations_disabled(True)
        self.screen.reset_category_defaults()
        self.assertFalse(c.DISABLE_POPUP_CONFIRMATIONS)

    def test_compact_unit_marker_slider_drags_and_keeps_its_value_when_disabled(self):
        slider = self.screen.compact_unit_marker_zoom_slider
        start = slider.handle_rect.center
        end = slider.rect.center
        for kind, pos, fields in (
            (self.pygame.MOUSEBUTTONDOWN, start, {"button": 1}),
            (self.pygame.MOUSEMOTION, end, {"mobile_touch": True}),
            (self.pygame.MOUSEBUTTONUP, end, {"button": 1}),
        ):
            self.screen.handle_events([self.pygame.event.Event(kind, pos=pos, **fields)])
        zoom = self.controller.compact_unit_marker_zoom
        self.assertGreater(zoom, c.DEFAULT_COMPACT_UNIT_MARKER_ZOOM)
        self.assertEqual(self.save.call_args.args[1]["compact_unit_marker_zoom"], zoom)
        self.assertEqual(c.COMPACT_UNIT_MARKER_ZOOM, zoom)

        for enabled in (False, True):
            button = self.find(lambda element: element.callback == self.screen.toggle_compact_unit_markers)
            self.click(button.text)
            self.assertEqual(c.COMPACT_UNIT_MARKERS, enabled)
            self.assertEqual(self.screen.compact_unit_marker_zoom_slider.disabled, not enabled)
            self.assertEqual(self.save.call_args.args[1]["compact_unit_marker_zoom"], zoom)

        self.screen.reset_category_defaults()
        self.assertEqual(self.controller.compact_unit_marker_zoom, c.DEFAULT_COMPACT_UNIT_MARKER_ZOOM)

    def test_settings_refresh_reads_both_tutorial_opt_outs(self):
        from types import SimpleNamespace
        app = SimpleNamespace(states={name: object() for name in ("MAP", "REALTIME_LOBBY", "REALTIME_REMOTE_LOBBY", "CUSTOM_BATTLE", "MENU")})
        saved = {"show_strategic_intro_popup": False, "show_tactical_intro_popup": True}
        with mock.patch.object(self.settings.queries, "get_settings", return_value=saved):
            self.screen.on_enter(app, app.states["MENU"])
        for name, enabled in saved.items():
            self.assertEqual(getattr(self.screen, name), enabled)
            self.assertEqual(getattr(self.controller, name), enabled)

    def test_category_clicks_replace_controls_and_clear_text_focus(self):
        self.controller.ai_mode = self.screen.ai_mode = "GEMINI"
        self.click("LLM AI")
        field = self.screen.ai_fields["MOD"]
        field.active = True
        field.on_change("player-model")
        self.assertTrue(self.screen.text_input_active)
        self.click("General")
        self.assertFalse(self.screen.text_input_active)
        self.assertEqual(self.screen.ai_fields, {})
        self.assertFalse(any(item.text.startswith("LLM AI:") for item in self.screen.elements))
        self.assertIsNotNone(self.screen.fps_slider)
        self.click("LLM AI")
        self.assertEqual(self.screen.ai_fields["MOD"].text, "player-model")
        self.screen.save_and_go_back(execute_exit=False)
        self.assertEqual(self.save.call_args.args[1]["gemini_model"], "player-model")

    def test_standalone_settings_and_preview_omit_ai_and_paths_and_reject_their_navigation(self):
        for exported_game in (True, False):
            with self.subTest(exported_game=exported_game), mock.patch.object(self.settings.standalone_game, "IS_STANDALONE", exported_game), mock.patch.object(self.settings.standalone_game, "export_settings", return_value={}):
                screen = self.settings.Settings(self.controller, standalone=None if exported_game else True, preview=not exported_game)
                self.assertEqual(tuple(dict(screen.categories())), ("GENERAL",))
                for label in ("LLM AI", "Default Paths"):
                    self.assertFalse(any(element.text == label for element in screen.elements))
                category_labels = set(dict(screen.categories()).values())
                self.assertFalse(any(element.text in category_labels for element in screen.elements))
                self.assertEqual(screen.sub_state, "GENERAL")
                for category in ("AI", "FILES"):
                    screen.set_sub_state(category)
                    self.assertEqual(screen.sub_state, "GENERAL")
                    self.assertEqual(screen.ai_fields, {})
                    # Rebuilding also clears an unavailable category retained by a caller.
                    screen.sub_state = category
                    screen.refresh_ui()
                    self.assertEqual(screen.sub_state, "GENERAL")
                    screen.set_sub_state("GENERAL")

    def test_standalone_settings_controls_still_accept_clicks_and_return_to_the_menu(self):
        with mock.patch.object(self.settings.standalone_game, "IS_STANDALONE", True), mock.patch.object(self.settings.standalone_game, "export_settings", return_value={}):
            self.screen = self.settings.Settings(self.controller)
        before = self.controller.show_fps
        self.click(f"Show FPS: {'ON' if before else 'OFF'}")
        self.assertEqual(self.controller.show_fps, not before)
        self.assertEqual(self.save.call_args.args[1]["show_fps"], not before)
        self.click("Keybinds")
        self.assertEqual(self.screen.next_state, "KEYBINDS")
        self.screen.done, self.screen.next_state = False, None
        self.click("Back")
        self.assertEqual(self.screen.next_state, "MENU")

    def test_regular_settings_keep_ai_and_paths_available(self):
        with mock.patch.object(self.settings.standalone_game, "IS_STANDALONE", False):
            screen = self.settings.Settings(self.controller)
        for category, label in (("AI", "LLM AI"), ("FILES", "Default Paths")):
            next(element for element in screen.elements if element.text == label).callback()
            self.assertEqual(screen.sub_state, category)

    def test_child_screens_return_to_the_category_and_original_context(self):
        from types import SimpleNamespace
        states = {key: object() for key in ("MAP", "MENU", "REALTIME_LOBBY", "REALTIME_REMOTE_LOBBY", "CUSTOM_BATTLE", "UNIT_ART", "KEYBINDS", "MOUSE_SETTINGS")}
        app = SimpleNamespace(states=states)
        for origin in ("MENU", "MAP", "REALTIME_LOBBY", "REALTIME_REMOTE_LOBBY", "CUSTOM_BATTLE"):
            for category, label, target in (("GENERAL", "Unit Art", "UNIT_ART"), ("GENERAL", "Keybinds", "KEYBINDS"), ("GENERAL", "Mouse Settings", "MOUSE_SETTINGS")):
                with self.subTest(origin=origin, target=target):
                    self.screen.on_enter(app, states[origin])
                    self.screen.set_sub_state(category)
                    self.click(label)
                    self.assertEqual(self.screen.next_state, target)
                    self.screen.done = False
                    self.screen.on_enter(app, states[target])
                    self.assertEqual(self.screen.sub_state, category)
                    self.screen.handle_back_key()
                    self.assertEqual(self.screen.next_state, origin)

    def test_category_resets_only_its_preferences_and_saves(self):
        from screens.menus.keybinds import default_keybinds
        changes = dict(target_fps=41, show_fps=True, num_players=7, ai_threads=3, ai_mode="GEMINI", ai_immersion_level="ABSOLUTE", prompt_injection_protection=not settings_schema.defaults()["prompt_injection_protection"], gemini_api_key="kept-key", gemini_model="kept-model", ollama_base_url="http://fixture", music_volume=0.21, unit_art_style="kept-art", control_mode="DESKTOP", saves_dir="fixture-saves", custom_scenarios_dir="fixture-maps", tournament_saves_dir="fixture-tournaments")
        reset_changes = {"GENERAL": ("control_mode", "target_fps", "show_fps"), "AI": ("ai_threads", "ai_mode", "ai_immersion_level", "prompt_injection_protection"), "FILES": ("saves_dir", "custom_scenarios_dir", "tournament_saves_dir")}
        for category, reset_fields in reset_changes.items():
            with self.subTest(category=category):
                for key, value in changes.items():
                    setattr(self.controller, key, value)
                self.controller.keybinds = {"BACK": self.pygame.K_b}
                screen = self.settings.Settings(self.controller)
                screen.set_sub_state(category)
                before = settings_schema.from_controller(self.controller)
                with mock.patch.object(self.settings.ai_handler, "reset_clients"):
                    next(item for item in screen.elements if isinstance(item, self.settings.Button) and item.callback == screen.reset_category_defaults).callback()
                defaults = settings_schema.defaults()
                after = settings_schema.from_controller(self.controller)
                for key in changes:
                    self.assertEqual(after[key], defaults[key] if key in reset_fields else before[key], key)
                self.assertEqual(self.controller.keybinds, default_keybinds() if category == "GENERAL" else {"BACK": self.pygame.K_b})
                saved = self.save.call_args.args[1]
                self.assertEqual(settings_schema.from_json_dict(saved), after)
                for key in reset_fields:
                    if key in c.RUNTIME_SETTINGS:
                        self.assertEqual(getattr(c, c.RUNTIME_SETTINGS[key]), after[key])

    def test_settings_has_no_player_slider_and_reset_preserves_num_players(self):
        self.controller.num_players = 7
        self.screen.refresh_ui()
        self.assertFalse(hasattr(self.screen, "player_slider"))
        self.assertFalse(any(element.text.startswith("Players:") for element in self.screen.elements))
        self.screen.reset_category_defaults()
        self.assertEqual(self.controller.num_players, 7)

    def test_controls_help_opens_the_shared_info_popup(self):
        self.screen.set_sub_state("GENERAL")
        with mock.patch.object(self.settings.dialogs, "show_info") as show_info:
            for help_button in (item for item in self.screen.elements if item.text == "?"):
                help_button.callback()
                if show_info.call_args.args[0] == "Controls":
                    break
            else:
                self.fail("Controls help is missing from General")
        self.assertIsNone(help_button.sound_kind)
        title, body = show_info.call_args.args
        self.assertEqual(title, "Controls")
        for mode in ("Auto", "Mobile", "Desktop"):
            self.assertIn(mode, body)

    def test_general_rebuild_keeps_the_fps_slider_value(self):
        self.screen.set_sub_state("GENERAL")
        self.screen.set_fps(0.37)
        self.screen.refresh_ui()
        self.assertEqual(self.controller.target_fps, 57)
        self.assertEqual(self.screen.fps_slider.value, 0.37)

    def test_general_color_controls_edit_and_reset_only_the_selected_color(self):
        for key, (constant, _default, _title) in self.screen.COLOR_FIELDS.items():
            self.addCleanup(setattr, c, constant, getattr(c, constant))
        for index, key in enumerate(self.screen.COLOR_FIELDS):
            with self.subTest(key=key):
                before = {name: getattr(self.controller, name) for name in self.screen.COLOR_FIELDS}
                chosen = (1, 2, 3)
                with mock.patch.object(self.settings.pickers, "ask_color", side_effect=lambda screen, title, current, callback: callback(chosen)):
                    [button for button in self.screen.elements if button.text == "Edit"][index].callback()
                self.assertEqual(getattr(self.controller, key), chosen)
                self.assertEqual(self.save.call_args.args[1][key], chosen)
                self.assertEqual(getattr(c, self.screen.COLOR_FIELDS[key][0]), chosen)
                for other in before.keys() - {key}:
                    self.assertEqual(getattr(self.controller, other), before[other])
                [button for button in self.screen.elements if button.text == "Reset"][index].callback()
                self.assertEqual(getattr(self.controller, key), settings_schema.defaults()[key])
                self.assertEqual(self.save.call_args.args[1][key], settings_schema.defaults()[key])


class SettingsScreenTests(unittest.TestCase):
    def setUp(self):
        import pygame
        # The initial merged category includes the existing control-screen icons.
        pygame.font.init()
        images = mock.patch("screens.menus.settings.ui_bars.get_ui_image", return_value=pygame.Surface((20, 20)))
        images.start()
        self.addCleanup(images.stop)

    def test_old_ling_url_is_ignored_without_changing_ollama_settings(self):
        old = {"ai_mode": "LING", "ling_base_url": "http://localhost:11434/v1",
               "ling_model": "custom-ling-model", "ollama_model": "existing-local-model",
               "ollama_api_key": "http://localhost:12345/api/chat"}
        restored = settings_schema.from_json_dict(old)
        self.assertEqual(restored["ai_mode"], "OPENROUTER")
        self.assertEqual(restored["ollama_model"], old["ollama_model"])
        self.assertEqual(restored["ollama_base_url"], old["ollama_api_key"])
        self.assertEqual(restored["openrouter_model"], old["ling_model"])
        self.assertNotIn("ling_base_url", restored)
        self.assertNotIn("ling_base_url", settings_schema.to_json_dict(restored))

    def test_openrouter_defaults_for_older_settings(self):
        old_values = {"ai_mode": "KIMI", "kimi_model": "custom-kimi"}
        restored = settings_schema.from_json_dict(old_values)
        self.assertEqual(restored["openrouter_api_key"], "")
        self.assertEqual(restored["openrouter_model"], c.DEFAULT_OPENROUTER_MODEL)
        self.assertEqual(restored["kimi_model"], old_values["kimi_model"])

    def test_llm_ai_info_button_explains_every_level(self):
        from types import SimpleNamespace
        from screens.menus.settings import Settings
        from tests import app_harness
        app_harness.boot()          # a display, which the screen's images need
        for mode in ("OFF", "GEMINI"):
            with self.subTest(mode=mode):
                controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
                controller.ai_mode = mode
                with mock.patch("screens.menus.settings.queries.get_settings", return_value={}), \
                        mock.patch("screens.menus.settings.dialogs.show_info") as show_info:
                    screen = Settings(controller)
                    screen.set_sub_state("AI")
                    info = next(item for item in screen.elements if item.text == "?")
                    info.callback()
                title, text = show_info.call_args.args
                self.assertEqual(title, "LLM AI")
                for level in c.AI_IMMERSION_LEVELS:
                    self.assertIn(f"{level} AI", text)

    def test_openrouter_button_editing_switching_and_save(self):
        import pygame
        from types import SimpleNamespace
        from screens.menus.settings import Settings
        from screens.menus import settings as settings_screen
        pygame.font.init()
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "GEMINI"
        with mock.patch("screens.menus.settings.queries.get_settings", return_value={}), \
                mock.patch("map_logic.ai.ai_handler.reset_clients") as reset_clients, \
                mock.patch("screens.menus.settings.queries.save_global_settings") as save:
            screen = Settings(controller)
            screen.set_sub_state("AI")
            next(item for item in screen.elements if item.text == "OpenRouter").callback()
            self.assertEqual(controller.ai_mode, "OPENROUTER")
            self.assertEqual(screen.get_field("MOD"), c.DEFAULT_OPENROUTER_MODEL)
            key_y = next(y for box, _x, y, _ in screen.ai_field_rows() if box == "KEY")
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN,
                button=1, pos=(settings_screen.SETTINGS_BOX_X + 5, key_y + 5))])
            self.assertEqual(screen.active_input, "OPENROUTER_KEY")
            self.assertEqual([box for box, _x, _y, _label in screen.ai_field_rows()], ["KEY", "MOD"])
            screen.set_field("KEY", " test-key ")
            mod_y = next(y for box, _x, y, _ in screen.ai_field_rows() if box == "MOD")
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN,
                button=1, pos=(settings_screen.SETTINGS_BOX_X + 5, mod_y + 5))])
            self.assertEqual(screen.active_input, "OPENROUTER_MOD")
            screen.set_field("MOD", "")
            screen.handle_events([pygame.event.Event(
                pygame.KEYDOWN, key=pygame.K_v, unicode="vendor/test-chat-model", mod=0)])
            self.assertEqual(controller.openrouter_model, "vendor/test-chat-model")
            self.assertEqual(controller.openrouter_api_key, "test-key")
            screen.set_ai_mode("KIMI")
            self.assertIsNone(screen.active_input)
            screen.set_ai_mode("OPENROUTER")
            self.assertEqual(screen.get_field("MOD"), controller.openrouter_model)
            next(item for item in screen.elements if item.text == "X").callback()
            self.assertEqual(controller.openrouter_api_key, "")
            self.assertIsNone(screen.active_input)
            screen.toggle_ai_enabled()
            screen.toggle_ai_enabled()
            self.assertEqual(controller.ai_mode, "OPENROUTER")
            screen.save_and_go_back(execute_exit=False)
            save.assert_called_once_with(controller)
            self.assertTrue(reset_clients.called)

    def test_custom_server_fields_edit_and_save(self):
        """Custom has three boxes: the server URL, the model, and a key that
        a local server does not need."""
        import pygame
        from types import SimpleNamespace
        from data import queries
        from data.io import keybind_io
        from map_logic.ai import ai_settings
        from screens.menus.settings import Settings
        pygame.font.init()
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "GEMINI"
        with mock.patch("screens.menus.settings.queries.get_settings", return_value={}):
            screen = Settings(controller)
            screen.set_sub_state("AI")
            next(item for item in screen.elements if item.text == "CUSTOM").callback()
            self.assertEqual(controller.ai_mode, "CUSTOM")
            rows = {box: (x, y) for box, x, y, _label in screen.ai_field_rows()}
            self.assertEqual(set(rows), {"URL", "MOD", "KEY"})
            for box, text in (("URL", "http://localhost:8080/v1"), ("MOD", "qwen-test"),
                              ("KEY", "")):
                x, y = rows[box]
                screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN,
                                                         button=1, pos=(x + 5, y + 5))])
                self.assertEqual(screen.active_input, f"CUSTOM_{box}")
                screen.set_field(box, text)
        self.assertEqual((controller.custom_base_url, controller.custom_model, controller.custom_api_key),
                         ("http://localhost:8080/v1", "qwen-test", ""))
        with mock.patch.object(queries, "save_cached_json") as save:
            queries.save_global_settings(controller)
        saved = save.call_args.args[1]
        with mock.patch.object(keybind_io.os.path, "exists", return_value=True), \
                mock.patch.object(queries, "get_settings", return_value=saved):
            self.assertEqual(keybind_io.load_settings_result({}).values,
                             settings_schema.from_controller(controller))
            self.assertEqual(ai_settings.get_custom_url(), "http://localhost:8080/v1/chat/completions")
            self.assertEqual(ai_settings.get_custom_model(), "qwen-test")

    def test_the_custom_url_names_the_chat_endpoint_once(self):
        from map_logic.ai import ai_settings
        for saved, expected in (("", ""), ("  ", ""),
                                ("http://localhost:8080/v1/", "http://localhost:8080/v1/chat/completions"),
                                ("http://127.0.0.1:1234/v1/chat/completions",
                                 "http://127.0.0.1:1234/v1/chat/completions")):
            with self.subTest(saved=saved), \
                    mock.patch.object(ai_settings.queries, "get_settings", return_value={"custom_base_url": saved}):
                self.assertEqual(ai_settings.get_custom_url(), expected)

    def test_openrouter_settings_save_load_round_trip(self):
        from types import SimpleNamespace
        from data import queries
        from data.io import keybind_io
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "OPENROUTER"
        controller.openrouter_api_key = "test-key"
        controller.openrouter_model = "inclusionai/test-ling-model"
        with mock.patch.object(queries, "save_cached_json") as save:
            queries.save_global_settings(controller)
        cache_name, saved = save.call_args.args
        self.assertEqual(cache_name, "settings")
        with mock.patch.object(keybind_io.os.path, "exists", return_value=True), \
                mock.patch.object(queries, "get_settings", return_value=saved):
            restored = keybind_io.load_settings_result({}).values
        self.assertEqual(restored, settings_schema.from_controller(controller))

    def test_ollama_url_control_updates_the_url_setting(self):
        import pygame
        from types import SimpleNamespace
        from screens.menus.settings import Settings
        from map_logic.ai import ai_settings
        pygame.font.init()
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "OLLAMA"
        with mock.patch("screens.menus.settings.queries.get_settings", return_value={}):
            screen = Settings(controller)
            screen.set_sub_state("AI")
        screen.set_field("KEY", " http://localhost:12345/api/chat ")
        self.assertEqual(controller.ollama_base_url, "http://localhost:12345/api/chat")
        self.assertNotIn("ollama_api_key", vars(controller))
        with mock.patch("data.queries.get_settings", return_value=settings_schema.from_controller(controller)):
            self.assertEqual(ai_settings.get_ollama_url(), controller.ollama_base_url)
        with mock.patch("screens.menus.settings.queries.get_settings", return_value={}):
            screen.clear_input("KEY")
        self.assertEqual(controller.ollama_base_url, "")

    def test_default_button_restores_each_providers_model(self):
        """A saved model is never replaced on load, so this is how a player
        moves off an old one, such as the retired claude-3-haiku-20240307."""
        import pygame
        from types import SimpleNamespace
        from screens.menus.settings import Settings
        pygame.font.init()
        defaults = settings_schema.defaults()
        for mode in Settings.AI_MODES[1:]:
            with self.subTest(mode=mode):
                controller = SimpleNamespace(**defaults, keybinds={})
                controller.ai_mode = mode
                with mock.patch("screens.menus.settings.queries.get_settings", return_value={}):
                    screen = Settings(controller)
                    screen.set_sub_state("AI")
                    screen.set_field("KEY", "kept-key")
                    screen.set_field("MOD", "player-chosen-model")
                    next(item for item in screen.elements if item.text == "Default").callback()
                model_attr = screen.field_attr("MOD")
                self.assertEqual(getattr(controller, model_attr), defaults[model_attr])
                self.assertEqual(screen.get_field("MOD"), defaults[model_attr])
                self.assertEqual(getattr(controller, screen.field_attr("KEY")), "kept-key")
    def test_show_unclaimed_defaults_on_for_older_settings(self):
        self.assertTrue(settings_schema.defaults()["show_unclaimed"])
        self.assertTrue(settings_schema.from_json_dict({"show_fps": False})["show_unclaimed"])

    def test_checkerboard_gradient_defaults_and_invalid_saved_values(self):
        name = "checkerboard_gradient_strength"
        default = c.DEFAULT_CHECKERBOARD_GRADIENT_STRENGTH
        self.assertEqual(default, 0.0)
        self.assertEqual(settings_schema.from_json_dict({})[name], default)
        self.assertEqual(settings_schema.from_json_dict({name: 1.25})[name], 1.25)
        for value in ("bad", True, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(settings_schema.from_json_dict({name: value})[name], default)
        self.assertEqual(settings_schema.from_json_dict({name: -1})[name], 0)
        self.assertEqual(settings_schema.from_json_dict({name: 99})[name], c.MAX_CHECKERBOARD_GRADIENT_STRENGTH)

    def test_checkerboard_speed_defaults_and_invalid_saved_values(self):
        name = "checkerboard_scroll_speed"
        default = c.DEFAULT_CHECKERBOARD_SCROLL_SPEED
        self.assertEqual(settings_schema.from_json_dict({})[name], default)
        for value in ("bad", True, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(settings_schema.from_json_dict({name: value})[name], default)
        self.assertEqual(settings_schema.from_json_dict({name: -1})[name], 0)
        self.assertEqual(settings_schema.from_json_dict({name: 1e6})[name], c.MAX_CHECKERBOARD_SCROLL_SPEED)

    def test_checkerboard_speed_slider_updates_saves_and_resets(self):
        import pygame
        from types import SimpleNamespace
        from data import queries
        from data.io import keybind_io
        from screens.menus.settings import Settings
        pygame.font.init()
        for name in c.RUNTIME_SETTINGS.values():
            self.addCleanup(setattr, c, name, getattr(c, name))
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "OFF"
        with mock.patch.object(queries, "get_settings", return_value={}), \
                mock.patch.object(queries, "save_cached_json") as save:
            screen = Settings(controller)
            screen.set_sub_state("GENERAL")
            slider = screen.checkerboard_speed_slider
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=slider.handle_rect.center)])
            with mock.patch.object(pygame.mouse, "get_pressed", return_value=(True, False, False)):
                screen.handle_events([pygame.event.Event(pygame.MOUSEMOTION, pos=(slider.rect.right, slider.rect.centery))])
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=slider.rect.topright)])
            self.assertEqual(controller.checkerboard_scroll_speed, c.MAX_CHECKERBOARD_SCROLL_SPEED)
            self.assertEqual(c.CHECKERBOARD_SCROLL_SPEED, controller.checkerboard_scroll_speed)
            saved = save.call_args.args[1]
            with mock.patch.object(keybind_io.os.path, "exists", return_value=True), \
                    mock.patch.object(queries, "get_settings", return_value=saved):
                restored = keybind_io.load_settings_result({}).values
            self.assertEqual(restored["checkerboard_scroll_speed"], controller.checkerboard_scroll_speed)
            screen.set_checkerboard_speed(0)
            self.assertEqual(c.CHECKERBOARD_SCROLL_SPEED, 0)
            screen.reset_defaults()
            self.assertEqual(controller.checkerboard_scroll_speed, c.DEFAULT_CHECKERBOARD_SCROLL_SPEED)
            self.assertEqual(c.CHECKERBOARD_SCROLL_SPEED, c.DEFAULT_CHECKERBOARD_SCROLL_SPEED)

    def test_checkerboard_slider_updates_saves_and_resets(self):
        import pygame
        from types import SimpleNamespace
        from data import queries
        from data.io import keybind_io
        from screens.menus.settings import Settings
        pygame.font.init()
        previous = c.CHECKERBOARD_GRADIENT_STRENGTH
        self.addCleanup(setattr, c, "CHECKERBOARD_GRADIENT_STRENGTH", previous)
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "OFF"
        with mock.patch.object(queries, "get_settings", return_value={}), \
                mock.patch.object(queries, "save_cached_json") as save:
            screen = Settings(controller)
            screen.set_sub_state("GENERAL")
            slider = screen.checkerboard_gradient_slider
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=slider.handle_rect.center)])
            with mock.patch.object(pygame.mouse, "get_pressed", return_value=(True, False, False)):
                screen.handle_events([pygame.event.Event(pygame.MOUSEMOTION, pos=(slider.rect.right, slider.rect.centery))])
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=slider.rect.topright)])
            self.assertEqual(controller.checkerboard_gradient_strength, c.MAX_CHECKERBOARD_GRADIENT_STRENGTH)
            self.assertEqual(c.CHECKERBOARD_GRADIENT_STRENGTH, controller.checkerboard_gradient_strength)
            saved = save.call_args.args[1]
            with mock.patch.object(keybind_io.os.path, "exists", return_value=True), \
                    mock.patch.object(queries, "get_settings", return_value=saved):
                restored = keybind_io.load_settings_result({}).values
            self.assertEqual(restored["checkerboard_gradient_strength"], controller.checkerboard_gradient_strength)
            screen.reset_defaults()
            self.assertEqual(controller.checkerboard_gradient_strength, c.DEFAULT_CHECKERBOARD_GRADIENT_STRENGTH)
            self.assertEqual(c.CHECKERBOARD_GRADIENT_STRENGTH, c.DEFAULT_CHECKERBOARD_GRADIENT_STRENGTH)

    def test_show_unclaimed_toggle_updates_runtime_and_persists(self):
        from screens.menus.settings import Settings
        previous_setting = c.SHOW_UNCLAIMED
        self.addCleanup(setattr, c, "SHOW_UNCLAIMED", previous_setting)
        screen = object.__new__(Settings)
        screen.controller = ControllerTests.Fake()
        screen.show_unclaimed = True
        with mock.patch.object(Settings, "refresh_ui"), \
                mock.patch("screens.menus.settings.queries.save_global_settings") as save:
            screen.toggle_show_unclaimed()
        self.assertFalse(screen.show_unclaimed)
        self.assertFalse(screen.controller.show_unclaimed)
        self.assertFalse(c.SHOW_UNCLAIMED)
        save.assert_called_once_with(screen.controller)

    def test_show_unclaimed_button_callback_and_reset(self):
        import pygame
        from screens.menus.settings import Settings
        from types import SimpleNamespace
        pygame.font.init()
        previous_setting = c.SHOW_UNCLAIMED
        self.addCleanup(setattr, c, "SHOW_UNCLAIMED", previous_setting)
        controller = SimpleNamespace(**settings_schema.defaults(), keybinds={})
        controller.ai_mode = "OFF"
        with mock.patch("screens.menus.settings.queries.get_settings", return_value={}):
            screen = Settings(controller)
        unclaimed = next(item for item in screen.elements if item.text.startswith("Show Unassigned:"))
        with mock.patch("screens.menus.settings.queries.get_settings", return_value={}), \
                mock.patch("screens.menus.settings.queries.save_global_settings"):
            unclaimed.callback()
            self.assertFalse(controller.show_unclaimed)
            screen.reset_defaults()
        self.assertTrue(screen.show_unclaimed)
        self.assertTrue(controller.show_unclaimed)
        self.assertTrue(c.SHOW_UNCLAIMED)

    def test_army_group_animation_toggle_updates_runtime_and_persists(self):
        from screens.menus.settings import Settings

        previous_setting = c.ARMY_GROUP_ANIMATIONS
        self.addCleanup(setattr, c, "ARMY_GROUP_ANIMATIONS", previous_setting)
        controller = type("Controller", (), {"army_group_animations": True})()
        screen = object.__new__(Settings)
        screen.controller = controller
        screen.army_group_animations = True

        with mock.patch.object(Settings, "refresh_ui") as refresh, \
                mock.patch("screens.menus.settings.queries.save_global_settings") as save:
            screen.toggle_army_group_animations()

        self.assertFalse(screen.army_group_animations)
        self.assertFalse(controller.army_group_animations)
        self.assertFalse(c.ARMY_GROUP_ANIMATIONS)
        save.assert_called_once_with(controller)
        refresh.assert_called_once()


class NavigationIntroPopupTests(unittest.TestCase):
    def test_intro_popup_handles_drag_navigation_and_persists_preferences(self):
        """The tutorial is a live map popup, not a snapshot modal screen."""
        import pygame
        from ui.dialogs import message_box

        pygame.init()
        pygame.display.set_mode((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        self.addCleanup(setattr, message_box._NavigationIntroPopup, "last_topic_index",
                        message_box._NavigationIntroPopup.last_topic_index)
        map_stub = type("MapStub", (MapDouble,), {"navigation_intro_popup": None, "tactical_mode": False})()
        with mock.patch.object(message_box.queries, "get_settings", return_value={}):
            popup = message_box._NavigationIntroPopup(map_stub)
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        map_stub.navigation_intro_popup = popup
        # Unit selection and map panning pass through the panel while active.
        self.assertFalse(popup.handle_event(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, pos=popup.rect.center, button=2)))
        self.assertFalse(popup.handle_event(pygame.event.Event(
            pygame.MOUSEMOTION, pos=popup.rect.center, rel=(5, 5), buttons=(0, 0, 1))))

        original = popup.rect.topleft
        # Any non-control part of the panel can be grabbed, not just its title.
        drag_point = popup.rect.center
        popup.handle_event(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, pos=drag_point, button=1))
        popup.handle_event(pygame.event.Event(
            pygame.MOUSEMOTION, pos=(drag_point[0] + 45, drag_point[1] + 25)))
        popup.handle_event(pygame.event.Event(
            pygame.MOUSEBUTTONUP, pos=drag_point, button=1))
        self.assertNotEqual(popup.rect.topleft, original)

        # Escape closes the province/menu underneath the live popup; it must
        # not also discard the popup when the map receives that same key.
        self.assertFalse(popup.handle_event(pygame.event.Event(
            pygame.KEYDOWN, key=pygame.K_ESCAPE)))
        self.assertIs(map_stub.navigation_intro_popup, popup)

        with mock.patch.object(message_box.queries, "get_settings", return_value={}), \
             mock.patch.object(message_box.queries, "save_cached_json") as save:
            popup.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=popup.checkbox_rect.center, button=1))
        save.assert_called_once_with("settings", {"show_strategic_intro_popup": False})

        with mock.patch.object(message_box.sound_effects, "play_ui_sound") as sound:
            popup.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=popup.prev_rect.center, button=1))
            sound.assert_not_called()
            popup.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=popup.next_rect.center, button=1))
            self.assertEqual(popup.topic_index, 1)
            sound.assert_called_once_with("click")

        # Previous and Next step through every topic, across categories. Each
        # topic is drawn once when it is selected; frames must only blit it.
        for topic in range(2, len(popup.topics)):
            popup.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=popup.next_rect.center, button=1))
            self.assertEqual(popup.topic_index, topic)
            with mock.patch.object(popup, "_prepare_topic", side_effect=AssertionError("Frame prepared help")), \
                    mock.patch.object(message_box, "render_inline_text",
                                      side_effect=AssertionError("Frame wrapped help")):
                popup.draw(surface)
        self.assertEqual(popup.topic_index, len(popup.topics) - 1)
        with mock.patch.object(message_box.sound_effects, "play_ui_sound") as sound:
            popup.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=popup.next_rect.center, button=1))
            sound.assert_not_called()
        for _topic in range(len(popup.topics) - 1):
            popup.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=popup.prev_rect.center, button=1))
        self.assertEqual(popup.topic_index, 0)

        popup.handle_event(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, pos=popup.close_rect.center, button=1))
        self.assertIsNone(map_stub.navigation_intro_popup)

    def test_map_message_popups_hide_for_a_province_menu_without_being_cleared(self):
        from ui.panels import diplomatic_popups

        map_stub = map_double(selected_province=None)
        self.assertTrue(diplomatic_popups.map_message_popups_visible(map_stub))

        map_stub.selected_province = {"id": 1}
        self.assertFalse(diplomatic_popups.map_message_popups_visible(map_stub))

        map_stub.selected_province = None
        self.assertTrue(diplomatic_popups.map_message_popups_visible(map_stub))


class KeybindIoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pygame

        pygame.init()

    def test_named_load_keeps_legacy_json_and_caller_volume_defaults(self):
        from data.io import keybind_io
        from data import queries
        import pygame
        saved = {"keybinds": {"BACK": None}, "api_key": "legacy-fixture"}
        with mock.patch.object(keybind_io.os.path, "exists", return_value=True), \
                mock.patch.object(queries, "get_settings", return_value=saved):
            result = keybind_io.load_settings_result({"BACK": pygame.K_ESCAPE}, 0.23, 0.37)
        self.assertIsNone(result.keybinds["BACK"])
        self.assertEqual(result.values["gemini_api_key"], saved["api_key"])
        self.assertEqual(result.values["sfx_volume"], 0.23)
        self.assertEqual(result.values["music_volume"], 0.37)

    def test_named_load_preserves_whole_file_fallback_for_malformed_keybinds(self):
        from data.io import keybind_io
        from data import queries
        import pygame
        defaults = {"BACK": pygame.K_ESCAPE}
        with mock.patch.object(keybind_io.os.path, "exists", return_value=True), \
                mock.patch.object(queries, "get_settings", return_value={"keybinds": {"BACK": []}, "num_players": 7}):
            result = keybind_io.load_settings_result(defaults, 0.23, 0.37)
        self.assertEqual(result.keybinds, defaults)
        self.assertEqual(result.values["num_players"], settings_schema.defaults()["num_players"])
        self.assertEqual(result.values["music_volume"], 0.37)

    def test_older_keybind_map_gets_new_action_default(self):
        """Adding an action must not require players to delete old settings."""
        from data.io import keybind_io
        import pygame

        defaults = {"BACK": pygame.K_ESCAPE, "CLEAR_ORDERS": pygame.K_DELETE}
        loaded = keybind_io._load_keybinds(
            {"keybinds": {"BACK": pygame.key.name(pygame.K_q)}}, defaults)

        self.assertEqual(loaded["BACK"], pygame.K_q)
        self.assertEqual(loaded["CLEAR_ORDERS"], pygame.K_DELETE)

    def test_explicitly_unassigned_keybind_survives_load(self):
        """A clear control must not let load restore the action's default."""
        from data.io import keybind_io
        import pygame

        loaded = keybind_io._load_keybinds(
            {"keybinds": {"BACK": None}}, {"BACK": pygame.K_ESCAPE})

        self.assertIsNone(loaded["BACK"])

    def test_runtime_settings_do_not_replace_distribution_defaults(self):
        """A mutable runtime value cannot change the missing-setting default."""
        from data.io import starting_defaults
        expected = starting_defaults.get_starting_value("settings_config.json", "target_fps")
        with mock.patch.object(c, "TARGET_FPS", expected + 100):
            self.assertEqual(settings_schema.defaults()["target_fps"], expected)

    def test_battle_display_defaults_to_full(self):
        self.assertEqual(settings_schema.defaults()["battle_display_mode"], "FULL")

    def test_army_group_animations_default_to_enabled(self):
        self.assertTrue(settings_schema.defaults()["army_group_animations"])

    def test_intro_popup_defaults_to_enabled(self):
        self.assertTrue(settings_schema.defaults()["show_strategic_intro_popup"])
        self.assertTrue(settings_schema.defaults()["show_tactical_intro_popup"])


if __name__ == "__main__":
    unittest.main()

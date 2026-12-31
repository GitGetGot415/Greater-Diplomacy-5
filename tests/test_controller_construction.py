"""Guards the frozen application surface: state keys, screen constructors, and
the Screen virtual protocol.

Every screen class name, constructor arity and state-machine string key is
effectively public API -- main.py hardcodes them, and a mod that replaces a
screen module has to keep providing the same class under the same name. Nothing
checked any of that before this file existed.
"""

import unittest
from unittest import mock

import pygame

from tests import app_harness
from data.session_state import LOCAL_PLAY, REALTIME, TOURNAMENT

# The state-machine keys that screens and flip_state() use. Hardcoded here
# rather than read back from Controller so that deleting one fails the test.
EXPECTED_STATES = {
    "MENU", "NEW_GAME", "RANDOM_SETUP", "LOAD_GAME", "SETTINGS", "UNIT_ART", "CREDITS",
    "MUSIC_PLAYER", "VIEW_ASSETS", "MODS", "MOD_MAKER", "MAP_EDITOR_MENU", "NEW_MAP", "SELECT_BASE_MAP", "MAP",
    "PRODUCTION", "ORDERS", "TACTICAL_ORDERS", "BATTLE_EDITOR", "CUSTOM_BATTLE", "TACTICAL_RETREAT", "RESEARCH", "FOCUS_TREE", "ECONOMY", "EDIT_COUNTRY", "STANDALONE_EXPORT", "COUNTRY_SELECT", "MESSAGES",
    "FACTION", "FACTION_TERRITORIES", "PUPPETS", "FOCUS_TREE_EDITOR", "SCENARIO_SETTINGS", "MULTIPLAYER_MENU",
    "MULTIPLAYER_HUB", "MULTIPLAYER_HOST", "MULTIPLAYER_JOIN", "MULTIPLAYER_NEW",
    "REAL_TIME_MULTIPLAYER", "REALTIME_HOST_SETUP", "REALTIME_SCENARIO_SELECT", "REALTIME_LOBBY",
    "REALTIME_JOIN", "REALTIME_LAN_BROWSER", "REALTIME_REMOTE_LOBBY", "REALTIME_RELAY_SETUP",
    "REALTIME_RELAY_PROVISION", "CROSSPLAY", "TRANSLATE",
    "TRANSLATION_MENU", "TRANSLATE_GD4", "TRANSLATE_GDHEX", "KEYBINDS", "MOUSE_SETTINGS", "EDIT_PORTRAIT",
}

# Screen's virtual methods. Screens override these; mods rely on them.
# draw_content is deliberately absent: it belongs to MapOverlayScreen, not to
# every screen.
PROTOCOL = (
    "handle_events", "additional_events", "update", "draw", "draw_background",
    "draw_title", "draw_elements", "draw_feedback", "additional_draw",
    "go_to", "exit_screen", "handle_back_key", "get_title", "refresh_ui",
    "on_enter", "prepare_map",
)


class ControllerConstructionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controller, cls.surface = app_harness.boot()

    def test_cached_harness_recovers_after_another_test_resizes_the_display(self):
        from ui import dialogs

        game_map = app_harness.boot_map()
        try:
            for acquire in (app_harness.boot, app_harness.boot_map):
                pygame.display.set_mode((1, 1))
                acquire()
                # Popup construction failed when a cached harness kept the tiny display.
                with mock.patch("ui.navigation.modal_stack.push") as push:
                    dialogs.show_info("Fixture", "Cached display fixture.",
                                      inline_parts=[("Cached display fixture.", None)])
                push.assert_called_once()
                self.assertIs(app_harness.boot()[0], self.controller)
                self.assertIs(app_harness.boot_map(), game_map)
        finally:
            app_harness.boot()

    def test_state_keys_are_exactly_as_expected(self):
        self.assertEqual(set(self.controller.states), EXPECTED_STATES)

    def test_every_state_but_map_is_constructed(self):
        missing = [name for name, screen in self.controller.states.items()
                   if screen is None and name != "MAP"]
        self.assertEqual(missing, [], "states failed to construct")

    def test_map_is_built_lazily(self):
        """MAP is intentionally None until a scenario is chosen; if that ever
        changes, the prepare_map hooks need revisiting.

        Read off what boot() recorded rather than off the live controller: it is
        cached per interpreter, and any earlier test file that called boot_map()
        will have filled MAP in by the time this runs.
        """
        self.assertIn("MAP", app_harness.STATES_UNBUILT_AT_BOOT)

    def test_screens_expose_the_gamestate_protocol(self):
        missing = []
        for name, screen in app_harness.screens(self.controller):
            for method in PROTOCOL:
                if not callable(getattr(screen, method, None)):
                    missing.append(f"{name}.{method}")
        self.assertEqual(missing, [])

    def test_screens_start_not_done(self):
        for name, screen in app_harness.screens(self.controller):
            with self.subTest(state=name):
                self.assertFalse(screen.done, f"{name} was already done on construction")

    def test_active_state_is_the_menu(self):
        self.assertIs(self.controller.active_state, self.controller.states["MENU"])

    def test_lobby_music_and_settings_return_to_the_same_live_lobby(self):
        """Convenience screens must not drop a host or guest out of a lobby."""
        controller = self.controller
        original_active = controller.active_state
        original_settings_back = controller.states["SETTINGS"].back_state
        original_music_back = controller.states["MUSIC_PLAYER"].back_state
        try:
            for lobby_name in ("REALTIME_LOBBY", "REALTIME_REMOTE_LOBBY"):
                for destination in ("SETTINGS", "MUSIC_PLAYER"):
                    lobby = controller.states[lobby_name]
                    lobby.next_state, lobby.done = destination, True
                    controller.active_state = lobby
                    controller.flip_state()
                    self.assertEqual(controller.states[destination].back_state, lobby_name)
        finally:
            controller.active_state = original_active
            controller.states["SETTINGS"].back_state = original_settings_back
            controller.states["MUSIC_PLAYER"].back_state = original_music_back

    def test_clear_orders_keybind_is_available_by_default(self):
        from screens.menus.keybinds import (
            MAP_PANNING_KEYBIND_ACTIONS,
            MOUSE_CLICK_KEYBIND_ACTIONS,
            default_keybinds,
            keybind_conflicts,
        )

        defaults = default_keybinds()
        self.assertEqual(defaults["CLEAR_ORDERS"], pygame.K_DELETE)
        self.assertIn("CLEAR_ORDERS", self.controller.keybinds)
        self.assertEqual(default_keybinds()["PAN_LEFT"], pygame.K_LEFT)
        self.assertEqual(default_keybinds()["PAN_RIGHT"], pygame.K_RIGHT)
        self.assertEqual(default_keybinds()["PAN_UP"], pygame.K_UP)
        self.assertEqual(default_keybinds()["PAN_DOWN"], pygame.K_DOWN)
        self.assertEqual(len(MAP_PANNING_KEYBIND_ACTIONS), 4)
        self.assertEqual(len(MOUSE_CLICK_KEYBIND_ACTIONS), 3)
        self.assertTrue(all(default_keybinds()[action] is None
                            for action, _label in MOUSE_CLICK_KEYBIND_ACTIONS))
        self.assertTrue(all(action in self.controller.keybinds
                            for action, _label in MAP_PANNING_KEYBIND_ACTIONS))

        duplicate = default_keybinds()
        duplicate["PAN_LEFT"] = duplicate["ORDERS"]
        self.assertEqual(keybind_conflicts(duplicate),
                         [(pygame.K_e, ["Pan Left", "Orders"])])

    def test_keybind_mouse_events_preserve_physical_mouse_input(self):
        from ui.navigation.screen import synthesize_keybind_mouse_events

        physical_click = pygame.event.Event(pygame.MOUSEBUTTONDOWN,
                                            button=1, pos=(20, 30))
        events = [physical_click,
                  pygame.event.Event(pygame.KEYDOWN, key=pygame.K_a),
                  pygame.event.Event(pygame.KEYUP, key=pygame.K_a)]
        with mock.patch("ui.navigation.screen.pygame.mouse.get_pos", return_value=(80, 90)):
            translated = synthesize_keybind_mouse_events(
                events, {"MOUSE_LEFT_CLICK": pygame.K_a})

        self.assertIs(translated[0], physical_click)
        self.assertEqual(
            [(event.type, getattr(event, "button", None)) for event in translated],
            [(pygame.MOUSEBUTTONDOWN, 1), (pygame.KEYDOWN, None),
             (pygame.MOUSEBUTTONDOWN, 1), (pygame.KEYUP, None),
             (pygame.MOUSEBUTTONUP, 1)])
        self.assertEqual(translated[2].pos, (80, 90))
        self.assertTrue(translated[2].keybind_mouse)

    def test_keybind_screen_exposes_mouse_bindings_and_clear_controls(self):
        from screens.menus.keybinds import ALL_KEYBIND_ACTIONS

        screen = self.controller.states["KEYBINDS"]
        button_text = [element.text for element in screen.elements
                       if hasattr(element, "text")]

        self.assertIn("Left Click Key: UNASSIGNED", button_text)
        self.assertIn("Middle Click Key: UNASSIGNED", button_text)
        self.assertIn("Right Click Key: UNASSIGNED", button_text)
        self.assertEqual(button_text.count("x"), len(ALL_KEYBIND_ACTIONS))
        self.assertIn("Change Screen\nWith This Keybind", button_text)

    def test_loaded_playable_maps_arm_the_navigation_tutorial(self):
        """The map constructor is shared by new, save, and multiplayer loads,
        so arming it here keeps all playable session types consistent."""
        game_map = app_harness.boot_map()
        self.assertTrue(game_map.show_navigation_intro_when_ready)

        import main
        editor_map = main.Map(load_path=app_harness.SCENARIO_PATH,
                              is_scenario=True, force_editor=True)
        self.assertFalse(editor_map.show_navigation_intro_when_ready)

    def test_editor_paint_selection_never_uses_the_unassigned_player_sentinel(self):
        """The loader must preserve editor mode and its UI must not expose
        player diplomacy when a paint stroke selects an ordinary province."""
        from screens.game.map_buttons import update_button_states
        import main

        editor_map = main.Map(load_path=app_harness.SCENARIO_PATH,
                              is_scenario=True, force_editor=True)
        editor_map.selected_province = next(
            province for province in editor_map.world.map_data.values()
            if province.get("owner") in editor_map.world.nation_data)

        self.assertEqual(editor_map.session.player_country, "Editor")
        update_button_states(editor_map)

        self.assertTrue(editor_map.btn_ed_nation.visible)
        self.assertFalse(editor_map.btn_declare_war.visible)

    def test_map_help_button_reopens_the_navigation_tutorial(self):
        game_map = app_harness.boot_map()
        with mock.patch("ui.dialogs.show_navigation_intro") as show_tutorial:
            game_map.btn_help.callback()
        show_tutorial.assert_called_once_with(game_map, resume=True)

    def test_map_with_no_assigned_country_is_read_only_until_selection_recovers(self):
        """An interrupted map handoff must not treat the ``None`` sentinel as
        a country when a province is already selected.

        The player-facing diplomacy branch requires a nation_data record.  The
        fallback preserves map navigation and the close control, while keeping
        all country-owned actions unavailable until the assignment completes.
        """
        from screens.game.map_buttons import update_button_states

        game_map = app_harness.boot_map()
        original_player = game_map.session.player_country
        original_selected = game_map.selected_province
        original_selection_mode = game_map.session.selection_mode
        try:
            game_map.session.player_country = "None"
            game_map.session.selection_mode = False
            game_map.selected_province = next(
                province for province in game_map.world.map_data.values()
                if province.get("owner") in game_map.world.nation_data)

            update_button_states(game_map)

            self.assertTrue(game_map.btn_close_info.visible)
            self.assertFalse(game_map.btn_declare_war.visible)
            self.assertFalse(game_map.btn_gp_edit.visible)
        finally:
            game_map.session.player_country = original_player
            game_map.selected_province = original_selected
            game_map.session.selection_mode = original_selection_mode
            update_button_states(game_map)

    def test_hotseat_ai_preview_keeps_resolution_settings_and_music_available(self):
        from screens.game.map_buttons import render_buttons, update_button_states
        from map_logic.system32 import turn_manager

        game = app_harness.boot_map()
        players = list(game.world.nation_data)[:2]
        self.addCleanup(render_buttons, game)
        with app_harness.patch_map(game, {
                "player_country": players[-1], "active_players": players,
                "current_player_index": len(players) - 1, "selection_mode": False,
                "selected_province": None, "mode": LOCAL_PLAY,
                "viewing_ai_moves": False, "ai_is_thinking": False,
                "is_refreshing": False, "is_saving": False,
                "show_player_ready_screen": False}):
            render_buttons(game)
            with mock.patch.object(turn_manager, "trigger_ai_thread") as prepare:
                turn_manager.advance_time(game)
            prepare.assert_called_once_with(game)
            self.assertEqual(game.session.player_country, "n/a")
            game.session.ai_is_thinking = True
            update_button_states(game)
            self.assertFalse(game.btn_next_turn.visible)

            game.session.ai_is_thinking = False
            game.session.viewing_ai_moves = True
            render_buttons(game)
            update_button_states(game)
            for button in (game.btn_next_turn, game.btn_gp_settings, game.btn_gp_music):
                self.assertTrue(button.visible)
                self.assertFalse(button.disabled)
            self.assertFalse(game.btn_gp_edit.visible)
            self.assertFalse(game.btn_declare_war.visible)
            with mock.patch.object(game, "change_state") as change:
                game.btn_gp_settings.callback()
                game.btn_gp_music.callback()
            self.assertEqual(change.call_args_list,
                             [mock.call("SETTINGS"), mock.call("MUSIC_PLAYER")])
            with mock.patch.object(turn_manager, "start_turn_worker") as resolve:
                game.btn_next_turn.callback()
            resolve.assert_called_once_with(game, turn_manager._resolve_turn_and_refresh, game)

    def test_unassigned_turn_control_only_allows_idle_local_ai_preview(self):
        from screens.game.map_buttons import update_button_states

        game = app_harness.boot_map()
        self.addCleanup(update_button_states, game)
        with app_harness.patch_map(game, {
                "player_country": "n/a", "active_players": ["A", "B"],
                "selection_mode": False, "selected_province": None,
                "mode": LOCAL_PLAY, "viewing_ai_moves": True,
                "ai_is_thinking": False, "is_refreshing": False, "is_saving": False}):
            for override in ({"ai_is_thinking": True}, {"is_refreshing": True},
                             {"is_saving": True}, {"viewing_ai_moves": False},
                             {"active_players": ["A"]}, {"player_country": "None"},
                             {"mode": TOURNAMENT}, {"mode": REALTIME},
                             {"selected_province": next(iter(game.world.map_data.values()))}):
                with self.subTest(override=override), app_harness.patch_map(game, override):
                    update_button_states(game)
                    self.assertFalse(game.btn_next_turn.visible)
                    self.assertFalse(game.btn_declare_war.visible)
            update_button_states(game)
            self.assertTrue(game.btn_next_turn.visible)


class GlobalKeyDispatchTests(unittest.TestCase):
    @staticmethod
    def State():
        from ui.navigation.screen import Screen

        class State(Screen):
            text_bar_focused = False

            def __init__(self):
                self.cleared = 0
                self.back = 0

            @property
            def text_input_active(self):
                return self.text_bar_focused or super().text_input_active

            def handle_back_key(self):
                self.back += 1

            def handle_clear_orders_key(self):
                self.cleared += 1

        return State()

    def test_clear_orders_key_routes_to_optional_screen_handler(self):
        from ui.navigation.screen import dispatch_global_keys

        state = self.State()
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DELETE)
        with mock.patch("ui.navigation.screen.queries.get_keybind",
                        side_effect=lambda _action, default: default):
            dispatch_global_keys(state, event)

        self.assertEqual(state.cleared, 1)

    def test_clear_orders_key_honours_rebinding(self):
        from ui.navigation.screen import dispatch_global_keys

        state = self.State()
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_x)

        def binding(action, default):
            return pygame.K_x if action == "CLEAR_ORDERS" else default

        with mock.patch("ui.navigation.screen.queries.get_keybind", side_effect=binding):
            dispatch_global_keys(state, event)

        self.assertEqual(state.cleared, 1)

    def test_keybinds_do_not_fire_while_a_text_bar_has_focus(self):
        from ui.navigation.screen import dispatch_global_keys

        state = self.State()
        state.text_bar_focused = True
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DELETE)
        with mock.patch("ui.navigation.screen.queries.get_keybind",
                        side_effect=lambda _action, default: default):
            dispatch_global_keys(state, event)

        self.assertEqual(state.cleared, 0)

    def test_back_key_still_reaches_a_focused_text_bar(self):
        from ui.navigation.screen import dispatch_global_keys

        state = self.State()
        state.text_bar_focused = True
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE)
        with mock.patch("ui.navigation.screen.queries.get_keybind",
                        side_effect=lambda _action, default: default):
            dispatch_global_keys(state, event)

        self.assertEqual(state.back, 1)

    def test_keybinds_do_not_fire_while_an_army_name_editor_is_open(self):
        from ui.navigation.screen import dispatch_global_keys
        from ui.panels.army_panel import _ArmyEditorModal

        game = mock.Mock(map_screen=None, army_editor_state={
            "name": "", "general_name": "", "general_portrait": None, "general_portrait_name": ""})
        state = _ArmyEditorModal(game)
        state.army_name.active = True
        state.handle_clear_orders_key = mock.Mock()
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DELETE)
        with mock.patch("ui.navigation.screen.queries.get_keybind",
                        side_effect=lambda _action, default: default):
            dispatch_global_keys(state, event)

        state.handle_clear_orders_key.assert_not_called()


if __name__ == "__main__":
    unittest.main()

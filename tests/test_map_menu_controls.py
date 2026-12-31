"""Map menu controls remain available in the correct modes and call their handlers."""

import copy
import unittest
from unittest import mock

import pygame

import data.constants as c
from data import queries
from screens.game import map_buttons
from screens.setup import player_setup
from tests import app_harness
from tests.stub_map_screen import state_owner
from data.session_state import LOCAL_PLAY, MAP_EDITOR


class MapMenuControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()
        cls.map = app_harness.boot_map()

    def visible_controls(self, is_editor, selected=False):
        """Use the shared control rules without checking screen coordinates."""
        game = self.map
        # A freshly booted map is still on the country-picking screen, where
        # update_button_states returns after two buttons. The bar under test
        # only exists once a country has been chosen.
        saved = {a: getattr(state_owner(game, a), a) for a in ("mode", "selected_province", "selection_mode")}
        try:
            game.session.mode = MAP_EDITOR if is_editor else LOCAL_PLAY
            game.session.selection_mode = False
            game.selected_province = saved["selected_province"] if selected else None
            map_buttons.update_button_states(game)
            return [el for el in game.elements
                    if getattr(el, "visible", False)]
        finally:
            for attr, value in saved.items():
                setattr(state_owner(game, attr), attr, value)
            map_buttons.update_button_states(game)

    def test_exit_remains_available_during_processing_with_a_selected_province(self):
        game = self.map
        self.addCleanup(map_buttons.update_button_states, game)
        with app_harness.patch_map(game, selection_mode=False, ai_is_thinking=True, turn_worker_running=True), \
                mock.patch("screens.game.map.dialogs.ask_yes_no") as ask:
            map_buttons.update_button_states(game)
            self.assertTrue(game.btn_exit_to_menu.visible)
            self.assertFalse(game.btn_exit_to_menu.disabled)
            self.assertFalse(game.btn_close_info.visible)
            position = game.btn_exit_to_menu.rect.center
            game.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=position, button=1),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=position, button=1),
            ])
            ask.assert_called_once()
            ask.call_args.args[2](False)
            self.assertTrue(game.session.turn_worker_running)
            self.assertFalse(game.session.turn_exit_requested)

    def test_claims_is_on_a_players_left_bar(self):
        """The Claims tab is a game screen, not only an authoring one.

        It was taken off the play bar on the theory that a claim is only ever a
        justification for one specific war, so the declare-war window is the
        only place it needs to be reachable from. That is true of *making* a
        claim and false of reading the map: who is building a case against whom
        is information about the whole world, and the war screen only ever shows
        one nation's worth of it. Both ways in exist now.
        """
        elements = self.visible_controls(is_editor=False)
        self.assertIn(self.map.btn_gp_claims, elements,
                      "the Claims button is not visible during a game")

    def test_politics_is_on_both_left_bars(self):
        """Players change their country's politics. Editors set each country's starting politics."""
        for is_editor in (True, False):
            elements = self.visible_controls(is_editor=is_editor)
            self.assertIn(self.map.btn_gp_politics, elements,
                          f"the Politics button is not visible (is_editor={is_editor})")

    def test_ai_personality_is_actually_on_screen_in_the_editor(self):
        elements = self.visible_controls(is_editor=True)
        self.assertIn(self.map.btn_ed_personality, elements,
                      "the AI Personality button is not visible in the map editor")

    def test_ai_personality_opens_the_personality_editor(self):
        """The control opens its intended editor once."""
        from screens.editors import menus as editor_menus
        opened = []
        original = editor_menus.open_personality_editor
        editor_menus.open_personality_editor = lambda ms: opened.append(ms)
        try:
            self.map.btn_ed_personality.callback()
        finally:
            editor_menus.open_personality_editor = original
        self.assertEqual(len(opened), 1)

    def test_selecting_a_country_on_the_map_keeps_its_queued_mail(self):
        from map_logic.diplomacy import diplomacy_messages
        from screens.game import map_input

        game = self.map
        nation_data = game.world.nation_data
        player = game.session.player_country
        province = next(p for p in game.world.map_data.values() if p.get("owner") != player and queries.is_playable(p.get("owner"), nation_data))
        self.addCleanup(setattr, game, "selected_province", game.selected_province)
        self.enterContext(mock.patch.dict(nation_data, {player: copy.deepcopy(nation_data[player])}))
        for before, after in ((["One", "Two"], ["One", "Two"]), ([], ["Written while selected"])):
            with self.subTest(before=before):
                diplomacy_messages.save_text_drafts(nation_data, player, province["owner"], before)
                map_input.select_province(game, province)
                diplomacy_messages.save_text_drafts(nation_data, player, province["owner"], after)
                game.deselect_province()
                self.assertEqual(nation_data[player]["draft_lists"][province["owner"]], after)

    def test_closing_province_cancels_a_pending_diplomacy_click(self):
        """Back can run before queued mouse events in the same frame."""
        from ui.navigation.screen import dispatch_global_keys

        game = self.map
        saved = {attr: getattr(state_owner(game, attr), attr) for attr in (
            "selected_province", "selection_mode", "navigation_intro_popup")}
        self.addCleanup(map_buttons.update_button_states, game)
        for attr, value in saved.items():
            self.addCleanup(setattr, state_owner(game, attr), attr, value)
        game.session.selection_mode = False
        game.navigation_intro_popup = None
        game.selected_province = next(
            province for province in game.world.map_data.values()
            if province.get("owner") != game.session.player_country
            and province.get("owner") in game.world.nation_data
            and game.world.nation_data[province["owner"]].get("is_playable"))
        map_buttons.update_button_states(game)
        button = game.btn_declare_war
        button.disabled = False
        position = button.rect.center
        with mock.patch("pygame.mouse.get_pos", return_value=position):
            game.handle_events([pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=position, button=1)])
            self.assertTrue(button.is_pressed)
            dispatch_global_keys(game, pygame.event.Event(
                pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0))
            self.assertIsNone(game.selected_province)
            with mock.patch.object(button, "callback", wraps=button.callback) as clicked:
                game.handle_events([pygame.event.Event(
                    pygame.MOUSEBUTTONUP, pos=position, button=1)])
            clicked.assert_not_called()
            self.assertFalse(button.is_pressed)

    def test_country_selection_player_slider_updates_session_and_respects_mode(self):
        game = self.map
        saved = {attr: getattr(state_owner(game, attr), attr) for attr in (
            "selection_mode", "pending_selection", "tactical_mode", "num_players", "active_players")}
        self.addCleanup(map_buttons.update_button_states, game)
        for attr, value in saved.items():
            self.addCleanup(setattr, state_owner(game, attr), attr, value)

        game.session.selection_mode = True
        game.pending_selection = None
        game.session.tactical_mode = False
        game.session.num_players = 1
        game.session.active_players = []
        map_buttons.update_button_states(game)

        slider = game.slider_num_players
        self.assertTrue(slider.visible)
        self.assertFalse(slider.disabled)

        slider.callback(3 / 7.0)
        map_buttons.update_button_states(game)
        self.assertEqual(game.session.num_players, 4)
        self.assertEqual(slider.text, "Players: 4")
        self.assertTrue(game.btn_tactical.disabled)

        # Dragging the slider handle through Map.handle_events also updates num_players.
        start_pos = slider.handle_rect.center
        drag_pos = (slider.rect.right, slider.handle_rect.centery)
        with mock.patch("pygame.mouse.get_pressed", return_value=(True, False, False)):
            game.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start_pos, button=1),
                pygame.event.Event(pygame.MOUSEMOTION, pos=drag_pos, buttons=(1, 0, 0)),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=drag_pos, button=1),
            ])
        map_buttons.update_button_states(game)
        self.assertEqual(game.session.num_players, 8)
        self.assertEqual(slider.text, "Players: 8")
        self.addCleanup(map_buttons.render_buttons, game)

        slider.callback(0.0)
        game.session.tactical_mode = True
        map_buttons.update_button_states(game)
        self.assertTrue(slider.disabled)
        self.assertEqual(slider.get_display_string(), "Players: OFF")
        slider.callback(1.0)
        self.assertEqual(game.session.num_players, 1)

        game.session.tactical_mode = False
        game.pending_selection = next(iter(game.world.nation_data))
        map_buttons.update_button_states(game)
        self.assertTrue(slider.visible)
        self.assertTrue(slider.disabled)
        self.assertTrue(game.btn_spectator.disabled)
        self.assertTrue(game.btn_tactical.disabled)
        self.assertTrue(game.btn_setup_focus_trees.disabled)
        self.assertTrue(game.btn_setup_scripted_events.disabled)
        self.assertTrue(game.btn_exit_to_menu.disabled)

        game.pending_selection = None
        slider.callback(2 / 7.0)
        game.session.active_players = [next(iter(game.world.nation_data))]
        map_buttons.update_button_states(game)
        self.assertTrue(slider.visible)
        self.assertTrue(slider.disabled)
        self.assertEqual(slider.get_display_string(), "Players: 3")
        slider.callback(1.0)
        self.assertEqual(game.session.num_players, 3)

        game.session.selection_mode = False
        map_buttons.update_button_states(game)
        self.assertFalse(slider.visible)

    def test_ironman_selection_controls_lock_after_first_confirmation(self):
        game = self.map
        with app_harness.patch_map(game, selection_mode=True, pending_selection=None,
                                   tactical_mode=False, num_players=2, active_players=[],
                                   selected_province=None, history={"1": {}}, ironman_mode=False):
            map_buttons.update_button_states(game)
            button = game.btn_setup_ironman_mode
            self.assertTrue(button.visible)
            self.assertFalse(button.disabled)
            self.assertFalse(button.is_selected)
            position = button.rect.center
            click = [pygame.event.Event(kind, pos=position, button=1)
                     for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)]
            with mock.patch("pygame.mouse.get_pos", return_value=position):
                game.handle_events(click)
            self.assertIsNone(game.pending_selection)
            map_buttons.update_button_states(game)
            self.assertTrue(game.world.ironman_mode)
            self.assertTrue(button.is_selected)
            button.callback()
            self.assertFalse(game.world.ironman_mode)
            button.callback()

            game.pending_selection = "First Player"
            map_buttons.update_button_states(game)
            self.assertTrue(button.disabled)
            player_setup.confirm_player_country(game)
            map_buttons.update_button_states(game)
            self.assertTrue(button.visible)
            self.assertTrue(button.disabled)
            self.assertTrue(button.is_selected)
            button.callback()
            self.assertTrue(game.world.ironman_mode)

            game.pending_selection = "Second Player"
            with mock.patch.object(game, "focus_camera_on_country"), mock.patch.object(game, "refresh_map_layers"):
                player_setup.confirm_player_country(game)
            self.assertFalse(game.session.selection_mode)
            self.assertTrue(game.world.ironman_mode)
            self.assertEqual(game.world.history, {})
        map_buttons.update_button_states(game)

    def test_ironman_help_opens_without_changing_the_mode_and_stays_available_when_locked(self):
        game = self.map
        with app_harness.patch_map(game, selection_mode=True, pending_selection=None,
                                   tactical_mode=False, num_players=2, active_players=[],
                                   selected_province=None, ironman_mode=False):
            for pending in (None, "First Player"):
                with self.subTest(pending=pending), mock.patch.object(map_buttons.dialogs, "show_info") as show_info:
                    game.pending_selection = pending
                    map_buttons.update_button_states(game)
                    button = game.btn_setup_ironman_help
                    self.assertTrue(button.visible)
                    self.assertFalse(button.disabled)
                    position = button.rect.center
                    with mock.patch("pygame.mouse.get_pos", return_value=position):
                        game.handle_events([pygame.event.Event(kind, pos=position, button=1)
                                            for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)])
                    show_info.assert_called_once()
                    self.assertFalse(game.world.ironman_mode)
                    self.assertEqual(game.pending_selection, pending)
            game.session.selection_mode = False
            map_buttons.update_button_states(game)
            self.assertFalse(game.btn_setup_ironman_help.visible)
        map_buttons.update_button_states(game)

    def test_country_selection_rule_buttons_and_confirm_draw(self):
        from ui.rendering import map_renderer
        from data import queries

        game = self.map
        saved = {attr: getattr(state_owner(game, attr), attr) for attr in (
            "selection_mode", "pending_selection", "tactical_mode", "num_players",
            "active_players", "selected_province")}
        saved_settings = dict(game.world.scenario_settings)
        self.addCleanup(map_buttons.update_button_states, game)
        self.addCleanup(game.world.scenario_settings.update, saved_settings)
        for attr, value in saved.items():
            self.addCleanup(setattr, state_owner(game, attr), attr, value)

        country = next(iter(game.world.nation_data))
        game.session.selection_mode = True
        game.pending_selection = None
        game.selected_province = None
        game.session.tactical_mode = False
        game.session.num_players = 2
        game.session.active_players = []

        with (mock.patch.object(map_buttons.focus_trees, "has_trees", return_value=True),
              mock.patch.object(queries, "scenario_has_scripted_events", return_value=True),
              mock.patch.object(queries, "save_scenario_settings") as save_settings):
            map_buttons.update_button_states(game)
            self.assertTrue(game.btn_setup_focus_trees.visible)
            self.assertFalse(game.btn_setup_focus_trees.disabled)
            self.assertTrue(game.btn_setup_scripted_events.visible)
            self.assertFalse(game.btn_setup_scripted_events.disabled)

            before_trees = map_buttons.focus_trees.enabled(game.world)
            game.btn_setup_focus_trees.callback()
            self.assertEqual(map_buttons.focus_trees.enabled(game.world), not before_trees)

            before_events = queries.get_scenario_flag(
                "use_scripted_events", False, game.world.scenario_settings)
            game.btn_setup_scripted_events.callback()
            self.assertEqual(
                queries.get_scenario_flag("use_scripted_events", False, game.world.scenario_settings),
                not before_events)
            save_settings.assert_not_called()

        with (mock.patch.object(map_buttons.focus_trees, "has_trees", return_value=False),
              mock.patch.object(queries, "scenario_has_scripted_events", return_value=False)):
            map_buttons.update_button_states(game)
            self.assertTrue(game.btn_setup_focus_trees.disabled)
            self.assertTrue(game.btn_setup_scripted_events.disabled)

        surface = pygame.Surface((1280, 720))
        map_renderer.draw_map_screen(game, surface)
        game.pending_selection = country
        map_buttons.update_button_states(game)
        map_renderer.draw_map_screen(game, surface)
        self.assertIsNotNone(game.confirm_rect)
        self.assertIsNotNone(game.cancel_rect)

        cancel_pos = game.cancel_rect.center
        from ui import sound_effects
        from ui.navigation.screen import dispatch_global_keys
        with mock.patch("pygame.mouse.get_pos", return_value=cancel_pos), \
                mock.patch.object(sound_effects, "play_ui_sound") as play_sound:
            game.handle_events([pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=cancel_pos, button=1)])
        self.assertIsNone(game.pending_selection)
        play_sound.assert_called_once_with("back")

        game.pending_selection = country
        game.selected_province = next(iter(game.world.map_data.values()))
        with mock.patch.object(sound_effects, "play_ui_sound") as play_sound:
            dispatch_global_keys(game, pygame.event.Event(
                pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0))
        self.assertIsNone(game.pending_selection)
        self.assertIsNone(game.selected_province)
        play_sound.assert_called_once_with("back")

        game.pending_selection = country
        game.selected_province = next(iter(game.world.map_data.values()))
        saved_confirm = {attr: getattr(state_owner(game, attr), attr) for attr in (
            "player_country", "current_player_index", "active_players")}
        for attr, value in saved_confirm.items():
            self.addCleanup(setattr, state_owner(game, attr), attr, value)
        self.addCleanup(map_buttons.render_buttons, game)
        confirm_pos = game.confirm_rect.center
        with mock.patch("pygame.mouse.get_pos", return_value=confirm_pos), \
                mock.patch.object(sound_effects, "play_ui_sound") as play_sound, \
                mock.patch.object(game, "set_play_view_defaults"), \
                mock.patch.object(game, "focus_camera_on_country"), \
                mock.patch.object(game, "refresh_map_layers"), \
                mock.patch.object(game, "update_country_centers"), \
                mock.patch.object(map_buttons, "render_buttons"):
            game.handle_events([pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, pos=confirm_pos, button=1)])
        play_sound.assert_called_once_with("start")
        self.assertEqual(game.session.active_players, [country])

        for disabled, players in ((False, []), (True, [country])):
            with self.subTest(confirmations_disabled=disabled), \
                    mock.patch.object(c, "DISABLE_POPUP_CONFIRMATIONS", disabled), \
                    mock.patch.object(game, "refresh_map_layers"), \
                    mock.patch.object(game, "update_country_centers"):
                game.session.active_players = []
                game.pending_selection = country
                game.update()
                self.assertEqual(game.session.active_players, players)
                self.assertEqual(game.pending_selection, None if disabled else country)


if __name__ == "__main__":
    unittest.main()

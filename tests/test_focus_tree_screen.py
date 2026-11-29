"""Exercise the map entry point and the focus board controls."""

import unittest
from unittest.mock import patch

import pygame

from map_logic import focus_trees
from screens.game import map_buttons, map_input
from tests import app_harness


TREE = {
    "survey": {"name": "Industrial Survey", "turns": 2, "position": [1, 0]},
    "grants": {"name": "Factory Grants", "turns": 2, "position": [0, 1], "prerequisites": ["survey"]},
}


class FocusTreeScreenTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        self.game = app_harness.boot_map()
        self.addCleanup(setattr, self.controller, "active_state", self.controller.active_state)

    def test_country_picker_toggle_and_player_button_share_the_world_setting(self):
        game = self.game
        with patch.object(game.world, "default_focus_tree", TREE), patch.object(game.session, "selection_mode", True), \
                patch.object(game, "pending_selection", None), patch.dict(game.world.scenario_settings, use_focus_trees=False):
            game.draw(self.surface)
            click = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=game.focus_checkbox_rect.center)
            map_input._handle_country_selection(game, click, *click.pos, False)
            self.assertTrue(focus_trees.enabled(game.world))
            game.session.selection_mode = False
            with patch.object(game, "selected_province", None):
                map_buttons.update_button_states(game)
                self.assertTrue(game.btn_gp_focus.visible)
                self.assertFalse(game.btn_gp_focus.disabled)

    def test_player_can_select_and_undo_without_leaving_the_board(self):
        game = self.game
        country = game.session.player_country
        with patch.object(game.world, "default_focus_tree", TREE), patch.object(game.session, "selection_mode", False), \
                patch.dict(game.world.scenario_settings, use_focus_trees=True), patch.dict(game.world.nation_data[country]):
            self.controller.active_state = game
            game.btn_gp_focus.callback()
            self.controller.flip_state()
            screen = self.controller.active_state
            self.assertIs(screen, self.controller.states["FOCUS_TREE"])
            screen.draw(self.surface)
            screen.nodes["survey"].callback()
            screen.change_focus()
            self.assertEqual(focus_trees.progress_for(game.world, country)["queued"], "survey")
            screen.change_focus()
            self.assertEqual(focus_trees.progress_for(game.world, country), {})
            screen.exit_screen()
            self.controller.flip_state()
            self.assertIs(self.controller.active_state, game)

    def test_spectator_picks_another_country_and_cannot_select_a_focus(self):
        game = self.game
        country = game.session.player_country
        with patch.object(game.world, "default_focus_tree", TREE), patch.object(game.session, "player_country", "Spectator"), \
                patch.dict(game.world.scenario_settings, use_focus_trees=True), \
                patch("screens.game.focus_tree.pickers.open_listbox_selector") as pick:
            self.controller.active_state = game
            game.btn_gp_focus.callback()
            entries, open_country = pick.call_args.args[3:5]
            self.assertIn(country, {key for _label, key in entries})
            open_country(country)
            self.controller.flip_state()
            screen = self.controller.active_state
            self.assertEqual(screen.country_id, country)
            self.assertFalse(screen.can_select())
            screen.change_focus()
            self.assertEqual(focus_trees.progress_for(game.world, country), {})

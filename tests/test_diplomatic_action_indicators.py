"""Tests for bilateral-action response predictions in the map diplomacy menu."""

from data import queries
import unittest
from unittest.mock import patch

import pygame

from map_logic.ai import ai_evaluation, ai_prompts
from map_logic.diplomacy import volunteers
from map_logic.diplomacy.action_definitions import availability
from screens.game import map_buttons
from screens.game.map_buttons import bilateral_response_forecast
from tests import app_harness
from tests.stub_map_screen import StubMapScreen, map_double
from ui.widgets.ui_elements import Button


def nation(**overrides):
    data = {"at_war_with": [], "claims": [], "puppets": [],
            "master": "", "puppet_type": "", "faction": "",
            "is_faction_leader": False, "temp_modifiers": {},
            "pending_diplomacy": {}}
    data.update(overrides)
    return data


class BlockedCountryActionTests(unittest.TestCase):
    """Every grey button on the country menu carries the NO mark with its reason."""

    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        self.nations = self.game.world.nation_data
        self.game.ai_response_images = {key: pygame.Surface((16, 16)) for key in ("YES", "NO", "MAYBE")}
        map_buttons._build_province_buttons(self.game)
        self.game.home_of("A")["units"] = [{"owner": "A", "type": "Infantry Type 1910", "health": 100, "max_health": 100}]

    def update(self, owner="B"):
        self.game._presentation_cache_revision += 1
        self.game.selected_province = self.game.home_of(owner)
        map_buttons._update_player_province_buttons(self.game, owner)
        shown = [button for button in self.game.foreign_action_buttons if button.visible]
        for button in shown:
            if button.disabled:
                self.assertIs(button.right_image, self.game.ai_response_images["NO"], button.text)
                self.assertTrue(button.right_image_tooltip.endswith((".", "!")), button.text)
                self.assertFalse(button.right_image_tooltip[0].islower(), button.text)
        return shown

    def test_each_blocked_button_says_why_in_each_situation(self):
        settings = self.game.world.scenario_settings

        def peace():
            pass

        def war():
            self.game.set_war("A", "B")

        def foreign_war():
            self.game.set_war("B", "C")

        def truce():
            self.nations["A"]["truces"] = {"B": 3}
            self.nations["B"]["truces"] = {"A": 3}

        def peace_offer_sent():
            self.game.set_war("A", "B")
            self.nations["A"]["pending_diplomacy"]["B"] = {"action": "PEACE_TREATY", "turns": 1}

        def same_faction():
            self.game.set_faction("Pact", "B", "A")

        def battle_royale():
            self.game.set_war("A", "B")
            settings["battle_royale"] = True

        def everything_off():
            settings.update(disable_factions=True, allow_guarantees=False, allow_volunteers=False,
                            allow_military_attaches=False)

        def no_divisions():
            self.game.set_war("B", "C")
            self.game.home_of("A")["units"] = []

        def returning_volunteers():
            self.nations["A"]["volunteer_missions"] = {"B": {"state": volunteers.RETURNING, "turns_left": 2}}

        def unanswered_volunteers():
            self.game.set_war("B", "C")
            self.nations["A"]["volunteer_missions"] = {"B": {"state": volunteers.AWAITING, "held_units": []}}

        def tactical():
            self.game.session.tactical_mode = True

        for situation in (peace, war, foreign_war, truce, peace_offer_sent, same_faction, battle_royale,
                          everything_off, no_divisions, returning_volunteers, unanswered_volunteers, tactical):
            with self.subTest(situation=situation.__name__):
                self.setUp()
                settings = self.game.world.scenario_settings
                situation()
                self.assertTrue(any(button.disabled for button in self.update()))

    def test_the_guarantee_button_names_the_rule_that_blocks_it_and_then_clears(self):
        button = self.game.btn_guarantee
        self.update()
        self.assertFalse(button.disabled)
        self.assertIsNone(button.right_image)
        self.game.world.scenario_settings["allow_guarantees"] = False
        self.update()
        self.assertEqual(button.right_image_tooltip, availability(self.game, "A", "B", "GUARANTEE").reason)
        self.game.world.scenario_settings["allow_guarantees"] = True
        self.update()
        self.assertIsNone(button.right_image)
        self.assertFalse(button.right_image_tooltip)

    def test_a_promise_can_still_end_while_guarantees_are_off(self):
        self.nations["A"]["guarantees"] = ["B"]
        self.game.world.scenario_settings["allow_guarantees"] = False
        self.update()
        self.assertFalse(self.game.btn_guarantee.disabled)
        self.assertIsNone(self.game.btn_guarantee.right_image)


class BilateralResponseIndicatorTests(unittest.TestCase):
    def setUp(self):
        self.screen = map_double(
            player_country="Sender",
            active_players=["Sender"],
            nation_data={"Sender": nation(), "Target": nation()},
            map_data={},
            scenario_settings={},
        )

    def test_ai_target_uses_the_real_verdict(self):
        self.screen.world.nation_data["Target"]["at_war_with"] = ["Enemy"]
        self.assertEqual(
            bilateral_response_forecast(self.screen, "Target",
                                         "SEND_MILITARY_ATTACHE")[0],
            "YES")

    def test_legal_human_target_is_unpredictable(self):
        self.screen.world.nation_data["Target"]["at_war_with"] = ["Enemy"]
        self.screen.session.active_players.append("Target")
        self.assertEqual(
            bilateral_response_forecast(self.screen, "Target",
                                         "SEND_MILITARY_ATTACHE")[0],
            "MAYBE")

    def test_invalid_target_has_no_indicator(self):
        self.assertIsNone(
            bilateral_response_forecast(self.screen, "Missing",
                                         "SEND_MILITARY_ATTACHE")[0])

    def test_access_mark_and_hover_use_the_same_verdict(self):
        pygame.font.init()
        screen = self.screen
        screen.small_font = pygame.font.Font(None, 16)
        surface = pygame.Surface((640, 480))
        pane = screen.scroll_state("country_actions")
        pane.content_rect = surface.get_rect()
        screen.ai_response_images = {key: pygame.Surface((16, 16)) for key in ("YES", "NO")}
        button = Button(40, 80, (180, 30), "blue", "Request Access", lambda: None)
        screen.country_action_buttons = [button]
        nations = screen.world.nation_data
        nations["Sender"]["at_war_with"] = ["Enemy"]

        action = "REQ_MILITARY_ACCESS"
        for target_enemies, mark in ((["Enemy"], "YES"), ([], "NO")):
            with self.subTest(mark=mark):
                nations["Target"]["at_war_with"] = target_enemies
                screen._presentation_cache_revision += 1
                verdict = ai_evaluation.evaluate_verdict(nations, {}, "Target", "Sender", action)
                map_buttons.set_bilateral_response_indicator(screen, button, "Target", action)
                self.assertIs(button.right_image, screen.ai_response_images[mark])
                self.assertTrue(verdict.reason)
                self.assertEqual(button.right_image_tooltip, verdict.reason)
                with patch.object(map_buttons.tooltip, "draw_text_tooltip") as draw, \
                        patch.object(pygame.mouse, "get_pos", return_value=button.right_image_rect().center) as mouse:
                    map_buttons.draw_bilateral_response_tooltip(screen, surface)
                    draw.assert_called_once()
                    draw.reset_mock()
                    mouse.return_value = button.rect.midleft
                    map_buttons.draw_bilateral_response_tooltip(screen, surface)
                    draw.assert_not_called()
                    mouse.return_value = button.right_image_rect().center
                    pane.content_rect = button.rect.move(0, -button.rect.height)
                    map_buttons.draw_bilateral_response_tooltip(screen, surface)
                    draw.assert_not_called()
                    pane.content_rect = surface.get_rect()

        map_buttons.set_bilateral_response_indicator(screen, button, "Target", action, applicable=False)
        self.assertIsNone(button.right_image)
        self.assertFalse(button.right_image_tooltip)

    def test_scripted_response_reason_takes_precedence_over_ai_verdict(self):
        screen = self.screen
        screen.world.scenario_settings["use_scripted_events"] = True
        screen.world.map_data[1] = {"id": 1, "owner": "Target"}
        screen.world.nation_data["Target"]["scripted_events"] = [{
            "conditions": [{"kind": "always"}],
            "actions": [{"kind": "answer_proposal", "country": "Sender", "proposal": "REQ_MILITARY_ACCESS", "accept": True}],
        }]
        action = "REQ_MILITARY_ACCESS"
        self.assertEqual(map_buttons.bilateral_response_forecast(screen, "Target", action),
                         ("YES", ai_prompts.AI_FALLBACK_RESPONSES["SCRIPTED_RESPONSE_REASON"]))

    def test_member_invitation_shows_no_for_ai_and_human_targets(self):
        queries.set_country_faction(self.screen.world.nation_data, 'Sender', 'Pact')
        for nation_name in ("Sender", "Target"):
            self.screen.world.nation_data[nation_name]["at_war_with"] = ["Enemy"]
        for human_target in (False, True):
            with self.subTest(human_target=human_target):
                self.screen.session.active_players = ["Sender", "Target"] if human_target else ["Sender"]
                result = availability(self.screen, "Sender", "Target", "FACTION_INVITE")
                self.assertTrue(result.reason)
                self.assertEqual(map_buttons.bilateral_response_forecast(
                    self.screen, "Target", "FACTION_INVITE"), ("NO", result.reason))

    def test_join_request_to_a_member_shows_no_for_ai_and_human_targets(self):
        queries.set_country_faction(self.screen.world.nation_data, 'Target', 'Pact')
        for human_target in (False, True):
            with self.subTest(human_target=human_target):
                self.screen.session.active_players = ["Sender", "Target"] if human_target else ["Sender"]
                self.assertEqual(bilateral_response_forecast(
                    self.screen, "Target", "JOIN_FACTION_REQ")[0], "NO")

    def test_legal_leader_invitation_keeps_the_ai_acceptance_prediction(self):
        queries.set_country_faction(self.screen.world.nation_data, 'Sender', 'Pact')
        queries.set_faction_leadership(self.screen.world.nation_data, 'Sender', True)
        for nation_name in ("Sender", "Target"):
            self.screen.world.nation_data[nation_name]["at_war_with"] = ["Enemy"]
        self.assertEqual(bilateral_response_forecast(
            self.screen, "Target", "FACTION_INVITE")[0], "YES")
        self.screen.world.nation_data["Target"]["truces"] = {"Sender": 2}
        self.assertEqual(bilateral_response_forecast(
            self.screen, "Target", "FACTION_INVITE")[0], "NO")

    def test_legal_join_request_keeps_the_ai_acceptance_prediction(self):
        from map_logic.ai import ai_tuning
        self.screen.world.nation_data['Target'].update(temp_modifiers={'Sender': {'general': ai_tuning.AI_RELATION_FACTION_THRESHOLD}})
        queries.set_country_faction(self.screen.world.nation_data, 'Target', 'Pact')
        queries.set_faction_leadership(self.screen.world.nation_data, 'Target', True)
        self.assertEqual(bilateral_response_forecast(
            self.screen, "Target", "JOIN_FACTION_REQ")[0], "YES")


if __name__ == "__main__":
    unittest.main()

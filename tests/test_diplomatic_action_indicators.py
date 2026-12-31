"""Tests for bilateral-action response predictions in the map diplomacy menu."""

from data import queries
import unittest
from unittest.mock import patch

import pygame

from map_logic.ai import ai_evaluation, ai_prompts
from map_logic.diplomacy.action_definitions import availability
from screens.game import map_buttons
from screens.game.map_buttons import bilateral_response_forecast
from tests.stub_map_screen import map_double
from ui.widgets.ui_elements import Button


def nation(**overrides):
    data = {"at_war_with": [], "claims": [], "puppets": [],
            "master": "", "puppet_type": "", "faction": "",
            "is_faction_leader": False, "temp_modifiers": {},
            "pending_diplomacy": {}}
    data.update(overrides)
    return data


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

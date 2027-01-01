"""Faction invitation permissions at drafting, delivery, and acceptance."""

import copy
import unittest
from unittest import mock

from data import queries
from ui.dialogs import pickers
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError
from map_logic.diplomacy import diplomacy_messages, faction_actions, faction_leadership, player_diplomacy_actions, treaty_effects
from tests.stub_map_screen import state_owner, StubMapScreen
from screens.game import spectator_controls
from data.session_state import LOCAL_PLAY
class FactionInvitationTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["Leader", "Member", "Outsider"],
                                  human_players=["Leader", "Member", "Outsider"])
        self.game.set_faction("Pact", "Leader", "Member")
        self.game.selected_province = self.game.home_of("Outsider")

    def raw_invitation(self, sender):
        self.game.world.nation_data[sender]["pending_diplomacy"]["Outsider"] = {
            "action": "FACTION_INVITE", "turns": 0, "timer": 0, "message": "Please join."}

    def test_member_cannot_draft_an_invitation_through_the_player_handler(self):
        self.game.session.player_country = "Member"
        player_diplomacy_actions.handle_specific_action(self.game, "FACTION_INVITE")
        self.assertEqual(self.game.pending_action("Member", "Outsider"), "")
        self.assertTrue(self.game.feedback, "the player must learn why nothing happened")

    def test_join_request_to_a_member_directs_the_player_to_the_leader(self):
        self.game.session.player_country = "Outsider"
        self.game.selected_province = self.game.home_of("Member")
        player_diplomacy_actions.handle_specific_action(self.game, "JOIN_FACTION_REQ")
        self.assertEqual(self.game.pending_action("Outsider", "Member"), "")
        self.assertIn("faction leader", self.game.feedback[-1])

    def test_join_request_to_the_leader_can_be_sent_and_undone(self):
        self.game.session.player_country = "Outsider"
        self.game.selected_province = self.game.home_of("Leader")
        player_diplomacy_actions.handle_specific_action(self.game, "JOIN_FACTION_REQ")
        self.assertEqual(self.game.pending_action("Outsider", "Leader"), "JOIN_FACTION_REQ")
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
        player_diplomacy_actions.handle_specific_action(self.game, "JOIN_FACTION_REQ")
        self.assertEqual(self.game.pending_action("Outsider", "Leader"), "")

    def test_imported_join_request_to_a_member_is_not_delivered(self):
        self.game.world.nation_data["Outsider"]["pending_diplomacy"]["Member"] = {
            "action": "JOIN_FACTION_REQ", "turns": 0, "timer": 0, "message": "Let us join."}
        self.game.run_turn()
        self.assertEqual(self.game.inbound("Member", "Outsider"), [])
        self.assertEqual(self.game.pending_action("Outsider", "Member"), "")

    def test_leader_can_invite_and_the_outsider_can_join_at_peace(self):
        diplomacy_messages.save_text_drafts(self.game.world.nation_data, "Leader", "Outsider", ["Please join."])
        player_diplomacy_actions.handle_specific_action(self.game, "FACTION_INVITE")
        # An offer carries the message that the player queued in Mail.
        self.assertEqual(self.game.pending("Leader", "Outsider")["message"], "Please join.")
        self.game.run_turn()
        self.assertTrue(self.game.inbound("Outsider", "Leader"))
        self.game.session.player_country = "Outsider"
        player_diplomacy_actions.handle_accept_req(self.game, "Leader", "Accepted.")
        self.game.run_turn()
        self.assertEqual(queries.get_country_faction('Outsider', self.game.world.nation_data), "Pact")
        self.assertFalse(queries.is_faction_leader('Outsider', self.game.world.nation_data))
        self.assertTrue(all(not self.game.world.nation_data[n]["at_war_with"]
                            for n in ("Leader", "Member", "Outsider")))

    def test_legacy_member_draft_is_removed_before_delivery(self):
        self.raw_invitation("Member")
        self.game.run_turn()
        self.assertEqual(self.game.inbound("Outsider", "Member"), [])
        self.assertEqual(self.game.pending_action("Member", "Outsider"), "")

    def test_losing_leadership_before_sending_prevents_delivery(self):
        self.game.propose("Leader", "Outsider", "FACTION_INVITE")
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
        self.game.run_turn()
        self.assertEqual(self.game.inbound("Outsider", "Leader"), [])
        self.assertEqual(self.game.pending_action("Leader", "Outsider"), "")

    def test_former_leader_can_cancel_an_unsent_invitation(self):
        self.game.propose("Leader", "Outsider", "FACTION_INVITE")
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
        player_diplomacy_actions.handle_specific_action(self.game, "FACTION_INVITE")
        self.assertEqual(self.game.pending_action("Leader", "Outsider"), "")

    def test_losing_leadership_after_sending_prevents_acceptance(self):
        self.game.propose("Leader", "Outsider", "FACTION_INVITE")
        self.game.run_turn()
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
        self.game.session.player_country = "Outsider"
        player_diplomacy_actions.handle_accept_req(self.game, "Leader", "Accepted.")
        self.game.run_turn()
        self.assertEqual(queries.get_country_faction('Outsider', self.game.world.nation_data), "")

    def test_kick_blocks_acceptance_for_one_planning_turn_after_rename_and_succession(self):
        game = self.game
        game.set_faction("Pact", "Leader", "Member", "Outsider")
        data = game.world.nation_data
        game.propose("Leader", "Member", "KICK_FACTION_MEMBER")
        game.run_turn()
        self.assertEqual(queries.get_country_faction("Member", data), "")
        self.assertTrue(faction_actions.rename_faction(data, "Leader", "Pact", "Renamed Pact"))
        faction_leadership.transfer(data, "Leader", "Outsider")

        self.assertTrue(treaty_effects.apply_treaty_effect(game, "FACTION_INVITE", "Outsider", "Member").blocked)
        diplomacy_messages.set_pending(data, "Outsider", "Member", "FACTION_INVITE", turns=1)
        invitation = game.pending("Outsider", "Member")
        self.assertTrue(invitation)
        driver = MapRealtimeDriver(game)
        command = {"type": "country_diplomacy", "responses": {
            "Outsider": {"action": "FACTION_INVITE", "verdict": "ACCEPT", "request_id": invitation["request_id"]}}}
        with self.assertRaisesRegex(RealtimeError, "rejoin"):
            driver.validate_draft("Member", [command])
        diplomacy_messages.set_response(data, "Member", "Outsider", "ACCEPT", "FACTION_INVITE")
        data["Member"]["queued_ai_actions"] = [{"action": "JOIN_FACTION_REQ", "target": "Outsider"}]

        game.run_turn()
        self.assertEqual(queries.get_country_faction("Member", data), "")
        self.assertFalse(game.pending("Outsider", "Member"))
        self.assertFalse(game.pending("Member", "Outsider"))
        self.assertFalse(diplomacy_messages.get_response(data, "Member", "Outsider"))
        game.propose("Member", "Outsider", "JOIN_FACTION_REQ")
        self.assertEqual(game.pending_action("Member", "Outsider"), "JOIN_FACTION_REQ")

    def test_crossing_request_cannot_bypass_the_invitation_permission(self):
        for joiner_first in (False, True):
            with self.subTest(joiner_first=joiner_first):
                game = StubMapScreen(["Leader", "Member", "Outsider"],
                                     human_players=["Leader", "Member", "Outsider"])
                game.set_faction("Pact", "Leader", "Member")
                game.world.nation_data["Member"]["pending_diplomacy"]["Outsider"] = {
                    "action": "FACTION_INVITE", "turns": 0, "timer": 0, "message": "Join us."}
                game.world.nation_data["Outsider"]["pending_diplomacy"]["Member"] = {
                    "action": "JOIN_FACTION_REQ", "turns": 0, "timer": 0, "message": "Let us join."}
                if joiner_first:
                    reordered = list(reversed(list(game.world.nation_data.items())))
                    game.world.nation_data.clear()
                    game.world.nation_data.update(reordered)
                game.run_turn()
                self.assertEqual(queries.get_country_faction('Outsider', game.world.nation_data), "")
                self.assertEqual(game.inbound("Outsider", "Member"), [])

    def test_realtime_server_rejects_member_and_stale_leader_drafts(self):
        driver = MapRealtimeDriver(self.game)
        command = {"type": "country_diplomacy", "pending": {
            "Outsider": {"action": "FACTION_INVITE"}}}
        canonical = driver.validate_draft("Leader", [command])
        self.assertEqual(canonical[0]["pending"]["Outsider"]["action"], "FACTION_INVITE")
        with self.assertRaises(RealtimeError):
            driver.validate_draft("Member", [command])
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
        with self.assertRaises(RealtimeError):
            driver.validate_draft("Leader", [command])
        self.assertEqual(self.game.pending_action("Leader", "Outsider"), "")
        # Removing an unsent draft remains permitted after leadership changes.
        driver.validate_draft("Leader", [{"type": "country_diplomacy", "pending": {}}])

    def test_realtime_join_requests_must_address_the_current_leader(self):
        driver = MapRealtimeDriver(self.game)
        command = {"type": "country_diplomacy", "pending": {
            "Leader": {"action": "JOIN_FACTION_REQ"}}}
        driver.validate_draft("Outsider", [command])
        with self.assertRaisesRegex(RealtimeError, "faction leader"):
            driver.validate_draft("Outsider", [{"type": "country_diplomacy", "pending": {
                "Member": {"action": "JOIN_FACTION_REQ"}}}])
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
        with self.assertRaisesRegex(RealtimeError, "faction leader"):
            driver.validate_draft("Outsider", [command])

    def test_spectator_cannot_invite_from_a_member_or_a_stale_picker(self):
        self.game.selected_province = self.game.home_of("Member")
        with mock.patch.object(pickers, "open_listbox_selector") as selector:
            spectator_controls.spec_invite_faction(self.game)
            selector.assert_not_called()
            self.game.selected_province = self.game.home_of("Leader")
            spectator_controls.spec_invite_faction(self.game)
            callback = selector.call_args.args[-1]
            faction_leadership.transfer(self.game.world.nation_data, "Leader", "Member")
            callback("Outsider")
        self.assertEqual(queries.get_country_faction('Outsider', self.game.world.nation_data), "")


class FactionInvitationButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        cls.game = app_harness.boot_map()

    def setUp(self):
        from screens.game import map_buttons
        self.map_buttons = map_buttons
        game = self.game
        countries = sorted(queries.get_living_countries(game.world.map_data))[:3]
        self.leader, self.member, self.outsider = countries
        self.addCleanup(setattr, game.world, "factions", copy.deepcopy(game.world.factions))
        self.addCleanup(setattr, game.world, "faction_membership", game.world.faction_membership.copy())
        self.addCleanup(setattr, game.world, "diplomacy_revision", game.world.diplomacy_revision)
        for country in countries:
            original = game.world.nation_data[country]
            self.addCleanup(game.world.nation_data.__setitem__, country, original)
            game.world.nation_data[country] = copy.deepcopy(original)
            game.world.nation_data[country].update(master='', at_war_with=[], pending_diplomacy={}, diplo_responses={})
            queries.set_country_faction(game.world.nation_data, country, '')
        queries.set_country_faction(game.world.nation_data, self.leader, 'Invitation test faction')
        queries.set_faction_leadership(game.world.nation_data, self.leader, True)
        queries.set_country_faction(game.world.nation_data, self.member, 'Invitation test faction')
        fields = dict(player_country=self.member, active_players=countries,
                      selected_province=next(p for p in game.world.map_data.values()
                                             if p.get("owner") == self.outsider),
                      selection_mode=False, mode=LOCAL_PLAY, tactical_mode=False,
                      viewing_ai_moves=False, ai_is_thinking=False)
        for name, value in fields.items():
            patcher = mock.patch.object(state_owner(game, name), name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_player_invite_is_clickable_and_explains_leadership_and_preserves_undo(self):
        game = self.game
        self.map_buttons.update_button_states(game)
        self.assertTrue(game.btn_fac_invite.visible)
        self.assertFalse(game.btn_fac_invite.disabled)
        self.assertEqual(self.map_buttons.bilateral_response_forecast(game, self.outsider, "FACTION_INVITE")[0], "NO")
        with mock.patch.object(game, "show_feedback") as feedback:
            game.btn_fac_invite.callback()
        feedback.assert_called_once_with("Only a faction leader may invite members.")
        self.assertNotIn(self.outsider, game.world.nation_data[self.member]["pending_diplomacy"])
        game.session.player_country = self.leader
        self.map_buttons.update_button_states(game)
        self.assertFalse(game.btn_fac_invite.disabled)
        self.assertEqual(self.map_buttons.bilateral_response_forecast(game, self.outsider, "FACTION_INVITE")[0], "MAYBE")
        game.world.nation_data[self.member]["pending_diplomacy"][self.outsider] = {
            "action": "FACTION_INVITE", "turns": 0}
        game.session.player_country = self.member
        self.map_buttons.update_button_states(game)
        self.assertFalse(game.btn_fac_invite.disabled)

    def test_join_wars_button_follows_truce_rules_and_keeps_draft_cancellation(self):
        game = self.game
        countries = game.world.nation_data
        game.selected_province = next(p for p in game.world.map_data.values() if p.get("owner") == self.leader)
        countries[self.leader]["at_war_with"] = [self.outsider]
        countries[self.outsider]["at_war_with"] = [self.leader]
        self.map_buttons.update_button_states(game)
        self.assertFalse(game.btn_join_wars.disabled)
        countries[self.member]["truces"] = {self.outsider: 2}
        self.map_buttons.update_button_states(game)
        self.assertTrue(game.btn_join_wars.disabled)
        countries[self.member]["pending_diplomacy"][self.leader] = {"action": "JOIN_WARS", "turns": 0}
        self.map_buttons.update_button_states(game)
        self.assertFalse(game.btn_join_wars.disabled)
        game.btn_join_wars.callback()
        self.assertNotIn(self.leader, countries[self.member]["pending_diplomacy"])

    def test_spectator_invite_is_clickable_for_leaders_and_members(self):
        game = self.game
        game.session.player_country = "Spectator"
        for country in (self.member, self.leader):
            game.selected_province = next(p for p in game.world.map_data.values()
                                          if p.get("owner") == country)
            self.map_buttons.update_button_states(game)
            self.assertTrue(game.btn_spec_invite_fac.visible)
            self.assertFalse(game.btn_spec_invite_fac.disabled)
            if country == self.member:
                with mock.patch.object(game, "show_feedback") as feedback:
                    game.btn_spec_invite_fac.callback()
                feedback.assert_called_once_with("Only a faction leader may invite members.")

    def test_join_button_to_a_member_is_clickable_and_explains_who_to_ask(self):
        game = self.game
        game.session.player_country = self.outsider
        game.selected_province = next(p for p in game.world.map_data.values()
                                      if p.get("owner") == self.member)
        self.map_buttons.update_button_states(game)
        self.assertTrue(game.btn_fac_join_req.visible)
        self.assertFalse(game.btn_fac_join_req.disabled)
        self.assertEqual(self.map_buttons.bilateral_response_forecast(game, self.member, "JOIN_FACTION_REQ")[0], "NO")
        with mock.patch.object(game, "show_feedback") as feedback:
            game.btn_fac_join_req.callback()
        self.assertIn("faction leader", feedback.call_args.args[0])
        self.assertNotIn(self.member, game.world.nation_data[self.outsider]["pending_diplomacy"])
        game.selected_province = next(p for p in game.world.map_data.values()
                                      if p.get("owner") == self.leader)
        self.map_buttons.update_button_states(game)
        self.assertEqual(self.map_buttons.bilateral_response_forecast(game, self.leader, "JOIN_FACTION_REQ")[0], "MAYBE")

    def test_tactical_player_cannot_invite_even_when_the_country_leads(self):
        self.game.session.player_country = self.leader
        self.game.session.tactical_mode = True
        self.map_buttons.update_button_states(self.game)
        self.assertTrue(self.game.btn_fac_invite.disabled)


if __name__ == "__main__":
    unittest.main()

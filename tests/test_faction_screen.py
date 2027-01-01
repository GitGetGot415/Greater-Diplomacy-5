"""Faction-screen regression coverage for chairs and long member rosters."""

import unittest
from unittest.mock import patch


import pygame

import data.constants as c
from data import queries
from map_logic.diplomacy import faction_leadership, puppet_actions
from screens.game.faction import Faction_Screen
from tests.stub_map_screen import StubMapScreen
from data.session_state import REALTIME, TOURNAMENT


class FactionScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))

    def make_game(self, count=3):
        nations = [f"Nation {i}" for i in range(count)]
        game = StubMapScreen(nations, human_players=(nations[0],))
        game.set_faction("The Pact", nations[0], *nations[1:])
        return game, nations

    def test_leaderless_faction_is_repaired_instead_of_calling_members_puppets(self):
        game, nations = self.make_game()
        for nation in nations:
            queries.set_faction_leadership(game.world.nation_data, nation, False)

        self.assertEqual(faction_leadership.repair_leaderless_factions(game), ["The Pact"])
        self.assertTrue(any(queries.is_faction_leader(nation, game.world.nation_data)
                            for nation in nations))

        # The defensive UI fallback remains truthful if an editor creates the
        # transient state between frames.
        screen = Faction_Screen()
        screen.start_faction(game)
        queries.set_faction_leadership(game.world.nation_data, nations[0], False)
        for nation in nations[1:]:
            queries.set_faction_leadership(game.world.nation_data, nation, False)
        self.assertTrue(screen._claim_button("").disabled)

    def test_claim_needs_the_full_count_and_the_margin_now(self):
        """The count comes from the last turn processing. A member that has
        since fallen under the margin loses the claim at the next count, so the
        button must not offer it."""
        game, nations = self.make_game()
        leader, member = nations[0], nations[1]
        game.session.player_country = member
        game.set_income(leader, materials=1000, fuel=0, manpower=0)
        game.set_income(member, materials=1000, fuel=0, manpower=0)
        game.world.nation_data[member]["faction_pressure"] = c.FACTION_CHALLENGE_TURNS
        screen = Faction_Screen()
        screen.start_faction(game)

        button = screen._claim_button("")
        self.assertTrue(button.disabled)
        self.assertEqual(button.text, f"Need {c.FACTION_CHALLENGE_MARGIN}x The Leader")

        self.assertEqual(screen._member_status(screen._member(member)), "You")

        game.set_income(member, materials=1000 * c.FACTION_CHALLENGE_MARGIN * 2, fuel=0, manpower=0)
        screen.start_faction(game)
        self.assertFalse(screen._claim_button("").disabled)
        self.assertIn("Can Claim Now", screen._member_status(screen._member(member)))

    def open_rename(self, screen):
        with patch("ui.dialogs.ask_string") as ask:
            screen.start_rename()
        return ask

    def rename_button(self, screen):
        return next((el for el in screen.elements if el.text == "Rename Faction"), None)

    def test_rename_button_stays_and_opens_a_popup_with_the_current_name(self):
        game, _nations = self.make_game()
        screen = Faction_Screen()
        screen.start_faction(game)
        ask = self.open_rename(screen)
        self.assertEqual(ask.call_args.kwargs["initial"], "The Pact")
        self.assertEqual(ask.call_args.kwargs["max_length"], c.FACTION_NAME_MAX_LENGTH)
        self.assertIsNotNone(self.rename_button(screen))

    def test_rename_answer_renames_the_faction_and_keeps_the_button(self):
        game, nations = self.make_game()
        screen = Faction_Screen()
        screen.start_faction(game)
        self.open_rename(screen).call_args.args[2]("  New Pact  ")
        self.assertEqual(queries.get_country_faction(nations[1], game.world.nation_data), "New Pact")
        self.assertIsNotNone(self.rename_button(screen))

    def test_cancelled_rename_changes_nothing(self):
        game, nations = self.make_game()
        screen = Faction_Screen()
        screen.start_faction(game)
        self.open_rename(screen).call_args.args[2](None)
        self.assertEqual(queries.get_country_faction(nations[0], game.world.nation_data), "The Pact")

    def test_tournament_rename_records_the_host_command(self):
        from map_logic.actions.player_actions import collect_map_commands

        game, _nations = self.make_game()
        game.session.mode = TOURNAMENT
        screen = Faction_Screen()
        screen.start_faction(game)
        self.open_rename(screen).call_args.args[2]("New Pact")
        commands = collect_map_commands(game, game.session.player_country)
        self.assertIn({"type": "faction_rename", "name": "New Pact"}, commands)

    def test_realtime_rename_is_refused_when_diplomacy_cannot_be_edited(self):
        game, nations = self.make_game()
        game.session.mode = REALTIME
        screen = Faction_Screen()
        screen.start_faction(game)
        with patch("screens.game.faction.player_diplomacy_actions.can_edit_diplomacy", return_value=False):
            self.open_rename(screen).call_args.args[2]("New Pact")
        self.assertEqual(queries.get_country_faction(nations[0], game.world.nation_data), "The Pact")

    def test_members_do_not_get_a_rename_button(self):
        game, nations = self.make_game()
        game.session.player_country = nations[1]
        screen = Faction_Screen()
        screen.start_faction(game)
        self.assertIsNone(self.rename_button(screen))

    def kick_buttons(self, screen):
        """Select each other member in turn. Return its Kick button by the country that the button acts on."""
        found = {}
        for row in screen.members:
            screen.select_member(row["nation"])
            for button in [el for el in screen.elements if el.text in ("Kick", "Undo Kick")]:
                with patch.object(screen, "kick_member") as kick:
                    button.callback()
                found[kick.call_args.args[0]] = button
        return found

    def test_every_other_member_can_be_compared_by_leader_and_member(self):
        game, nations = self.make_game()
        leader, member, other = nations
        for nation, materials in ((leader, 3000), (member, 1000), (other, 2000)):
            game.set_income(nation, materials=materials, fuel=0, manpower=0)
        # The first comparison is with the leader, or with the strongest other member.
        for player, first in ((leader, other), (member, leader)):
            game.session.player_country = player
            screen = Faction_Screen()
            screen.start_faction(game)
            self.assertEqual(screen.selected_member, first)
            screen.select_member(player)
            self.assertEqual(screen.selected_member, first)
            for target in set(nations) - {player}:
                screen.select_member(target)
                with patch("screens.game.faction.dialogs.show_comparison_table") as table:
                    next(el for el in screen.elements if el.text == "Full Breakdown").callback()
                _title, headings, rows, footer = table.call_args.args
                self.assertTrue(headings[0].startswith(player))
                self.assertTrue(headings[1].startswith(target))
                self.assertEqual((rows[-1][0], rows[-1][2]),
                                 tuple(f"{faction_leadership.power_of(game, nation):,.1f}" for nation in (player, target)))
                # Only a leader and one of its possible challengers have a bar between them.
                self.assertEqual(any("Needed to claim" in line for line in footer), leader in (player, target))

    def test_a_faction_of_one_has_nobody_to_compare(self):
        game, _nations = self.make_game(1)
        screen = Faction_Screen()
        screen.start_faction(game)
        self.assertIsNone(screen.selected_member)
        self.assertNotIn("Full Breakdown", [el.text for el in screen.elements])
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen.additional_draw(surface)
        screen.draw_elements(surface)

    def test_leader_can_kick_an_exiled_member_and_undo_it(self):
        game, nations = self.make_game()
        leader, exile, other = nations
        game.home_of(exile)["owner"] = "Unclaimed"
        self.assertTrue(queries.is_government_in_exile(exile, game.world.map_data, game.world.nation_data))
        screen = Faction_Screen()
        screen.start_faction(game)
        self.assertEqual(set(self.kick_buttons(screen)), {exile, other})

        self.kick_buttons(screen)[exile].callback()
        self.assertEqual(self.kick_buttons(screen)[exile].text, "Undo Kick")
        self.kick_buttons(screen)[exile].callback()
        self.assertEqual(game.pending_action(leader, exile), "")

        self.kick_buttons(screen)[exile].callback()
        game.run_turn()
        self.assertEqual(set(queries.get_faction_members("The Pact", game.world.nation_data)), {leader, other})

    def test_puppets_cannot_be_kicked_but_their_master_can(self):
        game, nations = self.make_game(4)
        leader, own_puppet, master, foreign_puppet = nations
        data = game.world.nation_data
        puppet_actions.assign_puppet(game.world.map_data, data, leader, own_puppet)
        puppet_actions.assign_puppet(game.world.map_data, data, master, foreign_puppet)
        screen = Faction_Screen()
        screen.start_faction(game)

        disabled = {nation: button.disabled for nation, button in self.kick_buttons(screen).items()}
        self.assertEqual(disabled, {own_puppet: True, master: False, foreign_puppet: True})
        # Every other sender of this action uses the same rule.
        for puppet in (own_puppet, foreign_puppet):
            game.propose(leader, puppet, "KICK_FACTION_MEMBER")
            self.assertEqual(game.pending_action(leader, puppet), "")

        self.kick_buttons(screen)[master].callback()
        game.run_turn()
        self.assertEqual(set(queries.get_faction_members("The Pact", data)), {leader, own_puppet})

    def test_a_queued_kick_is_dropped_if_the_member_becomes_a_puppet(self):
        game, nations = self.make_game()
        leader, member, master = nations
        data = game.world.nation_data
        game.propose(leader, member, "KICK_FACTION_MEMBER")
        puppet_actions.assign_puppet(game.world.map_data, data, master, member)
        game.run_turn()
        self.assertEqual(set(queries.get_faction_members("The Pact", data)), set(nations))

    def test_only_the_leader_gets_kick_buttons(self):
        game, nations = self.make_game()
        game.session.player_country = nations[1]
        screen = Faction_Screen()
        screen.start_faction(game)
        self.assertEqual(self.kick_buttons(screen), {})

    def test_realtime_kick_is_refused_when_diplomacy_cannot_be_edited(self):
        game, nations = self.make_game()
        game.session.mode = REALTIME
        screen = Faction_Screen()
        screen.start_faction(game)
        with patch("screens.game.faction.player_diplomacy_actions.can_edit_diplomacy", return_value=False):
            screen.kick_member(nations[1])
        self.assertEqual(game.pending_action(nations[0], nations[1]), "")

    def visible_members(self, screen):
        """The names on the member rows, from top to bottom."""
        return [el.text for el in screen.elements if getattr(el, "is_scrollable", False)]

    def test_large_roster_is_scrollable_to_its_last_member(self):
        game, nations = self.make_game(30)
        screen = Faction_Screen()
        screen.start_faction(game)
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen.additional_draw(surface)
        screen.draw_elements(surface)
        self.assertLess(screen.scroll.limit, 0)
        seen = set(self.visible_members(screen))
        self.assertLess(len(seen), len(nations))

        while screen.scroll.value > screen.scroll.limit:
            before = screen.scroll.value
            screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-1))
            self.assertLess(screen.scroll.value, before)
            seen.update(self.visible_members(screen))
        self.assertEqual(seen, set(nations))

    def test_roster_is_sorted_by_strength_then_visible_country_name(self):
        game, nations = self.make_game()
        game.world.nation_data[nations[0]]["name"] = "Zulu"
        game.world.nation_data[nations[1]]["name"] = "alpha"
        game.world.nation_data[nations[2]]["name"] = "Bravo"
        screen = Faction_Screen()
        screen.start_faction(game)
        self.assertEqual(self.visible_members(screen), ["alpha", "Bravo", "Zulu"])

        game.set_income(nations[2], materials=50000)
        screen.start_faction(game)
        self.assertEqual(self.visible_members(screen), ["Bravo", "alpha", "Zulu"])

    def test_roster_identifies_a_landless_member_as_a_government_in_exile(self):
        game, nations = self.make_game()
        exile = nations[1]
        province = game.home_of(exile)
        del game.world.map_data[str(province["id"])]
        del game.world.id_to_province[province["id"]]
        screen = Faction_Screen()
        screen.start_faction(game)

        self.assertEqual(screen._member_status(screen._member(exile)), "Government in Exile")


if __name__ == "__main__":
    unittest.main()

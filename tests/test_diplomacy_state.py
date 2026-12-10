"""Covers the small shared edits to a nation's diplomatic bookkeeping.

Each of these was written out three or four times across the diplomatic
agreement actions with a different guard style, and
the odd one out was always the one that could raise. The cases here are the
ones that used to differ between copies: a nation that has never been given the
key at all, and a list that is already in the state being asked for.
"""

import unittest


from map_logic.diplomacy import faction_actions, puppet_actions, war_actions
from map_logic.system32 import combat_rules


class WarListTests(unittest.TestCase):
    def test_link_war_is_bidirectional(self):
        data = {"A": {}, "B": {}}
        war_actions.link_war(data, "A", "B")
        self.assertEqual(data["A"]["at_war_with"], ["B"])
        self.assertEqual(data["B"]["at_war_with"], ["A"])

    def test_link_war_survives_a_nation_with_no_war_list(self):
        """join_faction_wars indexed nation_data directly here and raised
        KeyError for a nation that had never been to war."""
        data = {"A": {"at_war_with": []}}
        war_actions.link_war(data, "A", "Newcomer")
        self.assertEqual(data["Newcomer"]["at_war_with"], ["A"])

    def test_link_war_does_not_duplicate(self):
        data = {"A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]}}
        war_actions.link_war(data, "A", "B")
        self.assertEqual(data["A"]["at_war_with"], ["B"])

    def test_link_war_revokes_military_access_in_both_directions(self):
        """Faction and puppet war cascades also use link_war, not finalize_war."""
        data = {
            "Turkey": {"military_access": ["Germany"]},
            "Germany": {"military_access": ["Turkey"]},
        }
        war_actions.link_war(data, "Turkey", "Germany")

        self.assertEqual(data["Turkey"]["military_access"], [])
        self.assertEqual(data["Germany"]["military_access"], [])

    def test_add_enemy_reports_whether_it_changed_anything(self):
        """finalize_war starts a war-duration counter off this answer, so a
        re-declaration must not reset the clock."""
        data = {"A": {}}
        self.assertTrue(war_actions.add_enemy(data, "A", "B"))
        self.assertFalse(war_actions.add_enemy(data, "A", "B"))

    def test_remove_enemy_reports_whether_it_changed_anything(self):
        data = {"A": {"at_war_with": ["B"]}}
        self.assertTrue(war_actions.remove_enemy(data, "A", "B"))
        self.assertFalse(war_actions.remove_enemy(data, "A", "B"))
        self.assertFalse(war_actions.remove_enemy(data, "Nobody", "B"))


class CallToArmsTests(unittest.TestCase):
    """A pact does not undo a peace you already signed.

    From the "says i signed peace but shows still at war w guangxi" save. Japan
    made peace with the Guangxi Clique on turn 7 -- the war gone from both lists,
    a twelve-turn truce on both -- and on turn 8 it was back with the truce still
    at eleven. war_durations had no entry for the new war, which is link_war's
    signature rather than finalize_war's, and Guangxi's inbox held five
    CALL_TO_ARMS and JOIN_WARS messages from its faction. join_faction_wars
    linked every war the caller had and never looked at a truce.
    """

    def setUp(self):
        self.data = {
            "JOINER": {"at_war_with": [], "faction": "PACT",
                       "truces": {"SETTLED": 12}, "diplo_cooldowns": {}},
            "CALLER": {"at_war_with": ["SETTLED", "STILL_FIGHTING"],
                       "faction": "PACT", "truces": {}, "diplo_cooldowns": {}},
            "SETTLED": {"at_war_with": ["CALLER"], "truces": {"JOINER": 12}},
            "STILL_FIGHTING": {"at_war_with": ["CALLER"], "truces": {}},
        }

    def answer_the_call(self):
        faction_actions.join_faction_wars({}, self.data, "JOINER", "CALLER")

    def test_a_truce_survives_the_call(self):
        self.answer_the_call()

        self.assertNotIn("SETTLED", self.data["JOINER"]["at_war_with"])
        self.assertNotIn("JOINER", self.data["SETTLED"]["at_war_with"])

    def test_the_pact_is_still_honoured_for_everything_else(self):
        """Skipping the settled war is not the same as refusing the call."""
        self.answer_the_call()

        self.assertIn("STILL_FIGHTING", self.data["JOINER"]["at_war_with"])

    def test_a_one_sided_truce_still_counts(self):
        """Older saves hold a puppet's truce on one side only."""
        del self.data["JOINER"]["truces"]["SETTLED"]

        self.answer_the_call()

        self.assertNotIn("SETTLED", self.data["JOINER"]["at_war_with"])

    def test_an_expired_truce_does_not(self):
        self.data["JOINER"]["truces"]["SETTLED"] = 0
        self.data["SETTLED"]["truces"]["JOINER"] = 0

        self.answer_the_call()

        self.assertIn("SETTLED", self.data["JOINER"]["at_war_with"])


class PuppetPeaceTests(unittest.TestCase):
    def test_a_master_s_peace_leaves_a_truce_on_both_sides(self):
        """The war is removed both ways, so the truce that replaces it must be.

        Recorded on the puppet alone, the other party had no record of a peace
        it had just agreed to, and everything that reads a truce to decide
        whether a war may start saw nothing in the way.
        """
        data = {
            "MASTER": {"puppets": ["PUPPET"], "at_war_with": []},
            "PUPPET": {"at_war_with": ["FOE"], "master": "MASTER", "truces": {}},
            "FOE": {"at_war_with": ["PUPPET", "MASTER"], "truces": {}},
        }

        puppet_actions.pull_puppets_into_peace("MASTER", "FOE", data)

        self.assertEqual(data["PUPPET"]["at_war_with"], [])
        self.assertNotIn("PUPPET", data["FOE"]["at_war_with"])
        self.assertGreater(data["PUPPET"]["truces"]["FOE"], 0)
        self.assertGreater(data["FOE"]["truces"]["PUPPET"], 0)

    def test_assigned_puppet_tree_inherits_a_one_sided_master_truce(self):
        data = {
            "MASTER": {},
            "PUPPET": {"puppets": ["SUBJECT"], "at_war_with": ["FOE"]},
            "SUBJECT": {"master": "PUPPET", "truces": {"FOE": 5}},
            "FOE": {"at_war_with": ["PUPPET"], "truces": {"MASTER": 2}},
        }

        self.assertTrue(puppet_actions.assign_puppet({}, data, "MASTER", "PUPPET"))

        self.assertEqual(data["PUPPET"]["at_war_with"], [])
        self.assertEqual(data["FOE"]["at_war_with"], [])
        self.assertEqual(data["PUPPET"]["truces"]["FOE"], 2)
        self.assertEqual(data["FOE"]["truces"]["PUPPET"], 2)
        self.assertEqual(data["SUBJECT"]["truces"]["FOE"], 5)
        self.assertEqual(data["FOE"]["truces"]["SUBJECT"], 5)


class MilitaryAccessTests(unittest.TestCase):
    def test_access_is_dropped_both_ways(self):
        data = {"A": {"military_access": ["B"]}, "B": {"military_access": ["A"]}}
        war_actions.sever_military_access(data, "A", "B")
        self.assertEqual(data["A"]["military_access"], [])
        self.assertEqual(data["B"]["military_access"], [])

    def test_pending_requests_are_cancelled_too(self):
        """The request is moot once the two share a border by right."""
        data = {
            "A": {"pending_diplomacy": {"B": {"action": "REQ_MILITARY_ACCESS", "turns": 0}}},
            "B": {},
        }
        war_actions.sever_military_access(data, "A", "B")
        self.assertNotIn("B", data["A"]["pending_diplomacy"])

    def test_an_unrelated_pending_action_is_left_alone(self):
        data = {"A": {"pending_diplomacy": {"B": {"action": "TRADE", "turns": 0}}}, "B": {}}
        war_actions.sever_military_access(data, "A", "B")
        self.assertIn("B", data["A"]["pending_diplomacy"])

    def test_a_nation_with_no_access_list_is_survivable(self):
        war_actions.sever_military_access({"A": {}, "B": {}}, "A", "B")

    def test_reconcile_removes_access_from_a_legacy_war_save(self):
        """A load can contain an old direct war-list mutation rather than a
        war made through the normal action helper."""
        data = {
            "Turkey": {"at_war_with": ["Germany"], "military_access": []},
            "Germany": {"at_war_with": [], "military_access": ["Turkey"]},
        }

        war_actions.reconcile_military_access(data)

        self.assertNotIn("Turkey", data["Germany"]["military_access"])


class CooldownTests(unittest.TestCase):
    def test_only_the_named_direction_is_cleared(self):
        """A new war clears the belligerent's own cooldowns; joining a war
        clears both sides'. Merging them into one bidirectional call would have
        widened what a declaration does."""
        data = {
            "A": {"diplo_cooldowns": {"B": {"CALL_TO_ARMS": 3, "JOIN_WARS": 3, "TRADE": 3}}},
            "B": {"diplo_cooldowns": {"A": {"CALL_TO_ARMS": 3}}},
        }
        war_actions.clear_war_call_cooldowns(data, "A", "B")
        self.assertEqual(data["A"]["diplo_cooldowns"]["B"], {"TRADE": 3})
        self.assertEqual(data["B"]["diplo_cooldowns"]["A"], {"CALL_TO_ARMS": 3})

    def test_no_cooldowns_at_all_is_survivable(self):
        war_actions.clear_war_call_cooldowns({"A": {}}, "A", "B")


class MeetingEngagementTests(unittest.TestCase):
    """combat_rules decides which tiles swapped garrisons. The prediction
    bubble and the turn resolver both read it, so they cannot disagree."""

    def board(self):
        return {
            1: {"id": 1, "units": [{"owner": "A", "type": "Infantry",
                                    "order": {"type": "MOVE", "path": [2]}}]},
            2: {"id": 2, "units": [{"owner": "B", "type": "Infantry",
                                    "order": {"type": "MOVE", "path": [1]}}]},
        }

    def nations(self):
        return {"A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]}}

    def test_a_head_on_swap_is_found_once(self):
        pairs = combat_rules.find_meeting_pairs(self.board(), self.nations())
        self.assertEqual(pairs, [(1, 2)])

    def test_nations_not_at_war_just_pass_each_other(self):
        pairs = combat_rules.find_meeting_pairs(self.board(), {"A": {}, "B": {}})
        self.assertEqual(pairs, [])

    def test_a_unit_that_is_not_moving_starts_nothing(self):
        board = self.board()
        board[2]["units"][0]["order"] = {"type": "BOMBARD", "target_id": 1}
        self.assertEqual(combat_rules.find_meeting_pairs(board, self.nations()), [])

    def test_the_sides_are_the_units_actually_crossing(self):
        board = self.board()
        board[1]["units"].append({"owner": "A", "type": "Artillery",
                                  "order": {"type": "MOVE", "path": []}})
        _p1, _p2, side_a, side_b = combat_rules.meeting_sides({1: board[1], 2: board[2]}, (1, 2))
        self.assertEqual([u["type"] for u in side_a], ["Infantry"])
        self.assertEqual([u["type"] for u in side_b], ["Infantry"])

    def test_hotseat_hides_moves_the_viewer_did_not_order(self):
        """visible_to is why a prediction can be narrower than the resolution:
        the player must not be shown an enemy's orders."""
        pairs = combat_rules.find_meeting_pairs(self.board(), self.nations(), visible_to={"A"})
        self.assertEqual(pairs, [])

    def test_the_resolver_sees_everything(self):
        pairs = combat_rules.find_meeting_pairs(self.board(), self.nations(), visible_to=None)
        self.assertEqual(pairs, [(1, 2)])

    def test_sides_respect_visibility_too(self):
        board = self.board()
        _p1, _p2, side_a, side_b = combat_rules.meeting_sides(
            {1: board[1], 2: board[2]}, (1, 2), visible_to={"A"})
        self.assertEqual(len(side_a), 1)
        self.assertEqual(side_b, [])


class ForceCategoryTests(unittest.TestCase):
    """The AI's army-balance buckets. Deliberately not the same rule as
    queries.classify_unit_group -- reconciling them would change what the AI
    builds."""

    def categories(self):
        from data import queries
        return queries

    def test_the_ai_counts_cavalry_as_armour(self):
        q = self.categories()
        self.assertEqual(q.ai_force_category("Cavalry"), q.AI_FORCE_TANKS)

    def test_the_production_screen_still_counts_cavalry_as_infantry(self):
        """If these two ever agree, one of them has been changed by accident."""
        q = self.categories()
        self.assertEqual(q.classify_unit_group("Cavalry", {}), q.UNIT_GROUP_INFANTRY)

    def test_infantry_wins_over_armour(self):
        q = self.categories()
        self.assertEqual(q.ai_force_category("Infantry Tank"), q.AI_FORCE_INFANTRY)

    def test_convoys_are_not_counted_at_all(self):
        self.assertIsNone(self.categories().ai_force_category("Convoy"))

    def test_an_empty_name_is_not_counted(self):
        self.assertIsNone(self.categories().ai_force_category(""))


if __name__ == "__main__":
    unittest.main()

"""A country never answers its own unilateral action.

A leadership claim, leaving a faction, and disbanding one are aimed at the
sender itself. Each sits at turns=1 for a turn after it executes, and the reply
pass used to treat that like an offer from the sender to the sender: in
saves/same peace deals, Turkey claimed the leadership of its pact and the next
turn wrote "No. Our answer is no." to itself.
"""

import unittest
from unittest.mock import patch

from data import queries
from map_logic.ai import ai_prompts
from map_logic.diplomacy import ai_reply_handling, diplomacy_processor
from tests.stub_map_screen import StubMapScreen
from tests.test_ai_responses import lines_for


class SelfAimedActionTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["TUR", "ROM", "EST"], human_players=())
        self.game.set_faction("The Pact", "ROM", "TUR", "EST")

    def queue_self_action(self, action):
        info = {"action": action, "turns": 1}
        self.game.world.nation_data["TUR"]["pending_diplomacy"]["TUR"] = info
        return info

    def tasks(self):
        return [(task["sender"], task["target"], task["action"])
                for task in ai_reply_handling.gather_ai_tasks(self.game)]

    def test_a_leadership_claim_asks_nobody_to_answer_it(self):
        self.queue_self_action("CLAIM_FACTION_LEADERSHIP")
        self.assertNotIn(("TUR", "TUR", "CLAIM_FACTION_LEADERSHIP"), self.tasks())

    def test_leaving_still_lets_the_other_members_react(self):
        self.queue_self_action("LEAVE_FACTION")
        tasks = self.tasks()
        self.assertNotIn(("TUR", "TUR", "LEAVE_FACTION"), tasks)
        for member in ("ROM", "EST"):
            self.assertIn(("TUR", member, "LEAVE_FACTION"), tasks)

    def test_departure_notice_and_replies_have_the_correct_senders(self):
        self.game.propose("TUR", "TUR", "LEAVE_FACTION")
        replies = ai_prompts.AI_FALLBACK_RESPONSES
        with patch.object(replies, "get", wraps=replies.get) as fallback:
            self.game.run_turn()
        self.assertNotIn("FACTION_BETRAYED", [call.args[0] for call in fallback.call_args_list])

        self.assertFalse(queries.get_country_faction("TUR", self.game.world.nation_data))
        departures = lines_for("FACTION_DEPARTURE_NOTICE")
        for member in ("ROM", "EST"):
            [notice] = self.game.inbound(member, "TUR")
            self.assertIn(notice, departures)
            self.assertEqual(self.game.inbound("TUR", member), [])

        reply = "This betrayal will be remembered."
        with patch.object(ai_prompts, "resolve", return_value=reply):
            self.game.run_turn()
        for member in ("ROM", "EST"):
            self.assertEqual(self.game.inbound("TUR", member), [reply])
        self.assertEqual(self.game.inbound("TUR", "TUR"), [])

    def test_the_claimant_sends_itself_no_reply(self):
        info = self.queue_self_action("CLAIM_FACTION_LEADERSHIP")
        # Even if a reply were somehow on record, it would not be sent to itself.
        results = {("TUR", "TUR", "CLAIM_FACTION_LEADERSHIP"): {"message": "No. Our answer is no."}}
        diplomacy_processor._resolve_unilateral_replies(
            self.game, results, ["EST", "ROM", "TUR"], [], "TUR", "TUR",
            "CLAIM_FACTION_LEADERSHIP", info)
        inbox = self.game.world.nation_data["TUR"].get("inbox", [])
        self.assertFalse([msg for msg in inbox if msg.get("sender") in ("TUR", "To: TUR")])


if __name__ == "__main__":
    unittest.main()

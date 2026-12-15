"""The AI must speak as itself, and ABSOLUTE must let it speak at all.

Two separate faults with the same symptom -- messages that do not read like the
nation sent them.

Nothing ever told the model what voice to write in. Every prompt named the
nation ("You are the leader of X") and left the rest to be inferred, which a
strong model does and a small one does not: on llama3, Switzerland wrote
"Switzerland accepts your offer" into a message already labelled as from
Switzerland.

And should_consult returned len(candidates) > 1, gating on the size of the menu
before the immersion level was consulted at all. Because choosing and phrasing
were deliberately merged into one call, skipping the choice silently skipped the
wording too -- so a nation with exactly one legal option sent its canned line at
every level including ABSOLUTE, whose whole purpose is that the world writes its
own diplomacy. saves/generic message despite absolute ai is almost entirely
"We accept your proposal."
"""

from data import queries
import unittest


import data.constants as c
from map_logic.ai import ai_director, ai_prompts
from tests.stub_map_screen import MapDouble
from tests.test_ai_responses import lines_for


class VoiceRuleStatedTests(unittest.TestCase):
    """It has to actually be in the prompts, or none of the rest matters."""

    def test_the_shared_prompt_tail_states_the_voice(self):
        tail = ai_prompts.action_rules_and_schema("event", "text")
        self.assertIn(ai_prompts.VOICE_RULE, tail)

    def test_every_long_prompt_inherits_it(self):
        prompts = [ai_prompts.get_unilateral_system_prompt("They declared war."),
                   ai_prompts.get_bilateral_system_prompt(True),
                   ai_prompts.get_bilateral_system_prompt(False, allow_override=True,
                                                          reason="marginal", confidence=0.3)]
        for prompt in prompts:
            with self.subTest(prompt=prompt[:40]):
                self.assertIn("first person plural", prompt)

    def test_the_director_prompt_states_it_too(self):
        """The director's reply is what carries the wording for every proposal
        the AI opens on its own initiative."""
        system, _user = ai_director.build_prompt(None, "Switzerland", [], 3)
        self.assertIn(ai_prompts.VOICE_RULE, system)


class ReplyActionTests(unittest.TestCase):
    def test_no_move_comes_first_and_is_called_normal(self):
        """Spain and the Reich each pressed for war on the other in refusing a
        place in the Axis, with WAR_DECLARATION first on the list."""
        self.assertEqual(ai_prompts.REPLY_ACTIONS[0], "NONE")
        rules = ai_prompts.action_rules_and_schema("proposal", "x")
        self.assertIn("Most replies take no action", rules)
        self.assertNotIn("You MUST specify the target country", rules)


class DirectorMessageTests(unittest.TestCase):
    def test_director_preserves_text_and_ignores_blank_or_nontext_fields(self):
        text = "Switzerland proposes a truce."
        reply = {"messages": {"0": text, "1": " ", "2": 42}}
        self.assertEqual(ai_director.messages_from(reply), {"0": text})


class ShouldConsultTests(unittest.TestCase):
    """Choosing and phrasing are two questions, not one."""

    def test_a_real_choice_is_always_worth_asking_about(self):
        self.assertTrue(ai_director.should_consult(["a", "b"], wants_prose=False))

    def test_a_forced_choice_is_skipped_when_nobody_wants_the_prose(self):
        """The cost lever this was added for: on a large map, most nations most
        turns. That must keep working."""
        self.assertFalse(ai_director.should_consult(["a"], wants_prose=False))

    def test_a_forced_choice_is_asked_when_the_prose_is_the_point(self):
        self.assertTrue(ai_director.should_consult(["a"], wants_prose=True))

    def test_an_empty_menu_is_never_worth_a_request(self):
        self.assertFalse(ai_director.should_consult([], wants_prose=True))
        self.assertFalse(ai_director.should_consult([], wants_prose=False))


class ProactiveWordingTests(unittest.TestCase):
    """The reply was in hand and every branch threw it away for a constant."""

    def setUp(self):
        from map_logic.diplomacy import diplomacy_processor
        self.dp = diplomacy_processor
        self.nation_data = {
            "Switzerland": {"at_war_with": ["Austria"], "faction": "", "puppets": [],
                            "master": "", "diplo_cooldowns": {}, "truces": {},
                            "pending_diplomacy": {}, "name": "Switzerland",
                            "adjective": "Swiss"},
            "Austria": {"at_war_with": ["Switzerland"], "faction": "", "puppets": [],
                        "master": "", "diplo_cooldowns": {}, "truces": {},
                        "pending_diplomacy": {}, "name": "Austria"},
        }

    class Screen(MapDouble):
        class Clock:
            total_turns = 5
        time_manager = Clock()

        def __init__(self, nation_data):
            self.world.nation_data = nation_data
            self.world.map_data = {}

    def retaliate(self, message, action="CEASEFIRE", llm=True):
        """`llm` marks the words as the model's, as ai_evaluation._reply does.
        A reply whose words failed the voice check carries its canned verdict
        line with llm False, and that line suits no other move."""
        out = []
        self.dp._process_ai_retaliation(
            self.Screen(self.nation_data), ["Switzerland", "Austria"], out,
            "Switzerland",
            {"action": action, "action_target": "Austria", "message": message,
             "follow_up_action": "NONE", "follow_up_target": "NONE", "llm": llm})
        return [row[4] for row in out]

    def test_the_leaders_own_words_are_what_gets_sent(self):
        self.assertEqual(self.retaliate("We have bled enough. Name your terms."),
                         ["We have bled enough. Name your terms."])

    def test_a_canned_verdict_line_is_not_reused_for_the_move(self):
        self.assertIn(self.retaliate("We reject your proposal.", llm=False)[0],
                      lines_for("PROACTIVE_CEASEFIRE"))

    def test_an_empty_reply_falls_back_to_the_canned_line(self):
        self.assertIn(self.retaliate("")[0], lines_for("PROACTIVE_CEASEFIRE"))

    def test_a_third_person_reply_keeps_its_words(self):
        self.assertEqual(self.retaliate("Switzerland offers a ceasefire.")[0],
                         "Switzerland offers a ceasefire.")

    def test_a_call_to_arms_carries_its_own_words_as_well(self):
        # Switzerland and Austria are fighting *each other* in this fixture, and
        # you cannot call your own enemy to arms -- war_calls drops that now. So
        # the two of them are allied here and given a real war to be called
        # into, which is the situation the wording is for.
        self.nation_data['Switzerland'].update(at_war_with=['Italy'])
        queries.set_country_faction(self.nation_data, 'Switzerland', 'Pact')
        self.nation_data['Austria'].update(at_war_with=[])
        queries.set_country_faction(self.nation_data, 'Austria', 'Pact')
        self.nation_data["Italy"] = {"at_war_with": ["Switzerland"], "faction": "",
                                     "puppets": [], "master": "", "diplo_cooldowns": {},
                                     "truces": {}, "pending_diplomacy": {}, "name": "Italy"}
        self.assertEqual(self.retaliate("Our line is breaking. Come now.", "CALL_TO_ARMS"),
                         ["Our line is breaking. Come now."])

    def test_a_war_declaration_still_carries_its_wargoal(self):
        """Its message field is the wargoal, not prose -- the same exception
        PROACTIVE_PROPOSALS.queued_message already makes."""
        real = c.AI_LLM_DIRECT_RETALIATION
        c.AI_LLM_DIRECT_RETALIATION = True
        try:
            sent = self.retaliate("We march at dawn.", "WAR_DECLARATION")
        finally:
            c.AI_LLM_DIRECT_RETALIATION = real
        self.assertEqual(sent, [c.WARGOAL_NO_CB])


if __name__ == "__main__":
    unittest.main()

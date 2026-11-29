"""Every nation asked in one turn must send the same prompt prefix.

A local model re-reads a prompt from the first token that differs from the last
one it saw, and the world picture is around ninety percent of what we send. So
naming the nation in the opening line, and weaving its own relation scores
through the politics block, made twelve nations pay the full cost twelve times:
measured against llama3 on the 1941 map, 179s for twelve majors, of which 156s
was re-reading a world that had not changed. Reordered so the shared part comes
first, the same twelve cost 28s and fit inside the default 45s turn budget.

Nothing about that is visible from reading the prompt, and any future edit that
puts a nation's name back at the top would silently undo it. Hence this file.
"""

import inspect
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from map_logic.ai import ai_candidates as ac, ai_director, ai_evaluation, ai_handler, ai_letters, ai_personality, ai_prompts

NATIONS = ["Alpha", "Beta", "Gamma", "Delta"]


def nation_data():
    data = {}
    for i, n in enumerate(NATIONS):
        data[n] = {
            "manpower": 1000 * (i + 1), "materials": 500 * (i + 1),
            "at_war_with": [NATIONS[(i + 1) % len(NATIONS)]],
            "faction": "Bloc" if i % 2 == 0 else "",
            "relations": {other: (i + 1) * 10 for other in NATIONS if other != n},
        }
    return data


def prompt_for(nation, data):
    """The whole thing, in the order ai_diplomacy actually sends it."""
    context = ai_evaluation.get_world_context(data, set(NATIONS), nation)
    bag = ac.Collector(nation, {})
    for other in NATIONS:
        if other != nation:
            bag.add(ac.make("TRADE", other, 0.5, "because"))
    system, user = ai_director.build_prompt(None, nation, bag.ranked(), 3)
    return f"{system}\n\n{context}\n{user}"


class SharedPrefixTests(unittest.TestCase):
    def setUp(self):
        self.data = nation_data()
        self.prompts = [prompt_for(n, self.data) for n in NATIONS]

    def test_most_of_the_prompt_is_identical_across_nations(self):
        shared = os.path.commonprefix(self.prompts)
        share = len(shared) / len(self.prompts[0])
        self.assertGreater(share, 0.5,
                           f"only {share:.0%} of the prompt is shared; a local model "
                           f"will re-read the world for every nation")

    def test_the_combat_model_is_shared_world_knowledge(self):
        """How war works is the same for everyone, so it belongs in the prefix.

        Put in the per-phase tail instead it would be re-read once per nation
        per phase, which is the cost the rest of this file exists to prevent.
        """
        shared = os.path.commonprefix(self.prompts)
        self.assertIn("--- HOW BATTLES WORK ---", shared)

    def test_the_world_picture_is_inside_the_shared_part(self):
        shared = os.path.commonprefix(self.prompts)
        self.assertIn("--- GLOBAL POLITICS ---", shared)
        for nation in NATIONS:
            self.assertIn(f"- {nation}:", shared,
                          "a nation's standing in the world is not shared prefix")

    def test_no_nation_is_named_before_the_shared_part_ends(self):
        """The failure this file exists for: one "You are X" at the top costs
        the entire saving, and nothing else would notice."""
        shared = os.path.commonprefix(self.prompts)
        for nation in NATIONS:
            self.assertNotIn(f"You are the leader of {nation}", shared)

    def test_each_nation_is_still_told_who_it_is(self):
        for nation, prompt in zip(NATIONS, self.prompts):
            self.assertIn(f"You are the leader of {nation}.", prompt)

    def test_each_nation_still_gets_its_own_economy(self):
        for nation, prompt in zip(NATIONS, self.prompts):
            self.assertIn(f"{self.data[nation]['manpower']} Manpower", prompt)

    def test_each_nation_still_gets_its_own_opinions(self):
        tails = [p[len(os.path.commonprefix(self.prompts)):] for p in self.prompts]
        self.assertEqual(len(set(tails)), len(NATIONS), "the tails are not distinct")
        for nation, tail in zip(NATIONS, tails):
            self.assertIn("How you regard the others", tail)

    def test_the_politics_block_does_not_depend_on_who_is_asking(self):
        blocks = []
        for prompt in self.prompts:
            start = prompt.index("--- GLOBAL POLITICS ---")
            blocks.append(prompt[start:prompt.index("--- YOU ---")])
        self.assertEqual(len(set(blocks)), 1, "the politics block varies by asker")

    def test_the_order_is_stable_between_calls(self):
        """Sets iterate in whatever order they please; an unstable listing would
        break the shared prefix at random and be maddening to diagnose."""
        again = [prompt_for(n, self.data) for n in NATIONS]
        self.assertEqual(again, self.prompts)

    def test_the_politics_block_is_sorted_rather_than_merely_consistent(self):
        """Two calls in one process agree whatever a set does, so "same twice"
        proves nothing. The listing has to be sorted to be the same across a
        save and reload, or a different build of Python."""
        prompt = self.prompts[0]
        block = prompt[prompt.index("--- GLOBAL POLITICS ---"):prompt.index("--- YOU ---")]
        listed = [line[2:line.index(":")] for line in block.splitlines()
                  if line.startswith("- ")]
        self.assertEqual(listed, sorted(listed), f"politics listed as {listed}")


class StandingTests(unittest.TestCase):
    """A country is told its own alliances outright, in its own tail."""

    def setUp(self):
        self.data = nation_data()
        self.context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha")
        self.tail = self.context[self.context.index(ai_prompts.SHARED_CONTEXT_END):]

    def test_its_faction_members_are_named_as_allies(self):
        """Austria-Hungary offered its own faction leader a defense agreement."""
        self.assertIn("Your faction: 'Bloc'. Its other members are already your allies: Gamma.",
                      self.tail)

    def test_a_faction_is_said_to_be_a_defense_pact(self):
        """Italy, in the Axis, proposed a mutual defense treaty to the German Reich."""
        self.assertIn("Members are bound to defend each other, so no treaty between you "
                      "is needed.", self.tail)

    def test_its_wars_are_named(self):
        self.assertIn("You are at war with: Beta.", self.tail)

    def declared(self, sender, date, duration):
        self.data["Alpha"]["inbox"] = [{"sender": sender, "action": "WAR_DECLARATION",
                                        "date": date, "content": "War."}]
        self.data["Alpha"]["war_durations"] = {"Beta": duration}
        return ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha",
                                               current_date="15 October, 1939 AD")

    def test_it_is_told_who_began_each_war(self):
        """Lithuania, declared on by the Soviet Union, blamed Poland."""
        context = self.declared("Beta", "30 September, 1939 AD", 1)
        self.assertIn("You are at war with: Beta (it declared war on you on "
                      "30 September, 1939 AD).", context)
        context = self.declared("To: Beta", "30 September, 1939 AD", 1)
        self.assertIn("You are at war with: Beta (you declared war on it on "
                      "30 September, 1939 AD).", context)

    def test_a_declaration_from_an_earlier_war_is_not_used(self):
        """A war that began a turn ago is not the one declared a year before."""
        context = self.declared("Beta", "30 September, 1938 AD", 1)
        self.assertIn("You are at war with: Beta.", context)

    def test_without_a_date_or_a_declaration_the_line_is_plain(self):
        self.data["Alpha"]["inbox"] = [{"sender": "Beta", "action": "WAR_DECLARATION",
                                        "date": "30 September, 1939 AD"}]
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha")
        self.assertIn("You are at war with: Beta.", context)
        self.assertIsNone(ai_evaluation.war_origin(self.data, "Alpha", "Gamma",
                                                   "15 October, 1939 AD"))

    def test_a_reply_names_its_target_with_their_relationship(self):
        for nation in NATIONS:
            self.data[nation]["at_war_with"] = []
        self.data["Alpha"]["at_war_with"] = ["Beta"]
        self.data["Beta"]["at_war_with"] = ["Alpha"]
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha", "Beta")
        self.assertIn("You are currently communicating with Beta (at war with you).", context)
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha", "Gamma")
        self.assertIn("You are currently communicating with Gamma (in your faction).", context)

    def test_a_reply_names_its_targets_own_wars(self):
        """Italy told France to focus on "your war with Albania", which was Italy's."""
        self.data["Alpha"]["at_war_with"] = ["Beta"]
        self.data["Beta"]["at_war_with"] = ["Alpha", "Delta"]
        self.data["Gamma"]["at_war_with"] = ["Delta"]
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha", "Gamma")
        self.assertIn("communicating with Gamma (in your faction; at war with Delta).", context)
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha", "Beta")
        self.assertIn("communicating with Beta (at war with you; also at war with Delta).",
                      context)

    def test_every_model_prompt_states_the_conduct_rule(self):
        """No claimed troop sightings, and enemies written to as enemies."""
        system, _user = ai_director.build_prompt(None, "Alpha", [], 1)
        self.assertIn(ai_prompts.CONDUCT_RULE, system)
        self.assertIn(ai_prompts.CONDUCT_RULE, ai_prompts.action_rules_and_schema("proposal", "x"))

    def test_a_country_outside_any_faction_is_told_so(self):
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Beta")
        self.assertIn("You are in no faction.", context)

    def test_its_neighbors_come_from_the_turns_world(self):
        """Without geography, Belgium named Austria-Hungary as its neighbor."""
        from types import SimpleNamespace
        world = SimpleNamespace(neighbors={"Alpha": {"Beta", "Ocean"}},
                                sea_targets={"Alpha": {"Beta": {1}, "Gamma": {2}}})
        context = ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha", world=world)
        tail = context[context.index(ai_prompts.SHARED_CONTEXT_END):]
        self.assertIn("Your neighbors: Beta.", tail)
        self.assertIn("Across nearby water: Gamma.", tail)

    def test_a_country_with_no_land_border_is_told_so(self):
        from types import SimpleNamespace
        world = SimpleNamespace(neighbors={}, sea_targets={})
        self.assertIn("You border no country by land.",
                      ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha", world=world))

    def test_no_geography_is_claimed_without_a_world(self):
        self.assertNotIn("neighbors", self.tail)

    def test_masters_and_puppets_are_named(self):
        self.data["Beta"]["master"] = "Alpha"
        self.data["Alpha"]["puppets"] = ["Beta"]
        self.assertIn("Your puppet states: Beta.",
                      ai_evaluation.get_world_context(self.data, set(NATIONS), "Alpha"))
        self.assertIn("You are a puppet state of Alpha.",
                      ai_evaluation.get_world_context(self.data, set(NATIONS), "Beta"))


class RelationTrimTests(unittest.TestCase):
    def test_neutral_opinions_are_left_out(self):
        """Driven by what get_relation_score actually returns, not by what the
        fixture asked for: the score is computed from wars, factions and
        modifiers, so writing 0 into `relations` does not necessarily produce
        one, and a fixture that never hits zero would test nothing."""
        from data import queries

        data = nation_data()
        scores = {other: queries.get_relation_score("Alpha", other, data)
                  for other in NATIONS if other != "Alpha"}
        neutral = [n for n, s in scores.items() if s == 0]
        notable = [n for n, s in scores.items() if s != 0]
        self.assertTrue(neutral, f"fixture produced no neutral relations: {scores}")

        context = ai_evaluation.get_world_context(data, set(NATIONS), "Alpha")
        listed = context[context.index("How you regard"):]
        for n in neutral:
            self.assertNotIn(f"- {n}: 0", listed, f"{n} is neutral and should be omitted")
        for n in notable:
            self.assertIn(f"- {n}: {scores[n]}", listed)

    def test_the_model_is_told_what_an_omission_means(self):
        """Trimming the neutral entries only works if the absence is defined."""
        data = nation_data()
        context = ai_evaluation.get_world_context(data, set(NATIONS), "Alpha")
        header = context[context.index("How you regard"):]
        self.assertIn("neutral", header.split("\n- ")[0])

    def test_a_nation_with_no_opinions_at_all_still_builds(self):
        data = nation_data()
        data["Alpha"]["relations"] = {}
        context = ai_evaluation.get_world_context(data, set(NATIONS), "Alpha")
        self.assertIn("You are the leader of Alpha", context)


class AcrossPhasesTests(unittest.TestCase):
    """The same saving, one level up: a turn is three phases, not one batch.

    Directing nations, writing letters and answering proposals each build their
    own system half, and Ollama used to put that half in front of the world --
    so the three phases shared their first eight characters and each one paid to
    read the whole world again. That is nine seconds of a fifteen-second share,
    three times a turn, and it is invisible from any single phase.
    """

    def combined(self, system, user):
        """What every provider actually puts on the wire."""
        from map_logic.ai import ai_handler

        return ai_handler._combined_prompt(system, user)

    def test_every_provider_sends_the_combined_prompt(self):
        """The order only helps if no provider puts its system half first."""
        from map_logic.ai import ai_handler

        for provider in (ai_handler.call_ollama, ai_handler.call_openai_compatible,
                         ai_handler.call_claude, ai_handler.call_gemini):
            self.assertIn("_combined_prompt(system_prompt, user_prompt)",
                          inspect.getsource(provider), provider.__name__)

    def phase_prompts(self):
        from map_logic.ai import ai_prompts

        data = nation_data()
        prompts = []

        for nation in NATIONS[:2]:
            context = ai_evaluation.get_world_context(data, set(NATIONS), nation)
            bag = ac.Collector(nation, {})
            bag.add(ac.make("TRADE", NATIONS[-1], 0.5, "because"))
            system, user = ai_director.build_prompt(None, nation, bag.ranked(), 3)
            prompts.append(self.combined(system, f"{context}\n{user}"))

        context = ai_evaluation.get_world_context(data, set(NATIONS), "Alpha", "Beta")
        prompts.append(self.combined(
            ai_prompts.get_bilateral_system_prompt(True, False, "friendly", 1.0),
            f"{context}\nThey offer a trade. Provide your response."))

        context = ai_evaluation.get_world_context(data, set(NATIONS), "Gamma", "Delta")
        prompts.append(self.combined(
            ai_prompts.get_custom_message_system_prompt(),
            f"{context}\nMessage from Delta: 'hello'"))

        return prompts

    def test_a_turns_phases_share_the_world_they_are_all_looking_at(self):
        """Asserted as "the whole world head is inside the shared prefix"
        rather than as a percentage: four toy nations make the world small
        next to the per-nation tail, so a ratio here would measure the fixture.
        On the 1941 map the same structure comes out at 84% shared against 0%
        with the halves the other way round.
        """
        prompts = self.phase_prompts()
        shared = os.path.commonprefix(prompts)
        head = prompts[0][:prompts[0].index("--- YOU ---")]
        self.assertTrue(shared.startswith(head),
                        "the world picture is not shared across the phases; each "
                        "one will pay to read it again")

    def test_the_politics_block_survives_the_phase_boundary(self):
        shared = os.path.commonprefix(self.phase_prompts())
        self.assertIn("--- GLOBAL POLITICS ---", shared)

    def test_no_phase_states_its_task_before_the_shared_part_ends(self):
        """The failure this class exists for. Any instruction in front of the
        world costs the entire saving, and each phase's own tests would still
        pass."""
        shared = os.path.commonprefix(self.phase_prompts())
        for giveaway in ("Reply ONLY with", "Your staff has prepared", "JSON"):
            self.assertNotIn(giveaway, shared)

    def test_each_phase_still_gets_its_own_instructions(self):
        prompts = self.phase_prompts()
        self.assertIn("Your staff has prepared", prompts[0])
        self.assertNotIn("Your staff has prepared", prompts[-1])


class VoiceStillStatedTests(unittest.TestCase):
    def test_the_director_prompt_still_states_the_voice(self):
        """Moving text between the two halves must not lose the rule that stops
        a nation talking about itself in the third person."""
        system, _user = ai_director.build_prompt(None, "Alpha", [], 3)
        self.assertIn(ai_prompts.VOICE_RULE, system)

    def test_a_personality_note_still_reaches_the_model(self):
        _system, user = ai_director.build_prompt(None, "Alpha", [], 3, "Your temperament: bold.\n")
        self.assertIn("Your temperament: bold.", user)


class CustomBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.data = nation_data()
        self.guidance = "Speak as a cheerful club president. Reply in zeros and ones."
        ai_personality.set_llm_behavior(self.data, "Alpha", self.guidance)

    def test_only_the_authored_country_gets_custom_voice_and_guidance(self):
        world = SimpleNamespace(nation_data=self.data, scenario_settings={})
        for country in ("Alpha", "Beta"):
            with self.subTest(country=country):
                director, _ = ai_director.build_prompt(None, country, [], 1, nation_data=self.data)
                letters, context = ai_letters.build_prompt(world, country, [], NATIONS, NATIONS, "Today")
                if country == "Alpha":
                    self.assertIn(self.guidance, context)
                    for system in (director, letters):
                        self.assertIn(ai_prompts.voice_rule(True), system)
                        self.assertNotIn("first person plural", system)
                else:
                    self.assertNotIn(self.guidance, context)
                    for system in (director, letters):
                        self.assertIn("first person plural", system)
        self.assertNotIn(self.guidance, ai_evaluation.get_world_context(self.data, NATIONS, "Beta", "Alpha"))

    def test_custom_voice_passes_style_check_and_preserves_game_fact_checks(self):
        text = "Alpha is delighted to hear from you."
        self.assertTrue(ai_prompts.unusable_message(text, "Alpha", nation_data()))
        self.assertFalse(ai_prompts.unusable_message(text, "Alpha", self.data))
        self.assertTrue(ai_prompts.unusable_message("Let's make peace with Delta.", "Alpha", self.data, recipient="Delta"))

    def test_custom_guidance_reaches_every_reply_and_cannot_change_a_fixed_verdict(self):
        rejection = ai_evaluation.Verdict(False, 1.0, "Terms are unavailable.")
        with (patch.object(ai_handler, "_aborted", return_value=False),
              patch.object(ai_evaluation.ai_settings, "get_ai_mode", return_value="OLLAMA"),
              patch.object(ai_evaluation.ai_settings, "get_ai_immersion_level", return_value="ABSOLUTE"),
              patch.object(ai_evaluation, "evaluate_verdict", return_value=rejection),
              patch.object(ai_handler, "_run_provider", return_value={"message": "0101", "accepted": True}) as provider):
            for action in ("TRADE", "WAR_DECLARATION"):
                with self.subTest(action=action):
                    reply = ai_evaluation.evaluate_diplomatic_proposal(
                        self.data, {}, NATIONS, "Alpha", "Beta", action)
                    self.assertFalse(reply["accepted"])
                    self.assertEqual(reply["message"], "0101")
            reply = ai_evaluation.process_custom_message(self.data, NATIONS, "Alpha", "Beta", "Hello.")
            self.assertEqual(reply["message"], "0101")
            self.assertEqual(ai_evaluation.generate_proactive_text(
                self.data, NATIONS, "Alpha", "Beta", "a trade offer"), "0101")

        self.assertEqual(provider.call_count, 4)
        for call in provider.call_args_list:
            _, system, user, *_ = call.args
            self.assertIn(self.guidance, user)
            self.assertIn(ai_prompts.voice_rule(True), system)
            self.assertIn("message", call.kwargs["schema"]["properties"])

    def test_guidance_does_not_consult_the_model_when_it_is_off(self):
        with (patch.object(ai_handler, "_aborted", return_value=False),
              patch.object(ai_evaluation.ai_settings, "get_ai_mode", return_value="OFF"),
              patch.object(ai_handler, "_run_provider") as provider):
            reply = ai_evaluation.process_custom_message(self.data, NATIONS, "Alpha", "Beta", "Hello.")
        provider.assert_not_called()
        self.assertFalse(reply["llm"])


if __name__ == "__main__":
    unittest.main()

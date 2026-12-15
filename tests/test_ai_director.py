"""Covers the model actually deciding things, and the limits on what it can decide.

The safety property this file exists for: a reply can only ever produce an action
that was already on the menu, and the menu is built by the ordinary rules. A
hallucinated index, a country that does not exist, a war the rules forbid --
none of them survive. Everything else degrades to what the heuristic layer would
have done on its own, which is also what happens with no model at all.

Nothing here touches the network. The guard in setUp makes that a hard failure.
"""

import asyncio
import threading
import unittest


from map_logic.ai import ai_tuning
from map_logic.ai import (ai_candidates as ac, ai_diplomacy, ai_director,
                          ai_evaluation, ai_handler, ai_settings, ai_world)
from tests.stub_map_screen import StubMapScreen


def candidates(*specs):
    bag = ac.Collector("A", {})
    for action, target, score in specs:
        bag.add(ac.make(action, target, score, "because"))
    return bag.ranked()


class NoNetworkTestCase(unittest.TestCase):
    def setUp(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("test attempted a real network call")

        for name in ("_session",):
            original = getattr(ai_handler, name)
            setattr(ai_handler, name, forbidden)
            self.addCleanup(lambda n=name, o=original: setattr(ai_handler, n, o))

    def patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(lambda: setattr(module, name, original))

    def set_mode(self, mode, immersion="LITE"):
        """Both modules, deliberately.

        ai_handler re-exports the settings getters by value -- `from ai_settings
        import get_ai_mode` -- so the two names are separate bindings, and
        patching one leaves the other answering from the developer's real
        settings file. ai_diplomacy asks ai_handler; these tests used to patch
        only ai_settings, so whether they tested anything depended on what the
        machine running them had last saved in Settings.
        """
        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda m=mode: m)
            self.patch(module, "get_ai_immersion_level", lambda i=immersion: i)


class ValidationTests(NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self.cands = candidates(("WAR_DECLARATION", "B", 0.9),
                                ("TRADE", "C", 0.5),
                                ("CEASEFIRE", "D", 0.3))

    def choose(self, reply, limit=2):
        return ai_director.validate(reply, self.cands, limit)

    def test_a_valid_pick_is_honoured(self):
        chosen = self.choose({"picks": [1]})
        self.assertEqual([cand.target for cand in chosen], ["C"])

    def test_an_index_that_does_not_exist_is_dropped(self):
        """The model cannot conjure an action by naming a number."""
        chosen = self.choose({"picks": [99]})
        self.assertEqual([cand.target for cand in chosen],
                         [cand.target for cand in ai_director.top_scored(self.cands, 2)])

    def test_a_mix_of_real_and_invented_keeps_only_the_real(self):
        self.assertEqual([cand.target for cand in self.choose({"picks": [99, 2]})], ["D"])

    def test_duplicates_are_taken_once(self):
        self.assertEqual(len(self.choose({"picks": [0, 0, 0]})), 1)

    def test_the_limit_is_enforced(self):
        self.assertEqual(len(self.choose({"picks": [0, 1, 2]}, limit=2)), 2)

    def test_an_empty_reply_falls_back_to_the_staff(self):
        for reply in ({}, {"picks": []}, {"picks": "nonsense"}, None, "not json", 7):
            with self.subTest(reply=reply):
                chosen = self.choose(reply)
                self.assertEqual([cand.target for cand in chosen], ["B", "C"])

    def test_declining_to_act_is_a_real_answer(self):
        """Otherwise the fallback overrides it and a leader can never sit still."""
        self.assertEqual(self.choose({"picks": [ai_tuning.AI_DIRECTOR_NONE_CID]}), [])

    def test_a_json_string_reply_is_parsed(self):
        chosen, messages = ai_director.parse('{"picks": [1], "messages": {"1": "hello"}}',
                                             self.cands, 2)
        self.assertEqual([cand.target for cand in chosen], ["C"])
        self.assertEqual(messages, {"1": "hello"})

    def test_messages_survive_only_when_they_are_strings(self):
        _chosen, messages = ai_director.parse(
            {"picks": [0], "messages": {"0": "text", "1": 42, "2": "  "}}, self.cands, 2)
        self.assertEqual(messages, {"0": "text"})

    def test_placeholder_and_menu_text_is_dropped(self):
        """The proposal then carries its canned line instead."""
        _chosen, messages = ai_director.parse({"picks": [1], "messages": {
            "0": "We offer our surplus of [insert resource] for yours.",
            "1": "We offer this trade, with a staff rating of 0.40.",
            "2": "We offer you 500 materials for 600 fuel."}}, self.cands, 2)
        self.assertEqual(messages, {"2": "We offer you 500 materials for 600 fuel."})

    def test_a_message_that_quotes_its_menu_is_dropped(self):
        """Italy sent its option line word for word, own-initiative note and all."""
        bag = ac.Collector("A", {})
        bag.add(ac.make("TRADE", "C", 0.4, "our spare resources for what we lack"))
        bag.add_initiative(ac.make("REQ_MILITARY_ACCESS", "B", 0.0, "passage through their territory"))
        cands = bag.ranked()
        _chosen, messages = ai_director.parse({"picks": [cands[0].cid], "messages": {
            "0": "We request access -- your own initiative, not a staff proposal.",
            "1": "We request access, passage through their territory.",
            "2": "We offer our spare resources for what we lack.",
            "3": "We offer you coal for your oil."}}, cands, 2)
        self.assertEqual(messages, {"3": "We offer you coal for your oil."})

    def test_a_short_reason_is_not_counted_as_copied(self):
        _chosen, messages = ai_director.parse(
            {"picks": [1], "messages": {"1": "We propose this because it helps us both."}},
            self.cands, 2)
        self.assertEqual(messages, {"1": "We propose this because it helps us both."})

    def test_an_option_states_its_terms_from_the_proposers_side(self):
        """Without the terms, the model wrote "[insert resource]" into a trade offer."""
        bag = ac.Collector("A", {})
        bag.add(ac.make("TRADE", "B", 0.4, "because",
                        parameters={"give_materials": 500, "take_fuel": 600}))
        _system, user = ai_director.build_prompt(None, "A", bag.ranked(), 2)
        line = next(line for line in user.splitlines() if "with B" in line)
        self.assertIn("your offer: You receive: 600 Fuel", line)
        self.assertIn("You give: 500 Materials", line)

    def test_the_messages_are_written_to_their_recipients(self):
        system, _user = ai_director.build_prompt(None, "A", self.cands, 2)
        self.assertIn("as 'you'", system)
        self.assertIn("never quote them", system)
        self.assertIn("your own move", system)

    def test_doing_nothing_is_presented_as_normal(self):
        """A small model rarely picks "do nothing" when a free option is on the menu."""
        system, _user = ai_director.build_prompt(None, "A", self.cands, 2)
        self.assertIn("Doing nothing is a normal choice", system)

    def test_a_war_declaration_is_not_a_proposal(self):
        """The prompt said every option was a proposal, and the Soviet Union
        declared war on Latvia with "we propose a peaceful transfer"."""
        system, _user = ai_director.build_prompt(None, "A", self.cands, 2)
        self.assertNotIn("a proposal you make first", system)
        self.assertIn("A declaration of war declares the war", system)

    def test_a_war_declaration_that_makes_an_offer_is_dropped(self):
        bag = ac.Collector("A", {})
        bag.add(ac.make("WAR_DECLARATION", "B", 0.9, "our claims", context_target="B"))
        bag.add(ac.make("TRADE", "C", 0.4, "goods"))
        cands = bag.ranked()
        war = next(cand.cid for cand in cands if cand.action == "WAR_DECLARATION")
        trade = next(cand.cid for cand in cands if cand.action == "TRADE")
        _chosen, messages = ai_director.parse({"picks": [war, trade], "messages": {
            war: "We propose a peaceful transfer of the disputed territory.",
            trade: "We offer you coal for your oil."}}, cands, 2)
        self.assertEqual(messages, {trade: "We offer you coal for your oil."})
        _chosen, messages = ai_director.parse({"picks": [war], "messages": {
            war: "You have held our land long enough. The army marches."}}, cands, 2)
        self.assertEqual(messages, {war: "You have held our land long enough. The army marches."})

    def test_a_war_declaration_that_sounds_friendly_is_dropped(self):
        """The Reich declared war on the Soviet Union with its notebook's plans
        for Slovakia."""
        bag = ac.Collector("A", {})
        bag.add(ac.make("WAR_DECLARATION", "B", 0.9, "our claims", context_target="B"))
        cands = bag.ranked()
        for text in ("We believe a joint venture would be mutually beneficial.",
                     "We are open to discussing the details and exploring opportunities "
                     "for cooperation.",
                     "We seek to strengthen our ties."):
            with self.subTest(text=text):
                _chosen, messages = ai_director.parse(
                    {"picks": ["0"], "messages": {"0": text}}, cands, 1)
                self.assertEqual(messages, {})

    def test_only_a_war_declaration_is_held_to_that(self):
        cands = candidates(("TRADE", "B", 0.4))
        text = "We believe this exchange would be mutually beneficial."
        _chosen, messages = ai_director.parse({"picks": ["0"], "messages": {"0": text}},
                                              cands, 1)
        self.assertEqual(messages, {"0": text})

    def test_each_option_says_what_it_does(self):
        """"call to arms Italy" alone, and the Reich called it a joint training exercise."""
        bag = ac.Collector("A", {})
        bag.add(ac.make("CALL_TO_ARMS", "B", 0.5, "sworn to us", context_target="D"))
        bag.add(ac.make("WAR_DECLARATION", "C", 0.9, "our claims", context_target="C"))
        bag.add_initiative(ac.make("JOIN_WARS", "E", 0.0, "help", context_target="F"))
        bag.add_initiative(ac.make("REQ_MILITARY_ACCESS", "G", 0.0, "near", context_target="H"))
        _system, user = ai_director.build_prompt(None, "A", bag.ranked(), 2)
        self.assertIn("call to arms B (a request to join your war against D)", user)
        self.assertIn("declare war on C (this message announces the war; "
                      "it is not an offer and cannot be refused)", user)
        self.assertIn("offer to join the wars of E (an offer to declare war on F too)", user)
        self.assertIn("request military access through G (a request for passage "
                      "for your troops to reach H)", user)

    def test_what_an_option_does_has_no_pronoun_for_its_recipient(self):
        """The model copied "cross their territory" into a message to France."""
        for action, text in ai_tuning.AI_ACTION_EFFECTS.items():
            for pronoun in ("them", "their", "they"):
                self.assertNotRegex(text, rf"\b{pronoun}\b", action)

    def test_a_message_that_quotes_what_an_option_does_is_dropped(self):
        bag = ac.Collector("A", {})
        bag.add(ac.make("CALL_TO_ARMS", "B", 0.5, "sworn", context_target="D"))
        cands = bag.ranked()
        _chosen, messages = ai_director.parse({"picks": ["0"], "messages": {
            "0": "This is a request to join your war against D."}}, cands, 1)
        self.assertEqual(messages, {})

    def test_a_message_that_names_its_recipient_is_dropped(self):
        """The Soviet Union asked the German Reich for access "to counter the
        German Reich's aggressive expansion"."""
        bag = ac.Collector("Soviet Union", {})
        bag.add(ac.make("REQ_MILITARY_ACCESS", "German Reich", 0.5, "same enemy",
                        context_target="Poland"))
        bag.add(ac.make("TRADE", "Italy", 0.4, "goods"))
        cands = bag.ranked()
        access = next(cand.cid for cand in cands if cand.target == "German Reich")
        trade = next(cand.cid for cand in cands if cand.target == "Italy")
        _chosen, messages = ai_director.parse({"picks": [access, trade], "messages": {
            access: "We request passage to reach Poland and counter the German Reich's expansion.",
            trade: "We offer you coal for your oil."}}, cands, 2)
        self.assertEqual(messages, {trade: "We offer you coal for your oil."})

    def test_a_message_that_answers_a_proposal_nobody_made_is_dropped(self):
        """Switzerland wrote "We are interested in your proposal" to open its own trade."""
        _chosen, messages = ai_director.parse({"picks": [1], "messages": {
            "0": "We are interested in your proposal, as outlined in your terms.",
            "1": "We would welcome your offer of coal.",
            "2": "We propose an exchange of coal for oil."}}, self.cands, 2)
        self.assertEqual(messages, {"2": "We propose an exchange of coal for oil."})

    def test_nothing_to_choose_between_is_not_worth_asking(self):
        """On a large map this is most nations most turns, and skipping them is
        the cheapest lever there is on what ABSOLUTE mode costs."""
        self.assertFalse(ai_director.should_consult(candidates(("TRADE", "B", 0.5))))
        self.assertFalse(ai_director.should_consult([]))
        self.assertTrue(ai_director.should_consult(self.cands))

    def test_the_prompt_lists_every_option_and_a_way_out(self):
        _system, user = ai_director.build_prompt(None, "A", self.cands, 2)
        for cand in self.cands:
            self.assertIn(f"[{cand.cid}]", user)
        self.assertIn(ai_tuning.AI_DIRECTOR_NONE_CID, user)

    def test_the_schema_allows_only_the_menu(self):
        """Ollama enforces this schema, so a pick outside the menu cannot be written."""
        _system, user = ai_director.build_prompt(None, "A", self.cands, 2)
        schema = ai_director.reply_schema(self.cands, 2)
        picks = schema["properties"]["picks"]
        self.assertEqual(picks["items"]["enum"],
                         [cand.cid for cand in self.cands] + [ai_tuning.AI_DIRECTOR_NONE_CID])
        for cid in picks["items"]["enum"]:
            self.assertIn(f"[{cid}]", user)
        self.assertEqual(picks["maxItems"], 2)
        self.assertEqual(set(schema["properties"]["messages"]["properties"]),
                         {cand.cid for cand in self.cands})
        every_pick = {"picks": [cand.cid for cand in self.cands][:2]}
        self.assertEqual(self.choose(every_pick), self.cands[:2])


class EndToEndTests(NoNetworkTestCase):
    """The director driving a real proactive pass, with a stubbed provider."""

    def make_game(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        game.set_war("A", "B")
        game.set_war("A", "C")
        for nation, country in game.world.nation_data.items():
            country["war_durations"] = {enemy: ai_tuning.MIN_TURNS_FOR_CEASEFIRE
                                        for enemy in country.get("at_war_with", ())}
            if nation in ("B", "C"):
                game.home_of(nation)["units"] = [{"owner": nation, "health": 100, "attack": 200}]
        return game

    def run_pass(self, game):
        ai_diplomacy.process_basic_proactive_ai(game)
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(game, ai_diplomacy.start_proactive_llm_tasks(game)))

    def queued(self, game, nation):
        return {t: i.get("action") for t, i in
                (game.world.nation_data[nation].get("pending_diplomacy") or {}).items()}

    def test_with_no_model_the_staff_choice_stands(self):
        self.set_mode("OFF")
        game = self.make_game()
        self.run_pass(game)
        self.assertTrue(self.queued(game, "A"), "nothing was queued at all")

    def test_force_skip_produces_exactly_what_no_model_would(self):
        """The invariant that makes Force Skip safe: abandoning the batch must
        leave the same turn a model-free game would have had."""
        self.set_mode("OFF")
        baseline = self.make_game()
        self.run_pass(baseline)

        self.set_mode("CLAUDE", "ABSOLUTE")
        skipped = self.make_game()
        skipped.session.force_skip_llm = True
        self.run_pass(skipped)

        for nation in ("A", "B", "C"):
            self.assertEqual(self.queued(skipped, nation), self.queued(baseline, nation), nation)

    def test_a_reply_can_change_which_action_is_taken(self):
        self.set_mode("CLAUDE", "ABSOLUTE")

        seen = {}

        def fake(mode, system, user, turn_id, canned, accepted=None, raw=False, schema=None):
            seen["asked"] = True
            return {"picks": ["1"], "messages": {"1": "We have our reasons."}}

        self.patch(ai_handler, "_run_provider", fake)
        game = self.make_game()
        game.session.force_skip_llm = False
        self.run_pass(game)
        self.assertTrue(seen.get("asked"), "the director never consulted the model")

    def test_the_model_is_told_the_date(self):
        """The world context used to say "Current Date: Unknown" on every call."""
        self.set_mode("CLAUDE", "ABSOLUTE")
        prompts = []

        def fake(mode, system, user, turn_id, canned, accepted=None, raw=False, schema=None):
            prompts.append(user)
            return {"picks": [ai_tuning.AI_DIRECTOR_NONE_CID]}

        self.patch(ai_handler, "_run_provider", fake)
        game = self.make_game()
        game.session.force_skip_llm = False
        self.run_pass(game)
        self.assertTrue(prompts, "the director never consulted the model")
        for prompt in prompts:
            self.assertIn(f"Current Date: {game.world.time_manager.get_date_string()}\n", prompt)
            # The turn's world reaches the prompt, so its geography is stated.
            self.assertTrue("Your neighbors:" in prompt or "You border no country by land." in prompt)

    def test_the_director_sends_its_menu_as_the_schema(self):
        self.set_mode("OLLAMA", "ABSOLUTE")
        asked = []

        def fake(mode, system, user, turn_id, canned, accepted=None, raw=False, schema=None):
            asked.append((user, schema))
            return {"picks": [ai_tuning.AI_DIRECTOR_NONE_CID]}

        self.patch(ai_handler, "_run_provider", fake)
        game = self.make_game()
        game.session.force_skip_llm = False
        self.run_pass(game)
        self.assertTrue(asked, "the director never consulted the model")
        for user, schema in asked:
            enum = schema["properties"]["picks"]["items"]["enum"]
            self.assertEqual(enum[-1], ai_tuning.AI_DIRECTOR_NONE_CID)
            for cid in enum:
                self.assertIn(f"[{cid}]", user)

    def test_the_prompts_are_built_before_the_requests_go_out(self):
        """prepare_turn runs research, economy and movement while the director's
        requests are out. A worker that read nation_data then could see it
        change mid-read, so every prompt is built on the turn's own thread."""
        self.set_mode("CLAUDE", "ABSOLUTE")
        self.patch(ai_handler, "_run_provider",
                   lambda *a, **k: {"picks": [ai_tuning.AI_DIRECTOR_NONE_CID]})
        threads = []
        build = ai_evaluation.get_world_context

        def watched(*args, **kwargs):
            threads.append(threading.current_thread())
            return build(*args, **kwargs)

        self.patch(ai_evaluation, "get_world_context", watched)
        game = self.make_game()
        game.session.force_skip_llm = False
        ai_diplomacy.process_basic_proactive_ai(game)
        batch = ai_diplomacy.start_proactive_llm_tasks(game)
        self.assertIsNotNone(batch, "the director had nobody to consult")
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(game, batch))
        self.assertTrue(threads, "no director prompt was built")
        self.assertEqual(set(threads), {threading.current_thread()})

    def test_a_provider_error_leaves_the_staff_choice_intact(self):
        self.set_mode("OFF")
        baseline = self.make_game()
        self.run_pass(baseline)

        self.set_mode("CLAUDE", "ABSOLUTE")
        self.patch(ai_handler, "_run_provider",
                   lambda *a, **k: ai_handler._provider_error("API ERROR: boom"))
        broken = self.make_game()
        broken.session.force_skip_llm = False
        self.run_pass(broken)

        for nation in ("A", "B", "C"):
            self.assertEqual(self.queued(broken, nation), self.queued(baseline, nation), nation)


class TierTests(NoNetworkTestCase):
    def world_for(self, nations, human_players=()):
        game = StubMapScreen(list(nations), human_players=list(human_players))
        return ai_world.build(game), game

    def test_a_per_country_setting_beats_the_global_one(self):
        world, game = self.world_for(["A", "B"])
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "LITE")
        game.world.nation_data["A"]["llm_tier"] = ai_tuning.AI_TIER_ALWAYS
        game.world.nation_data["B"]["llm_tier"] = ai_tuning.AI_TIER_NEVER
        self.assertTrue(ai_evaluation.llm_enabled_for("A", world))
        self.assertFalse(ai_evaluation.llm_enabled_for("B", world))

    def test_never_wins_even_in_absolute(self):
        world, game = self.world_for(["A", "B"])
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "ABSOLUTE")
        game.world.nation_data["A"]["llm_tier"] = ai_tuning.AI_TIER_NEVER
        self.assertFalse(ai_evaluation.llm_enabled_for("A", world))

    def test_absolute_covers_everyone(self):
        world, _game = self.world_for(["A", "B"])
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "ABSOLUTE")
        self.assertTrue(ai_evaluation.llm_enabled_for("A", world))

    def test_auto_under_lite_defers_to_the_old_rules(self):
        world, _game = self.world_for(["A", "B"])
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "LITE")
        self.assertIsNone(ai_evaluation.llm_enabled_for("A", world))

    def test_major_covers_the_strongest_and_no_more(self):
        world, _game = self.world_for([f"N{i}" for i in range(30)])
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "MAJOR")
        covered = [n for n in world.provs_by_owner if ai_evaluation.llm_enabled_for(n, world)]
        self.assertLessEqual(len(covered), ai_tuning.AI_MAJOR_POWER_MAX)
        self.assertGreaterEqual(len(covered), 1)

    def test_major_always_includes_whoever_the_player_is_fighting(self):
        """A small neighbour at war with the player matters more here than a
        great power on the far side of the map they will never meet."""
        game = StubMapScreen([f"N{i}" for i in range(30)], human_players=["N0"])
        game.set_war("N0", "N29")
        world = ai_world.build(game)
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "MAJOR")
        self.assertTrue(ai_evaluation.llm_enabled_for("N29", world))

    def test_an_unknown_immersion_level_does_not_crash(self):
        """An older build reading a newer setting must degrade, not fail."""
        world, _game = self.world_for(["A", "B"])
        self.patch(ai_settings, "get_ai_immersion_level", lambda: "SOMETHING_NEW")
        self.assertIsNone(ai_evaluation.llm_enabled_for("A", world))


class RetaliationTests(unittest.TestCase):
    """The bypass that let a model start a war the rules forbade."""

    def test_a_war_demand_is_filed_rather_than_declared(self):
        from map_logic.diplomacy import diplomacy_processor

        game = StubMapScreen(["A", "B"], human_players=[])
        delayed = []
        diplomacy_processor._process_ai_retaliation(
            game, ["A", "B"], delayed, "A",
            {"action": "WAR_DECLARATION", "action_target": "B", "message": "they insult us"})

        self.assertEqual(delayed, [], "declared war on the spot, skipping every prerequisite")
        self.assertEqual(game.world.nation_data["A"]["ai_requests"][0]["target"], "B")

    def test_an_illegal_filed_war_never_becomes_one(self):
        """No border, no wargoal, and inside the opening waiting period."""
        from map_logic.ai import ai_diplomacy

        game = StubMapScreen(["A", "B"], human_players=[])
        game.world.nation_data["A"]["ai_requests"] = [
            {"action": "WAR_DECLARATION", "target": "B", "reason": "spite", "turn": 0}]

        ai_diplomacy.process_basic_proactive_ai(game)
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(game, ai_diplomacy.start_proactive_llm_tasks(game)))

        self.assertNotEqual(
            (game.world.nation_data["A"].get("pending_diplomacy") or {}).get("B", {}).get("action"),
            "WAR_DECLARATION")

    def test_a_filed_request_is_consumed_so_it_cannot_pile_up(self):
        from map_logic.ai import ai_diplomacy

        game = StubMapScreen(["A", "B"], human_players=[])
        game.world.nation_data["A"]["ai_requests"] = [
            {"action": "WAR_DECLARATION", "target": "B", "reason": "spite", "turn": 0}]

        ai_diplomacy.process_basic_proactive_ai(game)
        self.assertEqual(game.world.nation_data["A"]["ai_requests"], [])


if __name__ == "__main__":
    unittest.main()

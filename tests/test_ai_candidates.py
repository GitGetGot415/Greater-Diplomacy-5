"""Covers the candidate list the proactive pass now produces.

Two things matter here. First, that the arbiter picks the best action rather
than whichever section happened to run first -- the starvation this replaced.
Second, and more importantly for what comes next, that everything on the list is
legal: phase 4 hands this list to a language model to choose from, and the only
reason that is safe is that a candidate which should not exist never gets made.
"""

import asyncio
from data import queries
import unittest


import data.constants as c
from map_logic.ai import ai_tuning
from map_logic.ai import ai_candidates as ac, ai_diplomacy, ai_world
from map_logic.diplomacy import deal
from tests.stub_map_screen import StubMapScreen


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.pending = {}
        self.bag = ac.Collector("A", self.pending)

    def test_the_better_of_two_aimed_at_one_nation_wins(self):
        """pending_diplomacy holds one action per target. It used to be whichever
        section ran first; now it is whichever is worth more."""
        self.bag.add(ac.make("REQ_MILITARY_ACCESS", "B", 0.4, "passage"))
        self.bag.add(ac.make("WAR_DECLARATION", "B", 0.9, "they hold our cores"))
        chosen = self.bag.ranked()
        self.assertEqual(len(chosen), 1)
        self.assertEqual(chosen[0].action, "WAR_DECLARATION")

    def test_order_of_offering_does_not_matter(self):
        reverse = ac.Collector("A", {})
        reverse.add(ac.make("WAR_DECLARATION", "B", 0.9, "x"))
        reverse.add(ac.make("REQ_MILITARY_ACCESS", "B", 0.4, "y"))
        self.assertEqual(reverse.ranked()[0].action, "WAR_DECLARATION")

    def test_actions_at_different_nations_all_survive(self):
        self.bag.add(ac.make("TRADE", "B", 0.4, "x"))
        self.bag.add(ac.make("TRADE", "C", 0.4, "y"))
        self.assertEqual(len(self.bag.ranked()), 2)

    def test_a_proposal_already_travelling_is_not_overwritten(self):
        """Replacing it under the recipient would lose a message in transit."""
        self.pending["B"] = {"action": "PEACE_TREATY", "turns": 1}
        self.assertFalse(self.bag.add(ac.make("WAR_DECLARATION", "B", 1.0, "x")))
        self.assertEqual(self.bag.ranked(), [])

    def test_a_slot_queued_this_turn_can_still_be_improved(self):
        self.pending["B"] = {"action": "PEACE_TREATY", "turns": 0}
        self.assertTrue(self.bag.add(ac.make("WAR_DECLARATION", "B", 1.0, "x")))

    def test_ranking_is_best_first_and_limited(self):
        for i, score in enumerate([0.1, 0.9, 0.5, 0.7]):
            self.bag.add(ac.make("TRADE", f"N{i}", score, "x"))
        chosen = self.bag.ranked(limit=2)
        self.assertEqual([cand.score for cand in chosen], [0.9, 0.7])

    def test_indices_are_assigned_in_rank_order(self):
        self.bag.add(ac.make("TRADE", "B", 0.2, "x"))
        self.bag.add(ac.make("TRADE", "C", 0.8, "y"))
        chosen = self.bag.ranked()
        self.assertEqual([cand.cid for cand in chosen], ["0", "1"])
        self.assertEqual(chosen[0].target, "C")

    def test_ties_break_the_same_way_every_run(self):
        first, second = ac.Collector("A", {}), ac.Collector("A", {})
        for target in ("B", "C", "D"):
            first.add(ac.make("TRADE", target, 0.5, "x"))
        for target in ("D", "C", "B"):
            second.add(ac.make("TRADE", target, 0.5, "x"))
        self.assertEqual([cand.target for cand in first.ranked()],
                         [cand.target for cand in second.ranked()])

    def test_scores_are_clamped(self):
        self.assertEqual(ac.make("TRADE", "B", 5.0, "x").score, 1.0)
        self.assertEqual(ac.make("TRADE", "B", -3.0, "x").score, 0.0)

    def test_adding_nothing_is_harmless(self):
        self.assertFalse(self.bag.add(None))


class ResourceOfferTests(unittest.TestCase):
    """The offer builder. Its first version returned None for every pair on the
    map because it compared each side's *best* surplus, and nearly every country
    is longest on materials."""

    class FakeWorld:
        def __init__(self, econ, stock, relations=None, total_turns=0):
            self.economies = econ
            self.nation_data = stock
            self.total_turns = total_turns
            self._relations = relations or {}

        def relation(self, a, b):
            return self._relations.get((a, b), 0)

    def world(self, a_mat, a_fuel, b_mat, b_fuel, relations=None, total_turns=0,
              names=("A", "B")):
        first, second = names
        econ = {
            first: {"total_inc": {"materials": a_mat, "fuel": a_fuel, "manpower": 0},
                    "upkeep": {"materials": 0, "fuel": 0, "manpower": 0}},
            second: {"total_inc": {"materials": b_mat, "fuel": b_fuel, "manpower": 0},
                     "upkeep": {"materials": 0, "fuel": 0, "manpower": 0}},
        }
        stock = {first: {"materials": 0, "fuel": 0}, second: {"materials": 0, "fuel": 0}}
        return self.FakeWorld(econ, stock, relations, total_turns)

    @staticmethod
    def asked(offer, resource):
        return deal.resource_flows(offer, offer["sides"]["a"][0])[0][resource]

    @staticmethod
    def paid(offer, resource):
        return deal.resource_flows(offer, offer["sides"]["a"][0])[1][resource]

    def test_materials_for_fuel_when_that_is_the_shortage(self):
        offer = ac.resource_offer(self.world(10000, 10, 500, 4000), "A", "B")
        self.assertIsNotNone(offer)
        self.assertGreater(self.paid(offer, "materials"), 0)
        self.assertGreater(self.asked(offer, "fuel"), 0)

    def test_a_partner_whose_biggest_surplus_is_also_ours_can_still_trade(self):
        """The exact original bug. It picked each side's *best* surplus and bailed
        when they matched -- and nearly every country on the map is longest on
        materials, so the function returned None for every pair in the game.

        What matters is what *we* are short of, not what they have most of.
        """
        offer = ac.resource_offer(self.world(10000, 10, 8000, 2000), "A", "B")
        self.assertIsNotNone(offer, "both sides longest on materials, but B has fuel to spare")
        self.assertGreater(self.paid(offer, "materials"), 0)
        self.assertGreater(self.asked(offer, "fuel"), 0)

    def test_nothing_to_spare_means_no_offer(self):
        self.assertIsNone(ac.resource_offer(self.world(0, 0, 0, 0), "A", "B"))

    def test_a_partner_with_none_of_what_we_need_is_no_use(self):
        self.assertIsNone(ac.resource_offer(self.world(10000, 10, 10000, 0), "A", "B"))

    def test_a_tiny_surplus_is_not_worth_a_proposal(self):
        self.assertIsNone(ac.resource_offer(self.world(10, 1, 10, 500), "A", "B"))

    def test_the_two_sides_are_not_matched_one_for_one(self):
        """Materials and fuel are nothing like the same value; an even swap by
        volume would be an absurd offer."""
        offer = ac.resource_offer(self.world(20000, 10, 500, 2000), "A", "B")
        self.assertNotEqual(self.paid(offer, "materials"), self.asked(offer, "fuel"))

    def test_an_unknown_nation_is_handled(self):
        self.assertIsNone(ac.resource_offer(self.world(1, 1, 1, 1), "A", "Nowhere"))

    # --- the offers stop reading as one copy-pasted message ------------------
    # The ask used to be int(their_surplus * 0.5): computed entirely from the
    # *recipient's* economy, with a flat constant and no variation of any kind.
    # Every country on the map therefore asked the same player for the identical
    # number, and it only moved when the player's own income did.

    def test_two_nations_do_not_ask_the_same_player_for_the_same_amount(self):
        """The reported symptom, directly."""
        asks = set()
        for asker in ("Avaria", "Borland", "Carrow", "Dunmar", "Emberic"):
            offer = ac.resource_offer(
                self.world(10000, 10, 500, 4000, names=(asker, "Target")), asker, "Target")
            self.assertIsNotNone(offer, asker)
            asks.add(self.asked(offer, "fuel"))

        self.assertGreater(len(asks), 1, "every nation opened with the identical figure")

    def test_the_same_pair_asks_differently_as_the_war_goes_on(self):
        early = ac.resource_offer(self.world(10000, 10, 500, 4000, total_turns=1), "A", "B")
        later = ac.resource_offer(self.world(10000, 10, 500, 4000, total_turns=40), "A", "B")
        self.assertNotEqual(self.asked(early, "fuel"), self.asked(later, "fuel"))

    def test_the_same_pair_on_the_same_turn_is_reproducible(self):
        """Determinism matters more than variety: the same save re-run has to
        make the same offers, so this hashes rather than reaching for random."""
        first = ac.resource_offer(self.world(10000, 10, 500, 4000, total_turns=7), "A", "B")
        second = ac.resource_offer(self.world(10000, 10, 500, 4000, total_turns=7), "A", "B")
        self.assertEqual(first, second)

    def test_a_nation_that_likes_you_asks_for_less(self):
        warm = ac.resource_offer(
            self.world(10000, 10, 500, 4000, relations={("A", "B"): 180}), "A", "B")
        cold = ac.resource_offer(
            self.world(10000, 10, 500, 4000, relations={("A", "B"): 0}), "A", "B")
        self.assertLess(self.asked(warm, "fuel"), self.asked(cold, "fuel"))

    def test_an_offer_is_a_round_number(self):
        offer = ac.resource_offer(self.world(10000, 10, 500, 4000), "A", "B")
        self.assertEqual(self.asked(offer, "fuel") % 10, 0)
        self.assertEqual(self.paid(offer, "materials") % 10, 0)

    def test_it_never_asks_for_more_than_the_partner_can_spare(self):
        for turns in range(12):
            offer = ac.resource_offer(
                self.world(10000, 10, 500, 4000, total_turns=turns), "A", "B")
            if offer:
                self.assertLessEqual(self.asked(offer, "fuel"), 4000)


class LegalityTests(unittest.TestCase):
    """Nothing illegal may reach the list. Phase 4 lets a model pick from it."""

    def emitted(self, game):
        ai_diplomacy.process_basic_proactive_ai(game)
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(game, ai_diplomacy.start_proactive_llm_tasks(game)))
        out = []
        for name, data in game.world.nation_data.items():
            if not isinstance(data, dict):
                continue
            for target, info in (data.get("pending_diplomacy") or {}).items():
                if isinstance(info, dict) and info.get("action"):
                    out.append((name, target, info["action"]))
        return out

    def test_no_war_is_declared_on_a_faction_mate(self):
        game = StubMapScreen(["A", "B", "X"], human_players=[])
        game.set_faction("Pact", "A", "B")
        game.world.nation_data["A"]["claims"] = [2]
        for name, target, action in self.emitted(game):
            if action == "WAR_DECLARATION":
                self.assertFalse(
                    queries.get_country_faction(name, game.world.nation_data)
                    and queries.get_country_faction(name, game.world.nation_data) == queries.get_country_faction(target, game.world.nation_data),
                    f"{name} declared war on faction-mate {target}")

    def test_no_war_is_declared_under_a_truce(self):
        game = StubMapScreen(["A", "B"], human_players=[])
        game.world.nation_data["A"]["truces"] = {"B": 10}
        game.world.nation_data["A"]["claims"] = [2]
        self.assertNotIn(("A", "B", "WAR_DECLARATION"), self.emitted(game))

    def test_nothing_is_proposed_to_a_nation_that_is_gone(self):
        game = StubMapScreen(["A", "B"], human_players=[])
        game.world.map_data["2"]["owner"] = "A"      # B no longer owns anything
        for name, target, _action in self.emitted(game):
            self.assertNotEqual(target, "B", "proposed to a dead nation")

    def test_a_nation_never_proposes_to_itself(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        for name, target, _action in self.emitted(game):
            self.assertNotEqual(name, target)

    def test_at_most_the_cap_is_queued_per_nation(self):
        game = StubMapScreen([f"N{i}" for i in range(8)], human_players=[])
        for i in range(1, 8):
            game.set_war("N0", f"N{i}")
        ai_diplomacy.process_basic_proactive_ai(game)
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(game, ai_diplomacy.start_proactive_llm_tasks(game)))
        for name, data in game.world.nation_data.items():
            if not isinstance(data, dict):
                continue
            fresh = [i for i in (data.get("pending_diplomacy") or {}).values()
                     if isinstance(i, dict) and i.get("turns", 0) == 0]
            self.assertLessEqual(len(fresh), ai_tuning.AI_MAX_ACTIONS_PER_TURN, name)

    def test_every_queued_action_is_one_the_pass_knows_how_to_send(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        game.set_war("A", "C")
        for _name, _target, action in self.emitted(game):
            self.assertIn(action, ai_diplomacy.PROACTIVE_PROPOSALS, action)


class NearbySeaTargetTests(unittest.TestCase):
    def make_game(self):
        game = StubMapScreen(["A", "B", "C", "D"], human_players=[])
        game.world.scenario_settings["turns_to_wait_before_war"] = 0
        game.world.scenario_settings["ai_war_declaration_chance"] = 1.0
        waters = [game.add_province("Ocean", terrain="coastal_sea")
                  for _ in range(c.AI_NEARBY_SEA_TILES + 1)]
        lake = game.add_province("Lakes", terrain="lakes")
        game.border(game.home_of("A")["id"], waters[0]["id"])
        for first, second in zip(waters, waters[1:]):
            game.border(first["id"], second["id"])
        game.border(waters[c.AI_NEARBY_SEA_TILES - 1]["id"], game.home_of("B")["id"])
        game.border(waters[c.AI_NEARBY_SEA_TILES]["id"], game.home_of("C")["id"])
        game.border(game.home_of("A")["id"], lake["id"])
        game.border(lake["id"], game.home_of("D")["id"])
        game.world.nation_data["A"]["materials"] = 1000000
        game.world.nation_data["A"]["fuel"] = 1000000
        # Economic strength is income, not stockpile. Unconnected core land
        # raises A's income without changing who borders whom.
        for _ in range(50):
            if ai_world.build(game).is_weaker_neighbor("A", "B"):
                break
            game.add_province("A", cores=["A"])
        return game

    def test_only_nations_within_the_navigable_water_limit_are_nearby(self):
        game = self.make_game()
        world = ai_world.build(game)
        self.assertIn("B", world.war_targets("A"))
        self.assertNotIn("C", world.war_targets("A"))
        self.assertNotIn("D", world.war_targets("A"))
        self.assertEqual(world.sea_targets["A"]["B"], {game.home_of("B")["id"]})
        self.assertEqual(world.war_power_ratio("A", "B"),
                         (world.power_ratio("A", "B")[1],) * 2)

    def test_ai_can_claim_and_then_propose_war_across_the_water(self):
        game = self.make_game()
        world = ai_world.build(game)
        self.assertTrue(world.is_weaker_neighbor("A", "B"))
        active = {"A", "B", "C", "D"}
        ai_diplomacy._fabricate_claims_on_weaker_neighbors(
            game, "A", game.world.nation_data["A"], "", [], active, world)
        self.assertEqual([q["prov_id"] for q in game.world.nation_data["A"]["claim_queue"]],
                         [game.home_of("B")["id"]])

        game.world.nation_data["A"]["claims"] = [game.home_of("B")["id"]]
        world = ai_world.build(game)
        bag = ac.Collector("A", game.world.nation_data["A"]["pending_diplomacy"])
        ai_diplomacy._declare_war_for_cores_and_claims(
            bag, game, "A", [], "", "", False, active, world)
        self.assertEqual([(choice.action, choice.target) for choice in bag.ranked()],
                         [("WAR_DECLARATION", "B")])

    def test_an_ai_war_wait_replaces_the_scenario_wait(self):
        game = self.make_game()
        data, active = game.world.nation_data["A"], {"A", "B", "C", "D"}
        game.world.time_manager.total_turns = 5

        def claims_and_wars():
            data["claim_queue"], data["claims"], data["diplo_cooldowns"] = [], [], {}
            ai_diplomacy._fabricate_claims_on_weaker_neighbors(game, "A", data, "", [], active, ai_world.build(game))
            data["claims"] = [game.home_of("B")["id"]]
            data["ai_requests"] = [{"target": "B", "action": "WAR_DECLARATION", "turn": 5}]
            world, declared = ai_world.build(game), []
            for propose in (lambda bag: ai_diplomacy._declare_war_for_cores_and_claims(bag, game, "A", [], "", "", False, active, world),
                            lambda bag: ai_diplomacy._drain_llm_requests(bag, game, "A", data, [], active, world)):
                bag = ac.Collector("A", data["pending_diplomacy"])
                propose(bag)
                declared.append(len(bag.ranked()))
            return len(data["claim_queue"]), declared

        for setting, waits, allowed in ((0, {}, True), (0, {"A": {"turn": 6}}, False), (50, {"A": {"turn": 5}}, True),
                                        (50, {"B": {"turn": 0}}, False)):
            with self.subTest(setting=setting, waits=waits):
                game.world.scenario_settings["turns_to_wait_before_war"] = setting
                game.world.ai_war_waits = waits
                self.assertEqual(claims_and_wars(), (1, [1, 1]) if allowed else (0, [0, 0]))


class TradePartnerTests(unittest.TestCase):
    """Who a country offers trade to, and how many offers it makes a turn."""

    class World(ResourceOfferTests.FakeWorld):
        def __init__(self, econ, nation_data, nearby):
            super().__init__(econ, nation_data)
            self.nearby = nearby

        def war_targets(self, country):
            return set(self.nearby.get(country, ()))

    def offers(self, fuel_income, nearby):
        """A is long on materials; everyone else on fuel, by `fuel_income`.
        C, when present, is in A's faction."""
        game = StubMapScreen(["A"] + sorted(fuel_income), human_players=[])
        if "C" in fuel_income:
            game.set_faction("Bloc", "A", "C")
        econ = {"A": {"total_inc": {"materials": 10000, "fuel": 10, "manpower": 0},
                      "upkeep": {"materials": 0, "fuel": 0, "manpower": 0}}}
        for name, fuel in fuel_income.items():
            econ[name] = {"total_inc": {"materials": 500, "fuel": fuel, "manpower": 0},
                          "upkeep": {"materials": 0, "fuel": 0, "manpower": 0}}
        for data in game.world.nation_data.values():
            data.update(materials=0, fuel=0)
        world = self.World(econ, game.world.nation_data, nearby)
        bag = ac.Collector("A", game.world.nation_data["A"]["pending_diplomacy"])
        ai_diplomacy._offer_trades(bag, game, "A", set(game.world.nation_data), world)
        return [(choice.action, choice.target) for choice in bag.ranked()]

    def test_a_faction_mate_overseas_is_a_partner(self):
        # C shares no border or crossing with A, only the faction.
        self.assertEqual(self.offers({"C": 4000}, nearby={}), [("TRADE", "C")])

    def test_a_nation_across_a_short_crossing_is_a_partner(self):
        self.assertEqual(self.offers({"B": 4000}, nearby={"A": {"B"}}), [("TRADE", "B")])

    def test_only_the_best_offer_goes_out(self):
        offers = self.offers({"B": 2000, "C": 4000}, nearby={"A": {"B"}})
        self.assertEqual(offers, [("TRADE", "C")])

    def test_a_stranger_is_not_offered_trade_however_rich(self):
        offers = self.offers({"C": 2000, "D": 9000}, nearby={})
        self.assertEqual(offers, [("TRADE", "C")])


class WarRollTests(unittest.TestCase):
    """The declaration chance is a roll a re-run repeats, not module `random`."""

    def declarations(self, chance):
        game = NearbySeaTargetTests().make_game()
        game.world.scenario_settings["ai_war_declaration_chance"] = chance
        game.world.nation_data["A"]["claims"] = [game.home_of("B")["id"]]
        world = ai_world.build(game)
        bag = ac.Collector("A", game.world.nation_data["A"]["pending_diplomacy"])
        ai_diplomacy._declare_war_for_cores_and_claims(
            bag, game, "A", [], "", "", False, {"A", "B", "C", "D"}, world)
        return [(choice.action, choice.target) for choice in bag.ranked()]

    def test_chance_zero_never_declares(self):
        self.assertEqual(self.declarations(0.0), [])

    def test_the_same_save_makes_the_same_decision(self):
        self.assertEqual(self.declarations(0.5), self.declarations(0.5))

    def test_the_roll_is_fixed_by_its_parts_and_below_one(self):
        first = ac.stable_fraction("seed", "A", "B", 3, "WAR_DECLARATION")
        self.assertEqual(first, ac.stable_fraction("seed", "A", "B", 3, "WAR_DECLARATION"))
        self.assertNotEqual(first, ac.stable_fraction("seed", "A", "B", 4, "WAR_DECLARATION"))
        self.assertTrue(0.0 <= first < 1.0)


class WartimeClaimTests(unittest.TestCase):
    """A wartime claim goes on the enemy land worth the most, next to ours first."""

    def test_the_richest_adjacent_province_is_claimed(self):
        game = StubMapScreen(["A", "B"], human_players=[])
        game.set_war("A", "B")
        home = game.home_of("A")
        plain = game.add_province("B")
        rich = game.add_province("B", buildings=["Fixture Works"])
        # Worth more still, but not next to anything of ours.
        game.add_province("B", buildings=["Fixture Works", "Fixture Works"])
        game.border(home["id"], plain["id"])
        game.border(home["id"], rich["id"])
        data = game.world.nation_data["A"]
        ai_diplomacy._fabricate_claims_during_war(game, "A", data, ["B"], {"A", "B"})
        self.assertEqual([entry["prov_id"] for entry in data["claim_queue"]], [rich["id"]])


if __name__ == "__main__":
    unittest.main()

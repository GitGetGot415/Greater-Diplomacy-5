"""Which peace terms an AI puts forward, and when.

A losing AI used to offer only a white peace. A white peace hands every occupied
province back (deal_effects.restore_occupied), so the offer asked a clear winner
to give up everything it had taken, and the winner always refused. A winning AI
never offered terms at all.

Each AI now decides from its own position only. It never reads the other side's
verdict, which is that side's private business: two AIs that both read both
verdicts reached the same answer on the same turn and sent each other the same
deal (saves/same peace deals). A loser concedes more of its lost land the worse
it wants out.

The verdicts and wish for peace are patched here, so these tests pin down which
terms are chosen and whose verdict is read, apart from the tuning of
ai_opinion.peace_verdict itself (tests/test_ai_opinion.py covers that).
"""

import unittest
from unittest.mock import patch
from types import SimpleNamespace

from map_logic.ai import ai_tuning
from map_logic.ai import ai_candidates, ai_diplomacy, ai_opinion, ai_world
from map_logic.diplomacy import deal, deal_effects, diplomacy_messages, peace_scope, war_actions, war_score
from tests.stub_map_screen import StubMapScreen


class Overrun:
    """FOE has overrun four of AV's provinces, each worth more than the last."""

    HUMANS = ()

    def setUp(self):
        self.game = StubMapScreen(["AV", "FOE"], human_players=self.HUMANS)
        self.taken = []
        for value in range(4):
            prov = self.game.add_province("AV", cores=["AV"])
            prov["buildings"] = ["Basic Factory"] * value
            self.taken.append(prov)
        self.kept = self.game.add_province("AV", cores=["AV"])
        self.game.border(self.game.home_of("AV")["id"], self.game.home_of("FOE")["id"],
                         *(p["id"] for p in self.taken), self.kept["id"])
        for country in ("AV", "FOE"):
            war_actions.save_own_pre_war_map(self.game.world.map_data, self.game.world.nation_data, country)
        self.game.set_war("AV", "FOE")
        for a, b in (("AV", "FOE"), ("FOE", "AV")):
            self.game.world.nation_data[a]["war_durations"] = {b: ai_tuning.MIN_TURNS_FOR_PEACE}
        for prov in self.taken:
            prov["owner"] = "FOE"
        self.world = ai_world.AIWorld(self.game.world.map_data, self.game.world.nation_data,
                                      self.game.world.id_to_province)
        self.asked = []

    def moved(self, terms):
        return {str(prov_id) for prov_id
                in deal.tile_transfers(terms, self.game.world.map_data, self.game.world.nation_data)}

    def ids(self, provs):
        return {str(p["id"]) for p in provs}

    def judge(self, accepts):
        """A stand-in peace_verdict: `accepts(country, terms)` decides."""
        def verdict(_world, country, _proposer, terms, _settings=None):
            self.asked.append(country)
            return ai_opinion.Peace(accepts(country, terms), 0.0, "", "")
        return patch.object(ai_opinion, "peace_verdict", side_effect=verdict)

    def offers(self, section, country, enemy, *, appetite, leverage):
        bag = ai_candidates.Collector(country, {})
        with patch.object(ai_opinion, "peace_appetite", return_value=appetite), \
                patch.object(ai_diplomacy.war_score, "for_treaty",
                             return_value={"mine": leverage, "theirs": 1.0 - leverage}):
            section(bag, self.game, country, [enemy], [country, enemy], self.world)
        return [candidate for candidate in bag.ranked() if candidate.action == "PEACE_TREATY"]

    def losing_offers(self, appetite=1.0):
        return self.offers(ai_diplomacy._offer_peace_when_losing, "AV", "FOE",
                           appetite=appetite, leverage=0.2)

    def winning_offers(self, leverage=0.8):
        return self.offers(ai_diplomacy._offer_terms_when_winning, "FOE", "AV",
                           appetite=0.1, leverage=leverage)

    def conceded(self, appetite):
        return self.moved(ai_diplomacy._concession_terms(self.game, "AV", "FOE", appetite, 0.2))


class ConcessionTests(Overrun, unittest.TestCase):
    """The more a loser wants out, the more of its lost land it gives up."""

    def test_a_clearly_losing_ai_offers_at_least_one_tile_at_the_threshold(self):
        self.assertEqual(self.conceded(ai_tuning.AI_PEACE_OFFER_THRESHOLD), self.ids(self.taken[:1]))

    def test_at_full_desperation_it_concedes_everything_occupied(self):
        self.assertEqual(self.conceded(1.0), self.ids(self.taken))

    def test_in_between_it_gives_up_the_least_valuable_land_first(self):
        halfway = (ai_tuning.AI_PEACE_OFFER_THRESHOLD + 1.0) / 2
        selected = self.conceded(halfway)
        self.assertGreater(len(selected), 1)
        self.assertLess(len(selected), len(self.taken))
        self.assertEqual(selected, self.ids(self.taken[:len(selected)]))

    def test_the_concession_never_shrinks_as_desperation_grows(self):
        steps = [ai_tuning.AI_PEACE_OFFER_THRESHOLD + (1.0 - ai_tuning.AI_PEACE_OFFER_THRESHOLD) * k / 8
                 for k in range(9)]
        sizes = [len(self.conceded(appetite)) for appetite in steps]
        self.assertEqual(sizes, sorted(sizes))

    def test_land_it_still_holds_is_never_on_the_table(self):
        self.assertNotIn(str(self.kept["id"]), self.conceded(1.0))

    def test_signed_terms_leave_the_conceded_land_with_its_holder(self):
        """Through the same execution path a signed treaty takes. The rest of
        the occupied land goes home, as a white peace sends it."""
        halfway = (ai_tuning.AI_PEACE_OFFER_THRESHOLD + 1.0) / 2
        terms = ai_diplomacy._concession_terms(self.game, "AV", "FOE", halfway, 0.2)
        ceded = self.moved(terms)
        deal_effects.execute(self.game, terms)
        self.assertEqual(self.ids(p for p in self.taken if p["owner"] == "FOE"), ceded)
        self.assertEqual(self.kept["owner"], "AV")


class OwnJudgementTests(Overrun, unittest.TestCase):
    """Each AI reads its own verdict only, never the other side's."""

    def claim_the_land(self):
        """FOE wants the land itself, so it does not ask for a puppet instead."""
        self.game.world.nation_data["FOE"]["claims"] = [prov["id"] for prov in self.taken]

    def test_a_loser_sends_the_terms_it_would_sign(self):
        with self.judge(lambda country, terms: True):
            offers = self.losing_offers()
        self.assertEqual(len(offers), 1)
        self.assertEqual(self.moved(offers[0].payload["parameters"]), self.ids(self.taken))
        self.assertEqual(set(self.asked), {"AV"})

    def test_a_loser_sends_nothing_it_would_refuse_itself(self):
        with self.judge(lambda country, terms: False):
            self.assertEqual(self.losing_offers(), [])

    def test_a_loser_below_the_threshold_sends_nothing(self):
        with self.judge(lambda country, terms: True):
            self.assertEqual(self.losing_offers(appetite=ai_tuning.AI_PEACE_OFFER_THRESHOLD - 0.01), [])

    def test_a_winner_offers_to_keep_what_it_holds(self):
        self.claim_the_land()
        with self.judge(lambda country, terms: True):
            offers = self.winning_offers()
        self.assertEqual(len(offers), 1)
        self.assertEqual(self.moved(offers[0].payload["parameters"]), self.ids(self.taken))
        self.assertEqual(set(self.asked), {"FOE"})

    def test_a_winner_that_would_rather_fight_on_offers_nothing(self):
        self.claim_the_land()
        with self.judge(lambda country, terms: False):
            self.assertEqual(self.winning_offers(), [])

    def test_a_loser_concedes_its_single_occupied_province(self):
        for province in self.taken[1:]:
            province["owner"] = "AV"
        with self.judge(lambda country, terms: True):
            offers = self.losing_offers(appetite=ai_tuning.AI_PEACE_OFFER_THRESHOLD)
        self.assertEqual(len(offers), 1)
        self.assertEqual(self.moved(offers[0].payload["parameters"]), self.ids(self.taken[:1]))

    def test_itemized_offer_is_displayed_and_applied_with_the_same_terms(self):
        self.game.session.active_players = ["FOE"]
        self.game.session.player_country = "FOE"
        for province in self.taken[1:]:
            province["owner"] = "AV"
        with self.judge(lambda country, terms: True):
            offers = self.losing_offers(appetite=ai_tuning.AI_PEACE_OFFER_THRESHOLD)
        pending = self.game.world.nation_data["AV"].setdefault("pending_diplomacy", {})
        ai_diplomacy._execute_candidates(self.game, "AV", pending, offers)
        self.game.run_turn()
        inbox = self.game.world.nation_data["FOE"]["inbox"]
        delivered = next(message for message in inbox
                         if message["sender"] == "AV" and message.get("action") == "PEACE_TREATY")
        self.assertEqual(self.moved(delivered["parameters"]), self.ids(self.taken[:1]))
        self.game.answer("FOE", "AV", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()
        self.assertEqual(self.taken[0]["owner"], "FOE")
        self.assertNotIn("FOE", self.game.world.nation_data["AV"]["at_war_with"])

    def test_a_winner_with_little_leverage_offers_nothing(self):
        with self.judge(lambda country, terms: True):
            self.assertEqual(self.winning_offers(leverage=0.4), [])


class PuppetDemandTests(Overrun, unittest.TestCase):
    """FOE holds most of AV's land and would not sign any other peace."""

    def setUp(self):
        super().setUp()
        self.data = self.game.world.nation_data

    def demands(self):
        with self.judge(lambda country, terms: False):
            return [candidate.payload["parameters"] for candidate in self.winning_offers()]

    def test_a_nearly_beaten_country_is_asked_to_become_a_puppet(self):
        terms, = self.demands()
        self.assertTrue(deal.vassalizes(terms, "AV"))
        deal_effects.execute(self.game, terms)
        self.assertEqual(self.data["AV"]["master"], "FOE")
        self.assertFalse(self.data["FOE"]["at_war_with"])
        self.assertEqual({prov["owner"] for prov in self.taken}, {"AV"}, "a puppet keeps its land")

    def test_no_demand_while_it_holds_too_little(self):
        with patch.object(ai_tuning, "AI_PUPPET_MIN_OCCUPATION", 1.01):
            self.assertEqual(self.demands(), [])

    def test_no_demand_for_land_that_it_mostly_claims(self):
        self.data["FOE"]["claims"] = [prov["id"] for prov in self.taken]
        self.assertEqual(self.demands(), [])

    def test_no_demand_from_or_to_a_puppet(self):
        for country in ("AV", "FOE"):
            with self.subTest(puppet=country), patch.dict(self.data[country], {"master": "Other"}):
                self.assertIsNone(ai_diplomacy._puppet_terms(self.game, "FOE", "AV"))

    def test_no_demand_in_a_young_war(self):
        self.data["FOE"]["war_durations"]["AV"] = ai_tuning.MIN_TURNS_FOR_PEACE - 1
        self.assertEqual(self.demands(), [])

    def test_no_demand_after_a_refusal(self):
        self.data["FOE"]["diplo_cooldowns"] = {"AV": {"PEACE_TREATY": 3}}
        self.assertEqual(self.demands(), [])


class PuppetDemandAllyTests(unittest.TestCase):
    """A leads a faction with D. Both are at war with B."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C", "D"], human_players=[])
        self.data = self.game.world.nation_data
        self.taken = [self.game.add_province("B", cores=["B"]) for _ in range(6)]
        for country in ("A", "B", "C", "D"):
            war_actions.save_own_pre_war_map(self.game.world.map_data, self.data, country)
        self.game.set_faction("Ours", "A", "D")
        for ally in ("A", "D"):
            self.game.set_war(ally, "B")
            self.data[ally]["war_durations"] = {"B": ai_tuning.MIN_TURNS_FOR_PEACE}
        for prov in self.taken:
            prov["owner"] = "A"

    def test_conquests_of_an_ally_are_not_given_back(self):
        self.assertIsNotNone(ai_diplomacy._puppet_terms(self.game, "A", "B"))
        self.taken[0]["owner"] = "D"
        self.assertIsNone(ai_diplomacy._puppet_terms(self.game, "A", "B"))

    def test_a_member_does_not_leave_its_faction_for_a_puppet(self):
        for prov in self.taken:
            prov["owner"] = "D"
        self.assertIsNone(ai_diplomacy._puppet_terms(self.game, "D", "B"))


class DeliveredOfferTests(Overrun, unittest.TestCase):
    """A country holding the enemy's delivered terms answers them instead of
    sending its own back across the table in the same turn."""

    def sued(self):
        bag = ai_candidates.Collector("AV", {}, context=self.game)
        with self.judge(lambda country, terms: True), \
                patch.object(ai_opinion, "peace_appetite", return_value=1.0):
            ai_diplomacy._offer_peace_when_losing(bag, self.game, "AV", ["FOE"],
                                                  ["AV", "FOE"], self.world)
        return [cand for cand in bag.ranked() if cand.action == "PEACE_TREATY"]

    def test_a_delivered_peace_offer_blocks_a_mirror_offer(self):
        self.assertEqual(len(self.sued()), 1, "the fixture must offer without one")
        self.game.world.nation_data["FOE"]["pending_diplomacy"]["AV"] = {
            "action": "PEACE_TREATY", "turns": 1}
        self.assertEqual(self.sued(), [])

    def test_an_offer_still_being_drafted_does_not(self):
        """Only a delivered offer counts; a draft has not reached AV yet."""
        self.assertFalse(ai_candidates.mirrors_waiting_proposal(
            {"FOE": {"pending_diplomacy": {"AV": {"action": "PEACE_TREATY", "turns": 0}}}},
            "AV", "FOE", "PEACE_TREATY"))


class OccupationAppetiteTests(unittest.TestCase):
    """Losing homeland pushes a country toward peace, not only its army."""

    def test_an_occupied_homeland_raises_the_wish_for_peace(self):
        game = StubMapScreen(["AV", "FOE"], human_players=())
        provs = [game.add_province("AV", cores=["AV"]) for _ in range(3)]
        for country in ("AV", "FOE"):
            war_actions.save_own_pre_war_map(game.world.map_data, game.world.nation_data, country)
        game.set_war("AV", "FOE")

        def appetite():
            world = ai_world.AIWorld(game.world.map_data, game.world.nation_data, game.world.id_to_province)
            return ai_opinion.peace_appetite(world, "AV", "FOE")

        intact = appetite()
        for prov in provs:
            prov["owner"] = "FOE"
        self.assertGreater(appetite(), intact)


class TreatyFrontAppetiteTests(unittest.TestCase):
    def test_the_belligerents_matter_even_if_the_signatory_has_no_front(self):
        game = StubMapScreen(("A", "B", "Delegate", "Neutral"), human_players=())
        game.world.scenario_settings["fog_of_war"] = False
        game.set_war("A", "B")
        a, b = game.home_of("A"), game.home_of("B")
        game.border(a["id"], b["id"])
        a["units"] = [{"owner": "A", "attack": 300, "health": 100},
                      {"owner": "Neutral", "attack": 2000, "health": 100}]
        b["units"] = [{"owner": "B", "attack": 100, "health": 100}]
        game.home_of("Delegate")["units"] = [{"owner": "Delegate", "attack": 5000, "health": 100}]
        world = ai_world.build(game)
        ordinary = deal.white_peace_deal("A", "B")
        delegated = deal.white_peace_deal("A", "Delegate", side_b=["Delegate", "B"])
        front = world.treaty_front_strength("A", ["A"], ["Delegate", "B"])
        self.assertGreater(front[0], front[1])
        self.assertGreater(front[1], 0)
        expected = ai_opinion.peace_appetite(world, "A", "B", agreement=ordinary)
        self.assertEqual(ai_opinion.peace_appetite(world, "A", "Delegate", agreement=delegated), expected)
        self.assertEqual(war_score.for_treaty(world, "A", delegated, world)["sides"], (["A"], ["B"]))

    def test_no_land_front_uses_overall_strength(self):
        game = StubMapScreen(("A", "B"), human_players=())
        game.world.scenario_settings["fog_of_war"] = False
        game.set_war("A", "B")
        game.home_of("A")["units"] = [{"owner": "A", "attack": 200, "health": 100}]
        game.home_of("B")["units"] = [{"owner": "B", "attack": 50, "health": 100}]
        world = ai_world.build(game)
        agreement = deal.white_peace_deal("A", "B")
        self.assertEqual(world.treaty_front_strength("A", ["A"], ["B"]), (0.0, 0.0))
        appetite = ai_opinion.peace_appetite(world, "A", "B", agreement=agreement)
        with patch.object(world, "treaty_front_strength", return_value=(300, 75)):
            strong_front = ai_opinion.peace_appetite(world, "A", "B", agreement=agreement)
        with patch.object(world, "treaty_front_strength", return_value=(0, 75)):
            losing_front = ai_opinion.peace_appetite(world, "A", "B", agreement=agreement)
        self.assertGreater(losing_front, appetite)
        self.assertLess(strong_front, appetite)


class SeparatePeaceVerdictTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(("Member", "Ally", "Enemy", "Opponent"), human_players=())
        self.game.set_faction("Pact", "Ally", "Member")
        self.game.set_faction("Opposition", "Enemy", "Opponent")
        for country in ("Ally", "Member"):
            self.game.set_war(country, "Enemy")
        self.data = self.game.world.nation_data
        self.taken = self.game.add_province("Member", cores=["Member"])
        for _ in range(2):
            self.game.add_province("Member", cores=["Member"])
        self.game.home_of("Member")["cores"] = ["Member"]
        self.game.border(self.game.home_of("Ally")["id"], self.taken["id"])
        war_actions.save_own_pre_war_map(self.game.world.map_data, self.data, "Member")
        self.taken["owner"] = "Enemy"

    def terms(self, proposer, receiver, *clauses):
        mine, theirs = peace_scope.deal_sides(proposer, receiver, self.data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, clauses or [deal.white_peace()])
        return peace_scope.with_separate_peace_cost(agreement, proposer, receiver, self.data)

    def verdict(self, agreement):
        world = ai_world.build(self.game)
        return ai_opinion.peace_verdict(world, "Member", "Enemy", agreement)

    def test_exactly_one_quarter_qualifies_in_both_directions_even_in_a_new_war(self):
        directions = (("Enemy", "Member"), ("Member", "Enemy"))
        with patch.object(ai_tuning, "AI_PEACE_MARGIN_BASE", 0), \
                patch.object(ai_tuning, "AI_PEACE_MARGIN_CAUTION", 0), \
                patch.object(ai_tuning, "AI_PEACE_PRIZE_W", 0), \
                patch.object(deal, "clause_value", return_value=0):
            for proposer, receiver in directions:
                self.assertTrue(self.verdict(self.terms(proposer, receiver)).accepted)
            self.game.add_province("Member", cores=["Member"])
            for proposer, receiver in directions:
                self.assertFalse(self.verdict(self.terms(proposer, receiver)).accepted)

    def test_supplied_allies_in_range_raise_the_value_of_fighting_for_ceded_land(self):
        from data.queries import supply

        self.game.world.scenario_settings["fog_of_war"] = True
        tile = self.taken["id"]
        terms = self.terms("Enemy", "Member", deal.tiles_clause("Member", "Enemy", [tile]))
        restored = self.terms("Enemy", "Member")
        ally = self.game.home_of("Ally")
        ally["units"].append({"owner": "Ally", "type": "", "health": 100, "attack": 20,
                              "defense": 20, "speed": 1})
        with patch.object(supply, "SupplySnapshot", return_value=SimpleNamespace(
                status=lambda _unit: supply.SupplyStatus((1.0, 1.0, 1.0), 1.0))):
            world = ai_world.build(self.game)
            worth = deal.side_worth(terms, "Member", world.map_data, self.data)
            _, aid = ai_opinion._peace_continuation_value(world, "Member", terms, "Member", worth)
            self.assertGreater(aid, 0)
            self.assertEqual(ai_opinion._peace_continuation_value(
                world, "Member", restored, "Member", worth)[1], 0)
            after = ai_opinion.peace_verdict(world, "Member", "Enemy", terms)
            with patch.object(world, "allied_relief_value", return_value=0):
                before = ai_opinion.peace_verdict(world, "Member", "Enemy", terms)
            self.assertLess(after.slack, before.slack)
            margin = ai_tuning.AI_PEACE_MARGIN_BASE + (before.slack + after.slack) / 2
            with patch.object(ai_tuning, "AI_PEACE_MARGIN_BASE", margin):
                self.assertFalse(ai_opinion.peace_verdict(world, "Member", "Enemy", terms).accepted)
                with patch.object(world, "allied_relief_value", return_value=0):
                    self.assertTrue(ai_opinion.peace_verdict(world, "Member", "Enemy", terms).accepted)

            world = ai_world.build(self.game)
            with patch.object(world, "visible_provinces", return_value=set()):
                self.assertEqual(ai_opinion._peace_continuation_value(world, "Member", terms, "Member", worth)[1], 0)

            self.game.world.scenario_settings["fog_of_war"] = False
            world = ai_world.build(self.game)
            self.assertEqual(ai_opinion._peace_continuation_value(world, "Member", terms, "Member", worth)[1], aid)


if __name__ == "__main__":
    unittest.main()

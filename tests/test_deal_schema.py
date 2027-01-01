"""Covers the itemized-deal schema that replaced the peace-terms sentence.

Terms used to be a string like "Demand Claims (Territories demanded: 12, 44 +
cores)", read back with a regex and matched with str.startswith in three
different places that did not agree with each other. The two things that matter
here are that a deal never lies about itself -- validate catches a term naming a
country that is not party to it, or a province its giver does not hold -- and
that every old shape still loads, because a save can have one travelling.
"""

import unittest


import data.constants as c
from map_logic.diplomacy import deal


def province(prov_id, owner, cores=(), units=(), buildings=(), resources=None,
             neighbors=()):
    return {"id": prov_id, "owner": owner, "cores": list(cores),
            "units": [{"owner": u} for u in units], "buildings": list(buildings),
            "resources": resources or {}, "neighbors": list(neighbors)}


def world(*provinces):
    return {str(p["id"]): p for p in provinces}


class ConstructionTests(unittest.TestCase):
    def test_a_deal_names_both_sides(self):
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"], [deal.white_peace()])
        self.assertEqual(deal.parties(agreement), ["A", "B"])
        self.assertEqual(deal.side_of(agreement, "A"), "a")
        self.assertEqual(deal.side_of(agreement, "B"), "b")
        self.assertIsNone(deal.side_of(agreement, "C"))
        self.assertEqual(deal.opponents_of(agreement, "A"), ["B"])

    def test_with_clauses_does_not_touch_the_original(self):
        """Deals are immutable once queued: snapshot_history copies nation_data
        only two levels deep, so a deal edited in place would rewrite the past."""
        original = deal.new(deal.KIND_PEACE, ["A"], ["B"], [deal.white_peace()])
        extended = deal.with_clauses(original, [*deal.clauses(original), deal.tiles_clause("B", "A", [3])])

        self.assertEqual(len(deal.clauses(original)), 1)
        self.assertEqual(len(deal.clauses(extended)), 1)
        self.assertFalse(deal.is_white_peace(extended))
        self.assertIsNot(original["sides"]["a"], extended["sides"]["a"])

    def test_tiles_clause_dedupes_and_sorts(self):
        clause = deal.tiles_clause("B", "A", [7, 3, 7, "5"])
        self.assertEqual(clause["ids"], [3, 5, 7])

    def test_a_white_peace_is_a_deal_with_one_clause(self):
        agreement = deal.white_peace_deal("A", "B")
        self.assertTrue(deal.is_white_peace(agreement))
        self.assertTrue(deal.ends_war(agreement))

    def test_a_trade_does_not_end_a_war(self):
        agreement = deal.new(deal.KIND_TRADE, ["A"], ["B"],
                             [deal.resources_clause("A", "B", "fuel", 100)])
        self.assertFalse(deal.ends_war(agreement))
        self.assertFalse(deal.is_white_peace(agreement))


class AffectedNationTests(unittest.TestCase):
    def test_affected_nations_are_the_ones_giving_something_up(self):
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B", "C"], [
            deal.tiles_clause("B", "A", [3]),
            deal.resources_clause("C", "A", "materials", 500),
        ])
        self.assertEqual(deal.affected_countries(agreement), ["B", "C"])

    def test_without_nation_strips_only_that_nations_terms(self):
        """What a faction member's refusal to ratify does: their column comes
        out, the rest of the treaty stands."""
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B", "C"], [
            deal.tiles_clause("B", "A", [3]),
            deal.tiles_clause("C", "A", [4]),
        ])
        remaining = deal.without_country(agreement, "C")

        self.assertEqual(len(deal.clauses(remaining)), 1)
        self.assertEqual(deal.clauses(remaining)[0]["from"], "B")
        self.assertEqual(remaining["sides"]["b"], ["B"])
        self.assertEqual(len(deal.clauses(agreement)), 2, "original untouched")


class ValidationTests(unittest.TestCase):
    def setUp(self):
        # A holds province 1 and borders everything it is about to be given:
        # validate refuses land the receiver has no way of reaching, so a map
        # with no geography on it would refuse every term here.
        self.map_data = world(province(1, "A", neighbors=[3, 4, 9]),
                              province(3, "B", neighbors=[1]),
                              province(4, "B", neighbors=[1]),
                              province(9, "C", neighbors=[1]))
        self.nation_data = {"A": {}, "B": {}, "C": {}}

    def good(self):
        return deal.new(deal.KIND_PEACE, ["A"], ["B"],
                        [deal.tiles_clause("B", "A", [3, 4])])

    def test_a_sound_deal_has_no_problems(self):
        self.assertEqual(deal.validate(self.good(), self.map_data, self.nation_data), [])

    def test_a_deal_with_no_terms_is_rejected(self):
        empty = deal.new(deal.KIND_PEACE, ["A"], ["B"])
        self.assertTrue(any("no terms" in p for p in deal.validate(empty)))

    def test_a_nation_cannot_be_on_both_sides(self):
        both = deal.new(deal.KIND_PEACE, ["A", "B"], ["B"], [deal.white_peace()])
        self.assertTrue(any("both sides" in p for p in deal.validate(both)))

    def test_a_term_cannot_name_an_outsider(self):
        meddling = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                            [deal.tiles_clause("C", "A", [9])])
        problems = deal.validate(meddling, self.map_data, self.nation_data)
        self.assertTrue(any("not party" in p for p in problems))

    def test_a_giver_must_still_hold_what_it_promises(self):
        self.map_data["3"]["owner"] = "A"
        problems = deal.validate(self.good(), self.map_data, self.nation_data)
        self.assertTrue(any("no longer holds province 3" in p for p in problems))

    def test_a_payment_of_nothing_is_not_a_term(self):
        empty_payment = deal.new(deal.KIND_TRADE, ["A"], ["B"],
                                 [deal.resources_clause("A", "B", "fuel", 0)])
        self.assertTrue(any("nothing" in p for p in deal.validate(empty_payment)))

    def test_a_payment_is_a_whole_number_up_to_the_limit(self):
        largest = 10 ** c.DEAL_MAX_AMOUNT_DIGITS - 1
        for amount in (1, largest):
            self.assertIsNone(deal.amount_problem(amount), amount)
        for amount in (0, -1, largest + 1, 5.0, float("inf"), float("nan"), "5", True, None):
            with self.subTest(amount=amount):
                payment = {**deal.resources_clause("A", "B", "fuel", 1), "amount": amount}
                self.assertTrue(deal.amount_problem(amount))
                self.assertEqual(deal.validate(deal.new(deal.KIND_TRADE, ["A"], ["B"], [payment])), [deal.amount_problem(amount)])

    def test_a_white_peace_does_not_belong_in_a_trade(self):
        confused = deal.new(deal.KIND_TRADE, ["A"], ["B"], [deal.white_peace()])
        problems = deal.validate(confused)
        self.assertTrue(any("only belongs in a peace treaty" in p for p in problems))

    def test_a_faction_exit_does_not_belong_in_a_trade(self):
        confused = deal.new(deal.KIND_TRADE, ["A"], ["B"],
                            [{"type": deal.FACTION_EXIT, "nation": "B"}])
        problems = deal.validate(confused)
        self.assertTrue(any("only belongs in a peace treaty" in p for p in problems))

    def test_cannot_vassalize_someone_elses_puppet(self):
        self.nation_data["B"]["master"] = "C"
        grab = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                        [{"type": deal.VASSALIZE, "master": "A", "subject": "B"}])
        problems = deal.validate(grab, self.map_data, self.nation_data)
        self.assertTrue(any("already a puppet" in p for p in problems))

    def test_access_that_the_grantee_already_has_is_not_a_term(self):
        agreement = deal.new(deal.KIND_TRADE, ["A"], ["B"], [{"type": deal.MILITARY_ACCESS, "grantor": "B", "grantee": "A"}])
        self.assertEqual(deal.validate(agreement, self.map_data, self.nation_data), [])

        for label, change in (("grant", {"B": {"military_access": ["A"]}}), ("puppet", {"A": {"puppets": ["B"]}, "B": {"master": "A"}})):
            with self.subTest(label=label):
                countries = {**self.nation_data, **change}
                self.assertEqual(deal.validate(agreement, self.map_data, countries),
                                 [deal.access_already_available(deal.clauses(agreement)[0], countries)])


class ReadTermsTests(unittest.TestCase):
    def test_a_deal_is_returned_unchanged(self):
        agreement = deal.white_peace_deal("A", "B")
        self.assertIs(deal.read_terms(agreement, "A", "B", deal.KIND_PEACE), agreement)

    def test_an_offer_without_a_deal_is_an_empty_offer_of_its_kind(self):
        for terms in (None, "This war has cost us both too much.", {}):
            with self.subTest(terms=terms):
                self.assertTrue(deal.is_white_peace(deal.read_terms(terms, "A", "B", deal.KIND_PEACE)))
                trade = deal.read_terms(terms, "A", "B", deal.KIND_TRADE)
                self.assertEqual((trade["kind"], deal.clauses(trade)), (deal.KIND_TRADE, []))


class ValuationTests(unittest.TestCase):
    def setUp(self):
        self.nation_data = {"A": {"claims": []}, "B": {"claims": []}}

    def value_of(self, prov, giver="B", receiver="A"):
        map_data = world(prov)
        clause = deal.tiles_clause(giver, receiver, [prov["id"]])
        return deal.clause_value(clause, map_data, self.nation_data)

    def test_a_bare_province_is_worth_the_base(self):
        self.assertEqual(self.value_of(province(1, "B")), c.DEAL_VALUE_TILE_BASE)

    def test_buildings_and_resources_add_value(self):
        rich = province(1, "B", buildings=["Basic Factory"], resources={"Oil": 3})
        self.assertGreater(self.value_of(rich), c.DEAL_VALUE_TILE_BASE)

    def test_a_givers_core_costs_more_to_lose(self):
        plain = self.value_of(province(1, "B"))
        cored = self.value_of(province(1, "B", cores=["B"]))
        self.assertAlmostEqual(cored, plain * c.DEAL_VALUE_CORE_MULT)

    def test_a_claim_makes_a_province_cheaper_to_demand(self):
        """The whole remaining job of claims now that they no longer gate the
        peace screen's buttons."""
        plain = self.value_of(province(1, "B"))
        self.nation_data["A"]["claims"] = [1]
        claimed = self.value_of(province(1, "B"))
        self.assertAlmostEqual(claimed, plain * c.DEAL_VALUE_CLAIM_MULT)

    def test_occupied_land_is_half_lost_already(self):
        plain = self.value_of(province(1, "B"))
        held = self.value_of(province(1, "B", units=["A"]))
        self.assertAlmostEqual(held, plain * c.DEAL_VALUE_OCCUPIED_MULT)

    def test_a_white_peace_costs_nobody_anything(self):
        self.assertEqual(deal.clause_value(deal.white_peace(), {}, {}), 0.0)

    def test_net_value_is_positive_for_the_side_receiving(self):
        map_data = world(province(1, "B"), province(2, "A"))
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                             [deal.tiles_clause("B", "A", [1])])

        self.assertGreater(deal.net_value(agreement, "A", map_data, self.nation_data), 0)
        self.assertLess(deal.net_value(agreement, "B", map_data, self.nation_data), 0)

    def test_demand_fraction_is_zero_for_the_winner(self):
        map_data = world(province(1, "B"), province(2, "A"))
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                             [deal.tiles_clause("B", "A", [1])])
        self.assertEqual(deal.demand_fraction(agreement, "A", map_data, self.nation_data), 0.0)

    def test_losing_your_only_province_is_a_total_demand(self):
        map_data = world(province(1, "B"), province(2, "A"))
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                             [deal.tiles_clause("B", "A", [1])])
        self.assertAlmostEqual(
            deal.demand_fraction(agreement, "B", map_data, self.nation_data), 1.0)

    def test_a_member_rates_a_deal_by_its_own_column_when_asked_to(self):
        """A faction leader weighs the bloc's ledger; a member asked to ratify
        weighs only what it is personally giving up."""
        map_data = world(province(1, "B"), province(2, "C"), province(3, "A"))
        nation_data = {"A": {}, "B": {}, "C": {}}
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B", "C"],
                             [deal.tiles_clause("C", "A", [2])])

        self.assertEqual(deal.net_value(agreement, "B", map_data, nation_data,
                                        whole_side=False), 0.0)
        self.assertLess(deal.net_value(agreement, "C", map_data, nation_data,
                                       whole_side=False), 0.0)
        self.assertLess(deal.net_value(agreement, "B", map_data, nation_data), 0.0)


class DescriptionTests(unittest.TestCase):
    def test_every_clause_type_says_something(self):
        for clause in (
            deal.white_peace(),
            deal.tiles_clause("B", "A", [3, 4]),
            deal.resources_clause("B", "A", "materials", 500),
            {"type": deal.VASSALIZE, "master": "A", "subject": "B"},
            {"type": deal.DEMILITARIZE, "nation": "B", "turns": 10},
            {"type": deal.MILITARY_ACCESS, "grantor": "B", "grantee": "A"},
            {"type": deal.FACTION_EXIT, "nation": "B"},
            {"type": deal.WAR_EXIT, "nation": "B", "against": "A"},
        ):
            with self.subTest(clause=clause["type"]):
                agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"], [clause])
                lines = deal.describe(agreement, viewer="A")
                self.assertTrue(lines)
                self.assertTrue(all(line.strip() for line in lines))

    def test_terms_never_describe_a_mixed_deal_as_white_peace(self):
        # Older saves can still contain the old marker-plus-demand shape. It
        # must be read as a settlement, never as a white peace.
        agreement = {
            "v": deal.VERSION, "kind": deal.KIND_PEACE,
            "sides": {"a": ["A"], "b": ["B"]},
            "clauses": [deal.white_peace(), deal.tiles_clause("B", "A", [3])],
        }
        lines = deal.describe(agreement, viewer="A")
        self.assertFalse(deal.is_white_peace(agreement))
        self.assertFalse(any(line.startswith("White peace:") for line in lines))
        self.assertIn("B cede 1 province to you.", lines)

    def test_the_viewer_is_called_you(self):
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                             [deal.tiles_clause("B", "A", [3])])
        self.assertIn("to you", deal.describe(agreement, viewer="A")[0])

    def test_a_spectator_sees_both_nations_named(self):
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B"],
                             [deal.tiles_clause("B", "A", [3])])
        line = deal.describe(agreement)[0]
        self.assertIn("B cede", line)
        self.assertIn("to A", line)

    def test_trade_terms_use_country_display_names_when_available(self):
        agreement = deal.new(deal.KIND_TRADE, ["alpha_id"], ["beta_id"],
                             [deal.resources_clause("alpha_id", "beta_id",
                                                    "materials", 500)])
        names = {"alpha_id": {"name": "Alpha Republic"},
                 "beta_id": {"name": "Kingdom of Beta"}}

        line = deal.describe(agreement, nation_data=names)[0]

        self.assertIn("Alpha Republic pay", line)
        self.assertIn("to Kingdom of Beta", line)

    def test_a_bloc_deal_names_who_else_is_bound(self):
        agreement = deal.new(deal.KIND_PEACE, ["A"], ["B", "C"], [deal.white_peace()])
        self.assertTrue(any("Against: B, C" in line
                            for line in deal.describe(agreement, viewer="A")))

    def test_it_names_our_own_side_separately_from_theirs(self):
        agreement = deal.new(deal.KIND_PEACE, ["A", "Ally"], ["B", "C"],
                             [deal.white_peace()])
        lines = deal.describe(agreement, viewer="A")
        self.assertFalse(any("Signed by" in line for line in lines),
                         "one ally is not a coalition worth listing")

        agreement = deal.new(deal.KIND_PEACE, ["A", "Ally", "Other"], ["B", "C"],
                             [deal.white_peace()])
        lines = deal.describe(agreement, viewer="A")
        self.assertTrue(any("Signed by: Ally, Other" in line for line in lines), lines)

    def test_a_long_roster_stops_naming_everybody(self):
        """It used to join thirty countries into one line, which the treaty viewer
        then blitted into a 460-pixel box with no wrapping and no clip."""
        crowd = [f"N{i}" for i in range(20)]
        agreement = deal.new(deal.KIND_PEACE, ["A"], crowd, [deal.white_peace()])
        line = next(ln for ln in deal.describe(agreement, viewer="A")
                    if ln.startswith("Against:"))

        self.assertIn(f"and {len(crowd) - c.DEAL_NAMES_SHOWN} more", line)
        self.assertLess(len(line), 80)

    def test_describe_ignores_something_that_is_not_a_deal(self):
        self.assertEqual(deal.describe("White Peace"), [])


if __name__ == "__main__":
    unittest.main()

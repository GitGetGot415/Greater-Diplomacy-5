"""Covers research priority, which used to have none worth the name.

The old order was `(years overdue, is it new, cost)`. Every already-historical
tech ties at zero on the first term, so in practice the AI researched whichever
brand-new tech was cheapest, with no notion of whether the thing it unlocked was
any use -- an island power researched armour, a country being overrun researched
recruitment buildings, and neither ever noticed.

Controlled unit, building, and research fixtures keep tuning out of these tests.
"""

import unittest
from unittest.mock import patch


import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.ai import ai_tech_eval as te, ai_unit_eval as ue


def yield_value(stats, prices):
    """Per-turn output of a building, priced the way unit costs are."""
    return sum(prices[res] * float(stats.get(f"prod_{res}", 0)) for res in ue.RESOURCES)


def prices(materials=1.0, manpower=1.0, fuel=1.0):
    return {"materials": materials, "manpower": manpower, "fuel": fuel}


def ctx(budget=100000.0, **kw):
    return ue.context(prices(), volley=2000.0, stack=5.0, enemy_def=0.0,
                      enemy_stack=5.0, frontline=4.0, budget=budget, **kw)


def unit_library():
    """Create artificial families for unlock and ranking tests."""
    library = {}
    for base, count in (("Medium Tank", 4), ("Artillery", 7), ("Cavalry", 1), ("Armored Car", 1)):
        for level in range(1, count + 1):
            library[f"{base} {c.ROMAN_NUMERALS[level]}"] = {
                "attack": 100 * level, "defense": 0, "health": 1000, "speed": 1,
                "cost_materials": 500, "cost_manpower": 500, "cost_fuel": 0,
                "production_time": 2, "naval_unit": False}
    return library


def building_library():
    """Create an artificial replacement chain with controlled marginal yields."""
    library = {"Basic Factory": {"prod_materials": 500, "cost_materials": 0,
                                 "cost_manpower": 0, "req": "null"}}
    for level in range(1, 26):
        library[f"Factory Lvl {level}"] = {
            "prod_materials": level * 1000,
            "cost_materials": ai_tuning.AI_BUILDING_PAYBACK_TURNS * (2000 if level == 1 else 200),
            "req": "Basic Factory" if level == 1 else f"Factory Lvl {level - 1}"}
    library["Recruitment Building Lvl 2"] = {"prod_manpower": 100}
    return library


class UnlockTests(unittest.TestCase):
    def setUp(self):
        self.library = unit_library()

    def test_a_tech_level_reports_the_unit_it_unlocks(self):
        research = {"medium_tank": 2}
        unlocked = te.units_unlocked_by("medium_tank", research, self.library)
        self.assertIn("Medium Tank III", unlocked)

    def test_a_tech_that_unlocks_nothing_reports_nothing(self):
        """Economic techs earn their keep a different way."""
        self.assertEqual(
            te.units_unlocked_by("resource_refining", {"resource_refining": 3}, self.library),
            ())

    def test_a_maxed_family_unlocks_nothing_further(self):
        research = {"medium_tank": 4}
        self.assertEqual(te.units_unlocked_by("medium_tank", research, self.library), ())

    def test_the_answer_is_remembered_per_research_state(self):
        te._UNLOCK_CACHE.clear()
        for level in range(1, 4):
            te.units_unlocked_by("medium_tank", {"medium_tank": level}, self.library)
        self.assertEqual(len(te._UNLOCK_CACHE), 3)

    def test_building_unlocks_are_found(self):
        blib = building_library()
        self.assertIn("Factory Lvl 1", te.buildings_unlocked_by("factory", 1, blib))
        self.assertEqual(te.buildings_unlocked_by("medium_tank", 1, blib), [])


class EconomyValueTests(unittest.TestCase):
    def setUp(self):
        self.blib = building_library()
        self.enterContext(patch.object(c, "BASIC_FACTORY_BASE_COST_X", 100))
        self.income = {"materials": 5000, "manpower": 5000, "fuel": 500}

    def test_a_flat_bonus_tech_is_worth_its_bonus(self):
        value = te.economy_gain("bergius_process", 1, prices(fuel=2.0), self.blib, self.income)
        self.assertAlmostEqual(value, 2.0 * c.BERGIUS_FUEL_BONUS)

    def test_scarcity_makes_the_same_tech_worth_more(self):
        cheap = te.economy_gain("bergius_process", 1, prices(fuel=1.0), self.blib, self.income)
        dear = te.economy_gain("bergius_process", 1, prices(fuel=20.0), self.blib, self.income)
        self.assertGreater(dear, cheap)

    def test_a_percentage_tech_scales_with_income(self):
        small = te.economy_gain("resource_refining", 1, prices(), self.blib,
                                {"materials": 100, "manpower": 100, "fuel": 10})
        large = te.economy_gain("resource_refining", 1, prices(), self.blib,
                                {"materials": 50000, "manpower": 50000, "fuel": 5000})
        self.assertGreater(large, small)

    def test_the_first_building_of_a_chain_is_worth_its_whole_yield(self):
        """The first building earns its full fixture yield after the shared cost."""
        cheap = prices(materials=1.0, manpower=0.01)
        value = te.economy_gain("basic_factory", 1, cheap, self.blib, self.income)

        # Spelled out from the constants rather than by calling _build_cost,
        # so that zeroing the substituted cost is visible here. queries.py
        # charges 2x the base in materials and 1x in manpower.
        base = float(c.BASIC_FACTORY_BASE_COST_X)
        yield_per_turn = cheap["materials"] * self.blib["Basic Factory"]["prod_materials"]
        real_cost = cheap["materials"] * base * 2 + cheap["manpower"] * base
        self.assertAlmostEqual(value, yield_per_turn - real_cost / ai_tuning.AI_BUILDING_PAYBACK_TURNS)
        self.assertGreater(value, 0.0)

    def test_the_basic_factory_is_not_scored_as_free(self):
        """The shared cost rule replaces placeholder costs."""
        self.assertGreater(
            te._build_cost("Basic Factory", self.blib, prices()), 0.0)

    def test_factory_upgrade_value_accounts_for_researched_construction_costs(self):
        tree = {"fixture_cost": {"max_lvl": 1, "building_cost_modifiers": [
            {"building_families": ["Factory"], "increase": 0.25}]}}
        with patch.object(queries, "get_tech_tree", return_value=tree):
            base = te.economy_gain("factory", 2, prices(), self.blib, self.income)
            increased = te.economy_gain("factory", 2, prices(), self.blib, self.income,
                                        research={"fixture_cost": 1})
        self.assertAlmostEqual(base - increased,
                               self.blib["Factory Lvl 2"]["cost_materials"] * 0.25 / ai_tuning.AI_BUILDING_PAYBACK_TURNS)

    def test_an_upgrade_is_worth_only_what_it_adds(self):
        """The fixture's first upgrade costs more than its marginal yield."""
        value = te.economy_gain("factory", 1, prices(), self.blib, self.income)
        self.assertEqual(value, 0.0)

    def test_equal_fixture_marginal_yields_and_costs_have_equal_value(self):
        """Equal artificial upgrades must not earn credit for replaced output."""
        values = {lvl: te.economy_gain("factory", lvl, prices(), self.blib, self.income)
                  for lvl in (2, 8, 15, 25)}
        self.assertEqual(len(set(values.values())), 1, values)
        self.assertGreater(values[2], 0.0, "still worth having, just not more so")

    def test_unequal_fixture_upgrades_use_their_own_yields_and_costs(self):
        self.blib["Factory Lvl 3"].update(prod_materials=4500,
                                        cost_materials=300 * ai_tuning.AI_BUILDING_PAYBACK_TURNS)
        value = te.economy_gain("factory", 3, prices(), self.blib, self.income)
        self.assertAlmostEqual(value, 4500 - 2000 - 300)
        self.assertNotEqual(value, te.economy_gain("factory", 2, prices(), self.blib, self.income))

    def test_the_marginal_yield_is_the_difference_between_the_tiers(self):
        """Priced so the upgrade is worth having, the figure is the gap between
        the two levels and not the higher level's whole output."""
        cheap_build = prices(materials=1.0)
        value = te.economy_gain("factory", 8, cheap_build, self.blib, self.income)
        lvl8 = self.blib["Factory Lvl 8"]
        lvl7 = self.blib["Factory Lvl 7"]
        gain = (yield_value(lvl8, cheap_build) - yield_value(lvl7, cheap_build))
        cost = te._build_cost("Factory Lvl 8", self.blib, cheap_build) / ai_tuning.AI_BUILDING_PAYBACK_TURNS
        self.assertAlmostEqual(value, gain - cost)
        self.assertLess(value, yield_value(lvl8, cheap_build),
                        "must not be the absolute output")

    def test_fuel_refining_is_worth_something_when_fuel_is_scarce(self):
        """It carries no building, so the building branch scored a fifty-level
        tech at exactly zero for every AI in the game. It raises the ceiling on
        turning materials into fuel, which is worth having only when fuel costs
        more than the ten materials it takes to make."""
        scarce = te.economy_gain("fuel_refining", 1, prices(materials=1.0, fuel=100.0),
                                 self.blib, self.income)
        awash = te.economy_gain("fuel_refining", 1, prices(materials=1.0, fuel=1.0),
                                self.blib, self.income)
        self.assertGreater(scarce, 0.0)
        self.assertEqual(awash, 0.0, "converting at 10:1 into a glut is a loss")

    def test_fuel_refining_stops_paying_past_the_slider_ceiling(self):
        beyond = int(c.MAX_CONVERSION_SLIDER_VAL / c.FUEL_REFINING_CONVERSION_PER_LVL) + 1
        self.assertEqual(
            te.economy_gain("fuel_refining", beyond, prices(materials=1.0, fuel=100.0),
                            self.blib, self.income), 0.0)

    def test_a_military_tech_has_no_economic_value(self):
        self.assertEqual(
            te.economy_gain("medium_tank", 3, prices(), self.blib, self.income), 0.0)


class BuildingLeadTests(unittest.TestCase):
    """Research value follows completed buildings and the shared lead limit."""

    def setUp(self):
        self.blib = building_library()
        self.income = {"materials": 5000, "manpower": 5000, "fuel": 500}

    def provinces(self, *buildings):
        return [{"buildings": list(buildings)}]

    def test_built_levels_reports_the_highest_of_each_chain(self):
        provs = self.provinces("Factory Lvl 3") + self.provinces("Factory Lvl 7",
                                                                 "Recruitment Building Lvl 2")
        built = te.built_levels(provs, self.blib)
        self.assertEqual(built["factory"], 7)
        self.assertEqual(built["recruitment_buildings"], 2)

    def test_a_chain_nobody_has_started_is_absent(self):
        self.assertEqual(te.built_levels(self.provinces("Basic Factory"), self.blib),
                         {"basic_factory": 1})

    def test_unknown_buildings_are_ignored(self):
        self.assertEqual(te.built_levels(self.provinces("Pyramid"), self.blib), {})

    def test_the_next_level_up_is_still_worth_researching(self):
        built = {"factory": 7}
        self.assertGreater(
            te.economy_gain("factory", 8, prices(), self.blib, self.income, built), 0.0)

    def test_a_level_far_beyond_what_is_built_is_worth_nothing(self):
        built = {"factory": 1}
        self.assertEqual(
            te.economy_gain("factory", 9, prices(), self.blib, self.income, built), 0.0)

    def test_the_first_level_of_a_chain_is_always_allowed(self):
        """Nothing built means level 0, and one level of lead is granted."""
        self.assertEqual(
            te.economy_gain("factory", 1, prices(materials=0.05), self.blib, self.income, {}),
            te.economy_gain("factory", 1, prices(materials=0.05), self.blib, self.income))

    def test_the_second_level_is_gated_until_the_first_is_standing(self):
        gated = te.economy_gain("factory", 2, prices(), self.blib, self.income, {})
        ungated = te.economy_gain("factory", 2, prices(), self.blib, self.income,
                                  {"factory": 1})
        self.assertEqual(gated, 0.0)
        self.assertGreater(ungated, 0.0)

    def test_omitting_the_argument_applies_no_cap(self):
        """Mods and callers that cannot supply province state keep working."""
        self.assertGreater(
            te.economy_gain("factory", 25, prices(), self.blib, self.income), 0.0)


class UnitGainTests(unittest.TestCase):
    """Uses a synthetic library so a rebalance cannot break these."""

    LIBRARY = {
        "Musket I": {"attack": 100, "defense": 0, "health": 1000, "speed": 1,
                     "cost_materials": 500, "cost_manpower": 500, "cost_fuel": 0,
                     "production_time": 2, "naval_unit": False},
        "Musket II": {"attack": 400, "defense": 50, "health": 1600, "speed": 1,
                      "cost_materials": 520, "cost_manpower": 500, "cost_fuel": 0,
                      "production_time": 2, "naval_unit": False},
    }

    def test_a_tech_unlocking_a_better_unit_scores_above_one_that_unlocks_nothing(self):
        gains = te.UnitGains(["musket", "resource_refining"], {"musket": 1},
                             self.LIBRARY, ctx(), {"Musket I"})
        # Stub the unlock answer so this stays about valuation, not tech gating.
        gains._unlocks = {"musket": ("Musket II",), "resource_refining": ()}
        self.assertGreater(gains.gain("musket"), 0.0)
        self.assertEqual(gains.gain("resource_refining"), 0.0)

    def test_a_strictly_worse_unlock_is_worth_nothing(self):
        library = dict(self.LIBRARY)
        library["Musket II"] = dict(library["Musket II"], attack=1, health=10,
                                    cost_materials=99999)
        gains = te.UnitGains(["musket"], {"musket": 1}, library, ctx(), {"Musket I"})
        gains._unlocks = {"musket": ("Musket II",)}
        self.assertEqual(gains.gain("musket"), 0.0)

    def test_a_tech_that_only_unlocks_a_transport_is_worth_nothing(self):
        """The AI buys no transports, so it must not research them either."""
        hauler = {**self.LIBRARY["Musket II"], "air_role": "transport", "air_range_px": 1000}
        for capacity, positive in ((0, True), (100, False)):
            library = {**self.LIBRARY, "Hauler": {**hauler, "air_transport_capacity": capacity}}
            with self.subTest(capacity=capacity), patch.object(te, "units_unlocked_by", return_value=("Hauler",)):
                gains = te.UnitGains(["hauling"], {}, library, ctx(), {"Musket I"})
                self.assertEqual(gains.gain("hauling") > 0.0, positive)

    def test_training_is_valued_for_units_that_the_nation_builds(self):
        normal = self.LIBRARY["Musket I"]["production_time"]
        for family, turns, health, positive in (("Musket", normal - 1, 0, True), ("Musket", normal, 500, True),
                                                ("Musket", normal + 1, 0, False), ("Other", normal - 1, 500, False)):
            tree = {"training": {"max_lvl": 1, "unit_training": {"unit_families": [family], "turns": turns,
                                                                  "health": health}}}
            with self.subTest(family=family, turns=turns, health=health), patch.object(queries, "get_tech_tree", return_value=tree), \
                    patch.object(te, "units_unlocked_by", return_value=()):
                gains = te.UnitGains(["training"], {}, self.LIBRARY, ctx(), {"Musket I"})
                self.assertEqual(gains.gain("training") > 0.0, positive)

    def test_best_score_reports_what_we_can_already_field(self):
        gains = te.UnitGains([], {}, self.LIBRARY, ctx(), {"Musket I"})
        self.assertGreater(gains.best_score(), 0.0)

    def test_best_score_is_zero_with_nothing_buildable(self):
        gains = te.UnitGains([], {}, self.LIBRARY, ctx(), set())
        self.assertEqual(gains.best_score(), 0.0)


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.library = unit_library()
        self.blib = building_library()
        self.research = {"infantry_type": 30, "medium_tank": 3, "artillery": 6,
                         "factory": 7, "resource_refining": 29}
        self.current = set(ue.buildable_units(self.research, self.library))
        self.income = {"materials": 25000, "manpower": 11000, "fuel": 1500}

    def rank(self, available, year=1939):
        return te.rank_available(list(available), self.research, self.library,
                                 self.blib, ctx(), self.current, year, self.income)

    def test_ranking_is_stable_for_equal_value(self):
        """Two runs of the same question must not disagree."""
        available = [("medium_tank", 1945, 2400, False), ("artillery", 1940, 900, False),
                     ("factory", 1940, 1200, False)]
        self.assertEqual([e[0] for e in self.rank(available)],
                         [e[0] for e in self.rank(list(reversed(available)))])

    def test_a_tech_far_ahead_of_its_time_is_penalised(self):
        """research_processor halves progress per year early, so an off-schedule
        tech genuinely costs several times its sticker price."""
        on_time = self.rank([("medium_tank", 1939, 2400, False)])
        early = self.rank([("medium_tank", 1980, 2400, False)])
        self.assertEqual(len(on_time), len(early))

        available = [("medium_tank", 1939, 2400, False), ("artillery", 1990, 900, False)]
        self.assertEqual(self.rank(available)[0][0], "medium_tank")

    def test_an_empty_list_is_returned_unchanged(self):
        self.assertEqual(self.rank([]), [])


class CatchUpTests(unittest.TestCase):
    """Being behind schedule has to pull, not just being ahead push.

    get_research_multiplier is the rate research_processor actually charges, and
    it only ever punishes being early: everything historical comes back a flat
    1.0, whether the world has had it for one year or fifty. Nothing anywhere
    then pulled a lagging country back towards the rest of the world, which is
    saves/AI IS FAR BEHIND ON RESEARCH -- France in 1920 on infantry_type 12 and
    resource_refining 11 with whole families still at zero.
    """

    def setUp(self):
        self.library = unit_library()
        self.blib = building_library()
        self.research = {"infantry_type": 30, "medium_tank": 3, "artillery": 6,
                         "factory": 7, "resource_refining": 29}
        self.current = set(ue.buildable_units(self.research, self.library))
        self.income = {"materials": 25000, "manpower": 11000, "fuel": 1500}

    def rank(self, available, year=1939):
        return te.rank_available(list(available), self.research, self.library,
                                 self.blib, ctx(), self.current, year, self.income)

    def test_on_schedule_is_the_neutral_point(self):
        self.assertEqual(te.schedule_pressure(1939, 1939), 1.0)

    def test_early_still_costs_what_the_research_rate_charges(self):
        self.assertEqual(te.schedule_pressure(1939, 1941),
                         queries.get_research_multiplier(1939, 1941))

    def test_overdue_pulls_harder_the_longer_it_has_been_overdue(self):
        self.assertGreater(te.schedule_pressure(1939, 1930),
                           te.schedule_pressure(1939, 1935))
        self.assertGreater(te.schedule_pressure(1939, 1935), 1.0)

    def test_the_pull_is_capped_so_one_ancient_tech_cannot_drown_the_board(self):
        self.assertEqual(te.schedule_pressure(2010, 1900),
                         te.schedule_pressure(2010, 2010 - ai_tuning.AI_TECH_OVERDUE_CAP))

    def test_a_tie_goes_to_whatever_we_are_furthest_behind_on(self):
        """Whole families score exactly zero -- level 1 unlocks nothing better
        than we already field -- and the marginal read cannot separate them.
        Level 1 is also the gate on every level above it, so the tie has to be
        broken by something, and 'longest overdue' is the one that adds breadth.
        """
        available = [("cavalry", 1935, 900, False), ("armored_car", 1920, 900, False)]
        self.assertEqual([entry[0] for entry in self.rank(available)],
                         ["armored_car", "cavalry"])

    def test_a_tech_nobody_could_finish_sorts_behind_a_worthless_on_time_one(self):
        """Progress halves per year early, so past the horizon the thing costs
        hundreds of times its sticker price and is not a real option."""
        available = [("medium_tank", 1939, 2400, False), ("artillery", 1990, 900, False)]
        self.assertEqual(self.rank(available)[0][0], "medium_tank")

    def test_but_it_is_still_offered_when_it_is_all_there_is(self):
        self.assertEqual(len(self.rank([("artillery", 1990, 900, False)])), 1)


class QueueFillTests(unittest.TestCase):
    """The slot reservation that stops economy taking the whole tree forever."""

    def setUp(self):
        self.library = unit_library()
        self.tree = {key: {"cost": cost, "max_lvl": 50, "req": {}}
                     for key, cost in (("factory", 1200), ("recruitment_buildings", 1200),
                                       ("resource_refining", 900), ("medium_tank", 2400))}
        self.enterContext(patch.object(queries, "get_tech_tree", return_value=self.tree))
        self.research = {"infantry_type": 30, "medium_tank": 3, "factory": 7}

    def fill(self, queue, ranked, *, progress=None):
        from map_logic.ai import ai_research

        country = {"research_queue": queue, "research": self.research, "research_progress": progress or {}}
        ai_research._fill_queue(country, ranked, self.library, self.tree)
        return country

    def ranked(self):
        # Economic techs first, as raw value genuinely orders them.
        return [("factory", 1940, 1200, False),
                ("recruitment_buildings", 1940, 1200, False),
                ("resource_refining", 1940, 900, False),
                ("medium_tank", 1945, 2400, False)]

    def test_at_least_one_slot_goes_to_something_that_unlocks_a_unit(self):
        queue = self.fill([], self.ranked())["research_queue"]
        self.assertEqual(len(queue), c.RESEARCH_SLOTS)
        self.assertTrue(
            any(te.units_unlocked_by(q["tech_name"], self.research, self.library)
                for q in queue),
            "every slot went to economy, which is how the AI stopped modernising")

    def test_the_best_economy_techs_still_get_the_other_slots(self):
        queue = self.fill([], self.ranked())["research_queue"]
        self.assertIn("factory", [q["tech_name"] for q in queue])

    def test_selected_paused_project_keeps_its_remaining_points(self):
        country = self.fill([], self.ranked(), progress={"factory": 37})
        project = next(q for q in country["research_queue"] if q["tech_name"] == "factory")
        self.assertEqual(project["points_remaining"], 37)
        self.assertNotIn("factory", country["research_progress"])

    def test_a_queue_that_already_has_a_military_tech_is_left_to_value(self):
        queue = [{"tech_name": "medium_tank", "points_remaining": 2400}]
        ranked = [e for e in self.ranked() if e[0] != "medium_tank"]
        # The remaining slots take the best-valued techs in order.
        expected = [entry[0] for entry in ranked][:c.RESEARCH_SLOTS - 1]
        queue = self.fill(queue, ranked)["research_queue"]
        self.assertEqual([q["tech_name"] for q in queue][1:], expected)

    def test_it_does_not_hang_when_nothing_unlocks_a_unit(self):
        economy_only = [e for e in self.ranked() if e[0] != "medium_tank"]
        expected = min(len(economy_only), c.RESEARCH_SLOTS)
        queue = self.fill([], economy_only)["research_queue"]
        self.assertEqual(len(queue), expected)

    def test_a_full_queue_is_left_alone(self):
        queue = [{"tech_name": "factory", "points_remaining": 1}] * c.RESEARCH_SLOTS
        self.assertIs(self.fill(queue, self.ranked())["research_queue"], queue)


if __name__ == "__main__":
    unittest.main()

"""Covers the stat-derived replacement for the AI's hardcoded unit lists.

Deliberately built on a synthetic six-unit library, so
that rebalancing unit_data.json -- which is exactly the thing this module exists
to react to -- cannot break these tests. What is asserted here is the shape of
the reasoning: fuel a nation hasn't got makes fuel units worthless, build time
discounts value, defense pays off super-linearly but finitely, and a role that
is already saturated stops winning.
"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch


import data.constants as c
from map_logic.ai import ai_tuning
from map_logic.ai import ai_unit_eval as ue
from map_logic.ai import ai_world


def unit(attack=100, defense=0, health=1000, speed=1, mat=500, man=1000, fuel=0,
         time=2, naval=False, **extra):
    stats = {"attack": attack, "defense": defense, "health": health, "speed": speed,
             "cost_materials": mat, "cost_manpower": man, "cost_fuel": fuel,
             "production_time": time, "naval_unit": naval}
    stats.update(extra)
    return stats


#: Six units spanning the decisions the evaluator has to get right.
LIBRARY = {
    "Rifles":     unit(attack=100, defense=0, health=1000, mat=500, man=1000, time=2),
    "Bunkers":    unit(attack=40, defense=120, health=1200, mat=700, man=900, time=3),
    "Tanks":      unit(attack=2400, defense=150, health=2500, mat=9000, man=1000,
                       fuel=200, time=6),
    "Guns":       unit(attack=50, defense=0, health=100, mat=2000, man=500, time=3,
                       bombard_attack=400, bombard_range=1),
    "Ships":      unit(attack=400, defense=100, health=400, mat=20000, man=2000,
                       fuel=500, time=10, naval=True),
    "Slowpokes":  unit(attack=2400, defense=150, health=2500, mat=9000, man=1000,
                       fuel=200, time=30),
}


#: Two units rigged to differ in exactly one thing: what they absorb.
#: Against a volley of 2000 over a stack of 5 the share is 400, so Paper's bite
#: is 400 and Plated's is the AI_MIN_DAMAGE_FRACTION floor of 40 -- ten times
#: less. Giving Plated a tenth of the health therefore makes their durability
#: identical, and their attack is equal, so any remaining gap in `combat` is the
#: dilution term alone and can be asserted exactly.
SOAK_PAIR = {
    "Paper":  unit(attack=100, defense=0, health=1000),
    "Plated": unit(attack=100, defense=400, health=100),
}


def econ(materials=10000, manpower=10000, fuel=1000,
         upkeep_mat=0, upkeep_man=0, upkeep_fuel=0):
    return {"total_inc": {"materials": materials, "manpower": manpower, "fuel": fuel},
            "upkeep": {"materials": upkeep_mat, "manpower": upkeep_man, "fuel": upkeep_fuel}}


def stock(materials=50000, manpower=50000, fuel=5000):
    return {"materials": materials, "manpower": manpower, "fuel": fuel}


def context(prices=None, volley=2000.0, stack=5.0, enemy_def=0.0, enemy_stack=5.0,
            frontline=4.0, coast=0.0, budget=None):
    prices = prices or ue.resource_prices(econ(), stock())
    if budget is None:
        budget = ue.spending_budget(econ(), stock(), prices)
    return ue.context(prices, volley=volley, stack=stack, enemy_def=enemy_def,
                      enemy_stack=enemy_stack, frontline=frontline, coast=coast,
                      budget=budget)


def scores(ctx=None, library=None):
    ctx = ctx or context()
    library = library or LIBRARY
    return ue.evaluate(list(library), library, ctx)


class PricingTests(unittest.TestCase):
    """Scarcity pricing is what replaces the old fuel_shortage boolean."""

    def test_a_resource_with_no_income_and_no_stock_hits_the_cap(self):
        prices = ue.resource_prices(econ(fuel=0), stock(fuel=0))
        self.assertAlmostEqual(prices["fuel"], 1.0 / ai_tuning.AI_MIN_RESOURCE_SLACK)

    def test_a_plentiful_resource_is_cheap(self):
        prices = ue.resource_prices(econ(), stock())
        self.assertLess(prices["materials"], prices["fuel"] * 10)
        self.assertGreater(prices["materials"], 0)

    def test_scarcity_is_monotonic_in_income(self):
        rich = ue.resource_prices(econ(fuel=10000), stock(fuel=100000))["fuel"]
        poor = ue.resource_prices(econ(fuel=10), stock(fuel=10))["fuel"]
        self.assertGreater(poor, rich)

    def test_upkeep_already_committed_makes_a_resource_dearer(self):
        free = ue.resource_prices(econ(materials=10000, upkeep_mat=0), stock())["materials"]
        spent = ue.resource_prices(econ(materials=10000, upkeep_mat=9999), stock())["materials"]
        self.assertGreater(spent, free)

    def test_a_nation_with_no_fuel_will_not_buy_fuel_units_at_any_stockpile(self):
        """The whole point: no boolean, no special case, just price."""
        dry = context(prices=ue.resource_prices(econ(fuel=0), stock(fuel=0)))
        values = scores(dry)
        land = [v for v in values.values() if not v.naval]
        best = max(land, key=lambda v: v.score)
        self.assertEqual(best.stats["cost_fuel"], 0,
                         f"picked a fuel unit ({best.name}) with no fuel economy")


class ValuationTests(unittest.TestCase):
    def test_build_time_discounts_value(self):
        """Tanks and Slowpokes are identical apart from production_time."""
        values = scores()
        self.assertGreater(values["Tanks"].score, values["Slowpokes"].score)

    def test_defense_pays_off_but_stays_finite(self):
        """Flat per-hit subtraction against a diluted share means defense is worth
        a lot; AI_MIN_DAMAGE_FRACTION is what stops it being worth infinity.

        Volley 2000 over a stack of 5 is a 400 share, so the floor bites at
        400 * AI_MIN_DAMAGE_FRACTION = 40 damage however much defense is piled on.
        """
        library = {"Thin": unit(defense=0, health=1000),
                   "Thick": unit(defense=200, health=1000),
                   "Immune": unit(defense=100000, health=1000)}
        values = ue.evaluate(list(library), library, context(volley=2000.0, stack=5.0))
        self.assertAlmostEqual(values["Thin"].durability, 1000 / 400)
        self.assertAlmostEqual(values["Thick"].durability, 1000 / 200)
        self.assertAlmostEqual(values["Immune"].durability, 1000 / 40,
                               msg="the floor, not infinity")

    def test_the_damage_floor_caps_what_defense_can_buy(self):
        """Two units either side of the floor score the same, which is the
        deliberate ceiling on how far stacking defense can go."""
        library = {"Tough": unit(defense=380, health=1000),
                   "Absurd": unit(defense=999999, health=1000)}
        values = ue.evaluate(list(library), library, context(volley=2000.0, stack=5.0))
        self.assertEqual(values["Tough"].durability, values["Absurd"].durability)

    def test_a_zero_defense_body_earns_no_dilution_credit(self):
        """apply_group_damage deals sum(max(0, volley/N - defense)). At defense 0
        that is exactly `volley` however many bodies share it, so splitting into
        more of them absorbs nothing and must be worth nothing.

        This used to be a flat bonus every unit collected, which made the
        cheapest body in the game the best buy for any nation whose manpower was
        cheap -- the reason the USA filled its queues with militia.
        """
        values = ue.evaluate(list(SOAK_PAIR), SOAK_PAIR, context(volley=2000.0, stack=5.0))
        paper = values["Paper"]
        # Durability counts once against the mean of the units on offer.
        self.assertAlmostEqual(paper.combat - paper.offense - 1.0, 0.0)

    def test_defense_still_earns_dilution_credit(self):
        """The term is scaled, not deleted: armour that actually absorbs a hit
        is still worth something purely for being an extra body."""
        values = ue.evaluate(list(SOAK_PAIR), SOAK_PAIR, context(volley=2000.0, stack=5.0))
        # The pair is built to have identical offense and identical durability,
        # so the whole gap between them is the dilution term -- and Plated's
        # defense covers the entire incoming share, so it earns the full weight.
        gap = values["Plated"].combat - values["Paper"].combat
        self.assertAlmostEqual(gap, ai_tuning.AI_W_SOAK)

    def test_a_cheap_body_does_not_beat_a_better_one_of_the_same_role(self):
        """The militia case, in miniature: same manpower, a third of the
        materials, and half of everything that matters in a fight. Cheapness
        must not make up for it."""
        library = {"Militia": unit(attack=110, defense=0, health=1100,
                                   mat=300, man=1000, time=1),
                   "Regulars": unit(attack=410, defense=0, health=2550,
                                    mat=655, man=1000, time=2)}
        # A nation whose manpower is far cheaper than its materials -- exactly
        # the price ratio that used to flip this the wrong way.
        prices = {"manpower": 2.5, "materials": 15.0, "fuel": 15.0}
        values = ue.evaluate(list(library), library, context(prices=prices))
        self.assertGreater(values["Regulars"].score, values["Militia"].score)

    def test_a_heavier_volley_makes_everything_less_durable(self):
        light = ue.evaluate(list(LIBRARY), LIBRARY, context(volley=500.0))
        heavy = ue.evaluate(list(LIBRARY), LIBRARY, context(volley=50000.0))
        self.assertGreater(light["Rifles"].durability, heavy["Rifles"].durability)

    def test_a_bigger_stack_dilutes_the_volley(self):
        alone = ue.evaluate(list(LIBRARY), LIBRARY, context(stack=1.0))
        crowd = ue.evaluate(list(LIBRARY), LIBRARY, context(stack=20.0))
        self.assertGreater(crowd["Rifles"].durability, alone["Rifles"].durability)

    def test_an_empty_candidate_set_is_handled(self):
        self.assertEqual(ue.evaluate([], LIBRARY, context()), {})

    def test_unknown_names_are_skipped_rather_than_raising(self):
        self.assertEqual(list(ue.evaluate(["Nonexistent"], LIBRARY, context())), [])


class AircraftValuationTests(unittest.TestCase):
    def setUp(self):
        self.library = {
            "Aster": unit(attack=100, defense=0, health=1000, mat=1000, man=100,
                          air_role="aircraft", air_attack_multiplier=12),
            "Dahlia": unit(attack=600, defense=0, health=1000, mat=1000, man=100,
                           air_role="aircraft"),
        }

    def test_no_enemy_aircraft_means_no_credit_for_an_interception_bonus(self):
        values = scores(context(), self.library)
        self.assertGreater(values["Dahlia"].score, values["Aster"].score)
        unchanged = dict(self.library, Aster=dict(self.library["Aster"], air_attack_multiplier=100))
        self.assertEqual(scores(context(), unchanged)["Aster"].score, values["Aster"].score)

    def test_air_threat_changes_the_best_purchase_without_unit_name_preferences(self):
        ctx = context()._replace(air_pressure=1.0)
        values = scores(ctx, self.library)
        self.assertGreater(values["Aster"].score, values["Dahlia"].score)
        targets = ue.role_targets(ctx, 0, values)
        self.assertEqual(ue.pick_next(values, {}, targets)[0].name, "Aster")
        values = scores(context(), self.library)
        self.assertEqual(ue.pick_next(values, {}, targets)[0].name, "Dahlia")

    def test_interception_bonus_applies_before_aircraft_defense(self):
        ctx = context(enemy_def=200)._replace(air_pressure=1.0, air_enemy_def=200)
        values = scores(ctx, self.library)
        self.assertGreater(values["Aster"].combat, values["Dahlia"].combat)

    def test_return_fire_leaves_out_the_tanks_in_the_front_rank(self):
        library = dict(self.library, **{"Light Tank I": dict(LIBRARY["Rifles"]), "Rifles": LIBRARY["Rifles"]})

        def fire(*names):
            province = {"id": 1, "owner": "B", "units": [
                dict(library[name], type=name, owner="B") for name in names]}
            world = SimpleNamespace(
                nation_data={"A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]}},
                border_tiles={frozenset(("A", "B")): [1]}, id_to_province={1: province})
            return ue.air_return_fire(world, "A", library)

        self.assertEqual(fire("Light Tank I"), 0)
        self.assertEqual(fire("Light Tank I", "Rifles"), fire("Rifles"))
        self.assertGreater(fire("Rifles"), 0)
        self.assertIsNone(fire())

    def test_only_fire_that_reaches_aircraft_wears_them_down(self):
        """A front of tanks cannot shoot back at a strike, however hard it hits ground units."""
        library = dict(self.library, Rifles=LIBRARY["Rifles"])
        exposed = scores(context(), library)
        safe = scores(context()._replace(air_volley=0.0), library)
        self.assertGreater(safe["Dahlia"].durability, exposed["Dahlia"].durability)
        self.assertEqual(safe["Rifles"].durability, exposed["Rifles"].durability)
        self.assertEqual(scores(context()._replace(air_volley=context().volley), library), exposed)

    def threat_world(self, fog_of_war):
        """A real turn snapshot: the profile reads its cached fog view.

        The view is cached for the whole turn, as in play, so each fog setting
        needs its own world.
        """
        nations = {"A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]},
                   "C": {"at_war_with": []}}
        province = {"id": 1, "owner": "B", "neighbors": [], "units": [
            dict(self.library["Dahlia"], type="Dahlia", owner="B")]}
        return ai_world.AIWorld({1: province}, nations, {1: province},
                                scenario_settings={"fog_of_war": fog_of_war})

    def test_visible_air_threat_falls_as_owned_and_queued_cover_increases(self):
        world = self.threat_world(fog_of_war=False)
        before = ue.air_threat_profile(world, "A", self.library)[0]
        home = {"id": 2, "owner": "A", "neighbors": [], "units": [
            dict(self.library["Aster"], type="Aster", owner="A")]}
        world.map_data[2] = world.id_to_province[2] = home
        standing = ue.air_threat_profile(world, "A", self.library)[0]
        home["unit_queue"] = [{"unit_type": "Aster"}]
        queued = ue.air_threat_profile(world, "A", self.library)[0]
        self.assertGreater(before, standing)
        self.assertGreater(standing, queued)

    def test_hidden_neutral_and_immune_aircraft_do_not_create_interception_demand(self):
        from data import queries
        fogged = self.threat_world(fog_of_war=True)
        with patch.object(queries, "get_visible_provinces", return_value=(set(), set())):
            self.assertEqual(ue.air_threat_profile(fogged, "A", self.library)[0], 0)
        world = self.threat_world(fog_of_war=False)
        self.assertGreater(ue.air_threat_profile(world, "A", self.library)[0], 0)
        world.map_data[1]["units"][0]["owner"] = "C"
        self.assertEqual(ue.air_threat_profile(world, "A", self.library)[0], 0)
        world.map_data[1]["units"][0]["owner"] = "B"
        library = dict(self.library, Dahlia=dict(self.library["Dahlia"], air_interception_immune=True))
        self.assertEqual(ue.air_threat_profile(world, "A", library)[0], 0)

    def test_air_threat_reads_the_turn_snapshot_fog_view(self):
        world = self.threat_world(fog_of_war=True)
        with patch.object(world, "visible_provinces", return_value={1}) as view:
            self.assertGreater(ue.air_threat_profile(world, "A", self.library)[0], 0)
        view.assert_called_once_with("A")


class RoleTests(unittest.TestCase):
    def test_roles_come_from_stats_not_names(self):
        values = scores()
        self.assertEqual(values["Guns"].role, ue.ROLE_BOMBARD)
        self.assertEqual(values["Ships"].role, ue.ROLE_NAVAL)
        self.assertEqual(values["Tanks"].role, ue.ROLE_ASSAULT)
        self.assertEqual(values["Bunkers"].role, ue.ROLE_LINE)

    def test_missiles_fill_their_own_role_and_not_the_plane_target(self):
        """A stock of one-use weapons must not read as an air force already in service."""
        library = {**LIBRARY, "Bomber": unit(attack=600, air_role="bomber"),
                   "Rocket": unit(attack=600, air_role="strike", air_consumable=True)}
        ctx = context()
        values = ue.evaluate(list(library), library, ctx)
        self.assertEqual(values["Bomber"].role, ue.ROLE_AIR)
        self.assertEqual(values["Rocket"].role, ue.ROLE_MISSILE)
        targets = ue.role_targets(ctx, 0, values)
        self.assertGreater(targets[ue.ROLE_MISSILE], 0)
        have = {values["Rocket"].role: 10 * targets[ue.ROLE_MISSILE]}
        self.assertEqual(ue.marginal_score(values["Bomber"], have, targets), ue.marginal_score(values["Bomber"], {}, targets))
        self.assertLess(ue.marginal_score(values["Rocket"], have, targets), ue.marginal_score(values["Rocket"], {}, targets))

    def test_transports_are_valued_but_never_purchasable(self):
        """Owned transports still need a role, so only the shopping list drops them."""
        library = {**LIBRARY, "Hauler": unit(attack=0, air_role="transport", air_range_px=100, air_transport_capacity=3)}
        values = ue.evaluate(list(library), library, context())
        self.assertEqual(values["Hauler"].role, ue.ROLE_TRANSPORT)
        self.assertEqual(ue.purchasable(values).keys(), LIBRARY.keys())

    def test_renaming_a_unit_does_not_change_its_role(self):
        """A role comes from unit data; nothing here reads the name."""
        library = {"Daffodil": LIBRARY["Tanks"], "Panzer VIII": LIBRARY["Bunkers"]}
        values = ue.evaluate(list(library), library, context())
        self.assertEqual(values["Daffodil"].role, ue.ROLE_ASSAULT)
        self.assertEqual(values["Panzer VIII"].role, ue.ROLE_LINE)

    def test_a_naval_bombard_unit_counts_as_naval(self):
        """Carriers bombard, but they still have to be built on a coast."""
        library = {"Carrier": unit(naval=True, bombard_attack=300, bombard_range=2)}
        values = ue.evaluate(list(library), library, context())
        self.assertEqual(values["Carrier"].role, ue.ROLE_NAVAL)

    def test_bombard_range_increases_value(self):
        library = {"Short": unit(bombard_attack=400, bombard_range=1),
                   "Long": unit(bombard_attack=400, bombard_range=3)}
        values = ue.evaluate(list(library), library, context())
        self.assertGreater(values["Long"].combat, values["Short"].combat)


class CompositionTests(unittest.TestCase):
    def test_assault_target_is_a_lane_s_front_rank(self):
        """Only a lane's front rank fires, so that is exactly how many assault
        units a frontline tile is worth."""
        targets = ue.role_targets(context(frontline=4.0), naval_need=0)
        self.assertEqual(targets[ue.ROLE_ASSAULT], c.LANE_SLOTS_TYPICAL * 4.0)

    def test_depth_is_capped_at_the_relief_rank(self):
        """New under lanes. A body past the relief rank cannot reach a front
        slot before the tile resolves, and absorbs nothing at all while it
        waits, so it is pure waste rather than merely diminishing value."""
        targets = ue.role_targets(context(frontline=4.0), naval_need=0)
        self.assertLessEqual(
            targets[ue.ROLE_LINE],
            c.LANE_SLOTS_TYPICAL * 4.0 * (c.AI_RESERVE_DEPTH - 1.0))

    def test_a_landlocked_nation_wants_no_navy(self):
        targets = ue.role_targets(context(), naval_need=0)
        self.assertEqual(targets[ue.ROLE_NAVAL], 0.0)

    def test_depth_is_targeted_by_spend_so_cheap_bodies_get_more_slots(self):
        """A count-based depth target commits nearly the whole budget to armour
        without anyone choosing that, because a tank costs many infantry. Pricing
        the target keeps the split intact whatever the units cost."""
        values = scores()
        targets = ue.role_targets(context(frontline=6.0), naval_need=0, values=values)
        self.assertGreater(targets[ue.ROLE_LINE], targets[ue.ROLE_ASSAULT],
                           "cheap bodies must earn more slots than expensive hitters")

    def test_making_bodies_dearer_shrinks_how_many_are_wanted(self):
        cheap = {"Hitter": LIBRARY["Tanks"], "Body": unit(mat=500, man=500)}
        dear = {"Hitter": LIBRARY["Tanks"], "Body": unit(mat=8000, man=8000)}
        ctx = context(frontline=6.0)
        cheap_target = ue.role_targets(
            ctx, 0, ue.evaluate(list(cheap), cheap, ctx))[ue.ROLE_LINE]
        dear_target = ue.role_targets(
            ctx, 0, ue.evaluate(list(dear), dear, ctx))[ue.ROLE_LINE]
        self.assertGreater(cheap_target, dear_target)

    def test_the_army_a_nation_has_counts_toward_what_it_wants(self):
        """Targets are compared with the whole army, so they must cover it."""
        values = scores()
        ctx = context(frontline=1000.0)
        spending = ue.role_targets(ctx, 0, values)
        whole = ue.role_targets(ctx, 0, values, owned_pain=ctx.budget)
        for role in (ue.ROLE_ASSAULT, ue.ROLE_LINE):
            self.assertAlmostEqual(whole[role], 2 * spending[role])

    def test_targets_still_work_before_a_valuation_exists(self):
        targets = ue.role_targets(context(frontline=6.0), naval_need=0)
        self.assertGreater(targets[ue.ROLE_LINE], 0)

    def test_a_saturated_role_stops_winning(self):
        values = scores()
        targets = ue.role_targets(context(frontline=4.0), naval_need=0)
        empty = ue.marginal_score(values["Tanks"], {}, targets)
        full = ue.marginal_score(values["Tanks"], {ue.ROLE_ASSAULT: targets[ue.ROLE_ASSAULT]}, targets)
        self.assertLess(full, empty)
        self.assertAlmostEqual(full, empty * ai_tuning.AI_ROLE_DIMINISH)

    def test_picking_repeatedly_produces_a_mixed_army(self):
        """The old loop bought one tank per infantry by arithmetic. This one has
        no ratio in it at all -- the mix falls out of saturation."""
        values = scores()
        targets = ue.role_targets(context(frontline=4.0), naval_need=0)
        have = {}
        for _ in range(40):
            pick, _m = ue.pick_next(values, have, targets)
            have[pick.role] = have.get(pick.role, 0) + 1
        self.assertGreaterEqual(len(have), 2, f"army was all one role: {have}")
        self.assertIn(ue.ROLE_ASSAULT, have)

    def test_a_role_with_no_target_is_never_picked(self):
        values = scores()
        targets = ue.role_targets(context(frontline=4.0), naval_need=0)
        have = {}
        for _ in range(30):
            pick, _m = ue.pick_next(values, have, targets)
            have[pick.role] = have.get(pick.role, 0) + 1
        self.assertNotIn(ue.ROLE_NAVAL, have, "built a navy with no coastline")

    def test_affordability_filters_the_choice(self):
        values = scores()
        targets = ue.role_targets(context(), naval_need=0)
        pick, _m = ue.pick_next(values, {}, targets, affordable={"Rifles"})
        self.assertEqual(pick.name, "Rifles")

    def test_nothing_affordable_means_no_pick(self):
        values = scores()
        targets = ue.role_targets(context(), naval_need=0)
        pick, marginal = ue.pick_next(values, {}, targets, affordable=set())
        self.assertIsNone(pick)
        self.assertEqual(marginal, 0.0)

    def test_best_by_role_ignores_what_is_already_built(self):
        values = scores()
        self.assertEqual(ue.best_by_role(values, ue.ROLE_NAVAL), "Ships")
        self.assertIsNone(ue.best_by_role({}, ue.ROLE_ASSAULT))


class BuildableTests(unittest.TestCase):
    """Controlled families test gating and caches without current research settings."""

    def setUp(self):
        self.library = {f"{base} {c.ROMAN_NUMERALS[level]}": unit()
                        for base in ("Test Ship", "Test Tank") for level in (1, 2, 3)}

    def test_only_the_top_tier_of_each_family_is_offered(self):
        from data import queries
        library = self.library
        research = {"test_ship": 2, "test_tank": 3}
        names = ue.buildable_units(research, library)

        ships = [n for n in names if queries.get_base_unit_name(n) == "Test Ship"]
        self.assertEqual(ships, ["Test Ship II"])

    def test_nothing_researched_yields_nothing_or_only_free_units(self):
        from data import queries
        library = self.library
        for name in ue.buildable_units({}, library):
            self.assertTrue(queries.is_unit_unlocked(name, {}), name)

    def test_the_same_research_is_only_worked_out_once(self):
        """Distinct research states stay cached when earlier states are queried again.

        Repeated identical questions cannot detect caches that are cleared on each call.
        """
        library = self.library
        a = {"test_ship": 2, "test_tank": 2}
        b = {"test_ship": 2, "test_tank": 3}

        ue._BUILDABLE_CACHE.clear()
        first = ue.buildable_units(a, library)
        ue.buildable_units(b, library)
        again = ue.buildable_units(dict(a), library)

        self.assertEqual(first, again)
        self.assertEqual(len(ue._BUILDABLE_CACHE), 2,
                         "both questions must still be remembered")

    def test_the_cache_survives_repeated_calls(self):
        """Directly pins the bug above: the library check compared id() values
        with `is not`, and large ints are not interned, so it was always true."""
        library = self.library
        ue._BUILDABLE_CACHE.clear()
        for level in range(1, 6):
            ue.buildable_units({"test_tank": level}, library)
        self.assertEqual(len(ue._BUILDABLE_CACHE), 5)

    def test_different_research_gets_a_different_answer(self):
        library = self.library
        few = ue.buildable_units({"test_ship": 1}, library)
        many = ue.buildable_units({"test_ship": 1, "test_tank": 3}, library)
        self.assertNotEqual(few, many)

    def test_swapping_the_library_invalidates_the_cache(self):
        """A mod replacing unit_data must not be answered from the old library."""
        research = {"test_ship": 1}
        library = self.library
        ue.buildable_units(research, library)
        substitute = dict(LIBRARY)
        self.assertNotEqual(ue.buildable_units(research, substitute),
                            ue.buildable_units(research, library))

    def test_the_candidate_set_has_one_entry_per_unlocked_family(self):
        """Tiers collapse into one candidate for each unlocked fixture family."""
        library = self.library
        research = {"test_ship": 3, "test_tank": 3}
        self.assertCountEqual(ue.buildable_units(research, library),
                              ["Test Ship III", "Test Tank III"])


class EffectiveAttackTests(unittest.TestCase):
    """Attack is not worth its face value: defense is subtracted flat per hit."""

    def test_an_attack_too_weak_to_beat_enemy_defense_lands_nothing(self):
        """Which is precisely why an army of cheap bodies loses to armour, and
        the thing the old preference lists could not express at all."""
        ctx = context(enemy_def=500.0, enemy_stack=5.0)
        self.assertEqual(ue.effective_attack(100.0, ctx), 0.0)

    def test_a_strong_enough_attack_gets_most_of_itself_through(self):
        ctx = context(enemy_def=200.0, enemy_stack=5.0)
        self.assertGreater(ue.effective_attack(3600.0, ctx), 3000.0)

    def test_it_is_measured_for_a_full_firing_line_not_a_lone_unit(self):
        """One unit's attack rarely clears a defense value alone; five of them
        routinely do. Scoring solo would write off every light unit in the game."""
        ctx = context(enemy_def=300.0, enemy_stack=5.0)
        self.assertGreater(ue.effective_attack(400.0, ctx), 0.0)

    def test_an_undefended_enemy_takes_the_full_attack(self):
        ctx = context(enemy_def=0.0, enemy_stack=7.0)
        self.assertAlmostEqual(ue.effective_attack(250.0, ctx), 250.0)

    def test_facing_armour_shifts_the_choice_toward_hitters(self):
        soft = scores(context(enemy_def=0.0))
        armoured = scores(context(enemy_def=300.0))
        soft_gap = soft["Tanks"].score / soft["Rifles"].score
        armoured_gap = armoured["Tanks"].score / armoured["Rifles"].score
        self.assertGreater(armoured_gap, soft_gap)


class ThreatProfileTests(unittest.TestCase):
    def test_enemy_front_and_volley_use_border_terrain(self):
        from map_logic.system32 import combat_rules
        from tests.combat_fixtures import StubBattleMap, unit

        screen = StubBattleMap()
        screen.add_nation("A", at_war_with=["B"])
        screen.add_nation("B", at_war_with=["A"])
        prov = screen.add_province(
            "p1", "A", units=[unit("B", attack=10)
                              for _ in range(c.COMBAT_WIDTH * 3)])
        world = SimpleNamespace(
            nation_data=screen.world.nation_data,
            border_tiles={frozenset(("A", "B")): {"p1"}},
            id_to_province=screen.world.id_to_province)
        for terrain in ("mountain", "plains", "hills"):
            with self.subTest(terrain=terrain):
                prov["terrain"] = terrain
                slots = combat_rules.lane_slots(
                    1, combat_rules.combat_width_for_terrain(terrain))
                self.assertEqual(ue.threat_profile(world, "A", LIBRARY, []),
                                 (10.0 * slots, 0.0, slots))

    def test_peacetime_falls_back_to_what_it_could_face(self):
        """Not zero -- a zero volley makes every unit immortal and defense free."""
        volley, enemy_def, enemy_stack = ue.threat_profile(
            None, "Avaria", LIBRARY, list(LIBRARY))
        self.assertGreater(volley, 1.0)
        self.assertGreater(enemy_def, 0.0)
        self.assertGreaterEqual(enemy_stack, 1.0)

    def test_wartime_measures_the_actual_enemy_on_the_border(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "fx", os.path.join(os.path.dirname(__file__), "test_ai_world.py"))
        fx = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fx)
        world, _map_data, _nd, _idp = fx.build_world()

        volley, enemy_def, enemy_stack = ue.threat_profile(
            world, "Avaria", LIBRARY, list(LIBRARY))
        self.assertGreater(volley, 1.0)
        self.assertGreaterEqual(enemy_stack, 1.0)


class SlotQualityTests(unittest.TestCase):
    """A battle seats a few units a side, so an assault slot is worth filling well.

    "Heavy" is "Light" scaled by ten in every stat and every cost, so the two
    are worth exactly the same per unit of cost. Before the front-slot factor
    they scored equally and the cheaper one won the tie in practice; saves/runv3
    bought one tank in 190 ground units over ten turns.
    """

    LIBRARY = {
        "Light": unit(attack=1000, health=100, mat=500, man=100, fuel=10, time=2),
        "Heavy": unit(attack=10000, health=1000, mat=5000, man=1000, fuel=100, time=2),
        "Bunkers": unit(attack=40, defense=120, health=1200, mat=700, man=900, time=2),
    }

    def values(self, exponent=None):
        from unittest.mock import patch
        exponent = ai_tuning.AI_SLOT_QUALITY_EXPONENT if exponent is None else exponent
        with patch.object(ai_tuning, "AI_SLOT_QUALITY_EXPONENT", exponent):
            return scores(library=self.LIBRARY)

    def test_the_fixture_is_two_assault_units_of_equal_value_per_cost(self):
        flat = self.values(exponent=0)
        self.assertEqual(flat["Light"].role, ue.ROLE_ASSAULT)
        self.assertEqual(flat["Heavy"].role, ue.ROLE_ASSAULT)
        self.assertAlmostEqual(flat["Heavy"].score, flat["Light"].score)

    def test_the_stronger_unit_wins_the_slot(self):
        values = self.values(exponent=1.0)
        self.assertGreater(values["Heavy"].score, values["Light"].score)

    def test_other_roles_are_left_alone(self):
        flat, weighted = self.values(exponent=0), self.values(exponent=1.0)
        self.assertNotEqual(weighted["Bunkers"].role, ue.ROLE_ASSAULT)
        self.assertEqual(weighted["Bunkers"].score, flat["Bunkers"].score)
        self.assertEqual((weighted["Bunkers"].quality, weighted["Bunkers"].weight), (1.0, 1.0))

    def test_an_assault_unit_fills_its_role_by_firepower(self):
        values = self.values(exponent=1.0)
        self.assertAlmostEqual(values["Heavy"].weight / values["Light"].weight,
                               values["Heavy"].combat / values["Light"].combat)

    def test_many_weak_units_leave_room_for_a_strong_one(self):
        values = self.values(exponent=1.0)
        targets = {ue.ROLE_ASSAULT: 5.0}
        weak_army = {ue.ROLE_ASSAULT: 5 * values["Light"].weight}
        self.assertLess(weak_army[ue.ROLE_ASSAULT], targets[ue.ROLE_ASSAULT])
        self.assertGreater(ue.marginal_score(values["Heavy"], weak_army, targets),
                           ue.marginal_score(values["Heavy"], {ue.ROLE_ASSAULT: 5}, targets))

    def test_repricing_keeps_the_slot_factor(self):
        values = self.values(exponent=1.0)
        repriced = ue.reprice(values, context().prices)
        self.assertGreater(repriced["Heavy"].score, repriced["Light"].score)
        self.assertAlmostEqual(repriced["Heavy"].score / repriced["Light"].score,
                               values["Heavy"].score / values["Light"].score)


class OneUseWeaponTests(unittest.TestCase):
    """A one-use weapon attacks once, so it is not valued like a unit that fights on."""

    def values(self, **missile):
        library = {"Rifles": LIBRARY["Rifles"],
                   "Reusable": unit(attack=500, air_role="bomber", air_range_px=100),
                   "Missile": unit(attack=500, air_role="strike", air_range_px=100, air_consumable=True, **missile)}
        return scores(library=library)

    def test_it_is_worth_less_in_a_fight_than_the_same_unit_that_returns(self):
        values = self.values()
        self.assertGreater(values["Missile"].combat, 0)
        self.assertLess(values["Missile"].combat, values["Reusable"].combat)

    def test_health_and_defense_add_nothing(self):
        plain, tough = self.values(health=100), self.values(health=10000, defense=300)
        self.assertAlmostEqual(plain["Missile"].combat, tough["Missile"].combat)

    def test_it_is_not_charged_upkeep_for_the_long_horizon(self):
        with patch.multiple(ai_tuning, AI_UPKEEP_HORIZON=20, AI_MISSILE_STAGING_TURNS=3):
            values = self.values()
        self.assertLess(values["Missile"].pain, values["Reusable"].pain)


if __name__ == "__main__":
    unittest.main()

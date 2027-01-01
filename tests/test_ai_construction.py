"""Which buildings the AI puts up, and how many.

Construction used to wait for a flat materials hoard, then build one thing a
turn, choosing factory or recruitment centre by shuffling a list. It now values
each option the way the Production screen describes it to a player -- what the
building adds to that province (queries.group_yields) -- net of its real cost,
with the payback rule research already used (ai_tech_eval.building_net_value),
priced in the country's own scarcity.

Every building here is a fixture; nothing reads the real library.
"""

import unittest
from unittest.mock import patch

import data.constants as c
from data import queries
from map_logic.ai import ai_construction, ai_tuning, ai_unit_eval, ai_world
from tests.stub_map_screen import map_double


def building(group, **prod):
    stats = {"group": group, "time": 2, "cost_materials": 100, "cost_manpower": 0, "cost_fuel": 0}
    for res in ("materials", "manpower", "fuel"):
        stats[f"prod_{res}"] = prod.get(res, 0)
    return stats


LIBRARY = {
    "Fixture Works": building("industry", materials=50),
    "Fixture Hall": building("recruitment", manpower=50),
}


def province(pid, *, factory=True, neighbors=()):
    # "Basic Factory" is outside the fixture library: it only satisfies the
    # Production screen's rule that recruitment needs a factory on the tile.
    return {"id": pid, "json_key": str(pid), "owner": "Avaria", "cores": ["Avaria"],
            "buildings": ["Basic Factory"] if factory else [], "building_queue": [],
            "unit_queue": [], "units": [], "neighbors": list(neighbors), "terrain": "plains"}


def economy(income, upkeep):
    """The state the purchase loop hands construction: income and upkeep per resource."""
    return {
        "econ": {"total_inc": dict(income), "upkeep": dict(upkeep)},
        "inc_man": income["manpower"], "inc_mat": income["materials"], "inc_fuel": income["fuel"],
        "upk_man": upkeep["manpower"], "upk_mat": upkeep["materials"], "upk_fuel": upkeep["fuel"],
    }


PLENTY = {"manpower": 10000, "materials": 10000, "fuel": 10000}
NOTHING = {"manpower": 0, "materials": 0, "fuel": 0}


class ConstructionTests(unittest.TestCase):
    def build(self, provinces, stock, state, library=LIBRARY, extra=None):
        screen = map_double()
        screen.world.scenario_settings["fog_of_war"] = False
        for prov in provinces + list(extra or ()):
            screen.world.map_data[str(prov["id"])] = prov
            screen.world.id_to_province[prov["id"]] = prov
        data = {"research": {}, "at_war_with": [], **stock}
        screen.world.nation_data["Avaria"] = data
        screen.world.nation_data["Borland"] = {"research": {}, "at_war_with": list(
            ["Avaria"] if "Borland" in data["at_war_with"] else [])}
        with patch("data.queries.get_building_required_tech", return_value=(None, 0)):
            ai_construction._apply_construction_logic(screen, "Avaria", data, provinces, library, state)
        return [[entry["item_name"] for entry in prov["building_queue"]] for prov in provinces]

    def test_a_nation_short_of_manpower_builds_recruitment(self):
        state = economy(PLENTY, {**NOTHING, "manpower": PLENTY["manpower"]})
        queued = self.build([province(1)], {"materials": 100000, "manpower": 0, "fuel": 0}, state)
        self.assertEqual(queued, [["Fixture Hall"]])

    def test_a_nation_short_of_materials_builds_industry(self):
        state = economy(PLENTY, {**NOTHING, "materials": PLENTY["materials"]})
        queued = self.build([province(1)], {"materials": 1000, "manpower": 100000, "fuel": 0}, state)
        self.assertEqual(queued, [["Fixture Works"]])

    def test_no_more_than_the_cap_a_turn_and_one_per_province(self):
        count = ai_tuning.AI_MAX_BUILDINGS_PER_TURN + 1
        provinces = [province(pid, factory=False) for pid in range(1, count + 1)]
        queued = self.build(provinces, {"materials": 100000, "manpower": 0, "fuel": 0},
                            economy(PLENTY, NOTHING))
        expected = [["Fixture Works"]] * ai_tuning.AI_MAX_BUILDINGS_PER_TURN + [[]]
        self.assertEqual(queued, expected, "equal options go to the lowest province ids")

    def test_a_building_never_eats_into_the_runway(self):
        drain = 10
        income = {**PLENTY, "materials": drain}
        upkeep = {**NOTHING, "materials": 2 * drain}
        # The price the AI pays, after the politics multiplier, not the library figure.
        cost = queries.get_building_cost("Fixture Works", "Avaria", {}, LIBRARY,
                                         {"Avaria": {"research": {}}})["cost_materials"]
        enough = cost + drain * ai_tuning.AI_CONSTRUCTION_RESERVE_TURNS
        state = economy(income, upkeep)
        self.assertEqual(self.build([province(1, factory=False)],
                                    {"materials": enough - 1, "manpower": 0, "fuel": 0}, state), [[]])
        self.assertEqual(self.build([province(1, factory=False)],
                                    {"materials": enough, "manpower": 0, "fuel": 0}, state),
                         [["Fixture Works"]])

    def test_a_province_at_the_front_is_not_built_on(self):
        front = province(1, factory=False, neighbors=[2])
        enemy_tile = {"id": 2, "json_key": "2", "owner": "Borland", "cores": ["Borland"],
                      "buildings": [], "building_queue": [], "units": [
                          {"type": "Fixture Rifles", "owner": "Borland", "health": 100}],
                      "neighbors": [1], "terrain": "plains"}
        stock = {"materials": 100000, "manpower": 0, "fuel": 0, "at_war_with": ["Borland"]}
        queued = self.build([front], stock, economy(PLENTY, NOTHING), extra=[enemy_tile])
        self.assertEqual(queued, [[]])

        enemy_tile["units"] = []
        front["building_queue"] = []
        queued = self.build([front], stock, economy(PLENTY, NOTHING), extra=[enemy_tile])
        self.assertEqual(queued, [["Fixture Works"]], "with nobody next door it builds")

    def test_a_building_that_adds_nothing_is_not_worth_its_cost(self):
        library = {"Fixture Folly": building("industry")}
        queued = self.build([province(1, factory=False)], {"materials": 100000, "manpower": 0, "fuel": 0},
                            economy(PLENTY, NOTHING), library=library)
        self.assertEqual(queued, [[]])

    def test_a_country_prepares_modifiers_and_quotes_once_for_its_building_candidates(self):
        provinces = [province(pid, factory=False) for pid in (1, 2)]
        research = {"fixture_bonus": 1}
        data = {"research": research, "at_war_with": []}
        tree = {"fixture_bonus": {"max_lvl": 1, "building_output_bonuses": [
            {"building_groups": ["industry"], "outputs": {"materials": 0.5}}]}}
        screen = map_double(map_data={prov["id"]: prov for prov in provinces}, nation_data={"Avaria": data})
        with patch.object(queries, "get_tech_tree", return_value=tree), \
                patch.object(queries, "get_building_required_tech", return_value=(None, 0)), \
                patch.object(queries, "get_building_output_modifiers", wraps=queries.get_building_output_modifiers) as prepare, \
                patch.object(queries, "get_building_cost", wraps=queries.get_building_cost) as quote, \
                patch.object(queries, "group_yields", wraps=queries.group_yields) as yields:
            shared = {}
            ai_construction._construction_options(
                screen, "Avaria", data, provinces, LIBRARY, {}, {"materials": 1, "manpower": 1, "fuel": 1},
                modifier_cache=shared)
        prepare.assert_called_once_with(research, LIBRARY, context=screen, cache=shared)
        quote.assert_called_once_with("Fixture Works", "Avaria", screen.world.map_data, LIBRARY,
                                      screen.world.nation_data, context=screen)
        self.assertEqual(yields.call_count, 2)
        self.assertIs(yields.call_args_list[0].kwargs["modifiers"], yields.call_args_list[1].kwargs["modifiers"])

    def test_construction_checks_the_live_quote_after_an_earlier_purchase(self):
        def quote(name, country, map_data, library, nation_data, *, context):
            stats = library[name].copy()
            if any(prov["building_queue"] for prov in map_data.values()):
                stats["cost_materials"] += 1
            return stats

        provinces = [province(pid, factory=False) for pid in (1, 2)]
        stock = {"materials": 2 * LIBRARY["Fixture Works"]["cost_materials"], "manpower": 0, "fuel": 0}
        with patch.object(queries, "get_building_cost", side_effect=quote), \
                patch.object(ai_tuning, "AI_MAX_BUILDINGS_PER_TURN", 2):
            queued = self.build(provinces, stock, economy(PLENTY, NOTHING))
        self.assertEqual(queued, [["Fixture Works"], []])

    def test_factory_count_updates_after_each_paid_order(self):
        library = {"Basic Factory": building("industry", materials=100)}

        def purchase(*, indexed):
            sites = [province(pid, factory=False) for pid in (1, 2)]
            existing = province(3)
            existing.update(terrain="ocean", building_queue=[{"item_name": "Factory Lvl I"}])
            queued = province(4, factory=False)
            queued["building_queue"] = [{"item_name": "Basic Factory"}]
            tiles = sites + [existing, queued]
            data = {"research": {}, "at_war_with": [], **PLENTY}
            screen = map_double(map_data={prov["id"]: prov for prov in tiles}, nation_data={"Avaria": data})
            count = queries.count_factories(tiles) if indexed else None
            if indexed:
                self.assertEqual(count, 2)
            ai_construction._apply_construction_logic(screen, "Avaria", data, sites, library,
                                                      economy(PLENTY, NOTHING), factory_count=count)
            return [site["building_queue"][0]["refund"] for site in sites]

        with (patch.multiple(c, BASIC_FACTORY_BASE_COST_X=20, BASIC_FACTORY_COST_MULTIPLIER=5),
              patch.object(ai_tuning, "AI_MAX_BUILDINGS_PER_TURN", 2),
              patch.object(queries, "get_building_required_tech", return_value=(None, 0))):
            expected = purchase(indexed=False)
            with patch("data.queries.economy.get_factory_count", side_effect=AssertionError("recounted the map")):
                actual = purchase(indexed=True)
        self.assertEqual(actual, expected)
        self.assertGreater(actual[1]["cost_materials"], actual[0]["cost_materials"])


class RecruitmentSavingsTests(unittest.TestCase):
    def plan(self, materials, *, at_war):
        home = province(1)
        uncored = province(2)
        uncored.update(cores=[], is_coastal=True)
        data = {"research": {}, "at_war_with": ["Borland"] if at_war else [],
                "materials": materials, "manpower": 1000, "fuel": 100}
        screen = map_double(map_data={1: home, 2: uncored}, id_to_province={1: home, 2: uncored},
                            nation_data={"Avaria": data, "Borland": {"at_war_with": ["Avaria"] if at_war else []}})
        units = {}
        values = {}
        for name, score, man, mat in (("Fixture Tank", 10, 100, 300), ("Fixture Rifles", 3, 5, 40)):
            stats = {
                "production_time": 2, "cost_manpower": man, "cost_materials": mat, "cost_fuel": 0,
                "metadata": {"family": name, "tier_order": 0, "research": {"tech": "fixture", "level": 0},
                             "requirements": [], "recruitment": {"industry": "none", "coastal": False}},
            }
            units[name] = stats
            values[name] = ai_unit_eval.UnitValue(name, ai_unit_eval.ROLE_LINE, score, 1, 1, 1, 1, 1, stats, False)
        buildings = {
            "Fixture Works": building("industry", materials=50),
            "Fixture Hall": {**building("recruitment", manpower=50), "cost_materials": 0, "cost_manpower": 40},
        }
        options = [(2, home, "Fixture Works"), (1, home, "Fixture Hall")]
        income = {"manpower": 100, "materials": 110, "fuel": 100}
        upkeep = {**NOTHING, "materials": 70}
        core_cost = {"cost_manpower": 950, "time": 1}
        with (
            patch.multiple(queries, get_unit_library=lambda *_: units, get_building_library=lambda *_: buildings,
                           get_tech_tree=lambda *_: {}, calculate_all_economies=lambda *_, **__: {"Avaria": economy(income, upkeep)["econ"]},
                           get_unit_upkeep=lambda *_, **__: NOTHING, get_building_required_tech=lambda _: (None, 0),
                           get_building_cost=lambda target, *_, **__: buildings[target], get_core_cost=lambda *_: core_cost),
            patch.object(ai_unit_eval, "evaluate", return_value=values),
            patch.object(ai_construction, "_construction_options", return_value=options),
            patch.object(c, "AI_UPKEEP_TARGETS", dict.fromkeys(ai_unit_eval.RESOURCES, 0.8)),
            patch.multiple(ai_tuning, AI_MARGINAL_FLOOR=0.15, AI_SAVE_UP_THRESHOLD=0.6,
                           AI_MAX_BUILDINGS_PER_TURN=2),
        ):
            ai_construction.process_ai_economy_decisions(screen, countries=["Avaria"])
        return home, uncored, data

    def test_wartime_savings_protect_the_tank_budget_from_construction(self):
        home, uncored, data = self.plan(260, at_war=True)
        self.assertEqual(home["unit_queue"], [])
        self.assertEqual([entry["item_name"] for entry in home["building_queue"]], ["Fixture Hall"])
        self.assertEqual(uncored["building_queue"], [])
        self.assertEqual((data["materials"], data["manpower"]), (260, 960))

    def test_wartime_recruitment_buys_now_if_net_income_needs_two_turns(self):
        home, _, _ = self.plan(220, at_war=True)
        self.assertTrue(home["unit_queue"])
        self.assertEqual(home["unit_queue"][0]["unit_type"], "Fixture Rifles")

    def test_peacetime_recruitment_can_wait_two_turns(self):
        home, _, data = self.plan(220, at_war=False)
        self.assertEqual(home["unit_queue"], [])
        self.assertEqual(data["materials"], 220)


class CoringValueTests(unittest.TestCase):
    """A core is bought on its payback, like a building."""

    COST = 1000

    def core(self, gains, *, stock=COST, site=True, reserve=None, income=None, queued=False):
        """The ids cored when each uncored province id would gain `gains[id]` manpower a turn."""
        home = province(100, factory=site)
        if queued:
            home["building_queue"] = [{"order_type": "CORE"}]
        tiles = [{**province(pid), "cores": [], "is_coastal": True, "building_queue": []} for pid in gains]
        provinces = [home, *tiles]
        data = {"research": {}, "at_war_with": [], "materials": 0, "manpower": stock, "fuel": 0}
        screen = map_double(map_data={prov["id"]: prov for prov in provinces},
                            id_to_province={prov["id"]: prov for prov in provinces}, nation_data={"Avaria": data})
        rifles = {"metadata": {"family": "Fixture Rifles", "tier_order": 0, "requirements": [],
                               "research": {"tech": "fixture", "level": 0},
                               "recruitment": {"industry": "basic_factory", "coastal": False}}}
        state = {**economy(income or PLENTY, NOTHING), "unit_values": {"Fixture Rifles": None}}
        with (patch.object(queries, "get_core_cost", return_value={"cost_manpower": self.COST, "time": 1}),
              patch.object(queries, "get_unit_metadata", return_value=rifles["metadata"]),
              patch.object(ai_tuning, "AI_BUILDING_PAYBACK_TURNS", 10),
              patch.object(queries.ProvinceProduction, "core_gain", autospec=True,
                           side_effect=lambda _, prov: {**NOTHING, "manpower": gains[prov["id"]]})):
            ai_construction._apply_coring_priority(
                screen, "Avaria", data, provinces, {"Fixture Rifles": rifles}, state, recruitment_reserve=reserve)
        return [prov["id"] for prov in tiles if prov["building_queue"]]

    def test_a_core_that_never_pays_back_is_refused(self):
        self.assertEqual(self.core({1: self.COST / 10 - 1}), [])
        self.assertEqual(self.core({1: self.COST / 10 + 1}), [1])

    def test_the_best_core_is_bought_and_only_one(self):
        self.assertEqual(self.core({1: 200, 2: 500, 3: 300}, stock=self.COST * 5), [2])

    def test_a_nation_with_nowhere_to_recruit_cores_anyway(self):
        self.assertEqual(self.core({1: 1}, site=False), [1])
        self.assertEqual(self.core({1: 1}, site=False, queued=True), [], "one is already on the way")

    def test_a_core_leaves_the_manpower_recruitment_is_saving(self):
        reserve = {"manpower": 1, "materials": 0, "fuel": 0}
        self.assertEqual(self.core({1: 500}, reserve=reserve), [])
        self.assertEqual(self.core({1: 500}, stock=self.COST + 1, reserve=reserve), [1])

    def test_core_gain_is_the_difference_a_core_makes_to_real_income(self):
        prov = {**province(1, factory=False), "cores": [], "resources": {}}
        countries = {"Avaria": {"research": {}, "at_war_with": []}}
        screen = map_double(map_data={1: prov}, id_to_province={1: prov}, nation_data=countries)
        gain = queries.ProvinceProduction(countries, screen).core_gain(prov)
        self.assertEqual(prov["cores"], [], "valuing a core must not grant it")
        before = queries.ProvinceProduction(countries, screen).total_output(prov)
        after = queries.ProvinceProduction(countries, screen).total_output({**prov, "cores": ["Avaria"]})
        for res in ai_unit_eval.RESOURCES:
            self.assertAlmostEqual(gain[res], after[res] - before[res])


def picked(name, *, speed=1, time=2, naval=False, **extra):
    stats = {"speed": speed, "production_time": time, "attack": 100, "health": 100, "defense": 0,
             "cost_materials": 10, "cost_manpower": 0, "cost_fuel": 0, **extra}
    return ai_unit_eval.UnitValue(name, ai_unit_eval.ROLE_LINE, 1.0, 1, 1, 1, 1, 1, stats, naval)


class OrderPlacementTests(unittest.TestCase):
    """Which factory builds each purchase. Tile numbers are also the distance to the front."""

    QUICK = picked("Quick")
    SLOW = picked("Slow", time=6)
    PLANE = picked("Plane", air_role="bomber")
    MISSILE = picked("Missile", air_role="strike", air_consumable=True)

    def place(self, picks, *, sites=(1, 2, 3, 4), queues=None, launch=None):
        provinces = [province(pid) for pid in sites]
        for prov in provinces:
            prov["unit_queue"] = list((queues or {}).get(prov["id"], ()))
        ordered = {}

        def submit(_context, _name, prov, queue, intent, **_options):
            prov[queue].append(intent)
            ordered.setdefault(intent["unit_type"], []).append(prov["id"])

        with patch.object(ai_construction.production_actions, "submit_production", side_effect=submit):
            ai_construction._place_unit_orders(
                None, "Avaria", picks, {value.name: provinces for value in picks}, {},
                {pid: pid for pid in sites}, launch or {})
        return ordered

    def test_quick_builds_get_the_closest_factories_whatever_was_bought_first(self):
        self.assertEqual(self.place([self.PLANE, self.SLOW, self.QUICK, self.QUICK]),
                         {"Quick": [1, 2], "Slow": [3], "Plane": [4]})

    def test_a_slow_build_alone_still_goes_to_the_closest_factory(self):
        self.assertEqual(self.place([self.SLOW], sites=(4, 2, 3)), {"Slow": [2]})

    def test_a_free_factory_comes_before_a_closer_busy_one(self):
        self.assertEqual(self.place([self.QUICK], queues={1: [{}]}), {"Quick": [2]})

    def test_a_missile_with_a_choice_of_launch_tiles_leaves_the_front_free(self):
        self.assertEqual(self.place([self.MISSILE], launch={"Missile": {1: 0, 2: 0, 3: 0, 4: 1}}), {"Missile": [3]})


class UnitQueueLimitTests(unittest.TestCase):
    """A province with enough unit work on order takes no more, and the resources stay free."""

    LIMIT = 4
    COST = 10

    def buy(self, queues, *, names=("Quick",), coastal=(), time=2, materials=10000):
        """(units on order by tile, materials spent, reserve kept) after one pass over provinces with these queued turns."""
        screen = map_double()
        provinces = []
        for pid, turns in queues.items():
            prov = {**province(pid), "is_coastal": pid in coastal}
            prov["unit_queue"] = [{"unit_type": "Quick", "turns_remaining": turns}] if turns else []
            screen.world.map_data[str(pid)] = screen.world.id_to_province[pid] = prov
            provinces.append(prov)
        data = {"research": {}, "at_war_with": [], "materials": materials, "manpower": 0, "fuel": 0}
        screen.world.nation_data["Avaria"] = data
        values = {"Quick": picked("Quick", time=time), "Coastal": picked("Coastal", cost_materials=10 * materials)._replace(score=100.0)}
        values = {name: values[name] for name in names}
        library = {name: {**value.stats, "metadata": {
            "family": name, "tier_order": 0, "research": {"tech": "fixture", "level": 0}, "requirements": [],
            "recruitment": {"industry": "none", "coastal": name == "Coastal"}}} for name, value in values.items()}
        state = economy(dict.fromkeys(NOTHING, 100 * materials), NOTHING)
        state.update(at_war=False, target_man=0.8, target_mat=0.8, target_fuel=0.8, role_counts={},
                     unit_values=values, role_targets={ai_unit_eval.ROLE_LINE: 50.0})
        with patch.multiple(ai_tuning, AI_MAX_UNIT_QUEUE_TURNS=self.LIMIT, AI_MARGINAL_FLOOR=0.0, AI_SAVE_UP_TURNS=2, AI_SAVE_UP_THRESHOLD=0.5):
            reserve = ai_construction._run_purchase_loop(screen, "Avaria", data, provinces, library, state)
        added = {prov["id"]: len(prov["unit_queue"]) - bool(queues[prov["id"]]) for prov in provinces}
        return added, materials - data["materials"], reserve

    def test_one_pass_fills_each_queue_only_to_the_limit(self):
        self.assertEqual(self.buy({1: 0, 2: 0}), ({1: 2, 2: 2}, 4 * self.COST, None))

    def test_a_full_queue_takes_nothing_and_an_open_one_still_does(self):
        self.assertEqual(self.buy({1: self.LIMIT, 2: self.LIMIT - 1})[0], {1: 0, 2: 1})

    def test_a_build_longer_than_the_limit_is_still_possible(self):
        self.assertEqual(self.buy({1: 0}, time=self.LIMIT + 3)[0], {1: 1})

    def test_nothing_is_saved_for_a_unit_whose_queues_are_all_full(self):
        names = ("Quick", "Coastal")
        self.assertIsNotNone(self.buy({1: 0, 2: 0}, names=names, coastal=(1,))[2])
        added, _spent, reserve = self.buy({1: self.LIMIT, 2: 0}, names=names, coastal=(1,))
        self.assertIsNone(reserve)
        self.assertEqual(added, {1: 0, 2: 2})


class MissileSiteTests(unittest.TestCase):
    """A missile is built only where it can soon reach a tile to strike from."""

    def buy(self, distances, *, at_war=True):
        screen = map_double()
        provinces = [province(pid) for pid in (1, 2)]
        for prov in provinces:
            screen.world.map_data[str(prov["id"])] = screen.world.id_to_province[prov["id"]] = prov
        data = {"research": {}, "at_war_with": [], "materials": 1000, "manpower": 0, "fuel": 0}
        screen.world.nation_data["Avaria"] = data
        value = picked("Missile", air_role="strike", air_consumable=True)
        library = {"Missile": {**value.stats, "metadata": {
            "family": "Missile", "tier_order": 0, "research": {"tech": "fixture", "level": 0}, "requirements": [],
            "recruitment": {"industry": "none", "coastal": False}}}}
        state = economy(PLENTY, NOTHING)
        state.update(at_war=at_war, target_man=0.8, target_mat=0.8, target_fuel=0.8, role_counts={},
                     unit_values={"Missile": value}, role_targets={ai_unit_eval.ROLE_LINE: 5.0})
        with patch.object(ai_tuning, "AI_MISSILE_STAGING_TURNS", 3), \
                patch.object(ai_world.AIWorld, "launch_distances", return_value=distances):
            ai_construction._run_purchase_loop(screen, "Avaria", data, provinces, library, state)
        return [len(prov["unit_queue"]) for prov in provinces], data["materials"]

    def test_only_factories_within_the_staging_time_build_it(self):
        (far, near), stock = self.buy({1: 4, 2: 3})
        self.assertEqual(far, 0)
        self.assertGreater(near, 0)
        self.assertEqual(stock, 1000 - 10 * near)

    def test_none_is_built_without_a_target_in_reach_or_at_peace(self):
        self.assertEqual(self.buy({}), ([0, 0], 1000))
        self.assertEqual(self.buy({1: 0, 2: 0}, at_war=False), ([0, 0], 1000))


if __name__ == "__main__":
    unittest.main()

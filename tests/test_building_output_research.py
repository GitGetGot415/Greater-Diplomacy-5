"""Research output bonuses share targeting, economy, preview, and AI rules."""

import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from data.runtime_rules import ActiveLibrary, RuntimeRules
from data.state_access import BackendState
from map_logic import politics
from map_logic.actions import production_actions
from map_logic.ai import ai_tech_eval
from map_logic.system32 import combat_processor, economy_processor, research_processor, turn_processor
from tests.combat_fixtures import unit
from tests.stub_map_screen import map_double, sample_map_screen
from tests.research_fixtures import research_lock_cases
from data.session_state import LOCAL_PLAY, REALTIME, TOURNAMENT
from ui.information import tooltip


def building(materials, manpower, fuel, group):
    return dict(prod_materials=materials, prod_manpower=manpower, prod_fuel=fuel,
                cost_materials=0, cost_manpower=0, cost_fuel=0, time=1, group=group)

#: Non-core building output for a country at the centre of the economic axis.
NON_CORE_BUILDING_CENTRE = politics.effect_at("non_core_building_output", c.POLITICS_START)


class OutputBonusTests(unittest.TestCase):
    def setUp(self):
        self.library = {
            "Basic Factory": dict(building(31, 7, 5, "industry"), time=len(c.BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS) * 4),
            "Factory Lvl 1": dict(building(47, 11, 13, "industry"), research={"tech": "factory", "level": 1}),
            "Workshop": building(19, 3, 2, "industry"),
            "Recruitment Building Lvl 1": building(0, 29, 17, "recruitment"),
        }
        self.tree = {
            "first": {"max_lvl": 2, "building_output_bonuses": [
                {"building_families": ["Basic Factory", "Factory"], "outputs": {"materials": 0.5}}]},
            "second": {"max_lvl": 1, "building_output_bonuses": [
                {"building_families": ["Factory"], "outputs": {"materials": 0.25}}]},
            "recruit": {"max_lvl": 1, "building_output_bonuses": [
                {"building_groups": ["recruitment"], "outputs": {"fuel": 0.5, "manpower": 1.0}}]},
        }
        self.enterContext(patch.object(queries, "get_tech_tree", return_value=self.tree))
        self.enterContext(patch.object(queries, "get_building_library", return_value=self.library))

    def test_economy_hover_uses_owner_research_and_refreshes_after_state_changes(self):
        import pygame

        province = {"id": 1, "owner": "A", "cores": ["A"],
                    "buildings": ["Basic Factory"]}
        screen = map_double(hovered_province=province, secondary_mode="ECONOMY",
                                 _presentation_cache_revision=0, _tooltip_building_stamp=None,
                                 _tooltip_building_yields=[],
                                 nation_data={"A": {"research": {"first": 1}}},
                                 base_layer="POLITICAL", small_font=Mock())
        screen.small_font.render.side_effect = lambda *args: pygame.Surface((1, 1))
        with patch.object(queries, "is_province_visible", return_value=True):
            tooltip.prepare_building_yields(screen)
            expected = queries.get_building_output("Basic Factory", {"first": 1}, self.library)
            self.assertEqual(screen._tooltip_building_yields,
                             [("Basic Factory", {key: int(value) for key, value in expected.items()})])
            with patch.object(queries, "get_building_output", side_effect=AssertionError("recomputed")), \
                    patch.object(pygame.mouse, "get_pos", return_value=(100, 100)):
                tooltip.prepare_building_yields(screen)
                tooltip.draw_tooltip(screen, pygame.Surface((400, 400)))
            rendered = [call.args[0] for call in screen.small_font.render.call_args_list]
            self.assertTrue(any("Basic Factory" in line and "+46 Materials" in line for line in rendered))
            province["cores"] = []
            screen.world.nation_data["A"]["economic_value"] = c.POLITICS_MAX
            screen._presentation_cache_revision += 1
            tooltip.prepare_building_yields(screen)
            self.assertEqual(screen._tooltip_building_yields[0][1],
                             {key: int(value * politics.effect_at("factory_output", c.POLITICS_MAX)
                                         * politics.effect_at("non_core_building_output", c.POLITICS_MAX))
                              for key, value in expected.items()})
        screen._presentation_cache_revision += 1
        with patch.object(queries, "is_province_visible", return_value=False):
            tooltip.prepare_building_yields(screen)
        self.assertEqual(screen._tooltip_building_yields, [])
        self.enterContext(patch.object(queries, "get_unit_library", return_value={}))

    def test_economy_hover_shows_current_conversion_when_the_viewer_has_economy_access(self):
        own = {"id": 1, "owner": "A", "cores": ["A"], "materials": 30}
        other_own = {"id": 2, "owner": "A", "cores": ["A"], "materials": 10}
        foreign = {"id": 3, "owner": "B", "cores": ["B"], "materials": 50}
        screen = map_double(hovered_province=own, secondary_mode="ECONOMY", base_layer="POLITICAL",
                            _presentation_cache_revision=0, _tooltip_building_stamp=None, player_country="A",
                            scenario_settings={"fog_of_war": True},
                            nation_data={owner: {"mat_to_fuel_slider": 0.5, "conscription_slider": 1} for owner in ("A", "B")},
                            map_data={str(tile["id"]): tile for tile in (own, other_own, foreign)})
        outputs = lambda tile: {"core": {"manpower": 0, "materials": tile["materials"], "fuel": 0}}

        def hover(tile):
            screen.hovered_province = tile
            tooltip.prepare_building_yields(screen)
            return [line for line in tooltip._province_tooltip_lines(screen, tile) if line.startswith("Fuel conversion")]

        with (patch.object(c, "COUNTRY_BASE_YIELDS", dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)),
              patch.object(c, "FUEL_CONVERSION_RATIO", 0.2),
              patch.object(queries, "get_max_fuel_conversion", return_value=0.5),
              patch.object(queries.ProvinceProduction, "breakdown", side_effect=outputs)):
            self.assertIn("-15 Materials, +3 Fuel", hover(own)[0])
            screen.base_layer = "RELATIONS"
            screen.selected_province = own
            screen._relations_viewpoint = "A"
            screen._relations_scores = {}
            self.assertIn("-15 Materials, +3 Fuel", hover(own)[0])
            with patch.object(queries.ProvinceProduction, "income_conversions_by_province", side_effect=AssertionError("recomputed")):
                self.assertIn("-5 Materials, +1 Fuel", hover(other_own)[0])
                self.assertEqual(hover(foreign), [])
                screen.visible_provinces = set()
                self.assertEqual(hover(own), [])

            screen.visible_provinces = None
            screen.world.scenario_settings["fog_of_war"] = False
            screen._presentation_cache_revision += 1
            self.assertIn("-25 Materials, +5 Fuel", hover(foreign)[0])

            screen.world.scenario_settings["fog_of_war"] = True
            screen.session.player_country = "Spectator"
            self.assertIn("-25 Materials, +5 Fuel", hover(foreign)[0])
            screen.session.tactical_mode = True
            self.assertEqual(hover(foreign), [])
            screen.session.tactical_mode = False

            screen.session.player_country = "A"
            for country in ("A", "B"):
                queries.set_country_faction(screen.world.nation_data, country, "Fixture Faction")
            for mode in (REALTIME, TOURNAMENT):
                with self.subTest(mode=mode):
                    screen.session.mode = mode
                    self.assertTrue(queries.can_view_country_economy(screen, "B"))
                    self.assertEqual(hover(foreign), [])
                    self.assertIn("-15 Materials, +3 Fuel", hover(own)[0])

            screen.world.nation_data["A"]["mat_to_fuel_slider"] = 0
            screen._presentation_cache_revision += 1
            self.assertEqual(hover(own), [])

    def test_economy_hover_hides_fogged_tile_yield_and_shows_conscription_and_politics(self):
        own = {"id": 1, "owner": "A", "cores": [], "buildings": [],
               "building_queue": [{"order_type": "BUILDING", "item_name": "Basic Factory",
                                   "turns_remaining": self.library["Basic Factory"]["time"]}]}
        fogged = {"id": 2, "owner": "B", "cores": ["B"], "buildings": []}
        screen = map_double(
            hovered_province=own, secondary_mode="ECONOMY", base_layer="POLITICAL",
            _presentation_cache_revision=0, _tooltip_building_stamp=None, player_country="A",
            visible_provinces={1}, scenario_settings={"fog_of_war": True},
            nation_data={
                "A": {"conscription_slider": 0.5, "mat_to_fuel_slider": 0.0, "research": {}},
                "B": {"conscription_slider": 1.0, "mat_to_fuel_slider": 0.0, "research": {"general_recruitment": 4}},
            },
            map_data={"1": own, "2": fogged},
        )
        non_core_axis = politics.EFFECT_AXES["non_core_province_output"]
        tile_man_axis = politics.EFFECT_AXES["tile_manpower"]
        politics.set_axis_value(screen.world.nation_data, "A", non_core_axis, c.POLITICS_MIN)
        politics.set_axis_value(screen.world.nation_data, "A", tile_man_axis, c.POLITICS_MIN)
        with (patch.object(c, "COUNTRY_BASE_YIELDS", dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)),
              patch.object(c, "BASE_YIELDS", {"manpower": 100, "materials": 20, "fuel": 10}),
              patch.object(c, "NON_CORE_MULTIPLIERS", {"manpower": 0.5, "materials": 0.5, "fuel": 0.5}),
              patch.object(c, "CONSCRIPTION_RATIO", 0.2)):
            tooltip.prepare_building_yields(screen)
            own_lines = tooltip._province_tooltip_lines(screen, own)
            expected_man = queries.format_number(
                100 * 0.5 * politics.effect_at("non_core_province_output", c.POLITICS_MIN)
                * politics.effect_at("tile_manpower", c.POLITICS_MIN)
            )
            self.assertTrue(any(line.startswith(f"Province Yield: +{expected_man} Manpower") for line in own_lines))
            self.assertTrue(any(line.startswith("Conscription:") and "Manpower" in line and "Materials" in line for line in own_lines))
            self.assertTrue(any("Basic Factory (Under Construction)" in line for line in own_lines))

            screen.hovered_province = fogged
            tooltip.prepare_building_yields(screen)
            fogged_lines = tooltip._province_tooltip_lines(screen, fogged)
            self.assertIn("Province Yield: (Hidden by Fog of War)", fogged_lines)
            self.assertFalse(any("Man," in line for line in fogged_lines))
            self.assertFalse(any(line.startswith("Conscription:") for line in fogged_lines))

    def output(self, name, research):
        return queries.get_building_output(name, research, self.library)

    def province(self, core=True):
        return {"owner": "A", "cores": ["A"] if core else [],
                "buildings": list(self.library), "units": [], "resources": {"Iron": 23, "Oil": 29}}

    def test_each_natural_resource_adds_only_its_economy_resource(self):
        # Deposits that share an economy resource, such as Wheat and Fish, are
        # reskins: the same amount must pay the same income.
        for deposit, econ_res in c.NATURAL_RESOURCE_OUTPUTS.items():
            with self.subTest(deposit=deposit):
                province = {"owner": "A", "cores": ["A"], "buildings": [], "units": [],
                            "resources": {deposit: 37}}
                country = {"research": {}, **dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)}
                game = map_double(map_data={1: province}, nation_data={"A": country},
                                  tactical_mode=False, player_country="A")
                breakdown = queries.calculate_all_economies(game.world.map_data, game.world.nation_data)["A"]["breakdown"]
                self.assertEqual({res: breakdown[res]["resources"] for res in c.ECON_RESOURCE_KEYS},
                                 {res: 37 if res == econ_res else 0 for res in c.ECON_RESOURCE_KEYS})

    def test_family_bonus_compounds_per_level_and_leaves_other_outputs_and_workshops_unchanged(self):
        research = {"first": 2, "second": 1}
        self.assertEqual(self.output("Factory Lvl 1", research),
                         {"materials": 47 * 1.5 ** 2 * 1.25, "manpower": 11, "fuel": 13})
        self.assertEqual(self.output("Basic Factory", research)["materials"], 31 * 1.5 ** 2)
        self.assertEqual(self.output("Workshop", research), {"materials": 19, "manpower": 3, "fuel": 2})
        self.assertEqual(self.output("Factory Lvl 1", {}), {"materials": 47, "manpower": 11, "fuel": 13})

    def test_group_bonus_can_change_manpower_and_fuel_without_creating_other_resources(self):
        self.assertEqual(self.output("Recruitment Building Lvl 1", {"recruit": 1}),
                         {"materials": 0, "manpower": 58, "fuel": 25.5})
        self.assertEqual(self.output("Factory Lvl 1", {"recruit": 1}), self.output("Factory Lvl 1", {}))

    def test_flat_bonuses_add_per_level_before_percentages_and_cap_at_maximum_level(self):
        self.tree["flat"] = {"max_lvl": 2, "building_output_bonuses": [
            {"building_families": ["Basic Factory"], "flat_outputs": {"materials": 13, "fuel": 17}}]}
        research = {"flat": 9, "first": 1}
        self.assertEqual(self.output("Basic Factory", research),
                         {"materials": (31 + 26) * 1.5, "manpower": 7, "fuel": 5 + 34})
        self.assertEqual(self.output("Factory Lvl 1", research), self.output("Factory Lvl 1", {"first": 1}))
        self.library["Basic Factory"]["prod_fuel"] = 0
        self.assertEqual(self.output("Basic Factory", {"flat": 1})["fuel"], 17)
        self.tree["flat"]["building_output_bonuses"][0]["flat_outputs"]["materials"] = 19
        self.assertEqual(self.output("Basic Factory", {"flat": 1})["materials"], 31 + 19)
        self.assertTrue(queries.get_tech_unlocks("flat", 1))

    def test_flat_bonus_reaches_income_construction_and_ai_without_affecting_other_factories(self):
        self.tree["flat"] = {"max_lvl": 1, "building_output_bonuses": [
            {"building_families": ["Basic Factory"], "flat_outputs": {"materials": 13}}]}
        province = self.province()
        province["buildings"] = ["Basic Factory", "Factory Lvl 1"]
        research = {"flat": 1}
        expected = 31 + 13 + 47
        self.assertEqual(queries.get_province_building_output(province, research, self.library)["materials"], expected)
        country = {"research": research, **dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)}
        game = map_double(map_data={1: province}, nation_data={"A": country}, tactical_mode=False, player_country="A")
        report = queries.calculate_all_economies(game.world.map_data, game.world.nation_data)["A"]
        self.assertEqual(report["breakdown"]["materials"]["buildings"], expected)
        economy_processor.process_economy(game)
        self.assertEqual(country["materials"], report["total_inc"]["materials"])
        prices = dict.fromkeys(c.ECON_RESOURCE_KEYS, 1)
        self.assertEqual(ai_tech_eval.economy_gain("flat", 1, prices, self.library, {}, provinces=[province]), 13)
        province["buildings"] = ["Factory Lvl 1"]
        self.assertEqual(ai_tech_eval.economy_gain("flat", 1, prices, self.library, {}, provinces=[province]), 0)
        province["buildings"] = []
        province["building_queue"] = [{"item_name": "Basic Factory", "turns_remaining": 3}]
        fraction = c.BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS[-1]
        self.assertEqual(queries.get_province_building_output(province, research, self.library)["materials"],
                         int((31 + 13) * fraction))
        self.assertEqual(ai_tech_eval.economy_gain("flat", 1, prices, self.library, {}, provinces=[province]),
                         int((31 + 13) * fraction) - int(31 * fraction))

    def test_output_changes_refresh_after_research_and_library_edits(self):
        research = {"first": 1}
        self.assertEqual(self.output("Basic Factory", research)["materials"], 31 * 1.5)
        self.tree["first"]["building_output_bonuses"][0]["outputs"]["materials"] = 0.25
        self.library["Basic Factory"]["prod_materials"] = 40
        self.assertEqual(self.output("Basic Factory", research)["materials"], 50)

    def test_matching_both_selectors_applies_a_bonus_once(self):
        bonus = self.tree["recruit"]["building_output_bonuses"][0]
        bonus["building_families"] = ["Recruitment Building"]
        self.assertEqual(self.output("Recruitment Building Lvl 1", {"recruit": 1})["manpower"], 58)

    def test_unknown_technology_and_buildings_have_no_bonus_and_inputs_stay_unchanged(self):
        before = copy.deepcopy((self.library, self.tree))
        self.assertEqual(self.output("Unknown", {"first": 1}), dict.fromkeys(c.ECON_RESOURCE_KEYS, 0))
        self.assertEqual(self.output("Basic Factory", {"legacy": 9}), self.output("Basic Factory", {}))
        self.assertEqual((self.library, self.tree), before)

    def test_territory_penalty_and_rounding_match_economy_reports(self):
        research = {"first": 1, "recruit": 1}
        for core in (True, False):
            province = self.province(core)
            mult = 1 if core else NON_CORE_BUILDING_CENTRE
            expected = {res: sum(int(self.output(name, research)[res] * mult) for name in self.library)
                        for res in c.ECON_RESOURCE_KEYS}
            actual = queries.get_province_building_output(province, research, self.library)
            self.assertEqual(actual, expected)
            before = queries.calculate_all_economies({1: province}, {"A": {"research": {}}})["A"]
            after = queries.calculate_all_economies({1: province}, {"A": {"research": research}})["A"]
            for res in c.ECON_RESOURCE_KEYS:
                self.assertEqual(after["breakdown"][res]["buildings"], expected[res])
                for category in ("base", "core", "non_core", "resources"):
                    self.assertEqual(before["breakdown"][res][category], after["breakdown"][res][category])

    def test_factory_construction_yields_use_the_same_bonus_and_territory_penalty(self):
        province = self.province(False)
        province["buildings"] = []
        fractions = c.BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS
        for turns in (len(fractions) * 2, len(fractions) * 4):
            self.library["Basic Factory"]["time"] = turns
            for stage, fraction in enumerate(fractions):
                remaining = turns - stage * (turns // len(fractions)) - 1
                province["building_queue"] = [{"item_name": "Basic Factory", "turns_remaining": remaining}]
                for multiplier in (0.7, 1.0, 1.3):
                    with self.subTest(turns=turns, stage=stage, multiplier=multiplier):
                        output = queries.get_province_building_output(province, {"first": 2}, self.library,
                                                                      factory_multiplier=multiplier)
                        self.assertEqual(output["materials"], int(self.library["Basic Factory"]["prod_materials"]
                                         * 1.5 ** 2 * multiplier * fraction * NON_CORE_BUILDING_CENTRE))

    def test_every_basic_factory_build_time_gives_a_stage_that_never_goes_back(self):
        stages = len(c.BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS)
        for turns in range(1, stages * 5):
            seen = [queries.basic_factory_stage({"turns_remaining": left}, {"Basic Factory": {"time": turns}})
                    for left in range(turns, -1, -1)]
            with self.subTest(turns=turns):
                self.assertEqual(seen, sorted(seen))
                self.assertEqual(seen[0], 0)
                self.assertLess(seen[-1], stages)

    def test_group_yields_share_prepared_modifiers_for_both_outputs(self):
        self.tree["flat"] = {"max_lvl": 1, "building_output_bonuses": [
            {"building_groups": ["industry"], "flat_outputs": {"materials": 9}}]}
        research = {"first": 2, "flat": 1}
        target = "Factory Lvl 1"
        factory_project = {"item_name": "Basic Factory", "turns_remaining": 2}
        province = self.province(False)
        province["buildings"] = ["Workshop", "Recruitment Building Lvl 1"]
        province["building_queue"] = [factory_project, {"item_name": "Recruitment Building Lvl 1"}]
        multipliers = {"factory_multiplier": 1.15, "non_core_multiplier": 0.65}
        modifiers = queries.get_building_output_modifiers(research, self.library)
        with patch.dict(self.library["Basic Factory"], time=6), \
                patch.object(c, "BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS", (0.25, 0.5, 0.75)):
            expected = (
                queries.get_province_building_output(
                    dict(province, buildings=[target], building_queue=[]), research, self.library, **multipliers),
                queries.get_province_building_output(
                    dict(province, buildings=["Workshop"], building_queue=[factory_project]),
                    research, self.library, **multipliers),
            )
            with patch("data.queries.economy.get_building_output_modifiers",
                       wraps=queries.get_building_output_modifiers) as prepare:
                self.assertEqual(queries.group_yields(province, target, research, self.library, **multipliers), expected)
                prepare.assert_called_once()
                self.assertEqual(queries.group_yields(
                    province, target, research, self.library, modifiers=modifiers, **multipliers), expected)
                prepare.assert_called_once()

    def test_compass_changes_each_income_source_at_the_shared_source(self):
        """Quality scales tile manpower; the economy scales factories, deposits and non-core land."""
        def relative_effect(effect, position):
            return politics.effect_at(effect, position) / politics.effect_at(effect, c.POLITICS_START)

        self.library["Basic Factory"] = building(40, 20, 60, "industry")
        research = {"first": 1}
        with patch.object(c, "DISABLE_CORES", False):
            for core in (True, False):
                province = self.province(core)
                tier = "core" if core else "non_core"
                centre = queries.calculate_all_economies({1: province}, {"A": {"research": research}})["A"]["breakdown"]
                for position in (c.POLITICS_MIN, c.POLITICS_MAX):
                    with self.subTest(core=core, position=position):
                        nation_data = {"A": {"research": research, politics.QUALITY_VALUE_KEY: position, "economic_value": position}}
                        report = queries.calculate_all_economies({1: province}, nation_data)["A"]["breakdown"]
                        territory = 1.0 if core else relative_effect("non_core_province_output", position)
                        building_territory = 1.0 if core else politics.effect_at("non_core_building_output", position)
                        factory = politics.effect_at("factory_output", position)
                        for res in c.ECON_RESOURCE_KEYS:
                            manpower = relative_effect("tile_manpower", position) if res == "manpower" else 1.0
                            self.assertAlmostEqual(report[res][tier], centre[res][tier] * territory * manpower)
                            self.assertAlmostEqual(report[res]["resources"], centre[res]["resources"] * territory
                                                   * relative_effect("deposit_output", position))
                            self.assertEqual(report[res]["base"], centre[res]["base"])
                            # Factory output reaches factories only; recruitment keeps its yield.
                            self.assertEqual(report[res]["buildings"], sum(
                                int(queries.get_building_output(name, research, self.library, factory_multiplier=factory)[res]
                                    * building_territory) for name in self.library))

    def test_unit_upkeep_follows_quality_everywhere_it_is_reported(self):
        from screens.game.economy import expense_table_rows

        library = {"Infantry": {"cost_manpower": 100, "cost_materials": 40, "cost_fuel": 10}}
        unit = {"type": "Infantry", "owner": "A"}
        province = {"id": 1, "owner": "A", "cores": ["A"], "buildings": [], "units": [unit]}
        with patch.object(queries, "get_unit_library", return_value=library):
            centre = queries.calculate_all_economies({1: province}, {"A": {}})["A"]["upkeep"]
            centre_multiplier = politics.effect_at("unit_upkeep", c.POLITICS_START)
            for position in (c.POLITICS_MIN, c.POLITICS_MAX):
                with self.subTest(position=position):
                    nation_data = {"A": {politics.QUALITY_VALUE_KEY: position}}
                    upkeep = queries.calculate_all_economies({1: province}, nation_data)["A"]["upkeep"]
                    rows, _grouped = expense_table_rows([(unit, province)], library, nation_data)
                    multiplier = politics.effect_at("unit_upkeep", position) / centre_multiplier
                    for res in c.ECON_RESOURCE_KEYS:
                        self.assertAlmostEqual(upkeep[res], centre[res] * multiplier)
                        self.assertAlmostEqual(rows[0][res], upkeep[res])

    def test_building_prices_follow_the_economy_and_forts_follow_strategy(self):
        library = {"Recruitment Building Lvl 1": {"group": "recruitment", "cost_manpower": 200, "cost_materials": 150, "cost_fuel": 5},
                   "Fort Lvl 1": {"group": "fortification", "cost_manpower": 100, "cost_materials": 300, "cost_fuel": 0}}
        for library_name, effect, key in (("Recruitment Building Lvl 1", "building_cost", "economic_value"),
                                          ("Fort Lvl 1", "fort_cost", "strategy_value")):
            for position in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
                with self.subTest(building=library_name, position=position):
                    other = "strategy_value" if key == "economic_value" else "economic_value"
                    nation_data = {"A": {key: position, other: c.POLITICS_MAX}}
                    cost = queries.get_building_cost(library_name, "A", {}, library, nation_data)
                    for res in c.ECON_RESOURCE_KEYS:
                        self.assertEqual(cost[f"cost_{res}"], int(round(library[library_name].get(f"cost_{res}", 0)
                                                                         * politics.effect_at(effect, position))))

    def test_turn_processor_applies_the_reported_income(self):
        country = {"research": {"first": 1}, "political_value": c.POLITICS_MAX,
                   "economic_value": c.POLITICS_MIN, **dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)}
        game = map_double(map_data={1: self.province()}, nation_data={"A": country},
                               tactical_mode=False, player_country="A")
        expected = queries.calculate_all_economies(game.world.map_data, game.world.nation_data)["A"]
        economy_processor.process_economy(game)
        for res in c.ECON_RESOURCE_KEYS:
            self.assertEqual(country[res], expected["total_inc"][res])

    def test_isolated_defender_earns_reduced_income_and_can_deal_damage(self):
        kind = "Test Ground Division"
        defender = unit("A", health=1000, kind=kind)
        attacker = unit("B", health=1000, kind=kind)
        tile = dict(self.province(core=False), id=1, terrain="plains", units=[defender])
        tile["building_queue"] = [{"item_name": "Basic Factory", "turns_remaining": 1}]
        provinces = {1: tile}
        stockpiles = dict.fromkeys(c.ECON_RESOURCE_KEYS, 5000)
        country = {**stockpiles, "at_war_with": ["B"], "mat_to_fuel_slider": 1, "conscription_slider": 1}
        nations = {"A": country, "B": {"at_war_with": ["A"]}, "C": {}}
        game = map_double(map_data=provinces, nation_data=nations, player_country="A",
                          hovered_province=tile, secondary_mode="ECONOMY", base_layer="POLITICAL",
                          _presentation_cache_revision=0, _tooltip_building_stamp=None)
        unit_library = {kind: {f"cost_{resource}": 1000 for resource in c.ECON_RESOURCE_KEYS}}

        def economy():
            return queries.calculate_all_economies(provinces, nations, context=game)["A"]

        with (patch.object(queries, "get_unit_library", return_value=unit_library),
              patch.object(queries, "get_max_fuel_conversion", return_value=1),
              patch.object(c, "FUEL_CONVERSION_RATIO", 1),
              patch.object(c, "UPKEEP_MODIFIERS", dict.fromkeys(c.ECON_RESOURCE_KEYS, 1)),
              patch.object(c, "BASE_YIELDS", {"manpower": 100, "materials": 20, "fuel": 10})):
            normal = economy()
            tile["units"].append(unit("C", health=1000, kind=kind))
            self.assertEqual(economy()["breakdown"], normal["breakdown"])
            tooltip.prepare_building_yields(game)
            normal_buildings = game._tooltip_building_yields

            tile["units"].append(attacker)
            current = economy()
            multiplier = c.CONTESTED_PROVINCE_OUTPUT_MULTIPLIER
            for resource in c.ECON_RESOURCE_KEYS:
                for source in ("non_core", "resources", "buildings"):
                    self.assertAlmostEqual(current["breakdown"][resource][source], normal["breakdown"][resource][source] * multiplier)
                self.assertEqual(current["breakdown"][resource]["base"], normal["breakdown"][resource]["base"])

            supply = queries.SupplySnapshot(game)
            self.assertAlmostEqual(supply.income_conversions_for("A")[1]["fuel"], current["breakdown"]["fuel"]["conversion"])
            self.assertGreater(supply.status(defender).readiness, 0)
            self.assertLess(supply.status(defender).readiness, 1)
            reopened = supply.land_projection("A", reopen={1: "A"})
            self.assertGreater(reopened.production_tiles[1]["fuel"], supply.for_country("A").production_tiles[1]["fuel"])

            game._presentation_cache_revision += 1
            tooltip.prepare_building_yields(game)
            self.assertEqual(game._tooltip_output_multiplier, multiplier)
            self.assertEqual(game._tooltip_tile_yields, {resource: current["breakdown"][resource]["non_core"] for resource in c.ECON_RESOURCE_KEYS})
            self.assertEqual(game._tooltip_building_yields, [
                (name, {resource: amount * multiplier for resource, amount in output.items()}) for name, output in normal_buildings])

            economy_processor.process_economy(game)
            for resource, amount in current["total_inc"].items():
                self.assertAlmostEqual(country[resource], stockpiles[resource] + amount - current["upkeep"][resource])

            with queries.combat_supply(queries.freeze_combat_supply(game)):
                combat_processor.process_combat(game)
            self.assertLess(attacker["health"], attacker["max_health"])

            tile["units"].remove(attacker)
            game._presentation_cache_revision += 1
            tooltip.prepare_building_yields(game)
            self.assertEqual(game._tooltip_output_multiplier, 1.0)
            self.assertEqual(economy()["breakdown"], normal["breakdown"])

    def test_first_compass_step_changes_credited_factory_income_and_research(self):
        factory_materials = 100
        self.library["Basic Factory"] = building(factory_materials, 0, 0, "industry")

        def resolve(drift):
            game = BackendState()
            game.session.player_country = "A"
            game.session.active_players = ["A"]
            self.tree["progress"] = {"max_lvl": 1, "years": [game.world.time_manager.year - 1]}
            project = {"tech_name": "progress", "points_remaining": 100_000}
            country = {"research": {}, "research_queue": [project], "is_playable": True}
            game.world.nation_data["A"] = country
            province = {"id": 1, "json_key": "1", "terrain": "plains", "neighbors": [], "owner": "A",
                        "cores": ["A"], "units": [], "buildings": ["Basic Factory"]}
            game.world.map_data[1] = game.world.id_to_province[1] = province
            politics.set_axis_drift(game.world.nation_data, "A", politics.ECONOMIC, drift)
            politics.set_axis_drift(game.world.nation_data, "A", politics.POLITICAL, drift)
            asyncio.run(turn_processor.resolve_turn_logic(game))
            self.assertEqual(politics.economic_value(game.world.nation_data, "A"), drift * c.POLITICS_STEP)
            self.assertEqual(politics.value(game.world.nation_data, "A"), drift * c.POLITICS_STEP)
            return country["materials"], 100_000 - project["points_remaining"]

        base_materials, base_research = resolve(0)
        self.assertGreater(base_research, 0)
        for drift in (-1, 1):
            with self.subTest(drift=drift):
                materials, research = resolve(drift)
                position = drift * c.POLITICS_STEP
                self.assertEqual(materials, base_materials - factory_materials
                                 + int(factory_materials * politics.effect_at("factory_output", position)))
                self.assertAlmostEqual(research, base_research * politics.effect_at("research", position))

    def test_shared_sweep_tables_give_each_nation_its_own_research_output(self):
        # One economy sweep shares building tables between nations with the same
        # output research. Each nation must still get its uncached building output.
        research_by_nation = {"A": {"first": 1, "recruit": 1}, "B": {"first": 1, "recruit": 1},
                              "C": {"first": 2}, "D": {"first": 9}, "E": {"recruit": 1, "first": 1},
                              "F": {}, "G": {"first": 1, "recruit": 1}}
        map_data = {}
        for index, name in enumerate(research_by_nation):
            province = self.province()
            province["owner"], province["cores"] = name, [name]
            map_data[index] = province
        nation_data = {name: {"research": research} for name, research in research_by_nation.items()}
        report = queries.calculate_all_economies(map_data, nation_data)
        for index, (name, research) in enumerate(research_by_nation.items()):
            expected = queries.get_province_building_output(map_data[index], research, self.library)
            with self.subTest(nation=name):
                for res in c.ECON_RESOURCE_KEYS:
                    self.assertEqual(report[name]["breakdown"][res]["buildings"], expected[res])

        cache = {}
        shared = queries.get_building_output_modifiers(research_by_nation["A"], self.library, cache=cache)
        self.assertIs(queries.get_building_output_modifiers(research_by_nation["B"], self.library, cache=cache),
                      shared)
        self.assertIsNot(queries.get_building_output_modifiers(research_by_nation["C"], self.library, cache=cache),
                         shared)
        self.assertEqual(queries.get_building_output_modifiers(research_by_nation["D"], self.library, cache=cache),
                         queries.get_building_output_modifiers(research_by_nation["C"], self.library))

    def test_ai_values_the_actual_increment_on_owned_buildings(self):
        province = self.province(False)
        prices = {"materials": 3, "manpower": 2, "fuel": 7}
        research = {"first": 1}
        before = queries.get_province_building_output(province, research, self.library)
        after = queries.get_province_building_output(province, {"first": 2}, self.library)
        value = ai_tech_eval.economy_gain("first", 2, prices, self.library, {},
                                        research=research, provinces=[province])
        self.assertEqual(value, sum(prices[res] * (after[res] - before[res]) for res in prices))
        self.assertEqual(ai_tech_eval.economy_gain("first", 2, prices, self.library, {}), 0)

    def test_ai_building_upgrades_include_completed_output_bonuses(self):
        self.library["Factory Lvl 1"]["req"] = "Basic Factory"
        prices = dict.fromkeys(c.ECON_RESOURCE_KEYS, 1)
        research = {"first": 2}
        old = self.output("Basic Factory", research)
        new = self.output("Factory Lvl 1", research)
        self.assertEqual(ai_tech_eval.economy_gain("factory", 1, prices, self.library, {}, research=research),
                         sum(new[res] - old[res] for res in prices))

    def test_ai_values_a_gate_from_the_next_reachable_upgrade_and_both_research_costs(self):
        self.tree.update(gate={"max_lvl": 1, "cost": 20}, factory={
            "max_lvl": 2, "cost": 40, "level_reqs": {"2": {"gate": 1}}})
        self.library["Factory Lvl 2"] = dict(building(100, 11, 13, "industry"), req="Factory Lvl 1",
                                              research={"tech": "factory", "level": 2})
        prices = dict.fromkeys(c.ECON_RESOURCE_KEYS, 1)
        research = {"factory": 1}
        gain = (self.library["Factory Lvl 2"]["prod_materials"]
                - self.library["Factory Lvl 1"]["prod_materials"])
        value = ai_tech_eval.economy_gain("gate", 1, prices, self.library, {}, research=research)
        self.assertAlmostEqual(value, gain * 20 / (20 + 40))
        self.assertEqual(queries.get_tech_level_gate_unlocks("gate", 1), [("factory", 2)])
        self.assertTrue(queries.get_tech_unlocks("gate", 1))
        self.assertEqual(ai_tech_eval.economy_gain("gate", 1, prices, self.library, {}, research={}), 0)
        with patch.object(ai_tuning, "AI_MAX_BUILDING_RESEARCH_LEAD", 1):
            self.assertEqual(ai_tech_eval.economy_gain("gate", 1, prices, self.library, {},
                                                     built={"factory": 0}, research=research), 0)
        self.tree["factory"]["req"] = {"other": 1}
        self.assertEqual(ai_tech_eval.economy_gain("gate", 1, prices, self.library, {}, research=research), 0)

    def test_ai_values_consecutive_prerequisite_only_steps_through_their_eventual_output(self):
        self.tree.update({
            "first_gate": {"max_lvl": 1, "cost": 20, "req": {}},
            "second_gate": {"max_lvl": 1, "cost": 40, "req": {"first_gate": 1}},
            "output": {"max_lvl": 1, "cost": 60, "req": {"second_gate": 1},
                       "building_output_bonuses": [
                           {"building_families": ["Basic Factory"], "flat_outputs": {"materials": 13}}]},
        })
        prices = dict.fromkeys(c.ECON_RESOURCE_KEYS, 1)
        self.assertEqual(queries.get_tech_level_gate_unlocks("first_gate", 1), [("second_gate", 1)])
        self.assertTrue(queries.get_tech_unlocks("first_gate", 1))
        value = ai_tech_eval.economy_gain("first_gate", 1, prices, self.library, {},
                                         research={}, provinces=[self.province()])
        self.assertGreater(value, 0)
        self.assertLessEqual(value, 13)


class FactoryCostResearchTests(unittest.TestCase):
    def setUp(self):
        self.runtime = RuntimeRules()
        factory = dict(building(30, 0, 0, "industry"), cost_materials=200, cost_manpower=103, cost_fuel=40)
        for name, contents in {
            "unit_library": {},
            "building_library": {"Basic Factory": factory, "Factory Lvl 1": factory,
                                 "Factory Lvl 3": factory, "Workshop": factory},
            "tech_tree": {
                "first": {"max_lvl": 2, "building_cost_modifiers": [
                    {"building_families": ["Basic Factory", "Factory"], "increase": 0.25}]},
                "second": {"max_lvl": 1, "building_cost_modifiers": [
                    {"building_families": ["Basic Factory", "Factory"], "increase": 0.1}]},
            },
        }.items():
            self.runtime.libraries[name] = ActiveLibrary(self.runtime)
            self.runtime.libraries[name].update(contents)
        self.library = self.runtime.libraries["building_library"]
        self.enterContext(patch.object(c, "BASIC_FACTORY_BASE_COST_X", 100))
        self.enterContext(patch.object(politics, "axis_effect", return_value=0.8))

    def price(self, name, research):
        stats = queries.get_building_cost(name, "A", {}, self.library, {"A": {"research": research}})
        return {key: stats[key] for key in production_actions.COST_KEYS}

    def test_factory_cost_increases_stack_before_rounding_and_only_apply_to_matching_families(self):
        research = {"first": 4, "second": 1, "legacy": 1}
        for name in self.library:
            with self.subTest(name=name):
                baseline = ({"cost_materials": 200, "cost_manpower": 100, "cost_fuel": 0} if name == "Basic Factory"
                            else {key: self.library[name][key] for key in production_actions.COST_KEYS})
                increase = 0 if name == "Workshop" else 0.25 * 2 + 0.1
                self.assertEqual(self.price(name, research),
                                 {key: round(cost * 0.8 * (1 + increase)) for key, cost in baseline.items()})
        self.assertEqual(self.price("Factory Lvl 1", {"first": 0}), self.price("Factory Lvl 1", {}))

    def test_new_construction_uses_the_preview_price_and_refunds_the_original_payment(self):
        game = BackendState()
        game.world.runtime_rules = self.runtime
        game.session.player_country = "A"
        province = {"id": 1, "owner": "A", "cores": ["A"], "buildings": ["Basic Factory"]}
        game.world.map_data = game.world.id_to_province = {1: province}
        stockpile = {"materials": 500, "manpower": 500, "fuel": 500}
        country = game.world.nation_data["A"] = dict(stockpile, research={"factory": 1},
                                               research_queue=[{"tech_name": "first"}])
        queue = "building_queue"
        name = "Factory Lvl 1"
        intent = {"item_name": name, "order_type": "BUILDING"}
        original = production_actions.submit_production(game, "A", province, queue, intent)
        self.assertEqual(original.cost, self.price(name, {}))

        country["research"]["first"] = 1
        preview_price = self.price(name, country["research"])
        retained = production_actions.reconstruct_queue(game, "A", province, queue, [original.order])
        self.assertEqual(retained["items"], [original.order])
        self.assertEqual(retained["new_costs"], [])
        with self.assertRaises(ValueError):
            production_actions.reconstruct_queue(game, "A", province, queue, [intent, original.order])
        with self.assertRaises(ValueError):
            production_actions.reconstruct_queue(game, "A", province, queue, [intent, intent])
        draft = production_actions.reconstruct_queue(game, "A", province, queue, [intent])
        self.assertEqual(draft["cancelled"], [original.order])
        self.assertEqual(draft["new_costs"], [preview_price])

        production_actions.cancel_production(game, "A", province, queue, 0)
        new = production_actions.submit_production(game, "A", province, queue, intent)
        self.assertEqual(new.cost, preview_price)
        self.assertEqual({res: country[res] for res in stockpile},
                         {res: amount - preview_price[f"cost_{res}"] for res, amount in stockpile.items()})

        legacy = dict(original.order)
        legacy.pop("refund")
        province[queue].append(legacy)
        before = {res: country[res] for res in stockpile}
        production_actions.cancel_production(game, "A", province, queue, 1)
        self.assertEqual({res: country[res] - before[res] for res in before},
                         {res: original.cost[f"cost_{res}"] for res in before})

    def test_research_details_show_the_construction_cost_increase(self):
        effects = queries.get_tech_unlocks("first", 1, context=self.library)
        self.assertTrue(any("+25%" in text and "Basic Factory" in text and "Construction Cost" in text for text in effects))


class ResearchGraphRuleTests(unittest.TestCase):
    """Use an artificial tree so research rules stay independent of current content."""

    TREE = {
        "root": {"category": "INDUSTRY", "cost": 7, "max_lvl": 1, "req": {}, "years": [1800]},
        "middle": {"category": "INDUSTRY", "cost": 11, "max_lvl": 1, "req": {"root": 1}, "years": [1810]},
        "gated": {"category": "INDUSTRY", "cost": 13, "max_lvl": 3, "req": {"middle": 1},
                  "level_reqs": {"2": {"gate_a": 1}, "3": {"gate_b": 1}}, "years": [1820, 1830, 1840]},
        "gate_a": {"category": "INDUSTRY", "cost": 17, "max_lvl": 1, "req": {"gated": 1}, "years": [1825]},
        "gate_b": {"category": "INDUSTRY", "cost": 19, "max_lvl": 1, "req": {"gated": 2}, "years": [1835]},
        "unrelated": {"category": "INDUSTRY", "cost": 23, "max_lvl": 1, "req": {"root": 1}, "years": [1815]},
    }

    def test_selection_requires_each_link_and_charges_the_tech_cost(self):
        for tech, predecessor, required in (("middle", "root", 1), ("gated", "middle", 1),
                                            ("gate_a", "gated", 1), ("gate_b", "gated", 2)):
            with self.subTest(tech=tech):
                with self.assertRaises(ValueError):
                    queries.canonical_research_selection({"research": {}}, [tech], self.TREE)
                result = queries.canonical_research_selection(
                    {"research": {predecessor: required}}, [tech], self.TREE)
                self.assertEqual(result["projects"], [{"tech_name": tech, "points_remaining": self.TREE[tech]["cost"]}])

    def test_level_gates_block_only_the_level_they_guard(self):
        country = {"research": queries.edited_research_levels({}, "gated", 1, True, self.TREE)}
        with self.assertRaises(ValueError):
            queries.canonical_research_selection(country, ["gated"], self.TREE)
        country["research"]["gate_a"] = 1
        self.assertEqual(queries.canonical_research_selection(country, ["gated"], self.TREE)["projects"],
                         [{"tech_name": "gated", "points_remaining": self.TREE["gated"]["cost"]}])
        with self.assertRaises(ValueError):
            queries.canonical_research_selection(dict(country, research=dict(country["research"], gated=2)),
                                                 ["gated"], self.TREE)

    def test_editor_grants_only_the_prerequisites_of_the_requested_level(self):
        levels = queries.edited_research_levels({}, "gated", 1, True, self.TREE)
        self.assertEqual(levels, {"root": 1, "middle": 1, "gated": 1})
        levels = queries.edited_research_levels(levels, "gated", 3, True, self.TREE)
        self.assertEqual(levels, {"root": 1, "middle": 1, "gated": 3, "gate_a": 1, "gate_b": 1})

    def test_editor_removal_removes_only_dependent_levels(self):
        full = queries.edited_research_levels({}, "gated", 3, True, self.TREE)
        full["unrelated"] = 1
        removed = queries.edited_research_levels(full, "gate_b", 1, False, self.TREE)
        self.assertEqual((removed["gated"], removed["gate_a"], removed["gate_b"]), (2, 1, 0))
        removed = queries.edited_research_levels(full, "gate_a", 1, False, self.TREE)
        self.assertEqual((removed["gated"], removed["gate_a"], removed["gate_b"]), (1, 0, 0))
        removed = queries.edited_research_levels(full, "middle", 1, False, self.TREE)
        self.assertEqual((removed["root"], removed["unrelated"]), (1, 1))
        for tech in ("middle", "gated", "gate_a", "gate_b"):
            self.assertEqual(removed[tech], 0)

    def test_date_based_starts_use_each_year_as_an_exclusive_boundary(self):
        with patch.object(queries, "get_tech_tree", return_value=self.TREE):
            for tech, entry in self.TREE.items():
                for level, year in enumerate(entry["years"], 1):
                    with self.subTest(tech=tech, level=level):
                        self.assertLess(queries.get_time_appropriate_research(year)[tech], level)
                        self.assertGreaterEqual(queries.get_time_appropriate_research(year + 1)[tech], level)


class FactoryResearchContentTests(unittest.TestCase):
    def test_every_technology_has_one_ordered_year_for_each_level(self):
        for tech, entry in queries.get_tech_tree().items():
            with self.subTest(tech=tech):
                self.assertEqual(len(entry["years"]), entry["max_lvl"])
                self.assertEqual(entry["years"], sorted(entry["years"]))

    def test_every_gated_step_in_the_active_tree_is_enforced(self):
        tree = queries.get_tech_tree()
        for category in dict.fromkeys(entry["category"] for entry in tree.values()):
            for tech, locked, unlocked in research_lock_cases(tree, category):
                with self.subTest(tech=tech, level=unlocked[tech] + 1):
                    with self.assertRaises(ValueError):
                        queries.canonical_research_selection({"research": locked}, [tech], tree)
                    selection = queries.canonical_research_selection({"research": unlocked}, [tech], tree)
                    self.assertEqual(selection["projects"], [{"tech_name": tech, "points_remaining": tree[tech]["cost"]}])

    def test_output_bonus_records_name_real_targets_and_resources(self):
        library = queries.get_building_library()
        groups = {stats.get("group") for stats in library.values()}
        families = {queries.get_base_item_name(name) for name in library}
        for tech, entry in queries.get_tech_tree().items():
            for bonus in entry.get("building_output_bonuses", []):
                with self.subTest(tech=tech):
                    self.assertTrue(set(bonus.get("building_families", [])) <= families)
                    self.assertTrue(set(bonus.get("building_groups", [])) <= groups)
                    outputs = {*bonus.get("outputs", {}), *bonus.get("flat_outputs", {})}
                    self.assertTrue(outputs)
                    self.assertTrue(outputs <= set(c.ECON_RESOURCE_KEYS))

    def test_older_factory_projects_keep_progress_without_granting_the_new_technologies(self):
        project = {"tech_name": "factory", "points_remaining": 41}
        country = {"research": {"basic_factory": 1}, "research_queue": [project]}
        before = copy.deepcopy(country)
        result = queries.canonical_research_selection(country, ["factory"])
        self.assertEqual(result["projects"], [project])
        self.assertEqual(country, before)

    def test_a_country_with_too_many_projects_can_cancel_them_but_not_start_one(self):
        techs = [f"tech_{index}" for index in range(c.RESEARCH_SLOTS + 3)]
        tree = {tech: {"max_lvl": 1, "cost": 10, "years": [1800]} for tech in (*techs, "new")}
        country = {"research": {}, "research_queue": [{"tech_name": tech, "points_remaining": 5} for tech in techs]}
        kept = queries.canonical_research_selection(country, techs[1:], tree)["projects"]
        self.assertEqual([project["tech_name"] for project in kept], techs[1:])
        with self.assertRaises(ValueError):
            queries.canonical_research_selection(country, [*techs[1:], "new"], tree)

    def test_existing_save_and_missing_keys_preserve_research_without_bonus_grants(self):
        completed = queries.edited_research_levels({}, "factory", 9, True)
        for research in ({"factory": 2}, {"factory": 8, "bessemer_process": 1}, completed):
            game = sample_map_screen()
            game.world.nation_data["Avaria"]["research"] = dict(research)
            game.world.map_data[(7, 0, 0)]["buildings"] = ["Factory Lvl 1"]
            saved = json.loads(json.dumps(queries.build_save_dict(game)))
            loaded = queries.merge_country_templates(saved["nation_data"])
            self.assertEqual(loaded["Avaria"]["research"], research)
            for building_name in ("Basic Factory", "Factory Lvl 1"):
                self.assertEqual(queries.get_building_output(building_name, loaded["Avaria"]["research"]),
                                 queries.get_building_output(building_name, research))

    def test_completion_changes_yields_without_mutating_building_data(self):
        library = {"Basic Factory": building(31, 7, 5, "industry"), "Factory Lvl 1": building(47, 11, 13, "industry")}
        original = copy.deepcopy(library)
        tree = {"upgrade": {"max_lvl": 1, "cost": 1, "years": [1800], "building_output_bonuses": [
            {"building_families": ["Basic Factory"], "flat_outputs": {"materials": 19}}]}}
        game = map_double(nation_data={"A": {"research": {},
            "research_queue": [{"tech_name": "upgrade", "points_remaining": 1}]}},
            time_manager=SimpleNamespace(year=2000, month_index=0, day=1), scenario_settings={},
            player_country="A", show_feedback=Mock())
        with patch.object(queries, "get_tech_tree", return_value=tree), \
                patch.object(queries, "get_building_library", return_value=library):
            research_processor.process_national_research(game)
            country = game.world.nation_data["A"]
            self.assertEqual(country["research"]["upgrade"], 1)
            self.assertEqual(queries.get_building_output("Basic Factory", country["research"], library)["materials"], 31 + 19)
            self.assertEqual(queries.get_building_output("Factory Lvl 1", country["research"], library)["materials"], 47)
        self.assertEqual(library, original)

    def test_active_world_bonuses_do_not_leak_between_worlds(self):
        def library_with_bonus(amount):
            runtime = RuntimeRules()
            for name, contents in {
                "unit_library": {}, "building_library": {"Fixture": building(12, 0, 0, "custom")},
                "tech_tree": {"upgrade": {"max_lvl": 1, "building_output_bonuses": [
                    {"building_groups": ["custom"], "outputs": {"materials": amount}}]}}}.items():
                runtime.libraries[name] = ActiveLibrary(runtime)
                runtime.libraries[name].update(contents)
            return runtime.libraries["building_library"]
        for amount in (0.25, 2.0, 0.25):
            library = library_with_bonus(amount)
            self.assertEqual(queries.get_building_output("Fixture", {"upgrade": 1}, library)["materials"],
                             12 * (1 + amount))


class OutputResearchScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        cls.controller, cls.surface = app_harness.boot()
        cls.game = app_harness.boot_map()

    def setUp(self):
        self.enterContext(patch.object(self.game.world, "nation_data", copy.deepcopy(self.game.world.nation_data)))
        self.country = next(iter(queries.get_living_nations(self.game.world.map_data)))
        self.enterContext(patch.object(self.game.session, "player_country", self.country))
        self.enterContext(patch.object(self.game.session, "mode", LOCAL_PLAY))
        self.enterContext(patch.object(self.game.session, "tactical_mode", False))
        self.enterContext(patch.object(self.game, "viewing_research_country", "", create=True))
        self.game.world.nation_data[self.country].update(research={"basic_factory": 1}, research_queue=[], research_progress={})

    def test_research_nodes_open_details_and_start_the_authoritative_project(self):
        from screens.game.research import Research_Screen
        tree = queries.get_tech_tree(self.game)
        techs = [key for key, entry in tree.items() if entry["category"] == "INDUSTRY" and entry["max_lvl"] == 1]
        self.assertTrue(techs)
        screen = Research_Screen()
        for tech in techs:
            with self.subTest(tech=tech):
                country = self.game.world.nation_data[self.country]
                levels = queries.edited_research_levels({}, tech, 1, True, context=self.game)
                levels.pop(tech)
                country.update(research=levels, research_queue=[], research_progress={})
                screen.start_research(self.game)
                screen.set_category("INDUSTRY")
                button = next(button for button in screen.elements
                              if getattr(button, "is_tech_node", False)
                              and button.text == screen.get_display_name(tech, 1))
                with patch("screens.game.research._run_pygame_sub_screen"):
                    button.callback()
                details = screen.details_screen
                self.assertEqual(details.node["tech_key"], tech)
                self.assertEqual(details.node["status"], "AVAILABLE")
                with patch.object(queries, "get_building_output", side_effect=AssertionError("frame output rules")):
                    details.draw(self.surface)
                details.start_research()
                self.assertEqual(country["research_queue"], [{"tech_name": tech, "points_remaining": tree[tech]["cost"]}])
                self.assertNotIn(tech, country["research"])

    def test_production_prepares_effective_yields_once_and_keeps_library_data_unchanged(self):
        from screens.game.production import Production_Screen
        library = {"Basic Factory": building(31, 7, 5, "industry"),
                   "Factory Lvl 1": dict(building(47, 11, 13, "industry"), req="Basic Factory")}
        original = copy.deepcopy(library)
        multipliers = {"materials": 1.5, "manpower": 1.25, "fuel": 2}
        tree = {"fixture_bonus": {"max_lvl": 1, "building_output_bonuses": [
            {"building_groups": ["industry"],
             "outputs": {res: value - 1 for res, value in multipliers.items()}}]}}
        self.game.world.nation_data[self.country]["research"] = {"basic_factory": 1, "factory": 1, "fixture_bonus": 1}
        province = copy.deepcopy(next(province for province in self.game.world.map_data.values()
                                      if province.get("owner") == self.country))
        province.update(buildings=["Basic Factory"], cores=[], building_queue=[], unit_queue=[])
        with (patch.object(queries, "get_building_library", return_value=library),
              patch.object(queries, "get_tech_tree", return_value=tree)):
            screen = Production_Screen()
            screen.start_with_province(province, self.game)
            stats = next(stats for _, stats, _, kind in screen.active_bars
                         if kind == "BUILDING" and stats.get("group") == "industry")
            for res in c.ECON_RESOURCE_KEYS:
                self.assertEqual(stats["previous_yields"][res],
                                 int(library["Basic Factory"][f"prod_{res}"] * multipliers[res]
                                     * NON_CORE_BUILDING_CENTRE))
                self.assertEqual(stats[f"prod_{res}"],
                                 int(library["Factory Lvl 1"][f"prod_{res}"] * multipliers[res]
                                     * NON_CORE_BUILDING_CENTRE))
            with patch.object(queries, "get_province_building_output", side_effect=AssertionError("frame output rules")):
                screen.update()
                screen.draw(self.surface)
        self.assertEqual(library, original)


if __name__ == "__main__":
    unittest.main()

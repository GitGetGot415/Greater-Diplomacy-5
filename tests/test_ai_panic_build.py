"""Which unit the AI panic-builds on a threatened core, chosen from data.

The panic unit used to be the best tier of the Militia family, by name. With
militia set to two turns no panic build ever happened, and another unit made to
build in one turn was never considered. Now any buildable land unit that builds
in one turn and can be recruited in the province qualifies, and the purchase
loop's own valuation picks among them.

Legality is patched here: production_actions.prepare_production owns it, and
these tests are about the choice, not the recruitment rules.
"""

import unittest
from unittest.mock import patch

from data import queries
import data.constants as c
from map_logic.actions import production_actions
from map_logic.ai import ai_construction, ai_unit_eval
from tests.stub_map_screen import MapDouble, fill_state_defaults


def value(name, score, time=1, role=ai_unit_eval.ROLE_LINE):
    stats = {"production_time": time, "cost_materials": 10, "cost_manpower": 10, "cost_fuel": 0}
    return ai_unit_eval.UnitValue(name=name, role=role, score=score, combat=1.0, offense=0.5,
                                  durability=1.0, soak=100, pain=1.0, stats=stats, naval=False)


def legal_only(*names):
    """A stand-in prepare_production that accepts only these unit types."""
    def check(_context, _country, _prov, _queue, intent, **_kw):
        if intent["unit_type"] not in names:
            raise ValueError("That province cannot recruit this unit.")
    return patch.object(production_actions, "prepare_production", side_effect=check)


class PanicUnitChoiceTests(unittest.TestCase):
    def pick(self, candidates, legal):
        with legal_only(*legal):
            return ai_construction._panic_unit(None, "Avaria", {"id": 1}, candidates, {})

    def test_the_best_one_turn_unit_wins(self):
        candidates = {"Militia": value("Militia", 1.0), "Cavalry": value("Cavalry", 2.0)}
        self.assertEqual(self.pick(candidates, ("Militia", "Cavalry")), "Cavalry")

    def test_a_unit_that_takes_longer_is_never_panic_built(self):
        candidates = {"Militia": value("Militia", 1.0, time=2),
                      "Tanks": value("Tanks", 9.0, time=6, role=ai_unit_eval.ROLE_ASSAULT)}
        self.assertIsNone(self.pick(candidates, ("Militia", "Tanks")))

    def test_slow_militia_leave_the_job_to_another_one_turn_unit(self):
        candidates = {"Militia": value("Militia", 5.0, time=2), "Cavalry": value("Cavalry", 1.0)}
        self.assertEqual(self.pick(candidates, ("Militia", "Cavalry")), "Cavalry")

    def test_a_unit_the_province_cannot_recruit_is_skipped(self):
        candidates = {"Militia": value("Militia", 1.0), "Cavalry": value("Cavalry", 2.0)}
        self.assertEqual(self.pick(candidates, ("Militia",)), "Militia")

    def test_ships_and_aircraft_are_not_panic_builds(self):
        candidates = {"Boat": value("Boat", 9.0, role=ai_unit_eval.ROLE_NAVAL),
                      "Plane": value("Plane", 9.0, role=ai_unit_eval.ROLE_AIR),
                      "Militia": value("Militia", 1.0)}
        self.assertEqual(self.pick(candidates, ("Boat", "Plane", "Militia")), "Militia")


class Screen(MapDouble):
    def __init__(self):
        home = {"id": 1, "json_key": "1", "owner": "Avaria", "cores": ["Avaria"],
                "neighbors": [2], "units": [], "unit_queue": [], "building_queue": [],
                "buildings": ["Basic Factory"], "terrain": "plains", "is_coastal": False}
        border = {"id": 2, "json_key": "2", "owner": "Borland", "cores": ["Borland"],
                  "neighbors": [1], "units": [{"type": "Rifles", "owner": "Borland", "health": 100}],
                  "unit_queue": [], "building_queue": [], "buildings": [], "terrain": "plains",
                  "is_coastal": False}
        self.world.map_data = {"1": home, "2": border}
        self.world.id_to_province = {1: home, 2: border}
        self.world.scenario_settings = {"fog_of_war": False}
        self.world.nation_data = {
            "Avaria": {"at_war_with": ["Borland"], "puppets": [], "master": "", "faction": "",
                       "research": {}, "materials": 10000, "manpower": 10000, "fuel": 10000},
            "Borland": {"at_war_with": ["Avaria"], "puppets": [], "master": "", "faction": "",
                        "research": {}},
        }
        fill_state_defaults(self)


class PanicBuildTests(unittest.TestCase):
    def setUp(self):
        self.screen = Screen()
        self.home = self.screen.world.id_to_province[1]
        self.data = self.screen.world.nation_data["Avaria"]

    def run_pass(self, *names):
        """Runs the pass with these units on offer and returns the force counts by role."""
        candidates = {name: value(name, score) for score, name in enumerate(names, 1)}

        def submit(_context, _country, prov, queue, intent, **_kw):
            prov[queue].append({"unit_type": intent["unit_type"], "turns_remaining": 1})
        with legal_only(*names), patch.object(production_actions, "submit_production", side_effect=submit):
            return ai_construction._panic_build_and_tally_forces(
                self.screen, "Avaria", self.data, [self.home], {name: v.stats for name, v in candidates.items()},
                {"upk_man": 0, "upk_mat": 0, "upk_fuel": 0}, {name: v.role for name, v in candidates.items()},
                panic_candidates=candidates)["role_counts"]

    def queued(self):
        return [item["unit_type"] for item in self.home["unit_queue"]]

    def order(self, **refund):
        self.home["unit_queue"] = [{"unit_type": "Fixture Tanks", "turns_remaining": 3, "refund": refund}]

    def test_the_chosen_unit_is_what_gets_queued(self):
        self.run_pass("Militia", "Cavalry")
        self.assertEqual(self.queued(), ["Cavalry"])

    def test_an_enemy_under_fog_does_not_set_it_off(self):
        self.screen.world.scenario_settings["fog_of_war"] = True
        self.run_pass("Militia")
        self.assertEqual(self.queued(), [])
        self.home["units"] = [{"type": "Rifles", "owner": "Avaria", "health": 100}]
        self.run_pass("Militia")
        self.assertEqual(self.queued(), ["Militia"], "a unit on the tile sees the enemy next to it")

    def test_the_unit_is_counted_once(self):
        counts = self.run_pass("Militia")
        self.assertEqual(self.queued(), ["Militia"])
        self.assertEqual(counts, {ai_unit_eval.ROLE_LINE: 1.0})

    def test_only_a_unit_that_can_come_ashore_sets_it_off(self):
        for unit_type, expected in (("Destroyer", []), ("Convoy", ["Militia"])):
            with self.subTest(unit_type=unit_type):
                self.home["unit_queue"] = []
                self.screen.world.id_to_province[2]["units"] = [
                    {"type": unit_type, "owner": "Borland", "health": 100}]
                with patch.object(queries, "is_warship", side_effect=lambda name, **_kw: name == "Destroyer"):
                    self.run_pass("Militia")
                self.assertEqual(self.queued(), expected)

    def test_a_queue_is_kept_when_the_new_unit_cannot_be_paid_for(self):
        self.data["materials"] = 0
        self.order()
        self.run_pass("Militia")
        self.assertEqual(self.queued(), ["Fixture Tanks"])

    def test_the_refund_of_the_old_queue_helps_to_pay(self):
        self.data["materials"] = 0
        self.order(cost_materials=10)
        self.run_pass("Militia")
        self.assertEqual(self.queued(), ["Militia"])


def fighter(owner, attack, health):
    """A unit read entirely from its own fields; no library entry backs it."""
    return {"type": "Fixture Rifles", "owner": owner, "attack": attack, "defense": 0,
            "health": health, "max_health": health, "speed": 1}


class RushTests(unittest.TestCase):
    """A rush against a new one-turn unit, judged by the shared battle forecast.

    One enemy of 1000 health stands next door. Attack decides each fixture
    fight, so the results do not depend on unit tuning.
    """

    LIBRARY = {name: {"attack": attack, "defense": 0, "health": health, "speed": 1, "production_time": turns,
                      "cost_materials": 10, "cost_manpower": 10, "cost_fuel": 0}
               for name, attack, health, turns in (
                   ("Quick", 1, 10, 1),          # loses to the enemy
                   ("Quick Strong", 10000, 10000, 1),
                   ("Slow", 1, 10, 2),           # loses to the enemy
                   ("Slow Strong", 1000000, 1000000, 2),
                   ("Long Strong", 1000000, 1000000, 6))}

    def setUp(self):
        self.screen = Screen()
        self.home = self.screen.world.id_to_province[1]
        self.screen.world.id_to_province[2]["units"] = [fighter("Borland", attack=1000, health=1000)]
        self.enterContext(patch.object(c, "RUSHED_TRAINING_HEALTH_PENALTY", 0.5))
        self.enterContext(patch.object(queries, "get_unit_library", return_value=self.LIBRARY))
        self.enterContext(patch.object(queries, "is_unit_unlocked", return_value=True))
        self.enterContext(patch.object(production_actions, "recruitment_site_error", return_value=None))

    def train(self, unit_type, turns_remaining, **fields):
        self.home["unit_queue"] = [{"unit_type": unit_type, "turns_remaining": turns_remaining, "refund": {}, **fields}]

    def run_pass(self, *names):
        """Runs the pass with these units on offer and returns the queue as (unit, turns left, rushed)."""
        candidates = {name: ai_unit_eval.UnitValue(
            name=name, role=ai_unit_eval.ROLE_LINE, score=1.0, combat=1.0, offense=0.5, durability=1.0, soak=100,
            pain=1.0, stats=self.LIBRARY[name], naval=False) for name in names}
        ai_construction._panic_build_and_tally_forces(
            self.screen, "Avaria", self.screen.world.nation_data["Avaria"], [self.home], self.LIBRARY,
            {"upk_man": 0, "upk_mat": 0, "upk_fuel": 0}, dict.fromkeys(self.LIBRARY, ai_unit_eval.ROLE_LINE),
            panic_candidates=candidates)
        return [(item["unit_type"], item["turns_remaining"], production_actions.is_rushed(item))
                for item in self.home["unit_queue"]]

    def test_a_unit_is_rushed_when_it_saves_the_tile_and_a_new_unit_would_not(self):
        self.train("Long Strong", 2)
        self.assertEqual(self.run_pass("Quick"), [("Long Strong", 1, True)])

    def test_an_equal_result_keeps_the_unit_in_training(self):
        self.train("Slow Strong", 2)
        self.assertEqual(self.run_pass("Quick Strong"), [("Slow Strong", 1, True)])

    def test_a_new_unit_replaces_one_that_a_rush_leaves_too_weak(self):
        self.train("Slow", 2)
        self.assertEqual(self.run_pass("Quick Strong"), [("Quick Strong", 1, False)])

    def test_the_rush_penalty_decides_too(self):
        self.train("Slow Strong", 2)
        with patch.object(c, "RUSHED_TRAINING_HEALTH_PENALTY", 1):  # Arrives with almost no health.
            self.assertEqual(self.run_pass("Quick Strong"), [("Quick Strong", 1, False)])

    def test_a_rush_that_is_too_late_is_not_made(self):
        self.train("Long Strong", 3)
        self.assertEqual(self.run_pass("Quick Strong"), [("Quick Strong", 1, False)])

    def test_a_tile_that_holds_keeps_normal_training(self):
        self.home["units"] = [fighter("Avaria", attack=1000000, health=1000000)]
        for turns in (2, 3):
            with self.subTest(turns=turns):
                self.train("Long Strong", turns)
                self.assertEqual(self.run_pass("Quick Strong"), [("Long Strong", turns, False)])

    def test_an_earlier_rush_is_never_taken_back(self):
        self.train("Long Strong", 2, normal_turns=6)
        self.assertEqual(self.run_pass(), [("Long Strong", 2, True)])

    def test_without_a_one_turn_unit_a_new_two_turn_unit_is_rushed(self):
        self.assertEqual(self.run_pass("Slow Strong", "Long Strong"), [("Slow Strong", 1, True)])

    def test_a_new_two_turn_unit_is_not_rushed_to_a_tile_that_holds(self):
        self.home["units"] = [fighter("Avaria", attack=1000000, health=1000000)]
        self.assertEqual(self.run_pass("Slow Strong"), [])

    def test_a_new_two_turn_unit_that_would_lose_is_not_bought(self):
        self.train("Long Strong", 5)
        self.assertEqual(self.run_pass("Slow"), [("Long Strong", 5, False)])


class QueueClearingTests(unittest.TestCase):
    """A queue on a tile under attack is cleared only when the tile will fall.

    A captured province keeps its queues and the captor finishes them, so
    clearing a queue the enemy is about to take is a refund; clearing one on a
    tile that holds throws away progress. The pass now asks the shared battle
    forecast movement retreats by, instead of comparing raw strength sums.
    """

    REFUND = {"cost_materials": 40, "cost_manpower": 30, "cost_fuel": 0}

    def fight(self, ours, theirs):
        screen = Screen()
        home = screen.world.id_to_province[1]
        home["units"] = [ours, theirs]
        home["unit_queue"] = [{"unit_type": "Fixture Rifles", "turns_remaining": 3,
                               "refund": dict(self.REFUND)}]
        data = screen.world.nation_data["Avaria"]
        ai_construction._panic_build_and_tally_forces(
            screen, "Avaria", data, [home], {}, {"upk_man": 0, "upk_mat": 0, "upk_fuel": 0}, {})
        return home, data

    def test_a_tile_the_forecast_holds_keeps_its_queue(self):
        # The enemy hits hard but dies to the first return volley, while ours
        # outlasts that volley. Raw strength reads this as a losing fight.
        enemy_attack = 100
        ours = fighter("Avaria", attack=1, health=enemy_attack + 1)
        theirs = fighter("Borland", attack=enemy_attack, health=1)
        self.assertGreater(queries.calculate_unit_strength(theirs),
                           queries.calculate_unit_strength(ours))
        home, data = self.fight(ours, theirs)
        self.assertEqual(len(home["unit_queue"]), 1)
        self.assertEqual(data["materials"], 10000)

    def test_a_tile_about_to_fall_is_cleared_and_refunded(self):
        home, data = self.fight(fighter("Avaria", attack=1, health=10),
                                fighter("Borland", attack=1000, health=1000))
        self.assertEqual(home["unit_queue"], [])
        self.assertEqual(data["materials"], 10000 + self.REFUND["cost_materials"])
        self.assertEqual(data["manpower"], 10000 + self.REFUND["cost_manpower"])


if __name__ == "__main__":
    unittest.main()

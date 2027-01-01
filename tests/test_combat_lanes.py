"""The lane model: a tile is a container that splits into duels.

The rule, from the request that specified it:

    Instead of all units on a tile rolling attacks against one another in a big
    formulaic pot, the tile acts as a container that dynamically creates lanes
    between specific factions based on their diplomatic relationships. The
    terrain-adjusted tile combat width is distributed among active lanes. Damage dealt by
    A in lane 1 strictly applies to X; B in lane 2 takes zero. Only so many
    units can enter a lane at a time; the rest wait in reserve until active
    units shatter or retreat.

Three fixtures were given with it, and the first three tests here are those
fixtures. They are also what rules two simpler models out. Pairing every hostile
country gives the alliance case four duels of quarter width, because in a real
alliance war A is at war with both X and Y. Pairing the allies off one-to-one
instead gives two, but then A can never touch Y even though both are standing
here at war -- the "strange how that works" save, where Germany and the United
Kingdom shared a province and fought different people. A lane is between two
SIDES, and every hostile pair on the tile is inside one.

tests/test_multiparty_combat.py holds the damage arithmetic and the bystander
rules; this file is the spec for lane construction, width, reserves and
determinism.
"""

from data import queries
import unittest
from unittest import mock


import data.constants as c
from map_logic.system32 import combat_forecast, combat_processor, combat_rules

from ui.panels.sidebar_info import unit_roster_row

from tests.combat_fixtures import damage_taken, StubBattleMap, unit

from tests.combat_fixtures import install_neutral_territory

# Territory damage is a politics rule; these tests measure combat mechanics.
install_neutral_territory(globals())


def tile(screen, troops, owner=None):
    """One province holding everyone, in the order the countries were listed."""
    everyone = [u for side in troops.values() for u in side]
    return screen.add_province("p1", owner or next(iter(troops)), units=everyone)


def pairs_of(battle):
    """Every country pair that shares a lane -- who can actually shoot whom."""
    return [frozenset((mine, theirs)) for lane in battle.lanes
            for mine in lane.a.countries for theirs in lane.b.countries]


def sides_of(battle):
    return [(frozenset(lane.a.countries), frozenset(lane.b.countries))
            for lane in battle.lanes]


def side_for(battle, country):
    """The first LaneSide `country` fights on anywhere in this battle."""
    for lane in battle.lanes:
        for side in (lane.a, lane.b):
            if country in side.countries:
                return side
    return None


def member_for(battle, country):
    """`country`'s own half of the first side it fights on: its slots and units."""
    side = side_for(battle, country)
    if side is None:
        return None
    return next(m for m in side.members if m.country == country)


def alliance_tile(per_country=8):
    """A and B allied against X and Y allied, everyone at war across the divide."""
    screen = StubBattleMap()
    for name, faction in (("A", "Front A"), ("B", "Front A"), ("X", "Front X"), ("Y", "Front X")):
        enemies = ["X", "Y"] if name in ("A", "B") else ["A", "B"]
        screen.add_country(name, at_war_with=enemies)
        queries.set_country_faction(screen.world.nation_data, name, faction)

    troops = {n: [unit(n, attack=10) for _ in range(per_country)]
              for n in ("A", "B", "X", "Y")}
    return screen, tile(screen, troops), troops


def free_for_all_tile(per_country=8):
    """A, B and C mutually hostile: the triangular front."""
    screen = StubBattleMap()
    for name in ("A", "B", "C"):
        screen.add_country(name, at_war_with=[n for n in ("A", "B", "C") if n != name])

    troops = {n: [unit(n, attack=10) for _ in range(per_country)] for n in ("A", "B", "C")}
    return screen, tile(screen, troops), troops


class TheFixturesFromTheRequestTests(unittest.TestCase):
    def test_two_allies_against_two_allies_form_one_lane(self):
        screen, prov, _troops = alliance_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(len(battle.lanes), 1)
        self.assertEqual(sides_of(battle), [(frozenset(("A", "B")), frozenset(("X", "Y")))])
        self.assertEqual(battle.lanes[0].slots, c.COMBAT_WIDTH // 2)

    def test_everyone_at_war_here_is_in_the_lane_together(self):
        """The regression guard, and the bug from 'strange how that works'.

        Two earlier models both failed this. Pairing on the four hostility edges
        gives four duels of quarter width. Pairing the coalitions off member to
        member gives two, but leaves A unable to touch Y and B unable to touch X
        while all four stand on the same tile at war -- which is how Germany and
        the United Kingdom shared province 640 and fought different people.
        """
        screen, prov, _troops = alliance_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(set(pairs_of(battle)),
                         {frozenset(("A", "X")), frozenset(("A", "Y")),
                          frozenset(("B", "X")), frozenset(("B", "Y"))})

    def test_three_mutually_hostile_powers_form_a_triangle(self):
        screen, prov, _troops = free_for_all_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(set(pairs_of(battle)),
                         {frozenset(("A", "B")), frozenset(("B", "C")),
                          frozenset(("A", "C"))})
        for lane in battle.lanes:
            self.assertEqual(lane.slots, max(c.MIN_LANE_SLOTS_PER_SIDE,
                                             c.COMBAT_WIDTH // 6))


class WidthTests(unittest.TestCase):
    def test_forecast_uses_the_scenarios_defense_floor(self):
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])
        floor = 0.9 if c.DEFENSE_AT_ZERO_HEALTH < 0.5 else 0.1
        screen.world.scenario_settings["defense_at_zero_health"] = floor
        attacker = unit("A", attack=30, health=100)
        defender = unit("B", attack=0, health=100, defense=20)
        defender["health"] = 50
        province = screen.add_province("p1", "A", units=[attacker, defender])

        estimate = combat_forecast.simulate_combat([province["units"]], screen.world.nation_data, province=province, max_turns=0)
        combat_processor.process_combat(screen)

        expected_health = 50 - (30 - 20 * (floor + (1 - floor) * 0.5))
        self.assertAlmostEqual(defender["health"], expected_health)
        self.assertAlmostEqual(estimate["sides"][0][1]["health"], expected_health)

    def test_meeting_engagement_uses_the_narrower_terrain_in_either_direction(self):
        for terrains in (("mountain", "plains"), ("plains", "mountain"),
                         ("plains", "plains"), ("hills", "hills")):
            with self.subTest(terrains=terrains):
                screen = StubBattleMap()
                screen.add_country("A", at_war_with=["B"])
                screen.add_country("B", at_war_with=["A"])
                width = min(combat_rules.combat_width_for_terrain(t)
                            for t in terrains)
                slots = combat_rules.lane_slots(1, width)
                troops = [[unit(n, attack=10) for _ in range(width + 1)]
                          for n in ("A", "B")]
                provinces = [screen.add_province(
                    pid, n, units=side, terrain=terrain)
                    for pid, n, side, terrain in zip(
                        ("p1", "p2"), ("A", "B"), troops, terrains)]

                combat_processor.resolve_meeting_engagement(
                    *provinces, *troops, screen.world.nation_data)

                for side in troops:
                    self.assertAlmostEqual(damage_taken(side), 10.0 * slots)
                    # Only the front rank fights, so only its units are damaged.
                    self.assertEqual(sum(u["health"] < u["max_health"]
                                         for u in side), slots)

    def test_explicit_width_overrides_terrain_and_unknown_terrain_uses_default(self):
        screen, prov, _ = alliance_tile(per_country=c.COMBAT_WIDTH)
        for terrain in (None, "unknown", "mountain", "plains"):
            with self.subTest(terrain=terrain):
                battle = combat_rules.build_battle(
                    [prov["units"]], screen.world.nation_data,
                    width=c.COMBAT_WIDTH, terrain=terrain)
                self.assertEqual(battle.lanes[0].slots,
                                 combat_rules.lane_slots(1, c.COMBAT_WIDTH))
        for terrain in (None, "unknown"):
            self.assertEqual(combat_rules.combat_width_for_terrain(terrain),
                             c.COMBAT_WIDTH)

    def test_prediction_and_resolution_apply_the_same_terrain_width(self):
        from ui.rendering import combat_bubbles

        for terrain in ("mountain", "plains", "hills"):
            with self.subTest(terrain=terrain):
                screen, prov, _ = alliance_tile(per_country=c.COMBAT_WIDTH)
                prov["terrain"] = terrain
                estimate = combat_bubbles._simulate_combat(
                    [prov["units"]], screen.world.nation_data, province=prov,
                    max_turns=0)
                combat_processor.process_combat(screen)
                self.assertEqual([u["health"] for u in estimate["sides"][0]],
                                 [u["health"] for u in prov["units"]])

    def test_terrain_selects_the_shared_combat_width(self):
        for terrain, expected in (
                ("mountain", c.COMBAT_WIDTH_BY_TERRAIN["mountain"]),
                ("plains", c.COMBAT_WIDTH_BY_TERRAIN["plains"]),
                ("hills", c.COMBAT_WIDTH)):
            with self.subTest(terrain=terrain):
                self.assertEqual(
                    combat_rules.combat_width_for_terrain(terrain), expected)

        self.assertEqual(combat_rules.combat_width_for_terrain("Plains"),
                         c.COMBAT_WIDTH_BY_TERRAIN["plains"])

    def test_tile_battle_uses_its_terrain_width(self):
        for terrain in ("mountain", "plains", "hills"):
            with self.subTest(terrain=terrain):
                screen = StubBattleMap()
                screen.add_country("A", at_war_with=["B"])
                screen.add_country("B", at_war_with=["A"])
                squad = [unit("A", attack=10) for _ in range(30)]
                target = [unit("B", attack=0)]
                province = screen.add_province(
                    "p1", "A", units=squad + target, terrain=terrain)
                width = combat_rules.combat_width_for_terrain(terrain)
                side_slots = max(c.MIN_LANE_SLOTS_PER_SIDE, width // 2)

                battle = combat_rules.build_battle(
                    [province["units"]], screen.world.nation_data,
                    terrain=province["terrain"])
                self.assertEqual(len(side_for(battle, "A").front), side_slots)
                self.assertEqual(battle.width, side_slots + 1)

                combat_processor.process_combat(screen)
                self.assertAlmostEqual(
                    damage_taken(target), 10.0 * side_slots, places=6)

    def test_width_is_split_between_lanes(self):
        for lanes, expected in ((1, c.COMBAT_WIDTH // 2), (2, c.COMBAT_WIDTH // 4)):
            self.assertEqual(combat_rules.lane_slots(lanes), expected)

    def test_a_lane_never_falls_below_the_floor(self):
        self.assertEqual(combat_rules.lane_slots(99), c.MIN_LANE_SLOTS_PER_SIDE)

    def test_allies_share_the_width_they_can_use(self):
        """Nine units and one should field six, not four.

        Splitting a side's allowance evenly is the obvious rule and it wastes
        the half the small ally has no bodies for. share_slots hands the
        leftovers back, so the width ends up where the troops are.
        """
        self.assertEqual(combat_rules.share_slots([9, 1], 6), [5, 1])

    def test_an_ally_can_never_be_pushed_below_an_even_split(self):
        """The other half of the same rule, and the reason it is max-min fair.

        However many units the big ally brings, it cannot take more than its
        even share off one that can use it. Six slots between two countries that
        both want five is three each -- the 50/50 point -- and fifty units on
        one side does not move it.
        """
        self.assertEqual(combat_rules.share_slots([5, 5], 6), [3, 3])
        self.assertEqual(combat_rules.share_slots([50, 5], 6), [3, 3])

    def test_every_ally_present_gets_into_the_fight(self):
        """Four allies and two slots: the floor gives way, not the ally.

        The same call MIN_LANE_SLOTS_PER_SIDE makes one level up. A country that
        marched here and is standing in the battle is in the battle, even when
        that means the side fields more than its allowance.
        """
        self.assertEqual(combat_rules.share_slots([9, 1, 1, 1], 2), [1, 1, 1, 1])

    def test_a_small_ally_is_not_squeezed_out_by_a_large_one(self):
        """The whole point of sharing rather than halving.

        Under the pot this replaced, SMALL's two units stood in the same fight
        as BIG's fifty and had the enemy volley divided across all fifty-two
        bodies. Here SMALL holds its own slots on the shared front.
        """
        screen = StubBattleMap()
        screen.add_country("BIG", at_war_with=["X"])
        screen.add_country("SMALL", at_war_with=["X"])
        screen.add_country("X", at_war_with=["BIG", "SMALL"])
        queries.set_country_faction(screen.world.nation_data, 'BIG', 'Front BIG')
        queries.set_country_faction(screen.world.nation_data, 'SMALL', 'Front BIG')

        troops = {"BIG": [unit("BIG", attack=10) for _ in range(50)],
                  "SMALL": [unit("SMALL", attack=10) for _ in range(2)],
                  "X": [unit("X", attack=10) for _ in range(20)]}
        prov = tile(screen, troops, owner="BIG")

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        small = member_for(battle, "SMALL")
        big = member_for(battle, "BIG")

        self.assertIsNotNone(small, "the small ally was pushed out of the fight")
        self.assertEqual(len(small.front), len(troops["SMALL"]))
        # Sharing, not halving: BIG takes the width SMALL has no bodies for,
        # rather than the two of them cutting the side in half and BIG fielding
        # three while SMALL wastes one.
        self.assertEqual(small.slots + big.slots, battle.lanes[0].slots)
        self.assertGreater(big.slots, small.slots)

    def test_one_unit_holds_at_most_one_front_slot(self):
        """Or a country at war with two powers here fires the same units twice."""
        screen, prov, _troops = free_for_all_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        seated = [u for lane in battle.lanes
                  for side in (lane.a, lane.b)
                  for u in side.front]

        self.assertEqual(len(seated), len({id(u) for u in seated}))
        self.assertEqual(battle.width, len(seated))

    def test_every_lane_is_covered_before_any_lane_gets_depth(self):
        """Nobody dodges a fight by concentrating everything elsewhere.

        Without this a country could put its whole army into one duel, leave the
        others with an empty side, and spend the turn untouched by an enemy that
        had committed to fighting it.
        """
        screen, prov, _troops = free_for_all_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(len(battle.lanes), 3)
        for lane in battle.lanes:
            self.assertTrue(lane.a.front and lane.b.front)


class ReserveTests(unittest.TestCase):
    def test_a_reserve_deals_no_damage_and_takes_none(self):
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        deep = [unit("A", attack=10) for _ in range(queries.typical_lane_slots() + 5)]
        thin = [unit("B", attack=10)]
        prov = tile(screen, {"A": deep, "B": thin})

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        side = side_for(battle, "A")
        reserve_ids = {id(u) for u in side.reserve}

        self.assertEqual(len(side.front), queries.typical_lane_slots())
        self.assertEqual(len(side.reserve), 5)

        combat_processor.process_combat(screen)

        # B's whole volley goes to the front rank; the reserve is untouched, and
        # did not add its attack to A's either.
        self.assertEqual(damage_taken([u for u in deep if id(u) in reserve_ids]), 0)
        self.assertAlmostEqual(damage_taken(thin), 10.0 * queries.typical_lane_slots(), places=6)

    def test_depth_no_longer_thins_an_enemy_volley(self):
        """The exploit the lane model closes.

        Damage divides across the front rank, not the stack, so the hundredth
        body behind the line protects nobody. Under the pot, adding bodies was
        the cheapest defensive move in the game.
        """
        def damage_to_front(extra_bodies):
            screen = StubBattleMap()
            screen.add_country("A", at_war_with=["B"])
            screen.add_country("B", at_war_with=["A"])
            defenders = [unit("A", attack=0) for _ in range(queries.typical_lane_slots() + extra_bodies)]
            attackers = [unit("B", attack=60)]
            tile(screen, {"A": defenders, "B": attackers})
            combat_processor.process_combat(screen)
            return damage_taken(defenders)

        self.assertAlmostEqual(damage_to_front(0), damage_to_front(40), places=6)

    def test_a_unit_held_back_by_its_commander_is_fielded_last(self):
        """RESERVE orders the queue; it does not shorten it.

        With a full rank of unheld men there is somebody to take the slot, so
        the held one waits -- even though its attack would otherwise put it
        first. See test_holding_back_does_not_shrink_the_width for the other
        half of the rule.
        """
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        held = unit("A", attack=999)
        held["combat_stance"] = "RESERVE"
        rank = [unit("A", attack=10) for _ in range(queries.typical_lane_slots())]
        prov = tile(screen, {"A": [held] + rank,
                             "B": [unit("B", attack=10)]})

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        side = side_for(battle, "A")

        self.assertEqual({id(u) for u in side.front}, {id(u) for u in rank})
        self.assertEqual([id(u) for u in side.reserve], [id(held)])


class TargetingTests(unittest.TestCase):
    def test_a_unit_pinned_to_a_lane_fights_there(self):
        screen, prov, troops = free_for_all_tile(per_country=2)

        # Both of A's units are told to face C, which is not where the default
        # priority would have put the first of them.
        for u in troops["A"]:
            u["lane_target"] = "C"

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        against_c = next(lane for lane in battle.lanes
                         if {*lane.a.countries, *lane.b.countries} == {"A", "C"})
        a_side = against_c.a if "A" in against_c.a.countries else against_c.b

        self.assertEqual(len(a_side.front), 2)

    def test_an_impossible_pin_is_ignored_rather_than_raising(self):
        screen, prov, troops = free_for_all_tile(per_country=2)
        troops["A"][0]["lane_target"] = "NOBODY_HERE"

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertIn("A", battle.engaged)
        self.assertIn(id(troops["A"][0]),
                      {id(u) for lane in battle.lanes
                       for side in (lane.a, lane.b) for u in side.front})


class CoalitionTests(unittest.TestCase):
    """A side is a coalition, and a coalition is not a merged war list."""

    def half_committed_tile(self):
        """ALLY stands with BIG but never joined the war against SMALLFOE."""
        screen = StubBattleMap()
        screen.add_country("BIG", at_war_with=["FOE", "SMALLFOE"])
        screen.add_country("ALLY", at_war_with=["FOE"])
        screen.add_country("FOE", at_war_with=["BIG", "ALLY"])
        screen.add_country("SMALLFOE", at_war_with=["BIG"])
        queries.set_country_faction(screen.world.nation_data, 'BIG', 'Front BIG')
        queries.set_country_faction(screen.world.nation_data, 'ALLY', 'Front BIG')
        queries.set_country_faction(screen.world.nation_data, 'FOE', 'Front FOE')
        queries.set_country_faction(screen.world.nation_data, 'SMALLFOE', 'Front FOE')

        # Sized so BIG+ALLY's combined muster exactly fills their side's lane
        # cap -- test_slots_held_is_the_answer_the_ai_asks_for depends on
        # nobody having spare capacity left, which only holds if this tracks
        # COMBAT_WIDTH rather than a number picked for whatever it was at the
        # time.
        n = queries.typical_lane_slots() // 2
        troops = {name: [unit(name, attack=10) for _ in range(n)]
                  for name in ("BIG", "ALLY", "FOE", "SMALLFOE")}
        return screen, tile(screen, troops, owner="BIG"), troops

    def test_a_member_never_shoots_somebody_it_is_at_peace_with(self):
        """Standing beside an ally does not enlist you in that ally's wars."""
        screen, prov, troops = self.half_committed_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        ally = member_for(battle, "ALLY")
        untouchable = {id(u) for u in troops["SMALLFOE"]}

        self.assertTrue(ally.targets)
        self.assertFalse(untouchable & {id(u) for u in ally.targets})

    def test_and_takes_no_fire_from_them_either(self):
        screen, _prov, troops = self.half_committed_tile()

        for u in troops["BIG"] + troops["FOE"]:
            u["attack"] = 0
        combat_processor.process_combat(screen)

        self.assertEqual(damage_taken(troops["ALLY"]), 0)

    def test_a_member_with_nobody_to_shoot_stays_out_of_the_side(self):
        """It would otherwise eat width in a battle it cannot take part in."""
        screen = StubBattleMap()
        screen.add_country("BIG", at_war_with=["FOE"])
        screen.add_country("NEUTRAL_ALLY", at_war_with=[])
        screen.add_country("FOE", at_war_with=["BIG"])
        queries.set_country_faction(screen.world.nation_data, 'BIG', 'Front BIG')
        queries.set_country_faction(screen.world.nation_data, 'NEUTRAL_ALLY', 'Front BIG')

        prov = tile(screen, {"BIG": [unit("BIG", attack=10)],
                             "NEUTRAL_ALLY": [unit("NEUTRAL_ALLY", attack=99)],
                             "FOE": [unit("FOE", attack=10)]}, owner="BIG")

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(sides_of(battle), [(frozenset(("BIG",)), frozenset(("FOE",)))])
        self.assertEqual(battle.bystanders, ["NEUTRAL_ALLY"])

    def test_slots_held_is_the_answer_the_ai_asks_for(self):
        """Two callers used to work this out from the lane list themselves."""
        screen, prov, _troops = self.half_committed_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(combat_rules.slots_held(battle, "BIG"),
                         combat_rules.country_front_capacity("BIG", prov,
                                                             screen.world.nation_data))


class DissolveTests(unittest.TestCase):
    def test_a_lane_dissolves_when_one_side_is_wiped_and_the_others_widen(self):
        """The flanking case from the request, resolved across turns.

        Recomputing the lanes each turn is all this takes: the routed country is
        no longer present, its duel no longer exists, and the width it was
        holding is redistributed to the duels that remain.
        """
        screen = StubBattleMap()
        for name in ("A", "B", "C"):
            screen.add_country(name, at_war_with=[n for n in ("A", "B", "C") if n != name])

        troops = {"A": [unit("A", attack=100) for _ in range(6)],
                  "B": [unit("B", attack=10) for _ in range(6)],
                  # Two, so C can turn up to both of its duels and all three
                  # lanes exist before the rout.
                  "C": [unit("C", attack=1, health=1) for _ in range(2)]}
        prov = tile(screen, troops)

        before = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        self.assertEqual(len(before.lanes), 3)

        combat_processor.process_combat(screen)

        self.assertEqual([u for u in prov["units"] if u["owner"] == "C"], [],
                         "C was supposed to be routed by this exchange")

        after = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        self.assertEqual(len(after.lanes), 1)
        self.assertGreater(after.lanes[0].slots, before.lanes[0].slots)


class OutnumberedTests(unittest.TestCase):
    """Being short of men is not a way to be left alone.

    Both fixtures here come from the 'uh oh' save, where two tiles were quietly
    not fighting: one country could not join a battle it was standing in, and
    another battle was not happening at all.
    """

    def three_way_tile(self, defenders=1):
        """One defender, two separate attackers -- the Soviet/Romania/Germany tile."""
        screen = StubBattleMap()
        screen.add_country("SOV", at_war_with=["ROM", "GER"])
        screen.add_country("ROM", at_war_with=["SOV"])
        screen.add_country("GER", at_war_with=["SOV"])

        troops = {"SOV": [unit("SOV", attack=100) for _ in range(defenders)],
                  "ROM": [unit("ROM", attack=30) for _ in range(3)],
                  "GER": [unit("GER", attack=10)]}
        return screen, tile(screen, troops, owner="SOV"), troops

    def test_a_lone_defender_is_fought_by_everyone_standing_on_it(self):
        screen, prov, troops = self.three_way_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(set(pairs_of(battle)),
                         {frozenset(("SOV", "ROM")), frozenset(("SOV", "GER"))})
        self.assertEqual(battle.bystanders, [])
        for lane in battle.lanes:
            self.assertTrue(lane.a.front and lane.b.front)

    def test_the_smaller_attacker_actually_lands_damage(self):
        screen, _prov, troops = self.three_way_tile()

        combat_processor.process_combat(screen)

        # Germany is the light one and would have been the lane that dissolved.
        self.assertGreater(damage_taken(troops["GER"]), 0)
        self.assertAlmostEqual(damage_taken(troops["SOV"]),
                               3 * 30 + 10, places=6)

    def test_a_unit_on_two_fronts_still_fires_only_one_volley(self):
        """The reason a unit could only hold one front to begin with."""
        screen, _prov, troops = self.three_way_tile()

        combat_processor.process_combat(screen)

        dealt_by_sov = damage_taken(troops["ROM"]) + damage_taken(troops["GER"])
        self.assertAlmostEqual(dealt_by_sov, 100.0, places=6)

    def test_width_counts_a_two_front_unit_once(self):
        screen, prov, _troops = self.three_way_tile()

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(battle.width,
                         len({id(u) for lane in battle.lanes
                              for side in (lane.a, lane.b) for u in side.front}))


class HeldBackTests(unittest.TestCase):
    def test_a_nation_that_held_everything_back_still_fights(self):
        """A stale RESERVE flag once deleted a whole battle.

        In the 'uh oh' save, Nationalist China's only unit on a tile carried a
        RESERVE stance left over from an AI rotation on some earlier turn. It
        was its only unit, so its side of the lane was empty, the lane
        dissolved, and five Japanese divisions stood on top of it doing nothing.
        Holding a unit back is a preference, honoured only while somebody else
        can take the slot.
        """
        screen = StubBattleMap()
        screen.add_country("JAP", at_war_with=["CHI"])
        screen.add_country("CHI", at_war_with=["JAP"])

        lone = unit("CHI", attack=20)
        lone["combat_stance"] = "RESERVE"
        prov = tile(screen, {"JAP": [unit("JAP", attack=50) for _ in range(5)],
                             "CHI": [lone]})

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(len(battle.lanes), 1)
        self.assertEqual([id(u) for u in member_for(battle, "CHI").front], [id(lone)])

        combat_processor.process_combat(screen)
        self.assertGreater(damage_taken([lone]), 0)

    def test_holding_back_is_still_honoured_when_somebody_can_replace_them(self):
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        held = unit("A", attack=999)
        held["combat_stance"] = "RESERVE"
        prov = tile(screen, {"A": [held] + [unit("A", attack=10)
                                            for _ in range(queries.typical_lane_slots())],
                             "B": [unit("B", attack=10)]})

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertNotIn(id(held), {id(u) for u in side_for(battle, "A").front})

    def test_holding_back_does_not_shrink_the_width(self):
        """Held men fill slots nobody else can. saves/province 907, province 1724.

        Japan stood six units on that tile, five of them carrying a RESERVE
        stance from an earlier rotation, and fielded exactly one of six slots.
        The flag was read as a veto and _caps took its demand from what was
        left, so the five slots Japan gave up went to nobody at all.
        """
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        # Sized to exactly fill a single duel's per-side cap (like the sibling
        # test above), so "the width isn't shrunk" is actually being tested
        # regardless of how COMBAT_WIDTH is tuned.
        squad = [unit("A", attack=10) for _ in range(queries.typical_lane_slots())]
        for u in squad[1:]:
            u["combat_stance"] = "RESERVE"
        prov = tile(screen, {"A": squad,
                             "B": [unit("B", attack=10) for _ in range(queries.typical_lane_slots())]})

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        side = side_for(battle, "A")

        self.assertEqual(len(side.front), battle.lanes[0].slots)
        self.assertEqual(member_for(battle, "A").slots, battle.lanes[0].slots)

    def test_an_ally_fills_the_width_a_two_front_member_cannot(self):
        """A side's spare width goes to whoever still has men for it.

        A fights X in one lane and Y in another; its allowance in each is
        computed from everything it brought, so the two together promise more
        than it owns and it arrives at the lighter lane short. B is standing
        beside it in that lane with units to spare and an allowance already
        met -- so the slot exists, B has the body, and nothing seated it.
        """
        screen = StubBattleMap()
        for name, faction, enemies in (("A", "Front A", ["X", "Y"]),
                                       ("B", "Front A", ["X", "Y"]),
                                       ("X", "", ["A", "B"]),
                                       ("Y", "", ["A", "B"])):
            screen.add_country(name, at_war_with=enemies)
            queries.set_country_faction(screen.world.nation_data, name, faction)

        prov = tile(screen, {"A": [unit("A", attack=10) for _ in range(2)],
                             "B": [unit("B", attack=10) for _ in range(8)],
                             "X": [unit("X", attack=90) for _ in range(4)],
                             "Y": [unit("Y", attack=10) for _ in range(4)]})

        battle = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        for lane in battle.lanes:
            for side in (lane.a, lane.b):
                spare = any(u for m in side.members
                            for u in m.reserve)
                if len(side.front) < lane.slots:
                    self.assertFalse(
                        spare,
                        f"{side.countries} left {lane.slots - len(side.front)} "
                        f"slot(s) empty with men still standing")

    def test_a_stale_stance_is_dropped_when_the_unit_marches_away(self):
        from map_logic.system32 import movement_processor

        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        mover = unit("A", attack=10, path=["p2"])
        mover["combat_stance"] = "RESERVE"
        home = screen.add_province("p1", "A", units=[mover])
        away = screen.add_province("p2", "A")
        home["neighbors"] = ["p2"]
        away["neighbors"] = ["p1"]
        mover["_current_province_id"] = "p1"

        movement_processor.process_movement(screen)

        self.assertNotIn("combat_stance", mover)


class DeterminismTests(unittest.TestCase):
    """The same input must resolve the same way, every time and everywhere."""

    def signature(self, battle):
        return [(lane.index, lane.slots, member.country, member.slots,
                 [id(u) for u in member.front])
                for lane in battle.lanes for side in (lane.a, lane.b)
                for member in side.members]

    def test_the_same_fight_resolves_identically_twice(self):
        screen, prov, _troops = free_for_all_tile()

        first = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        second = combat_rules.build_battle([prov["units"]], screen.world.nation_data)

        self.assertEqual(self.signature(first), self.signature(second))

    def test_nation_data_insertion_order_does_not_change_the_answer(self):
        """A save round-trip can reorder nation_data; the fight must not notice."""
        screen, prov, _troops = free_for_all_tile()
        baseline = self.signature(
            combat_rules.build_battle([prov["units"]], screen.world.nation_data))

        screen.world.nation_data = {name: screen.world.nation_data[name]
                              for name in reversed(list(screen.world.nation_data))}

        self.assertEqual(
            self.signature(combat_rules.build_battle([prov["units"]], screen.world.nation_data)),
            baseline)


class ChargeProbeTests(unittest.TestCase):
    def test_the_charge_probe_and_the_tile_fight_agree(self):
        """process_pinning predicts the fight process_combat would run.

        The probe used to restate the pooled rule by hand, so tuning either half
        silently desynchronised them. Both now go through build_battle.
        """
        screen = StubBattleMap()
        screen.add_country("DEF", at_war_with=["ATK"])
        screen.add_country("ATK", at_war_with=["DEF"])

        garrison = [unit("DEF", attack=50) for _ in range(3)]
        charge = [unit("ATK", attack=5, health=10) for _ in range(2)]

        probe = combat_rules.build_battle([garrison, charge], screen.world.nation_data)
        predicted = {id(u) for lane in probe.lanes for u in lane.b.front}

        prov = tile(screen, {"DEF": garrison, "ATK": charge})
        fight = combat_rules.build_battle([prov["units"]], screen.world.nation_data)
        actual = {id(u) for lane in fight.lanes
                  for side in (lane.a, lane.b) if "ATK" in side.countries
                  for u in side.front}

        self.assertEqual(predicted, actual)

    def test_a_charge_deeper_than_the_lane_is_not_annihilated_outright(self):
        """A documented consequence: the surplus is in reserve, out of reach.

        Fifty militia cannot all be shot down in one exchange, so the early
        resolution that used to wipe a doomed charge stops applying once the
        charge is deeper than the lane can seat.
        """
        screen = StubBattleMap()
        screen.add_country("DEF", at_war_with=["ATK"])
        screen.add_country("ATK", at_war_with=["DEF"])

        garrison = [unit("DEF", attack=1000) for _ in range(3)]
        charge = [unit("ATK", attack=1, health=1)
                  for _ in range(queries.typical_lane_slots() + 4)]

        home = screen.add_province("p1", "DEF", units=garrison)
        away = screen.add_province("p2", "ATK", units=charge)
        home["neighbors"] = ["p2"]
        away["neighbors"] = ["p1"]
        for u in charge:
            u["order"]["path"] = ["p1"]

        combat_processor.process_pinning(screen)

        self.assertTrue(any(u.get("health", 0) > 0 for u in charge),
                        "a charge deeper than the lane was wiped out in one probe")


class LaneOrderLifetimeTests(unittest.TestCase):
    """lane_target names an enemy on one tile, so it must not outlive the tile."""

    def test_a_lane_pin_is_dropped_when_the_unit_marches_away(self):
        from map_logic.system32 import movement_processor

        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        mover = unit("A", attack=10, path=["p2"])
        mover["lane_target"] = "B"
        home = screen.add_province("p1", "A", units=[mover])
        away = screen.add_province("p2", "A")
        home["neighbors"] = ["p2"]
        away["neighbors"] = ["p1"]
        mover["_current_province_id"] = "p1"

        movement_processor.process_movement(screen)

        self.assertEqual(mover["_current_province_id"], "p2")
        self.assertNotIn("lane_target", mover)


class AiRotationTests(unittest.TestCase):
    def test_the_ai_pulls_a_shot_up_unit_out_when_a_fresh_one_can_take_the_slot(self):
        from map_logic.ai import ai_unit_maintenance

        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        hurt = unit("A", attack=10, health=10)
        hurt["max_health"] = 100
        fresh = [unit("A", attack=10, health=100) for _ in range(queries.typical_lane_slots())]
        for u in fresh:
            u["max_health"] = 100
        prov = tile(screen, {"A": [hurt] + fresh, "B": [unit("B", attack=10)]})

        ai_unit_maintenance.rotate_damaged_units(screen, "A", {prov["id"]})

        self.assertEqual(hurt.get("combat_stance"), "RESERVE")
        self.assertNotIn(id(hurt),
                         {id(u) for lane in combat_rules.build_battle(
                             [prov["units"]], screen.world.nation_data).lanes
                          for side in (lane.a, lane.b) for u in side.front})

    def test_a_hurt_unit_holds_its_slot_when_nobody_can_replace_it(self):
        """An empty slot dissolves the lane, which is worse than a hurt unit in it."""
        from map_logic.ai import ai_unit_maintenance

        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])

        hurt = [unit("A", attack=10, health=5) for _ in range(2)]
        for u in hurt:
            u["max_health"] = 100
        prov = tile(screen, {"A": hurt, "B": [unit("B", attack=10)]})

        ai_unit_maintenance.rotate_damaged_units(screen, "A", {prov["id"]})

        for u in hurt:
            self.assertNotIn("combat_stance", u)


class SubmarineTerrainTests(unittest.TestCase):
    """Submarine damage depends on the exact terrain of the tile it fights on."""

    def setUp(self):
        patcher = mock.patch.dict(c.SUBMARINE_DAMAGE_BY_TERRAIN, {"ocean": 3.0}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def damage_dealt(self, kind, terrain):
        """Damage A deals in one turn, after checking the forecast and the unit panel against it."""
        screen = StubBattleMap(terrain)
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])
        attacker, target = unit("A", kind=kind), unit("B", kind="Destroyer")
        attacker["naval_unit"] = target["naval_unit"] = True
        prov = tile(screen, {"A": [attacker], "B": [target]})
        countries = screen.world.nation_data
        battle = combat_rules.build_battle([prov["units"]], countries, terrain=terrain, tiles=(prov,))
        forecast = combat_rules.projected_incoming_damage(battle, countries)[id(target)]
        shown = unit_roster_row(attacker, prov, countries, True)["attack"]
        combat_processor.process_combat(screen)
        dealt = damage_taken([target])
        self.assertAlmostEqual(forecast, dealt)
        self.assertAlmostEqual(shown, dealt)
        return dealt

    def test_only_submarines_in_listed_terrain_get_the_modifier(self):
        base = unit("A")["attack"]
        for terrain in c.WATER_TERRAINS:
            with self.subTest(terrain=terrain):
                self.assertAlmostEqual(self.damage_dealt("Submarine", terrain),
                                       base * (3.0 if terrain == "ocean" else 1.0))
                self.assertAlmostEqual(self.damage_dealt("Destroyer", terrain), base)


if __name__ == "__main__":
    unittest.main()

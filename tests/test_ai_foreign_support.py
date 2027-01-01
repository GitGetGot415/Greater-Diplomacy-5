"""The AI's attachés, volunteers and guarantees: who gets them, which units go, and when the help ends.

Legality has its own tests (test_military_attaches, test_volunteers, test_guarantees). Every
unit, relation, and war here is a fixture, so unit tuning does not matter.
"""

import asyncio
import unittest
from unittest.mock import patch

from data import queries
from map_logic.ai import ai_candidates, ai_diplomacy, ai_foreign_support, ai_tuning, ai_world, scripted_events
from map_logic.diplomacy import guarantees, military_attaches, volunteers, war_score
from tests.stub_map_screen import StubMapScreen

LIBRARY = {"Foot": {"cost_fuel": 0}, "Horse": {"cost_fuel": 0}, "Truck Infantry": {"cost_fuel": 10},
           "Plane": {"air_role": "fighter"}}


def unit(owner, kind="Foot", speed=1, attack=100, health=1000, share=1.0, **fields):
    return {"owner": owner, "type": kind, "health": health * share, "max_health": health, "attack": attack,
            "defense": 0, "speed": speed, "order": {"type": "MOVE", "path": []}, **fields}


class SupportCase(unittest.TestCase):
    NATIONS = ("A", "B", "C", "D")

    def setUp(self):
        self.game = StubMapScreen(list(self.NATIONS), human_players=[])
        self.nations = self.game.world.nation_data
        self.game.world.scenario_settings.update(fog_of_war=True, casus_belli_required=True)
        self.enterContext(patch.object(queries, "get_unit_library", return_value=LIBRARY))

    def feel(self, nation, other, value):
        """Sets a lasting opinion that outweighs every other relation rule."""
        self.nations[nation].setdefault("temp_modifiers", {})[other] = {"fixture": {"value": value, "decay": 0, "turns": 99}}

    def offers(self, nation="A"):
        """{target: action} that the staff would send for `nation`, from this section alone."""
        world = ai_world.build(self.game)
        bag = ai_candidates.Collector(nation, self.nations[nation]["pending_diplomacy"], context=self.game)
        active = set(self.NATIONS)
        enemies = queries.get_enemies(nation, self.nations)
        if enemies:
            ai_foreign_support.offer_attache(bag, nation, enemies, active, world)
        else:
            ai_foreign_support.manage_volunteers(bag, self.game, nation, active, world)
        return {candidate.target: candidate.action for candidate in bag.ranked()}


class AttacheTests(SupportCase):
    def setUp(self):
        super().setUp()
        self.game.set_war("A", "C")
        self.game.set_war("B", "C")

    def test_a_country_that_fights_our_enemy_gets_a_request(self):
        self.assertEqual(self.offers(), {"B": military_attaches.ACTION})

    def test_no_request_without_fog(self):
        self.game.world.scenario_settings["fog_of_war"] = False
        self.assertEqual(self.offers(), {})

    def test_no_request_while_attaches_are_off(self):
        self.game.world.scenario_settings["allow_military_attaches"] = False
        self.assertEqual(self.offers(), {})

    def test_no_request_to_a_country_whose_view_we_share(self):
        self.game.set_faction("Pact", "A", "B")
        self.assertEqual(self.offers(), {})

    def test_one_attache_covers_the_whole_faction_of_its_host(self):
        self.game.set_war("D", "C")
        self.assertEqual(len(self.offers()), 1)
        self.game.set_faction("Pact", "B", "D")
        military_attaches.send("A", "B", self.nations)
        self.assertEqual(self.offers(), {})

    def test_no_request_after_a_refusal(self):
        queries.set_ai_diplo_cooldown("A", "B", military_attaches.ACTION, self.nations)
        self.assertEqual(self.offers(), {})

    def test_no_request_to_a_country_at_war_with_our_side(self):
        self.game.set_faction("Pact", "A", "D")
        self.game.set_war("B", "D")
        self.assertEqual(self.offers(), {})

    def test_an_enemy_next_door_comes_first(self):
        game = self.game = StubMapScreen(["A", "B", "C", "D", "E"], human_players=[])
        self.nations = game.world.nation_data
        game.world.scenario_settings.update(fog_of_war=True)
        for fighter, enemy in (("A", "C"), ("B", "C"), ("A", "D"), ("E", "D")):
            game.set_war(fighter, enemy)
        game.border(game.home_of("A")["id"], game.home_of("D")["id"])
        with patch.object(self, "NATIONS", ("A", "B", "C", "D", "E")):
            self.assertEqual(self.offers(), {"E": military_attaches.ACTION})


class VolunteerCase(SupportCase):
    def setUp(self):
        super().setUp()
        self.game.set_war("B", "C")
        self.feel("A", "B", 200)
        self.feel("A", "C", -200)
        self.home = self.game.home_of("A")
        self.home["units"] = [unit("A") for _ in range(ai_tuning.AI_VOLUNTEER_MIN_DIVISIONS)]
        self.standing = self.enterContext(patch.object(war_score, "between", return_value={"mine": 0.5}))


class VolunteerChoiceTests(VolunteerCase):
    def test_a_friend_that_fights_our_rival_gets_an_offer(self):
        self.assertEqual(self.offers(), {"B": volunteers.ACTION})
        self.assertFalse(self.nations["A"].get("volunteer_missions"), "an offer that is only considered holds no units")

    def test_no_offer_while_volunteers_are_off(self):
        self.game.world.scenario_settings["allow_volunteers"] = False
        self.assertEqual(self.offers(), {})

    def test_nobody_is_helped_against_a_country_that_is_no_rival(self):
        self.feel("A", "C", 0)
        self.assertEqual(self.offers(), {})

    def test_a_disliked_country_is_not_helped(self):
        self.feel("A", "B", -40)
        self.assertEqual(self.offers(), {})

    def test_a_country_whose_land_we_claim_is_not_helped(self):
        self.nations["A"]["claims"] = [self.game.home_of("B")["id"]]
        self.assertEqual(self.offers(), {})

    def test_a_decided_war_gets_no_help(self):
        for share in (0.0, 1.0):
            with self.subTest(share=share):
                self.standing.return_value = {"mine": share}
                self.assertEqual(self.offers(), {})

    def test_a_small_army_stays_at_home(self):
        self.home["units"].pop()
        self.assertEqual(self.offers(), {})

    def test_a_refusal_or_a_recall_stops_new_offers(self):
        for action in (volunteers.ACTION, volunteers.RECALL_ACTION):
            with self.subTest(action=action):
                self.nations["A"]["diplo_cooldowns"] = {}
                queries.set_ai_diplo_cooldown("A", "B", action, self.nations)
                self.assertEqual(self.offers(), {})

    def threaten(self):
        """Puts a much stronger country that may attack on A's border."""
        self.game.world.scenario_settings["casus_belli_required"] = False
        other = self.game.home_of("D")
        self.game.border(self.home["id"], other["id"])
        other["units"] = [unit("D", attack=10 ** 6, health=10 ** 6)]

    def test_a_threatened_country_keeps_its_army(self):
        self.threaten()
        self.assertEqual(self.offers(), {})

    def deploy(self):
        self.nations["A"]["volunteer_missions"] = {"B": {"state": volunteers.DEPLOYED, "travel_turns": 1, "held_units": []}}
        self.game.home_of("B")["units"] = [unit("A", volunteer_host="B", volunteer_origin_id=self.home["id"])]

    def test_a_threat_at_home_does_not_bring_volunteers_back(self):
        self.deploy()
        self.threaten()
        self.assertEqual(self.offers(), {})

    def test_volunteers_leave_a_host_after_relations_turn_bad(self):
        self.deploy()
        self.feel("A", "B", -200)
        self.assertEqual(self.offers(), {"B": volunteers.RECALL_ACTION})

    def test_volunteers_leave_a_host_that_claims_their_land(self):
        self.deploy()
        self.nations["B"]["claims"] = [self.home["id"]]
        self.assertEqual(self.offers(), {"B": volunteers.RECALL_ACTION})

    def test_volunteers_stay_with_a_host_that_holds_land_we_want(self):
        self.deploy()
        self.nations["A"]["claims"] = [self.game.home_of("B")["id"]]
        self.assertEqual(self.offers(), {})


class VolunteerUnitTests(VolunteerCase):
    def ranked(self, *units):
        self.home["units"] = list(units)
        fit, others = ai_foreign_support.rank_volunteers(self.game, "A", "B")
        return [unit for _, unit in fit], [unit for _, unit in others]

    def test_the_fastest_go_first_and_then_the_strongest(self):
        slow, strong, fast = unit("A"), unit("A", attack=120), unit("A", "Horse", speed=2)
        self.assertEqual(self.ranked(slow, strong, fast)[0], [fast, strong, slow])

    def test_vehicles_lose_their_advantage_when_the_host_lacks_fuel(self):
        foot, truck, horse = unit("A", attack=110), unit("A", "Truck Infantry", speed=2), unit("A", "Horse", speed=2, attack=90)
        for spare, expected in ((1, [truck, horse, foot]), (-1, [horse, foot, truck])):
            with self.subTest(spare=spare), patch.object(ai_candidates, "resource_surplus", return_value=spare):
                self.assertEqual(self.ranked(foot, truck, horse)[0], expected)

    def test_hurt_weak_busy_and_loaded_units_are_not_fit(self):
        usual = [unit("A") for _ in range(4)]
        unfit = [unit("A", share=0.1), unit("A", speed=3, attack=1, health=1), unit("A", order={"type": "DISBAND"}),
                 unit("A", transport_mode="convoy")]
        fit, others = self.ranked(*usual, *unfit)
        self.assertEqual(fit, usual)
        self.assertCountEqual([id(entry) for entry in others], [id(entry) for entry in unfit])

    def test_guards_of_a_border_that_can_be_attacked_are_not_fit(self):
        self.game.world.scenario_settings["casus_belli_required"] = False
        self.game.border(self.home["id"], self.game.home_of("D")["id"])
        rear = self.game.add_province("A", cores=["A"])
        rear["units"] = [unit("A")]
        guard = unit("A")
        self.assertEqual(self.ranked(guard), (rear["units"], [guard]))

    def test_a_scripted_offer_uses_the_same_order_and_still_fills_its_number(self):
        fast, hurt = unit("A", "Horse", speed=2), [unit("A", share=0.1) for _ in range(20)]
        self.home["units"] = [*hurt, fast]
        self.assertGreater(volunteers.cap(self.game, "A"), 1)
        self.nations["A"]["scripted_events"] = [
            {"conditions": [{"kind": "always", "chain": "AND"}], "fire_once": True, "trigger_type": "Both",
             "actions": [{"kind": "offer_volunteers", "country": "B", "quantity": 2}]}]
        scripted_events.process_scripted_events(self.game)
        held = [entry["unit"] for entry in self.nations["A"]["volunteer_missions"]["B"]["held_units"]]
        self.assertEqual(held, [fast, hurt[0]])


class GuaranteeTests(SupportCase):
    """A is a strong friend of B. C claims B's land, is next to both, and is stronger than B alone."""

    def setUp(self):
        super().setUp()
        self.game.world.scenario_settings["fog_of_war"] = False  # Every army is known exactly.
        self.feel("A", "B", 100)
        self.feel("A", "C", -100)
        self.claim("C", "B")
        for one, other in (("B", "C"), ("A", "C")):
            self.game.border(self.game.home_of(one)["id"], self.game.home_of(other)["id"])
        self.arm(A=10, B=1, C=5)

    def claim(self, claimant, holder):
        self.nations[claimant].setdefault("claims", []).append(self.game.home_of(holder)["id"])

    def arm(self, **strengths):
        for nation, strength in strengths.items():
            self.game.home_of(nation)["units"] = [unit(nation, attack=10 ** 4 * strength, health=10 ** 4 * strength)]

    def promises(self, nation="A"):
        world = ai_world.build(self.game)
        bag = ai_candidates.Collector(nation, self.nations[nation]["pending_diplomacy"], context=self.game)
        ai_foreign_support.manage_guarantees(bag, self.game, nation, set(self.NATIONS), world)
        return {candidate.target: candidate.action for candidate in bag.ranked()}

    def test_a_weak_friend_that_our_rival_may_attack_is_protected(self):
        self.assertEqual(self.promises(), {"B": guarantees.ACTION})

    def test_no_new_promise_while_guarantees_are_off(self):
        self.game.world.scenario_settings["allow_guarantees"] = False
        self.assertEqual(self.promises(), {})

    def test_no_promise_without_a_claim_on_the_friend(self):
        self.nations["C"]["claims"] = []
        self.assertEqual(self.promises(), {})

    def test_no_promise_to_a_friend_that_can_defend_itself(self):
        self.arm(B=6)
        self.assertEqual(self.promises(), {})

    def test_no_promise_that_cannot_stop_the_attacker(self):
        self.arm(C=100)
        self.assertEqual(self.promises(), {})

    def test_no_promise_against_a_country_that_we_like_better(self):
        self.feel("A", "C", 150)
        self.assertEqual(self.promises(), {})

    def test_no_second_promise_where_the_first_is_enough(self):
        self.arm(D=10)
        self.nations["D"]["guarantees"] = ["B"]
        self.assertEqual(self.promises(), {})

    def test_a_country_at_war_or_a_puppet_promises_nothing(self):
        self.nations["A"]["master"] = "D"
        self.assertEqual(self.promises(), {})
        self.nations["A"]["master"] = ""
        self.game.set_war("A", "D")
        self.assertEqual(self.promises(), {})

    def test_the_number_of_promises_is_limited(self):
        with patch.object(ai_tuning, "AI_MAX_GUARANTEES", 1):
            self.nations["A"]["guarantees"] = ["D"]
            self.assertEqual(self.promises(), {})

    def test_a_promise_holds_when_the_danger_grows(self):
        self.nations["A"]["guarantees"] = ["B"]
        self.arm(C=100)
        self.assertEqual(self.promises(), {})

    def test_a_promise_ends_when_the_country_turns_against_us(self):
        self.nations["A"]["guarantees"] = ["B"]
        self.claim("B", "A")
        self.assertEqual(self.promises(), {"B": guarantees.REVOKE_ACTION})
        self.nations["B"]["claims"] = []
        self.feel("A", "B", -200)
        self.assertEqual(self.promises(), {"B": guarantees.REVOKE_ACTION})

    def test_a_country_that_starts_its_own_war_promises_nothing(self):
        pending = {}
        ai_diplomacy._execute_candidates(self.game, "A", pending, [
            ai_candidates.make(guarantees.ACTION, "B", 0.9, ""), ai_candidates.make("WAR_DECLARATION", "D", 0.5, "")])
        self.assertNotIn("B", pending)

    def test_the_promise_takes_effect_in_the_leaders_words(self):
        pending = self.nations["A"]["pending_diplomacy"]
        ai_diplomacy._execute_candidates(self.game, "A", pending, [ai_candidates.make(guarantees.ACTION, "B", 0.9, "")._replace(cid="1")],
                                         messages={"1": "Nobody touches you."})
        with patch("map_logic.diplomacy.proposal_sending.send_message") as sent:
            self.game.run_turn()
        self.assertEqual(guarantees.guaranteed_targets("A", self.nations), ["B"])
        self.assertIn("Nobody touches you.", [call.args[3] for call in sent.call_args_list])


class FullTurnTests(VolunteerCase):
    def setUp(self):
        super().setUp()
        self.game.world.scenario_settings["disable_factions"] = True  # A faction offer would take the same slot.
        self.game.border(self.home["id"], self.game.home_of("B")["id"])

    def prepare(self):
        ai_diplomacy.process_basic_proactive_ai(self.game)
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(self.game, ai_diplomacy.start_proactive_llm_tasks(self.game)))

    def test_volunteers_travel_to_an_ai_host(self):
        before = len(self.home["units"])
        self.prepare()
        self.assertEqual(self.game.pending_action("A", "B"), volunteers.ACTION)
        details = self.game.pending("A", "B")["parameters"]
        self.assertIn(volunteers.offer_summary(details), self.game.pending("A", "B")["message"])
        self.assertEqual(len(self.home["units"]), before - details["count"])
        for _ in range(3 + details["travel_turns"]):
            self.game.run_turn()
        self.assertEqual(volunteers.mission_state(self.nations, "A", "B"), volunteers.DEPLOYED)
        self.assertEqual(sum(entry.get("volunteer_host") == "B" for entry in self.game.home_of("B")["units"]), details["count"])

    def test_an_offer_that_the_leader_passes_over_holds_no_units(self):
        before = list(self.home["units"])
        ai_diplomacy.process_basic_proactive_ai(self.game)
        for choice in self.game.session.proactive_choices:
            choice["chosen"] = []
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(self.game, None))
        self.assertEqual(self.home["units"], before)
        self.assertFalse(self.nations["A"].get("volunteer_missions"))

    def test_a_country_that_starts_its_own_war_holds_no_units(self):
        before = list(self.home["units"])
        offer = ai_candidates.make(volunteers.ACTION, "B", 0.9, "")
        for action in ("WAR_DECLARATION", "JOIN_WARS"):
            with self.subTest(action=action):
                pending = {}
                ai_diplomacy._execute_candidates(self.game, "A", pending, [offer, ai_candidates.make(action, "C", 0.5, "")])
                self.assertNotIn("B", pending)
                self.assertEqual(self.home["units"], before)

    def test_an_attache_arrives_and_shows_the_hosts_land(self):
        self.game.set_war("A", "C")
        self.prepare()
        self.assertEqual(self.game.pending_action("A", "B"), military_attaches.ACTION)
        for _ in range(3):
            self.game.run_turn()
        self.assertEqual(military_attaches.hosts_for("A", self.nations), ["B"])
        self.assertIn(self.game.home_of("B")["id"], queries.viewer_visible_provinces(self.game.world, "A"))


if __name__ == "__main__":
    unittest.main()

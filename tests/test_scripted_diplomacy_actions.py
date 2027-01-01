"""Scripted-event coverage for the expanded diplomacy actions."""

from types import SimpleNamespace
import asyncio
import json
import unittest
from unittest.mock import patch

from data import migrations, queries
from data.state_access import BackendState
from map_logic import focus_rules, focus_trees, scenario_options
from tests.stub_map_screen import StubMapScreen
from map_logic.ai import scripted_events
from map_logic.ai.scripted_events import process_scripted_events
from map_logic.diplomacy import (
    action_definitions, deal, diplomacy_messages, diplomacy_processor, guarantees, military_attaches, puppet_actions, volunteers, war_actions)


def event(kind, conditions=None, **options):
    """One event of a country, which fires on the next pass unless `conditions` say otherwise."""
    return {
        "conditions": conditions or [{"kind": "always", "chain": "AND"}],
        "actions": [{"kind": kind, **options}],
        "fire_once": True,
        "trigger_type": "Both",
    }


def request(action, country, message="", conditions=None, **options):
    return event("draft_diplomacy", conditions, request=action, country=country, message=message, **options)


def division(owner):
    return {"owner": owner, "type": "Infantry Type 1910", "health": 100,
            "max_health": 100, "attack": 10, "defense": 10, "speed": 1,
            "order": {"type": "MOVE", "path": []}}


class ScriptedDiplomacyActionTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C", "D"], human_players=("A", "B"))

    def test_research_condition_and_awards_survive_save_and_selected_history(self):
        game = BackendState()
        world = game.world
        world.scenario_settings["use_scripted_events"] = True
        world.map_data = {(0, 0): {"id": 1, "owner": "A"}}
        country = world.nation_data.setdefault("A", {})
        country["research"] = {"mechanics": 0}
        country["scripted_events"] = [{
            "conditions": [{"type": "Research Level", "chain": "AND",
                            "rule_parameters": {"technology": "mechanics", "level": 1, "operator": ">="}}],
            "actions": [
                {"type": "Grant Research Level", "rule_parameters": {"technology": "mechanics", "level": 1}},
                {"type": "Research Progress", "rule_parameters": {"technology": "industry", "level": 1, "points": 2}},
                {"type": "Grant Research Level", "rule_parameters": {"technology": "agriculture", "level": 1}},
            ],
            "fire_once": True, "trigger_type": "Both",
        }]
        saved = json.loads(json.dumps(queries.build_save_dict(game, include_provinces=False)))
        snapshot = {"nation_data": json.loads(json.dumps(saved["nation_data"]))}
        migrations.upgrade_save(saved, {})
        migrations.upgrade_history_turn(snapshot, {})
        country["scripted_events"] = snapshot["nation_data"]["A"]["scripted_events"]
        self.assertEqual(country["scripted_events"], saved["nation_data"]["A"]["scripted_events"])
        rule_event = country["scripted_events"][0]
        self.assertEqual(rule_event["conditions"][0]["kind"], "research_level")
        self.assertEqual(rule_event["conditions"][0]["level"], 1)
        self.assertEqual([row["kind"] for row in rule_event["actions"]],
                         ["research_level", "research_progress", "research_level"])
        technologies = {
            "industry": {"max_lvl": 1, "cost": 5}, "agriculture": {"max_lvl": 1, "cost": 5},
            "mechanics": {"max_lvl": 1, "cost": 5},
        }
        with patch.object(queries, "get_tech_tree", return_value=technologies):
            process_scripted_events(game)
            self.assertEqual(country["fired_scripted_events"], [])
            country["research"]["mechanics"] = 1
            process_scripted_events(game)
            process_scripted_events(game)
        self.assertEqual(country["research_progress"], {"industry": 3})
        self.assertEqual(country["research"]["agriculture"], 1)
        self.assertEqual(country["fired_scripted_events"], [0])

    def test_date_and_reserve_requirements_gate_construction_and_resource_awards(self):
        game = BackendState()
        world = game.world
        world.scenario_settings["use_scripted_events"] = True
        tile = {"id": 1, "owner": "A", "cores": ["A"]}
        world.map_data = {(0, 0): tile}
        world.id_to_province = {1: tile}
        world.time_manager.year, world.time_manager.month_index, world.time_manager.day = 1941, 8, 29
        world.nation_data = {"A": {"materials": 8}}
        country = world.nation_data["A"]
        country["scripted_events"] = [{
            "conditions": [
                {"kind": "date", "date": "1941-09-30", "operator": "=="},
                {"kind": "resource_reserve", "resource": "materials", "amount": 8, "operator": ">="},
            ],
            "actions": [
                {"kind": "queue_building", "provinces": [1], "building": "Fixture Factory"},
                {"kind": "advance_building", "provinces": [1], "building": "Fixture Factory", "turns": 2},
                {"kind": "grant_resources", "resource": "materials", "quantity": 3},
            ],
            "fire_once": True, "trigger_type": "Both",
        }]
        with patch.object(queries, "get_building_library", return_value={"Fixture Factory": {"group": "industry"}}), \
                patch.object(queries, "get_building_required_tech", return_value=("", 0)), \
                patch.object(queries, "get_building_cost", return_value={"time": 4, "cost_materials": 10}):
            process_scripted_events(game)
            self.assertFalse(tile.get("building_queue"))
            world.time_manager.process_time(1)
            process_scripted_events(game)
        self.assertEqual(tile["building_queue"][0]["turns_remaining"], 2)
        self.assertEqual(country["materials"], 11)

    def test_diplomatic_focus_requirements_match_scripted_conditions(self):
        world = self.game.world
        self.game.set_faction("Fixture Alliance", "A", "B")
        world.nation_data["A"]["truces"] = {"B": 2}
        world.nation_data["A"]["master"] = "D"
        world.nation_data["D"]["puppets"] = ["A"]
        world.nation_data["C"]["military_access"] = ["D"]
        self.game.home_of("A")["neighbors"] = [self.game.home_of("B")["id"]]
        run = scripted_events.EventRun(self.game, world, {"A", "B", "C", "D"}, [], None)
        for kind, parameters, expected in (
            ("in_faction", {}, True),
            ("in_faction", {"country": "C"}, False),
            ("faction_leader", {}, True),
            ("is_puppet", {}, True),
            ("in_faction_with", {"countries": ["B"]}, True),
            ("in_faction_with", {"countries": ["B", "C"]}, False),
            ("in_faction_with", {"countries": ["B", "C"], "every": False}, True),
            ("has_truce", {"countries": ["B"]}, True),
            ("bordering", {"countries": ["B"]}, True),
            ("has_military_access", {"countries": ["C"]}, True),
            ("grants_military_access", {"countries": ["C"]}, False),
        ):
            for negate in (False, True):
                with self.subTest(kind=kind, parameters=parameters, negate=negate):
                    entry = {"kind": kind, **parameters, "negate": negate}
                    self.assertEqual(not focus_rules.first_unmet(world, "A", [entry]), expected != negate)
                    self.assertEqual(scripted_events._conditions_met(run, "A", [entry]), expected != negate)

    def test_focus_delivers_request_on_completion_and_event_can_answer_it(self):
        world = self.game.world
        world.scenario_settings.update(use_focus_trees=True, use_scripted_events=True)
        reward = {"kind": "draft_diplomacy", "request": "REQ_MILITARY_ACCESS", "country": "B", "message": ""}
        focus_trees.store_tree(world, "A", {"request": {"name": "Request Access", "turns": 1, "effects": [reward]}})
        world.nation_data["B"]["scripted_events"] = [
            event("answer_proposal", [{"kind": "received_action", "proposal": "REQ_MILITARY_ACCESS", "country": "A"}],
                  country="A", proposal="REQ_MILITARY_ACCESS", accept=True)
        ]
        focus_trees.queue_focus(world, "A", "request")
        focus_trees.start_queued(self.game)
        self.game.run_turn()
        focus_trees.tick(self.game)
        request = self.game.pending("A", "B")
        self.assertEqual(request["turns"], 1)
        self.assertEqual(len(self.game.inbound("B", "A")), 1)
        process_scripted_events(self.game)
        response = diplomacy_messages.get_response(world.nation_data, "B", "A")
        self.assertEqual(response["request_id"], request["request_id"])
        self.assertFalse(queries.has_military_access("A", "B", world.nation_data))
        self.game.run_turn()
        self.assertTrue(queries.has_military_access("A", "B", world.nation_data))
        self.assertEqual(len(self.game.inbound("B", "A")), 1)

    def test_focus_action_preserves_an_existing_outgoing_proposal(self):
        self.game.propose("A", "B", "REQ_MILITARY_ACCESS")
        request = self.game.pending("A", "B").copy()
        for action in ("REQ_MILITARY_ACCESS", "GUARANTEE"):
            reward = {"kind": "draft_diplomacy", "request": action, "country": "B", "message": ""}
            self.assertTrue(list(focus_rules.apply_rewards(self.game, "A", [reward])))
            self.assertEqual(self.game.pending("A", "B"), request)

    def test_focus_declaration_takes_effect_on_completion(self):
        world = self.game.world
        world.scenario_settings["use_focus_trees"] = True
        reward = {"kind": "draft_diplomacy", "request": "WAR_DECLARATION", "country": "B", "message": ""}
        focus_trees.store_tree(world, "A", {"war": {"name": "Declare War", "turns": 1, "effects": [reward]}})
        focus_trees.queue_focus(world, "A", "war")
        focus_trees.start_queued(self.game)
        self.game.run_turn()
        self.assertFalse(queries.are_at_war("A", "B", world.nation_data))

        focus_trees.tick(self.game)

        self.assertTrue(queries.are_at_war("A", "B", world.nation_data))
        self.assertFalse(self.game.pending("A", "B"))
        self.assertEqual(len(self.game.inbound("B", "A")), 1)

    def test_focus_faction_actions_apply_without_selecting_a_target(self):
        world = self.game.world
        world.scenario_settings["use_focus_trees"] = True
        self.game.set_faction("Fixture Alliance", "B", "A", "C")
        for kind, country in (("leave_faction", "A"), ("disband_faction", "B")):
            focus_trees.store_tree(world, country, {kind: {"name": kind, "turns": 1, "effects": [{"kind": kind}]}})
            focus_trees.queue_focus(world, country, kind)
        focus_trees.start_queued(self.game)
        self.game.run_turn()

        focus_trees.tick(self.game)

        for country in ("A", "B", "C"):
            self.assertFalse(queries.get_country_faction(country, world.nation_data))
        self.assertEqual(len(self.game.inbound("B", "A")), 1)
        self.assertEqual(len(self.game.inbound("C", "A")), 1)
        self.assertEqual(len(self.game.inbound("C", "B")), 1)
        self.assertEqual(self.game.inbound("A", "B"), [])
        self.game.run_turn()
        self.assertEqual(len(self.game.inbound("A", "C")), 1)
        self.assertEqual(self.game.inbound("A", "A"), [])

    def test_only_the_authored_disband_option_allows_a_faction_member_to_disband(self):
        world = self.game.world
        self.game.set_faction("Fixture Alliance", "B", "A", "C")
        reward = {"kind": "disband_faction", "require_leader": False}
        self.assertTrue(diplomacy_processor.draft_diplomacy_action(
            self.game, "A", "A", "DISBAND_FACTION", parameters={"require_leader": False}))
        self.assertTrue(list(focus_rules.apply_rewards(self.game, "A", [{"kind": "disband_faction"}])))
        self.assertTrue(list(focus_rules.apply_rewards(self.game, "D", [reward])))
        self.assertEqual(queries.get_country_faction("B", world.nation_data), "Fixture Alliance")

        tree = {"disband": {"name": "Disband", "turns": 1, "effects": [reward]}}
        focus_trees.store_tree(world, "A", json.loads(json.dumps(tree)))
        focus_trees.queue_focus(world, "A", "disband")
        focus_trees.start_queued(self.game)
        focus_trees.tick(self.game)

        for country in ("A", "B", "C"):
            self.assertFalse(queries.get_country_faction(country, world.nation_data))
        for country in ("B", "C"):
            self.assertEqual(len(self.game.inbound(country, "A")), 1)

    def test_focus_rewards_and_scripted_events_edit_matching_units_on_one_tile(self):
        unit_type = "Fixture Division I"
        library = {unit_type: {"health": 20, "attack": 3, "defense": 2, "speed": 1}}
        for scripted in (False, True):
            with self.subTest(scripted=scripted), patch.object(queries, "get_unit_library", return_value=library):
                game = StubMapScreen(["A", "B", "C"], human_players=("A",))
                game.world.scenario_settings["use_scripted_events"] = True
                tile = game.home_of("B")
                other_tile = game.home_of("C")
                tile["units"] = [queries.create_unit_dict(unit_type, "C", library)]
                other_tile["units"] = [queries.create_unit_dict(unit_type, "A", library)]
                untouched = tile["units"][0]
                elsewhere = other_tile["units"][0]
                position = {"provinces": [tile["id"]], "unit_type": unit_type}
                rules = [
                    {"kind": "add_units", **position, "country": "A", "quantity": 2, "must_control": False},
                    {"kind": "transfer_units", **position, "source_country": "A", "country": "B", "quantity": 1},
                    {"kind": "remove_units", **position, "source_country": "A", "unit_type": None, "quantity": 3},
                ]
                if scripted:
                    authored = event("add_units")
                    authored["actions"] = rules
                    game.world.nation_data["A"]["scripted_events"] = json.loads(json.dumps([authored]))
                    process_scripted_events(game)
                else:
                    focus_trees.store_tree(game.world, "A", {"units": {"name": "Units", "turns": 1, "effects": rules}})
                    focus_trees.queue_focus(game.world, "A", "units")
                    focus_trees.start_queued(game)
                    focus_trees.tick(game)
                    self.assertFalse(focus_trees.progress_for(game.world, "A").get("skipped_rewards"))

                self.assertEqual([unit["owner"] for unit in tile["units"]], ["C", "B"])
                self.assertIs(tile["units"][0], untouched)
                self.assertIs(other_tile["units"][0], elsewhere)
                transferred = tile["units"][1]
                self.assertEqual(transferred["type"], unit_type)
                self.assertTrue(transferred["unit_id"])
                self.assertEqual(transferred["order"], {})

    def test_shared_editor_can_choose_member_disband_and_transfer_units_on_water(self):
        from ui.dialogs import scenario_rule_editor

        game = self.game
        province_id = max(game.world.id_to_province) + 1
        game.world.id_to_province[province_id] = {"terrain": "ocean", "owner": "Unclaimed"}
        choices = [False, None, None, "B"]
        saved = []

        def choose(_title, _label, items, accept, _back):
            selected = choices.pop(0)
            self.assertIn(selected, [item[1] for item in items])
            accept(selected)

        def unexpected_back():
            self.fail("The selected option was treated as Cancel.")

        def pick_province(map_screen, on_result, *, initial_ids, multiple, include_water, allow_empty):
            self.assertIs(map_screen, game)
            self.assertEqual(initial_ids, ())
            self.assertTrue(multiple)
            self.assertTrue(include_water)
            self.assertFalse(allow_empty)
            on_result((province_id,))

        for rule_id in ("disband_faction", "transfer_units"):
            with patch.object(queries, "get_unit_library", return_value={}), \
                    patch.object(scenario_rule_editor.province_picker, "pick_provinces", side_effect=pick_province), \
                    patch.object(scenario_rule_editor.dialogs, "ask_integer", side_effect=lambda _title, _label, accept, **_: accept(2)):
                scenario_rule_editor.edit_fields(game, "A", scenario_options.REWARDS[rule_id], {}, saved.append,
                                                unexpected_back, choose=choose, redraw=lambda: None)
        self.assertEqual(saved, [{"require_leader": False}, {"provinces": [province_id], "source_country": None,
                                                             "unit_type": None, "country": "B", "quantity": 2}])

    def edit_condition(self, kind, entry, *, choices=(), countries=None, numbers=()):
        """Answer the shared editor's questions in order, and return the saved options and the questions."""
        from ui.dialogs import scenario_rule_editor

        choices, numbers, saved, asked = list(choices), list(numbers), [], []

        def choose(_title, label, items, accept, _back, **_options):
            asked.append(label)
            selected = choices.pop(0)
            self.assertIn(selected, [item[1] if isinstance(item, tuple) else item for item in items])
            accept(selected)

        def check(_parent, _title, label, items, accept, **_options):
            asked.append(label)
            self.assertEqual({item.key for item in items if getattr(item, "checked", False)}, set(entry.get("countries", ())))
            accept(countries)

        def ask_number(_title, label, accept, **_options):
            asked.append(label)
            accept(numbers.pop(0))

        with patch.object(scenario_rule_editor.pickers, "open_checkbox_list", side_effect=check), \
                patch.object(scenario_rule_editor.dialogs, "ask_integer", side_effect=ask_number):
            scenario_rule_editor.edit_fields(self.game, "A", scenario_options.CONDITIONS[kind], entry, saved.append,
                                             lambda: saved.append(None), choose=choose, redraw=lambda: None)
        return saved, asked

    def test_shared_editor_asks_how_many_must_match_only_for_more_than_one_country(self):
        labels = scenario_options.FIELD_LABELS
        saved, asked = self.edit_condition("at_war", {"countries": ["B"], "every": False}, choices=[None], countries=["C"])
        self.assertEqual(saved, [{"countries": ["C"]}])
        self.assertNotIn(labels["every"], asked)
        saved, asked = self.edit_condition("at_war", {}, choices=["D", False], countries=["B", "C"])
        self.assertEqual(saved, [{"country": "D", "countries": ["B", "C"], "every": False}])
        self.assertIn(labels["every"], asked)
        # Cancel in the first question leaves the condition as it was.
        self.assertEqual(self.edit_condition("has_truce", {}, countries=None)[0], [None])

    def test_only_an_optional_choice_can_stay_empty(self):
        for rules, kind, field, label in (("CONDITIONS", "at_war", "country", "This Country"), ("ACTIONS", "answer_proposal", "proposal", "Any Proposal"),
                                          ("CONDITIONS", "received_action", "proposal", ""), ("ACTIONS", "give_province", "country", ""),
                                          ("ACTIONS", "transfer_province", "country", "Any")):
            with self.subTest(kind=kind):
                self.assertEqual(scenario_options.empty_choice(getattr(scripted_events, rules)[kind], field), label)

    def test_shared_editor_asks_for_an_upper_limit_only_for_a_range(self):
        saved, asked = self.edit_condition("turn", {}, choices=[">="], numbers=[5])
        self.assertEqual((saved, len(asked)), ([{"operator": ">=", "turn": 5}], 2))
        saved, _asked = self.edit_condition("turn", {}, choices=["BETWEEN"], numbers=[5, 9])
        self.assertEqual(saved, [{"operator": "BETWEEN", "turn": 5, "maximum": 9}])

    def test_ai_war_waits_apply_by_country_and_survive_save(self):
        world = self.game.world
        world.ai_war_waits = {country: scenario_options.parse_until(text) for country, text in (
            (scenario_options.ALL_COUNTRIES, "1941-01-01"), ("C", " 1939-09-01 "), ("D", "4"))}
        world.scenario_settings["turns_to_wait_before_war"] = 6
        time = world.time_manager
        for (year, month, day, turn), over in (((1939, 7, 30, 3), ""), ((1939, 7, 30, 4), "D"), ((1939, 8, 1, 4), "CD"),
                                               ((1941, 0, 1, 4), "ABCD")):
            time.year, time.month_index, time.day, time.total_turns = year, month, day, turn
            with self.subTest(year=year, month=month, turn=turn):
                self.assertEqual("".join(country for country in "ABCD" if scenario_options.ai_war_wait_is_over(world, country)), over)

        saved = json.loads(json.dumps(queries.build_save_dict(self.game, include_provinces=False)))
        self.assertEqual(saved["ai_war_waits"], world.ai_war_waits)

        # Like global rules, the waits need scripted events. Without them the scenario setting applies.
        world.scenario_settings["use_scripted_events"] = False
        self.assertFalse(scenario_options.ai_war_wait_is_over(world, "D"))
        time.total_turns = 6
        self.assertTrue(scenario_options.ai_war_wait_is_over(world, "C"))

    def test_guarantee_and_access_requests_are_queued_through_normal_diplomacy(self):
        self.game.world.nation_data["A"]["scripted_events"] = [
            request("GUARANTEE", "B"),
            request("REQ_MILITARY_ACCESS", "C"),
        ]

        process_scripted_events(self.game)

        self.assertEqual(self.game.pending_action("A", "B"), guarantees.ACTION)
        self.assertEqual(self.game.pending_action("A", "C"), "REQ_MILITARY_ACCESS")
        self.game.run_turn()
        self.assertIn("B", guarantees.guaranteed_targets("A", self.game.world.nation_data))

    def test_specific_accept_action_only_answers_its_matching_request(self):
        self.game.set_war("B", "C")
        self.game.propose("A", "B", military_attaches.ACTION)
        self.game.run_turn()  # The request arrives at B.
        self.game.world.nation_data["B"]["scripted_events"] = [event("answer_proposal", country="A", proposal=military_attaches.ACTION, accept=True)]

        process_scripted_events(self.game)

        verdict, action = diplomacy_messages.get_response_status(self.game.world.nation_data, "B", "A")
        self.assertEqual((verdict, action), (diplomacy_messages.RESPONSE_ACCEPT,
                                             military_attaches.ACTION))

    def test_scripted_trade_deal_gives_owned_land_only_after_the_target_accepts(self):
        nation_data = self.game.world.nation_data
        home, other = self.game.home_of("A"), self.game.home_of("C")
        self.game.border(home["id"], self.game.home_of("B")["id"])
        nation_data["A"]["scripted_events"] = [event("offer_land", country="B", provinces=[home["id"], other["id"]])]
        # The event replaces an unsent trade offer that has different terms.
        self.game.propose("A", "B", "TRADE")

        process_scripted_events(self.game)

        offer = diplomacy_messages.get_pending(nation_data, "A", "B")
        self.assertEqual(offer["action"], "TRADE")
        self.assertEqual(offer["message"], "")
        self.assertEqual(deal.tile_transfers(offer["parameters"]), {home["id"]: "B"})
        self.game.run_turn()
        self.assertEqual(home["owner"], "A")
        nation_data["B"]["scripted_events"] = [event("answer_proposal", country="A", accept=True)]
        process_scripted_events(self.game)
        self.game.run_turn()
        self.assertEqual(home["owner"], "B")
        self.assertEqual(other["owner"], "C")

    def test_scripted_trade_deal_without_owned_land_is_not_queued(self):
        other = self.game.home_of("C")
        self.game.world.nation_data["A"]["scripted_events"] = [event("offer_land", country="B", provinces=[other["id"]])]

        process_scripted_events(self.game)

        self.assertEqual(self.game.world.nation_data["A"]["pending_diplomacy"], {})

    def land_request_fixture(self):
        """A may ask B for `wanted`. B's event accepts that request only."""
        nation_data = self.game.world.nation_data
        home, wanted = self.game.home_of("A"), self.game.home_of("B")
        extra = next(province for province in self.game.world.map_data.values() if province["owner"] == "C")
        extra["owner"] = "B"
        self.game.border(home["id"], wanted["id"], extra["id"])
        accept = event("answer_proposal", [{"kind": "received_land_request", "country": "A", "provinces": [wanted["id"]]}],
                       country="A", accept=True)
        nation_data["B"]["scripted_events"] = [accept]
        return nation_data, wanted, extra

    def test_land_request_moves_the_land_only_after_the_target_accepts(self):
        nation_data, wanted, _extra = self.land_request_fixture()
        nation_data["A"]["scripted_events"] = [event("request_land", country="B", provinces=[wanted["id"]])]

        process_scripted_events(self.game)

        offer = diplomacy_messages.get_pending(nation_data, "A", "B")
        self.assertEqual(deal.tile_transfers(offer["parameters"]), {wanted["id"]: "A"})
        self.game.run_turn()
        self.assertEqual(wanted["owner"], "B")
        process_scripted_events(self.game)
        self.game.run_turn()
        self.assertEqual(wanted["owner"], "A")

    def test_land_request_can_also_make_the_target_a_puppet(self):
        nation_data, wanted, _extra = self.land_request_fixture()
        nation_data["B"]["scripted_events"][0]["conditions"][0]["become_puppet"] = True
        nation_data["A"]["scripted_events"] = [event("request_land", country="B", provinces=[wanted["id"]], become_puppet=True)]

        process_scripted_events(self.game)
        self.game.run_turn()
        self.assertFalse(nation_data["B"].get("master"))
        process_scripted_events(self.game)
        self.game.run_turn()

        self.assertEqual(wanted["owner"], "A")
        self.assertEqual(nation_data["B"]["master"], "A")

    def test_release_as_neutral_leaves_the_wars_and_faction_of_the_master(self):
        nation_data = self.game.world.nation_data
        puppet_actions.assign_puppet(self.game.world.map_data, nation_data, "A", "B")
        self.game.set_faction("Fixture Alliance", "A", "B")
        war_actions.finalize_war(self.game.world.map_data, nation_data, "C", "A")
        war_actions.finalize_war(self.game.world.map_data, nation_data, "B", "D")
        # B fights C only because of A. Its war with D is its own.
        for country, enemy in (("A", "D"), ("D", "A")):
            war_actions.remove_enemy(nation_data, country, enemy)
        self.assertTrue(queries.are_at_war("B", "C", nation_data))
        release = event("release_as_neutral", country="B")

        nation_data["D"]["scripted_events"] = [release]
        process_scripted_events(self.game)
        self.assertEqual(nation_data["B"]["master"], "A")

        nation_data["A"]["scripted_events"] = [release]
        process_scripted_events(self.game)
        self.assertFalse(nation_data["B"].get("master"))
        self.assertNotIn("B", nation_data["A"]["puppets"])
        self.assertEqual(queries.get_country_faction("B", nation_data), "")
        self.assertEqual(set(queries.get_enemies("B", nation_data)), {"D"})
        self.assertTrue(queries.are_at_war("A", "C", nation_data))

    def test_grant_and_remove_resources_take_a_fixed_amount_or_a_percentage(self):
        country = self.game.world.nation_data["A"]
        # An entry without an amount type comes from an older save and is a fixed amount.
        for kind, fields, expected in (
            ("grant_resources", {"quantity": 30}, 230), ("grant_resources", {"quantity": 30, "percentage": True}, 260),
            ("remove_resources", {"quantity": 30}, 170), ("remove_resources", {"quantity": 30, "percentage": True}, 140),
            ("remove_resources", {"quantity": 999}, 0),
        ):
            with self.subTest(kind=kind, fields=fields):
                country.update(materials=200, fired_scripted_events=[])
                country["scripted_events"] = [event(kind, resource="materials", **fields)]
                process_scripted_events(self.game)
                self.assertEqual(country["materials"], expected)

    def test_release_country_restores_a_landless_country_and_tells_the_players(self):
        world = self.game.world
        home, lost = self.game.home_of("A"), self.game.home_of("C")
        lost["owner"] = "A"
        lost["cores"] = ["C"]
        release = event("release_country")
        release["actions"] = [
            {"kind": "release_country", "released_country": "C"},
            {"kind": "notify_players", "message": "C is free."},
        ]
        world.nation_data["A"]["scripted_events"] = [release]

        process_scripted_events(self.game)

        self.assertEqual((home["owner"], lost["owner"]), ("A", "C"))
        self.assertFalse(world.nation_data["C"].get("master"))
        for player in ("A", "B"):
            notice = next(message for message in world.nation_data[player]["inbox"] if message["content"] == "C is free.")
            self.assertTrue(diplomacy_messages.is_system_notice(notice))
        self.assertFalse(any(message["content"] == "C is free." for message in world.nation_data["D"].get("inbox", [])))

    def test_transfer_puppet_swaps_the_side_of_the_old_master_for_the_new_one(self):
        # A is the old master, B the puppet, C the new master. A fights D and E. C fights E only.
        self.game = StubMapScreen(["A", "B", "C", "D", "E"], human_players=("A", "B"))
        world = self.game.world
        nation_data = world.nation_data
        self.game.set_faction("Old Alliance", "A", "B")
        self.game.set_faction("New Alliance", "C")
        puppet_actions.assign_puppet(world.map_data, nation_data, "A", "B", "Integrated")
        for attacker, target in (("D", "A"), ("E", "A"), ("E", "C")):
            war_actions.finalize_war(world.map_data, nation_data, attacker, target)
        self.assertEqual(set(queries.get_enemies("B", nation_data)), {"D", "E"})

        def transfer(new_master):
            nation_data["A"]["fired_scripted_events"] = []
            nation_data["A"]["scripted_events"] = [event("transfer_puppet", country="B", new_master=new_master)]
            process_scripted_events(self.game)

        for invalid in ("A", "B", "Missing"):
            with self.subTest(invalid):
                transfer(invalid)
                self.assertEqual(nation_data["B"]["master"], "A")

        transfer("C")
        self.assertEqual((nation_data["B"]["master"], nation_data["B"]["puppet_type"]), ("C", "Integrated"))
        self.assertNotIn("B", nation_data["A"]["puppets"])
        self.assertIn("B", nation_data["C"]["puppets"])
        self.assertEqual(queries.get_country_faction("B", nation_data), "New Alliance")
        self.assertEqual(set(queries.get_enemies("B", nation_data)), {"E"})
        self.assertNotIn("E", nation_data["B"].get("truces", {}))

    def test_authored_war_on_an_integrated_puppet_goes_to_its_master(self):
        for source in ("event", "focus"):
            for puppet_type, declared_on in (("Integrated", "C"), ("Autonomous", "B")):
                with self.subTest(source=source, puppet_type=puppet_type):
                    self.game = StubMapScreen(["A", "B", "C", "D"], human_players=("A", "B"))
                    world = self.game.world
                    nation_data = world.nation_data
                    puppet_actions.assign_puppet(world.map_data, nation_data, "C", "B", puppet_type)
                    if source == "event":
                        # Naming the master too must not matter.
                        targets = ("B", "C") if puppet_type == "Integrated" else ("B",)
                        nation_data["A"]["scripted_events"] = [request("WAR_DECLARATION", target) for target in targets]
                        process_scripted_events(self.game)
                    else:
                        rule = scenario_options.REWARDS["draft_diplomacy"]
                        parameters = {"request": "WAR_DECLARATION", "country": "B", "message": ""}
                        self.assertEqual(list(scenario_options.reward_failures(self.game, "A", rule, parameters)), [])
                    self.game.run_turn()
                    self.assertEqual(set(queries.get_enemies("A", nation_data)), {"B", "C"})
                    self.assertEqual(nation_data["B"]["master"], "C")
                    self.assertIn(f"WAR DECLARED: A has declared war on {declared_on}!", nation_data["GLOBAL_EVENTS"]["log"])

    def test_authored_war_target_never_turns_on_the_own_side(self):
        integrated, autonomous = {"puppet_type": "Integrated"}, {"puppet_type": "Autonomous"}
        countries = {"M": {}, "I": {**integrated, "master": "M"}, "J": {**integrated, "master": "I"},
                     "S": {**autonomous, "master": "M"}, "X": {}, "Lost": {**integrated, "master": ""}}
        for sender, target, expected in (("X", "I", "M"), ("X", "J", "M"), ("X", "S", "S"), ("X", "M", "M"),
                                         ("X", "Lost", "Lost"), ("X", "Missing", "Missing"),
                                         ("M", "I", "I"), ("S", "I", "I")):
            with self.subTest(sender=sender, target=target):
                self.assertEqual(action_definitions.authored_war_target(sender, target, countries), expected)

    def test_transfer_puppet_to_an_attacker_ends_their_war(self):
        world = self.game.world
        nation_data = world.nation_data
        puppet_actions.assign_puppet(world.map_data, nation_data, "A", "B")
        war_actions.finalize_war(world.map_data, nation_data, "C", "A")

        self.assertTrue(puppet_actions.finalize_puppet_transfer(world.map_data, nation_data, "A", "B", "C"))

        self.assertEqual(nation_data["B"]["master"], "C")
        self.assertFalse(queries.are_at_war("B", "C", nation_data))
        self.assertTrue(queries.are_at_war("A", "C", nation_data))

    def test_received_land_request_matches_only_the_exact_land(self):
        nation_data, wanted, extra = self.land_request_fixture()
        ask, other = deal.tiles_clause("B", "A", [wanted["id"]]), deal.tiles_clause("B", "A", [extra["id"]])
        cases = (
            ("exact", [ask], True),
            ("sender adds a payment", [ask, deal.resources_clause("A", "B", "materials", 5)], True),
            ("extra province", [ask, other], False),
            ("different province", [other], False),
            ("also asks for resources", [ask, deal.resources_clause("B", "A", "materials", 5)], False),
            ("also asks for a puppet", [ask, {"type": deal.VASSALIZE, "master": "A", "subject": "B"}], False),
            ("also asks for access", [ask, {"type": deal.MILITARY_ACCESS, "grantor": "B", "grantee": "A"}], False),
            ("only a gift", [deal.resources_clause("A", "B", "materials", 5)], False))
        for label, terms, matches in cases:
            with self.subTest(label):
                agreement = deal.new(deal.KIND_TRADE, ["A"], ["B"], terms)
                nation_data["B"]["fired_scripted_events"] = []
                self.assertEqual(scripted_events.scripted_event_response_preview(self.game, "B", "A", "TRADE", agreement),
                                 "YES" if matches else None)
                nation_data["A"]["pending_diplomacy"] = {}
                nation_data["B"]["diplo_responses"] = {}
                diplomacy_messages.set_pending(nation_data, "A", "B", "TRADE", turns=1, parameters=agreement)
                process_scripted_events(self.game)
                self.assertEqual("A" in nation_data["B"]["diplo_responses"], matches)
        nation_data["B"]["fired_scripted_events"] = []
        nation_data["B"]["scripted_events"][0]["conditions"][0]["become_puppet"] = True
        for terms, response in (([ask], None), ([ask, deal.puppet_clause("A", "B")], "YES"),
                                ([ask, other, deal.puppet_clause("A", "B")], None)):
            agreement = deal.new(deal.KIND_TRADE, ["A"], ["B"], terms)
            self.assertEqual(scripted_events.scripted_event_response_preview(self.game, "B", "A", "TRADE", agreement), response)
        # The terms are still unknown before the player opens the deal screen.
        self.assertEqual(scripted_events.scripted_event_response_preview(self.game, "B", "A", "TRADE"), "MAYBE")
        self.assertIsNone(scripted_events.scripted_event_response_preview(self.game, "B", "A", "REQ_MILITARY_ACCESS"))

    def test_land_request_replaces_a_waiting_ordinary_trade_but_not_an_earlier_event(self):
        nation_data, wanted, _extra = self.land_request_fixture()
        nation_data["A"].update(materials=10, scripted_events=[event("request_land", country="B", provinces=[wanted["id"]])])
        ordinary = deal.new(deal.KIND_TRADE, ["A"], ["B"], [deal.resources_clause("A", "B", "materials", 5)])
        diplomacy_messages.set_pending(nation_data, "A", "B", "TRADE", turns=1, parameters=ordinary, escrow={"materials": 5})

        process_scripted_events(self.game)

        request = diplomacy_messages.get_pending(nation_data, "A", "B")
        self.assertEqual(deal.tile_transfers(request["parameters"]), {wanted["id"]: "A"})
        self.assertEqual(nation_data["A"]["materials"], 15)

        request["turns"] = 1
        nation_data["A"]["fired_scripted_events"] = []
        process_scripted_events(self.game)
        self.assertIs(diplomacy_messages.get_pending(nation_data, "A", "B"), request)

    def test_a_member_leaves_its_faction_through_an_event(self):
        nation_data = self.game.world.nation_data
        self.game.set_faction("Pact", "A", "B", "C")
        nation_data["B"]["scripted_events"] = [event("leave_faction")]

        process_scripted_events(self.game)

        self.assertEqual(queries.get_country_faction("B", nation_data), "")
        self.assertEqual(queries.get_country_faction("C", nation_data), "Pact")

    def test_scripted_volunteer_offer_reserves_requested_divisions(self):
        self.game.set_war("B", "C")
        home = self.game.home_of("A")
        home["units"] = [division("A") for _ in range(10)]
        self.game.border(home["id"], self.game.home_of("B")["id"])
        self.game.world.nation_data["A"]["scripted_events"] = [
            event("offer_volunteers", country="B", quantity=1)]

        process_scripted_events(self.game)

        self.assertEqual(self.game.pending_action("A", "B"), volunteers.ACTION)
        self.assertEqual(len(home["units"]), 9)
        self.assertEqual(volunteers.mission_state(self.game.world.nation_data, "A", "B"),
                         volunteers.AWAITING)

    def test_volunteer_offer_can_use_the_remaining_capacity_when_enabled(self):
        self.game.set_war("B", "C")
        home = self.game.home_of("A")
        home["units"] = [division("A") for _ in range(10)]  # Cap is one.
        self.game.border(home["id"], self.game.home_of("B")["id"])
        self.game.world.nation_data["A"]["scripted_events"] = [
            event("offer_volunteers", country="B", quantity=5, up_to_capacity=True)]

        process_scripted_events(self.game)

        self.assertEqual(self.game.pending_action("A", "B"), volunteers.ACTION)
        self.assertEqual(len(home["units"]), 9)

    def test_new_diplomacy_conditions_cover_relationships_and_volunteer_counts(self):
        self.game.set_war("B", "C")
        home = self.game.home_of("A")
        home["units"] = [division("A") for _ in range(10)]
        self.game.world.nation_data["A"]["volunteer_missions"] = {
            "D": {"state": volunteers.AWAITING,
                  "held_units": [{"unit": division("A"), "origin_id": home["id"]}]}}
        self.assertTrue(guarantees.grant("A", "D", self.game.world.nation_data)[0])
        self.assertTrue(military_attaches.send("A", "B", self.game.world.nation_data)[0])
        self.game.world.nation_data["C"]["military_access"] = ["A"]
        self.game.world.nation_data["A"]["military_access"] = ["B"]
        conditions = [
            {"kind": "guaranteeing", "countries": ["D"]},
            {"kind": "guaranteeing", "countries": ["C"], "negate": True},
            {"kind": "has_attache", "countries": ["B"]},
            {"kind": "has_attache", "countries": ["C"], "negate": True},
            {"kind": "has_military_access", "countries": ["C"]},
            {"kind": "has_military_access", "countries": ["B"], "negate": True},
            {"kind": "grants_military_access", "countries": ["B"]},
            {"kind": "grants_military_access", "countries": ["C"], "negate": True},
            {"kind": "volunteers_sent", "operator": "==", "amount": 1},
            {"kind": "volunteer_capacity", "operator": "==", "amount": 1},
        ]
        self.game.world.nation_data["A"]["scripted_events"] = [
            event("send_message", conditions, country="D", message="All checks passed.")]

        process_scripted_events(self.game)

        self.assertEqual(self.game.pending_action("A", "D"), "MSG:All checks passed.")

    def test_specific_volunteer_acceptance_answers_an_arrived_offer(self):
        self.game.set_war("B", "C")
        home = self.game.home_of("A")
        home["units"] = [division("A") for _ in range(10)]
        self.game.border(home["id"], self.game.home_of("B")["id"])
        self.game.world.nation_data["A"]["scripted_events"] = [
            event("offer_volunteers", country="B", quantity=1)]
        process_scripted_events(self.game)
        self.game.run_turn()
        self.game.world.nation_data["B"]["scripted_events"] = [
            event("answer_proposal", country="A", proposal=volunteers.ACTION, accept=True)]

        process_scripted_events(self.game)

        verdict, action = diplomacy_messages.get_response_status(self.game.world.nation_data, "B", "A")
        self.assertEqual((verdict, action), (diplomacy_messages.RESPONSE_ACCEPT,
                                             volunteers.ACTION))

    def test_scripted_master_war_makes_the_puppet_leave_the_faction_first(self):
        """The historical Albania event must not leave Axis members at war."""
        self.game.set_faction("Axis", "A", "B")
        self.game.world.nation_data["A"]["puppets"] = ["B"]
        self.game.world.nation_data["B"].update(master="A", puppet_type="Autonomous")
        self.game.world.nation_data["A"]["scripted_events"] = [request("WAR_DECLARATION", "B")]

        process_scripted_events(self.game)
        self.game.run_turn()

        self.assertEqual(queries.get_country_faction('A', self.game.world.nation_data), "Axis")
        self.assertEqual(queries.get_country_faction('B', self.game.world.nation_data), "")
        self.assertIn("B", self.game.world.nation_data["A"]["at_war_with"])
        self.assertIn("A", self.game.world.nation_data["B"]["at_war_with"])

    def test_illegal_scripted_diplomacy_actions_are_not_queued(self):
        """Scripted events use the same structural rules as the player UI."""
        self.game.set_faction("Axis", "A", "B")
        self.game.world.nation_data["A"]["scripted_events"] = [
            request("WAR_DECLARATION", "B"),
            request("PEACE_TREATY", "C"),
            request("GUARANTEE", "B"),
            request("SEND_MILITARY_ATTACHE", "C"),
            request("REQ_MILITARY_ACCESS", "A"),
        ]

        process_scripted_events(self.game)

        self.assertEqual(self.game.world.nation_data["A"]["pending_diplomacy"], {})

    def test_scripted_direct_effects_ignore_missing_targets_and_provinces(self):
        home = self.game.home_of("A")
        self.game.world.nation_data["A"]["scripted_events"] = [{
            "conditions": [{"kind": "always"}],
            "actions": [
                {"kind": "give_province", "country": "Missing", "provinces": [home["id"]], "must_control": False},
                {"kind": "add_units", "country": "Missing", "provinces": [home["id"]], "unit_type": "Infantry Type 1910",
                 "quantity": 1, "must_control": False},
                {"kind": "queue_claim", "provinces": [999999]},
                {"kind": "revoke_all_claims", "country": "Missing"},
                {"kind": "send_message", "country": "Missing", "message": "Hello."},
                {"kind": "send_message", "message": "The country is not chosen yet."},
                {"kind": "Unknown Action"},
            ],
            "fire_once": True,
            "trigger_type": "Both",
        }]

        process_scripted_events(self.game)

        self.assertEqual(home["owner"], "A")
        self.assertEqual(home["units"], [])
        self.assertEqual(self.game.world.nation_data["A"].get("claim_queue", []), [])
        self.assertEqual(self.game.world.nation_data["A"]["pending_diplomacy"], {})

    def test_scripted_spawn_uses_active_library_and_land_base_rules(self):
        home = self.game.home_of("A")
        water = self.game.add_province("A", terrain="ocean")
        aircraft = "Fixture Aircraft I"
        stats = {"air_role": "fighter", "health": 100, "attack": 10, "defense": 5, "speed": 1}
        self.game.world.nation_data["A"]["scripted_events"] = [
            event("add_units", country="A", provinces=[water["id"], home["id"]], unit_type=aircraft, quantity=1, must_control=False),
            event("add_units", country="A", provinces=[home["id"]], unit_type="Disabled Fixture I", quantity=1, must_control=False),
        ]

        with patch.object(queries, "get_unit_library", return_value={aircraft: stats}):
            process_scripted_events(self.game)

        self.assertEqual([unit["type"] for unit in home["units"]], [aircraft])
        self.assertEqual(water["units"], [])


class ScriptedMessageWritingTests(unittest.TestCase):
    """An "AI generate" request waits in the event pass, and one model batch
    writes its message after the pass."""

    def setUp(self):
        from map_logic.ai import ai_settings
        self.game = StubMapScreen(["A", "B", "C"], human_players=("B",))
        self.game.session.force_skip_llm = False
        self.game.world.nation_data["A"]["scripted_events"] = [
            event("send_message", country="B", message="Hello.", ai_message=True),
            event("send_message", country="C", message="Hi.", ai_message=True)]
        # FULL writes to a human only, so A's line to C stays the event's own.
        for name, value in (("get_ai_mode", lambda: "CLAUDE"),
                            ("get_ai_immersion_level", lambda: "FULL")):
            patcher = patch.object(ai_settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.asked = []

    def write(self, answer):
        from map_logic.ai import ai_handler

        async def generate(_nation_data, _active, country, target, *args, **kwargs):
            self.asked.append((country, target))
            return answer
        patcher = patch.object(ai_handler, "generate_proactive_text", generate)
        patcher.start()
        self.addCleanup(patcher.stop)
        process_scripted_events(self.game)
        self.assertEqual(self.asked, [], "the event pass must not wait for the model")
        asyncio.run(scripted_events.write_event_messages(self.game))
        pending = self.game.world.nation_data["A"]["pending_diplomacy"]
        return pending["B"]["message"], pending["C"]["message"]

    def test_the_model_writes_the_message_to_a_human(self):
        self.assertEqual(self.write("Model words."), ("Model words.", "Hi."))
        self.assertEqual(self.asked, [("A", "B")])
        self.assertEqual(self.game.session.scripted_messages, [])

    def test_a_message_the_model_does_not_write_keeps_the_events_words(self):
        self.assertEqual(self.write(None), ("Hello.", "Hi."))

    def test_a_forecast_keeps_the_queued_messages(self):
        """The AI and the UI also run the event pass, to forecast scripted
        answers. The UI can do that while the turn waits for the model."""
        process_scripted_events(self.game)
        queued = list(self.game.session.scripted_messages)
        self.assertEqual([(job["nation"], job["target"]) for job in queued], [("A", "B"), ("A", "C")])
        process_scripted_events(self.game, preview_request=("A", "B", "MSG:Hello."))
        self.assertEqual(self.game.session.scripted_messages, queued)


class ScriptedConditionRuleTests(unittest.TestCase):
    def run_state(self, *, turn=5, variables=(), preview=None, humans=()):
        world = SimpleNamespace(script_variables=list(variables), nation_data={}, map_data={}, id_to_province={},
                                time_manager=SimpleNamespace(total_turns=turn))
        return scripted_events.EventRun(None, world, {"A", "B"}, list(humans), preview)

    def met(self, run, *conditions):
        return scripted_events._conditions_met(run, "A", list(conditions))

    def test_war_condition_can_name_two_other_countries(self):
        """The event's own country is not part of the war, and wars with other countries do not count."""
        game = StubMapScreen(["A", "B", "C", "D"])
        nation_data = game.world.nation_data
        condition = {"kind": "at_war", "country": "B", "countries": ["C"]}

        def fires():
            nation_data["A"].update(scripted_events=[event("leave_faction", [condition])], fired_scripted_events=[])
            process_scripted_events(game)
            return bool(nation_data["A"]["fired_scripted_events"])

        self.assertFalse(fires())
        war_actions.link_war(nation_data, "B", "D")
        war_actions.link_war(nation_data, "C", "A")
        self.assertFalse(fires())
        war_actions.link_war(nation_data, "B", "C")
        self.assertTrue(fires())
        condition.update(country="C", countries=["B"])
        self.assertTrue(fires())
        self.assertEqual(scenario_options.describe(game.world, condition, scenario_options.CONDITIONS), "C is at war with B")

    def test_reversed_text_says_what_the_condition_checks(self):
        world = self.run_state().world
        for every, negate, text in ((True, False, "This country is at war with B, C"), (False, False, "This country is at war with any of B, C"),
                                    # Not at war with any of them.
                                    (False, True, "This country is at peace with B, C"),
                                    (True, True, "This country is at peace with any of B, C")):
            entry = {"kind": "at_war", "countries": ["B", "C"], "every": every, "negate": negate}
            self.assertEqual(scenario_options.describe(world, entry, scenario_options.CONDITIONS), text)

    def test_a_country_without_land_fails_a_relation_and_its_reverse(self):
        run = self.run_state()
        for negate in (False, True):
            self.assertFalse(self.met(run, {"kind": "at_war", "countries": ["Gone"], "negate": negate}))
            self.assertFalse(self.met(run, {"kind": "player_controlled", "country": "Gone", "negate": negate}))

    def test_player_control_can_be_checked_for_this_country_or_another(self):
        run = self.run_state(humans=("B",))
        self.assertTrue(self.met(run, {"kind": "player_controlled", "country": "B"}))
        self.assertTrue(self.met(run, {"kind": "player_controlled", "negate": True}))

    def test_province_and_core_checks_need_every_one_and_can_be_reversed(self):
        run = self.run_state()
        run.world.map_data = {number: {"id": number, "owner": owner, "cores": ["X"]} for number, owner in ((1, "A"), (2, "B"))}
        run.world.id_to_province = run.world.map_data
        for owner in ("B", "A"):
            run.world.map_data[2]["owner"] = owner
            for options in ({"kind": "owns_province", "provinces": [1, 2]}, {"kind": "owns_all_cores_of", "countries": ["X"]}):
                with self.subTest(options=options, owner=owner):
                    self.assertIs(self.met(run, options), owner == "A")
                    self.assertIs(self.met(run, {**options, "negate": True}), owner != "A")
            self.assertTrue(self.met(run, {"kind": "owns_province", "provinces": [1, 2], "every": False}))
            self.assertIs(self.met(run, {"kind": "owns_province", "country": "B", "provinces": [2]}), owner == "B")

    def test_every_rule_has_labels_for_its_options_and_a_description(self):
        for rules in (scripted_events.CONDITIONS, scripted_events.ACTIONS):
            for name, rule in rules.items():
                with self.subTest(rule=name):
                    self.assertLessEqual(set(rule.fields), scenario_options.FIELD_LABELS.keys())
                    self.assertLessEqual(set(rule.optional_fields) | set(rule.living_fields), set(rule.fields))
                    text = dict.fromkeys(rule.fields, "x")
                    self.assertTrue(rule.description.format(**text))
                    rule.reversed_description.format(**text)

    def test_events_have_every_focus_rule_and_only_event_rules_read_the_pass(self):
        for shared, rules in ((scenario_options.CONDITIONS, scripted_events.CONDITIONS),
                              (scenario_options.REWARDS, scripted_events.ACTIONS)):
            self.assertLessEqual(shared.keys(), rules.keys())
            for name, rule in rules.items():
                with self.subTest(rule=name):
                    self.assertTrue(isinstance(rule, scripted_events.EventRule) or rule is shared[name])
            self.assertFalse(any(isinstance(rule, scripted_events.EventRule) for rule in shared.values()))

    def test_turn_comparisons_and_ranges(self):
        run = self.run_state(turn=5)
        for options, expected in (({"operator": "==", "turn": 5}, True), ({"operator": ">", "turn": 5}, False),
                                  ({"operator": "!=", "turn": 4}, True),
                                  ({"operator": "BETWEEN", "turn": 5, "maximum": 6}, True),
                                  ({"operator": "BETWEEN", "turn": 6, "maximum": 9}, False),
                                  # An unfinished range never passes.
                                  ({"operator": "BETWEEN", "turn": 5}, False), ({"operator": "==", "turn": "5"}, False)):
            with self.subTest(options=options):
                self.assertIs(self.met(run, {"kind": "turn", **options}), expected)

    def test_variables_compare_as_their_own_type(self):
        run = self.run_state(variables=[{"name": "n", "type": "int", "value": "3.9"}, {"name": "s", "type": "string", "value": "yes"}])
        for variable, operator, value, expected in (("n", "==", "3", True), ("n", "!=", "4", True), ("n", "==", "text", False),
                                                    ("s", "==", "yes", True), ("s", "!=", "no", True), ("s", ">", "a", False),
                                                    ("missing", "==", "0", False)):
            with self.subTest(variable=variable, operator=operator, value=value):
                self.assertIs(self.met(run, {"kind": "scenario_variable", "variable": variable, "operator": operator, "value": value}), expected)

    def test_operators_follow_the_rule_and_the_variable_type(self):
        world = self.run_state(variables=[{"name": "n", "type": "int", "value": "3"}, {"name": "s", "type": "string", "value": "yes"}]).world
        rules = scripted_events.CONDITIONS
        self.assertIn("BETWEEN", scenario_options.condition_operators(world, rules["turn"]))
        self.assertNotIn("BETWEEN", scenario_options.condition_operators(world, rules["date"]))
        self.assertIn(">", scenario_options.condition_operators(world, rules["scenario_variable"], "n"))
        self.assertEqual(scenario_options.condition_operators(world, rules["scenario_variable"], "s"), ("==", "!="))

    def test_every_random_condition_draws_and_a_preview_draws_none(self):
        never = {"kind": "always", "negate": True}
        rolled = {"kind": "random_chance", "percent": 51}
        with patch.object(scripted_events.random, "random", return_value=0.5) as draw:
            self.assertFalse(self.met(self.run_state(), never, rolled, rolled))
            self.assertEqual(draw.call_count, 2)
            self.assertTrue(self.met(self.run_state(), rolled))
            self.assertFalse(self.met(self.run_state(), {**rolled, "percent": 50}))
            draw.reset_mock()
            self.assertIsNone(self.met(self.run_state(preview=("A", "B", "TRADE")), {**rolled, "negate": True}))
            draw.assert_not_called()

    def test_chains_combine_known_and_unknown_results(self):
        chain = scripted_events._chain_condition_result
        for previous, current, name, expected in (
                (True, False, "AND", False), (True, True, "NAND", False), (False, True, "OR", True),
                (False, False, "NOR", True), (True, True, "XOR", False), (True, None, "AND", None),
                (False, None, "AND", False), (True, None, "OR", True), (None, True, "XOR", None),
                (True, False, "unknown", True)):
            with self.subTest(previous=previous, current=current, chain=name):
                self.assertIs(chain(previous, current, name), expected)


if __name__ == "__main__":
    unittest.main()

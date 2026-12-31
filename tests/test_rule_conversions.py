"""Older scripted event and focus tree rules become current entries on load."""

import copy
import unittest

from data import queries
from data.migrations import conversions
from map_logic import focus_trees, scenario_options
from map_logic.ai import scripted_events


def convert(record, *, default_tree=None):
    """Convert one country's record as a save and as a history turn, which must agree and change nothing on a second load."""
    results = []
    for load in (conversions.convert_save, conversions.convert_history_turn):
        saved = {"nation_data": {"A": copy.deepcopy(record)}, "default_focus_tree": copy.deepcopy(default_tree or {})}
        load(saved, {})
        first = copy.deepcopy(saved)
        load(saved, {})
        if saved != first:
            raise AssertionError("a conversion changed current data")
        results.append((saved["nation_data"]["A"], saved["default_focus_tree"]))
    if results[0] != results[1]:
        raise AssertionError("a save and a history turn converted differently")
    return results[0]


def convert_event(conditions=(), actions=()):
    record, _tree = convert({"scripted_events": [{"conditions": list(conditions), "actions": list(actions)}]})
    event, = record["scripted_events"]
    return event["conditions"], event["actions"]


def condition(label, value="", operator="==", **fields):
    (entry,), _actions = convert_event([{"chain": "AND", "type": label, "operator": operator, "value": value, **fields}])
    assert entry.pop("chain") == "AND"
    return entry


def actions(label, target="None", message="", **fields):
    return convert_event(actions=[{"type": label, "target": target, "message": message, **fields}])[1]


def complete(rules, entry):
    rule = rules[entry["kind"]]
    try:
        scenario_options.validate_parameters(rule, scenario_options.entry_parameters(entry))
    except ValueError:
        return False
    return True


class ConditionConversionTests(unittest.TestCase):
    def test_country_lists_keep_their_meaning_when_a_label_was_negative(self):
        for label, kind, negate in (("At War With", "at_war", False), ("At Peace With", "at_war", True),
                                    ("Country Exists", "country_exists", False), ("Country Doesn't Exist", "country_exists", True),
                                    ("Not In Faction With", "in_faction_with", True), ("Not Bordering", "bordering", True),
                                    ("Doesn't Have Military Attaché", "has_attache", True)):
            reverse = {"negate": True} if negate else {}
            with self.subTest(label=label):
                self.assertEqual(condition(label, "B"), {"kind": kind, "countries": ["B"], **reverse})
                # "Not ... With B, C" needed a negative result for both countries.
                every = {"every": False} if negate else {}
                self.assertEqual(condition(label, "B, C,B"), {"kind": kind, "countries": ["B", "C"], **every, **reverse})

    def test_a_blank_country_still_means_this_country(self):
        self.assertEqual(condition("Is At Peace"), {"kind": "in_any_war", "negate": True})
        self.assertEqual(condition("Is In Faction", "B"), {"kind": "in_faction", "country": "B"})
        self.assertEqual(condition("Is AI Controlled", "B"), {"kind": "player_controlled", "country": "B", "negate": True})

    def test_number_comparisons_and_ranges(self):
        for label, kind, field in (("Turn Number", "turn", "turn"), ("Volunteer Divisions Sent", "volunteers_sent", "amount")):
            for operator, value, expected in ((">=", " 5 ", {"operator": ">=", field: 5}),
                                              ("BETWEEN (INC)", "5,9", {"operator": "BETWEEN", field: 5, "maximum": 9}),
                                              ("BETWEEN (EXC)", "5,9", {"operator": "BETWEEN", field: 6, "maximum": 8}),
                                              (">", "-1", {"operator": ">=", field: 0})):
                with self.subTest(label=label, operator=operator):
                    self.assertEqual(condition(label, value, operator), {"kind": kind, **expected})

    def test_a_random_number_becomes_the_same_chance(self):
        for operator, value, percent in (("<", "0.3", 30), (">=", "0.3", 70), ("BETWEEN (INC)", "0.2, 0.5", 30), ("<", "2", 100),
                                         ("==", "0.5", 0), ("<=", "0.125", 12.5)):
            with self.subTest(operator=operator, value=value):
                self.assertEqual(condition("Random (0.00 - 1.00)", value, operator), {"kind": "random_chance", "percent": percent})

    def test_other_conditions(self):
        for old, expected in (
                (("Occupying Tile", "4, 7, 4"), {"kind": "owns_province", "provinces": [4, 7]}),
                (("Occupying Tile", "4", "!="), {"kind": "owns_province", "provinces": [4], "negate": True}),
                (("Occupying All Cores Of", "B", "!="), {"kind": "owns_all_cores_of", "countries": ["B"], "negate": True}),
                (("Received Action", "B", "TRADE"), {"kind": "received_action", "country": "B", "proposal": "TRADE"}),
                (("True",), {"kind": "always"}), (("False",), {"kind": "always", "negate": True})):
            with self.subTest(old=old):
                self.assertEqual(condition(*old), expected)
        self.assertEqual(condition("Variable", "3", ">", variable="n"),
                         {"kind": "scenario_variable", "variable": "n", "operator": ">", "value": "3"})

    def test_a_condition_that_could_never_pass_stays_incomplete(self):
        for label, value, operator in (("Turn Number", "", "=="), ("Turn Number", "soon", "=="), ("Turn Number", "5", "!="),
                                       ("Turn Number", "5", "BETWEEN (INC)"), ("At War With", "", "=="), ("Occupying Tile", "x", "!="),
                                       ("Variable", "1,5", "BETWEEN (INC)"), ("Random (0.00 - 1.00)", "x", "<")):
            with self.subTest(label=label, value=value, operator=operator):
                self.assertFalse(complete(scripted_events.CONDITIONS, condition(label, value, operator, variable="n")))

    def test_shared_rules_move_their_options_into_the_entry(self):
        conditions, rewards = convert_event(
            [{"chain": "OR", "type": "Date", "rule_parameters": {"operator": ">=", "date": "1939-09-01"}},
             {"type": "countries_at_war", "rule_parameters": {"country": "B", "enemy": "C"}},
             {"type": "country_owns_province", "rule_parameters": {"country": "B", "provinces": [1]}},
             {"type": "date", "rule_parameters": None}],
            [{"type": "Grant Core", "rule_parameters": {"provinces": [1]}}, {"type": "leave_faction", "rule_parameters": {}}])
        self.assertEqual(conditions, [
            {"chain": "OR", "kind": "date", "operator": ">=", "date": "1939-09-01"},
            {"chain": "AND", "kind": "at_war", "country": "B", "countries": ["C"]},
            {"chain": "AND", "kind": "owns_province", "country": "B", "provinces": [1]},
            {"chain": "AND", "kind": "date"}])
        self.assertEqual(rewards, [{"kind": "grant_core", "provinces": [1]}, {"kind": "leave_faction"}])


class ActionConversionTests(unittest.TestCase):
    def test_each_target_gets_its_own_action(self):
        war = {"kind": "draft_diplomacy", "request": "WAR_DECLARATION", "message": "War!", "ai_message": True}
        self.assertEqual(actions("Declare War", "B, None,C", "War!", ai_generate=True), [{**war, "country": "B"}, {**war, "country": "C"}])

    def test_answers_name_their_proposal(self):
        for label, expected in (("Accept Proposal", {"accept": True}), ("Reject Proposal", {"accept": False}),
                                ("Reject Military Access", {"accept": False, "proposal": "REQ_MILITARY_ACCESS"}),
                                ("Accept Volunteer Divisions", {"accept": True, "proposal": "SEND_VOLUNTEERS"})):
            with self.subTest(label=label):
                self.assertEqual(actions(label, "B"), [{"kind": "answer_proposal", "country": "B", "message": "", **expected}])

    def test_land_unit_and_volunteer_actions(self):
        for old, expected in (
                (("Give Territory", "B", "1, 2,x,1", True), {"kind": "give_province", "provinces": [1, 2], "must_control": True}),
                (("Send Trade Deal", "B", "1", False), {"kind": "offer_land", "provinces": [1]}),
                (("Request Land", "B", "1", True), {"kind": "request_land", "provinces": [1], "become_puppet": True})):
            label, target, message, switch = old
            with self.subTest(label=label):
                self.assertEqual(actions(label, target, message, ai_generate=switch), [{**expected, "country": "B"}])
        spawned, = actions("Spawn Unit", "B", "1")
        self.assertIn(spawned.pop("unit_type"), queries.get_unit_library())
        self.assertEqual(spawned, {"kind": "add_units", "provinces": [1], "country": "B", "quantity": 1, "must_control": False})
        for message, quantity in (("3", 3), ("", 1), ("many", 1), ("0", 1)):
            self.assertEqual(actions("Offer Volunteer Divisions", "B", message, send_up_to=True),
                             [{"kind": "offer_volunteers", "country": "B", "quantity": quantity, "up_to_capacity": True}])

    def test_actions_of_this_country(self):
        self.assertEqual(actions("Set Variable", "n", "2", unit_type="Add"),
                         [{"kind": "modify_variable", "variable": "n", "operation": "Add", "value": "2"}])
        self.assertEqual(actions("Edit Leader Name", message="Someone"), [{"kind": "edit_name", "name_type": "leader_name", "value": "Someone"}])
        self.assertEqual(actions("Edit Color", message="1, 2,3"), [{"kind": "edit_color", "color": [1, 2, 3]}])
        self.assertEqual(actions("Revoke Claims", message="5"), [{"kind": "revoke_claims", "provinces": [5]}])

    def test_an_unfinished_action_stays_for_the_map_maker_and_does_nothing(self):
        for label in ("Declare War", "Revoke All Claims", "Spawn Unit", "Edit Color", "Queue Claims", "Send Custom Message"):
            with self.subTest(label=label):
                entry, = actions(label)
                self.assertFalse(complete(scripted_events.ACTIONS, entry))

    def test_every_older_label_has_a_current_rule(self):
        labels = [*conversions._COUNTRY_LIST_CONDITIONS, *conversions._ONE_COUNTRY_CONDITIONS, "Turn Number", "Variable", "Received Action",
                  "Random (0.00 - 1.00)", "Occupying Tile", "True", "False", "Volunteer Divisions Sent", "Volunteer Capacity Remaining"]
        for label in labels:
            with self.subTest(condition=label):
                self.assertIn(condition(label, "1")["kind"], scripted_events.CONDITIONS)
        labels = [*conversions._REQUEST_ACTIONS, *conversions._NAME_ACTIONS, "Send Custom Message", "Queue Claims", "Revoke Claims",
                  "Revoke All Claims", "Give Territory", "Send Trade Deal", "Request Land", "Spawn Unit", "Set Variable",
                  "Offer Volunteer Divisions", "Edit Color", "Edit Flag", "Edit Portrait",
                  *(f"{answer} {proposal}" for answer in ("Accept", "Reject") for proposal in conversions._ANSWERED_PROPOSALS)]
        for label in labels:
            with self.subTest(action=label):
                self.assertIn(actions(label, "B", "1")[0]["kind"], scripted_events.ACTIONS)


class FocusTreeConversionTests(unittest.TestCase):
    def test_older_rules_of_shared_and_custom_trees(self):
        node = {"name": "Focus", "turns": 1,
                "conditions": [{"kind": "at_peace", "country": "B"}, {"kind": "has_truce", "country": "B"}, {"kind": "in_faction"}],
                "start_effects": [{"kind": "set_variable", "variable": "n", "value": "1"}],
                "effects": [{"kind": "add_units", "provinces": [1], "country": "B", "unit_type": "Biplane", "quantity": 2}]}
        record, default = convert({"focus_tree": {"a": node}}, default_tree={"a": node})
        self.assertEqual(record["focus_tree"], default)
        self.assertEqual(default["a"]["conditions"], [
            {"kind": "at_war", "countries": ["B"], "negate": True}, {"kind": "has_truce", "countries": ["B"]}, {"kind": "in_faction"}])
        self.assertEqual(default["a"]["start_effects"], [{"kind": "modify_variable", "variable": "n", "operation": "Set", "value": "1"}])
        units, = default["a"]["effects"]
        self.assertEqual((units["unit_type"], units["must_control"]), (conversions.LEGACY_UNIT_NAMES["Biplane"], False))
        focus_trees.validate_tree(default)

    def test_malformed_trees_reach_their_own_validation(self):
        for tree in ([], {"a": None}, {"a": {"conditions": None}}, {"a": {"conditions": [None, {"kind": 3}]}}):
            with self.subTest(tree=tree):
                self.assertEqual(convert({"focus_tree": tree})[0]["focus_tree"], tree)


if __name__ == "__main__":
    unittest.main()

"""Check country release choices, spectator permissions, and delayed resolution."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pygame

import data.constants as c
from data import queries
from data.map import load_map
from data.migrations import conversions
from data.queries import images
from ui.dialogs import pickers
from map_logic.actions import unit_actions
from map_logic.actions.player_actions import PlayerActionError, PlayerActions, collect_map_commands
from map_logic.diplomacy import (
    diplomacy_messages,
    diplomacy_processor,
    diplomacy_upkeep,
    proposal_sending,
    puppet_actions,
    treaty_effects,
    war_actions,
)
from map_logic.territory import ownership
from screens.game import puppets_screen
from tests import app_harness
from tests.stub_map_screen import StubTimeManager, apply_drafts, state_owner, map_double, sample_map_screen
from ui.navigation import modal_stack
from data.session_state import LOCAL_PLAY, MAP_EDITOR, REALTIME, TOURNAMENT


def release_now(map_data, nation_data, master, core_country, context,
                keep_cores=False, release_type=c.PUPPET_TYPE_INTEGRATED, *, destination=None):
    """Plan and apply a release at once, as the turn's release queue does."""
    plan = puppet_actions.plan_puppet_release(map_data, nation_data, master, core_country, release_type, keep_cores,
                                              destination=destination)
    if plan.action:
        return puppet_actions.apply_puppet_release(map_data, nation_data, master, core_country, context,
                                                   release_type, plan)
    return None


def release_map(player="Master"):
    def country(name, **fields):
        data = dict(name=name, adjective="", color=[30, 50, 70], is_playable=True,
                    puppets=[], master="", puppet_type="", faction="", is_faction_leader=False, at_war_with=[],
                    pending_diplomacy={}, research={})
        data.update(fields)
        return data

    countries = {"Master": country("Master Display", adjective="Masterish", faction="Pact",
                                   at_war_with=["Enemy"], research={"fixture_tech": 2}),
                 "Core": country("Core Display", adjective="Coreish", color=[90, 110, 130]),
                 "Second": country("Second Display"),
                 "Other": country("Other Display"), "Enemy": country("Enemy Display")}
    provinces = {}
    for pid, owner, cores in ((1, "Master", ["Core"]),
                              (2, "Master", ["Master", "Core", "Second"]),
                              (3, "Master", ["Second"]),
                              (4, "Other", ["Core"]), (5, "Master", ["Master"])):
        provinces[str(pid)] = dict(id=pid, json_key=str(pid), owner=owner, cores=cores,
                                   terrain="plains", neighbors=[], units=[], building_queue=[],
                                   unit_queue=[], map_color=[pid, 0, 0], buildings=[], resources={})
    return map_double(nation_data=countries, map_data=provinces,
                           id_to_province={p["id"]: p for p in provinces.values()},
                           player_country=player, mode=LOCAL_PLAY, tactical_mode=False,
                           viewing_ai_moves=False, ai_is_thinking=True, centers_need_update=False,
                           country_colors={}, map_mode="POLITICAL", show_feedback=mock.Mock(),
                           camera=mock.Mock())


class PuppetDivisionCommandTests(unittest.TestCase):
    def setUp(self):
        self.map = release_map()
        self.map.world.time_manager = StubTimeManager()
        self.map.world.nation_data["Master"]["puppets"] = ["Core"]
        self.subject = self.map.world.nation_data["Core"]
        self.subject.update(master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED)
        self.province = self.map.world.id_to_province[1]
        self.unit = {"owner": "Core", "unit_id": "division", "health": 10}
        self.province["units"] = [self.unit]

    def draft(self, action):
        return diplomacy_processor.toggle_diplomacy_action(
            self.map, "Master", "Core", action, "Division command", parameters={"unit_ids": ["division"]})

    def send(self):
        draft = diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core")
        with mock.patch.object(proposal_sending, "_announce") as announce:
            self.assertTrue(proposal_sending.send_diplomatic_request(self.map, "Master", "Core", draft, {}))
            announce.assert_called_once()
        self.map.world.nation_data["Master"]["pending_diplomacy"].pop("Core")

    def test_aircraft_aboard_a_carrier_follow_its_command(self):
        plane = {"owner": "Core", "unit_id": "plane", "health": 10}
        self.unit["carrier_aircraft"] = [plane]
        self.draft(puppet_actions.TAKE_DIVISION_COMMAND)
        self.send()
        self.assertTrue(unit_actions.unit_permission(self.map, "Master", plane))
        self.draft(puppet_actions.RETURN_DIVISION_COMMAND)
        self.send()
        self.assertFalse(unit_actions.unit_permission(self.map, "Master", plane))

    def test_draft_undo_send_and_return_preserve_unit_ownership(self):
        self.assertFalse(unit_actions.unit_permission(self.map, "Master", self.unit))
        self.draft(puppet_actions.TAKE_DIVISION_COMMAND)
        self.assertNotIn("puppet_commander", self.unit)
        self.draft(puppet_actions.TAKE_DIVISION_COMMAND)
        self.assertFalse(diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core"))
        self.draft(puppet_actions.TAKE_DIVISION_COMMAND)
        self.send()
        self.assertEqual(self.unit["owner"], "Core")
        self.assertTrue(unit_actions.unit_permission(self.map, "Master", self.unit))
        self.assertFalse(unit_actions.unit_permission(self.map, "Core", self.unit, authority="ai"))
        unit_actions.apply_action(self.map, "Master", self.province, self.unit, {"type": "MOVE", "path": []})
        unit_actions.apply_action(self.map, "Master", self.province, self.unit, {"type": "DISBAND"})
        self.assertEqual(self.unit["order"]["type"], "DISBAND")
        unit_actions.cancel_action(self.map, "Master", self.province, self.unit)
        self.draft(puppet_actions.RETURN_DIVISION_COMMAND)
        self.assertTrue(unit_actions.unit_permission(self.map, "Master", self.unit))
        self.send()
        self.assertTrue(unit_actions.unit_permission(self.map, "Core", self.unit, authority="ai"))

    def test_a_declaration_applies_after_the_master_loses_sight_of_the_division(self):
        self.draft(puppet_actions.TAKE_DIVISION_COMMAND)
        with mock.patch.object(puppet_actions.queries, "is_unit_visible_on_map", return_value=False):
            self.send()
            self.assertTrue(unit_actions.unit_permission(self.map, "Master", self.unit))
            with self.assertRaises(ValueError):
                puppet_actions.puppet_order_targets(self.map, "Master", "Core", puppet_actions.RETURN_DIVISION_COMMAND,
                                                    {"unit_ids": ["division"]})

    def test_network_drafts_check_subject_and_division_authority(self):
        commands = [{"type": "country_diplomacy", "pending": {"Core": {
            "action": puppet_actions.TAKE_DIVISION_COMMAND, "parameters": {"unit_ids": ["division"]}}}}]
        service = PlayerActions(self.map)
        apply_drafts(service, {"Master": commands})
        self.assertNotIn("puppet_commander", self.unit)
        self.send()
        move = {"type": "unit_order", "province_id": self.province["id"], "unit_id": "division", "order": None}
        service.validate_draft("Master", [move])
        for country in ("Core", "Other"):
            with self.subTest(country=country), self.assertRaises(PlayerActionError):
                service.validate_draft(country, [move])
        self.subject["puppet_type"] = c.PUPPET_TYPE_AUTONOMOUS
        with self.assertRaises(PlayerActionError):
            service.validate_draft("Master", [move])
        with self.assertRaises(PlayerActionError):
            service.validate_draft("Master", commands)
        self.subject["puppet_type"] = c.PUPPET_TYPE_INTEGRATED
        commands[0]["pending"]["Core"]["parameters"]["unit_ids"] = ["missing"]
        with self.assertRaises(PlayerActionError):
            service.validate_draft("Master", commands)


class PuppetTerritoryTests(unittest.TestCase):
    def setUp(self):
        self.map = release_map()
        self.map.world.time_manager = StubTimeManager()
        self.map.world.nation_data["Master"]["puppets"] = ["Core"]
        self.subject = self.map.world.nation_data["Core"]
        self.subject.update(master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED)
        # Province 1 is one of Core's cores, which capture rules would hand back to it.
        self.taken, self.kept = self.map.world.id_to_province[1], self.map.world.id_to_province[3]
        for province in (self.taken, self.kept):
            province["owner"] = "Core"

    def draft(self, province_ids=(1,)):
        return diplomacy_processor.toggle_diplomacy_action(
            self.map, "Master", "Core", puppet_actions.TAKE_PUPPET_TERRITORY, "Territory",
            parameters={"province_ids": list(province_ids)})

    def send(self):
        draft = diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core")
        with mock.patch.object(proposal_sending, "_announce") as announce:
            self.assertTrue(proposal_sending.send_diplomatic_request(self.map, "Master", "Core", draft, {}))
        self.map.world.nation_data["Master"]["pending_diplomacy"].pop("Core")
        return announce

    def test_draft_undo_and_send_move_only_the_chosen_land(self):
        self.draft()
        self.assertEqual(self.taken["owner"], "Core")
        self.draft()
        self.assertFalse(diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core"))
        self.draft()
        self.send().assert_called_once()
        self.assertEqual((self.taken["owner"], self.kept["owner"]), ("Master", "Core"))
        self.assertEqual(self.subject["master"], "Master")

    def test_autonomous_subjects_and_land_they_do_not_own_are_refused(self):
        self.assertIn("no longer available", self.draft((2,)))
        self.subject["puppet_type"] = c.PUPPET_TYPE_AUTONOMOUS
        self.assertIn("Integrated", self.draft())
        self.assertFalse(diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core"))

    def test_land_that_changed_hands_before_sending_is_not_taken(self):
        self.draft((1, 3))
        self.kept["owner"] = "Other"
        self.send().assert_not_called()
        self.assertEqual((self.taken["owner"], self.kept["owner"]), ("Core", "Other"))

    def test_network_drafts_check_subject_and_province_authority(self):
        commands = [{"type": "country_diplomacy", "pending": {"Core": {
            "action": puppet_actions.TAKE_PUPPET_TERRITORY, "parameters": {"province_ids": [1]}}}}]
        service = PlayerActions(self.map)
        service.validate_draft("Master", commands)
        for province_ids in ([2], ["1"], [], [1, 1]):
            commands[0]["pending"]["Core"]["parameters"]["province_ids"] = province_ids
            with self.subTest(province_ids=province_ids), self.assertRaises(PlayerActionError):
                service.validate_draft("Master", commands)
        commands[0]["pending"]["Core"]["parameters"]["province_ids"] = [1]
        self.subject["puppet_type"] = c.PUPPET_TYPE_AUTONOMOUS
        with self.assertRaises(PlayerActionError):
            service.validate_draft("Master", commands)


class PuppetReleaseRuleTests(unittest.TestCase):
    def setUp(self):
        self.map = release_map()

    def canonical(self, entries, old=()):
        return puppet_actions.canonical_puppet_release_queue(
            self.map.world.map_data, self.map.world.nation_data, "Master", entries, old)

    def release(self, release_type=c.PUPPET_TYPE_INTEGRATED, keep_cores=False):
        return release_now(
            self.map.world.map_data, self.map.world.nation_data, "Master", "Core", self.map, keep_cores, release_type)

    def test_each_choice_uses_the_expected_master_faction_and_wars(self):
        for release_type in c.PUPPET_RELEASE_TYPES:
            with self.subTest(release_type=release_type):
                self.map = release_map()
                created = self.release(release_type)
                data = self.map.world.nation_data[created]
                independent = release_type == c.PUPPET_RELEASE_INDEPENDENT
                self.assertEqual(data["master"], "" if independent else "Master")
                self.assertEqual(data["puppet_type"], "" if independent else release_type)
                self.assertEqual(queries.get_country_faction(created, self.map.world.nation_data), "" if independent else "Pact")
                self.assertEqual(data["at_war_with"], [] if independent else ["Enemy"])
                self.assertEqual(created in self.map.world.nation_data["Master"]["puppets"], not independent)
                self.assertEqual(created, "Core")
                self.assertFalse(data.get("is_created_integrated_puppet"))
                self.assertEqual(data["research"], self.map.world.nation_data["Master"]["research"])
                self.assertIsNot(data["research"], self.map.world.nation_data["Master"]["research"])
                self.assertEqual(self.map.world.map_data["1"]["owner"], created)
                self.assertEqual(self.map.world.map_data["2"]["owner"], created)
                self.assertEqual(self.map.world.map_data["4"]["owner"], "Other")

    def test_new_puppet_inherits_the_remaining_truce_before_a_call_to_arms(self):
        countries = self.map.world.nation_data
        self.map.world.map_data["4"]["owner"] = "Core"
        remaining = 2
        countries["Master"]["truces"] = {"Other": remaining}
        countries["Other"]["truces"] = {"Master": remaining}
        queries.set_country_faction(countries, "Other", "Alliance")
        queries.set_country_faction(countries, "Enemy", "Alliance")
        war_actions.link_war(countries, "Master", "Enemy")
        war_actions.link_war(countries, "Enemy", "Second")
        order = {"core_nation": "Core", "release_type": c.PUPPET_TYPE_INTEGRATED,
                 "destination": {"action": puppet_actions.RELEASE_CREATE, "country": None}}
        countries["Master"]["release_puppet_queue"] = self.canonical([order])
        diplomacy_upkeep.process_claim_queues(self.map)
        subject = self.map.world.map_data["1"]["owner"]
        self.assertEqual(countries[subject]["master"], "Master")
        self.assertTrue(queries.are_at_war(subject, "Enemy", countries))

        outcome = treaty_effects.apply_treaty_effect(self.map, "CALL_TO_ARMS", "Enemy", "Other")

        self.assertEqual(outcome.status, "applied")
        self.assertTrue(queries.are_at_war("Other", "Second", countries))
        self.assertFalse(queries.are_at_war("Other", subject, countries))
        self.assertFalse(queries.are_at_war(subject, "Other", countries))
        self.assertEqual(countries[subject]["truces"]["Other"], remaining)
        self.assertEqual(countries["Other"]["truces"][subject], remaining)

        for _ in range(remaining):
            diplomacy_upkeep.decay_modifiers_and_truces(self.map)
        outcome = treaty_effects.apply_treaty_effect(self.map, "CALL_TO_ARMS", "Enemy", "Other")

        self.assertEqual(outcome.status, "applied")
        self.assertTrue(queries.are_at_war("Other", subject, countries))
        self.assertTrue(queries.are_at_war(subject, "Other", countries))

    def test_keep_cores_uses_the_same_territory_rule_for_all_choices(self):
        for release_type in c.PUPPET_RELEASE_TYPES:
            self.map = release_map()
            expected = queries.get_puppet_release_provinces("Master", "Core", self.map.world.map_data, True)
            created = self.release(release_type, keep_cores=True)
            self.assertEqual({p["id"] for p in self.map.world.map_data.values() if p["owner"] == created},
                             {p["id"] for p in expected})
            self.assertEqual(self.map.world.map_data["2"]["owner"], "Master")

    def test_only_integrated_releases_inherit_master_appearance(self):
        for release_type in c.PUPPET_RELEASE_TYPES:
            with self.subTest(release_type=release_type):
                self.map = release_map()
                source = copy.deepcopy(self.map.world.nation_data["Core"])
                master = self.map.world.nation_data["Master"]
                created = self.release(release_type)
                data = self.map.world.nation_data[created]
                integrated = release_type == c.PUPPET_TYPE_INTEGRATED
                expected_color = master["color"] if integrated else source["color"]
                self.assertEqual(data["name"], source["name"])
                self.assertEqual(data["color"], expected_color)
                self.assertEqual(self.map.country_colors[created], tuple(expected_color))
                self.assertEqual(data["adjective"], source["adjective"])
                saved_map = sample_map_screen()
                saved_map.world.nation_data = self.map.world.nation_data
                saved_map.world.map_data = self.map.world.map_data
                saved = json.loads(json.dumps(queries.build_save_dict(saved_map)))
                queries.merge_country_templates(saved["nation_data"])
                for field in ("name", "color", "adjective"):
                    self.assertEqual(saved["nation_data"][created][field], data[field])

    def test_nonintegrated_releases_use_library_appearance_for_absent_countries(self):
        source = dict(name="Library Display", adjective="Libraryish", color=[140, 160, 180])
        for release_type in (c.PUPPET_TYPE_AUTONOMOUS, c.PUPPET_RELEASE_INDEPENDENT):
            with self.subTest(release_type=release_type):
                self.map = release_map()
                del self.map.world.nation_data["Core"]
                with mock.patch("data.io.country_io.get_country_stats", return_value=source):
                    created = self.release(release_type)
                for field in ("name", "color", "adjective"):
                    self.assertEqual(self.map.world.nation_data[created][field], source[field])
                self.assertEqual(self.map.country_colors[created], tuple(source["color"]))

    def test_no_land_or_invalid_type_creates_no_country(self):
        original = copy.deepcopy(self.map.world.nation_data)
        self.map.world.map_data["1"]["owner"] = "Other"
        self.map.world.map_data["2"]["owner"] = "Other"
        self.assertIsNone(self.release())
        self.assertEqual(self.map.world.nation_data, original)
        self.map = release_map()
        self.assertIsNone(self.release("Unknown"))

    def test_legacy_queue_defaults_to_integrated_and_keeps_its_countdown(self):
        from data import migrations
        saved = {"nation_data": {"Master": {"release_puppet_queue": [
            {"core_nation": "Core", "keep_cores": False, "turns_left": 2}]}}}
        migrations.upgrade_save(saved, {})
        old = saved["nation_data"]["Master"]["release_puppet_queue"]
        canonical = self.canonical(old, old)
        self.assertEqual(canonical[0]["release_type"], c.PUPPET_TYPE_INTEGRATED)
        self.assertEqual(canonical[0]["turns_left"], 2)
        self.map.world.nation_data["Master"]["release_puppet_queue"] = old
        diplomacy_upkeep.process_claim_queues(self.map)
        self.assertEqual(self.map.world.map_data["1"]["owner"], "Master")
        diplomacy_upkeep.process_claim_queues(self.map)
        created = self.map.world.map_data["1"]["owner"]
        self.assertEqual(self.map.world.nation_data[created]["puppet_type"], c.PUPPET_TYPE_INTEGRATED)

    def test_only_created_integrated_puppets_take_the_starting_siphon_rates(self):
        starting = {resource: c.MAX_PUPPET_SIPHON / 2 for resource in c.ECON_RESOURCE_KEYS}
        earlier = {resource: c.MAX_PUPPET_SIPHON for resource in c.ECON_RESOURCE_KEYS}
        for release_type in c.PUPPET_RELEASE_TYPES:
            with self.subTest(release_type=release_type):
                self.setUp()
                countries = self.map.world.nation_data
                countries["Master"]["new_puppet_siphon_rates"] = dict(starting)
                countries["Core"]["siphon_rates"] = dict(earlier)
                created = self.release(release_type)
                integrated = release_type == c.PUPPET_TYPE_INTEGRATED
                self.assertEqual(countries[created]["siphon_rates"], starting if integrated else earlier)
                self.assertIsNot(countries[created]["siphon_rates"], countries["Master"]["new_puppet_siphon_rates"])

    def test_added_land_keeps_the_puppets_siphon_rates(self):
        countries = self.map.world.nation_data
        created = self.release()
        countries["Master"]["new_puppet_siphon_rates"] = dict.fromkeys(c.ECON_RESOURCE_KEYS, c.MAX_PUPPET_SIPHON)
        before = dict(countries[created]["siphon_rates"])
        self.map.world.map_data["4"]["owner"] = "Master"
        self.assertEqual(self.release(), created)
        self.assertEqual(self.map.world.map_data["4"]["owner"], created)
        self.assertEqual(countries[created]["siphon_rates"], before)

    def test_resolution_preserves_each_queued_choice(self):
        for release_type in c.PUPPET_RELEASE_TYPES:
            self.map = release_map()
            appearance_source = ("Master" if release_type == c.PUPPET_TYPE_INTEGRATED else "Core")
            expected_color = self.map.world.nation_data[appearance_source]["color"][:]
            self.map.world.nation_data["Master"]["release_puppet_queue"] = self.canonical(
                [{"core_nation": "Core", "release_type": release_type}])
            diplomacy_upkeep.process_claim_queues(self.map)
            created = self.map.world.map_data["1"]["owner"]
            self.assertEqual(self.map.world.nation_data[created]["puppet_type"],
                             "" if release_type == c.PUPPET_RELEASE_INDEPENDENT else release_type)
            self.assertEqual(self.map.world.nation_data[created]["color"], expected_color)
            self.assertEqual(self.map.world.nation_data["Master"]["release_puppet_queue"], [])

    def test_releases_consume_overlapping_core_land_in_queue_order(self):
        entries = self.canonical([{"core_nation": "Core", "release_type": c.PUPPET_RELEASE_INDEPENDENT},
                                  {"core_nation": "Second", "release_type": c.PUPPET_TYPE_AUTONOMOUS}])
        self.map.world.nation_data["Master"]["release_puppet_queue"] = entries
        diplomacy_upkeep.process_claim_queues(self.map)
        first, second = self.map.world.map_data["1"]["owner"], self.map.world.map_data["3"]["owner"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.map.world.map_data["2"]["owner"], first)

    def test_failed_release_sends_one_notice_to_the_ordering_country(self):
        self.map.session.player_country = "Other"
        self.map.world.time_manager = StubTimeManager()
        countries = self.map.world.nation_data
        countries["Master"]["release_puppet_queue"] = self.canonical([{"core_nation": "Core"}])
        self.map.world.map_data["1"]["owner"] = "Other"
        self.map.world.map_data["2"]["owner"] = "Other"

        diplomacy_upkeep.process_claim_queues(self.map)
        diplomacy_upkeep.process_claim_queues(self.map)

        self.assertEqual(countries["Master"]["release_puppet_queue"], [])
        notice, = countries["Master"]["inbox"]
        self.assertTrue(diplomacy_messages.is_system_notice(notice))
        self.assertEqual(notice["sender"], diplomacy_messages.GAME_NOTICE_CONTACT)
        self.assertFalse(notice["read"])
        self.assertIn("Core Display", notice["content"])
        self.assertIn("No eligible provinces", notice["content"])
        self.assertFalse(any(countries[country].get("inbox") for country in ("Core", "Other")))

    def test_same_turn_capture_sends_one_release_notice_after_captures(self):
        for second_owner in ("Other", "Enemy"):
            with self.subTest(second_owner=second_owner):
                self.map = release_map("Other")
                self.map.world.time_manager = StubTimeManager()
                countries = self.map.world.nation_data
                queries.set_country_faction(countries, 'Master', '')
                countries["Master"]["release_puppet_queue"] = self.canonical([{"core_nation": "Core"}])
                diplomacy_upkeep.process_claim_queues(self.map)
                first = self.map.world.map_data["1"]
                created = first["owner"]
                ownership.conquer_province(self.map, first, "Other")
                ownership.conquer_province(self.map, self.map.world.map_data["2"], second_owner)
                self.assertEqual(created, "Core")
                self.assertIn("Core", self.map.world.map_data["1"]["cores"])
                self.assertFalse(countries["Master"].get("inbox"))

                diplomacy_upkeep.report_release_territory_losses(self.map)
                diplomacy_upkeep.report_release_territory_losses(self.map)

                notice, = countries["Master"]["inbox"]
                self.assertEqual(notice["action"], diplomacy_messages.RELEASE_LOST_TERRITORY_ACTION)
                self.assertEqual(notice["sender"], diplomacy_messages.GAME_NOTICE_CONTACT)
                self.assertIn(countries[created]["name"], notice["content"])
                self.assertNotIn(countries["Other"]["name"], notice["content"])
                self.assertNotIn(countries["Enemy"]["name"], notice["content"])
                self.assertFalse(notice["read"])
                self.assertFalse(any(countries[country].get("inbox") for country in ("Core", "Other", "Enemy")))

    def test_a_release_that_keeps_land_does_not_send_a_notice_on_a_later_turn(self):
        self.map.world.time_manager = StubTimeManager()
        countries = self.map.world.nation_data
        countries["Master"]["release_puppet_queue"] = self.canonical([{"core_nation": "Core"}])
        diplomacy_upkeep.process_claim_queues(self.map)
        first, second = (self.map.world.map_data[pid] for pid in ("1", "2"))
        self.assertEqual(first["owner"], second["owner"])
        ownership.conquer_province(self.map, first, "Other")
        diplomacy_upkeep.report_release_territory_losses(self.map)
        self.assertFalse(countries["Master"].get("inbox"))

        ownership.conquer_province(self.map, second, "Other")
        self.map.world.time_manager.total_turns += 1
        diplomacy_upkeep.report_release_territory_losses(self.map)
        self.assertFalse(countries["Master"].get("inbox"))

    def test_old_release_notices_keep_their_contents_on_save_and_history_load(self):
        provisional = {"action": "PRIVATE_GAME_NOTICE", "sender": "GLOBAL_EVENTS", "system_notice": True,
                       "related_action": "RELEASE_PUPPET", "message_id": "failure", "read": True,
                       "date": "Today", "content": "Unidentified country was not created."}
        attributed = dict(provisional, message_id="loss", sender="Core", read=False,
                          action=diplomacy_messages.RELEASE_LOST_TERRITORY_ACTION, related_action="another field")
        for convert in (conversions.convert_save, conversions.convert_history_turn):
            with self.subTest(convert=convert.__name__):
                payload = {"nation_data": {"Master": {"inbox": [provisional.copy(), attributed.copy()]}}}
                convert(payload, {})
                convert(payload, {})
                first, second = payload["nation_data"]["Master"]["inbox"]
                self.assertEqual(first["action"], diplomacy_messages.RELEASE_FAILED_ACTION)
                self.assertEqual(second["action"], attributed["action"])
                for old, notice in ((provisional, first), (attributed, second)):
                    self.assertEqual(notice["sender"], diplomacy_messages.GAME_NOTICE_CONTACT)
                    for key in ("message_id", "date", "read", "content"):
                        self.assertEqual(notice[key], old[key])

    def test_separate_subject_has_its_own_appearance_and_clean_records(self):
        self.map.world.time_manager = StubTimeManager()
        countries = self.map.world.nation_data
        provinces = self.map.world.map_data
        provinces["4"]["owner"] = "Core"
        original = countries["Core"]
        original.update(pending_diplomacy={"Other": {"action": "TRADE"}},
                        diplo_responses={"Other": {"verdict": "accept"}},
                        release_puppet_queue=[{"core_nation": "Other", "turns_left": 3}],
                        draft_lists={"Other": ["Private draft"]}, materials=61)
        diplomacy_messages.send_message(self.map, "Other", "Core", "Private letter")
        diplomacy_messages.send_game_notice(self.map, "Core", "The release failed.",
                                               action=diplomacy_messages.RELEASE_FAILED_ACTION)
        with self.assertRaises(ValueError):
            self.canonical([{"core_nation": "Core"}])
        order = {"core_nation": "Core", "destination": {"action": puppet_actions.RELEASE_CREATE, "country": None}}
        countries["Master"]["release_puppet_queue"] = self.canonical([order])
        diplomacy_upkeep.process_claim_queues(self.map)

        subject = provinces["1"]["owner"]
        self.assertNotEqual(subject, "Core")
        data = countries[subject]
        self.assertNotEqual(subject, data["name"])
        self.assertEqual(data["release_source"], "Core")
        self.assertEqual(data["adjective"], original["adjective"])
        self.assertEqual(data["color"], countries["Master"]["color"])
        self.assertTrue(data["is_created_integrated_puppet"])
        for key in ("inbox", "diplo_responses", "draft_lists", "pending_diplomacy", "release_puppet_queue"):
            self.assertFalse(data[key])
        self.assertEqual(len(original["inbox"]), 2)
        self.assertIn("Other", original["diplo_responses"])
        self.assertEqual(provinces["4"]["owner"], "Core")

        # Later acquisitions add land to the subject and fold its copied core into the source row.
        provinces["4"]["owner"] = "Master"
        self.assertEqual(queries.puppet_release_candidates("Master", provinces, countries), {"Core", "Second"})
        additional = self.canonical([{"core_nation": "Core"}])
        self.assertEqual(additional[0]["destination"], {"action": puppet_actions.RELEASE_ADD_LAND, "country": subject})
        countries["Master"]["release_puppet_queue"] = additional
        diplomacy_upkeep.process_claim_queues(self.map)
        self.assertEqual(provinces["4"]["owner"], subject)
        self.assertEqual(countries["Master"]["puppets"], [subject])
        self.assertIn(4, data["spawned_territories"])

    def test_restored_integrated_country_keeps_its_cores_and_mail_when_annexed(self):
        world = self.map.world
        queries.set_country_faction(world.nation_data, 'Master', '')
        original = world.nation_data["Core"]
        original["inbox"] = [{"sender": "Other", "content": "Old letter"}]
        self.assertEqual(self.release(), "Core")
        self.assertIs(world.nation_data["Core"], original)
        puppet_actions.finalize_annexation(world.map_data, world.nation_data, "Master", "Core", self.map)
        self.assertIn("Core", world.map_data["1"]["cores"])
        self.assertEqual(self.release(c.PUPPET_RELEASE_INDEPENDENT), "Core")
        self.assertEqual(original["inbox"][0]["content"], "Old letter")

    def test_matching_subject_type_allows_a_second_subject_and_an_explicit_recipient(self):
        for release_type in (c.PUPPET_TYPE_INTEGRATED, c.PUPPET_TYPE_AUTONOMOUS):
            with self.subTest(release_type=release_type):
                self.map = release_map()
                world = self.map.world
                first = self.release(release_type, keep_cores=True)
                destination = {"action": puppet_actions.RELEASE_CREATE, "country": None}
                second = release_now(world.map_data, world.nation_data, "Master", "Core",
                                     self.map, release_type=release_type, destination=destination)
                self.assertEqual(first, "Core")
                self.assertEqual(world.nation_data["Master"]["puppets"], [first, second])
                self.assertEqual(world.nation_data[second]["puppet_type"], release_type)
                self.assertEqual(world.map_data["2"]["owner"], second)

                world.map_data["4"]["owner"] = "Master"
                destination = {"action": puppet_actions.RELEASE_ADD_LAND, "country": second}
                order = {"core_nation": "Core", "release_type": release_type, "destination": destination}
                world.nation_data["Master"]["release_puppet_queue"] = self.canonical([order])
                diplomacy_upkeep.process_claim_queues(self.map)
                self.assertEqual(world.map_data["4"]["owner"], second)

                world.map_data["5"]["cores"].append("Core")
                puppet_actions.finalize_release(world.map_data, world.nation_data, "Master", second)
                with self.assertRaises(ValueError):
                    self.canonical([order])
                self.assertEqual(self.canonical([{"core_nation": "Core", "release_type": release_type}])[0]
                                 ["destination"]["country"], first)

    def test_return_to_a_government_in_exile_keeps_its_existing_diplomacy(self):
        world = self.map.world
        world.nation_data['Core'].update(research={'existing': 1}, pending_diplomacy={'Other': {'action': 'TRADE'}})
        queries.set_country_faction(world.nation_data, 'Core', 'Exiles')
        queries.set_faction_leadership(world.nation_data, 'Core', True)
        queries.set_country_faction(world.nation_data, 'Other', 'Exiles')
        self.assertTrue(queries.is_government_in_exile("Core", world.map_data, world.nation_data))
        entry = self.canonical([{"core_nation": "Core", "release_type": c.PUPPET_RELEASE_INDEPENDENT}])[0]
        self.assertEqual(entry["destination"], {"action": puppet_actions.RELEASE_RETURN_LAND, "country": "Core"})
        world.nation_data["Master"]["release_puppet_queue"] = [entry]
        diplomacy_upkeep.process_claim_queues(self.map)
        self.assertEqual(world.map_data["1"]["owner"], "Core")
        self.assertEqual(queries.get_country_faction("Core", world.nation_data), "Exiles")
        self.assertEqual(world.nation_data["Core"]["research"], {"existing": 1})
        self.assertIn("Other", world.nation_data["Core"]["pending_diplomacy"])

    def test_queued_expansion_fails_if_its_recipient_changes_status(self):
        world = self.map.world
        world.time_manager = StubTimeManager()
        self.release()
        world.map_data["4"]["owner"] = "Master"
        world.nation_data["Master"]["release_puppet_queue"] = self.canonical([{"core_nation": "Core"}])
        puppet_actions.finalize_release(world.map_data, world.nation_data, "Master", "Core")
        diplomacy_upkeep.process_claim_queues(self.map)
        self.assertEqual(world.map_data["4"]["owner"], "Master")
        notice, = world.nation_data["Master"]["inbox"]
        self.assertEqual(notice["sender"], diplomacy_messages.GAME_NOTICE_CONTACT)
        self.assertEqual(notice["action"], diplomacy_messages.RELEASE_FAILED_ACTION)

    def test_queued_restore_transfers_provinces_that_remain_eligible(self):
        world = self.map.world
        world.nation_data["Master"]["release_puppet_queue"] = self.canonical([{"core_nation": "Core"}])
        world.map_data["2"]["owner"] = "Other"
        diplomacy_upkeep.process_claim_queues(self.map)
        self.assertEqual(world.map_data["1"]["owner"], "Core")
        self.assertEqual(world.map_data["2"]["owner"], "Other")
        self.assertFalse(world.nation_data["Master"].get("inbox"))

    def test_legacy_integrated_source_is_recovered_from_unambiguous_name_and_cores(self):
        nation_data = self.map.world.nation_data
        nation_data["Generated"] = {"name": "Masterish Core Display", "master": "Master",
                                    "puppet_type": c.PUPPET_TYPE_INTEGRATED, "is_created_integrated_puppet": True}
        maps = {"1": {"cores": ["Core", "Generated"]}, "2": {"cores": ["Core"]}}
        overlays = {"2": {"cores": ["Core", "Generated"]}}
        for convert in (conversions.convert_save, conversions.convert_history_turn):
            with self.subTest(convert=convert.__name__):
                saved = {"nation_data": copy.deepcopy(nation_data), "provinces": copy.deepcopy(overlays)}
                convert(saved, copy.deepcopy(maps))
                self.assertEqual(saved["nation_data"]["Generated"]["release_source"], "Core")
                saved["nation_data"]["Generated"].pop("release_source")
                saved["nation_data"]["Generated"]["name"] = "Custom name"
                convert(saved, copy.deepcopy(maps))
                self.assertNotIn("release_source", saved["nation_data"]["Generated"])

    def test_malformed_duplicate_foreign_and_empty_land_requests_are_rejected(self):
        for entries in (None, [None], [{"core_nation": []}], [{"core_nation": "Core", "keep_cores": "yes"}],
                        [{"core_nation": "Core", "release_type": "Unknown"}],
                        [{"core_nation": "Core", "release_type": []}],
                        [{"core_nation": "Core"}, {"core_nation": "Core"}],
                        [{"core_nation": "Master"}], [{"core_nation": "Enemy"}]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                self.canonical(entries)

    def test_existing_options_require_cancellation_before_changes(self):
        old = self.canonical([{"core_nation": "Core"}])
        for field, value in (("release_type", c.PUPPET_TYPE_AUTONOMOUS), ("keep_cores", True)):
            requested = dict(old[0], **{field: value})
            with self.assertRaises(ValueError):
                self.canonical([requested], old)
        self.assertEqual(self.canonical([], old), [])

    def test_new_requests_cannot_set_their_own_countdown(self):
        self.assertEqual(self.canonical([{"core_nation": "Core", "turns_left": 0}])[0]["turns_left"], 1)

    def test_release_type_survives_save_dict_round_trip_and_resolution(self):
        for release_type in c.PUPPET_RELEASE_TYPES:
            saved_map = sample_map_screen()
            saved_map.world.nation_data = self.map.world.nation_data
            saved_map.world.map_data = self.map.world.map_data
            saved_map.world.nation_data["Master"]["release_puppet_queue"] = self.canonical(
                [{"core_nation": "Core", "release_type": release_type}])
            payload = json.loads(json.dumps(queries.build_save_dict(saved_map)))
            order, = payload["nation_data"]["Master"]["release_puppet_queue"]
            self.assertEqual(order["destination"], {"action": puppet_actions.RELEASE_RESTORE, "country": "Core"})
            loaded = release_map()
            loaded.world.nation_data = payload["nation_data"]
            queries.merge_country_templates(loaded.world.nation_data)
            loaded.world.map_data = queries.map_data_with_saved_provinces(loaded.world.map_data, payload["provinces"])
            loaded.world.id_to_province = {p["id"]: p for p in loaded.world.map_data.values()}
            diplomacy_upkeep.process_claim_queues(loaded)
            created = loaded.world.map_data["1"]["owner"]
            self.assertEqual(loaded.world.nation_data[created]["puppet_type"],
                             "" if release_type == c.PUPPET_RELEASE_INDEPENDENT else release_type)


class PuppetFlagInheritanceTests(unittest.TestCase):
    def setUp(self):
        self.flag_directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Use an existing, distinct image as the source country's flag fixture.
        shutil.copyfile(c.DEFAULT_PORTRAIT_PATH, self.flag_directory / "Core.png")
        self.enterContext(mock.patch.object(c, "FLAGS_DIR", str(self.flag_directory)))
        self.enterContext(mock.patch.dict(images._local_image_b64_cache, {}, clear=True))
        queries.clear_image_cache()
        self.addCleanup(queries.clear_image_cache)
        self.expected_flag = queries.encode_surf_to_b64(
            queries.decode_b64_to_surf("DEFAULT", c.FLAG_SIZE, country_name="Core"))

    def create(self, world, kind):
        world.world.map_data["4"]["owner"] = "Core"
        destination = {"action": puppet_actions.RELEASE_CREATE, "country": None}
        world.world.nation_data["Master"]["release_puppet_queue"] = puppet_actions.canonical_puppet_release_queue(
            world.world.map_data, world.world.nation_data, "Master",
            [{"core_nation": "Core", "release_type": kind, "destination": destination}])
        diplomacy_upkeep.process_claim_queues(world)
        return world.world.map_data["1"]["owner"]

    def test_default_flag_follows_core_country_through_creation_save_and_independence(self):
        for kind in c.PUPPET_RELEASE_TYPES:
            with self.subTest(kind=kind):
                world = release_map()
                world.world.nation_data["Core"]["flag_data"] = "DEFAULT"
                created = self.create(world, kind)
                self.assertNotEqual(created, "Core")
                self.assertEqual(world.world.nation_data[created]["flag_data"], self.expected_flag)
                self.assertEqual(world.world.nation_data["Core"]["flag_data"], "DEFAULT")
                if kind != c.PUPPET_RELEASE_INDEPENDENT:
                    puppet_actions.finalize_release(world.world.map_data, world.world.nation_data, "Master", created)
                self.assertEqual(world.world.nation_data[created]["flag_data"], self.expected_flag)

                saved_map = sample_map_screen()
                saved_map.world.nation_data = world.world.nation_data
                saved_map.world.map_data = world.world.map_data
                payload = json.loads(json.dumps(queries.build_save_dict(saved_map)))
                loaded = release_map()
                loaded.world.nation_data = payload["nation_data"]
                with mock.patch.object(queries, "get_country_data", return_value={}):
                    queries.merge_country_templates(loaded.world.nation_data)
                load_map._load_default_images(loaded)
                self.assertEqual(loaded.world.nation_data[created]["flag_data"], self.expected_flag)

    def test_missing_source_record_still_copies_its_local_flag(self):
        for kind in c.PUPPET_RELEASE_TYPES:
            with self.subTest(kind=kind):
                world = release_map()
                source = world.world.nation_data.pop("Core")
                with mock.patch.object(puppet_actions.country_io, "get_country_stats", return_value=source):
                    created = release_now(world.world.map_data, world.world.nation_data,
                                          "Master", "Core", world, release_type=kind)
                    self.assertEqual(created, "Core")
                    self.assertEqual(queries.encode_surf_to_b64(queries.decode_b64_to_surf(
                        world.world.nation_data[created]["flag_data"], c.FLAG_SIZE, country_name=created)), self.expected_flag)

    def test_custom_source_flag_is_preserved_without_loading_a_default(self):
        custom_flag = queries.get_default_b64()
        for kind in c.PUPPET_RELEASE_TYPES:
            with self.subTest(kind=kind):
                world = release_map()
                world.world.nation_data["Core"].update(flag_data=custom_flag, portrait_data=custom_flag)
                with mock.patch.object(queries, "decode_b64_to_surf", side_effect=AssertionError("Custom flag replaced")):
                    created = self.create(world, kind)
                self.assertEqual(world.world.nation_data[created]["flag_data"], custom_flag)

    def test_creation_can_copy_local_flags_without_a_display(self):
        surface = pygame.display.get_surface()
        previous_size = surface.get_size() if surface is not None else None
        pygame.display.quit()
        try:
            queries.clear_image_cache()
            created_world = release_map()
            created = self.create(created_world, c.PUPPET_TYPE_INTEGRATED)
            self.assertEqual(created_world.world.nation_data[created]["flag_data"], self.expected_flag)
        finally:
            if previous_size is not None:
                pygame.display.set_mode(previous_size)


class PuppetManagementControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.surface = app_harness.boot()

    def setUp(self):
        self.map = release_map()
        self.map.change_state = mock.Mock()
        self.map.feedback_text = ""
        self.map.world.nation_data["Master"]["puppets"] = ["Core", "Second"]
        for subject, kind in (("Core", c.PUPPET_TYPE_INTEGRATED),
                              ("Second", c.PUPPET_TYPE_AUTONOMOUS)):
            self.map.world.nation_data[subject].update(master="Master", puppet_type=kind,
                siphon_rates={resource: 0 for resource in c.ECON_RESOURCE_KEYS})
        self.projections = self.enterContext(mock.patch.object(queries, "get_economy_projections",
            return_value=({}, {}, {resource: {"siphon": -123} for resource in c.ECON_RESOURCE_KEYS})))
        self.screen = puppets_screen.Puppets_Screen(self.map)

    def button(self, label):
        return next(element for element in self.screen.elements
                    if isinstance(element, puppets_screen.Button) and element.text == label)

    def click(self, button, pos=None):
        pos = button.rect.center if pos is None else pos
        with mock.patch.object(pygame.mouse, "get_pos", return_value=pos):
            self.screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=1),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=pos, button=1)])

    def add_subjects(self):
        for index in range(12):
            subject = f"Fixture{index}"
            self.map.world.nation_data[subject] = dict(name=subject, master="Master", puppets=[],
                                                puppet_type=c.PUPPET_TYPE_AUTONOMOUS)
            self.map.world.nation_data["Master"]["puppets"].append(subject)
        self.screen.refresh_ui()

    def test_selection_changes_controls_without_changing_country_identity(self):
        row = next(element for element in self.screen.elements
                   if isinstance(element, puppets_screen.Button) and element.text.startswith("Second Display\n"))
        self.click(row)
        self.assertEqual(self.screen.selected_subject, "Second")
        self.assertEqual(self.map.session.player_country, "Master")
        self.assertTrue(self.button("Edit").disabled)
        self.assertTrue(self.button("Annex").disabled)
        self.assertTrue(self.button("Take Puppets").disabled)
        self.assertTrue(self.button("Units").disabled)
        self.assertTrue(self.button("Territory").disabled)
        sliders =[element for element in self.screen.elements if isinstance(element, puppets_screen.Slider)]
        self.assertEqual(len(sliders), len(c.ECON_RESOURCE_KEYS))
        self.assertTrue(all(slider.visible and slider.disabled for slider in sliders))
        self.click(sliders[0], pos=sliders[0].handle_rect.center)
        self.assertFalse(sliders[0].dragging)
        self.assertFalse(self.button("Release").disabled)
        self.click(self.button("Release"))
        self.assertEqual(queries.get_diplomatic_status("Master", "Second", self.map.world.nation_data)[0], "RELEASE_PUPPET")
        self.click(self.button("Undo Release"))
        self.assertFalse(queries.get_diplomatic_status("Master", "Second", self.map.world.nation_data)[0])

    def test_divisions_map_selects_only_the_clicked_division_and_queues_command(self):
        self.map.world.time_manager = StubTimeManager()
        self.map.visible_provinces = None
        self.map.can_select_map_units = mock.Mock(return_value=True)
        self.map.focus_camera_on_country = mock.Mock(return_value=True)
        self.map.invalidate_map_presentation_cache = mock.Mock()
        province = self.map.world.id_to_province[1]
        province.update(center=(20, 30), units=[
            {"owner": "Core", "unit_id": "chosen", "health": 10, "type": "Fixture"},
            {"owner": "Other", "unit_id": "other", "health": 10, "type": "Fixture"},
        ])
        with mock.patch.object(puppets_screen.refresh_map, "build_ownership_preview_map"), \
             mock.patch.object(puppets_screen, "_run_pygame_sub_screen") as open_screen:
            self.click(self.button("Units"))
        screen = open_screen.call_args.args[1]
        units = screen.stacks[0][1]
        self.assertEqual([unit["unit_id"] for unit in units], ["chosen"])
        screen.choose_action(screen.RETURN)
        self.assertEqual(screen.stacks, [])
        screen.choose_action(screen.TAKE)
        rect = pygame.Rect(130, 140, 30, 20)
        screen.hitboxes = [(rect, screen.stacks[0][1])]
        screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONUP, pos=rect.center, button=1)])
        self.assertEqual(screen.selected, {"chosen"})
        screen.commit()
        pending = diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core")
        self.assertEqual(pending["parameters"], {"unit_ids": ["chosen"]})
        self.assertNotIn("puppet_commander", units[0])
        units[0]["puppet_commander"] = "Master"
        province["units"].append(dict(units[0], unit_id="available", puppet_commander=None))
        for action, expected in ((screen.RETURN, "chosen"), (screen.TAKE, "available")):
            with self.subTest(action=action):
                screen.choose_action(action)
                self.assertEqual([unit["unit_id"] for _, stack, _ in screen.stacks for unit in stack], [expected])
        screen.exit_screen()
        open_screen.call_args.kwargs["on_done"]()
        self.assertEqual(self.screen.selected_subject, "Core")

    def test_territory_map_selects_only_subject_land_and_queues_the_take(self):
        self.map.world.time_manager = StubTimeManager()
        self.map.can_select_map_units = mock.Mock(return_value=True)
        self.map.focus_camera_on_country = mock.Mock(return_value=True)
        subject_land, master_land, other_land = (self.map.world.id_to_province[key] for key in (1, 2, 3))
        subject_land["owner"] = other_land["owner"] = "Core"
        with mock.patch.object(puppets_screen.refresh_map, "build_ownership_preview_map"), \
             mock.patch.object(puppets_screen, "_run_pygame_sub_screen") as open_screen:
            self.click(self.button("Territory"))
        screen = open_screen.call_args.args[1]

        def click_province(province):
            with mock.patch.object(screen, "get_clicked_province", return_value=province):
                screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(300, 300), button=1)])

        click_province(master_land)
        click_province(subject_land)
        self.assertEqual(screen.selected, {1})
        screen.commit()
        pending = diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core")
        self.assertEqual((pending["action"], pending["parameters"]),
                         (puppet_actions.TAKE_PUPPET_TERRITORY, {"province_ids": [1]}))
        self.assertEqual((screen.selected, screen.pending_ids()), (set(), {1}))
        self.assertEqual(subject_land["owner"], "Core")
        click_province(other_land)
        self.assertEqual(screen.selected, set(), "a drafted declaration fixes the selection")
        screen.commit()
        self.assertFalse(diplomacy_messages.get_pending(self.map.world.nation_data, "Master", "Core"))
        self.assertEqual(screen.selected, {1}, "undo returns the drafted provinces to the selection")
        click_province(other_land)
        self.assertEqual(screen.selected, {1, 3})
        screen.exit_screen()
        open_screen.call_args.kwargs["on_done"]()
        self.assertEqual(self.screen.selected_subject, "Core")

    def test_reorder_keeps_selected_subject_and_reaches_move_export(self):
        self.click(self.button("Move Down"))
        self.assertEqual(self.map.world.nation_data["Master"]["puppets"], ["Second", "Core"])
        self.assertEqual(self.screen.selected_subject, "Core")
        command = next(command for command in collect_map_commands(self.map, "Master")
                       if command["type"] == "puppet_draft")
        self.assertEqual(command["puppet_order"], ["Second", "Core"])
        self.assertTrue(self.button("Move Down").disabled)
        self.click(self.button("Move Up"))
        self.assertEqual(self.map.world.nation_data["Master"]["puppets"], ["Core", "Second"])

    def test_projection_cache_refreshes_on_slider_input_and_not_frames_or_scroll(self):
        self.add_subjects()
        before = self.projections.call_count
        self.screen.draw(self.surface)
        self.screen.update()
        self.screen.scroll_by(pygame.event.Event(pygame.MOUSEWHEEL, y=-1))
        self.assertEqual(self.projections.call_count, before)
        slider = next(element for element in self.screen.elements if isinstance(element, puppets_screen.Slider))
        start = slider.handle_rect.center
        end = (slider.rect.centerx, slider.rect.centery)
        with mock.patch.object(pygame.mouse, "get_pressed", return_value=(True, False, False)):
            self.screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1),
                pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(end[0] - start[0], 0), buttons=(1, 0, 0)),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=end, button=1)])
        self.assertEqual(self.map.world.nation_data["Core"]["siphon_rates"]["manpower"], c.MAX_PUPPET_SIPHON / 2)
        self.assertIn(slider, self.screen.elements)
        self.assertEqual(self.projections.call_count, before + 1)

    def test_release_screen_return_preserves_selection_and_scroll(self):
        self.add_subjects()
        self.screen.select_subject("Fixture4")
        self.screen.scroll.value = self.screen.scroll.limit // 2
        self.screen.refresh_ui()
        offset = self.screen.scroll.value
        with mock.patch.object(puppets_screen, "_run_pygame_sub_screen") as launch:
            self.click(self.button("Create Country"))
            self.assertIsInstance(launch.call_args.args[1], puppets_screen.Create_Puppet_Screen)
            launch.call_args.kwargs["on_done"]()
        self.assertEqual(self.screen.selected_subject, "Fixture4")
        self.assertEqual(self.screen.scroll.value, offset)

    def test_scrolling_is_local_and_clipped_rows_cannot_be_clicked(self):
        self.add_subjects()
        self.screen.select_subject("Second")
        with mock.patch.object(pygame.mouse, "get_pos", return_value=self.screen.detail_rect.center):
            self.screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, y=-1))
        self.assertEqual(self.screen.scroll.value, 0)
        with mock.patch.object(pygame.mouse, "get_pos", return_value=self.screen.list_rect.center):
            self.screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, y=-1))
        self.assertLess(self.screen.scroll.value, 0)
        row = next(element for element in self.screen.elements
                   if isinstance(element, puppets_screen.Button) and element.text.startswith("Core Display\n"))
        self.click(row, (row.rect.centerx, self.screen.list_rect.top - 1))
        self.assertEqual(self.screen.selected_subject, "Second")

    def test_content_drag_moves_the_list_without_selecting_a_row(self):
        self.add_subjects()
        self.screen.scroll.value = -self.screen.ROW_HEIGHT
        self.screen.refresh_ui()
        start = self.screen.list_rect.center
        end = (start[0], start[1] + 20)
        with mock.patch.object(pygame.mouse, "get_pos", return_value=end):
            self.screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1),
                pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(0, 20), buttons=(1, 0, 0)),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=end, button=1)])
        self.assertEqual(self.screen.scroll.value, -self.screen.ROW_HEIGHT + 20)
        self.assertEqual(self.screen.selected_subject, "Core")

    def test_callbacks_recheck_subject_control_after_selection(self):
        annex = self.button("Annex")
        self.map.world.nation_data["Core"]["master"] = "Other"
        annex.callback()
        self.screen.queue_release("Core")
        self.screen.edit_puppet("Core")
        self.screen.set_siphon("Core", "manpower", c.MAX_PUPPET_SIPHON)
        self.assertFalse(self.map.world.nation_data["Master"]["pending_diplomacy"])
        self.assertEqual(self.map.world.nation_data["Core"]["siphon_rates"]["manpower"], 0)
        self.assertFalse(self.screen.done)

    def test_submitted_realtime_player_cannot_change_an_open_screen(self):
        self.map.session.mode = REALTIME
        self.map.realtime_player_id = "fixture_player"
        self.map.realtime_session = SimpleNamespace(phase="TURN", players={
            "fixture_player": SimpleNamespace(submitted=True, eliminated=False)})
        self.screen.queue_annex("Core")
        self.screen.move_selected(1)
        self.screen.set_siphon("Core", "fuel", c.MAX_PUPPET_SIPHON)
        self.assertFalse(self.map.world.nation_data["Master"]["pending_diplomacy"])
        self.assertEqual(self.map.world.nation_data["Master"]["puppets"], ["Core", "Second"])
        self.assertEqual(self.map.world.nation_data["Core"]["siphon_rates"]["fuel"], 0)

    def open_edit_all(self):
        with mock.patch.object(puppets_screen, "_run_pygame_sub_screen") as launch:
            self.click(self.button("Edit All"))
        self.on_edit_all_closed = launch.call_args.kwargs["on_done"]
        return launch.call_args.args[1]

    def drag_to_middle(self, screen, slider):
        start, end = slider.handle_rect.center, slider.rect.center
        with mock.patch.object(pygame.mouse, "get_pressed", return_value=(True, False, False)):
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1),
                pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(end[0] - start[0], 0), buttons=(1, 0, 0)),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=end, button=1)])

    def test_edit_all_changes_one_resource_of_each_integrated_puppet(self):
        countries = self.map.world.nation_data
        countries["Other"].update(master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED,
                                  siphon_rates=dict.fromkeys(c.ECON_RESOURCE_KEYS, c.MAX_PUPPET_SIPHON))
        countries["Master"]["puppets"].append("Other")
        before = self.projections.call_count
        modal = self.open_edit_all()
        modal.draw(self.surface)
        sliders = [element for element in modal.elements if isinstance(element, puppets_screen.Slider)]
        resource = c.ECON_RESOURCE_KEYS[0]
        current = sliders[0]
        self.assertIn("Mixed", current.get_display_string())
        # A mixed handle starts at the average, which is already the middle here.
        current.set_value(0)
        self.drag_to_middle(modal, current)
        self.assertNotIn("Mixed", current.get_display_string())
        self.assertEqual((countries["Core"]["siphon_rates"][resource], countries["Other"]["siphon_rates"][resource]),
                         (0, c.MAX_PUPPET_SIPHON))
        modal.save()
        self.assertTrue(modal.done)
        for subject, others in (("Core", 0), ("Other", c.MAX_PUPPET_SIPHON)):
            self.assertEqual(countries[subject]["siphon_rates"][resource], c.MAX_PUPPET_SIPHON / 2)
            self.assertTrue(all(countries[subject]["siphon_rates"][key] == others for key in c.ECON_RESOURCE_KEYS if key != resource))
        self.assertEqual(countries["Second"]["siphon_rates"][resource], 0)
        self.assertNotIn("new_puppet_siphon_rates", countries["Master"])
        self.assertEqual(self.projections.call_count, before)
        self.on_edit_all_closed()
        self.assertEqual(self.projections.call_count, before + 1)

    def test_starting_rates_can_be_set_without_puppets(self):
        countries = self.map.world.nation_data
        countries["Master"]["puppets"] = []
        self.screen.refresh_ui()
        modal = self.open_edit_all()
        sliders = [element for element in modal.elements if isinstance(element, puppets_screen.Slider)]
        enabled = [slider for slider in sliders if not slider.disabled]
        self.assertEqual(len(enabled), len(c.ECON_RESOURCE_KEYS))
        self.drag_to_middle(modal, enabled[0])
        self.assertNotIn("new_puppet_siphon_rates", countries["Master"])
        modal.save()
        expected = dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)
        expected[c.ECON_RESOURCE_KEYS[0]] = c.MAX_PUPPET_SIPHON / 2
        self.assertEqual(countries["Master"]["new_puppet_siphon_rates"], expected)
        self.assertEqual(countries["Core"]["siphon_rates"], dict.fromkeys(c.ECON_RESOURCE_KEYS, 0))

    def test_leaving_edit_all_asks_only_when_a_slider_moved(self):
        countries = self.map.world.nation_data
        unchanged = self.open_edit_all()
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            unchanged.exit_screen()
        ask.assert_not_called()
        self.assertTrue(unchanged.done)

        for group in (0, 1):
            with self.subTest(group=group), mock.patch("ui.dialogs.ask_yes_no") as ask:
                modal = self.open_edit_all()
                sliders = [element for element in modal.elements if isinstance(element, puppets_screen.Slider)]
                self.drag_to_middle(modal, sliders[group * len(c.ECON_RESOURCE_KEYS)])
                # Cancel keeps the panel open with its draft.
                modal.exit_screen()
                answer = ask.call_args.args[2]
                answer(False)
                self.assertFalse(modal.done)
                self.assertTrue(modal.has_unsaved_changes())
                # A rebuild also keeps the draft.
                modal.refresh_ui()
                self.assertTrue(modal.has_unsaved_changes())
                answer(True)
                self.assertTrue(modal.done)
                self.assertEqual(countries["Core"]["siphon_rates"], dict.fromkeys(c.ECON_RESOURCE_KEYS, 0))
                self.assertNotIn("new_puppet_siphon_rates", countries["Master"])

    def test_submitted_realtime_player_cannot_use_an_open_edit_all(self):
        modal = self.open_edit_all()
        for draft in modal.drafts:
            draft.update(dict.fromkeys(c.ECON_RESOURCE_KEYS, c.MAX_PUPPET_SIPHON))
        self.map.session.mode = REALTIME
        self.map.realtime_player_id = "fixture_player"
        self.map.realtime_session = SimpleNamespace(phase="TURN", players={
            "fixture_player": SimpleNamespace(submitted=True, eliminated=False)})
        for resource in c.ECON_RESOURCE_KEYS:
            self.screen.set_all_siphons(resource, c.MAX_PUPPET_SIPHON)
            self.screen.set_new_puppet_siphon(resource, c.MAX_PUPPET_SIPHON)
        modal.save()
        self.assertFalse(modal.done)
        self.screen.refresh_ui()
        self.assertTrue(self.button("Edit All").disabled)
        self.assertEqual(self.map.world.nation_data["Core"]["siphon_rates"], dict.fromkeys(c.ECON_RESOURCE_KEYS, 0))
        self.assertNotIn("new_puppet_siphon_rates", self.map.world.nation_data["Master"])

    def test_actions_queue_undo_and_edit_through_existing_paths(self):
        self.click(self.button("Annex"))
        self.assertEqual(queries.get_diplomatic_status("Master", "Core", self.map.world.nation_data)[0], "ANNEX_PUPPET")
        self.click(self.button("Undo Annex"))
        self.map.world.nation_data["Core"]["puppets"] = ["Other"]
        self.screen.refresh_ui()
        self.click(self.button("Take Puppets"))
        self.assertEqual(queries.get_diplomatic_status("Master", "Core", self.map.world.nation_data)[0], "TAKE_PUPPETS")
        self.click(self.button("Undo Take"))
        self.click(self.button("Edit"))
        self.assertEqual(self.map.editing_country, "Core")
        self.assertEqual(self.screen.next_state, "EDIT_COUNTRY")
        self.assertTrue(self.screen.done)

    def test_country_editor_returns_to_the_selected_subject(self):
        from screens.editors.edit_country import Edit_Country_Screen

        controller, _ = app_harness.boot()
        editor = Edit_Country_Screen()
        self.map.world.nation_data["Master"]["puppets"].reverse()
        with mock.patch.dict(controller.states, {"MAP": self.map, "PUPPETS": self.screen, "EDIT_COUNTRY": editor}), \
                mock.patch.object(controller, "active_state", self.screen):
            self.screen.select_subject("Core")
            self.screen.edit_puppet("Core")
            controller.flip_state()
            self.assertIs(controller.active_state, editor)
            self.assertEqual(editor.editing_country, "Core")
            editor.exit_screen()
            controller.flip_state()
            self.assertIs(controller.active_state, self.screen)
            self.assertEqual(self.screen.selected_subject, "Core")

    def test_empty_subject_list_can_still_open_release_and_back_returns_to_map(self):
        self.map.world.nation_data["Master"]["puppets"] = []
        self.screen.refresh_ui()
        self.assertIsNone(self.screen.selected_subject)
        self.assertTrue(self.button("Move Up").disabled)
        self.assertTrue(self.button("Move Down").disabled)
        with mock.patch.object(puppets_screen, "_run_pygame_sub_screen") as launch:
            self.click(self.button("Create Country"))
            launch.assert_called_once()
        self.click(self.button("Back"))
        self.assertTrue(self.screen.done)
        self.assertEqual(self.screen.next_state, "MAP")


class PuppetReleaseControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.surface = app_harness.boot()

    def setUp(self):
        self.map = release_map()
        provinces = self.map.world.id_to_province
        self.map.world.map_data = {tuple(p["map_color"]): p for p in provinces.values()}
        self.map._presentation_cache_revision = 0
        self.map.id_map = pygame.Surface((20 * len(provinces), 20))
        for index, province in enumerate(provinces.values()):
            self.map.id_map.fill(province["map_color"], pygame.Rect(index * 20, 0, 20, 20))

    def test_opening_always_starts_integrated_and_buttons_change_the_choice(self):
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        self.assertEqual(screen.release_type, c.PUPPET_TYPE_INTEGRATED)
        for release_type in c.PUPPET_RELEASE_TYPES:
            button = next(element for element in screen.elements if getattr(element, "text", None) == release_type)
            button.callback()
            self.assertEqual(screen.release_type, release_type)
        self.assertEqual(puppets_screen.Create_Puppet_Screen(self.map).release_type, c.PUPPET_TYPE_INTEGRATED)

    def test_spectator_picker_keeps_the_viewer_and_queues_for_the_selected_country(self):
        self.map.session.player_country = "Spectator"
        with mock.patch.object(pickers, "open_listbox_selector") as picker, \
                mock.patch.object(puppets_screen, "_run_pygame_sub_screen") as launch:
            puppets_screen.open_puppets_menu(self.map)
            picker.assert_called_once()
            callback = picker.call_args.args[4]
            callback("Master")
            screen = launch.call_args.args[1]
        self.assertEqual(self.map.session.player_country, "Spectator")
        self.assertEqual(screen.releasing_country, "Master")
        screen.set_release_type(c.PUPPET_TYPE_AUTONOMOUS)
        screen.queue_creation("Core")
        self.assertEqual(self.map.world.nation_data["Master"]["release_puppet_queue"][0]["release_type"],
                         c.PUPPET_TYPE_AUTONOMOUS)
        self.assertNotIn("Spectator", self.map.world.nation_data)
        screen.cancel_queue("Core")
        self.assertEqual(self.map.world.nation_data["Master"]["release_puppet_queue"], [])

    def test_normal_player_still_opens_the_subject_manager(self):
        self.map.change_state = mock.Mock()
        puppets_screen.open_puppets_menu(self.map)
        self.map.change_state.assert_called_once_with("PUPPETS")

    def click_button(self, modal, button):
        pos = button.rect.center
        with mock.patch.object(pygame.mouse, "get_pos", return_value=pos):
            modal.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=1),
                pygame.event.Event(pygame.MOUSEBUTTONUP, pos=pos, button=1),
            ])
        modal.update()

    def test_spectator_back_returns_to_picker_and_allows_another_country(self):
        with mock.patch.object(modal_stack, "_stack", []):
            self.map.session.player_country = "Spectator"
            puppets_screen.open_puppets_menu(self.map)
            picker_modal = modal_stack.active()
            picker = picker_modal.screen
            for country_id in ("Master", "Other"):
                item = next(item for item in picker.items if item[1] == country_id)
                picker.select(item)
                release_modal = modal_stack.active()
                self.assertIsNot(release_modal, picker_modal)
                self.assertEqual(release_modal.screen.releasing_country, country_id)
                self.click_button(release_modal, release_modal.screen.elements[0])
                self.assertIs(modal_stack.active(), picker_modal)
                picker_modal.update()
                self.assertIs(modal_stack.active(), picker_modal)
                self.assertFalse(picker.done)
            self.click_button(picker_modal, picker.elements[0])
            self.assertTrue(modal_stack.active() is None)

    def test_generic_picker_still_closes_on_selection_by_default(self):
        with mock.patch.object(modal_stack, "_stack", []):
            selected = mock.Mock()
            pickers.open_listbox_selector(self.map, "Test", "Choose", [("Display", "ID")], selected)
            modal = modal_stack.active()
            modal.screen.select(modal.screen.items[0])
            modal.update()
            selected.assert_called_once_with("ID")
            self.assertTrue(modal_stack.active() is None)

    def test_cannot_queue_twice_or_queue_land_reserved_by_another_release(self):
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        screen.queue_creation("Core")
        screen.queue_creation("Core")
        self.assertEqual(len(self.map.world.nation_data["Master"]["release_puppet_queue"]), 1)
        self.map.world.id_to_province[3]["owner"] = "Other"
        screen.queue_creation("Second")
        self.assertEqual(len(self.map.world.nation_data["Master"]["release_puppet_queue"]), 1)

    def test_player_cannot_release_for_another_country(self):
        screen = puppets_screen.Create_Puppet_Screen(self.map, "Other")
        screen.queue_creation("Core")
        self.assertNotIn("release_puppet_queue", self.map.world.nation_data["Other"])

    def test_permission_changes_block_queued_releases_and_cancellation(self):
        self.map.session.player_country = "Spectator"
        screen = puppets_screen.Create_Puppet_Screen(self.map, "Master")
        screen.queue_creation("Core")
        for attr, value, reset in (("tactical_mode", True, False), ("mode", MAP_EDITOR, LOCAL_PLAY),
                                   ("mode", TOURNAMENT, LOCAL_PLAY), ("mode", REALTIME, LOCAL_PLAY)):
            setattr(state_owner(self.map, attr), attr, value)
            screen.cancel_queue("Core")
            screen.queue_creation("Second")
            self.assertEqual(len(self.map.world.nation_data["Master"]["release_puppet_queue"]), 1)
            setattr(state_owner(self.map, attr), attr, reset)

    def test_submitted_realtime_player_cannot_change_release_queue(self):
        self.map.session.mode = REALTIME
        self.map.realtime_player_id = "player"
        self.map.realtime_session = SimpleNamespace(phase="TURN", players={
            "player": SimpleNamespace(submitted=True, eliminated=False)})
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        screen.queue_creation("Core")
        self.assertNotIn("release_puppet_queue", self.map.world.nation_data["Master"])

    def test_draw_uses_cached_territory_previews(self):
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        screen.queue_creation("Core")
        with mock.patch.object(queries, "get_puppet_release_provinces", side_effect=AssertionError("Frame calculation")), \
                mock.patch.object(puppets_screen.refresh_map, "draw_ownership_preview_map") as draw:
            screen.draw_overlay_map(self.surface)
            screen.draw_overlay_map(self.surface)
        self.assertEqual(draw.call_args_list, [
            mock.call(self.surface, self.map, screen.preview_map, show_names=False)] * 2)

    def test_country_name_is_a_label_and_spawn_and_cancel_are_controls(self):
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        country = self.map.world.nation_data["Master"]
        self.assertFalse(any(element.text == "Core Display" for element in screen.elements))
        self.assertIsNone(screen.preview_map)
        self.assertNotIn("release_puppet_queue", country)

        spawn = next(element for element in screen.elements if element.text == "Spawn")
        self.click_button(screen, spawn)
        self.assertIsNotNone(screen.preview_map)
        self.assertEqual([entry["core_nation"] for entry in country["release_puppet_queue"]], ["Core"])
        cancel = next(element for element in screen.elements if element.text == "Cancel")
        self.click_button(screen, cancel)
        self.assertEqual(country["release_puppet_queue"], [])
        self.assertIsNone(screen.preview_map)

    def test_queued_preview_uses_saved_options_and_reserves_shared_land(self):
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        with mock.patch.object(puppets_screen.refresh_map, "build_ownership_preview_map",
                               wraps=puppets_screen.refresh_map.build_ownership_preview_map) as build:
            screen.queue_creation("Core")
            queued = build.call_args.args[2]
            screen.toggle_keep_cores()
            self.assertEqual(build.call_count, 1)
            screen.queue_creation("Second")
            transfers = build.call_args.args[2]
        self.assertEqual(queued[1], queued[2])
        self.assertEqual({pid: transfers[pid] for pid in queued}, queued)
        self.assertNotEqual(transfers[2], transfers[3])

    def test_unavailable_release_buttons_stay_visible_and_leave_orders_unmodified(self):
        world = self.map.world
        world.id_to_province[1]["cores"].append("Master")
        for province in (2, 3):
            world.id_to_province[province]["cores"].remove("Second")
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        country = world.nation_data["Master"]

        def button(label):
            control = next(element for element in screen.elements if element.text == label)
            self.assertTrue(control.visible)
            return control

        self.assertFalse(button("Spawn").disabled)
        self.assertTrue(button("Create\nSeparate").disabled)
        screen.toggle_keep_cores()
        for label in ("Spawn", "Create\nSeparate"):
            control = button(label)
            self.assertTrue(control.disabled)
            self.click_button(screen, control)
        self.assertFalse(country.get("release_puppet_queue"))

        screen.toggle_keep_cores()
        world.id_to_province[4]["owner"] = "Core"
        screen.refresh_ui()
        self.assertTrue(button("Return\nLand").disabled)
        self.click_button(screen, button("Create\nSeparate"))
        self.assertTrue(button("Return\nLand").disabled)
        self.click_button(screen, button("Return\nLand"))
        self.assertEqual(len(country["release_puppet_queue"]), 1)
        self.click_button(screen, button("Cancel"))
        self.assertFalse(country["release_puppet_queue"])

    def test_existing_country_can_receive_land_or_create_a_separate_tag(self):
        world = self.map.world
        world.id_to_province[4]["owner"] = "Core"
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        self.assertFalse(any(element.text == "Add\nLand" for element in screen.elements))
        screen.set_release_type(c.PUPPET_RELEASE_INDEPENDENT)
        for label, action in (("Return\nLand", puppet_actions.RELEASE_RETURN_LAND),
                              ("Create\nSeparate", puppet_actions.RELEASE_CREATE)):
            button = next(element for element in screen.elements if element.text == label)
            self.click_button(screen, button)
            entry, = world.nation_data["Master"]["release_puppet_queue"]
            self.assertEqual(entry["destination"]["action"], action)
            self.assertIsNotNone(screen.preview_map)
            screen.cancel_queue("Core")

    def test_add_land_picker_queues_the_subject_selected_by_name(self):
        world = self.map.world
        release_now(world.map_data, world.nation_data, "Master", "Core", self.map, keep_cores=True)
        screen = puppets_screen.Create_Puppet_Screen(self.map)
        separate = next(item for item in screen.elements if item.text == "Create\nSeparate")
        self.click_button(screen, separate)
        diplomacy_upkeep.process_claim_queues(self.map)
        second = world.id_to_province[2]["owner"]
        world.id_to_province[4]["owner"] = "Master"
        screen.refresh_ui()
        with mock.patch.object(modal_stack, "_stack", []):
            button = next(item for item in screen.elements if item.text == "Add\nLand")
            self.click_button(screen, button)
            picker = modal_stack.active().screen
            self.assertFalse(world.nation_data["Master"]["release_puppet_queue"])
            self.assertEqual(dict(picker.items), {world.nation_data[country]["name"]: country for country in ("Core", second)})
            self.assertIn("1 province", picker.prompt)
            picker.select(next(item for item in picker.items if item[1] == second))
        order, = world.nation_data["Master"]["release_puppet_queue"]
        self.assertEqual(order["destination"], {"action": puppet_actions.RELEASE_ADD_LAND, "country": second})
        self.assertIsNotNone(screen.preview_map)


if __name__ == "__main__":
    unittest.main()

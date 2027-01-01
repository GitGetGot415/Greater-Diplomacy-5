"""A puppet's alignment is its master's, and faction exiles retain their bloc.

Two states nothing checked. A subject could join a faction on its own authority
-- saves/Madagascar but not France has French Madagascar in the Axis while Vichy
France, its master, is in nothing -- and a country that lost its last province
stayed on its faction's roster, because the cleanup that removed one only ever
ran for a puppet the player had created. saves/Tannu Tuva Gone but not forgotten
carries three such ghosts, of which only Tannu Tuva is a puppet at all.

The core rule is the part worth pinning: an integrated puppet the scenario
shipped with keeps its cores when annexed, and one you created and re-annexed
does not. That is the only thing the created/authored distinction now decides.
"""

import unittest


import data.constants as c
from data import migrations, queries
from data.map import load_map
from map_logic.diplomacy import (deal, deal_effects, faction_actions, faction_records, guarantees, peace_scope, puppet_actions,
                                 treaty_effects, war_actions, war_score)
from map_logic.diplomacy.action_definitions import availability
from map_logic.territory import ownership as own
from map_logic.system32 import combat_processor, movement_processor
from screens.game.spectator_controls import SPECTATOR_ACTIONS
from tests.stub_map_screen import MapDouble, StubMapScreen, fill_state_defaults
from data.session_state import LOCAL_PLAY, MAP_EDITOR


def country(**over):
    base = {"at_war_with": [], "claims": [], "puppets": [],
            "master": "", "puppet_type": "", "faction": "", "is_faction_leader": False,
            "temp_modifiers": {}, "pending_diplomacy": {}, "inbox": [], "relations": {},
            "manpower": 5000, "materials": 8000, "fuel": 500, "war_durations": {}}
    base.update(over)
    return base


class Screen(MapDouble):
    """Enough of a map screen for ownership changes. ai_is_thinking short-circuits
    every repaint, so nothing here needs a display surface."""

    mode = LOCAL_PLAY
    viewing_ai_moves = False
    ai_is_thinking = True
    map_mode = "POLITICAL"
    centers_need_update = False

    def __init__(self, nation_data, map_data):
        self.world.nation_data = nation_data
        self.world.map_data = map_data
        self.world.id_to_province = {p["id"]: p for p in map_data.values()}
        fill_state_defaults(self)


def province(pid, owner, cores=None):
    return {"id": pid, "json_key": str(pid), "owner": owner,
            "cores": list(cores if cores is not None else [owner]),
            "neighbors": [], "units": [], "unit_queue": [], "building_queue": [],
            "map_color": (pid, pid, pid), "terrain": "plains"}


class CanChooseOwnFactionTests(unittest.TestCase):

    def setUp(self):
        self.nation_data = {"Free": country(),
                            "Subject": country(master="Overlord",
                                               puppet_type=c.PUPPET_TYPE_AUTONOMOUS),
                            "Overlord": country(puppets=["Subject"])}

    def test_an_independent_nation_chooses_for_itself(self):
        self.assertTrue(queries.can_choose_own_faction("Free", self.nation_data))

    def test_a_puppet_does_not(self):
        self.assertFalse(queries.can_choose_own_faction("Subject", self.nation_data))

    def test_an_integrated_puppet_is_bound_the_same_way(self):
        self.nation_data["Subject"]["puppet_type"] = c.PUPPET_TYPE_INTEGRATED
        self.assertFalse(queries.can_choose_own_faction("Subject", self.nation_data))

    def test_a_master_is_not_bound_by_its_subjects(self):
        self.assertTrue(queries.can_choose_own_faction("Overlord", self.nation_data))

    def test_a_nation_nobody_has_heard_of_is_free(self):
        self.assertTrue(queries.can_choose_own_faction("Nowhere", self.nation_data))


class EngineBackstopTests(unittest.TestCase):
    """apply_treaty_effect is where the invitation paths converge."""

    def setUp(self):
        self.nation_data = {
            "Leader": country(faction="Pact", is_faction_leader=True),
            "Free": country(),
            "Subject": country(master="Overlord"),
            "Overlord": country(puppets=["Subject"]),
        }
        self.map_data = {"1": province(1, "Free")}
        self.host = Screen(self.nation_data, self.map_data)
        self.nation_data = self.host.world.nation_data

    def apply(self, action, proposer, accepter):
        return treaty_effects.apply_treaty_effect(self.host, action, proposer, accepter)

    def test_a_puppet_cannot_be_invited_in(self):
        self.assertTrue(self.apply("FACTION_INVITE", "Leader", "Subject").blocked)
        self.assertEqual(queries.get_country_faction('Subject', self.nation_data), "")

    def test_a_puppet_cannot_ask_to_join(self):
        self.assertTrue(self.apply("JOIN_FACTION_REQ", "Subject", "Leader").blocked)
        self.assertEqual(queries.get_country_faction('Subject', self.nation_data), "")

    def test_an_independent_nation_still_joins(self):
        self.assertFalse(self.apply("FACTION_INVITE", "Leader", "Free").blocked)
        self.assertEqual(queries.get_country_faction('Free', self.nation_data), "Pact")

    def test_founding_one_is_a_different_act_and_stays_allowed(self):
        """finalize_create_faction redirects to the master and makes it the
        leader, so the result is a bloc the overlord is actually in -- not the
        broken state this is all about, which is a subject aligned somewhere
        its master is not."""
        self.assertFalse(self.apply("CREATE_FACTION", "Subject", "Free").blocked)
        fac = queries.get_country_faction('Overlord', self.nation_data)
        self.assertTrue(fac)
        self.assertTrue(queries.is_faction_leader('Overlord', self.nation_data))
        self.assertEqual(queries.get_country_faction('Subject', self.nation_data), fac,
                         "the puppet ends up in its master's faction, not outside it")

    def test_a_puppet_cannot_walk_out_alone(self):
        """The mirror of joining alone: it would strand the subject outside the
        faction its overlord is still in."""
        queries.set_country_faction(self.nation_data, 'Overlord', 'Pact')
        queries.set_country_faction(self.nation_data, 'Subject', 'Pact')
        faction_actions.finalize_faction_leave(self.nation_data, "Subject")
        self.assertEqual(queries.get_country_faction('Subject', self.nation_data), "Pact")

    def test_a_master_leaving_takes_its_puppet_with_it(self):
        queries.set_country_faction(self.nation_data, 'Overlord', 'Pact')
        queries.set_country_faction(self.nation_data, 'Subject', 'Pact')
        faction_actions.finalize_faction_leave(self.nation_data, "Overlord")
        self.assertEqual(queries.get_country_faction('Overlord', self.nation_data), "")
        self.assertEqual(queries.get_country_faction('Subject', self.nation_data), "")

    def test_a_master_joining_takes_its_puppet_with_it(self):
        faction_actions.finalize_faction_join(
            self.map_data, self.nation_data, "Leader", "Overlord")
        self.assertEqual(queries.get_country_faction('Overlord', self.nation_data), "Pact")
        self.assertEqual(queries.get_country_faction('Subject', self.nation_data), "Pact",
                         "puppets follow their master in, they do not join themselves")


class RetireLandlessTests(unittest.TestCase):
    """Losing land creates a faction-backed government in exile."""

    def build(self, **over):
        self.nation_data = {
            "Empire": country(faction="Pact", is_faction_leader=True,
                              at_war_with=["Doomed"], puppets=["Doomed"]),
            "Bystander": country(faction="Pact", at_war_with=["Doomed"],
                                 pending_diplomacy={"Doomed": {"action": "TRADE"}}),
            "Doomed": country(faction="Pact", master="Empire",
                              at_war_with=["Empire", "Bystander"], **over),
        }
        self.map_data = {"1": province(1, "Empire", cores=["Empire", "Doomed"]),
                         "2": province(2, "Empire", cores=["Doomed"])}
        screen = Screen(self.nation_data, self.map_data)
        self.nation_data = screen.world.nation_data
        return screen

    def test_map_editor_can_paint_integrated_puppet_territory(self):
        screen = self.build(puppet_type=c.PUPPET_TYPE_INTEGRATED)
        screen.session.mode = MAP_EDITOR
        province_to_paint = self.map_data["1"]
        province_to_paint["owner"] = "Unclaimed"

        own.conquer_province(screen, province_to_paint, "Doomed")

        self.assertEqual(province_to_paint["owner"], "Doomed")

    def test_gameplay_still_routes_integrated_puppet_territory_to_master(self):
        screen = self.build(puppet_type=c.PUPPET_TYPE_INTEGRATED)
        province_to_capture = self.map_data["1"]
        province_to_capture["owner"] = "Unclaimed"

        own.conquer_province(screen, province_to_capture, "Doomed")

        self.assertEqual(province_to_capture["owner"], "Empire")

    def test_a_landless_faction_member_becomes_a_government_in_exile(self):
        screen = self.build()
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Doomed", queries.get_faction_members("Pact", self.nation_data))
        self.assertTrue(queries.is_government_in_exile(
            "Doomed", self.map_data, self.nation_data))

    def test_passage_ends_when_a_faction_exile_is_retired(self):
        nation_data = {
            "Defender": country(faction="Pact", is_faction_leader=True,
                                military_access=["Neutral"], military_access_reasons={"Neutral": "war"}),
            "Ally": country(faction="Pact"),
            "Neutral": country(military_access=["Defender", "Taker"], military_access_reasons={"Defender": "war"}),
            "Taker": country(),
        }
        map_data = {"1": province(1, "Defender"), "2": province(2, "Ally"),
                    "3": province(3, "Neutral")}
        screen = Screen(nation_data, map_data)
        countries = screen.world.nation_data

        own.conquer_province(screen, map_data["1"], "Taker")
        self.assertTrue(queries.has_military_access("Defender", "Neutral", countries))
        self.assertTrue(queries.has_military_access("Neutral", "Defender", countries))

        own.conquer_province(screen, map_data["2"], "Taker")
        self.assertEqual(queries.get_military_access_granted_by("Defender", countries), [])
        self.assertEqual(queries.get_military_access_granted_to("Defender", countries), [])
        self.assertNotIn("Neutral", countries["Defender"].get("military_access_reasons", {}))
        self.assertNotIn("Defender", countries["Neutral"].get("military_access_reasons", {}))
        self.assertTrue(queries.has_military_access("Taker", "Neutral", countries))

    def test_its_wars_remain_the_factions_problem(self):
        screen = self.build()
        own.retire_landless_country(screen, "Doomed")
        self.assertEqual(self.nation_data["Empire"]["at_war_with"], ["Doomed"])
        self.assertEqual(self.nation_data["Bystander"]["at_war_with"], ["Doomed"])

    def test_pending_offers_to_an_exile_are_preserved(self):
        screen = self.build()
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Doomed", self.nation_data["Bystander"]["pending_diplomacy"])

    def test_its_own_proposals_survive_with_the_government(self):
        screen = self.build()
        self.nation_data["Doomed"]["pending_diplomacy"] = {
            "Bystander": {"action": "CREATE_FACTION", "turns": 1}}
        self.nation_data["Doomed"]["diplo_responses"] = {"Empire": {"verdict": "ACCEPT"}}
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Bystander", self.nation_data["Doomed"]["pending_diplomacy"])
        self.assertIn("Empire", self.nation_data["Doomed"]["diplo_responses"])

    def test_the_master_keeps_listing_an_exiled_puppet(self):
        screen = self.build()
        own.retire_landless_country(screen, "Doomed")
        self.assertEqual(self.nation_data["Empire"]["puppets"], ["Doomed"])

    def test_an_exiled_governments_units_are_not_deleted(self):
        screen = self.build()
        army = {"owner": "Doomed", "type": "Infantry"}
        self.map_data["1"]["units"].append(army)
        own.retire_landless_country(screen, "Doomed")
        movement_processor.process_dead_countries(screen)
        self.assertEqual(self.map_data["1"]["units"], [army])

    def test_restored_territory_ends_exile_without_a_saved_flag(self):
        screen = self.build()
        own.retire_landless_country(screen, "Doomed")
        own.conquer_province(screen, self.map_data["1"], "Doomed")
        self.assertFalse(queries.is_government_in_exile(
            "Doomed", self.map_data, self.nation_data))

    def test_a_faction_member_restores_an_exiles_prewar_territory(self):
        screen = self.build()
        faction_records.set_pre_war_map(self.nation_data, "Pact", {"1": "Doomed"})
        own.retire_landless_country(screen, "Doomed")
        self.assertEqual(queries.get_faction_core_transfer_target(
            "Empire", self.map_data["1"], self.nation_data), "Doomed")

    def test_a_nation_the_scenario_shipped_with_keeps_its_cores(self):
        """The requested rule: annexing an integrated puppet that existed at the
        start of the game leaves its cores on the map."""
        screen = self.build(puppet_type=c.PUPPET_TYPE_INTEGRATED)
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Doomed", self.map_data["1"]["cores"])
        self.assertIn("Doomed", self.map_data["2"]["cores"])
        self.assertIn("Doomed", self.nation_data, "it is retired, not erased")

    def test_a_faction_backed_created_puppet_remains_in_exile(self):
        screen = self.build(puppet_type=c.PUPPET_TYPE_INTEGRATED,
                            is_created_integrated_puppet=True)
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Doomed", self.map_data["1"]["cores"])
        self.assertIn("Doomed", self.map_data["2"]["cores"])
        self.assertIn("Doomed", self.nation_data)

    def test_a_faction_backed_rebellion_remains_in_exile(self):
        screen = self.build(is_rebellion=True)
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Doomed", self.nation_data)

    def test_a_rebellion_that_settled_by_treaty_is_not(self):
        """No war still running means it ended at a table, not on a field."""
        screen = self.build(is_rebellion=True)
        self.nation_data["Doomed"]["at_war_with"] = []
        own.retire_landless_country(screen, "Doomed")
        self.assertIn("Doomed", self.nation_data)

    def test_a_nation_that_still_holds_land_is_untouched_by_a_conquest(self):
        nation_data = {"Victim": country(faction="Pact"), "Taker": country()}
        map_data = {"1": province(1, "Victim"), "2": province(2, "Victim")}
        screen = Screen(nation_data, map_data)
        own.conquer_province(screen, map_data["1"], "Taker")
        self.assertEqual(queries.get_country_faction("Victim", screen.world.nation_data), "Pact")

    def test_a_faction_with_no_territorial_members_is_disbanded(self):
        nation_data = {
            "Victim": country(faction="Pact", is_faction_leader=True,
                               at_war_with=["Taker"]),
            "Already Exiled": country(faction="Pact", at_war_with=["Taker"]),
            "Taker": country(at_war_with=["Victim", "Already Exiled"]),
            "FACTION_WAR_MAPS": {"Pact": {"1": "Victim"}},
        }
        map_data = {"1": province(1, "Victim")}
        map_data["1"]["units"] = [{"owner": "Victim", "type": "Infantry"},
                                 {"owner": "Already Exiled", "type": "Infantry"}]
        screen = Screen(nation_data, map_data)
        nation_data = screen.world.nation_data
        own.conquer_province(screen, map_data["1"], "Taker")

        self.assertEqual(queries.get_country_faction('Victim', nation_data), "")
        self.assertEqual(queries.get_country_faction('Already Exiled', nation_data), "")
        self.assertIsNone(faction_records.pre_war_map(nation_data, "Pact"))
        self.assertEqual(nation_data["Taker"]["at_war_with"], [])
        self.assertNotIn("Victim", queries.get_politically_active_countries(
            map_data, nation_data))
        self.assertNotIn("Already Exiled", queries.get_politically_active_countries(
            map_data, nation_data))

        movement_processor.process_dead_countries(screen)
        self.assertEqual(map_data["1"]["units"], [])

    def test_the_editor_does_not_dissolve_a_nation_you_are_repainting(self):
        """Zero provinces is what half of a repaint looks like. Losing the
        scenario's treaties for it would be destructive, not tidy."""
        screen = self.build()
        screen.session.mode = MAP_EDITOR
        own.retire_landless_country(screen, "Doomed")
        self.assertEqual(queries.get_country_faction('Doomed', self.nation_data), "Pact")
        self.assertEqual(self.nation_data["Empire"]["at_war_with"], ["Doomed"])

    def test_the_editor_still_erases_a_created_puppet(self):
        """That half always ran there and is how re-annexation cleans up."""
        screen = self.build(is_created_integrated_puppet=True)
        screen.session.mode = MAP_EDITOR
        own.retire_landless_country(screen, "Doomed")
        self.assertNotIn("Doomed", self.nation_data)


class AnnexedPuppetTests(unittest.TestCase):
    """Annexation retires a faction member. Only a conquest leaves it in exile."""

    def build(self, *, puppet_owns_land=True, **over):
        owner = "Subject" if puppet_owns_land else "Enemy"
        nation_data = {
            "Master": country(faction="Pact", is_faction_leader=True, puppets=["Subject"], at_war_with=["Enemy"]),
            "Ally": country(faction="Pact", at_war_with=["Enemy"]),
            "Subject": country(faction="Pact", master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED,
                               at_war_with=["Enemy"], spawned_territories=[2, 3], **over),
            "Enemy": country(at_war_with=["Master", "Ally", "Subject"]),
        }
        self.map_data = {"1": province(1, "Master"),
                         "2": province(2, owner, cores=["Subject"]),
                         "3": province(3, "Enemy", cores=["Subject"]),
                         "4": province(4, "Ally")}
        self.screen = Screen(nation_data, self.map_data)
        self.nation_data = self.screen.world.nation_data

    def annex(self):
        puppet_actions.finalize_annexation(self.map_data, self.nation_data, "Master", "Subject", self.screen)

    def release(self):
        puppet_actions.finalize_release(self.map_data, self.nation_data, "Master", "Subject")

    def assert_faction_forgot_the_subject(self):
        self.assertEqual(set(queries.get_faction_members("Pact", self.nation_data)), {"Master", "Ally"})
        self.assertEqual(self.nation_data["Master"]["puppets"], [])
        self.assertEqual(self.nation_data["Enemy"]["at_war_with"], ["Master", "Ally"])

    def test_a_created_puppet_is_deleted_with_its_cores(self):
        for puppet_owns_land in (True, False):
            with self.subTest(puppet_owns_land=puppet_owns_land):
                self.build(puppet_owns_land=puppet_owns_land, is_created_integrated_puppet=True)
                self.annex()
                self.assert_faction_forgot_the_subject()
                self.assertNotIn("Subject", self.nation_data)
                self.assertFalse(any("Subject" in prov["cores"] for prov in self.map_data.values()))

    def test_a_scenario_puppet_leaves_the_faction_and_keeps_its_cores(self):
        for puppet_owns_land in (True, False):
            with self.subTest(puppet_owns_land=puppet_owns_land):
                self.build(puppet_owns_land=puppet_owns_land)
                self.annex()
                self.assert_faction_forgot_the_subject()
                self.assertFalse(queries.is_government_in_exile("Subject", self.map_data, self.nation_data))
                self.assertIn("Subject", self.map_data["2"]["cores"])

    def test_the_master_inherits_the_pre_war_borders(self):
        self.build(is_created_integrated_puppet=True)
        faction_records.set_pre_war_map(
            self.nation_data, "Pact", {"1": "Master", "2": "Subject", "3": "Subject", "4": "Ally"})
        self.annex()
        self.assertEqual(faction_records.pre_war_index(self.nation_data),
                         {"1": "Master", "2": "Master", "3": "Master", "4": "Ally"})

    def test_events_show_names_instead_of_country_ids(self):
        for action in (self.annex, self.release):
            with self.subTest(action=action.__name__):
                self.build(is_created_integrated_puppet=True, name="Subject Display")
                self.nation_data["Master"]["name"] = "Master Display"
                action()
                event = self.nation_data["GLOBAL_EVENTS"]["log"][0]
                self.assertIn("Master Display", event)
                self.assertIn("Subject Display", event)

    def test_a_conquered_puppet_still_goes_into_exile(self):
        self.build(is_created_integrated_puppet=True)
        own.conquer_province(self.screen, self.map_data["2"], "Enemy")
        self.assertTrue(queries.is_government_in_exile("Subject", self.map_data, self.nation_data))
        self.assertEqual(self.nation_data["Subject"]["master"], "Master")


class ReleasedPuppetTests(unittest.TestCase):
    """A released puppet is an ordinary country from then on."""

    def test_releasing_forgets_that_it_was_ever_created(self):
        nation_data = {"Master": country(puppets=["Made"]),
                       "Made": country(master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED,
                                       is_created_integrated_puppet=True)}
        puppet_actions.break_puppet_link(nation_data, "Master", "Made")
        self.assertNotIn("is_created_integrated_puppet", nation_data["Made"])
        self.assertEqual(nation_data["Made"]["master"], "")

    def test_and_so_keeps_its_cores_if_conquered_later(self):
        nation_data = {"Master": country(puppets=["Made"]), "Taker": country(),
                       "Made": country(master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED,
                                       is_created_integrated_puppet=True)}
        map_data = {"1": province(1, "Made", cores=["Made"])}
        puppet_actions.break_puppet_link(nation_data, "Master", "Made")
        screen = Screen(nation_data, map_data)
        own.conquer_province(screen, map_data["1"], "Taker")
        self.assertIn("Made", map_data["1"]["cores"])


class RosterRepairTests(unittest.TestCase):
    """The load-time pass, for saves already in the broken states."""

    def setUp(self):
        self.nation_data = {
            "Reich": country(faction="Axis", is_faction_leader=True),
            "Vichy": country(puppets=["Madagascar"]),
            "Madagascar": country(faction="Axis", master="Vichy",
                                  puppet_type=c.PUPPET_TYPE_INTEGRATED),
            "Ghost": country(faction="Axis"),
            "Italy": country(faction="Axis"),
            "Loyal": country(faction="Axis", master="Reich"),
        }
        # Madagascar holds land, so only the master-mismatch rule can drop it --
        # otherwise this passes whether that rule works or not.
        self.map_data = {"1": province(1, "Reich"), "2": province(2, "Italy"),
                         "3": province(3, "Vichy"), "4": province(4, "Loyal"),
                         "5": province(5, "Madagascar")}

    def repair(self):
        migrations.repair_faction_rosters(self.nation_data)
        return set(queries.get_faction_members("Axis", self.nation_data))

    def test_a_puppet_whose_master_is_not_in_the_faction_is_dropped(self):
        self.assertNotIn("Madagascar", self.repair())

    def test_a_landless_nation_is_kept_as_a_government_in_exile(self):
        self.assertIn("Ghost", self.repair())
        self.assertTrue(queries.is_government_in_exile(
            "Ghost", self.map_data, self.nation_data))

    def test_a_puppet_in_its_masters_faction_is_kept(self):
        self.assertIn("Loyal", self.repair())

    def test_a_same_faction_war_ejects_one_member_on_load(self):
        self.nation_data["Italy"]["at_war_with"] = ["Loyal"]
        self.nation_data["Loyal"]["at_war_with"] = ["Italy"]

        self.repair()

        self.assertFalse(queries.are_in_same_faction("Italy", "Loyal", self.nation_data))
        self.assertEqual(queries.get_country_faction('Loyal', self.nation_data), "")

    def test_ordinary_members_are_kept(self):
        self.assertEqual(self.repair(), {"Reich", "Ghost", "Italy", "Loyal"})

    def test_an_exile_can_remain_the_faction_leader(self):
        queries.set_faction_leadership(self.nation_data, 'Reich', False)
        queries.set_faction_leadership(self.nation_data, 'Ghost', True)
        self.repair()
        self.assertTrue(queries.is_faction_leader('Ghost', self.nation_data))

    def test_nothing_but_membership_changes(self):
        self.repair()
        self.assertIn("Madagascar", self.nation_data)
        self.assertEqual(self.nation_data["Madagascar"]["master"], "Vichy")

    def test_it_says_so_in_the_global_log(self):
        self.repair()
        log = " ".join(self.nation_data.get("GLOBAL_EVENTS", {}).get("log", []))
        self.assertIn("Madagascar", log)
        self.assertNotIn("Ghost", log)

    def test_a_clean_save_is_left_exactly_as_it_was(self):
        del self.nation_data["Madagascar"]
        del self.nation_data["Ghost"]
        self.nation_data["Vichy"]["puppets"] = []
        before = {n: d.get("faction") for n, d in self.nation_data.items()}
        self.repair()
        self.assertEqual({n: d.get("faction") for n, d in self.nation_data.items()}, before)

    def test_the_bookkeeping_key_is_not_mistaken_for_a_nation(self):
        self.nation_data["FACTION_WAR_MAPS"] = {}
        self.repair()
        self.assertIn("FACTION_WAR_MAPS", self.nation_data)


class FactionCoreTransferTests(unittest.TestCase):
    """Faction core transfer with autonomous and integrated puppets."""

    def test_autonomous_puppet_in_faction_transfers_ally_core_despite_enemy_war_map(self):
        game = StubMapScreen(["Master", "Ally", "Puppet", "Enemy", "EnemyAlly"])
        game.set_faction("Pact", "Master", "Ally", "Puppet")
        game.set_faction("Rivals", "Enemy", "EnemyAlly")
        countries = game.world.nation_data
        countries["Master"]["puppets"] = ["Puppet"]
        countries["Puppet"].update(master="Master", puppet_type=c.PUPPET_TYPE_AUTONOMOUS)

        target = game.add_province("Enemy", cores=["Enemy", "Ally"])
        queries.save_faction_pre_war_map("Pact", game.world.map_data, countries)
        queries.save_faction_pre_war_map("Rivals", game.world.map_data, countries)
        war_actions.save_own_pre_war_map(game.world.map_data, countries, "Enemy")

        self.assertEqual(queries.get_faction_core_transfer_target("Puppet", target, countries), "Ally")

        game.set_war("Puppet", "Enemy")
        target["_turn_start_owner"] = "Enemy"
        target["units"] = [{"owner": "Puppet", "type": "TestUnit", "health": 100, "max_health": 100}]
        combat_processor.check_for_post_combat_captures(game)
        self.assertEqual(target["owner"], "Ally")

    def test_autonomous_puppet_outside_faction_keeps_captured_territory(self):
        game = StubMapScreen(["Master", "Ally", "Puppet", "Enemy"])
        game.set_faction("Pact", "Master", "Ally")
        countries = game.world.nation_data
        countries["Master"]["puppets"] = ["Puppet"]
        countries["Puppet"].update(master="Master", puppet_type=c.PUPPET_TYPE_AUTONOMOUS)

        target = game.add_province("Enemy", cores=["Ally"])
        self.assertEqual(queries.get_faction_core_transfer_target("Puppet", target, countries), "Puppet")

    def test_integrated_puppet_routes_to_master_before_faction_core_transfer(self):
        game = StubMapScreen(["Master", "Ally", "Puppet", "Enemy"])
        game.set_faction("Pact", "Master", "Ally")
        countries = game.world.nation_data
        countries["Master"]["puppets"] = ["Puppet"]
        countries["Puppet"].update(master="Master", puppet_type=c.PUPPET_TYPE_INTEGRATED, spawned_territories=[])

        master_and_ally = game.add_province("Enemy", cores=["Ally", "Master"])
        ally_only = game.add_province("Enemy", cores=["Ally"])
        neither = game.add_province("Enemy", cores=["Enemy"])

        self.assertEqual(queries.get_faction_core_transfer_target("Puppet", master_and_ally, countries), "Master")
        self.assertEqual(queries.get_faction_core_transfer_target("Puppet", ally_only, countries), "Ally")
        self.assertEqual(queries.get_faction_core_transfer_target("Puppet", neither, countries), "Master")

    def test_capturer_with_core_keeps_territory_even_when_ally_core_is_first(self):
        game = StubMapScreen(["Capturer", "Ally", "Enemy"])
        game.set_faction("Pact", "Capturer", "Ally")
        target = game.add_province("Enemy", cores=["Ally", "Capturer"])

        self.assertEqual(
            queries.get_faction_core_transfer_target("Capturer", target, game.world.nation_data),
            "Capturer",
        )

    def test_single_ally_core_after_enemy_core_transfers_to_ally(self):
        game = StubMapScreen(["Capturer", "Ally", "Enemy"])
        game.set_faction("Pact", "Capturer", "Ally")
        target = game.add_province("Enemy", cores=["Enemy", "Ally"])

        self.assertEqual(
            queries.get_faction_core_transfer_target("Capturer", target, game.world.nation_data),
            "Ally",
        )

    def test_two_other_faction_cores_leave_territory_with_capturer(self):
        game = StubMapScreen(["AllyA", "AllyB", "Capturer", "Enemy"])
        game.set_faction("Pact", "AllyA", "AllyB", "Capturer")
        first_ally_core = game.add_province("Enemy", cores=["AllyA", "AllyB"])
        later_ally_cores = game.add_province("Enemy", cores=["Enemy", "AllyA", "AllyB"])

        countries = game.world.nation_data
        self.assertEqual(queries.get_faction_core_transfer_target("Capturer", first_ally_core, countries), "Capturer")
        self.assertEqual(queries.get_faction_core_transfer_target("Capturer", later_ally_cores, countries), "Capturer")

class ImperialFamilyTests(unittest.TestCase):
    """TOP is the master of MID and SIDE, and MID is the master of LOW. None of them is in a faction."""

    FAMILY = ("TOP", "MID", "SIDE", "LOW")

    def setUp(self):
        self.game = StubMapScreen([*self.FAMILY, "OTHER"], human_players=())
        self.countries = self.game.world.nation_data
        for master, puppet in (("TOP", "MID"), ("TOP", "SIDE"), ("MID", "LOW")):
            puppet_actions.assign_puppet(self.game.world.map_data, self.countries, master, puppet)

    def test_every_level_of_a_family_shares_its_view_and_passage(self):
        self.game.world.scenario_settings["fog_of_war"] = True
        for country in self.FAMILY:
            self.assertEqual(queries.get_imperial_family(country, self.countries), set(self.FAMILY))
            visible = queries.viewer_visible_provinces(self.game.world, country)
            for other in (*self.FAMILY, "OTHER"):
                with self.subTest(country=country, other=other):
                    related = other in self.FAMILY
                    self.assertEqual(self.game.home_of(other)["id"] in visible, related)
                    self.assertEqual(queries.can_use_passage(country, other, self.countries), related)

    def test_a_cycle_in_old_data_still_ends(self):
        self.countries["TOP"]["master"] = "LOW"
        self.countries["LOW"]["puppets"] = ["TOP"]
        for country in self.FAMILY:
            self.assertEqual(queries.get_imperial_family(country, self.countries), set(self.FAMILY))

    def declare(self, attacker, target):
        war_actions.finalize_war(self.game.world.map_data, self.countries, attacker, target)

    def assert_wars(self, expected):
        """Check the enemies of every country in `expected`, and that each war is on both lists."""
        self.assertEqual({country: set(queries.get_enemies(country, self.countries)) for country in expected}, expected)
        for country in (*self.FAMILY, "OTHER"):
            for enemy in queries.get_enemies(country, self.countries):
                self.assertNotEqual(country, enemy)
                self.assertTrue(queries.are_at_war(enemy, country, self.countries))

    def test_an_attack_on_any_level_brings_in_the_whole_family(self):
        for in_faction in (False, True):
            for target in self.FAMILY:
                with self.subTest(target=target, in_faction=in_faction):
                    self.setUp()
                    if in_faction:
                        self.game.set_faction("Pact", "TOP", "MID", "SIDE", "LOW")
                    self.declare("OTHER", target)
                    self.assert_wars({"OTHER": set(self.FAMILY), **{country: {"OTHER"} for country in self.FAMILY}})

    def test_a_master_in_the_attackers_faction_stays_out(self):
        self.game.set_faction("Pact", "TOP", "OTHER")
        self.declare("OTHER", "LOW")
        self.assert_wars({"OTHER": {"MID", "LOW"}, "TOP": set(), "SIDE": set()})

    def test_a_rebel_leaves_with_its_own_puppets(self):
        self.declare("MID", "TOP")
        self.assertEqual((self.countries["MID"]["master"], self.countries["LOW"]["master"]), ("", "MID"))
        self.assert_wars({"TOP": {"MID", "LOW"}, "SIDE": {"MID"}, "MID": {"TOP", "SIDE"}, "LOW": {"TOP"}})

    def test_the_lowest_puppet_rebels_against_the_whole_family(self):
        self.declare("LOW", "MID")
        self.assertEqual((self.countries["LOW"]["master"], self.countries["MID"]["master"]), ("", "TOP"))
        self.assert_wars({"LOW": {"TOP", "MID", "SIDE"}, "TOP": {"LOW"}, "MID": {"LOW"}, "SIDE": {"LOW"}})

    def test_only_a_master_and_its_own_puppet_can_start_a_war_inside_a_family(self):
        linked = {frozenset(pair) for pair in (("TOP", "MID"), ("TOP", "SIDE"), ("MID", "LOW"))}
        for attacker in self.FAMILY:
            forced = SPECTATOR_ACTIONS["WAR"].candidates(self.game, attacker, {*self.FAMILY, "OTHER"})
            self.assertIn("OTHER", forced)
            for target in self.FAMILY:
                if attacker == target:
                    continue
                with self.subTest(attacker=attacker, target=target):
                    self.assertEqual(target in forced, frozenset((attacker, target)) in linked)
                    if target not in forced:
                        self.assertFalse(availability(self.game, attacker, target, "WAR_DECLARATION").allowed)
        self.assertTrue(availability(self.game, "TOP", "MID", "WAR_DECLARATION").allowed)

    def test_guarantees_inside_a_family(self):
        for first, second in (("TOP", "LOW"), ("LOW", "TOP"), ("TOP", "MID"), ("LOW", "MID")):
            self.assertFalse(guarantees.is_eligible(first, second, self.countries)[0])
        # LOW cannot fight TOP while it is still a puppet of TOP's puppet.
        self.assertTrue(guarantees.grant("LOW", "SIDE", self.countries)[0])
        self.assertTrue(guarantees.grant("MID", "SIDE", self.countries)[0])
        self.assertEqual(guarantees.defensive_guarantors("SIDE", "TOP", self.countries), ["MID"])
        self.assertEqual(set(guarantees.defensive_guarantors("SIDE", "OTHER", self.countries)), {"LOW", "MID"})


class DefeatedPuppetTests(unittest.TestCase):
    """A puppet outside a faction keeps its link when it loses its last province."""

    def setUp(self):
        self.game = StubMapScreen(["MASTER", "PUPPET", "ENEMY"], human_players=())
        self.countries, self.map_data = self.game.world.nation_data, self.game.world.map_data
        puppet_actions.assign_puppet(self.map_data, self.countries, "MASTER", "PUPPET")
        self.home = self.game.home_of("PUPPET")
        war_actions.finalize_war(self.map_data, self.countries, "ENEMY", "MASTER")

    def test_a_puppet_that_gets_its_land_back_is_a_puppet_again(self):
        own.conquer_province(self.game, self.home, "ENEMY")
        movement_processor.process_dead_countries(self.game)
        self.assertEqual(queries.get_enemies("ENEMY", self.countries), ["MASTER"])

        war_actions.finalize_neutral(self.countries, "ENEMY", "MASTER")
        own.conquer_province(self.game, self.home, "PUPPET")

        self.assertEqual(self.countries["PUPPET"]["master"], "MASTER")
        self.assertEqual(self.countries["MASTER"]["puppets"], ["PUPPET"])
        war_actions.finalize_war(self.map_data, self.countries, "ENEMY", "MASTER")
        self.assertTrue(queries.are_at_war("ENEMY", "PUPPET", self.countries))

    def _army(self, country, **fields):
        unit = {"unit_id": f"{country}-{fields}", "owner": "PUPPET", "type": "Infantry", "health": 100, **fields}
        self.game.home_of(country).setdefault("units", []).append(unit)
        return unit

    def _release_as_integrated(self):
        self.countries["PUPPET"].update(puppet_type=c.PUPPET_TYPE_INTEGRATED, is_created_integrated_puppet=True,
                                        spawned_territories=[self.home["id"]])

    def test_its_units_go_to_its_master(self):
        for created in (False, True):
            with self.subTest(created=created):
                self.setUp()
                if created:
                    self._release_as_integrated()
                units = [self._army("MASTER"), self._army("ENEMY", volunteer_host="ENEMY")]
                self._defeat()
                self.assertEqual([unit["owner"] for unit in units], ["MASTER", "MASTER"])
                self.assertNotIn("volunteer_host", units[1])
                self.assertIn(units[0], self.game.home_of("MASTER")["units"])

    def test_its_units_go_to_the_nearest_master_that_still_has_land(self):
        self.game._add_country("LOW")
        puppet_actions.assign_puppet(self.map_data, self.countries, "PUPPET", "LOW")
        unit = self._army("MASTER")
        unit["owner"] = "LOW"
        own.conquer_province(self.game, self.game.home_of("LOW"), "ENEMY")
        self._defeat()
        self.assertEqual(unit["owner"], "MASTER")

    def test_its_units_disband_when_no_master_has_land(self):
        self._army("ENEMY")
        own.conquer_province(self.game, self.game.home_of("MASTER"), "ENEMY")
        self._defeat()
        self.assertFalse(any(unit["owner"] != "ENEMY" for tile in self.map_data.values() for unit in tile.get("units", [])))

    def test_an_enemy_does_not_erase_a_released_integrated_puppet(self):
        self._release_as_integrated()
        self._defeat()
        self.assertEqual(self.home["cores"], ["PUPPET"])
        deal_effects.execute(self.game, peace_scope.offered_peace("ENEMY", "MASTER", None, self.countries))
        self.assertEqual(self.home["owner"], "PUPPET")
        self.assertEqual(self.countries["PUPPET"]["master"], "MASTER")

    def test_a_released_country_gets_its_land_back_whoever_was_attacked(self):
        for target in ("MASTER", "RELEASED"):
            with self.subTest(target=target):
                game = StubMapScreen(["MASTER", "CORE", "ENEMY", "SECOND"], human_players=())
                countries, tiles = game.world.nation_data, game.world.map_data
                game.add_province("MASTER")
                land = next(tile for tile in tiles.values() if tile["owner"] == "MASTER" and tile is not game.home_of("MASTER"))
                land["cores"] = ["CORE"]
                plan = puppet_actions.plan_puppet_release(tiles, countries, "MASTER", "CORE", c.PUPPET_TYPE_INTEGRATED, True,
                                                          destination={"action": puppet_actions.RELEASE_CREATE, "country": None})
                released = puppet_actions.apply_puppet_release(tiles, countries, "MASTER", "CORE", game, c.PUPPET_TYPE_INTEGRATED, plan)
                self.assertEqual(land["owner"], released)
                war_actions.finalize_war(tiles, countries, "ENEMY", "MASTER" if target == "MASTER" else released)
                own.conquer_province(game, land, "ENEMY")
                movement_processor.process_dead_countries(game)
                # A later war of the master must not replace the record of this one.
                war_actions.finalize_war(tiles, countries, "SECOND", "MASTER")
                deal_effects.execute(game, peace_scope.offered_peace("ENEMY", "MASTER", None, countries))
                self.assertEqual(land["owner"], released)
                war_actions.finalize_neutral(countries, "SECOND", "MASTER")
                self.assertFalse(countries.get("WAR_PRE_MAPS"))

    def test_its_border_record_ends_with_the_war_that_took_its_land(self):
        self._defeat()
        mine, theirs = peace_scope.deal_sides("ENEMY", "MASTER", self.countries)
        deal_effects.execute(self.game, deal.new(deal.KIND_PEACE, mine, theirs, [deal.tiles_clause("PUPPET", "ENEMY", [self.home["id"]])]))
        self.assertNotIn("PUPPET", self.countries.get("WAR_PRE_MAPS", {}))

    def test_its_master_still_erases_it_and_gets_its_units(self):
        self._release_as_integrated()
        unit = self._army("MASTER")
        own.conquer_province(self.game, self.home, "MASTER")
        movement_processor.process_dead_countries(self.game)
        self.assertNotIn("PUPPET", self.countries)
        self.assertEqual(unit["owner"], "MASTER")

    def test_a_restored_puppet_joins_the_wars_that_its_master_still_fights(self):
        self.game._add_country("SECOND")
        war_actions.finalize_war(self.map_data, self.countries, "SECOND", "MASTER")
        self._defeat()
        self.assertEqual(self.countries["SECOND"]["at_war_with"], ["MASTER"])
        deal_effects.execute(self.game, peace_scope.offered_peace("ENEMY", "MASTER", None, self.countries))
        self.assertEqual(self.countries["PUPPET"]["at_war_with"], ["SECOND"])
        self.assertEqual(self.countries["SECOND"]["at_war_with"], ["MASTER", "PUPPET"])
        self.assertEqual(self.countries["ENEMY"]["at_war_with"], [])

    def test_a_living_puppet_at_peace_does_not_join_when_it_gains_land(self):
        for country in self.countries:
            if isinstance(self.countries[country], dict) and "at_war_with" in self.countries[country]:
                self.countries[country]["at_war_with"] = []
        self.game.set_war("MASTER", "ENEMY")
        own.conquer_province(self.game, self.game.home_of("MASTER"), "PUPPET")
        self.assertEqual(self.countries["PUPPET"]["at_war_with"], [])

    def _defeat(self):
        own.conquer_province(self.game, self.home, "ENEMY")
        self.home["cores"] = ["PUPPET"]
        movement_processor.process_dead_countries(self.game)

    def test_a_white_peace_returns_its_land(self):
        for proposer, target in (("ENEMY", "MASTER"), ("MASTER", "ENEMY")):
            with self.subTest(proposer=proposer):
                self.setUp()
                self._defeat()
                agreement = peace_scope.prepare_offer(proposer, target, {"action": "PEACE_TREATY"}, self.countries)
                deal_effects.execute(self.game, agreement)
                self.assertEqual(self.home["owner"], "PUPPET")
                self.assertEqual(self.countries["PUPPET"]["master"], "MASTER")
                self.assertFalse(any(queries.get_enemies(country, self.countries) for country in ("MASTER", "PUPPET", "ENEMY")))

    def test_a_living_puppet_at_peace_is_not_part_of_the_treaty(self):
        for country in ("MASTER", "ENEMY"):
            self.countries[country]["at_war_with"] = []
        self.countries["PUPPET"]["at_war_with"] = []
        self.game.set_war("MASTER", "ENEMY")
        self.assertEqual(peace_scope.deal_sides("ENEMY", "MASTER", self.countries), (["ENEMY"], ["MASTER"]))
        self._defeat()
        self.assertEqual(peace_scope.deal_sides("ENEMY", "MASTER", self.countries), (["ENEMY"], ["MASTER", "PUPPET"]))

    def test_a_treaty_can_still_take_its_land(self):
        self._defeat()
        mine, theirs = peace_scope.deal_sides("ENEMY", "MASTER", self.countries)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.tiles_clause("PUPPET", "ENEMY", [self.home["id"]])])
        self.assertTrue(peace_scope.has_current_terms(agreement, "ENEMY", "MASTER", self.countries))
        self.assertEqual(deal.validate(agreement, self.map_data, self.countries), [])
        deal_effects.execute(self.game, agreement)
        self.assertEqual(self.home["owner"], "ENEMY")
        self.assertEqual(self.countries["ENEMY"]["at_war_with"], [])

    def test_its_defeat_does_not_void_an_offer_that_was_sent_before(self):
        offer = {"action": "PEACE_TREATY", "parameters": peace_scope.offered_peace("MASTER", "ENEMY", None, self.countries)}
        self._defeat()
        self.assertTrue(peace_scope.has_current_terms(offer["parameters"], "MASTER", "ENEMY", self.countries))

    def test_its_lost_land_counts_in_the_war_score(self):
        self._defeat()
        reading = war_score.between(self.game, "ENEMY", "MASTER")
        self.assertIn("PUPPET", reading["sides"][1])
        self.assertGreater(reading["parts"]["occupation"], 0)

    def test_only_the_wars_of_its_own_master_include_it(self):
        self.game._add_country("OTHER")
        self.game._add_country("FRIEND")
        self._defeat()
        self.game.set_war("OTHER", "ENEMY")
        self.assertEqual(peace_scope.deal_sides("ENEMY", "OTHER", self.countries), (["ENEMY"], ["OTHER"]))
        # A master that is only signing for its side has lost nobody in this war.
        self.game.set_war("FRIEND", "OTHER")
        self.game.set_faction("Pact", "MASTER", "FRIEND")
        self.assertEqual(peace_scope.deal_sides("OTHER", "MASTER", self.countries), (["OTHER"], ["MASTER", "FRIEND"]))

    def test_its_master_can_restore_it_as_another_type(self):
        own.conquer_province(self.game, self.home, "MASTER")
        self.home["cores"] = ["PUPPET"]
        plan = puppet_actions.plan_puppet_release(self.map_data, self.countries, "MASTER", "PUPPET", c.PUPPET_TYPE_INTEGRATED, True)
        self.assertEqual((plan.action, plan.country), (puppet_actions.RELEASE_RESTORE, "PUPPET"))

        puppet_actions.apply_puppet_release(self.map_data, self.countries, "MASTER", "PUPPET", self.game, c.PUPPET_TYPE_INTEGRATED, plan)

        self.assertEqual(self.home["owner"], "PUPPET")
        self.assertEqual(self.countries["PUPPET"]["puppet_type"], c.PUPPET_TYPE_INTEGRATED)
        self.assertEqual(self.countries["MASTER"]["puppets"], ["PUPPET"])


class PuppetLinkRepairTests(unittest.TestCase):
    """The load-time pass, for saves that already hold a broken link."""

    def test_the_master_lists_its_puppet_again(self):
        data = {"Master": country(), "Puppet": country(master="Master", puppet_type=c.PUPPET_TYPE_AUTONOMOUS)}
        for _load in range(2):
            migrations.repair_puppet_links(data)
            self.assertEqual(data["Master"]["puppets"], ["Puppet"])
            self.assertEqual(data["Puppet"]["master"], "Master")

    def test_a_link_that_cannot_exist_is_removed(self):
        for label, data in (("missing master", {"Puppet": country(master="Gone", puppet_type=c.PUPPET_TYPE_AUTONOMOUS)}),
                            ("own master", {"Puppet": country(master="Puppet", puppet_type=c.PUPPET_TYPE_AUTONOMOUS)}),
                            ("cycle", {"Puppet": country(master="Low", puppet_type=c.PUPPET_TYPE_AUTONOMOUS, puppets=["Low"]),
                                       "Low": country(master="Puppet")})):
            with self.subTest(label=label):
                migrations.repair_puppet_links(data)
                self.assertEqual((data["Puppet"]["master"], data["Puppet"]["puppet_type"]), ("", ""))

    def test_a_country_is_not_at_war_with_itself(self):
        data = {"A": country(at_war_with=["A", "B"]), "B": country(at_war_with=["A"])}
        migrations.repair_puppet_links(data)
        self.assertEqual((data["A"]["at_war_with"], data["B"]["at_war_with"]), (["B"], ["A"]))

    def test_every_load_repairs_the_links(self):
        game = StubMapScreen(["Master", "Puppet"], human_players=())
        game.world.nation_data["Puppet"]["master"] = "Master"
        load_map._repair_factions(game, None)
        self.assertEqual(game.world.nation_data["Master"]["puppets"], ["Puppet"])


if __name__ == "__main__":
    unittest.main()

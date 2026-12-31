"""Check shared tables and helpers that several game paths depend on."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from data import queries
from map_logic.ai import ai_movement_paths
from map_logic.diplomacy import action_definitions, ai_reply_handling, diplomacy_messages, proposal_sending
from tests.stub_map_screen import mock_map, map_double


class DiplomaticActionTableTests(unittest.TestCase):
    def test_every_unilateral_action_has_a_send_handler(self):
        # A bilateral action can use the shared announcement. A unilateral action would do nothing.
        self.assertTrue(set(action_definitions.UNILATERAL_ACTIONS) <= set(proposal_sending._SEND_HANDLERS))

    def test_derived_lists_read_the_definition_fields(self):
        fixture = action_definitions.ActionDefinition("bilateral", "reply", None, announcement="Hello.",
                                                      lite_response="KEY", cancelled_by_war=True)
        with patch.dict(action_definitions.ACTION_DEFINITIONS, {"FIXTURE": fixture}):
            self.assertEqual(diplomacy_messages.announcement_for("FIXTURE"), "Hello.")
            self.assertEqual(diplomacy_messages.announcement_for("FIXTURE", "Mine."), "Mine.")

    def test_action_without_an_announcement_names_itself(self):
        self.assertEqual(diplomacy_messages.announcement_for("FIXTURE_ACTION"), "We propose fixture action.")

    def test_an_unhandled_bilateral_action_uses_the_shared_announcement(self):
        send = SimpleNamespace(context=None, country="A", target="B", action="FIXTURE", custom_msg="", wrote_it=False)
        with patch.object(proposal_sending, "send_treaty_message") as announce:
            self.assertFalse(proposal_sending._send_announcement(send))
        announce.assert_called_once_with(None, "A", "B", "FIXTURE", "", llm=False)


class ActionTableTests(unittest.TestCase):
    def test_every_acceptance_effect_belongs_to_a_proposal(self):
        from map_logic.diplomacy import treaty_effects
        self.assertLessEqual(set(treaty_effects._ACCEPTANCE_EFFECTS), set(action_definitions.BILATERAL_ACTIONS))

    def test_every_retaliation_handler_belongs_to_a_defined_action(self):
        self.assertLessEqual(set(ai_reply_handling._RETALIATION_HANDLERS), set(action_definitions.ACTION_DEFINITIONS))

    def test_only_proposals_have_a_proposal_notice(self):
        for action, definition in action_definitions.ACTION_DEFINITIONS.items():
            if definition.proposal_notice:
                self.assertEqual(definition.category, "bilateral", action)


class FastUnitPathTests(unittest.TestCase):
    def setUp(self):
        provinces = {
            1: {"neighbors": [2], "owner": "A"},
            2: {"neighbors": [1, 3, 4], "owner": "Unclaimed"},
            3: {"neighbors": [2, 5], "owner": "Open"},
            4: {"neighbors": [2], "owner": "Closed"},
            5: {"neighbors": [3], "owner": "Open"},
        }
        self.game = map_double(id_to_province=provinces, nation_data={})

    def extend(self, speed, can_push, can_step=True):
        unit = {"speed": speed}
        with patch.object(queries, "is_water_province", return_value=False),                 patch.object(queries, "can_unit_move_step", return_value=can_step):
            return [2] + ai_movement_paths.extend_fast_unit_path(
                self.game, unit, 2, 1, False, set(), lambda tile: tile, can_push)

    def test_slow_units_keep_their_first_step(self):
        self.assertEqual(self.extend(1, lambda owner: True), [2])

    def test_each_extra_step_follows_the_callers_rule(self):
        self.assertEqual(self.extend(3, lambda owner: owner == "Open"), [2, 3, 5])

    def test_path_stops_when_no_tile_passes(self):
        self.assertEqual(self.extend(3, lambda owner: False), [2])

    def test_path_stops_where_the_movement_rules_refuse_a_step(self):
        """The order owner checks every step, so the planner must too."""
        self.assertEqual(self.extend(3, lambda owner: True, can_step=False), [2])


class TilesInReachTests(unittest.TestCase):
    def test_counts_steps_and_respects_the_limit_and_the_closed_tiles(self):
        # 1-2-3-4 with a shortcut 1-5-4. Tile 9 is a neighbor that the map does not hold.
        neighbors = {1: [2, 5], 2: [1, 3], 3: [2, 4], 4: [3, 5, 9], 5: [1, 4]}.get
        self.assertEqual(dict(queries.tiles_in_reach([1], neighbors)), {1: 0, 2: 1, 5: 1, 3: 2, 4: 2, 9: 3})
        self.assertEqual(dict(queries.tiles_in_reach([1], neighbors, 1)), {1: 0, 2: 1, 5: 1})
        self.assertEqual(dict(queries.tiles_in_reach([1], neighbors, 0)), {1: 0})
        self.assertEqual(dict(queries.tiles_in_reach([1], neighbors, can_enter={2, 3, 4}.__contains__)), {1: 0, 2: 1, 3: 2, 4: 3})
        self.assertEqual(dict(queries.tiles_in_reach([1, 4], neighbors, 1)), {1: 0, 4: 0, 2: 1, 5: 1, 3: 1, 9: 1})


class RealtimeMapEntryTests(unittest.TestCase):
    def setUp(self):
        from tests import app_harness
        app_harness.boot()
        global map_launch
        from screens.game import map_launch
        self.session = SimpleNamespace(players={"p1": SimpleNamespace(country_id="A"), "p2": SimpleNamespace(country_id=None),
                                                "p3": SimpleNamespace(country_id="B")})
        self.board = mock_map(selection_mode=True, pending_selection="X", show_player_ready_screen=True)
        self.controller = SimpleNamespace(states={})

    def enter(self, after_layers=None):
        with patch("screens.game.map_buttons.render_buttons") as render:
            map_launch.enter_realtime_map(self.controller, self.board, self.session, "p1", "A", after_layers)
        render.assert_called_once_with(self.board)

    def test_entry_skips_country_selection_and_binds_the_player(self):
        self.enter()
        self.assertFalse(self.board.session.selection_mode)
        self.assertIsNone(self.board.pending_selection)
        self.assertFalse(self.board.show_player_ready_screen)
        self.assertTrue(self.board.session.is_realtime)
        self.assertIs(self.board.realtime_session, self.session)
        self.assertEqual((self.board.realtime_player_id, self.board.session.player_country), ("p1", "A"))
        self.assertEqual(self.board.session.active_players, ["A", "B"])
        self.board.set_play_view_defaults.assert_called_once_with()
        self.board.refresh_map_layers.assert_called_once_with("relations", "faction_territories", "fog")
        self.assertIs(self.controller.states["MAP"], self.board)

    def test_snapshot_applies_after_the_layers_and_before_the_board_becomes_active(self):
        order = []
        self.board.refresh_map_layers.side_effect = lambda *_layers: order.append("layers")

        def snapshot():
            order.append("snapshot")
            self.assertNotIn("MAP", self.controller.states)
        self.enter(snapshot)
        self.assertEqual(order, ["layers", "snapshot"])

    def test_initial_snapshot_records_its_turn_and_phase(self):
        view = SimpleNamespace(snapshot={"state": 1}, turn_number=7, phase="TURN")
        with patch("data.multiplayer.realtime.session.apply_authoritative_snapshot") as apply_snapshot:
            map_launch.apply_initial_snapshot(self.board, view)
        apply_snapshot.assert_called_once_with(self.board, view.snapshot)
        self.assertEqual((self.board._realtime_snapshot_turn, self.board._realtime_snapshot_phase), (7, "TURN"))


if __name__ == "__main__":
    unittest.main()

"""Turn progress distinguishes pending, unused, and completed AI workloads."""

import asyncio
from contextlib import ExitStack, nullcontext
import gc
import random
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

from data import platform
from data.session_state import REALTIME, TOURNAMENT
from data.state_access import BackendState
from map_logic.actions.player_actions import PlayerActionError
from map_logic.ai import (
    ai_air_orders, ai_front_guard, ai_letters, ai_movement, ai_movement_paths, ai_redeployment, ai_settings, ai_unit_maintenance)
from map_logic.system32 import turn_manager, turn_processor
from screens.game import map as map_module, map_input
from screens.game.map import Map
from ui.panels import turn_progress


class LocalEndTurnCheckTests(unittest.TestCase):
    """Ending a local turn uses the draft validator that multiplayer submissions use."""

    def context(self, **session):
        errors = []
        self.enterContext(mock.patch.object(turn_manager.dialogs, "show_error",
                                            side_effect=lambda _title, message, *_args, **_kwargs: errors.append(message)))
        context = BackendState()
        context.world.nation_data["A"] = {"materials": 0, "manpower": 0, "fuel": 0, "research": {}, "at_war_with": []}
        context.world.nation_data["The Rot"] = dict(context.world.nation_data["A"])
        province = {"id": 1, "json_key": "1", "owner": "A", "cores": ["A"], "neighbors": [],
                    "units": [], "building_queue": [], "unit_queue": [], "buildings": []}
        context.world.map_data["1"] = province
        context.world.id_to_province[1] = province
        context.session.player_country = "A"
        for name, value in session.items():
            setattr(context.session, name, value)
        return context, errors

    def end_turn(self, context, *, rejection=None):
        validate = mock.patch.object(turn_manager.PlayerActions, "validate_draft",
                                     side_effect=rejection, autospec=True)
        with validate as check, mock.patch.object(turn_manager, "trigger_ai_thread") as trigger:
            turn_manager.advance_time(context)
        return check, trigger

    def test_a_rejected_local_draft_keeps_the_turn_open(self):
        context, errors = self.context()
        check, trigger = self.end_turn(context, rejection=PlayerActionError("Fixture refusal."))
        check.assert_called_once()
        trigger.assert_not_called()
        self.assertEqual(errors, ["Fixture refusal."])

    def test_a_valid_local_draft_ends_the_turn(self):
        context, errors = self.context()
        with mock.patch.object(turn_manager, "trigger_ai_thread") as trigger:
            turn_manager.advance_time(context)
        trigger.assert_called_once_with(context)
        self.assertEqual(errors, [])

    def test_an_idle_unit_with_an_empty_order_does_not_block_a_move(self):
        context, errors = self.context()
        origin = context.world.id_to_province[1]
        destination = dict(origin, id=2, json_key="2", neighbors=[1], units=[])
        context.world.map_data["2"] = destination
        context.world.id_to_province[2] = destination
        origin["neighbors"] = [2]
        idle = {"unit_id": "idle", "owner": "A", "type": "Fixture Infantry", "order": {}}
        moving = {"unit_id": "moving", "owner": "A", "type": "Fixture Infantry", "order": {"type": "MOVE", "path": [2]}}
        origin["units"] = [idle, moving]

        with mock.patch.object(turn_manager, "trigger_ai_thread") as trigger:
            turn_manager.advance_time(context)

        trigger.assert_called_once_with(context)
        self.assertEqual(errors, [])
        self.assertEqual(moving["order"], {"type": "MOVE", "path": [2]})

    def test_a_claim_or_core_can_be_revoked_whoever_owns_the_province(self):
        for owner in ("A", "B"):
            for claims, cores, allowed in (([2], [], True), ([], ["A"], True), ([], [], False)):
                with self.subTest(owner=owner, claims=claims, cores=cores):
                    context, errors = self.context()
                    target = dict(context.world.id_to_province[1], id=2, json_key="2", owner=owner, cores=cores)
                    context.world.map_data["2"] = target
                    context.world.id_to_province[2] = target
                    context.world.nation_data["B"] = dict(context.world.nation_data["A"])
                    context.world.nation_data["A"].update(claims=claims, revoke_queue=[{"prov_id": 2, "turns_left": 1}])

                    with mock.patch.object(turn_manager, "trigger_ai_thread") as trigger:
                        turn_manager.advance_time(context)

                    self.assertEqual(trigger.called, allowed)
                    self.assertEqual(len(errors), 0 if allowed else 1)

    def test_an_illegal_route_names_its_units_and_province(self):
        for names, subject, ending in (
                (["1st Fixture"], "1st Fixture", "its path."),
                (["1st Fixture", "2nd Fixture"], "1st Fixture and 1 other unit", "their paths."),
                (["1st Fixture", "2nd Fixture", "3rd Fixture"], "1st Fixture and 2 other units", "their paths.")):
            with self.subTest(names=names):
                context, errors = self.context()
                origin = context.world.id_to_province[1]
                unreachable = dict(origin, id=2, json_key="2", units=[])
                context.world.map_data["2"] = unreachable
                context.world.id_to_province[2] = unreachable
                origin["units"] = [
                    {"unit_id": name, "custom_name": name, "owner": "A", "type": "Fixture Infantry",
                     "order": {"type": "MOVE", "path": [2]}} for name in names]

                with mock.patch.object(turn_manager, "trigger_ai_thread") as trigger:
                    turn_manager.advance_time(context)

                trigger.assert_not_called()
                self.assertEqual(len(errors), 1)
                self.assertIn(f"{subject} in Province 1 ", errors[0])
                self.assertTrue(errors[0].endswith(ending))

    def test_a_refused_province_order_offers_to_go_to_its_province(self):
        refused_unit = {"unit_id": "invalid", "owner": "A", "type": "Fixture Infantry", "order": {"type": "Fixture"}}
        for change in ({"units": [refused_unit]}, {"building_queue": ["invalid"]}):
            with self.subTest(change=change):
                context, _errors = self.context()
                province = context.world.id_to_province[1]
                province.update(change)
                self.assertFalse(turn_manager.local_orders_are_valid(context))
                args, kwargs = turn_manager.dialogs.show_error.call_args
                self.assertTrue(kwargs["action_label"])
                on_result = args[2]
                with (mock.patch.object(map_input, "select_province") as select,
                      mock.patch.object(turn_manager.sound_effects, "play_ui_sound") as sound):
                    on_result(None)
                    select.assert_not_called()
                    sound.assert_not_called()
                    on_result(True)
                    select.assert_called_once_with(context, province)
                    sound.assert_called_once()

    def test_a_refusal_without_a_province_has_no_go_to_button(self):
        context, _errors = self.context()
        self.end_turn(context, rejection=PlayerActionError("Fixture refusal."))
        self.assertNotIn("action_label", turn_manager.dialogs.show_error.call_args.kwargs)

    def test_a_nonempty_order_still_requires_a_valid_type(self):
        for order in ({"path": [2]}, {"type": []}):
            with self.subTest(order=order):
                context, errors = self.context()
                context.world.id_to_province[1]["units"] = [
                    {"unit_id": "invalid", "owner": "A", "type": "Fixture Infantry", "order": order}]

                with mock.patch.object(turn_manager, "trigger_ai_thread") as trigger:
                    turn_manager.advance_time(context)

                trigger.assert_not_called()
                self.assertTrue(errors)

    def test_networked_tactical_and_countryless_turns_skip_the_local_check(self):
        for session in ({"mode": TOURNAMENT}, {"mode": REALTIME}, {"tactical_mode": True},
                        {"player_country": "Spectator"}, {"player_country": "The Rot"}):
            with self.subTest(session=session):
                context, _errors = self.context(**session)
                check, trigger = self.end_turn(context, rejection=PlayerActionError("Fixture refusal."))
                check.assert_not_called()
                trigger.assert_called_once_with(context)


class ProgressValuesTests(unittest.TestCase):
    def test_unknown_workload_remains_calculating(self):
        self.assertEqual(turn_progress.turn_progress_values(0, -1), (0.0, "Calculating..."))

    def test_no_work_is_complete_and_not_applicable(self):
        self.assertEqual(turn_progress.turn_progress_values(0, 0), (1.0, "N/A"))

    def test_known_workload_uses_its_actual_completion_count(self):
        self.assertEqual(turn_progress.turn_progress_values(2, 5), (0.4, "2/5"))


class TurnCounterTests(unittest.TestCase):
    def trigger(self, *, disabled=False, mode="OFF", countries=("A", "B"), map_mode="POLITICAL"):
        context = Map.__new__(Map)
        context.map_mode = map_mode
        context.world.scenario_settings = {"ai_disabled": disabled}
        context.draw = mock.Mock()
        for phase in ("letters", "proactive_tasks", "proactive_llm_tasks", "responsive_tasks", "movement_tasks"):
            context.session.progress[phase].total = 9
            context.session.progress[phase].completed = 8
        with mock.patch.object(turn_processor.queries, "get_active_ai_countries", return_value=list(countries)), \
                mock.patch.object(ai_settings, "get_ai_mode", return_value=mode), \
                mock.patch.object(turn_manager.ai_handler, "FORCE_SKIP", True), \
                mock.patch.object(turn_manager.ai_handler, "CURRENT_TURN_ID", 0), \
                mock.patch.object(turn_manager.pygame.display, "get_surface"), \
                mock.patch.object(turn_manager.pygame.display, "flip"), \
                mock.patch.object(turn_manager, "start_turn_worker") as background:
            turn_manager.trigger_ai_thread(context)
        background.assert_called_once_with(context, turn_manager.run_ai_processing_thread, context)
        return context

    def test_model_off_leaves_rule_based_work_active(self):
        context = self.trigger()
        self.assertEqual(context.session.progress["proactive_tasks"].total, 2)
        self.assertEqual(context.session.progress["movement_tasks"].total, 2)
        for phase in ("letters", "proactive_llm_tasks", "responsive_tasks"):
            self.assertEqual(context.session.progress[phase].total, 0)
            self.assertEqual(context.session.progress[phase].completed, 0)

    def test_enabled_model_workloads_remain_pending_until_prepared(self):
        context = self.trigger(mode="FIXTURE_PROVIDER")
        for phase in ("letters", "proactive_llm_tasks", "responsive_tasks"):
            self.assertEqual(context.session.progress[phase].total, -1)
            self.assertEqual(context.session.progress[phase].completed, 0)

    def test_disabled_ai_and_empty_ai_rosters_have_no_pending_work(self):
        for settings in ({"disabled": True}, {"countries": ()}):
            with self.subTest(settings=settings):
                context = self.trigger(mode="FIXTURE_PROVIDER", **settings)
                for phase in ("letters", "proactive_tasks", "proactive_llm_tasks", "responsive_tasks", "movement_tasks"):
                    self.assertEqual(context.session.progress[phase].total, 0)
                    self.assertEqual(context.session.progress[phase].completed, 0)

    def test_refresh_work_counts_only_the_layers_that_a_turn_redraws(self):
        # Three or four layers on screen, fog, and country labels.
        for map_mode, expected in (("POLITICAL", 5), ("RELATIONS", 6)):
            with self.subTest(map_mode=map_mode):
                refresh = self.trigger(map_mode=map_mode).session.progress["refresh_tasks"]
                self.assertEqual((refresh.completed, refresh.total), (0, expected))

    def test_only_the_desktop_progress_display_lowers_the_frame_rate(self):
        slow = map_module.TURN_PROGRESS_FPS
        for thinking, resolving, web, model_work, expected in (
                (False, False, False, 0, None), (True, False, False, 0, slow), (False, True, False, 0, slow),
                (True, False, True, 0, None), (False, True, True, 0, None), (True, False, False, 3, None)):
            with self.subTest(thinking=thinking, resolving=resolving, web=web, model_work=model_work), \
                    mock.patch("screens.game.map.IS_WEB", web):
                game = Map.__new__(Map)
                game.session.ai_is_thinking = thinking
                game.session.is_refreshing = resolving
                game.session.progress["letters"].total = model_work
                self.assertEqual(game.frame_rate_limit, expected)

    def test_multi_turn_setup_counts_ai_without_advancing_random_state(self):
        context = BackendState()
        for country in ("A", "B", "C"):
            context.world.nation_data[country] = {"is_playable": True}
            context.world.map_data[country] = {"owner": country}
        context.session.active_players = ["A"]
        with mock.patch.object(ai_settings, "get_ai_mode", return_value="FIXTURE_PROVIDER"):
            for disabled, expected in ((False, 2), (True, 0)):
                with self.subTest(disabled=disabled):
                    context.world.scenario_settings = {"ai_disabled": disabled}
                    random_before = random.getstate()
                    turn_processor.initialize_ai_progress(context, multi_turn=True)
                    self.assertEqual(random.getstate(), random_before)
                    for phase in ("proactive_tasks", "movement_tasks"):
                        progress = context.session.progress[phase]
                        self.assertEqual((progress.completed, progress.total), (0, expected))
                    for phase in ("letters", "proactive_llm_tasks", "responsive_tasks"):
                        progress = context.session.progress[phase]
                        self.assertEqual((progress.completed, progress.total), (0, 0))

    def test_direct_disabled_ai_turn_clears_previous_movement_and_model_work(self):
        context = BackendState()
        context.world.scenario_settings = {"ai_disabled": True}
        for phase in ("letters", "movement_tasks", "responsive_tasks"):
            context.session.progress[phase].total = -1
            context.session.progress[phase].completed = 4
        with mock.patch.object(turn_processor.ai_llm_runner, "begin_turn"), \
                mock.patch.object(turn_processor.scripted_events, "process_scripted_events"), \
                mock.patch.object(turn_processor.diplomacy_processor, "process_diplomacy_turn"), \
                mock.patch.object(turn_processor.ai_movement, "process_ai_unit_orders") as movement:
            asyncio.run(turn_processor.prepare_turn(context))
        movement.assert_not_called()
        for phase in ("letters", "movement_tasks", "responsive_tasks"):
            self.assertEqual(context.session.progress[phase].total, 0)
            self.assertEqual(context.session.progress[phase].completed, 0)

    def test_model_off_letters_clear_previous_counts(self):
        context = BackendState()
        context.session.progress["letters"].total, context.session.progress["letters"].completed = 3, 2
        with mock.patch.object(ai_settings, "get_ai_mode", return_value="OFF"):
            asyncio.run(ai_letters.process_letters(context))
        self.assertEqual((context.session.progress["letters"].completed, context.session.progress["letters"].total), (0, 0))

    def test_no_letter_writers_clear_the_pending_total(self):
        context = BackendState()
        context.session.progress["letters"].total = -1
        with mock.patch.object(ai_settings, "get_ai_mode", return_value="FIXTURE_PROVIDER"), \
                mock.patch.object(ai_letters.ai_world, "for_screen"), \
                mock.patch.object(ai_letters.queries, "get_living_countries", return_value={"A", "B"}), \
                mock.patch.object(ai_letters.queries, "get_active_ai_countries", return_value=["A", "B"]), \
                mock.patch.object(ai_letters.ai_evaluation, "llm_enabled_for", return_value=None):
            asyncio.run(ai_letters.process_letters(context))
        self.assertEqual((context.session.progress["letters"].completed, context.session.progress["letters"].total), (0, 0))


class TurnExitTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_exit_cancels_preparation_resolution_and_multiple_turns(self):
        for phase in ("prepare", "resolve", "multiple"):
            with self.subTest(phase=phase):
                game = Map.__new__(Map)
                game.btn_exit_to_menu = mock.Mock()
                game.change_state = mock.Mock()
                entered = asyncio.Event()
                cleaned_up = asyncio.Event()

                async def processing(_context):
                    entered.set()
                    try:
                        await asyncio.Future()
                    finally:
                        cleaned_up.set()

                with mock.patch.object(platform, "IS_WEB", True), \
                        mock.patch.object(turn_manager.ai_handler, "abort_active_requests") as abort, \
                        mock.patch.object(turn_manager.ai_handler, "FORCE_SKIP", False), \
                        mock.patch.object(turn_manager.ai_handler, "CURRENT_TURN_ID", 0), \
                        mock.patch("screens.game.map.sound_effects.play_ui_sound"), \
                        mock.patch.object(turn_processor, "prepare_turn", side_effect=processing) as prepare, \
                        mock.patch.object(turn_processor, "resolve_turn_logic", side_effect=processing) as resolve:
                    if phase == "prepare":
                        process, args = turn_manager.run_ai_processing_thread, (game,)
                    elif phase == "resolve":
                        process, args = turn_manager._resolve_turn_and_refresh, (game,)
                    else:
                        process, args = game._run_multi_turn_thread, (3,)
                    turn_manager.start_turn_worker(game, process, *args)
                    await asyncio.wait_for(entered.wait(), timeout=2)
                    game.confirm_exit()
                    game.update()
                    game.change_state.assert_not_called()
                    await asyncio.wait_for(cleaned_up.wait(), timeout=2)
                    game.update()
                    abort.assert_called_once()
                    game.change_state.assert_called_once_with("MENU")
                    self.assertFalse(game.session.turn_worker_running)
                    self.assertFalse(game.session.ai_processing_complete)
                    self.assertFalse(game.session.multi_turn_processing_complete)
                    self.assertIsNone(game.session.thread_error)
                    self.assertEqual(game.session.progress["multi_turns"].completed, 0)
                    (resolve if phase != "resolve" else prepare).assert_not_called()

    async def test_exit_stops_desktop_turn_before_the_next_step(self):
        context = BackendState()
        entered = threading.Event()
        later_step = mock.Mock()

        async def processing():
            entered.set()
            await asyncio.Future()
            later_step()

        with mock.patch.object(platform, "IS_WEB", False), \
                mock.patch.object(turn_manager.ai_handler, "abort_active_requests"), \
                mock.patch.object(turn_manager.ai_handler, "FORCE_SKIP", False), \
                mock.patch.object(turn_manager.ai_handler, "CURRENT_TURN_ID", 0):
            turn_manager.start_turn_worker(context, processing)
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            self.assertTrue(turn_manager.stop_turn_for_exit(context))

            async def wait_for_worker():
                while context.session.turn_worker_running:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(wait_for_worker(), timeout=2)
        later_step.assert_not_called()


class GarbageCollectionPauseTests(unittest.TestCase):
    def test_collection_resumes_after_success_failure_and_cancellation(self):
        self.addCleanup(gc.unfreeze)
        self.assertTrue(gc.isenabled())
        for phase, body in (("prepare_turn", "_prepare_turn"), ("resolve_turn_logic", "_resolve_turn_logic")):
            for error in (None, ValueError("fixture error"), asyncio.CancelledError()):
                with self.subTest(phase=phase, error=error):
                    enabled = []

                    async def work(_context):
                        enabled.append(gc.isenabled())
                        if error is not None:
                            raise error

                    with mock.patch.object(turn_processor, body, new=work):
                        with self.assertRaises(type(error)) if error is not None else nullcontext():
                            asyncio.run(getattr(turn_processor, phase)(BackendState()))
                    self.assertEqual(enabled, [False])
                    self.assertTrue(gc.isenabled())

    def test_later_sweeps_skip_what_a_phase_leaves_but_not_its_garbage(self):
        class Node:
            pass

        self.addCleanup(gc.unfreeze)
        kept = Node()
        kept.itself = kept
        dropped = []

        async def work(_context):
            node = Node()
            node.itself = node
            dropped.append(weakref.ref(node))

        with mock.patch.object(turn_processor, "_prepare_turn", new=work):
            asyncio.run(turn_processor.prepare_turn(BackendState()))
        self.assertIsNone(dropped[0]())
        self.assertFalse(any(item is kept for item in gc.get_objects()))
        gc.unfreeze()
        self.assertTrue(any(item is kept for item in gc.get_objects()))


class MultiTurnProgressTests(unittest.TestCase):
    def test_counter_advances_after_success_and_abort_finishes_the_current_turn(self):
        for stop, expected in (("finish", 3), ("abort", 2), ("failure", 1)):
            with self.subTest(stop=stop):
                context = BackendState()
                progress = context.session.progress["multi_turns"]
                progress.total = 3
                counts_during_resolution = []

                async def resolve(state):
                    counts_during_resolution.append(progress.completed)
                    if progress.completed == 1:
                        if stop == "failure":
                            raise ValueError("fixture error")
                        if stop == "abort":
                            state.session.multi_turn_abort_requested = True

                with mock.patch.object(turn_processor, "prepare_turn"), \
                        mock.patch.object(turn_processor, "resolve_turn_logic", side_effect=resolve), \
                        mock.patch.object(turn_manager.ai_handler, "FORCE_SKIP", False):
                    asyncio.run(Map._run_multi_turn_thread(context, 3))

                self.assertEqual(progress.completed, expected)
                self.assertEqual(progress.total, 2 if stop == "abort" else 3)
                self.assertEqual(counts_during_resolution, [0, 1, 2] if stop == "finish" else [0, 1])
                self.assertEqual(bool(context.session.thread_error), stop == "failure")
                self.assertTrue(context.session.multi_turn_processing_complete)

    def test_history_keeps_the_same_last_two_turns_of_a_batch(self):
        context = BackendState()
        context.session.player_country = "A"
        progress = context.session.progress["multi_turns"]
        progress.total = 4
        recorded = []

        def snapshot(state):
            recorded.append(state.world.time_manager.total_turns)

        with mock.patch.object(turn_processor, "prepare_turn"), \
                mock.patch.object(turn_processor, "snapshot_history", side_effect=snapshot), \
                mock.patch.object(turn_processor.c, "RECORD_HISTORY", True), \
                mock.patch.object(turn_manager.save_map, "autosave") as autosave, \
                mock.patch.object(turn_manager.ai_handler, "FORCE_SKIP", False):
            asyncio.run(Map._run_multi_turn_thread(context, 4))
        autosave.assert_awaited_once_with(context)

        self.assertFalse(context.session.thread_error)
        self.assertEqual(recorded, [3, 4])


class MovementCounterTests(unittest.TestCase):
    def plan(self, *, fail=False, countries=("Empty", "Air", "Ground")):
        context = BackendState()
        air, ground = {"kind": "air"}, {"kind": "ground"}
        air_base, ground_base = {"units": [air]}, {"units": [ground]}
        units = {"Empty": [], "Air": [(air, air_base)], "Ground": [(ground, ground_base)]}
        provinces = {name: [] for name in countries}
        seen, cleanup = [], []

        def assign_air(_context, country, _units, **_kwargs):
            seen.append((country, context.session.progress["movement_tasks"].completed, context.session.progress["movement_tasks"].total))
            if fail:
                raise ValueError("Fixture planning failure")

        replacements = {
            (ai_movement_paths, "build_shared_pathing_caches"): (set(), set(), {}),
            (ai_movement, "_reset_orders_and_collect_units"): (units, provinces),
            (ai_movement, "_gather_enemies"): [], (ai_movement_paths, "compute_unsafe_waters"): {},
            (ai_movement, "_discover_borders_and_targets"): {"all_enemy_coasts": [], "enemy_coastal_waters": [],
                                                             "enemy_targets": set(), "unclaimed_targets": set(), "coastal_approaches": {}, "naval_approaches": {}},
            (ai_movement, "_track_battles_and_convoys"): {"active_battles": set(), "lost_battles": set()},
            (ai_movement, "_build_target_assignments"): {"target_destinations": [], "naval_destinations": []},
            (ai_unit_maintenance, "repair_havens"): {},
        }
        with ExitStack() as patches:
            for (module, name), value in replacements.items():
                patches.enter_context(mock.patch.object(module, name, return_value=value))
            patches.enter_context(mock.patch.object(ai_air_orders, "assign_air_orders", side_effect=assign_air))
            for module, step in ((ai_unit_maintenance, "assign_maintenance_orders"), (ai_front_guard, "FrontGuard"),
                                 (ai_front_guard, "fall_back"), (ai_front_guard, "request_front_guards"),
                                 (ai_redeployment, "Crossings"), (ai_redeployment, "Redeployment")):
                patches.enter_context(mock.patch.object(module, step))
            patches.enter_context(mock.patch.object(ai_movement, "_cancel_opposing_transitions",
                side_effect=lambda *args: cleanup.append(context.session.progress["movement_tasks"].completed)))
            patches.enter_context(mock.patch.object(ai_movement.queries, "get_active_ai_countries", return_value=list(countries)))
            patches.enter_context(mock.patch.object(ai_movement.queries, "get_all_friendly_countries", return_value=set()))
            patches.enter_context(mock.patch.object(ai_movement.queries, "is_air_unit", side_effect=lambda unit, **kw: unit["kind"] == "air"))
            patches.enter_context(mock.patch.object(ai_movement.queries, "is_air_transport", return_value=False))
            patches.enter_context(mock.patch.object(ai_movement.ai_world, "for_screen",
                return_value=SimpleNamespace(land_entry_ids=lambda country: set(), visible_provinces=lambda country: None,
                                             predicted_orders=lambda country: (), provs_by_owner={}, units_by_owner={})))
            if fail:
                with self.assertRaises(ValueError):
                    ai_movement._generate_unit_orders(context)
            else:
                ai_movement._generate_unit_orders(context)
        return context, seen, cleanup

    def test_no_order_and_air_only_passes_advance_country_progress(self):
        context, seen, cleanup = self.plan()
        self.assertEqual(seen, [("Air", 1, 3), ("Ground", 2, 3)])
        self.assertEqual(cleanup, [2])
        self.assertEqual((context.session.progress["movement_tasks"].completed, context.session.progress["movement_tasks"].total), (3, 3))

    def test_failed_country_is_not_counted_as_complete(self):
        context, seen, cleanup = self.plan(fail=True)
        self.assertEqual((context.session.progress["movement_tasks"].completed, context.session.progress["movement_tasks"].total), (1, 3))
        self.assertEqual(cleanup, [])

    def test_empty_roster_has_no_movement_work(self):
        context, seen, cleanup = self.plan(countries=())
        self.assertEqual((context.session.progress["movement_tasks"].completed, context.session.progress["movement_tasks"].total), (0, 0))
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()

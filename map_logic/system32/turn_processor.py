from data.session_state import TURN_PHASES
from data.state_access import world_for, session_for
import asyncio
import gc
from contextlib import contextmanager

import modding
from map_logic.diplomacy import diplomacy_processor, diplomacy_upkeep, puppet_actions, treaty_effects
from map_logic.ai import (ai_movement, ai_research, ai_construction, ai_diplomacy, ai_letters,
                          scripted_events, ai_settings, ai_llm_runner, ai_world, automation_logic)
from map_logic.system32 import (
    combat_processor,
    movement_processor,
    economy_processor,
    research_processor,
)
from map_logic import focus_trees, politics
import data.constants as c
from data import queries

from map_logic.system32 import unit_events, air_processor


def _reset_ai_progress(session_state, ai_total, model_total):
    totals = {"proactive_tasks": ai_total, "movement_tasks": ai_total,
              "letters": model_total, "proactive_llm_tasks": model_total,
              "responsive_tasks": model_total}
    for phase, total in totals.items():
        session_state.progress[phase].total = total
        session_state.progress[phase].completed = 0


def initialize_ai_progress(context, *, multi_turn=False):
    """Set known workloads and reset counts before preparing a turn."""
    world_state = world_for(context)
    ai_disabled = queries.get_scenario_flag(
        "ai_disabled", c.DEFAULT_AI_DISABLED, world_state.scenario_settings)
    # Normal turn setup has always shuffled here. Counting for multi-turn
    # progress must leave the existing simulation's random sequence alone.
    ai_total = len(queries.get_active_ai_nations(context, randomize=not multi_turn))
    if ai_disabled:
        ai_total = 0
    model_total = -1 if ai_total and not multi_turn and ai_settings.get_ai_mode() != "OFF" else 0
    _reset_ai_progress(session_for(context), ai_total, model_total)


async def turn_checkpoint(context):
    """Give the render loop time and stop a turn whose game is closing."""
    await asyncio.sleep(0)
    if session_for(context).turn_exit_requested:
        raise asyncio.CancelledError


@contextmanager
def _paused_garbage_collection():
    """Skip cyclic garbage sweeps during one turn phase.

    A phase allocates enough to start many sweeps over the whole world, and each
    one finds almost nothing to free. Collection resumes after every phase, so a
    batch of turns does not keep adding memory.

    One sweep over a long game's history stops the game for most of a second.
    So each phase ends with a sweep, and then later sweeps skip the objects that
    are left. Reference counting still frees those objects. Only a cycle that
    breaks away later stays in memory, until Controller.release_map.
    """
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.collect()
            gc.freeze()
            gc.enable()


async def prepare_turn(context):
    """Phase 1: Calculate diplomacy and generate AI movement paths.

    Yields at phase boundaries so run_background
    (data/platform.py) can interleave this with the main render loop -- on
    web that's what actually lets the loading bar animate and keeps the
    browser tab/audio scheduling alive instead of freezing for the whole
    turn; on desktop it's a no-op since this runs on its own thread/loop.
    """
    with _paused_garbage_collection():
        await _prepare_turn(context)


async def _prepare_turn(context):
    world_state = world_for(context)
    session_state = session_for(context)
    session_state.releases_this_turn = {}
    modding.emit("turn_started", context)
    print("\n" + "="*40)
    print("--- [PHASE 1] AI PREPARATION START ---")

    # The turn's model time starts running here, once, and the three phases
    # below draw shares from the same clock. They used to ask for the budget
    # separately, each measuring it from its own start, so `45` bought 135.
    ai_llm_runner.begin_turn(context)

    # --- NEW: Check if AI is turned off ---
    ai_disabled = queries.get_scenario_flag("ai_disabled", c.DEFAULT_AI_DISABLED, world_state.scenario_settings)


    if not ai_disabled:
        # --- TACTICAL HIDE ---
        # Mask the player unit so the AI handler doesn't touch it during ANY phase
        is_tactical = session_state.tactical_mode and session_state.player_unit
        if is_tactical:
            session_state.player_unit["owner"] = "TACTICAL_HIDDEN"

        # One sweep of the map answers the border/strength/relation questions
        # every AI pass below would otherwise re-derive per nation, per target.
        # Built after the tactical hide so the masked unit is excluded from
        # strength exactly as it is from every other AI query, and torn down in
        # the finally so nothing can read a stale one next turn.
        director = None
        try:
            context.ai_world = ai_world.build(context)
            await turn_checkpoint(context)
            # --- Letters ---
            # Before the proactive pass, so each nation decides what to propose
            # with this turn's letters read and its notebook up to date.
            session_state.loading_status_text = f"{TURN_PHASES['letters']}..."
            await ai_letters.process_letters(context)
            await turn_checkpoint(context)

            # --- Basic Proactive AI & Grand Strategy ---
            print("[SYSTEM] Running Proactive AI...")
            ai_diplomacy.process_basic_proactive_ai(context)
            await turn_checkpoint(context)

            # The director's menus are complete now. Its requests wait on the
            # model while research, economy and movement run, and its answers
            # are recorded and carried out after movement, as before.
            director = ai_diplomacy.start_proactive_llm_tasks(context)

            session_state.loading_status_text = "Running AI Research..."
            print("[SYSTEM] Running AI Research...")
            ai_research.process_ai_research(context)
            focus_trees.queue_ai_focuses(context)
            await turn_checkpoint(context)

            session_state.loading_status_text = "Running AI Economy & Construction..."
            print("[SYSTEM] Running AI Economy & Construction...")
            ai_construction.process_ai_economy_decisions(context, prioritize_naval_repairs=True)
            await turn_checkpoint(context)

            session_state.loading_status_text = f"{TURN_PHASES['movement_tasks']}..."
            print("[SYSTEM] Generating AI Movement Orders...")

            ai_movement.process_ai_unit_orders(context)
            await turn_checkpoint(context)

            session_state.loading_status_text = f"{TURN_PHASES['proactive_llm_tasks']}..."
            print("[SYSTEM] Drafting Proactive Responses...")
            await ai_diplomacy.finish_proactive_llm_tasks(context, director)
            director = None
            await turn_checkpoint(context)
        finally:
            # A pass that raised before the director's answers were collected
            # must not leave its requests running.
            if director is not None:
                director.close()
            # --- TACTICAL RESTORE ---
            # In a finally because an AI pass that raises used to leave the
            # player's own unit owned by TACTICAL_HIDDEN for the rest of the game.
            if is_tactical:
                session_state.player_unit["owner"] = session_state.player_country

            # Every AI pass is done. Scripted events below can hand provinces
            # between nations, which would make the cached fronts and strengths
            # wrong, so the snapshot never outlives the passes it was built for.
            context.ai_world = None
    else:
        print("[SYSTEM] AI is OFF. Skipping standard AI actions...")

        _reset_ai_progress(session_state, 0, 0)

    # --- Process Scripted Events ---
    # Moved here so AI can't immediately issue orders to units spawned by events this turn
    session_state.loading_status_text = "Running Scripted Events..."
    print("[SYSTEM] Running Scripted Events...")
    scripted_events.process_scripted_events(context)
    await turn_checkpoint(context)
    await scripted_events.write_event_messages(context)
    await turn_checkpoint(context)

    # MOVED: Diplomacy is now processed AFTER AI movement generation.
    session_state.loading_status_text = "Processing Pending Diplomacy..."
    print("[SYSTEM] Processing Pending Diplomacy...")
    await diplomacy_processor.process_diplomacy_turn(context)
    await turn_checkpoint(context)

    print("--- [PHASE 1] COMPLETE ---")

def snapshot_history(context):
    world_state = world_for(context)
    if world_state.ironman_mode:
        return
    print("[SYSTEM] Saving Turn History Snapshot...")
    turn_idx = str(world_state.time_manager.total_turns)

    # History is JSON data, so recursively copy its lists and dictionaries.
    # A shallow copy is not sufficient: province resources are dictionaries,
    # and nation data can contain lists of dictionaries (for example queued
    # deals).  Sharing either with live state lets later turn processing rewrite
    # an older history entry.
    def copy_history_value(value):
        if isinstance(value, dict):
            return {key: copy_history_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [copy_history_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(copy_history_value(item) for item in value)
        return value

    snapshot = {
        **copy_history_value(queries.build_saved_world_fields(context)),
        "date_str": world_state.time_manager.get_date_string(),
        "day": world_state.time_manager.day,
        "month": world_state.time_manager.month_index,
        "year": world_state.time_manager.year,
    }
    world_state.history[turn_idx] = snapshot

async def resolve_turn_logic(context):
    with _paused_garbage_collection(), unit_events.record_turn(context):
        await _resolve_turn_logic(context)


async def _resolve_turn_logic(context): # Renamed from resolve_turn
    """Executes time, combat, movement, and economy logic (no refreshes).

    Yields between the major sub-phases -- see
    prepare_turn's docstring for why.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    print("\n--- [PHASE 2] TURN RESOLUTION START ---")
    
    recovering_units = [unit for province in world_state.map_data.values()
                        for unit in queries.units_with_air_cargo(province.get("units", []))
                        if queries.unit_is_air_drop_recovering(unit)]
    # Snapshot original owners for capture logic
    for prov in world_state.map_data.values():
        prov["_turn_start_owner"] = prov.get("owner", "Unclaimed")
        
    # Ghost War Cleanup
    active_nations = queries.get_politically_active_nations(
        world_state.map_data, world_state.nation_data)
    queries.cleanup_ghost_wars(world_state.nation_data, active_nations)

    focus_trees.start_queued(context)
    days_to_advance = queries.get_days_per_turn(world_state.scenario_settings)
    world_state.time_manager.process_time(days_to_advance)

    # Resolve every axis before combat, income, and research so all three use
    # the same new compass position. Players choose directions in Politics.
    # AI countries choose them in prepare_turn.
    unit_stats_changed = politics.tick(context)
    if unit_stats_changed:
        queries.refresh_unit_stats(world_state.map_data, world_state.nation_data,
                                   queries.get_unit_library(context), owners=unit_stats_changed)
    
    modding.emit("combat_started", context)
    print("[SYSTEM] Executing Unit Orders & Combat...")
    unit_events.run_step(context, "Unit maintenance", movement_processor.process_unit_maintenance_orders)
    await turn_checkpoint(context)

    # Process Queues (Deployments) so new units can defend
    print("[SYSTEM] Processing Queues (Deployments)...")
    unit_events.run_step(context, "Deployments", economy_processor.process_queues)
    await turn_checkpoint(context)

    supply_snapshot = queries.SupplySnapshot(context)
    frozen_supply = queries.freeze_combat_supply(context, snapshot=supply_snapshot)
    supply_drops = []
    with queries.combat_supply(frozen_supply):
        unit_events.run_step(context, "Air missions", lambda world: supply_drops.extend(air_processor.process_air_orders(world)))
        await turn_checkpoint(context)
    if supply_drops:
        # Deliveries that survive interception count from here on. The snapshot from
        # before the air phase keeps strikes from changing anyone's supply.
        frozen_supply = queries.freeze_combat_supply(context, snapshot=supply_snapshot.with_supply_drops(supply_drops))
    if session_state.tactical_mode:
        context.tactical_combat_supply = (world_state.time_manager.total_turns, frozen_supply)
    with queries.combat_supply(frozen_supply):
        unit_events.run_step(context, "Bombardment", combat_processor.process_bombardments)
        unit_events.run_step(context, "Pinning", combat_processor.process_pinning)
        unit_events.run_step(context, "Meeting engagements", combat_processor.process_meeting_engagements)
        await turn_checkpoint(context)
        unit_events.run_step(context, "Movement", movement_processor.process_movement)
        await turn_checkpoint(context)
        unit_events.run_step(context, "Ground combat", combat_processor.process_combat)
        combat_processor.check_for_post_combat_captures(context)
    await turn_checkpoint(context)

    # Exile any units left standing on foreign soil without a legal right to be there
    unit_events.run_step(context, "Return from foreign territory", movement_processor.process_stranded_units)

    # ...and re-embark anything left standing in the sea, which is the other way
    # a unit ends the turn somewhere it could never legally have moved to.
    unit_events.run_step(context, "Naval transport", movement_processor.process_beached_units)

    # Re-sync the turn-start snapshot to the now-settled owner. It must stay stale
    # (pre-capture) through combat/stranding above so order-of-execution doesn't
    # give an advantage, but leaving it stale afterward makes can_land_units_enter
    # evaluate entry against a province's owner from before it was captured for the
    # entire following order phase -- e.g. blocking a legal war-time move into a
    # newly-conquered province because the pre-conquest owner isn't an enemy.
    for prov in world_state.map_data.values():
        prov["_turn_start_owner"] = prov.get("owner", "Unclaimed")

    # Kill orphaned units and ghost wars
    unit_events.run_step(context, "Country removal", movement_processor.process_dead_nations)
    puppet_actions.reconcile_division_command(world_state.map_data, world_state.nation_data)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    unit_events.run_step(context, "Supply attrition", lambda world: queries.apply_supply_attrition(world, supply_drops))
    queries.cancel_invalid_supply_drops(context)
    # Disbands, combat losses, captures, and nation death can all change the
    # set of live units.  Armies are organizational metadata, so prune their
    # membership only after authoritative turn resolution has settled.
    queries.normalize_armies(world_state.nation_data, world_state.map_data)
    queries.finish_air_drop_recovery_turn(recovering_units)
    # Target-area returns are deliberately queued only after every submitted
    # movement order has resolved. They therefore become choices for the next
    # planning phase, never a hidden edit to a turn a player already submitted.
    queued_target_returns = queries.queue_idle_army_defense_orders(context)
    if queued_target_returns:
        print(f"[SYSTEM] Queued {queued_target_returns} army target-area return order(s).")
    modding.emit("combat_ended", context)
    await turn_checkpoint(context)

    print("[SYSTEM] Calculating Economy...")
    economies = queries.calculate_all_economies(world_state.map_data, world_state.nation_data, context=context)
    economy_processor.process_economy(context, economies=economies)
    await turn_checkpoint(context)

    research_processor.process_national_research(context, economies=economies)
    focus_trees.tick(context)
    modding.emit("economy_ended", context)
    await turn_checkpoint(context)

    diplomacy_upkeep.report_release_territory_losses(context)
    modding.emit("turn_ended", context)

    if c.RECORD_HISTORY:
        # --- MULTI-TURN OPTIMIZATION ---
        multi_turns = session_state.progress["multi_turns"]
        is_multi = multi_turns.total > 0
        # The turn being resolved counts toward the existing snapshot window.
        near_batch_end = multi_turns.completed + 1 >= multi_turns.total - 1
        is_spectator = session_state.player_country == "Spectator"
        
        if is_multi and not near_batch_end and not is_spectator:
            pass # Skip deepcopying thousands of dictionaries on skipped turns
        else:
            snapshot_history(context)
    else:
        print("[SYSTEM] History Recording Disabled. Skipping Snapshot...")
    
    print("--- [PHASE 2] COMPLETE ---")
    print("="*40 + "\n")
    
    # --- PROCESS PLAYER AUTOMATION FOR NEXT TURN ---
    player = session_state.player_country
    if player and player != "Spectator":
        automation_logic.run_enabled_automation(context, world_state.nation_data.get(player, {}).get("automation", {}))

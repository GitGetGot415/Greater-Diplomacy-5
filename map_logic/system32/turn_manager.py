from data.state_access import world_for, session_for
import asyncio
from functools import partial
import pygame
from data.map import save_map
from data.platform import run_background
from map_logic.system32 import turn_processor
from ui import dialogs, sound_effects
from ui.panels import diplomatic_popups
from map_logic.ai import ai_handler
from data.session_state import LOCAL_PLAY
from map_logic.actions.player_actions import PlayerActions, PlayerActionError, collect_map_commands
import data.constants as c

import traceback

_LAYER_REFRESH_LABELS = {
    "political": "Refreshing Political Map...",
    "relations": "Refreshing Relations Map...",
    "factions": "Refreshing Factions Map...",
    "cores": "Refreshing Core Map...",
    "faction_territories": "Refreshing Territories...",
    "fog": "Refreshing Fog of War...",
}


def _refresh_steps(context):
    """The (status text, callback) pairs that redraw the shown map layers after a turn."""
    steps = [(_LAYER_REFRESH_LABELS[layer], partial(context.rebuild_map_layers, layer))
             for layer in context.shown_map_layers(_LAYER_REFRESH_LABELS)]
    return [*steps, ("Updating Map Labels...", context.update_country_centers)]


def start_turn_worker(context, process, *args):
    session = session_for(context)
    session.turn_worker_running = True
    run_background(_run_turn_worker, context, process, args)


async def _run_turn_worker(context, process, args):
    session = session_for(context)
    session.turn_worker_task = asyncio.current_task()
    try:
        if not session.turn_exit_requested:
            await process(*args)
    except asyncio.CancelledError:
        if not session.turn_exit_requested:
            raise
    finally:
        session.turn_worker_task = None
        session.turn_worker_running = False


def stop_turn_for_exit(context):
    """Cancel a local turn and let the map wait for the worker to stop."""
    session = session_for(context)
    if not session.turn_worker_running:
        return False
    session.turn_exit_requested = True
    ai_handler.FORCE_SKIP = True
    ai_handler.CURRENT_TURN_ID += 1
    ai_handler.abort_active_requests()
    task = session.turn_worker_task
    if task is not None:
        loop = task.get_loop()
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            # The worker can finish and close its desktop loop before this call.
            if not loop.is_closed():
                raise
    return True


def advance_time(context):
    session_state = session_for(context)
    if session_state.turn_worker_running or session_state.turn_exit_requested:
        return
    if not session_state.viewing_ai_moves and not local_orders_are_valid(context):
        return
    diplomatic_popups.clear_popups(context)

    session_state.turn_start_time = pygame.time.get_ticks()

    # PHASE 2: Resolve the turn
    if session_state.viewing_ai_moves:
        session_state.is_refreshing = True
        session_state.loading_status_text = "Resolving Orders & Map Refreshes..."

        # Fire-and-forget the heavy work (see run_background's docstring). The
        # main render loop's own per-frame draw already shows the turn-loading
        # bar whenever is_refreshing is set (map_renderer.py), so we don't need
        # to force any draw/flip calls here ourselves -- we just need the
        # background coroutine below to yield often enough to let that render
        # loop keep running, which is what actually fixes the "loading bar
        # never shows up, tab just freezes" bug on web.
        start_turn_worker(context, _resolve_turn_and_refresh, context)
        return

    # PHASE 1: Prepare the turn and generate AI moves
    if len(session_state.active_players) > 1:
        session_state.current_player_index += 1
        
        if session_state.current_player_index < len(session_state.active_players):
            # Next player's turn to issue orders
            session_state.player_country = session_state.active_players[session_state.current_player_index]
            context.show_player_ready_screen = True
        else:
            # All players have gone, loop back to player 1 and PREPARE the turn!
            session_state.current_player_index = 0
            session_state.player_country = "n/a"
            trigger_ai_thread(context)
    else:
        trigger_ai_thread(context)
        
def local_orders_are_valid(context):
    """Check the planning player's orders with the validator that multiplayer submissions use.

    Local play applies orders directly, so this only reports a draft that a host or
    server would refuse. The turn does not end until the player corrects it.
    """
    session_state = session_for(context)
    country = session_state.player_country
    # Unplayable countries never hold a seat, so no player submits their orders.
    if (session_state.mode != LOCAL_PLAY or session_state.tactical_mode
            or country in c.UNPLAYABLE_COUNTRIES or country not in world_for(context).nation_data):
        return True
    try:
        PlayerActions(context).validate_draft(country, collect_map_commands(context, country))
    except PlayerActionError as error:
        province = world_for(context).id_to_province.get(error.province_id)

        def go_to_province(chosen):
            if chosen:
                # map_input reaches turn_manager through map_buttons. Load it after both modules initialize.
                from screens.game import map_input
                map_input.select_province(context, province)
                sound_effects.play_ui_sound("click_province")

        if province is None:
            dialogs.show_error("Order Update Rejected", str(error))
        else:
            dialogs.show_error("Order Update Rejected", str(error), go_to_province, action_label="Go to")
        return False
    return True


def trigger_ai_thread(context):
    """Helper to lock the UI and start the background thread."""
    session_state = session_for(context)
    session_state.ai_is_thinking = True
    session_state.loading_status_text = "Initializing Turn..."
    session_state.force_skip_llm = False # Reset the skip flag
    
    # --- IMPORTANT: Reset the module-level abort flag so APIs work again ---
    ai_handler.FORCE_SKIP = False
    ai_handler.CURRENT_TURN_ID += 1
        
    turn_processor.initialize_ai_progress(context)
    
    session_state.progress["refresh_tasks"].total = len(_refresh_steps(context))
    session_state.progress["refresh_tasks"].completed = 0

    # Show the loading screen before turn preparation starts.
    context.draw(pygame.display.get_surface())
    pygame.display.flip()

    start_turn_worker(context, run_ai_processing_thread, context)

async def run_ai_processing_thread(context):
    """This runs in the background. Pygame keeps running!"""
    session_state = session_for(context)
    try:
        await turn_processor.prepare_turn(context)
    except Exception:
        # Thread boundary: any crash is recorded and shown instead of killing the worker silently.
        session_state.thread_error = traceback.format_exc()
        print(f"[ERROR] Background turn crashed:\n{session_state.thread_error}")
    finally:
        session_state.ai_processing_complete = not session_state.turn_exit_requested

async def _resolve_turn_and_refresh(context):
    """Background body for advance_time's Phase 2 (see run_background)."""
    session_state = session_for(context)
    try:
        # 1. Run the heavy logic (Combat, Movement, etc.)
        await turn_processor.resolve_turn_logic(context)

        # --- MULTI-TURN OPTIMIZATION ---
        is_multi = session_state.progress["multi_turns"].total > 0
        is_last_multi = not is_multi or (session_state.progress["multi_turns"].completed >= session_state.progress["multi_turns"].total - 1)

        # 2. Define Refresh Tasks
        # Presentation is invalidated once below, before the first layer rebuild.
        refresh_steps = _refresh_steps(context)
        session_state.progress["refresh_tasks"].total = len(refresh_steps)
        session_state.progress["refresh_tasks"].completed = 0
        if not is_multi or is_last_multi:
            context.invalidate_map_presentation_cache()

        # 3. Process each refresh step, yielding a frame to the render loop after each
        for label, func in refresh_steps:
            session_state.loading_status_text = label

            if is_multi and not is_last_multi:
                # Skip heavy Numpy visual rebuilds until the final turn
                session_state.progress["refresh_tasks"].completed += 1
                continue

            func() # Execute the refresh
            session_state.progress["refresh_tasks"].completed += 1
            await turn_processor.turn_checkpoint(context)

        is_hotseat = len(session_state.active_players) > 1
        if is_hotseat:
            session_state.player_country = session_state.active_players[session_state.current_player_index]

        elapsed_seconds = (pygame.time.get_ticks() - session_state.turn_start_time) / 1000.0
        # Autosave after the next player is set and before input is unlocked.
        await save_map.autosave(context)

        session_state.viewing_ai_moves = False
        session_state.is_refreshing = False
        if is_hotseat:
            context.show_player_ready_screen = True

        # map_buttons imports turn_manager. Load its UI helper after both modules initialize.
        from screens.game import map_buttons
        map_buttons.render_buttons(context)

        context.show_feedback(session_state.autosave_error or f"Turn resolved in {elapsed_seconds:.2f}s.")
    except Exception:
        # Thread boundary: any crash is recorded and shown instead of killing the worker silently.
        session_state.thread_error = traceback.format_exc()
        print(f"[ERROR] Background turn crashed:\n{session_state.thread_error}")
        session_state.viewing_ai_moves = False
        session_state.is_refreshing = False

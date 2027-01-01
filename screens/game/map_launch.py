"""Build the map that a menu or lobby screen opens.

Each source screen calls one of these helpers from its `prepare_map` hook.
A helper stores the new map in the controller's MAP state.
"""

import copy
import os
import shutil
import mod_loader
from data import migrations
from data.map import load_map
from data.platform import LoadingSteps
from data.session_state import REALTIME
import data.constants as c
from ui import dialogs


def _map_loading_total(**settings):
    # Map imports the screens that import this module.
    from screens.game.map import Map
    return Map.loading_step_count(**settings)


def _new_map(**settings):
    # screens.game.map imports the screens that import this module.
    from screens.game.map import Map
    return Map(**settings)


def _new_map_steps(*, incremental=True, **settings):
    if incremental:
        # Map imports the screens that import this module.
        from screens.game.map import Map
        return (yield from Map.loading_steps(**settings))
    return _new_map(**settings)


def _finish_steps(steps):
    """Keep the synchronous launch hooks available to tools and mods."""
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def ask_about_newer_version(version, kind, load):
    """Call load(). If a newer game made the file, ask the player first. `kind` is "Save", "Map", or "Scenario".

    load_map.load_warnings gives the version, which is None for a file from this version or an older one.
    """
    if version is None:
        load()
        return
    dialogs.ask_yes_no(f"Newer {kind}", f"This {kind.lower()} was made with {version}. This game is {c.GAME_VERSION}.\n\n"
                       f"Parts of the {kind.lower()} can be lost or not work correctly. Load it?",
                       lambda confirmed: load() if confirmed else None, yes_label="Load", no_label="Cancel")


def open_new_map(app, **settings):
    app.states["MAP"] = _new_map(num_players=app.num_players, **settings)


def open_new_map_steps(app, **settings):
    return LoadingSteps(_open_new_map_steps(app, **settings), _map_loading_total(**settings))


def _open_new_map_steps(app, **settings):
    game_map = yield from _new_map_steps(num_players=app.num_players, **settings)
    app.states["MAP"] = game_map
    return True


def open_saved_map_steps(app, path, *, force_editor=False, history_turn=None):
    return open_new_map_steps(
        app, load_path=path, is_scenario="scenarios" in path,
        force_editor=force_editor, history_turn=history_turn)


def open_saved_map(app, path, *, force_editor=False, history_turn=None):
    open_new_map(app, load_path=path, is_scenario="scenarios" in path,
                 force_editor=force_editor, history_turn=history_turn)


def _player_encryption_cache(keys_dict, version_table):
    cache = {}
    for key_hash, entry in version_table.items():
        if entry.get("role") == "PLAYER":
            country_id = entry.get("country_id")
            if country_id and country_id in keys_dict:
                cache[country_id] = (keys_dict[country_id], key_hash, entry["enc_session"])
    return cache


def open_tournament_map(app, screen):
    """Load the selected tournament. Return False when loading fails."""
    return _finish_steps(open_tournament_map_steps(app, screen, incremental=False))


def open_tournament_map_steps(app, screen, *, incremental=True):
    total = _map_loading_total() + 2 if incremental else 2
    return LoadingSteps(_open_tournament_map_steps(app, screen, incremental=incremental), total)


def _open_tournament_map_steps(app, screen, *, incremental=True):
    """Build and filter the tournament view before publishing it."""
    # Tournament files load cryptography dependencies only when a player opens one.
    from data.multiplayer.tournament import files as tournament_files
    # Local import: avoids a circular import with screens.game.map_buttons.
    from screens.game import map_buttons

    path = screen.selected_tournament_path
    key = screen.selected_tournament_key
    yield "Loading Tournament..."
    try:
        result = tournament_files.load_tournament(path, key, allow_large=screen.selected_tournament_allow_large)
    except migrations.PayloadTooLargeError as error:
        # Loading steps can run off the UI thread. The picker asks after the loading screen closes.
        screen.large_tournament_warning = str(error)
        return False
    success, role, country_id, temp_dir, keys_dict, message = result[:6]
    if not success:
        print(f"[ERROR] Could not load tournament: {message}")
        screen.done = False
        screen.next_state = "MULTIPLAYER_HUB"
        if incremental:
            # The loading runner reports errors on the UI thread.
            raise ValueError(message)
        dialogs.show_error("Load Failed", message)
        return False

    session_key, version_table = result[6:8]
    game_map = yield from _new_map_steps(
        incremental=incremental, load_path=temp_dir, is_scenario=False,
        force_editor=False, num_players=app.num_players)
    yield "Preparing Tournament View..."
    game_map.loaded_tournament_path = path
    game_map.session.multiplayer_tournament_dir = os.path.dirname(path)
    game_map.session.multiplayer_session_key = session_key
    game_map.session.multiplayer_player_enc_cache = _player_encryption_cache(keys_dict, version_table)

    if role == "HOST":
        game_map.multiplayer_host_mode = True
        game_map.session.player_country = "Spectator"
        game_map.session.multiplayer_master_key = key
        game_map.session.multiplayer_keys_dict = keys_dict
    elif role == "PLAYER":
        game_map.multiplayer_player_key = key
        tournament_files.strip_sensitive_data_for_viewer(game_map, country_id)
    elif role == c.TOURNAMENT_SPECTATOR_ROLE:
        tournament_files.strip_sensitive_data_for_viewer(game_map, c.TOURNAMENT_SPECTATOR)

    newer_version, different_mods = load_map.load_warnings(temp_dir)
    warnings = [f"The tournament was made with {newer_version}. This game is {c.GAME_VERSION}."] if newer_version else []
    if different_mods:
        warnings.append(f"Mods in the tournament: {mod_loader.mod_names(different_mods.saved)}. Your mods: {mod_loader.mod_names(different_mods.active)}.")
        in_tournament = {mod["id"] for mod in different_mods.saved}
        if changed := [mod for mod in different_mods.active if mod["note"] and mod["id"] in in_tournament]:
            warnings.append(f"Your copy is different: {mod_loader.mod_names(changed)}.")
    if warnings:
        game_map.show_feedback(" ".join(warnings) + (" The host must approve your moves." if role == "PLAYER" else ""))
    shutil.rmtree(temp_dir, ignore_errors=True)
    game_map.refresh_all_maps()
    map_buttons.render_buttons(game_map)
    app.states["MAP"] = game_map
    return True


def enter_realtime_map(app, realtime_map, session, player_id, country_id, after_layers=None):
    """Make a loaded map the active real-time board for one player."""
    # Local import: avoids a circular import with screens.game.map_buttons.
    from screens.game import map_buttons

    realtime_map.session.selection_mode = False
    realtime_map.pending_selection = None
    realtime_map.show_player_ready_screen = False
    realtime_map.session.mode = REALTIME
    realtime_map.realtime_session = session
    realtime_map.realtime_player_id = player_id
    realtime_map.session.player_country = country_id
    realtime_map.session.active_players = [p.country_id for p in session.players.values() if p.country_id]
    realtime_map.set_play_view_defaults()
    # Map construction initially suppresses fog while scenario country
    # selection is active. Rebuild the player-dependent layers immediately
    # instead of waiting for the first processed turn to do it.
    realtime_map.refresh_map_layers("relations", "faction_territories", "fog")
    if after_layers:
        after_layers()
    app.states["MAP"] = realtime_map
    map_buttons.render_buttons(realtime_map)


def apply_initial_snapshot(realtime_map, view):
    # Real-time networking stays off web import paths until a real-time match opens.
    from data.multiplayer.realtime.session import apply_realtime_turn_snapshot
    apply_realtime_turn_snapshot(realtime_map, view.snapshot, view.turn_number, view.phase)


def open_hosted_realtime_map(app, lobby):
    _finish_steps(open_hosted_realtime_map_steps(app, lobby, incremental=False))


def open_hosted_realtime_map_steps(app, lobby, *, incremental=True):
    total = _map_loading_total(load_path=lobby.session.config.scenario_id) + 1 if incremental else 1
    return LoadingSteps(_open_hosted_realtime_map_steps(app, lobby, incremental=incremental), total)


def _open_hosted_realtime_map_steps(app, lobby, *, incremental=True):
    # The host's visible board is a second map instance. The
    # server-owned map stays inside MapRealtimeDriver, preventing
    # host UI edits from bypassing authoritative validation.
    session = lobby.session
    realtime_map = yield from _new_map_steps(
        incremental=incremental, load_path=session.config.scenario_id, is_scenario=True,
        map_settings=copy.deepcopy(session.config.scenario_settings), num_players=len(session.players))
    yield "Preparing Multiplayer View..."
    host_player = session.players[session.host_id]
    realtime_map.realtime_server = lobby.server
    realtime_map.realtime_server_map = lobby.server_map
    realtime_map.realtime_port_mapping = lobby.port_mapping
    realtime_map.realtime_temporary_relay = lobby.temporary_relay
    realtime_map.realtime_relay_token = lobby.relay_token
    # Scenario loading supplies the finalized map, but the host
    # selected a country in the lobby already.  Do not re-enter
    # the ordinary single-player country-selection flow.
    enter_realtime_map(app, realtime_map, session, host_player.player_id, host_player.country_id)
    return True


def open_joined_realtime_map(app, lobby):
    _finish_steps(open_joined_realtime_map_steps(app, lobby, incremental=False))


def open_joined_realtime_map_steps(app, lobby, *, incremental=True):
    total = _map_loading_total() + 2 if incremental else 2
    return LoadingSteps(_open_joined_realtime_map_steps(app, lobby, incremental=incremental), total)


def _open_joined_realtime_map_steps(app, lobby, *, incremental=True):
    # Real-time networking stays off web import paths until a real-time match opens.
    from data.multiplayer.realtime.session import materialize_map_bundle

    view = lobby.view
    yield "Loading Multiplayer Map..."
    bundle_path = materialize_map_bundle(lobby.client.map_bundle)
    try:
        realtime_map = yield from _new_map_steps(
            incremental=incremental, load_path=bundle_path, is_scenario=False,
            num_players=len(view.players))
    finally:
        shutil.rmtree(bundle_path, ignore_errors=True)
    me = view.players[view.player_id]
    yield "Preparing Multiplayer View..."
    realtime_map.realtime_client = lobby.client
    # The map was loaded before the remote player's country was
    # known; the shared entry initializes that player's visibility.
    enter_realtime_map(app, realtime_map, view, view.player_id, me.country_id,
                       lambda: apply_initial_snapshot(realtime_map, view))
    return True

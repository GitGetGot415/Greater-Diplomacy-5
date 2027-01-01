import data.constants as c
from data import queries
from data.session_state import LOCAL_PLAY
from map_logic import tactical_rules
from map_logic.system32 import combat_processor
from ui.dialogs import pickers
from ui import sound_effects

# The map imports player_setup. Keep map-screen callbacks local to avoid that cycle.

# Map layers a turn's end rebuilds; a captured tile needs the same, in this order.
TILE_CAPTURE_LAYERS = ("political", "relations", "factions", "cores", "faction_territories", "fog")

def select_player_country(map_screen, province):
    owner = province.get("owner", "Unclaimed")
    if owner in map_screen.world.nation_data and map_screen.world.nation_data[owner].get("is_playable"):
        _stage_player_country(map_screen, owner, province)
        sound_effects.play_ui_sound("click_province")
    else:
        map_screen.show_feedback("Cannot select an unowned or unplayable province.")


def _stage_player_country(map_screen, country, province):
    map_screen.pending_selection = country
    map_screen.selected_province = province
    name = queries.get_country_display_name(country, map_screen.world.nation_data)
    map_screen.show_feedback(f"Selected {name}...")


def preselect_player_country(map_screen, country):
    """Stage a recommendation for the map's Confirm and Cancel prompt."""
    if not map_screen.session.selection_mode or map_screen.session.tactical_mode:
        return
    if country not in queries.playable_start_countries(map_screen.world.map_data, map_screen.world.nation_data):
        name = queries.get_country_display_name(country, map_screen.world.nation_data)
        map_screen.show_feedback(f"{name} cannot be played. Select a country.")
        return
    _stage_player_country(map_screen, country, None)


def can_open_interesting_countries(map_screen):
    session = map_screen.session
    return (session.selection_mode and not session.tactical_mode and not session.is_editor
            and not session.is_networked and bool(map_screen.playable_interesting_countries))


def can_change_local_setup(map_screen):
    session = map_screen.session
    return (session.mode == LOCAL_PLAY and session.selection_mode
            and not session.active_players and not map_screen.pending_selection)


def toggle_ironman_mode(map_screen):
    if can_change_local_setup(map_screen):
        map_screen.world.ironman_mode = not map_screen.world.ironman_mode


def open_interesting_countries(map_screen):
    if can_open_interesting_countries(map_screen):
        map_screen.change_state("COUNTRY_SELECT")


def select_tactical_unit(map_screen, province, candidate_units=None):
    """Choose a tactical division from a tile or one of its rendered stacks."""
    units = list(candidate_units) if candidate_units is not None else province.get("units", [])
    # Selection and battle deployment must accept the same unit types.
    library = queries.get_unit_library(map_screen)
    eligible_units = [unit for unit in units if tactical_rules.tactical_unit_eligible(unit.get("type"), library) and unit.get("owner") not in c.UNPLAYABLE_COUNTRIES]
    if units and not eligible_units:
        map_screen.show_feedback("No eligible division to control.")
        return
    units = eligible_units

    if not units:
        # SPAWN A BLANK UNIT for the tile's owner.
        owner = province.get("owner", "Unclaimed")
        if owner in c.UNPLAYABLE_COUNTRIES:
            map_screen.show_feedback("Cannot spawn in an unplayable province.")
            return
        nation_data = map_screen.world.nation_data.get(owner, {})
        unit_type = queries.get_highest_infantry(nation_data, queries.get_tech_tree(map_screen), queries.get_unit_library(map_screen), allow_fuel_units=False, context=map_screen)

        if unit_type is None:
            map_screen.show_feedback("No buildable unit is available to spawn. Infantry may be disabled for this scenario.")
            return

        # Enforce default year if they literally have nothing
        infantry_years = queries.get_tech_tree(map_screen).get("infantry_type", {}).get("years", [])
        if infantry_years and unit_type == f"Infantry Type {infantry_years[0]}":
            unit_type = f"Infantry Type {c.TACTICAL_DEFAULT_YEAR}"

        new_unit = queries.create_unit_dict(unit_type, owner, queries.get_unit_library(map_screen), map_screen.world.nation_data)
        new_unit["_is_tactical_ghost"] = True # Tag it so we can delete it if they cancel
        
        active_counters = queries.build_active_unit_counters(map_screen.world.map_data, context=map_screen)
        new_unit["custom_name"] = queries.generate_unit_custom_name(new_unit, active_counters, context=map_screen)
        
        province.setdefault("units", []).append(new_unit)
        _stage_tactical_selection(map_screen, new_unit, province)
        
    elif len(units) == 1:
        _stage_tactical_selection(map_screen, units[0], province)
    else:
        # MULTIPLE UNITS: let the player pick one from an in-game list
        unit_by_label = {f"{i+1}. {u.get('type')}": u for i, u in enumerate(units)}

        def on_select(label):
            _stage_tactical_selection(map_screen, unit_by_label[label], province)

        pickers.open_listbox_selector(map_screen, "Select Tactical Unit", "Select Unit to Control:",
                                      list(unit_by_label.keys()), on_select)

def _stage_tactical_selection(map_screen, unit, province):
    # The player plays the division's country, not the tile's: a division can
    # stand on another country's tile, and orders require the unit's own owner.
    owner = unit["owner"]
    map_screen.pending_selection = owner
    map_screen.pending_unit = unit
    map_screen.selected_province = province
    sound_effects.play_ui_sound("click_province")
    map_screen.show_feedback(f"Selected {unit.get('type')} in {owner.title()}...")

def confirm_player_country(map_screen):
    if map_screen.pending_selection:
        if map_screen.session.tactical_mode:
            unit = map_screen.pending_unit
            if not unit or not tactical_rules.tactical_unit_eligible(unit.get("type"), queries.get_unit_library(map_screen)):
                map_screen.show_feedback("No eligible division to control.")
                return
        sound_effects.play_ui_sound("start")
        map_screen.session.active_players.append(map_screen.pending_selection)
        
        # --- TACTICAL UNIT LOCK-IN ---
        if map_screen.session.tactical_mode and hasattr(map_screen, 'pending_unit'):
            if map_screen.pending_unit:
                map_screen.pending_unit.pop("_is_tactical_ghost", None) # Remove the tag, it's a real unit now
            map_screen.session.player_unit = map_screen.pending_unit

        starting_province = map_screen.selected_province
        map_screen.selected_province = None 
        map_screen.hovered_province = None
        map_screen.hover_glow_surf = None
        
        if len(map_screen.session.active_players) < map_screen.session.num_players:
            map_screen.show_feedback(f"Player {len(map_screen.session.active_players) + 1}, select a country.")
            map_screen.pending_selection = None
            map_screen.pending_unit = None
        else:
            # Everyone picked, start with Player 1
            map_screen.session.current_player_index = 0
            map_screen.session.player_country = map_screen.session.active_players[0]
            _finish_selection(map_screen)
            map_screen.set_play_view_defaults()
            if map_screen.session.tactical_mode:
                map_screen.focus_camera_on_position(starting_province["center"], animate=True)
            else:
                map_screen.focus_camera_on_country(map_screen.session.player_country, animate=True)
            
            map_screen.show_feedback(f"Now playing as {queries.get_country_display_name(map_screen.session.player_country, map_screen.world.nation_data)}.")
            # Local import: avoids a circular import with screens.game.map_buttons.
            from screens.game import map_buttons
            map_buttons.render_buttons(map_screen)
            map_screen.refresh_map_layers("relations")


def accept_pending_country(map_screen):
    """Confirm the staged country and redraw the map for its new player."""
    confirm_player_country(map_screen)
    # Refresh the fog map as soon as the player officially takes control of the country
    map_screen.refresh_map_layers("fog")
    map_screen.update_country_centers()


def _finish_selection(map_screen):
    map_screen.session.selection_mode = False
    map_screen.pending_selection = None
    map_screen.pending_unit = None
    if map_screen.world.ironman_mode:
        map_screen.world.history.clear()


def cancel_selection(map_screen, *, sound_kind="back"):
    # Clean up ghost units
    if map_screen.session.tactical_mode and getattr(map_screen, 'pending_unit', None):
        if map_screen.pending_unit.get("_is_tactical_ghost"):
            if map_screen.selected_province:
                units = map_screen.selected_province.get("units", [])
                if map_screen.pending_unit in units:
                    units.remove(map_screen.pending_unit)
    
    map_screen.pending_selection = None
    map_screen.pending_unit = None
    map_screen.selected_province = None
    if sound_kind is not None:
        sound_effects.play_ui_sound(sound_kind)

def settle_tactical_tile(map_screen, province):
    """After a tactical encounter changed a tile's units, update armies, captures, and the map."""
    queries.normalize_armies(map_screen.world.nation_data, map_screen.world.map_data)
    # Whoever is left standing on the tile takes it, as after any campaign combat.
    owner_before = province.get("owner")
    combat_processor.check_for_post_combat_captures(map_screen)
    map_screen.invalidate_map_presentation_cache()
    if province.get("owner") != owner_before:
        # The single-tile repaint is not enough: rebuild the layers a turn's end rebuilds.
        for layer in TILE_CAPTURE_LAYERS:
            map_screen.refresh_map_layers(layer)
        map_screen.update_country_centers()

def lose_tactical_unit(map_screen, province):
    """The tactical division died: remove it, end tactical play, and watch as a spectator."""
    unit = map_screen.session.player_unit
    if unit in province.get("units", []):
        province["units"].remove(unit)
    queries.normalize_armies(map_screen.world.nation_data, map_screen.world.map_data)
    map_screen.session.player_unit = None
    map_screen.session.tactical_mode = False
    map_screen.clear_map_unit_selection()
    map_screen.invalidate_map_presentation_cache()
    start_spectator(map_screen)
    map_screen.refresh_map_layers("fog")


def start_spectator(map_screen):
    """Initializes spectator mode, giving the player global vision and no direct control."""
    map_screen.session.active_players = ["Spectator"]
    map_screen.session.current_player_index = 0
    map_screen.session.player_country = "Spectator"
    _finish_selection(map_screen)
    map_screen.selected_province = None
    map_screen.hovered_province = None
    map_screen.hover_glow_surf = None
    # Spectator mode exits the same country-selection presentation as a
    # confirmed country.  Keep its global permissions separate, but restore the
    # normal operational map layer (units on, country names off).
    map_screen.set_play_view_defaults()
    map_screen.show_feedback("Entered spectator mode.")

    # Local import: avoids a circular import with screens.game.map_buttons.
    from screens.game import map_buttons
    map_buttons.render_buttons(map_screen)
    map_screen.refresh_map_layers("relations")

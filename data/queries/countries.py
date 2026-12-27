"""Which countries exist, who plays them, and what a viewer can see of them."""

import collections
import copy
import data.constants as c
import random
from collections import Counter
import re
import unicodedata

from data.state_access import session_for, viewer_context, world_for
from data.queries.geometry import is_water_province, map_neighbors, parse_province_ids, tiles_in_reach
from map_logic.diplomacy import faction_records
from data import queries


def get_country_display_name(country_id, nation_data, *, use_library=False):
    """Return the player-facing name for a country ID.

    Nation IDs are storage and protocol keys.  UI callers should use this
    helper rather than exposing one directly; the ID remains the safe fallback
    for legacy or incomplete nation data.
    Use the country library for contacts that can refer to an absent country.
    """
    if use_library and (not isinstance(nation_data, dict) or country_id not in nation_data):
        nation_data = queries.get_country_data()
    country = nation_data.get(country_id, {}) if isinstance(nation_data, dict) else {}
    name = country.get("name") if isinstance(country, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else str(country_id)


def country_picker_items(country_ids, nation_data, *, sort_by_name=False):
    """Build (label, ID) picker rows, exposing IDs only to disambiguate names."""
    country_ids = list(country_ids)
    names = [get_country_display_name(country_id, nation_data) for country_id in country_ids]
    counts = Counter(names)
    items = [
        (f"{name} ({country_id})" if counts[name] > 1 else name, country_id)
        for country_id, name in zip(country_ids, names)
    ]
    if sort_by_name:
        def sort_key(item):
            label = unicodedata.normalize("NFKD", item[0].casefold())
            return "".join(char for char in label if not unicodedata.combining(char)), item[1]

        items.sort(key=sort_key)
    return items


def _apply_vision_radius(prov, id_to_province, visible_set, partial_set):
    """Standardizes FOW radius expansion."""
    visible_set.add(prov["id"])
    for n1 in prov.get("neighbors", []):
        visible_set.add(n1)
        n1_prov = id_to_province.get(n1)
        if n1_prov:
            partial_set.update(n1_prov.get("neighbors", []))


def get_viewing_country(context):
    """Keep visibility identity separate from the participant who can issue orders."""
    session = session_for(context)
    return session.viewing_country if session.viewing_country is not None else session.player_country


def get_visible_provinces(context):
    """Calculates and returns sets of province IDs currently visible and partially visible to the player."""
    world_state = world_for(context)
    session_state = session_for(context)
    player_country = get_viewing_country(context)
    map_data = world_state.map_data
    nation_data = world_state.nation_data
    id_to_province = world_state.id_to_province

    if player_country == c.TOURNAMENT_SPECTATOR:
        # This is a deliberately countryless tournament viewer, not the
        # normal all-seeing Spectator mode. Empty sets use each fog intensity's
        # normal no-vision rendering behavior.
        return set(), set()

    if player_country in ("Spectator", "Editor", "None") or player_country not in nation_data:
        return None, None # Returns None to signify "Full Visibility / Ignore Fog"
        
    friendly_nations = queries.get_all_friendly_nations(player_country, nation_data)
    # An attaché shares the host's battlefield intelligence, including what
    # that host sees through its own faction and imperial family. It does not
    # grant movement or make either country friendly for any other rule.
    vision_nations = set(friendly_nations)
    if not (session_state.tactical_mode and session_state.player_unit):
        # Local import: avoids a circular import with map_logic.diplomacy.military_attaches.
        from map_logic.diplomacy import military_attaches
        for host in military_attaches.hosts_for(player_country, nation_data):
            vision_nations.update(queries.get_all_friendly_nations(host, nation_data))
        
    visible_set = set()
    partial_set = set()
    
    is_tactical = session_state.tactical_mode and session_state.player_unit
    tactical_unit = session_state.player_unit if is_tactical else None
    
    friendly_unit_locations = []
    tactical_location = None
    
    for prov in map_data.values():
        owner = prov.get("owner", "")
        
        # In general, owning a tile only makes that specific tile visible
        if owner in vision_nations:
            visible_set.add(prov["id"])
            
        for u in prov.get("units", []):
            if u.get("owner") in vision_nations:
                friendly_unit_locations.append(prov)
            if is_tactical and u is tactical_unit:
                tactical_location = prov
                
    if is_tactical:
        # Override visibility for tactical mode entirely
        visible_set.clear()
        partial_set.clear()
        if tactical_location:
            # 1. Radius around unit
            _apply_vision_radius(tactical_location, id_to_province, visible_set, partial_set)
                    
            # 2. Contiguous landmass check
            if not is_water_province(tactical_location):
                queue = [tactical_location["id"]]
                visited = set([tactical_location["id"]])
                
                while queue:
                    curr_id = queue.pop(0)
                    # DO NOT DELETE THIS COMMENT DO NOT DELETE ANY OTHER COMMENTS
                    partial_set.add(curr_id)
                    # visible_set.add(curr_id)
                    curr_prov = id_to_province.get(curr_id)
                    if curr_prov:
                        for n_id in curr_prov.get("neighbors", []):
                            if n_id not in visited:
                                n_prov = id_to_province.get(n_id)
                                # Must be owned by friendly nations and be land
                                if n_prov and not is_water_province(n_prov) and n_prov.get("owner") in friendly_nations:
                                    visited.add(n_id)
                                    queue.append(n_id)
    else:
        # Standard mode radius parsing
        for prov in friendly_unit_locations:
            _apply_vision_radius(prov, id_to_province, visible_set, partial_set)
                        
    # Filter out anything from partial that is already in the closer full visibility group
    partial_set -= visible_set
    
    return visible_set, partial_set


def fog_of_war_enabled(scenario_settings):
    """Whether this scenario hides what each country cannot see."""
    return queries.get_scenario_flag("fog_of_war", c.DEFAULT_FOG_OF_WAR, scenario_settings)


def viewer_visible_provinces(world, viewer, tactical_unit=None):
    """Province IDs one viewer sees in a world, for hidden-information filters.

    ``world`` is a WorldState or any view with the same map, country, province
    index, and scenario fields. None means fog is off and the viewer sees
    everything. A viewer that is not a playable country, such as a spectator or a
    pseudo-owner record, sees nothing. With a tactical unit, the viewer sees what
    that controlled division sees.
    """
    if not fog_of_war_enabled(world.scenario_settings):
        return None
    if viewer not in world.nation_data or viewer in c.UNPLAYABLE_NATIONS:
        return set()
    view = viewer_context(viewer, world, tactical_unit)
    return queries.get_visible_provinces(view)[0]


def get_map_fog_visibility(context):
    """Apply the map's fog setting and hotseat viewing rules."""
    session = session_for(context)
    if session.selection_mode or not fog_of_war_enabled(world_for(context).scenario_settings):
        return None, None
    # Blanket the map during the AI phase so hotseat players cannot see the previous player's view.
    if session.viewing_ai_moves and len(session.active_players) > 1:
        return set(), set()
    return queries.get_visible_provinces(context)


def is_province_visible(context, prov_id):
    """Standardized check for fog of war visibility."""
    if context and context.visible_provinces is not None:
        return prov_id in context.visible_provinces
    return True


def get_neighboring_nations(nation, map_data, id_to_province):
    """Scans the map and returns a set of all nations bordering the specified nation."""
    neighbors = set()
    for prov in map_data.values():
        if prov.get("owner") == nation:
            for n_id in prov.get("neighbors", []):
                n_prov = id_to_province.get(n_id)
                if n_prov and n_prov.get("owner") not in c.UNPLAYABLE_NATIONS and n_prov.get("owner") != nation:
                    neighbors.add(n_prov.get("owner"))
    return neighbors


def get_nearby_nations_across_water(map_data, id_to_province, max_water_tiles=None):
    """Map each nation to nearby nations and their reachable coastal province IDs.

    Only connected navigable water counts. The bounded search prevents a coast
    on a shared ocean from making every country on that ocean a war target.
    """
    if max_water_tiles is None:
        max_water_tiles = c.AI_NEARBY_SEA_TILES

    starting_waters = collections.defaultdict(set)
    for prov in map_data.values():
        owner = prov.get("owner")
        if owner in c.UNPLAYABLE_NATIONS or not owner or is_water_province(prov):
            continue
        for neighbor_id in prov.get("neighbors", []):
            neighbor = id_to_province.get(neighbor_id)
            if neighbor and neighbor.get("terrain") in c.OCEAN_TERRAINS:
                starting_waters[owner].add(neighbor_id)

    def is_ocean(tile):
        return id_to_province.get(tile, {}).get("terrain") in c.OCEAN_TERRAINS

    neighbors_of = map_neighbors(id_to_province)
    nearby = {}
    for owner, water_ids in starting_waters.items():
        targets = collections.defaultdict(set)
        for water_id, _steps in tiles_in_reach(water_ids, neighbors_of, max_water_tiles - 1, is_ocean):
            for neighbor_id in neighbors_of(water_id):
                neighbor = id_to_province.get(neighbor_id)
                if not neighbor or is_water_province(neighbor):
                    continue
                target = neighbor.get("owner")
                if target and target != owner and target not in c.UNPLAYABLE_NATIONS:
                    targets[target].add(neighbor_id)
        nearby[owner] = dict(targets)
    return nearby


def can_release_nations_for(context, country_id):
    """Permit own-country releases or local spectator releases for a selected country."""
    world_state = world_for(context)
    session_state = session_for(context)
    if (country_id not in world_state.nation_data or country_id in c.UNPLAYABLE_NATIONS
            or session_state.is_editor or session_state.tactical_mode):
        return False
    if session_state.player_country == "Spectator":
        return not session_state.is_networked
    return country_id == session_state.player_country


def can_use_spectator_country_actions(context):
    """Permit immediate country changes only during local spectator planning."""
    session_state = session_for(context)
    return (session_state.player_country == "Spectator"
            and not (session_state.is_editor or session_state.tactical_mode or session_state.selection_mode
                     or session_state.ai_is_thinking or session_state.viewing_ai_moves
                     or session_state.is_refreshing or session_state.is_saving
                     or session_state.is_networked))


def realtime_turn_open(context):
    """Whether the viewer may still change their own draft this turn.

    Outside real-time multiplayer there is no shared turn to close. In a real-time
    game the player must be in the turn phase, unsubmitted, and not eliminated.
    """
    if not session_for(context).is_realtime:
        return True
    session = context.realtime_session
    player = session.players.get(context.realtime_player_id) if session else None
    return bool(session and session.phase == "TURN" and player
                and not player.submitted and not player.eliminated)


def require_realtime_turn_open(context, subject):
    """Return realtime_turn_open, and tell the player why when it is closed."""
    if realtime_turn_open(context):
        return True
    context.show_feedback(f"Turn submitted or unavailable; unsubmit to change {subject}.")
    return False


def _release_cores(province, nation_data):
    cores = province.get("cores", [])
    return [core for core in cores if nation_data.get(core, {}).get("release_source") not in cores]


def puppet_release_candidates(master, map_data, nation_data):
    """List release sources on owned land, with copied cores folded into their source."""
    return {core for province in map_data.values() if province.get("owner") == master and not is_water_province(province)
            for core in _release_cores(province, nation_data) if core != master and core not in c.UNPLAYABLE_NATIONS}


def get_puppet_release_provinces(master, core_nation, map_data, keep_cores=False, release_queue=(), *, nation_data=None):
    """Return eligible land after earlier queued releases take their territory."""
    if (core_nation == master or core_nation in c.UNPLAYABLE_NATIONS
            or master in c.UNPLAYABLE_NATIONS):
        return []
    return [province for province in map_data.values()
            if province.get("owner") == master and not is_water_province(province)
            and core_nation in _release_cores(province, nation_data or {})
            and not (keep_cores and master in province.get("cores", []))
            and not any(entry["core_nation"] in province.get("cores", [])
                        and not (entry.get("keep_cores", False) and master in province.get("cores", []))
                        for entry in release_queue)]


def get_living_nations(map_data):
    """Scans the map and returns a set of all nations that currently own at least one province."""
    active_nations = set()
    for prov in map_data.values():
        owner = prov.get("owner")
        if owner and owner not in c.UNPLAYABLE_NATIONS:
            active_nations.add(owner)
    return active_nations


def playable_start_countries(map_data, nation_data):
    """Return the sorted countries that a new game can start as.

    As on the map's country selection, a country must own territory and be playable.
    """
    return sorted(country for country in get_living_nations(map_data)
                  if isinstance(nation_data.get(country), dict) and nation_data[country].get("is_playable"))


INTERESTING_COUNTRY_RANKS = ("major", "minor")


def ordered_interesting_countries(entries):
    """List majors before minors and keep the scenario order within each rank."""
    return [entry for rank in INTERESTING_COUNTRY_RANKS for entry in entries if entry["rank"] == rank]


def playable_interesting_countries(entries, map_data, nation_data):
    """Return the scenario recommendations available at game start."""
    if not entries:
        return []
    playable = set(playable_start_countries(map_data, nation_data))
    return ordered_interesting_countries([entry for entry in entries if entry["country"] in playable])


def is_government_in_exile(nation, map_data, nation_data):
    """Whether a faction member has lost its territory but still exists politically.

    Exile is deliberately derived instead of saved.  A faction member becomes a
    government in exile the moment its last province changes hands and ceases
    to be one immediately when an allied capture restores a province.  Keeping
    no duplicate flag avoids a stale ``in_exile`` value after either event.
    """
    return (nation not in c.UNPLAYABLE_NATIONS
            and bool(queries.get_country_faction(nation, nation_data))
            and nation not in queries.get_living_nations(map_data))


def get_politically_active_nations(map_data, nation_data):
    """Returns territorial nations plus faction-backed governments in exile.

    Territorial ownership still controls economy, production, and ordinary AI
    activity.  This broader set is only for state that an exiled government
    continues to own: its faction membership, wars, diplomacy, and units.
    """
    active_nations = queries.get_living_nations(map_data)
    active_nations.update(
        nation for nation, data in nation_data.items()
        if isinstance(data, dict)
        and nation not in c.UNPLAYABLE_NATIONS
        and queries.get_country_faction(nation, nation_data))
    return active_nations


def get_active_playable_nations(map_data, nation_data):
    """Returns the sorted-by-id list of playable nations that currently own at least one province."""
    if not map_data:
        return []
    active_owners = set(p.get("owner") for p in map_data.values())
    return [cid for cid, data in nation_data.items() if data.get("is_playable") and cid in active_owners]


def cleanup_ghost_wars(nation_data, active_nations):
    """Wipes wars for defunct nations while retaining faction governments in exile."""
    for nation, data in nation_data.items():
        if "at_war_with" in data:
            if nation not in active_nations:
                data["at_war_with"] = []
            else:
                data["at_war_with"] = [enemy for enemy in data["at_war_with"] if enemy in active_nations]


def is_occupying_all_cores(nation, target_nation, map_data):
    """Returns True if 'nation' occupies ALL cores of 'target_nation'."""
    has_cores = False
    for prov in map_data.values():
        if target_nation in prov.get("cores", []):
            has_cores = True
            if prov.get("owner") != nation:
                return False
    return has_cores


def is_occupying_tiles(nation, tile_ids_str, id_to_province):
    """Check ownership of each valid province ID in the scenario field."""
    province_ids = parse_province_ids(tile_ids_str)
    return bool(province_ids) and all((province := id_to_province.get(province_id)) and province.get("owner") == nation
                                     for province_id in province_ids)


def is_playable(nation, nation_data):
    """Safely checks if a nation exists and is a playable entity."""
    if nation in c.UNPLAYABLE_NATIONS:
        return False
    return nation_data.get(nation, {}).get("is_playable", False)


def is_foreign_playable(owner, player_country, nation_data):
    """Returns True if the owner is a valid, playable foreign nation."""
    if player_country not in nation_data:
        return False
    return owner != player_country and owner in nation_data and nation_data[owner].get("is_playable", False)


def is_ai_commanded(context, country):
    """Whether the AI, and no human player, gives this country's units their orders this turn."""
    session_state = session_for(context)
    if country in (session_state.submitted_moves or ()) or country in (session_state.multiplayer_protected_countries or ()):
        return False
    # --- TACTICAL OVERRIDE ---
    # Give the AI full command of the country's macro strategy
    if session_state.tactical_mode:
        return True
    # Account for potential hotseat active_players lists or standard player_country setups
    return country not in (session_state.active_players or [session_state.player_country])


def unit_planning_country(context, unit):
    """The country whose AI plan moves this unit. An AI country's volunteers move with their host's army."""
    commander = queries.unit_command_country(unit, world_for(context).nation_data)
    host = unit.get("volunteer_host")
    return host if host and is_ai_commanded(context, commander) else commander


def get_active_ai_nations(context, *, randomize=True):
    """Returns a list of all playable, active AI nations (excluding the human player)."""
    world_state = world_for(context)
    ai_nations = []

    # Cross-reference with nations that actually own territory
    living_nations = queries.get_living_nations(world_state.map_data)

    for name, data in world_state.nation_data.items():
        if name in living_nations and name not in c.UNPLAYABLE_NATIONS and data.get("is_playable") and is_ai_commanded(context, name):
            ai_nations.append(name)
            
    # Randomize the order the AI processes countries
    if randomize:
        random.shuffle(ai_nations)
    
    return ai_nations


def was_original_owner(prov, nation, nation_data):
    """True if the tile belonged to `nation` before the current war started.

    The shared war border records account for signed cessions. Cores supply
    the legacy fallback for provinces without a recorded owner.
    """
    recorded = faction_records.recorded_pre_war_owner(nation_data, prov["id"])
    return recorded == nation if recorded else nation in prov.get("cores", [])


def parse_peace_frozen_ids(peace_type):
    """Pulls the explicitly demanded/surrendered province ids out of a peace string."""
    match = re.search(r'\(Territories (?:demanded|surrendered): ([\d, ]+)', peace_type)
    if not match:
        return []
    return [int(x.strip()) for x in match.group(1).split(",") if x.strip().isdigit()]


def get_peace_winner_loser(peace_type, proposer, target):
    """Returns (winner, loser) for a treaty type, so the preview and the
    execution can never disagree about which side is taking territory."""
    return (proposer, target) if peace_type.startswith(c.PEACE_DEMAND_CLAIMS) else (target, proposer)


def unique_country_name(base_name, nation_data):
    """Return base_name, or base_name with the lowest free number from 2, so no two countries show one name."""
    taken = {data.get("name", country) for country, data in nation_data.items() if isinstance(data, dict)}
    name, suffix = base_name, 2
    while name in taken:
        name = f"{base_name} {suffix}"
        suffix += 1
    return name


def blank_country_state():
    """Diplomacy, subject and order fields of a country with no wars, master, queues or messages."""
    return {"at_war_with": [], "pending_diplomacy": {}, "diplo_responses": {}, "draft_lists": {},
            "claim_queue": [], "revoke_queue": [], "return_queue": [], "release_puppet_queue": [],
            "master": "", "puppet_type": "", "spawned_territories": []}


def new_country_record(name, color, research, **fields):
    """A new playable country. Rebellions, tactical independence and puppet releases share it.

    `fields` add to or replace the defaults, for example a starting stockpile or wars.
    """
    record = {"name": name, "color": list(color), "flag_data": "DEFAULT", "is_playable": True,
              "research": copy.deepcopy(research), "claims": [], "puppets": [], "inbox": [],
              **{resource: 0 for resource in c.ECON_RESOURCE_KEYS}, **blank_country_state()}
    record.update(fields)
    return record

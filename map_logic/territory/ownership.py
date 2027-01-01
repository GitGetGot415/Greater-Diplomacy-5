
# Faction actions use territory retirement. Import faction mutations locally to avoid that reciprocal dependency.

from data.state_access import world_for, session_for
import data.constants as c
from data.io import country_io
from ui.rendering import map_utils, refresh_map

from data import queries
from map_logic.diplomacy import faction_leadership, faction_records


def apply_editor_territory_brush(context, province, remove=False, *, before_change=None):
    """Apply Brush or Paint to territory or cores. Return changed map layers."""
    world_state = world_for(context)
    session_state = session_for(context)

    mode = context.editor_mode
    if (not session_state.is_editor or not queries.editor_brush_supports_fill(mode)
            or not province or province.get("owner") in c.WATER_COUNTRIES):
        return set()
    # Collect the full region before changing its owner or cores.
    targets = (queries.get_editor_paint_region(province, world_state.id_to_province, mode)
               if context.editor_selection_tool == "PAINT" else [province])
    country = context.brush_country
    layers = set()
    fill = context.editor_selection_tool == "PAINT"
    for index, target in enumerate(targets):
        if mode == "NATION":
            if not remove and target.get("owner") != country:
                if before_change and not layers:
                    before_change()
                # A fill has one previous owner. Check its remaining land once.
                conquer_province(context, target, country,
                                 refresh_visuals=not fill,
                                 check_landless=not fill or index == len(targets) - 1)
                layers.update(("political", "relations", "factions", "faction_territories"))
        else:
            cores = target.get("cores", [])
            if remove:
                if country not in cores:
                    continue
                change = remove_core
            elif country in c.UNOWNED_LAND_OWNERS:
                if not cores:
                    continue
                change = None
            else:
                if country in cores:
                    continue
                change = add_core
            if before_change and not layers:
                before_change()
            if change is None:
                clear_cores(context, target, refresh_visuals=not fill)
            else:
                change(context, target, country, refresh_visuals=not fill)
            context.centers_need_update = True
            layers.add("cores")
    return layers


def conquest_owner(context, province, new_owner):
    """Apply the integrated-subject rule to an incoming conquest owner."""
    countries = world_for(context).nation_data
    if session_for(context).is_editor or new_owner not in countries:
        return new_owner
    return queries.resolve_integrated_puppet_owner(province, new_owner, countries)


def conquer_province(context, province, new_owner, *, refresh_visuals=True, check_landless=True,
                     apply_capture_rules=True):
    """Apply ownership. Batch callers can defer visuals and retirement.

    Spectator country removal can bypass capture rerouting and new claims.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    if province:
        if apply_capture_rules:
            new_owner = conquest_owner(context, province, new_owner)

        # --- NEW: If you ever lose a territory, you immediately get a claim on it ---
        old_owner = province.get("owner", "Unclaimed")
        if (apply_capture_rules and old_owner not in c.UNPLAYABLE_COUNTRIES
                and old_owner != new_owner and not session_state.is_editor):
            add_claim(context, province, old_owner)

        # 1. Logic Update
        province["owner"] = new_owner
        
        # --- BUGFIX: Clear coring progress on capture ---
        if "building_queue" in province:
            province["building_queue"] = [q for q in province["building_queue"] if q.get("order_type") != "CORE"]
        
        # 2. Visual Update
        if (refresh_visuals and context.presentation_enabled
                and not session_state.viewing_ai_moves and not session_state.ai_is_thinking):
            countries_dict = country_io.get_country_colors()
            new_color = list(countries_dict.get(new_owner, (255, 255, 255))) # Fallback to white if unclaimed
            
            new_color = map_utils.avoid_chroma(new_color)
            
            refresh_map.invalidate_map_surface_cache(context, "political_map")
            map_utils.update_single_province_surface(
                context.political_map, 
                context, 
                province["map_color"], 
                new_color
            )
            
            # 3. Sync the active view
            if context.map_mode == "POLITICAL":
                context.active_map = context.political_map
                
        # 4. UPDATE COUNTRY CENTER FOR TEXT RENDERING
        # Flag this for an update later rather than doing the heavy math instantly
        context.centers_need_update = True

        # --- A puppet that had no land shares its master's wars again ---
        if (old_owner != new_owner and not session_state.is_editor
                and world_state.nation_data.get(new_owner, {}).get("master")
                and not any(p is not province and p.get("owner") == new_owner for p in world_state.map_data.values())):
            # Local import: puppet_actions imports this module.
            from map_logic.diplomacy.puppet_actions import join_master_wars
            join_master_wars(world_state.nation_data, new_owner)

        # --- A country that just lost its last province leaves the world stage ---
        if check_landless and old_owner != new_owner and old_owner in world_state.nation_data:
            landless = not any(p.get("owner") == old_owner
                               for p in world_state.map_data.values())
            if landless:
                retire_landless_country(context, old_owner, new_owner=new_owner)


def transfer_units(context, successors):
    """Give every unit of each country to its successor. `successors` is {country: successor}."""
    for province in world_for(context).map_data.values():
        for unit in province.get("units", []):
            successor = successors.get(unit.get("owner"))
            if successor:
                for member in queries.units_with_air_cargo([unit]):
                    member.pop("volunteer_host", None)
                    member.pop("volunteer_origin_id", None)
                queries.set_unit_owner(unit, successor, context=context)


def transfer_scenario_province(context, province, recipient, *, settlement=False, expected_owner=None, required_controller=None):
    """Apply a scripted capture or an exact transfer with an optional owner check."""
    if not province:
        return "Province is unavailable."
    if required_controller is not None and province.get("owner") != required_controller:
        return "This country does not control the province."
    settlement = settlement or expected_owner is not None
    if settlement:
        if queries.is_water_province(province):
            return "Province is unavailable."
        owner = province.get("owner")
        if owner == recipient:
            return "Province is already owned by this country."
        if expected_owner is not None and owner != expected_owner:
            return "Province has changed owners."
    conquer_province(context, province, recipient, apply_capture_rules=not settlement)
    if settlement:
        province["_turn_start_owner"] = recipient
    return ""


def retire_exhausted_factions(context):
    """Retire every member of a faction that no longer has any territory.

    The faction action clears shared membership and border history; routing the
    former members back through ``retire_landless_country`` then applies the
    ordinary per-country cleanup consistently, whether collapse happened after
    a capture or was discovered while loading a save.
    """
    world_state = world_for(context)
    # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
    from map_logic.diplomacy.faction_actions import disband_exhausted_factions

    dissolved = disband_exhausted_factions(
        world_state.map_data, world_state.nation_data)
    for _faction, members in dissolved:
        for member in members:
            if member in world_state.nation_data:
                retire_landless_country(context, member)
    return dissolved


def retire_landless_country(context, country, *, force=False, new_owner=None):
    """Retires a landless country unless its faction sustains it in exile.

    force=True permits annexation to end a faction-backed exile. `new_owner` is
    the country that took the last province.

    Two jobs used to be one, behind a gate that only opened for a puppet the
    player had created or a rebellion put down mid-war. Everything else -- an
    ordinary conquest, or annexing a puppet the scenario shipped with -- left a
    landless country sitting on its faction's roster forever: saves/Tannu Tuva
    Gone but not forgotten had three of them, only one of which was a puppet.

    A faction member is the exception: it remains as a government in exile.
    Faction membership is the canonical backing for that status, so it retains
    its wars, diplomacy, pre-war border record, and units until it regains
    territory.  Only the harder half -- erasing cores and the country itself --
    stays behind the original gate for non-faction countries. That is the
    distinction the two kinds of integrated puppet are meant to have: one the
    scenario authored keeps its cores when you annex it, one you created and
    re-annexed does not. One that another country conquered keeps them while its
    master has land, so that a peace can restore it.
    """
    world_state = world_for(context)
    data = world_state.nation_data.get(country)
    if data is None:
        return

    # In the editor a country sits at zero provinces all the time -- that is
    # what repainting one looks like halfway through -- so losing its treaties
    # for it would be destructive rather than tidy. Only the erase-entirely
    # half below still runs there, as it always has.
    if not session_for(context).is_editor:
        # A faction can restore territory to its original member through the
        # normal faction-core transfer rule. Do not dissolve the very
        # membership and historical border record that make that possible --
        # unless every member is already landless. In that case there is no
        # possible restorer, so retire the whole exhausted roster now instead
        # of allowing a dead bloc to remain at war indefinitely.
        if queries.get_country_faction(country, world_state.nation_data) and not force:
            retire_exhausted_factions(context)
            # Either the roster was exhausted and this country has already been
            # retired by the helper, or another member still owns land and it
            # remains a valid government in exile.
            return

        # Nobody is still allied with, at war with, or in a bloc with a country
        # that no longer holds any ground.
        # Treaty execution can itself capture the last province of a country.
        from map_logic.diplomacy import peace_scope, treaty_effects, war_actions
        # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
        from map_logic.diplomacy.faction_actions import leave_faction
        fac = queries.get_country_faction(country, world_state.nation_data)
        was_leader = queries.is_faction_leader(country, world_state.nation_data)
        if fac:
            leave_faction(world_state.nation_data, country)
            # A bloc is negotiated with through whoever runs it, so a faction
            # that loses its leader to a conquest and is given no replacement is
            # a faction nobody can ever make peace with -- see
            # faction_leadership.promote. The chair moves the moment the last
            # province falls rather than waiting for the next tick, because the
            # player may well be trying to settle with that bloc this turn.
            if was_leader:
                faction_leadership.promote(context, fac)

        # Its own proposals die with it. Territory changes hands in phase 2 and
        # diplomacy resolves in phase 1, so an offer queued before the last
        # province fell would otherwise still land the turn after -- which is
        # how a dead Luxembourg founded "The Luxembourg Pact" on turn 15 of a
        # test run and reappeared on a roster it had just been taken off.
        data["pending_diplomacy"] = {}
        data["diplo_responses"] = {}
        for opponent in list(data.get("peace_choices", {})):
            treaty_effects.close_peace_choice(world_state.nation_data, country, opponent)
            treaty_effects.close_peace_choice(world_state.nation_data, opponent, country)

        # The link to its master stays on both sides, so a puppet that gets its
        # land back is a puppet again. Annexation ends the link itself.
        for n_id, n_data in list(world_state.nation_data.items()):
            if not isinstance(n_data, dict) or n_id == country:
                continue
            war_actions.sever_military_access(world_state.nation_data, country, n_id)
            if country in n_data.get("at_war_with", []):
                n_data["at_war_with"].remove(country)
            peace_offer = n_data.get("pending_diplomacy", {}).get(country)
            if isinstance(peace_offer, dict) and peace_offer.get("action") == peace_scope.PEACE_ACTION:
                treaty_effects.withdraw_peace_offer(world_state.nation_data, n_id, country, peace_offer)
            for dict_key in ["pending_diplomacy", "diplo_responses", "diplo_cooldowns",
                             "truces", "draft_lists"]:
                if country in n_data.get(dict_key, {}):
                    del n_data[dict_key][country]

        borders = faction_records.pre_war_map(world_state.nation_data, fac)
        if borders is not None:
            borders.pop(country, None)

    # --- Only for a puppet the player created, or a rebellion put down while
    # the war was still running: erase the cores and the country with them. ---
    should_delete = bool(data.get("is_created_integrated_puppet", False))
    master = data.get("master")
    if (should_delete and not force and not session_for(context).is_editor
            and master in queries.get_politically_active_countries(world_state.map_data, world_state.nation_data)):
        if new_owner == master:
            # process_dead_countries cannot find the master of a deleted country.
            transfer_units(context, {country: master})
        else:
            should_delete = False
    if data.get("is_rebellion", False) and data.get("at_war_with", []):
        should_delete = True
    if not should_delete:
        return

    for p in world_state.map_data.values():
        if country in p.get("cores", []):
            p["cores"].remove(country)
            refresh_core_tint(context, p, p["cores"])

    for n_id, n_data in list(world_state.nation_data.items()):
        if not isinstance(n_data, dict):
            continue
        if country in n_data.get("puppets", []):
            n_data["puppets"].remove(country)
        if n_data.get("master") == country:
            n_data["master"] = ""
            n_data["puppet_type"] = ""
        for dict_key in ["relations", "wargoals"]:
            if country in n_data.get(dict_key, {}):
                del n_data[dict_key][country]
        # Remove messages sent by the dead entity to avoid ghost notifications
        if "inbox" in n_data:
            n_data["inbox"] = [msg for msg in n_data["inbox"]
                               if msg.get("sender") != country]

    del world_state.nation_data[country]

def get_mixed_core_color(cores):
    """Helper function to average the colors of all cores on a tile."""
    countries_dict = country_io.get_country_colors() 
    if not cores:
        return (255, 255, 255)
    if len(cores) == 1:
        return map_utils.avoid_chroma(countries_dict.get(cores[0], (255, 255, 255)))
        
    r = g = b = valid = 0
    for core in cores:
        col = countries_dict.get(core)
        if col:
            r += col[0]; g += col[1]; b += col[2]
            valid += 1
            
    color = (r // valid, g // valid, b // valid) if valid > 0 else (255, 255, 255)
    return map_utils.avoid_chroma(color)

def refresh_core_tint(context, province, cores=None):
    """Repaints one tile on the cores overlay after its core list changed.

    Four callers -- add, remove, clear, and wiping a dead country's cores -- each
    carried this same three-line ritual, including the "don't repaint while the
    AI is moving" guard that keeps the overlay from flickering mid-turn.
    Pass cores=None to paint the blank tile the eraser leaves behind.
    """
    session_state = session_for(context)
    if (not context.presentation_enabled
            or session_state.viewing_ai_moves or session_state.ai_is_thinking):
        return
    color = get_mixed_core_color(cores) if cores is not None else (255, 255, 255)
    refresh_map.invalidate_map_surface_cache(context, "cores_map")
    map_utils.update_single_province_surface(
        context.cores_map, context, province["map_color"], color)
    if context.map_mode == "CORES":
        context.active_map = context.cores_map


def add_core(context, province, country, *, refresh_visuals=True, primary=True):
    if province and country:
        cores = province.setdefault("cores", [])
        if country not in cores:
            if primary:
                cores.insert(0, country)
            else:
                cores.append(country)
        
        if refresh_visuals:
            refresh_core_tint(context, province, cores)

def remove_core(context, province, country, *, refresh_visuals=True):
    if province and country:
        cores = province.setdefault("cores", [])
        if country in cores:
            cores.remove(country)
        
        if refresh_visuals:
            refresh_core_tint(context, province, cores)

def clear_cores(context, province, *, refresh_visuals=True):
    """Wipes all cores from the tile for the Unclaimed Eraser brush."""
    if province:
        province["cores"] = []
        
        if refresh_visuals:
            refresh_core_tint(context, province)

def add_claim(context, province, country):
    world_state = world_for(context)
    if province and country:
        prov_id = province["id"]
        claims = world_state.nation_data.setdefault(country, {}).setdefault("claims", [])
        if prov_id not in claims:
            claims.append(prov_id)
        # Force a label text realignment
        context.centers_need_update = True


def queue_scenario_claim(world, country_id, province_id):
    """Start a claim from a scenario effect and return a reason when it is skipped."""
    province = world.id_to_province.get(province_id)
    if not province or queries.is_water_province(province) or province.get("owner") in c.UNPLAYABLE_COUNTRIES:
        return "Province is unavailable."
    if province.get("owner") == country_id:
        return "Province is already owned by this country."
    country = world.nation_data[country_id]
    if province_id in country.get("claims", []):
        return "Province is already claimed."
    queue = country.setdefault("claim_queue", [])
    if any(item["prov_id"] == province_id for item in queue):
        return "Claim is already in progress."
    queue.append({"prov_id": province_id, "turns_left": c.CLAIM_TURN_NON_CORE})
    return ""


def remove_claim(context, province, country):
    world_state = world_for(context)
    if province and country:
        prov_id = province["id"]
        claims = world_state.nation_data.get(country, {}).get("claims", [])
        if prov_id in claims:
            claims.remove(prov_id)
        context.centers_need_update = True

def clear_claims(context, province):
    world_state = world_for(context)
    if province:
        prov_id = province["id"]
        for n_data in world_state.nation_data.values():
            claims = n_data.get("claims", [])
            if prov_id in claims:
                claims.remove(prov_id)
        context.centers_need_update = True

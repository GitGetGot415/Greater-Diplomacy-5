"""Per-country summaries and shared-economy views."""

import copy
import data.constants as c
from data.state_access import session_for, world_for
from map_logic import politics
from data.queries.diplomacy import get_enemies
from data.queries.factions import are_in_same_faction, get_faction_members
from data.queries.countries import get_country_display_name, get_viewing_country
from data.queries.unit_info import units_with_air_cargo
from data.queries.economy import (get_conscription_rate, get_country_damage_multiplier, get_fuel_conversion_rate,
                                  get_research_funding_rate, get_research_funding_spent)
from data import queries


def get_nation_provinces_and_units(nation, map_data):
    """Returns a tuple of (list_of_provinces, list_of_units) owned by the nation."""
    owned_provs = []
    owned_units = []
    for prov in map_data.values():
        if prov.get("owner") == nation:
            owned_provs.append(prov)
        for unit in units_with_air_cargo(prov.get("units", [])):
            if unit.get("owner") == nation:
                owned_units.append((unit, prov))
    return owned_provs, owned_units


def get_queued_production(nation, map_data, nation_data):
    """List every order in a nation's unit and building queues.

    Only the first order in each queue makes progress each turn, so "turns" adds
    the orders ahead of it. A battle in the province pauses both queues.
    """
    entries = []
    for province in map_data.values():
        if province.get("owner") != nation:
            continue
        paused = queries.is_province_in_active_combat(province, nation_data)
        for queue in ("unit_queue", "building_queue"):
            turns = 0
            for position, item in enumerate(province.get(queue, ()), 1):
                turns += max(1, item["turns_remaining"])
                entries.append({"province": province, "queue": queue, "item": item, "position": position,
                                "turns": turns, "paused": paused})
    return entries


def get_factories(nation, map_data):
    """List a nation's provinces with a finished factory, busy or idle."""
    factories = []
    for province in map_data.values():
        if province.get("owner") != nation or not queries.has_basic_factory(province):
            continue
        name = max((building for building in province["buildings"] if "Factory" in building),
                   key=lambda building: queries.get_industry({"buildings": [building]}))
        factories.append({"province": province, "name": name, "level": queries.get_industry(province)})
    return factories


def shares_country_economy(viewer, country_id, nation_data):
    """Share economics with the same country, faction members, and direct subjects or masters."""
    if (viewer not in nation_data or country_id not in nation_data
            or viewer in c.UNPLAYABLE_NATIONS or country_id in c.UNPLAYABLE_NATIONS):
        return False
    return (viewer == country_id or are_in_same_faction(viewer, country_id, nation_data)
            or nation_data[country_id].get("master") == viewer
            or nation_data[viewer].get("master") == country_id)


def _country_economy_summary(country, income, expenses, breakdown):
    return {
        "available": True,
        "conscription": get_conscription_rate(country),
        "conversion": get_fuel_conversion_rate(country),
        "research_funding_rate": get_research_funding_rate(country),
        "research_funding_spent": get_research_funding_spent(breakdown),
        "resources": [{"resource": resource, "stockpile": country.get(resource, 0),
                       "income": income[resource], "expenses": expenses[resource],
                       "net": income[resource] - expenses[resource]}
                      for resource in c.ECON_RESOURCE_KEYS],
    }


def get_shared_country_economy_summaries(viewer, map_data, nation_data, *, context=None):
    """Prepare permitted foreign totals before a network view removes private source data."""
    if context is None:
        context = nation_data
    shared = [country_id for country_id in nation_data
              if country_id != viewer and shares_country_economy(viewer, country_id, nation_data)]
    if not shared:
        return {}
    # Projection can initialize siphon rates. Do not change the authoritative state.
    economies = queries.calculate_all_economies(map_data, copy.deepcopy(nation_data), context=context)
    summaries = {}
    for country_id in shared:
        economy = economies[country_id]
        summaries[country_id] = _country_economy_summary(
            nation_data[country_id], economy["total_inc"], economy["upkeep"], economy["breakdown"])
    return summaries


def can_view_country_economy(context, country_id):
    """Permit shared economics and unrestricted local inspection."""
    world_state = world_for(context)
    session_state = session_for(context)
    viewer = get_viewing_country(context)
    if viewer == c.TOURNAMENT_SPECTATOR:
        return False
    if shares_country_economy(viewer, country_id, world_state.nation_data):
        return True
    if session_state.is_networked:
        return False
    if session_state.is_editor or viewer in ("Spectator", "Editor"):
        return True
    return not queries.fog_of_war_enabled(world_state.scenario_settings)


def can_view_complete_army(context, country_id):
    """Allow private military information to the owner and unrestricted local viewers."""
    session = session_for(context)
    viewer = get_viewing_country(context)
    if viewer == c.TOURNAMENT_SPECTATOR:
        return False
    if not session.is_networked and (session.is_editor or viewer in ("Spectator", "Editor")):
        return True
    return country_id == viewer and not session.tactical_mode


def get_country_summary(context, country_id):
    """Build a read-only country summary from information available to its viewer.

    Foreign military totals count visible units, including the cargo of visible aircraft.
    Economy figures use the existing projections only when private information is available.
    Call this when opening the summary, never during frame rendering.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    # Local import: avoids a circular import with map_logic.system32.combat_rules.
    from map_logic.system32 import combat_rules

    nation_data = world_state.nation_data
    if country_id not in nation_data or country_id in c.UNPLAYABLE_NATIONS:
        raise ValueError("Choose a country to view its summary.")
    country = nation_data[country_id]
    viewer = get_viewing_country(context)
    networked = session_state.is_networked
    complete_army = can_view_complete_army(context, country_id)
    fog = queries.fog_of_war_enabled(world_state.scenario_settings)
    units = []
    for province in world_state.map_data.values():
        if (not complete_army and fog
                and not queries.is_province_visible(context, province["id"])):
            continue
        visible_units = province.get("units", [])
        if not complete_army:
            visible_units = queries.filter_visible_units(visible_units, viewer, province, nation_data)
        units.extend(unit for unit in units_with_air_cargo(visible_units) if unit.get("owner") == country_id)

    economy_available = can_view_country_economy(context, country_id)
    economy = {"available": False, "resources": []}
    if economy_available:
        # Older local maps and test doubles have no network presentation cache.
        shared_economies = getattr(context, "country_economy_summaries", {})
        if networked and country_id != viewer and country_id in shared_economies:
            economy = copy.deepcopy(shared_economies[country_id])
        elif not (session_state.is_realtime and country_id != viewer
                  and not context.realtime_server_map):
            # Remote clients without server totals keep the economy private.
            # Economy queries can initialize missing siphon rates. Inspection must
            # not initialize or change any saved country state.
            income, expenses, breakdown = queries.get_economy_projections(
                country_id, world_state.map_data, copy.deepcopy(nation_data), context=context)
            economy = _country_economy_summary(country, income, expenses, breakdown)

    faction = queries.get_country_faction(country_id, nation_data)
    policies = [{"name": politics.policy(policy_id)["name"], "status": state["status"],
                 "turns_remaining": state.get("turns_remaining", 0)}
                for policy_id, state in politics.policy_states(nation_data, country_id).items()]
    political_value = politics.value(nation_data, country_id)
    economic_value = politics.economic_value(nation_data, country_id)
    quality_value = politics.axis_value(nation_data, country_id, politics.QUALITY)
    strategy_value = politics.axis_value(nation_data, country_id, politics.STRATEGY)
    return {
        "country_id": country_id, "name": get_country_display_name(country_id, nation_data),
        "military": {
            "complete": complete_army, "unit_count": len(units),
            "raw_damage_output": combat_rules.volley(units),
            "damage_output": combat_rules.volley(units, nation_data=nation_data),
            "damage_multiplier": get_country_damage_multiplier(country_id, nation_data),
            "political_damage_multiplier": politics.damage_multiplier(nation_data, country_id),
            "conscription_damage_bonus": queries.get_conscription_damage_bonus(country),
        },
        "politics": {"label": politics.label(political_value),
                     "value": political_value,
                     # Directions are private; only the viewer's own country shows one.
                     "drift": politics.drift(nation_data, country_id) if complete_army or country_id == viewer else None,
                     "economic_value": economic_value,
                     "economic_label": politics.economic_label(economic_value),
                     "quality_value": quality_value,
                     "quality_label": politics.axis_label(politics.QUALITY, quality_value),
                     "strategy_value": strategy_value,
                     "strategy_label": politics.axis_label(politics.STRATEGY, strategy_value),
                     "tile_manpower_multiplier": politics.axis_effect(nation_data, country_id, "tile_manpower"),
                     "factory_multiplier": politics.factory_output_multiplier(nation_data, country_id),
                     "research_multiplier": politics.research_multiplier(nation_data, country_id),
                     "policies": policies},
        "diplomacy": {"faction": faction,
                      "faction_leader": queries.get_faction_leader(faction, nation_data) if faction else None,
                      "faction_members": get_faction_members(faction, nation_data) if faction else [],
                      "master": country.get("master", ""),
                      "puppets": list(country.get("puppets", [])),
                      "enemies": get_enemies(country_id, nation_data)},
        "economy": economy,
    }

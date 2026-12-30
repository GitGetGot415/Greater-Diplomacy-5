"""Where combat is taking place and which units a nation can see."""

import data.constants as c
import itertools
from data.state_access import world_for
from data.queries.diplomacy import are_at_war, get_enemies
from data import queries


def visible_hostile_units(context, viewer, province):
    """Living units visible to a country that is at war with them."""
    nation_data = world_for(context).nation_data
    return [unit for unit in filter_visible_units(province.get("units", ()), viewer, province, nation_data)
            if unit.get("health", 0) > 0 and are_at_war(viewer, get_unit_combat_owner(unit), nation_data)]


def get_unit_combat_owner(unit):
    """The diplomatic side a unit temporarily fights for.

    Volunteer units retain their donor in ``owner`` for commands and vision,
    while their host supplies their movement, combat, and capture allegiance.
    """
    return unit.get("volunteer_host") or unit.get("owner", "")


def controls_integrated_puppet(master, subject, nation_data):
    if not isinstance(master, str) or not master or not isinstance(subject, str) or master == subject:
        return False
    country = nation_data.get(subject, {})
    return (country.get("master") == master
            and country.get("puppet_type") == c.PUPPET_TYPE_INTEGRATED
            and subject in nation_data.get(master, {}).get("puppets", ()))


def unit_command_country(unit, nation_data):
    owner = unit.get("owner")
    commander = unit.get("puppet_commander")
    if commander and controls_integrated_puppet(commander, owner, nation_data):
        return commander
    return owner


def is_province_in_active_combat(province, nation_data):
    """Returns True if ANY units from mutually hostile nations occupy this province."""
    units = province.get("units", [])
    if len(units) < 2:
        return False
        
    owners_present = list(set(get_unit_combat_owner(u) for u in units
                              if get_unit_combat_owner(u)))
    
    # Optimized check using itertools
    return any(are_at_war(o1, o2, nation_data) for o1, o2 in itertools.combinations(owners_present, 2))


def is_nation_in_combat_here(nation, province, nation_data):
    """Returns True if the specified nation has units in the province that are actively engaged with enemy units."""
    units = province.get("units", [])
    enemies = get_enemies(nation, nation_data)
    return any(get_unit_combat_owner(u) in enemies for u in units)


def is_submarine_unit(unit_type):
    """Checks if a unit belongs to the Submarine family, at any research level."""
    return queries.get_original_name(unit_type).startswith("Submarine")


def is_unit_visible_to(unit, viewer_nation, province, nation_data):
    """Whether `viewer_nation` is allowed to see this unit, on top of ordinary fog of war.

    Spectator Mode can see submarines. For country views, submarines are
    visible to the owner and its allies, or during active combat in the province.
    """
    if not is_submarine_unit(unit.get("type", "")):
        return True
    if viewer_nation == c.TOURNAMENT_SPECTATOR:
        return False
    if viewer_nation == "Spectator" or viewer_nation not in nation_data:
        return True
    owner = unit.get("owner")
    if owner == viewer_nation or owner in queries.get_all_friendly_nations(viewer_nation, nation_data):
        return True
    return queries.is_province_in_active_combat(province, nation_data)


def filter_visible_units(units, viewer_nation, province, nation_data):
    """Returns `units` with any submarines `viewer_nation` may not see stripped out."""
    return [u for u in units if queries.is_unit_visible_to(u, viewer_nation, province, nation_data)]


def is_unit_visible_on_map(unit, viewer, province, nation_data, visible_provinces):
    """Apply province fog and unit visibility to a viewer's map records."""
    return (unit.get("owner") == viewer or unit_command_country(unit, nation_data) == viewer
            or (visible_provinces is None or province["id"] in visible_provinces)
            and queries.is_unit_visible_to(unit, viewer, province, nation_data))


def is_hostile_territory(moving_nation, target_owner, nation_data):
    """Checks if a nation is actively at war with the target territory."""
    if target_owner in c.UNPLAYABLE_NATIONS:
        return False
    return are_at_war(moving_nation, target_owner, nation_data)


# Combat locations are always described from one nation's perspective.  These
# names deliberately match the map bubbles, but are rules-facing categories so
# future mechanics do not have to reimplement the fort-territory test.
COMBAT_LOCATION_DEFENSE = "defense"


COMBAT_LOCATION_OFFENSE = "offense"


COMBAT_LOCATION_GENERIC = "generic"

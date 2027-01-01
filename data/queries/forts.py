"""Fort levels, fort defense bonuses, and fort damage."""

import data.constants as c
from data.queries.factions import are_in_same_faction
from data.queries.combat_state import (
    COMBAT_LOCATION_DEFENSE,
    COMBAT_LOCATION_GENERIC,
    COMBAT_LOCATION_OFFENSE,
)
from data.queries.economy import refund_queue_item
from data import queries
from map_logic import politics


def fort_level_of(building):
    """The fort level that a building gives to its province, or 0. The shared library also has buildings that a world disables."""
    return queries.get_building_library().get(building, {}).get("fort_level", 0)


def get_fort_level(province):
    """Returns the highest completed fort level on a province, if any."""
    return max(map(fort_level_of, province.get("buildings", ())), default=0)


def strongest_fort(province):
    """The building that gives a province its fort level, or None."""
    return max(filter(fort_level_of, province.get("buildings", ())), key=fort_level_of, default=None)


def fort_after_damage(fort):
    """The building that a fort becomes after one hit: the one before it in its line, or None."""
    library = queries.get_building_library()
    previous = library[fort].get("req")
    return previous if queries.building_line(previous, library) == queries.building_line(fort, library) else None


def is_fort_defended_territory(province, country, nation_data):
    """Whether ``country`` would receive a fort's defense on this province.

    This does not require a fort or active combat.  It answers the durable
    territory rule shared by fort bonuses, combat presentation, and any future
    defense-side mechanics: a province protects its owner and faction members.
    """
    owner = province.get("owner")
    return bool(owner and country and
                (country == owner or are_in_same_faction(owner, country, nation_data)))


def combat_side_defends_tile(province, side_countries, nation_data):
    """Whether a combat side defends this province: it includes the owner or the owner's faction.

    When neither side qualifies, as in a fight on a third country's land, both sides are attacking.
    """
    return any(is_fort_defended_territory(province, country, nation_data)
               for country in side_countries)


def get_combat_location_category(province, perspective_country, nation_data,
                                 battle_units=None):
    """Classify a battle from the viewer's aligned side.

    A viewer who is not engaged on either side gets the generic shape. This
    includes spectators, editors, and countries merely observing a battle.
    The battle units are required to tell an aligned viewer which side is
    engaged and whether that side is defending the current land owner.
    """
    if (not battle_units or perspective_country is None
            or perspective_country in c.OBSERVERS):
        return COMBAT_LOCATION_GENERIC

    # Local import: avoids a circular import with map_logic.system32.combat_rules.
    from map_logic.system32 import combat_rules

    battle = combat_rules.build_battle(
        [battle_units], nation_data, terrain=province.get("terrain"))
    if not battle.lanes:
        return COMBAT_LOCATION_GENERIC

    friendly_countries = queries.get_all_friendly_countries(
        perspective_country, nation_data)

    def side_matches_viewer(side):
        return (any(country in friendly_countries for country in side.countries)
                or any(unit.get("owner") in friendly_countries
                       for unit in side.front + side.reserve))

    for lane in battle.lanes:
        for side in (lane.a, lane.b):
            if side_matches_viewer(side):
                return (COMBAT_LOCATION_DEFENSE
                        if combat_side_defends_tile(province, side.countries, nation_data)
                        else COMBAT_LOCATION_OFFENSE)

    return COMBAT_LOCATION_GENERIC


def damage_fort(province, nation_data, map_data=None, *, context=None):
    """Removes one fort level and cancels/refunds queued fort upgrades.

    The queue belongs to the province, while its construction cost was paid by
    the current tile owner.  Queue entries record the exact amount paid, so
    using ``refund_queue_item`` also keeps old saves and any applicable cost
    modifiers correct.

    Only the strongest fort takes the damage, because it gives the province its defense.
    Returns the new fort level, or ``None`` when the province had no fort.
    """
    if context is None:
        context = nation_data
    fort = strongest_fort(province)
    if fort is None:
        return None

    library = queries.get_building_library()
    line = queries.building_line(fort, library)
    weaker = fort_after_damage(fort)
    province["buildings"] = [b_name for b_name in province["buildings"] if queries.building_line(b_name, library) != line]
    if weaker:
        province["buildings"].append(weaker)

    queue = province.get("building_queue", [])
    if queue:
        owner = province.get("owner")
        owner_data = nation_data.get(owner, {}) if owner else {}
        kept_queue = []
        cancelled = False
        for item in queue:
            if (item.get("order_type") == "BUILDING"
                    and queries.building_line(item.get("item_name"), library) == line):
                refund_queue_item(owner_data, item, owner, map_data, context=context)
                cancelled = True
            else:
                kept_queue.append(item)
        if cancelled:
            province["building_queue"] = kept_queue

    return get_fort_level(province)


def get_fort_defense_bonus(province, unit, nation_data, combat_active=None):
    """Returns the fort defense bonus for a unit defending this province.

    Forts protect the province owner and countries in the owner's faction.  The
    bonus only exists while the tile is under attack; callers such as
    bombardment can pass ``combat_active=True`` because the attacker is not
    physically present in the province.
    """
    level = get_fort_level(province)
    if level <= 0:
        return 0

    if combat_active is None:
        combat_active = queries.is_province_in_active_combat(province, nation_data)
    if not combat_active:
        return 0

    if not is_fort_defended_territory(province, unit.get("owner"), nation_data):
        return 0
    # Apply the defending unit's national defense modifier to the fort bonus too.
    return level * c.FORT_DEFENSE_PER_LEVEL * politics.axis_policy_multiplier(nation_data, unit.get("owner"), "defense")

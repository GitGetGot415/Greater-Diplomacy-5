"""New units and buildings of mods. Each one copies one of the game's own units or buildings.

A new item is an entry of data/units.json or data/buildings.json with a new name and these fields:

    {"Flame Tank": {"based_on": "Medium Tank II", "levels": 3, "own_research": true, "attack": {"multiply": 1.5}}}

based_on        a unit or building of the game, or a family. A family starts at its first level
levels          the number of levels (default 1). Each one copies the next level of the original
own_research    true gives the item its own research (default). false unlocks each level with the original's research

The other fields change values, as for the game's own content. data/mod_changes.py applies them after all mods added
their items, so one mod can change the item of another mod.

Keep imports of queries and constants inside functions: constants imports data/mod_changes.py, which imports this module.
"""

import copy
import functools
import re
from typing import NamedTuple

import mod_loader

#: The fields that make an item. They are not values of the item.
ITEM_FIELDS = ("based_on", "levels", "own_research")
#: {mod data file: JSON cache key of the library that it adds items to}
LIBRARIES = {"units": "unit_library", "buildings": "building_library"}
NAME_LENGTH = 40
#: The research of a copy of something that needs no research, such as a fort.
NEW_RESEARCH = {"category": "INDUSTRY", "cost": 1200, "req": {}, "first_year": 1900}
#: Years between two levels that the original does not have.
YEAR_STEP = 5


class NewItem(NamedTuple):
    """One new unit or building."""
    file_name: str
    name: str
    #: {ID: its stats} for each level
    entries: dict
    #: The game's own entry that each level copies.
    originals: list
    #: The key and the data of the item's own research, or None.
    tech_key: str
    tech: dict
    #: (research, level) of the first level's original, or None. The new research starts with its appearance.
    original_research: tuple


class Addition(NamedTuple):
    """What a mod wants to add. It has an item or a problem."""
    mod_id: str
    file_name: str
    name: str
    item: NewItem = None
    problem: str = None


class _Level(NamedTuple):
    """One of the game's own levels, and what unlocks it."""
    name: str
    stats: dict
    tech: str = None
    level: int = 0
    year: int = None
    #: The one-time research that this level also needs, such as trucks.
    gate: str = None


def is_new_item(fields):
    return isinstance(fields, dict) and "based_on" in fields


def tech_key(name):
    """The research ID that belongs to a name. It also finds two names that differ only in capital letters."""
    return name.casefold().replace(" ", "_")


@functools.cache
def _shipped(cache_key):
    from data import queries
    return queries.read_shipped_json(cache_key)


def research_level(stats):
    """(research, its level, one-time research that comes first) that unlocks a unit or building. All are empty without research."""
    import data.constants as c
    details = stats.get("metadata", stats)
    research = details.get("research")
    if research is None:
        return None, 0, None
    tech = research["tech"]
    gate = c.VEHICLE_INFANTRY_GATES.get(tech)
    if gate:
        # Vehicle infantry needs one research, and then follows the years of the infantry.
        tech = "infantry_type"
    if "level" in research:
        return tech, research["level"], gate
    # A mod can move the year of a unit, which then keeps the year of the game.
    return tech, _shipped("tech_tree")[tech]["years"].index(details.get("own_year", research["year"])) + 1, gate


@functools.cache
def families(file_name):
    """{family: its _Levels in order} of the game's own units or buildings."""
    from data.mod_changes import content_family
    tree, cache_key, found = _shipped("tech_tree"), LIBRARIES[file_name], {}
    for name, stats in _shipped(cache_key).items():
        tech, number, gate = research_level(stats)
        level = _Level(name, stats, tech, number, tree[tech]["years"][number - 1], gate) if tech else _Level(name, stats)
        found.setdefault(content_family(cache_key, name, stats), []).append(level)
    if file_name == "units":
        for levels in found.values():
            levels.sort(key=lambda level: level.stats["metadata"]["tier_order"])
    return found


@functools.cache
def _used_names():
    """The research ID form of every name that the game uses."""
    names = {*_shipped("tech_tree")}
    for file_name, cache_key in LIBRARIES.items():
        for name, stats in _shipped(cache_key).items():
            names |= {tech_key(name), tech_key(stats.get("metadata", {}).get("family", name))}
        names |= set(map(tech_key, families(file_name)))
    return names


def is_new_name(name):
    """Whether no unit, building, or research of the game has this name."""
    return tech_key(name) not in _used_names()


def name_problem(name, others=()):
    """Why a new item cannot have this name, or None. `others` has the names of the other new items."""
    from data.queries.unit_info import base_item_name_from_text
    if not isinstance(name, str) or not re.fullmatch(r"[^\W_](?:[^\W_]|[ .'&-](?! ))*", name) or name.endswith((" ", ".")):
        return "A name can have letters, numbers, spaces, and the signs - ' & and a period inside the name."
    if len(name) > NAME_LENGTH:
        return f"A name can have {NAME_LENGTH} characters."
    # The game adds the level to a name, and reads convoys and trucks from it.
    if base_item_name_from_text(name) != name or name.startswith(("Convoy", "Truck")):
        return "The game uses names like this one for levels, convoys, and trucks."
    if not is_new_name(name) or tech_key(name) in map(tech_key, others):
        return f"There is already a {name}."
    return None


def find_original(file_name, based_on):
    """(family, index of its level) of what a new item copies, or None."""
    for family, levels in families(file_name).items():
        for index, level in enumerate(levels):
            if level.name == based_on:
                return family, index
    return (based_on, 0) if based_on in families(file_name) else None


def max_levels(file_name, based_on, own_research):
    """The highest number of levels that a new item can have. Without its own research it needs the original's levels."""
    import data.constants as c
    family, start = find_original(file_name, based_on)
    levels = families(file_name)[family][start:]
    return min(len(c.ROMAN_NUMERALS), len(_years(levels, None) if own_research else levels))


def _years(levels, count):
    """The strictly increasing years of new research, or as many as fit for a count of None."""
    import data.constants as c
    known = [level.year for level in levels if level.year is not None] or [NEW_RESEARCH["first_year"]]
    if levels[0].gate:
        # Not before the research that it needs.
        later = max(0, _shipped("tech_tree")[levels[0].gate]["years"][0] - known[0])
        known = [year + later for year in known]
    step = known[-1] - known[-2] if len(known) > 1 else YEAR_STEP
    years = []
    while len(years) != count:
        year = known[len(years)] if len(years) < len(known) else years[-1] + step
        if year > c.END_YEAR:
            break
        years.append(year)
    return years


def new_item(file_name, name, fields):
    """Make the NewItem of one entry in a mod's data. Raises ValueError for fields that do not fit."""
    import data.constants as c
    based_on, count, own_research = fields["based_on"], fields.get("levels", 1), fields.get("own_research", True)
    found = find_original(file_name, based_on) if isinstance(based_on, str) else None
    if found is None:
        raise ValueError(f"based_on: the game has no {based_on}")
    if type(own_research) is not bool:
        raise ValueError("own_research: use true or false")
    limit = max_levels(file_name, based_on, own_research)
    if type(count) is not int or not 1 <= count <= limit:
        raise ValueError(f"levels: use a whole number from 1 to {limit}")
    family, start = found
    levels = families(file_name)[family][start:]
    # Levels after the last one of the original repeat it.
    originals = [levels[min(index, len(levels) - 1)] for index in range(count)]
    key = tech_key(name) if own_research else None
    make = _new_unit if file_name == "units" else _new_building
    entries, previous = {}, None
    for number, original in enumerate(originals, 1):
        entry_name = f"{name} {c.ROMAN_NUMERALS[number]}" if file_name == "units" else f"{name} Lvl {number}"
        entries[entry_name] = make(name, original, number, count, key, previous)
        previous = entry_name
    first = originals[0]
    tech = _new_research(name, levels, list(entries)) if own_research else None
    return NewItem(file_name, name, entries, [level.name for level in originals], key, tech,
                   None if first.tech is None else (first.gate, 1) if first.gate else (first.tech, first.level))


def _new_unit(name, original, number, count, key, _previous):
    import data.constants as c
    stats, roman = copy.deepcopy(original.stats), c.ROMAN_NUMERALS[number]
    metadata = stats["metadata"]
    metadata.update(based_on=original.name, original_family=metadata["family"], family=name, settings_family=name,
                    display_name=name if count == 1 else f"{name} {roman}", tier_kind="roman", tier_label=roman,
                    division_suffix="" if count == 1 else roman)
    if key:
        requirement = {"tech": key, "level": number}
        metadata.update(tier_order=number, research=requirement, requirements=[dict(requirement)])
    else:
        metadata["shares_research"] = True
    return stats


def _new_building(name, original, number, _count, key, previous):
    from data.queries.economy import DYNAMIC_COST_BUILDINGS, basic_factory_cost
    stats = copy.deepcopy(original.stats)
    if original.name in DYNAMIC_COST_BUILDINGS:
        # The game calculates this price for its own building only.
        stats.update(basic_factory_cost(0))
    stats.update(based_on=original.name, line=name, req=previous or "null")
    if key:
        stats["research"] = {"tech": key, "level": number}
    else:
        stats["shares_research"] = True
    return stats


def _new_research(name, levels, entry_names):
    first, tree = levels[0], _shipped("tech_tree")
    original = tree[first.gate or first.tech] if first.tech else NEW_RESEARCH
    if first.gate:
        requirement = {first.gate: 1}
    elif first.level > 1:
        requirement = {first.tech: first.level - 1}
    else:
        requirement = copy.deepcopy(original["req"])
    return {"category": original["category"], "max_lvl": len(entry_names), "cost": original["cost"], "req": requirement,
            "years": _years(levels, len(entry_names)), "display_name": name,
            "level_names": {str(number): entry for number, entry in enumerate(entry_names, 1)}}


def shares_research(stats):
    """Whether another unit or building needs the same research, because this one is a copy without its own."""
    return stats.get("metadata", stats).get("shares_research", False)


def additions(mods):
    """The Addition of each new item in a list of mods, in order. The first mod with a name keeps it."""
    found, names = [], []
    for mod in mods:
        for file_name in LIBRARIES:
            for name, fields in mod.data.get(file_name, {}).items():
                if not is_new_item(fields):
                    continue
                item, problem = None, name_problem(name, names)
                if not problem:
                    try:
                        item = new_item(file_name, name, fields)
                        names.append(name)
                    except ValueError as error:
                        problem = str(error)
                found.append(Addition(mod.id, file_name, name, item, problem))
    return found


def active_items():
    """The NewItems of the mods that are in effect now."""
    return [addition.item for addition in additions(mod_loader.active_mods()) if addition.item]


def add_items(cache_key, library, items):
    """Put the new items in one of the game's libraries."""
    for item in items:
        if LIBRARIES[item.file_name] == cache_key:
            library.update(item.entries)
        elif cache_key == "tech_tree" and item.tech:
            library[item.tech_key] = item.tech

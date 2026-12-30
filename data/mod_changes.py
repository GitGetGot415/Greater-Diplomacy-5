"""Apply the data changes of mods to the game's content.

A mod's data folder holds up to one file per kind of content. Each file names only what the mod changes:

    data/units.json       {"Infantry": {"attack": {"multiply": 1.2}, "cost_materials": {"add": -50}}}
    data/buildings.json   {"Factory": {"prod_materials": {"add": 10}}, "Factory Lvl 3": {"time": 8}}
    data/research.json    {"cavalry": {"cost": {"set": 900}, "unit_training.health": 120}}
    data/rules.json       {"RATIFICATION_TURNS": 2}
    data/text.json        {"TIMEOUT": ["No answer.", "Time is up."]}
    data/events.json      {"a1b2c3": {"name": "Early War", "country": "", "trigger_type": "Both", "fire_once": true,
                                      "conditions": [...], "actions": [...]}}

In units and buildings, a name is a family or one exact entry. Exact entries apply after families.
An event has the format of a scenario's scripted events. A country runs it, and "" means every country.
Its key is its ID: games save it, so do not change it.
A dot reads a value inside another value. A plain value means "set". Multiply runs before add.
Changes run in mod order, so several mods can change the same value.

A change that does not fit this version of the game is skipped and reported. It never stops the game.
Keep imports of queries and constants inside functions: constants imports this module.
"""

import math
import string
import json
from typing import NamedTuple

import mod_loader

#: {JSON cache key: name of the mod file that changes it}
CONTENT_FILES = {"unit_library": "units", "building_library": "buildings", "tech_tree": "research", "ai_responses": "text"}
RULES_FILE = "rules"
EVENTS_FILE = "events"
OPERATIONS = ("set", "multiply", "add")

#: Lowest values that the rules can use. Every other content number can be 0.
MINIMUMS = {"health": 1, "speed": 1, "time": 1, "production_time": 1, "bombard_range": 1, "air_range_px": 1,
            "unit_training.turns": 1}

#: Names of content values in the Mod Maker. A value that is not here shows its own name.
FIELD_LABELS = {
    "health": "HP", "attack": "ATK", "defense": "DEF", "speed": "Speed", "production_time": "Production Turns",
    "time": "Construction Turns", "cost": "Research Cost",
    "cost_materials": "Materials Cost", "cost_manpower": "Manpower Cost", "cost_fuel": "Fuel Cost",
    "prod_materials": "Materials Income", "prod_manpower": "Manpower Income", "prod_fuel": "Fuel Income",
    "bombard_attack": "Bombardment ATK", "bombard_range": "Bombardment Range",
    "aircraft_capacity": "Aircraft Capacity", "air_range_px": "Air Range", "air_attack_multiplier": "Air Damage",
    "air_transport_capacity": "Transport Capacity",
    "unit_training.turns": "Training Turns", "unit_training.health": "Training HP",
    "building_output_bonuses.0.flat_outputs.materials": "Materials per Building",
    "building_output_bonuses.0.outputs.materials": "Materials Bonus",
    "building_cost_modifiers.0.increase": "Building Cost Increase",
}
#: Values that link content together. The Mod Maker does not show them, because a changed one breaks research or units.
HIDDEN_FIELDS = {"metadata", "order", "years", "max_lvl", "req", "level_reqs", "level_names", "level_icons"}


class Rule(NamedTuple):
    label: str
    category: str
    minimum: float
    maximum: float


#: {name in data/constants.py: how the Mod Maker shows it}. A data mod can change only these rules.
#: Every reader must use c.NAME inside a function, because a changed rule applies without a restart.
#: Mods store the names, so do not rename a rule here without a conversion.
RULES = {
    "CONTESTED_PROVINCE_OUTPUT_MULTIPLIER": Rule("Contested Province Output", "Economy", 0, 1),
    "CORE_BASE_COST_MANPOWER": Rule("Core Base Cost (Manpower)", "Economy", 0, 1_000_000),
    "CORE_SCALING_COST_MANPOWER": Rule("Core Extra Cost (Manpower)", "Economy", 0, 1_000_000),
    "BASIC_FACTORY_BASE_COST_X": Rule("Basic Factory Base Cost", "Economy", 0, 1_000_000),
    "BASIC_FACTORY_COST_MULTIPLIER": Rule("Basic Factory Extra Cost", "Economy", 0, 1_000_000),
    "CONSCRIPTION_RATIO": Rule("Materials per Manpower", "Economy", 0, 10),
    "FUEL_CONVERSION_RATIO": Rule("Fuel per Materials", "Economy", 0.001, 10),
    "BASE_RESEARCH_POINTS_PER_DAY": Rule("Research Points per Day", "Research", 0, 10_000),
    "FACTION_RESEARCH_BONUS_PER_MEMBER": Rule("Faction Research Bonus per Member", "Research", 0, 10),
    "FACTION_RESEARCH_BONUS_CAP": Rule("Faction Research Bonus Limit", "Research", 0, 10),
    "CLAIM_TURN_NON_CORE": Rule("Turns to Fabricate a Claim", "Diplomacy", 1, 100),
    "RATIFICATION_TURNS": Rule("Turns to Ratify Peace", "Diplomacy", 1, 100),
    "DEAL_DEMILITARIZE_TURNS": Rule("Demilitarization Turns", "Diplomacy", 1, 1000),
    "FACTION_CHALLENGE_TURNS": Rule("Turns to Challenge a Faction Leader", "Diplomacy", 1, 1000),
    "FACTION_CHALLENGE_MARGIN": Rule("Strength to Challenge a Faction Leader", "Diplomacy", 0, 100),
    "MAX_PUPPET_SIPHON": Rule("Highest Puppet Siphon", "Diplomacy", 0, 1),
    "FORT_DEFENSE_PER_LEVEL": Rule("Fort DEF per Level", "Combat", 0, 1000),
    "AIR_STACK_EFFICIENCY_PENALTY": Rule("Air Stack Penalty", "Combat", 0, 1),
    "CONSCRIPTION_MAX_DAMAGE_BONUS": Rule("Highest Conscription Damage Bonus", "Combat", 0, 10),
    "CONVOY_MAX_HP": Rule("Convoy HP", "Combat", 1, 1_000_000),
    "CONVOY_ATK": Rule("Convoy ATK", "Combat", 0, 1_000_000),
    "CONVOY_DEF": Rule("Convoy DEF", "Combat", 0, 1_000_000),
    "TRUCK_MAX_HP": Rule("Truck HP", "Combat", 1, 1_000_000),
    "TRUCK_ATK": Rule("Truck ATK", "Combat", 0, 1_000_000),
    "TRUCK_DEF": Rule("Truck DEF", "Combat", 0, 1_000_000),
    "REBELLION_MIN_MILITIA": Rule("Fewest Rebel Militia", "Rebellions", 1, 100),
    "REBELLION_MAX_MILITIA": Rule("Most Rebel Militia", "Rebellions", 1, 100),
    "REBELLION_MAX_SPREAD_DISTANCE": Rule("Rebellion Spread Distance", "Rebellions", 0, 100),
}

#: The game's own rule values, kept so that turning a mod off restores them.
_base_rules = {}
#: [(mod ID, event ID, event)] from every active mod, in mod order.
_events = []
#: {mod ID: [messages]} for changes that do not fit this version of the game.
_problems = {}


def problems(mod_id):
    """What the game skipped in an active mod's data."""
    return [message for messages in _problems.get(mod_id, {}).values() for message in messages]


# ============================================================================ #
#                                ONE VALUE                                     #
# ============================================================================ #

def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def changed_value(value, change, minimum=None, maximum=None):
    """The value after one change. Raises ValueError when the change does not fit the value.

    A whole number stays whole.
    """
    if not isinstance(change, dict):
        change = {"set": change}
    if not change or set(change) - set(OPERATIONS):
        raise ValueError(f"use {', '.join(OPERATIONS[:-1])}, or {OPERATIONS[-1]}")
    if not _is_number(value):
        if set(change) != {"set"}:
            raise ValueError("only a number can use multiply or add")
        return _changed_text(value, change["set"])
    if not all(_is_number(part) for part in change.values()):
        raise ValueError("a number is necessary")
    result = change.get("set", value) * change.get("multiply", 1) + change.get("add", 0)
    if not math.isfinite(result):
        raise ValueError("the result is too large")
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    if isinstance(value, int):
        return round(result)
    return result


def _changed_text(value, new):
    if isinstance(value, bool) or value is None:
        if type(new) is not type(value):
            raise ValueError("the value must have the same type")
    elif isinstance(value, (str, list)):
        # AI text is one line or a list of lines, and a mod can use either.
        if not isinstance(new, str) and not (isinstance(new, list) and new):
            raise ValueError("text or a list is necessary")
    else:
        raise ValueError("this value cannot change")
    return new


# ============================================================================ #
#                                 CONTENT                                      #
# ============================================================================ #

def content_family(cache_key, name, entry):
    """The family name that changes a whole group of units or buildings. Research has no families."""
    from data.queries.unit_info import base_item_name_from_text
    if cache_key == "unit_library":
        metadata = entry.get("metadata", {})
        return metadata.get("settings_family") or metadata.get("family") or base_item_name_from_text(name)
    return base_item_name_from_text(name) if cache_key == "building_library" else name


def read_library(path, cache_key):
    """Read a complete library file with the active mods' changes.

    The cached library can contain a loaded game's settings or omit its disabled families.
    """
    with open(path, encoding="utf-8") as handle:
        library = json.load(handle)
    change_content(cache_key, library)
    return library


def change_content(cache_key, library):
    """Apply every active mod's changes to one freshly read library, in place."""
    file_name = CONTENT_FILES.get(cache_key)
    mods = [mod for mod in mod_loader.active_mods() if file_name in mod.data]
    if not mods:
        return
    families = {}
    if cache_key != "ai_responses":
        for name, entry in library.items():
            families.setdefault(content_family(cache_key, name, entry), []).append(name)
    for mod in mods:
        messages = []
        changes = mod.data[file_name]
        # Families first, so a mod can change a family and then one member.
        for name in sorted(changes, key=lambda name: name in library):
            fields = changes[name]
            if cache_key == "ai_responses":
                _change_text(library, name, fields, messages)
                continue
            members = [name] if name in library else families.get(name)
            if not members:
                messages.append(f"{file_name}: there is no {name}")
            elif not isinstance(fields, dict):
                messages.append(f"{file_name}: {name} needs a list of fields")
            else:
                _change_fields(library, members, name, fields, file_name, messages)
        _report(mod.id, file_name, messages)


def _change_fields(library, members, name, fields, file_name, messages):
    for field, change in fields.items():
        error, changed = f"there is no {field}", False
        for member in members:
            owner, key = _find_field(library[member], field)
            if owner is None:
                continue
            try:
                owner[key] = changed_value(owner[key], change, minimum=MINIMUMS.get(field, 0))
                changed = True
            except ValueError as problem:
                error = f"{field}: {problem}"
        if not changed:
            messages.append(f"{file_name}: {name}: {error}")


def number_fields(entry):
    """The dotted name of every number that the Mod Maker shows for one unit, building, or research."""
    def walk(value, prefix):
        for key, part in value.items() if isinstance(value, dict) else enumerate(value):
            if isinstance(part, (dict, list)):
                yield from walk(part, f"{prefix}{key}.")
            elif _is_number(part):
                yield f"{prefix}{key}"
    for key, value in entry.items():
        if key not in HIDDEN_FIELDS:
            yield from walk({key: value}, "")


def field_label(field):
    return FIELD_LABELS.get(field) or field.rsplit(".", 1)[-1].replace("_", " ").title()


def field_value(entry, field):
    """The value of a dotted field, or None when the entry does not have it."""
    owner, key = _find_field(entry, field)
    return None if owner is None else owner[key]


def _find_field(entry, field):
    """The dict or list that holds a dotted field, and its key there."""
    *parents, last = field.split(".")
    owner = entry
    for part in (*parents, None):
        if isinstance(owner, list):
            key = last if part is None else part
            if not key.isdigit() or int(key) >= len(owner):
                return None, None
            if part is None:
                return owner, int(key)
            owner = owner[int(part)]
        elif not isinstance(owner, dict):
            return None, None
        elif part is not None:
            if part not in owner:
                return None, None
            owner = owner[part]
    return (owner, last) if last in owner else (None, None)


def _change_text(library, name, entry, messages):
    if name not in library or name.startswith("_"):
        messages.append(f"text: there is no {name}")
        return
    problem = text_problem(library[name], entry)
    if problem:
        messages.append(f"text: {name}: {problem}")
    else:
        library[name] = entry


def text_groups(entry):
    """[(conditions, lines)] for one entry of data/json/ai_responses.json. Its notes describe the shapes of an entry."""
    if isinstance(entry, str):
        return [({}, [entry])]
    if not isinstance(entry, list):
        raise ValueError("text or a list is necessary")
    plain = [line for line in entry if not isinstance(line, dict)]
    groups = [(group.get("when") or {}, group.get("lines", [])) for group in entry if isinstance(group, dict)]
    groups = [(when, [lines] if isinstance(lines, str) else lines) for when, lines in groups]
    if plain:
        groups.append(({}, plain))
    if not groups or not all(isinstance(when, dict) and isinstance(lines, list) and lines
                             and all(isinstance(line, str) for line in lines) for when, lines in groups):
        raise ValueError("each group needs at least one line of text")
    return groups


def text_entry(groups):
    """The entry for [(conditions, lines)]. It is the opposite of text_groups."""
    if len(groups) == 1 and not groups[0][0]:
        lines = groups[0][1]
        return lines[0] if len(lines) == 1 else list(lines)
    return [{**({"when": when} if when else {}), "lines": list(lines)} for when, lines in groups]


def text_placeholders(entry):
    """The names that the lines of an entry write in braces, such as {"target"}. Raises ValueError for a wrong brace."""
    fields = [field for _when, lines in text_groups(entry) for line in lines
              for field in string.Formatter().parse(line) if field[1] is not None]
    if any(format_spec or conversion for _text, _name, format_spec, conversion in fields):
        raise ValueError("write only a name between braces")
    return {name for _text, name, _format_spec, _conversion in fields}


def text_problem(original, entry):
    """Why an entry cannot replace the game's own entry, or None. The game fills in only the original's placeholders."""
    allowed = text_placeholders(original)
    try:
        unknown = text_placeholders(entry) - allowed
    except ValueError as problem:
        return str(problem)
    if all(when for when, _lines in text_groups(entry)) and not all(when for when, _lines in text_groups(original)):
        return "one group must have no conditions"
    if unknown:
        return f"the game does not know {_braced(unknown)}" + (f". Use {_braced(allowed)}" if allowed else "")
    return None


def _braced(names):
    return ", ".join("{" + name + "}" for name in sorted(names))


# ============================================================================ #
#                                  RULES                                       #
# ============================================================================ #

def base_rule(name):
    """The game's own value of a rule, without mods."""
    return _base_rules[name]


def apply_rules(constants):
    """Set the rules in the names of data/constants.py. It calls this once, and reload_content calls it again."""
    for name in RULES:
        constants[name] = _base_rules.setdefault(name, constants[name])
    for mod in mod_loader.active_mods():
        messages = []
        for name, change in mod.data.get(RULES_FILE, {}).items():
            rule = RULES.get(name)
            if rule is None:
                messages.append(f"rules: there is no {name}")
                continue
            try:
                constants[name] = changed_value(constants[name], change, rule.minimum, rule.maximum)
            except ValueError as problem:
                messages.append(f"rules: {name}: {problem}")
        _report(mod.id, RULES_FILE, messages)


# ============================================================================ #
#                                 EVENTS                                       #
# ============================================================================ #

def events():
    """[(mod ID, event ID, event)] for the scripted events of the active mods. map_logic/ai/scripted_events.py runs them."""
    return _events


def drop_events(mod_id):
    """Stop the events of a mod until the mods load again."""
    _events[:] = [entry for entry in _events if entry[0] != mod_id]


def _event_problem(event):
    if not isinstance(event, dict):
        return "an event must be an object"
    if not isinstance(event.get("country", ""), str):
        return "country must be a country ID"
    for key in ("conditions", "actions"):
        rows = event.get(key)
        if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
            return f"{key} must be a list with at least one entry"
    return None


def load_events():
    """Collect the events of the active mods. data/constants.py starts this, and reload_content does it again."""
    _events.clear()
    for mod in mod_loader.active_mods():
        messages = []
        for event_id, event in mod.data.get(EVENTS_FILE, {}).items():
            problem = _event_problem(event)
            if problem:
                messages.append(f"{EVENTS_FILE}: {event_id}: {problem}")
            else:
                _events.append((mod.id, event_id, event))
        _report(mod.id, EVENTS_FILE, messages)


def _report(mod_id, file_name, messages):
    if messages != _problems.get(mod_id, {}).get(file_name, []):
        for message in messages:
            print(f"[WARN] Mod '{mod_id}': {message}")
    _problems.setdefault(mod_id, {})[file_name] = messages


def reload_content(game=None):
    """Read the mods' data again and apply it now.

    A loaded game gets the changes when it loads again, or now if it is `game`.
    """
    from data import runtime_rules
    from data import queries
    mod_loader.reload_data()
    apply_active_mods()
    if game is not None:
        runtime_rules.rebuild(game)
        queries.refresh_unit_stats(game.world.map_data, game.world.nation_data, queries.get_unit_library(game))


def apply_active_mods():
    """Give the constants, the events, and the content libraries the changes of the active mods."""
    import data.constants as c
    from data import queries
    _problems.clear()
    apply_rules(vars(c))
    load_events()
    queries.invalidate_unit_metadata()
    for cache_key in CONTENT_FILES:
        # In place, because screens keep references to these dictionaries.
        queries._load_cached_json(cache_key, reload=True)

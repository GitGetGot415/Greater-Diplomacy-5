"""Apply the data changes of mods to the game's content.

A mod's data folder holds up to one file per kind of content. Each file names only what the mod changes:

    data/units.json       {"Infantry": {"attack": {"multiply": 1.2}, "cost_materials": {"add": -50}}}
    data/buildings.json   {"Factory": {"prod_materials": {"add": 10}}, "Factory Lvl 3": {"time": 8}}
    data/research.json    {"cavalry": {"cost": {"set": 900}, "unit_training.health": 120}}
    data/rules.json       {"RATIFICATION_TURNS": 2, "BASE_YIELDS.manpower": 150}
    data/text.json        {"TIMEOUT": ["No answer.", "Time is up."]}
    data/research_display.json    {"cavalry": {"row": 2, "button_size": [150, 60], "icon_scale": 2.5}}

In units and buildings, a name is a family or one exact entry. Exact entries apply after families.
A dot reads a value inside another value. A plain value means "set". Multiply runs before add.
{"formula": "first * 1.05 ^ (level - 1)"} calculates the value of every level of a unit or building. FORMULA_WORDS has
its words, and data/formulas.py reads it. It can also use another unit or building: "jet_fighter * 2" has the same stat of the
Jet Fighter in the same year, and "jet_fighter_attack" has its attack.
A change of infantry or artillery also changes the units that follow it. data/unit_variants.py has their rules.
Changes run in mod order, so several mods can change the same value.

A name with a based_on field is a new unit or building. data/mod_items.py makes it. All mods add their items before the
first change, so a mod can change the item of another mod.

In research, "years": {"first": 1920, "gap": 4} gives every level its year. "years": {"add": 5} moves every level, and
"years.0": 1910 moves the first one. They run in this order. Levels after the last year of the timeline stay
locked, and the research screen shows them from late_years. Units that need a year of a research, such as infantry, move
with it. "category" is the tab.
research_display.json changes only how the research screen looks. data/research_display.py applies it.

A mod's code/main.js can change the same rules as rules.json. It runs after the mod's rules.json, and mod_javascript.py runs it.

A change that does not fit this version of the game is skipped and reported. It never stops the game.
Keep imports of queries and constants inside functions: constants imports this module.
"""

import bisect
import copy
import functools
import itertools
import math
import string
from typing import NamedTuple

import mod_javascript
import mod_loader
import modding
from data import formulas, mod_items, unit_variants
from data.packed_libraries import read_library_file

#: {JSON cache key: name of the mod file that changes it}
CONTENT_FILES = {"unit_library": "units", "building_library": "buildings", "tech_tree": "research", "ai_responses": "text"}
RULES_FILE = "rules"
RESEARCH_FILE = CONTENT_FILES["tech_tree"]
DISPLAY_FILE = "research_display"
OPERATIONS = ("set", "multiply", "add")
#: The operation that calculates every level of a unit or building. It cannot be together with OPERATIONS.
FORMULA = "formula"
#: {word that a formula can use: its meaning}
FORMULA_WORDS = {"level": "this level", "levels": "number of levels", "game": "the game's value", "first": "value at level 1",
                 "year": "year of this level"}
#: The years that a mod can type for a level. Every year has four digits.
YEAR_LIMITS = (1000, 9999)

#: Lowest values that the rules can use. Every other content number can be 0.
MINIMUMS = {"health": 1, "speed": 1, "time": 1, "production_time": 1, "bombard_range": 1, "air_range_px": 1,
            "unit_training.turns": 1, "fort_level": 1}

#: Names of content values in the Mod Maker. A value that is not here shows its own name.
FIELD_LABELS = {
    "health": "Max HP", "attack": "Attack", "defense": "Defense", "speed": "Speed", "production_time": "Production Turns",
    "time": "Construction Turns", "cost": "Research Cost",
    "cost_materials": "Materials Cost", "cost_manpower": "Manpower Cost", "cost_fuel": "Fuel Cost",
    "prod_materials": "Materials Income", "prod_manpower": "Manpower Income", "prod_fuel": "Fuel Income",
    "bombard_attack": "Bombardment Attack", "bombard_range": "Bombardment Range",
    "aircraft_capacity": "Aircraft Capacity", "air_range_px": "Air Range", "air_attack_multiplier": "Air Damage",
    "air_transport_capacity": "Transport Capacity", "air_damages_forts": "Damages Forts",
    "air_consumable": "Used Once", "air_interception_immune": "Immune to Interception", "fort_level": "Fort Level",
    "unit_training.turns": "Training Turns", "unit_training.health": "Training HP",
    "building_output_bonuses.0.flat_outputs.materials": "Materials per Building",
    "building_output_bonuses.0.outputs.materials": "Materials Bonus",
    "building_cost_modifiers.0.increase": "Building Cost Increase",
}
#: Values that link content together. The Mod Maker does not show them, because a changed one breaks research or units.
HIDDEN_FIELDS = {"metadata", "order", "years", "own_years", "late_years", "max_lvl", "req", "level_reqs", "level_names", "level_icons",
                 "research", "line", "based_on"}


class Stat(NamedTuple):
    """A stat that only some units have. A mod can add it to another unit where the game uses it."""
    section: str
    #: The value of a unit without the stat, or the name of the stat that the game uses in its place.
    default: object
    #: Whether the stat has an effect for a unit.
    applies: object


def _is_aircraft(stats):
    return bool(stats.get("air_role"))


def _is_ground_or_naval(stats):
    return "naval_unit" in stats and not _is_aircraft(stats)


#: {field: Stat}, in the order of the Mod Maker. Every other number of a unit is in the first section.
SPECIAL_STATS = {
    "bombard_attack": Stat("Bombardment", "attack", _is_ground_or_naval),
    "bombard_range": Stat("Bombardment", 0, _is_ground_or_naval),
    "aircraft_capacity": Stat("Carrier", 0, lambda stats: bool(stats.get("naval_unit"))),
    "air_range_px": Stat("Aircraft", 0, _is_aircraft),
    "air_attack_multiplier": Stat("Aircraft", 1.0, _is_aircraft),
    "air_transport_capacity": Stat("Aircraft", 0, _is_aircraft),
    "air_damages_forts": Stat("Aircraft", False, _is_aircraft),
    "air_consumable": Stat("Aircraft", False, _is_aircraft),
    "air_interception_immune": Stat("Aircraft", False, _is_aircraft),
}
BASIC_SECTION = "Basic"
#: Stats that keep a fraction, although some units have a whole number.
DECIMAL_STATS = {"air_attack_multiplier"}


class Rule(NamedTuple):
    label: str
    category: str
    minimum: float
    maximum: float
    #: The group inside the category, for a category with many rules.
    section: str = None


def _axis_rules(axis, ends, effects):
    """The rules of one politics axis: the value of each effect at both ends. `effects` has {effect: (label, minimum, maximum)}."""
    return {f"POLITICS_AXIS_EFFECTS.{axis}.{effect}.{index}": Rule(f"{label} ({end})", "Politics", minimum, maximum, axis.title())
            for effect, (label, minimum, maximum) in effects.items() for index, end in enumerate(ends)}


#: {name in the Game Rules section of data/constants.py: how the Mod Maker shows it}. Data and JavaScript can change only these rules.
#: A dot reads a value inside a table. Every reader must use c.NAME inside a function, because a changed rule applies
#: without a restart. Mods store the names, so a mod must change when a rule gets another name.
RULES = {
    "BASE_YIELDS.manpower": Rule("Province Manpower", "Economy", 0, 1_000_000),
    "BASE_YIELDS.materials": Rule("Province Materials", "Economy", 0, 1_000_000),
    "BASE_YIELDS.fuel": Rule("Province Fuel", "Economy", 0, 1_000_000),
    "COUNTRY_BASE_YIELDS.manpower": Rule("Country Manpower", "Economy", 0, 1_000_000),
    "COUNTRY_BASE_YIELDS.materials": Rule("Country Materials", "Economy", 0, 1_000_000),
    "COUNTRY_BASE_YIELDS.fuel": Rule("Country Fuel", "Economy", 0, 1_000_000),
    "CONTESTED_PROVINCE_OUTPUT_MULTIPLIER": Rule("Contested Province Output", "Economy", 0, 1),
    "NON_CORE_MULTIPLIERS.manpower": Rule("Non-Core Manpower Output", "Economy", 0, 10),
    "NON_CORE_MULTIPLIERS.materials": Rule("Non-Core Materials Output", "Economy", 0, 10),
    "NON_CORE_MULTIPLIERS.fuel": Rule("Non-Core Fuel Output", "Economy", 0, 10),
    "UPKEEP_MODIFIERS.manpower": Rule("Manpower Upkeep", "Economy", 0, 10),
    "UPKEEP_MODIFIERS.materials": Rule("Materials Upkeep", "Economy", 0, 10),
    "UPKEEP_MODIFIERS.fuel": Rule("Fuel Upkeep", "Economy", 0, 10),
    "GENERAL_RECRUITMENT_BONUS": Rule("General Recruitment Bonus", "Economy", 0, 1_000_000),
    "RESOURCE_REFINING_BONUS_PER_LVL": Rule("Resource Refining Bonus", "Economy", 0, 10),
    "FUEL_REFINING_CONVERSION_PER_LVL": Rule("Fuel Refining Bonus", "Economy", 0, 1),
    "BERGIUS_FUEL_BONUS": Rule("Bergius Process Bonus", "Economy", 0, 1_000_000),
    "CONSCRIPTION_RATIO": Rule("Materials per Manpower", "Economy", 0, 10),
    "FUEL_CONVERSION_RATIO": Rule("Fuel per Materials", "Economy", 0.001, 10),
    "CORE_BASE_COST_MANPOWER": Rule("Core Base Cost (Manpower)", "Economy", 0, 1_000_000),
    "CORE_SCALING_COST_MANPOWER": Rule("Core Extra Cost (Manpower)", "Economy", 0, 1_000_000),
    "CORE_CONSTRUCTION_TURNS": Rule("Turns to Core", "Economy", 1, 1000),
    "REMOVE_CORE_TURNS": Rule("Turns to Remove Cores", "Economy", 1, 1000),
    "BASIC_FACTORY_BASE_COST_X": Rule("Basic Factory Base Cost", "Economy", 0, 1_000_000),
    "BASIC_FACTORY_COST_MULTIPLIER": Rule("Basic Factory Extra Cost", "Economy", 0, 1_000_000),
    "BASE_RESEARCH_POINTS_PER_DAY": Rule("Research Points per Day", "Research", 0, 10_000),
    "RESEARCH_SLOTS": Rule("Research Slots", "Research", 1, 10),
    "EARLY_RESEARCH_MULTIPLIER": Rule("Research Speed 1 Year Early", "Research", 0.01, 1),
    "FACTION_RESEARCH_BONUS_PER_MEMBER": Rule("Faction Research Bonus per Member", "Research", 0, 10),
    "FACTION_RESEARCH_BONUS_CAP": Rule("Faction Research Bonus Limit", "Research", 0, 10),
    "CLAIM_TURN_NON_CORE": Rule("Turns to Fabricate a Claim", "Diplomacy", 1, 100),
    "RATIFICATION_TURNS": Rule("Turns to Ratify Peace", "Diplomacy", 1, 100),
    "DEAL_DEMILITARIZE_TURNS": Rule("Demilitarization Turns", "Diplomacy", 1, 1000),
    "DEAL_MAX_RESOURCE_TURNS": Rule("Turns of Income per Deal", "Diplomacy", 0, 100),
    "DEAL_MAX_AMOUNT_DIGITS": Rule("Most Digits in a Deal Payment", "Diplomacy", 1, 15),
    "FACTION_CHALLENGE_TURNS": Rule("Turns to Challenge a Faction Leader", "Diplomacy", 1, 1000),
    "FACTION_CHALLENGE_MARGIN": Rule("Strength to Challenge a Faction Leader", "Diplomacy", 0, 100),
    "MAX_PUPPET_SIPHON": Rule("Highest Puppet Siphon", "Diplomacy", 0, 1),
    "ECONOMY_POWER_DIVISOR": Rule("Economy per Point of Strength", "Diplomacy", 1, 1_000_000),
    "REL_MOD_AT_WAR": Rule("At War", "Relations", -200, 200),
    "REL_MOD_IN_FACTION": Rule("Same Faction", "Relations", -200, 200),
    "REL_MOD_RECENT_WAR": Rule("Recent War", "Relations", -200, 200),
    "REL_MOD_RECENT_FACTION": Rule("Recently Left Faction", "Relations", -200, 200),
    "REL_MOD_COMMON_ENEMY": Rule("Shared Enemy", "Relations", -200, 200),
    "REL_MOD_MASTER_OF": Rule("Master's View of Puppet", "Relations", -200, 200),
    "REL_MOD_PUPPET_OF": Rule("Puppet's View of Master", "Relations", -200, 200),
    "REL_MOD_DEPOSED": Rule("Replaced as Faction Leader", "Relations", -200, 200),
    "REL_MOD_PER_CLAIM": Rule("Each Claim", "Relations", -200, 0),
    "REL_MOD_MAX_CLAIM_PENALTY": Rule("Claims Limit", "Relations", -200, 0),
    "REL_MOD_TRADE_GAIN": Rule("Recent Trade", "Relations", 0, 200),
    "REL_MOD_MAX_TRADE_GAIN": Rule("Recent Trade Limit", "Relations", 0, 200),
    "REL_MOD_REMOVE_CORE": Rule("Removed Core", "Relations", -200, 0),
    "REL_MOD_MAX_REMOVE_CORE_PENALTY": Rule("Removed Cores Limit", "Relations", -200, 0),
    "FORT_DEFENSE_PER_LEVEL": Rule("Fort Defense per Level", "Combat", 0, 1000),
    "COMBAT_WIDTH": Rule("Combat Width", "Combat", 2, 200),
    "COMBAT_WIDTH_BY_TERRAIN.mountain": Rule("Combat Width (Mountain)", "Combat", 2, 200),
    "COMBAT_WIDTH_BY_TERRAIN.plains": Rule("Combat Width (Plains)", "Combat", 2, 200),
    "MIN_LANE_SLOTS_PER_SIDE": Rule("Fewest Units per Side", "Combat", 1, 100),
    "SUBMARINE_DAMAGE_BY_TERRAIN.ocean": Rule("Submarine Damage (Ocean)", "Combat", 0, 100),
    "AIR_STACK_EFFICIENCY_PENALTY": Rule("Air Stack Penalty", "Combat", 0, 1),
    "AIR_STACK_EFFICIENCY_BREAKPOINT": Rule("Large Air Stack Size", "Combat", 0, 1000),
    "AIR_STACK_LARGE_EFFICIENCY_BASE": Rule("Large Air Stack Efficiency", "Combat", 0, 1),
    "AIR_STACK_LARGE_EFFICIENCY_PENALTY": Rule("Large Air Stack Penalty", "Combat", 0, 1),
    "AIR_STACK_MIN_ATTACK_EFFICIENCY": Rule("Lowest Air Stack Efficiency", "Combat", 0, 1),
    "CONSCRIPTION_MAX_DAMAGE_BONUS": Rule("Highest Conscription Damage Bonus", "Combat", 0, 10),
    "CONVOY_MAX_HP": Rule("Convoy Max HP", "Combat", 1, 1_000_000),
    "CONVOY_ATK": Rule("Convoy Attack", "Combat", 0, 1_000_000),
    "CONVOY_DEF": Rule("Convoy Defense", "Combat", 0, 1_000_000),
    "TRUCK_MAX_HP": Rule("Truck Max HP", "Combat", 1, 1_000_000),
    "TRUCK_ATK": Rule("Truck Attack", "Combat", 0, 1_000_000),
    "TRUCK_DEF": Rule("Truck Defense", "Combat", 0, 1_000_000),
    "TRUCK_CONVERT_TURNS": Rule("Truck / Ship Conversion Turns", "Combat", 1, 1000),
    "AIR_DROP_RECOVERY_TURNS": Rule("Air Drop Recovery Turns", "Combat", 1, 1000),
    "SUPPLY_ATTRITION_RATE": Rule("HP Loss without Supply", "Combat", 0, 0.9),
    "REBELLION_MIN_MILITIA": Rule("Fewest Rebel Militia", "Rebellions", 1, 100),
    "REBELLION_MAX_MILITIA": Rule("Most Rebel Militia", "Rebellions", 1, 100),
    "REBELLION_SECONDARY_MILITIA": Rule("Militia in Second Province", "Rebellions", 0, 100),
    "REBELLION_TERTIARY_MILITIA": Rule("Militia in Third Province", "Rebellions", 0, 100),
    "REBELLION_MAX_SPREAD_DISTANCE": Rule("Rebellion Spread Distance", "Rebellions", 0, 100),
    "RUSHED_TRAINING_HEALTH_PENALTY": Rule("Rushed Training HP Penalty", "Combat", 0, 1),
    "POLITICS_STEP": Rule("Slider Steps per Turn", "Politics", 1, 20, "General"),
    "POLICY_ACTIVATION_TURNS": Rule("Turns to Start a Policy", "Politics", 1, 100, "General"),
    "POLICY_CANCELLATION_TURNS": Rule("Turns to Cancel a Policy", "Politics", 1, 100, "General"),
    **_axis_rules("political", ("Libertarian", "Authoritarian"), {
        "coring_turns": ("Coring Time", -1000, 1000),
        "coring_cost": ("Coring Cost", 0, 100),
        "remove_core_cost": ("Core Removal Cost", 0, 100),
        "research": ("Research", 0, 100),
        "reputation": ("Reputation", -200, 200),
    }),
    **_axis_rules("economic", ("Planned", "Market"), {
        "factory_output": ("Factory Output", 0, 100),
        "deposit_output": ("Deposits", 0, 100),
        "building_cost": ("Building Cost", 0, 100),
        "non_core_province_output": ("Non-Core Land", 0, 100),
        "non_core_building_output": ("Non-Core Buildings", 0, 100),
    }),
    **_axis_rules("quality", ("Numerous", "Professional"), {
        "damage": ("Damage", 0, 100),
        "tile_manpower": ("Province Manpower", 0, 100),
        "unit_upkeep": ("Unit Upkeep", 0, 100),
        "max_health": ("Max HP", 0.1, 100),
        "research_year_months": ("Research Timing (Months)", -1200, 1200),
    }),
    **_axis_rules("strategy", ("Offensive", "Defensive"), {
        "aircraft_range": ("Aircraft Range", 0, 100),
        "core_territory_damage": ("Core Damage", 0, 100),
        "non_core_territory_damage": ("Non-Core Damage", 0, 100),
        "defense": ("Defense", 0, 100),
        "fort_cost": ("Fort Cost", 0, 100),
    }),
    "AI_WAR_STRENGTH_THRESHOLD": Rule("Border Strength for War", "AI", 0, 100),
    "AI_GLOBAL_STRENGTH_THRESHOLD": Rule("Total Strength for War", "AI", 0, 100),
    "AI_DIPLO_COOLDOWN": Rule("Turns between Proposals", "AI", 0, 1000),
    "AI_WAR_COOLDOWN": Rule("Turns between War Declarations", "AI", 0, 1000),
    "AI_FACTION_MIN_TENURE": Rule("Turns before Leaving a Faction", "AI", 0, 1000),
    "AI_WEAK_NEIGHBOR_STRENGTH_RATIO": Rule("Strength of a Weak Neighbor", "AI", 0, 100),
    "AI_NEARBY_SEA_TILES": Rule("Nearby Sea Distance", "AI", 1, 20),
    "RANDOM_SCENARIO_MIN_INFANTRY": Rule("Fewest Infantry", "Random Scenarios", 0, 100),
    "RANDOM_SCENARIO_INFANTRY_PER_TANK": Rule("Infantry per Tank", "Random Scenarios", 0, 100),
    "RANDOM_SCENARIO_MIN_FACTORIES": Rule("Fewest Factories", "Random Scenarios", 0, 100),
}

#: The game's own rule values, kept so that turning a mod off restores them.
_base_rules = {}
#: The rule values after apply_rules last ran. A value that differs now comes from a mod's code.
_applied_rules = {}
#: Rule values that a mod's code set. They stay until the game restarts, as the code does.
_code_rules = {}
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


def is_formula(change):
    return isinstance(change, dict) and FORMULA in change


def level_values(entries, field):
    """{name: value} of one field in the levels that have it. `entries` has {name: stats} of all levels in order."""
    values = {name: field_value(entry, field) for name, entry in entries.items()}
    return {name: float(value) if field in DECIMAL_STATS else value for name, value in values.items() if value is not None}


def _level_year(entry, tree):
    """The year of the research that unlocks a unit or building, or None without research."""
    tech, level, _gate = mod_items.research_level(entry)
    years = shown_years(tree[tech]) if tech in tree else ()
    return years[level - 1] if 0 < level <= len(years) else None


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


@functools.cache
def research_items():
    """{"units" or "buildings": {item: its research}}: where the Mod Maker shows each entry of the research file.

    An item is the family that the research unlocks. Other research, such as an output bonus, is an item with its own name.
    Families with one shared research both have it. The result has only the game's own content, so it never changes.
    """
    import data.constants as c
    from data import queries
    tree, found = queries.read_shipped_json("tech_tree"), {}
    for cache_key in ("unit_library", "building_library"):
        items = found[CONTENT_FILES[cache_key]] = {}
        for name, entry in queries.read_shipped_json(cache_key).items():
            if cache_key == "unit_library":
                tech = entry["metadata"]["research"]["tech"]
                tech = c.VEHICLE_INFANTRY_GATES.get(tech, tech)
            else:
                tech, _level = queries.get_building_required_tech(name)
            techs = items.setdefault(content_family(cache_key, name, entry), [])
            if tech in tree and tech not in techs:
                techs.append(tech)
    linked = {tech for items in found.values() for techs in items.values() for tech in techs}
    for tech, entry in tree.items():
        if tech not in linked:
            found["buildings" if entry["category"] == "INDUSTRY" else "units"][tech] = [tech]
    return found


def read_library(path, cache_key):
    """Read a complete library file with the active mods' changes.

    The cached library can contain a loaded game's settings or omit its disabled families.
    """
    library = read_library_file(cache_key, path)
    change_content(cache_key, library)
    return library


def change_content(cache_key, library):
    """Apply every active mod's changes to one freshly read library, in place."""
    apply_changes(cache_key, library, mod_loader.active_mods(), _report)


def apply_changes(cache_key, library, mods, report=lambda mod_id, file_name, messages: None):
    """Apply the changes of a list of mods to one library, in place. `report` gets the changes that do not fit."""
    file_name = CONTENT_FILES.get(cache_key)
    additions = mod_items.additions(mods)
    mod_items.add_items(cache_key, library, [addition.item for addition in additions if addition.item])
    if cache_key == "unit_library":
        _move_unit_years(library, mods)

    @functools.cache
    def read_tree():
        """The tech tree after all mods, for the formulas that use years."""
        from data import queries
        tree = queries.read_shipped_json("tech_tree")
        apply_changes("tech_tree", tree, all_mods)
        return tree

    all_mods, mods = mods, [mod for mod in mods if file_name in mod.data]
    if not mods:
        return
    if cache_key in mod_items.LIBRARIES.values():
        changes = LibraryChanges(cache_key, library, mods, additions, read_tree)
        changes.apply()
        found = changes.messages()
    else:
        found = []
        for mod in mods:
            messages = []
            for name, fields in mod.data[file_name].items():
                if cache_key == "ai_responses":
                    _change_text(library, name, fields, messages)
                elif name not in library:
                    messages.append(f"{file_name}: there is no {name}")
                elif not isinstance(fields, dict):
                    messages.append(f"{file_name}: {name} needs a list of fields")
                else:
                    _change_research(library[name], name, fields, messages)
            found.append(messages)
    for mod, messages in zip(mods, found):
        report(mod.id, file_name, messages)
    if cache_key == "tech_tree":
        _leave_out_late_levels(library)


class _Step(NamedTuple):
    """One change in a data file: of a whole family, or of one level."""
    name: str
    field: str
    change: object
    #: The messages of its mod, and the place of this change in the file.
    messages: list
    order: int


class LibraryChanges:
    """The changes of a list of mods to the units or to the buildings.

    A formula can use the values of another family after all of its changes. Therefore the changes go value by value: first the
    values that others need. The changes of one value keep the order of the mods, with a whole family before its single levels.
    """

    def __init__(self, cache_key, library, mods, additions, read_tree):
        """`library` already has the new items. `read_tree` returns the tech tree with the changes of the mods."""
        self.cache_key, self.library, self._read_tree = cache_key, library, read_tree
        #: {family: names of its levels}
        self.families = {}
        for name, entry in library.items():
            self.families.setdefault(content_family(cache_key, name, entry), []).append(name)
        self._variants = unit_variants.VARIANTS if cache_key == "unit_library" else {}
        #: {(family, field): {level: the mistake in its last change}}
        self.problems = {}
        #: {value: its _Steps}. A value is a (family, field) from _value.
        self._steps, self._messages = {}, []
        self._done, self._copied = set(), set()
        self._formulas, self._needed_values, self._family_years = {}, {}, {}
        for mod in mods:
            refused = {addition.name: addition.problem for addition in additions
                       if addition.problem and (addition.mod_id, addition.file_name) == (mod.id, CONTENT_FILES[cache_key])}
            self._read_mod(mod.data.get(CONTENT_FILES[cache_key], {}), refused)

    def _read_mod(self, changes, refused):
        file_name, messages = CONTENT_FILES[self.cache_key], []
        self._messages.append(messages)
        family_of = {name: family for family, names in self.families.items() for name in names}
        order = itertools.count()
        # Families first, so a mod can change a family and then one member.
        for name in sorted(changes, key=lambda name: name in self.library):
            fields, family = changes[name], family_of.get(name, name)
            if name in refused:
                messages.append((next(order), f"{file_name}: {name}: {refused[name]}"))
            elif family not in self.families:
                messages.append((next(order), f"{file_name}: there is no {name}"))
            elif not isinstance(fields, dict):
                messages.append((next(order), f"{file_name}: {name} needs a list of fields"))
            else:
                # A unit without a bombardment attack starts from its regular attack. That is the value before this list of changes,
                # as the Mod Maker shows it, so the order in the file makes no difference.
                for field, change in sorted(fields.items(), key=lambda item: item[0] != "bombard_attack"):
                    if not (field in mod_items.ITEM_FIELDS and mod_items.is_new_item(fields)):
                        self._steps.setdefault(self._value(family, field), []).append(_Step(name, field, change, messages, next(order)))

    def messages(self):
        """[the messages of each mod, in the order of its file]"""
        return [[text for _order, text in sorted(messages)] for messages in self._messages]

    @staticmethod
    def _value(family, field):
        """(family, field) of a value. A stat that uses another one while a unit does not have it belongs to that one."""
        stat = SPECIAL_STATS.get(field)
        return family, stat.default if stat and isinstance(stat.default, str) else field

    # -- the words of other families -------------------------------------- #

    @functools.cached_property
    def words(self):
        """{word in a formula: (family, field)}. The field is None in the word of a family, which has the same stat of that family."""
        words, reserved = {}, {*FORMULA_WORDS, *formulas.FUNCTIONS, formulas.PIECEWISE}

        def add(word, reference):
            while word in words or word in reserved:
                word += "_"
            words[word] = reference
            return word

        family_words = {family: add(formulas.word(family), (family, None)) for family in self.families}
        for family, word in family_words.items():
            for field in self.stats(family):
                add(f"{word}_{field.replace('.', '_')}", (family, field))
        return words

    def stats(self, family):
        """The number fields of a family that the Mod Maker shows."""
        name = self.families[family][0]
        return [field for fields in stat_sections(self.cache_key, name, self.library[name]).values() for field in fields
                if _is_number(field_value(self.library[name], field))]

    def word_of(self, family, field, own_field):
        """The word for a stat of a family in the formula of `own_field`."""
        return next(word for word, reference in self.words.items() if reference == (family, None if field == own_field else field))

    def references(self, text, field):
        """[(word, family, stat)] for each word of another family in a formula of one field. The formula can have a mistake."""
        found = dict.fromkeys(word.lower() for word in formulas.WORD.findall(text))
        return [(word, *self._reference(word, field)) for word in found if word in self.words]

    def _reference(self, word, field):
        family, stat = self.words[word]
        return family, stat or field

    def _formula(self, text):
        if text not in self._formulas:
            self._formulas[text] = formulas.Formula(text, {**FORMULA_WORDS, **self.words})
        return self._formulas[text]

    # -- the order of the values ------------------------------------------ #

    def _needed(self, value):
        """The values that must be complete before the changes of this one."""
        if value in self._needed_values:
            return self._needed_values[value]
        needed = self._needed_values[value] = {base for _stat, base in self._followed(value)}
        for step in self._steps.get(value, ()):
            if is_formula(step.change):
                try:
                    formula = self._formula(step.change[FORMULA])
                except formulas.FormulaError:
                    continue
                needed.update(self._value(*self._reference(word, step.field)) for word in formula.words - FORMULA_WORDS.keys())
        return needed

    def _needs(self, value, wanted):
        """Whether a value needs another one, directly or through others."""
        found, waiting = set(), [value]
        while waiting:
            value = waiting.pop()
            if value == wanted:
                return True
            if value not in found:
                found.add(value)
                waiting += self._needed(value)
        return False

    def apply(self):
        for value in [*self._steps, *((family, stat) for family, variant in self._variants.items() if family in self.families for stat in variant.stats)]:
            self.resolve(*value)

    def resolve(self, family, field):
        """Do all changes of one value, after those of the values that it needs."""
        opened, waiting = set(), [(self._value(family, field), False)]
        while waiting:
            value, is_ready = waiting.pop()
            if value in self._done:
                continue
            if is_ready:
                self._done.add(value)
                self._follow_base(value)
                for step in self._steps.get(value, ()):
                    self._apply(value, step)
            elif value not in opened:
                opened.add(value)
                waiting.append((value, True))
                waiting += [(needed, False) for needed in self._needed(value)]

    # -- the changes ------------------------------------------------------ #

    def _entry(self, name):
        """One entry to change. The caller's own entries stay as they are, because the Mod Maker needs them again."""
        if name not in self._copied:
            self._copied.add(name)
            self.library[name] = copy.deepcopy(self.library[name])
        return self.library[name]

    def _followed(self, value):
        """[(stat, the value of the base that it follows)] for a unit that follows another one."""
        family, _field = value
        variant = self._variants.get(family)
        if variant is None or variant.base not in self.families:
            return []
        return [(stat, self._value(variant.base, source)) for stat, (source, *_rule) in variant.stats.items() if self._value(family, stat) == value]

    def _follow_base(self, value):
        """Give a unit the changes of the unit that it follows."""
        stats = [stat for stat, base in self._followed(value) if base in self._steps]
        if not stats:
            return
        family, variant = value[0], self._variants[value[0]]
        levels = {mod_items.research_level(self.library[name])[1]: name for name in self.families[variant.base]}
        for name in self.families[family]:
            base = levels.get(mod_items.research_level(self.library[name])[1])
            values = unit_variants.variant_stats(variant, self.library[base]) if base else {}
            for stat in stats:
                if stat in values:
                    change_field(self._entry(name), stat, values[stat])

    def _apply(self, value, step):
        file_name, family, field = CONTENT_FILES[self.cache_key], value[0], step.field
        problems = self.problems.setdefault((family, field), {})
        members = [step.name] if step.name in self.library else self.families[family]
        error, changed, new_values = f"there is no {field}", False, {}
        if is_formula(step.change):
            try:
                new_values = self._formula_values(value, field, step.change)
            except ValueError as problem:
                step.messages.append((step.order, f"{file_name}: {step.name}: {field}: {problem}"))
                problems.update(dict.fromkeys(members, problem))
                return
        for member in members:
            try:
                if change_field(self._entry(member), field, new_values.get(member, step.change)):
                    changed = True
                    problems.pop(member, None)
            except ValueError as problem:
                error = f"{field}: {problem}"
                problems[member] = problem
        if not changed:
            step.messages.append((step.order, f"{file_name}: {step.name}: {error}"))

    def _formula_values(self, value, field, change):
        """{level: new value} of one field in the whole family.

        Raises FormulaError for a mistake in one level, so a change never reaches only some levels.
        """
        if len(change) > 1:
            raise formulas.FormulaError("a formula must be the only change of a value")
        formula = self._formula(change[FORMULA])
        entries = {name: self.library[name] for name in self.families[value[0]]}
        values = level_values(entries, field)
        if not all(map(_is_number, values.values())):
            raise formulas.FormulaError("only a number can use a formula")
        references = {word: self._reference(word, field) for word in formula.words - FORMULA_WORDS.keys()}
        for word, reference in references.items():
            if self._needs(self._value(*reference), value):
                raise formulas.FormulaError(f'"{word}" also uses this value')
        results = {}
        for level, (name, number) in enumerate(values.items(), 1):
            words = {"level": level, "levels": len(values), "game": number, "first": next(iter(values.values()))}
            try:
                if "year" in formula.words:
                    words["year"] = _level_year(entries[name], self._read_tree())
                    if words["year"] is None:
                        raise formulas.FormulaError("there is no year without research")
                for word, (family, stat) in references.items():
                    words[word] = field_value(self.library[self._level_of(family, name, level)], stat)
                    if not _is_number(words[word]):
                        raise formulas.FormulaError(f'"{word}" has no value')
                result = formula.value(words)
            except formulas.FormulaError as problem:
                raise formulas.FormulaError(f"level {level}: {problem}") from None
            results[name] = changed_value(number, result, field_minimum(entries[name], field))
        return results

    def _level_of(self, family, name, level):
        """The level of another family that belongs to one level: the newest one in its year, or else the first one.

        Families without years, such as forts, use the level with the same number, or their last one.
        """
        years, year = self._years(family), _level_year(self.library[name], self._read_tree())
        index = bisect.bisect_right(years, year) if years and year is not None else level
        return self.families[family][max(1, min(index, len(self.families[family]))) - 1]

    def _years(self, family):
        """The years of all levels, or an empty list if one has none."""
        if family not in self._family_years:
            years = [_level_year(self.library[name], self._read_tree()) for name in self.families[family]]
            self._family_years[family] = [] if None in years else years
        return self._family_years[family]


def field_minimum(entry, field):
    """The lowest value of a field. A unit can go without a stat that it does not have in the game."""
    return MINIMUMS.get(field, 0) if _find_field(entry, field)[0] is not None else 0


def change_field(entry, field, change):
    """Change one value of a unit, building, or research. Returns whether the entry has it, or can have it."""
    value, minimum = field_value(entry, field), field_minimum(entry, field)
    if value is None:
        return False
    owner, key = _find_field(entry, field)
    if owner is None:
        owner, key = entry, field
    owner[key] = changed_value(float(value) if field in DECIMAL_STATS else value, change, minimum=minimum)
    return True


# ============================================================================ #
#                                 RESEARCH                                     #
# ============================================================================ #

def _change_research(entry, name, fields, messages):
    """Change one research. The years must stay in order, and the tab must exist."""
    import data.constants as c

    def refuse(field, problem):
        messages.append(f"{RESEARCH_FILE}: {name}: {field}: {problem}")

    for field, change in fields.items():
        if field.split(".")[0] == "years":
            continue
        try:
            if field == "category":
                entry["category"] = research_category(change)
            elif not change_field(entry, field, change):
                messages.append(f"{RESEARCH_FILE}: {name}: there is no {field}")
        except (ValueError, KeyError) as problem:
            refuse(field, problem)
    before = list(entry.get("years", ()))
    years = _fitting_years(before, fields, refuse)
    if years != before:
        entry["years"] = years
        if name in c.DATED_UNIT_RESEARCH_TRACKS:
            # Saves compare the game's own years, so a mod does not change the level of a country.
            entry.setdefault("own_years", before)


def _ignore(_field, _problem):
    """Do nothing with a change that does not fit."""


def _fitting_years(years, fields, refuse=_ignore):
    """The years of a research after the changes, or the same years if the result has a problem."""
    changed = changed_years(years, fields, refuse)
    problem = years_problem(changed) if changed != years else None
    if problem:
        refuse("years", problem)
    return years if problem else changed


def _move_unit_years(library, mods):
    """Give each unit that needs a year of a research the new year of its level.

    The unit keeps its year in the game as own_year. Its image and the unit names in old saves depend on that year.
    """
    import data.constants as c
    from data import queries
    changes = [mod.data[RESEARCH_FILE] for mod in mods if RESEARCH_FILE in mod.data]
    if not any(tech in data for tech in c.DATED_UNIT_RESEARCH_TRACKS for data in changes):
        return
    tree, moved = queries.read_shipped_json("tech_tree"), {}
    for tech in c.DATED_UNIT_RESEARCH_TRACKS:
        years = own = tree[tech]["years"]
        for data in changes:
            if isinstance(data.get(tech), dict):
                years = _fitting_years(years, data[tech])
        moved[tech] = dict(zip(own, years))
    for entry in library.values():
        metadata = entry.get("metadata", {})
        for requirement in metadata.get("requirements", ()):
            key = "minimum_year" if "minimum_year" in requirement else "year"
            own = requirement.get(key)
            year = moved.get(requirement["tech"], {}).get(own, own)
            if year == own:
                continue
            requirement[key] = year
            if metadata["research"].get("year") == own:
                metadata["research"]["year"] = year
            if metadata["tier_order"] == own:
                metadata.update(tier_order=year, own_year=own)
            if metadata.get("division_suffix") == str(own):
                metadata["division_suffix"] = str(year)


def changed_years(years, fields, refuse=_ignore):
    """The years of a research after the changes of all levels, and then of single levels.

    `refuse` gets each field that does not fit, and the reason. years_problem checks the result.
    """
    years = list(years)
    if "years" in fields:
        try:
            years = all_years(years, fields["years"])
        except ValueError as problem:
            refuse("years", problem)
    for field, change in fields.items():
        if not field.startswith("years."):
            continue
        index = field.partition(".")[2]
        try:
            if not index.isdecimal() or int(index) >= len(years):
                raise ValueError("there is no such level")
            years[int(index)] = changed_value(years[int(index)], change)
        except ValueError as problem:
            refuse(field, problem)
    return years


def all_years(years, change):
    """The years after a change of every level: the first year, the years between two levels, and then the usual operations."""
    if not isinstance(change, dict) or not {"first", "gap"} & change.keys():
        return [changed_value(year, change) for year in years]
    first, gap = change.get("first", years[0]), change.get("gap", 1)
    if type(first) is not int or type(gap) is not int or gap < 1:
        raise ValueError("use whole numbers for first and gap, and at least 1 for gap")
    years = [first + (index * gap if "gap" in change else year - years[0]) for index, year in enumerate(years)]
    rest = {key: value for key, value in change.items() if key not in ("first", "gap")}
    return [changed_value(year, rest) for year in years] if rest else years


def shown_years(entry):
    """The year of every level of a research, with the locked levels after the last year of the timeline."""
    return [*entry.get("years", ()), *entry.get("late_years", ())]


def _leave_out_late_levels(tree):
    """Lock the levels after the last year of the timeline. Research that needs one of them needs the last level that is left."""
    import data.constants as c
    from data import queries
    limits = {}
    for tech, entry in tree.items():
        years = entry.get("years", ())
        count = sum(year <= c.END_YEAR for year in years)
        if count < len(years):
            limits[tech] = count
            entry.update(years=years[:count], late_years=years[count:], max_lvl=count)
            if "level_reqs" in entry:
                entry["level_reqs"] = {level: reqs for level, reqs in entry["level_reqs"].items() if int(level) <= count}
    if not limits:
        return
    for entry in tree.values():
        entry["req"] = queries.limit_tech_requirements(entry.get("req"), limits)
        if "level_reqs" in entry:
            entry["level_reqs"] = {level: queries.limit_tech_requirements(reqs, limits) for level, reqs in entry["level_reqs"].items()}


@functools.cache
def research_categories():
    """The tabs of the research screen, without mods."""
    from data import queries
    return queries.get_research_categories(queries.read_shipped_json("tech_tree"))


def research_category(change):
    """The tab that a change chooses. Raises ValueError for one that the game does not have."""
    category = change.get("set") if isinstance(change, dict) and set(change) == {"set"} else change
    if category not in research_categories():
        raise ValueError(f"use {', '.join(research_categories())}")
    return category


def years_problem(years):
    """Why a research cannot have these years, or None. Levels after the last year of the timeline are allowed."""
    import data.constants as c
    late = next((level for level, (earlier, later) in enumerate(zip(years, years[1:]), 2) if later <= earlier), None)
    if late:
        return f"level {late} needs a later year than level {late - 1}"
    if years and not YEAR_LIMITS[0] <= years[0] <= c.END_YEAR:
        return f"level 1 needs a year from {YEAR_LIMITS[0]} to {c.END_YEAR}"
    return None


# ============================================================================ #
#                            VALUES AND THEIR NAMES                            #
# ============================================================================ #


def stat_sections(cache_key, name, entry):
    """{section: the fields of one unit or building} that the Mod Maker shows. It has only the stats that do something."""
    from data.queries.economy import DYNAMIC_COST_BUILDINGS
    numbers = [field for field in number_fields(entry) if field not in SPECIAL_STATS]
    if name in DYNAMIC_COST_BUILDINGS:
        numbers = [field for field in numbers if not field.startswith("cost_")]
    sections = {BASIC_SECTION: numbers}
    if cache_key == "unit_library":
        for field, stat in SPECIAL_STATS.items():
            if stat.applies(entry):
                sections.setdefault(stat.section, []).append(field)
    return sections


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
    """The value of a dotted field, or None when the entry cannot have it."""
    owner, key = _find_field(entry, field)
    if owner is not None:
        return owner[key]
    stat = SPECIAL_STATS.get(field)
    if stat is None or not stat.applies(entry):
        return None
    return entry.get(stat.default, 0) if isinstance(stat.default, str) else stat.default


def followed_field(entry, field):
    """The field that gives this one its value while the entry has no own value, or None."""
    stat = SPECIAL_STATS.get(field)
    return stat.default if stat and isinstance(stat.default, str) and _find_field(entry, field)[0] is None else None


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


def base_rules():
    """{name: the game's own value} of every rule, without mods."""
    return dict(_base_rules)


def rules_with(mods):
    """{name: value} of every rule with the data of these mods. It does not run their code."""
    values = base_rules()
    for mod in mods:
        _change_rules({name: (values, name) for name in values}, mod.data.get(RULES_FILE, {}), RULES_FILE)
    return values


def apply_rules(constants):
    """Set the rules in the names of data/constants.py. It calls this once, and reload_content calls it again.

    A value that a mod's code set has priority over the rules of every mod.
    """
    # Tables change in place, because the game keeps references to them.
    # Code can replace a table with one that has no place for a rule. The code's table stays, without that rule.
    places = {name: place for name in RULES if (place := _find_field(constants, name)) != (None, None)}
    for name, (table, key) in places.items():
        if name in _applied_rules and table[key] != _applied_rules[name]:
            _code_rules[name] = table[key]
        table[key] = _base_rules.setdefault(name, table[key])
    for mod in mod_loader.active_mods():
        before = _rule_values(places)
        messages = _change_rules(places, mod.data.get(RULES_FILE, {}), RULES_FILE)
        if mod.script is not None:
            try:
                mod.engine = mod_javascript.Engine(mod.script, _rule_values(places))
            except (modding.ModError, ImportError) as error:
                for name, (table, key) in places.items():
                    table[key] = before[name]
                mod_loader.leave_out(mod.id, error)
                continue
            messages += _change_rules(places, mod.engine.changed_constants, mod_loader.SCRIPT_FILE)
        _report(mod.id, RULES_FILE, messages)
    for name, (table, key) in places.items():
        table[key] = _applied_rules[name] = _code_rules.get(name, table[key])


def _rule_values(places):
    return {name: table[key] for name, (table, key) in places.items()}


def _change_rules(places, changes, file_name):
    """Make the changes that one file of a mod has for the rules. Returns the messages about those that do not fit."""
    messages = []
    for name, change in changes.items():
        rule = RULES.get(name)
        if rule is None:
            messages.append(f"{file_name}: there is no {name}")
            continue
        if name not in places:
            continue
        table, key = places[name]
        try:
            table[key] = changed_value(table[key], change, rule.minimum, rule.maximum)
        except ValueError as problem:
            messages.append(f"{file_name}: {name}: {problem}")
    return messages


def rule_problem(name, value):
    """Why a rule cannot have this value, or None."""
    if name not in _base_rules:
        return f"there is no {name}"
    try:
        changed_value(_base_rules[name], value)
    except ValueError as problem:
        return f"{name}: {problem}"
    return None


def _report(mod_id, file_name, messages):
    """Keep what the game skipped in one data file of a mod, and print it once."""
    if messages != _problems.get(mod_id, {}).get(file_name, []):
        for message in messages:
            print(f"[WARN] Mod '{mod_id}': {message}")
    _problems.setdefault(mod_id, {})[file_name] = messages


def report_display(mod_id, messages):
    """Keep what data/research_display.py skipped in a mod."""
    _report(mod_id, DISPLAY_FILE, messages)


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


def apply_settings():
    """Apply and keep a change of the player's mod settings, such as a mod that is now on."""
    import data.constants as c
    from data.platform import sync_persisted_dir
    reload_content()
    sync_persisted_dir(c.MODS_DIR)


def apply_active_mods():
    """Give the constants and the content libraries the changes of the active mods."""
    import data.constants as c
    from data import queries
    from data import research_display
    _problems.clear()
    apply_rules(vars(c))
    for cache_key in CONTENT_FILES:
        # In place, because screens keep references to these dictionaries.
        queries._load_cached_json(cache_key, reload=True)
    queries.invalidate_unit_metadata()
    research_display.clear_mod_settings()
    research_display.mod_settings()

"""Units that follow another unit: a vehicle for infantry has the values of the infantry with a small change.

data/generators/recipes.py makes the values of the game with these rules. After an edit, run data/generators/generate_data.py.
data/mod_changes.py uses the same rules, so a mod that changes a unit also changes the units that follow it.
"""

from typing import NamedTuple

#: Multipliers leave small errors in fractions.
DECIMAL_PLACES = 10


class Variant(NamedTuple):
    #: The unit that this one follows, level by level. Levels with the same research belong together.
    base: str
    #: {stat: (stat of the base, multiplier, added)}. The other stats are independent.
    stats: dict


# Infantry's fuel in the recipes is only for its vehicles, so the fuel of a vehicle does not follow the infantry.
_SAME = {stat: (stat, 1, 0) for stat in ("health", "attack", "defense", "speed", "cost_materials", "cost_manpower", "production_time")}
VARIANTS = {
    "Motorized Infantry": Variant("Infantry", {
        **_SAME, "speed": ("speed", 2, 0), "cost_materials": ("cost_materials", 1.5, 0)}),
    "Mechanized Infantry": Variant("Infantry", {
        **_SAME, "speed": ("speed", 2, 0), "cost_materials": ("cost_materials", 2, 0), "defense": ("attack", 0.2, 0)}),
    "Infantry Fighting Vehicle": Variant("Infantry", {
        **_SAME, "speed": ("speed", 2, 0), "cost_materials": ("cost_materials", 3, 0), "attack": ("attack", 1.5, 0), "defense": ("attack", 0.3, 0)}),
    "Heavy Artillery": Variant("Artillery", {
        **_SAME, "cost_fuel": ("cost_fuel", 1, 0), "cost_materials": ("cost_materials", 2, 0), "attack": ("attack", 2, 0),
        "bombard_attack": ("bombard_attack", 2, 0), "production_time": ("production_time", 1, 3)}),
}


def variant_stats(variant, base_stats):
    """The stats of one level that follow the same level of the base."""
    return {stat: round(base_stats[source] * multiplier + added, DECIMAL_PLACES)
            for stat, (source, multiplier, added) in variant.stats.items() if source in base_stats}


def unit_group(family):
    """A unit with all units that follow the same one, and first the unit that they follow. Empty for an independent unit."""
    base = VARIANTS[family].base if family in VARIANTS else family
    followers = [name for name, variant in VARIANTS.items() if variant.base == base]
    return [base, *followers] if followers else []


def base_word(variant):
    """The word for a value of the base in a formula. The word for its attack has "_attack" at the end."""
    return variant.base.lower().replace(" ", "_")


def variant_formula(family, stat):
    """The rule of one stat as a formula of data/mod_changes.py, or None for a stat that follows no other unit."""
    variant = VARIANTS.get(family)
    if variant is None or stat not in variant.stats:
        return None
    source, multiplier, added = variant.stats[stat]
    word = base_word(variant)
    if source != stat:
        word += f"_{source}"
    return word + (f" * {multiplier}" if multiplier != 1 else "") + (f" + {added}" if added else "")

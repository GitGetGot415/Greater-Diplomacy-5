"""Compare the numbers of the game with two lists of mods, such as the mods of a save and the mods that are on now.

It reads only the data of the mods and never runs their code. The names of the values are those of the Mod Maker.
"""

from data import mod_changes, queries
from data.number_utils import count_label

#: {library: the heading of its differences}
SECTIONS = {"unit_library": "Units", "building_library": "Buildings", "tech_tree": "Research"}


def differences(before, after):
    """{heading: [text of one difference]} between the game with the mods `before` and the game with the mods `after`."""
    found = {heading: _library_differences(cache_key, before, after) for cache_key, heading in SECTIONS.items()}
    old, new = mod_changes.rules_with(before), mod_changes.rules_with(after)
    for name, rule in mod_changes.RULES.items():
        if old.get(name) != new.get(name):
            found.setdefault(f"Rules: {rule.category}", []).append(f"{rule.label}: {_change(old[name], new[name])}")
    code = [mod.id for mods, others in ((before, after), (after, before)) for mod in mods
            if mod.has_code and mod.code_hash not in {other.code_hash for other in others}]
    found["Different code"] = list(dict.fromkeys(code))
    return {heading: lines for heading, lines in found.items() if lines}


def _library_differences(cache_key, before, after):
    old, new = _families(cache_key, before), _families(cache_key, after)
    lines = []
    for family in dict.fromkeys([*old, *new]):
        if family not in new or family not in old:
            lines.append(f"{_family_name(cache_key, family, old.get(family) or new[family])}: {'new' if family in new else 'removed'}")
            continue
        name = _family_name(cache_key, family, new[family])
        for label, levels in _values(cache_key, old[family], new[family]):
            changed = [(level, values) for level, values in enumerate(levels, 1) if values[0] != values[1]]
            if changed:
                lines.append(f"{name} {label}: {_levels_text(changed, len(levels))}")
    return lines


def _families(cache_key, mods):
    """{family: {name: its stats}} of a library with the data of these mods."""
    library = queries.read_shipped_json(cache_key)
    mod_changes.apply_changes(cache_key, library, mods)
    families = {}
    for name, entry in library.items():
        families.setdefault(mod_changes.content_family(cache_key, name, entry), {})[name] = entry
    return families


def _family_name(cache_key, family, entries):
    if cache_key != "tech_tree":
        return family
    return entries[family].get("display_name") or family.replace("_", " ").title()


def _values(cache_key, old, new):
    """(label, [(old value, new value) of each level]) for every value of a family that the Mod Maker shows."""
    pairs = [(old[name], new[name]) for name in new if name in old]
    fields = dict.fromkeys(field for name, entry in [*old.items(), *new.items()] for field in _fields(cache_key, name, entry))
    for field in fields:
        # A stat that only repeats another one would show the same difference twice.
        if not all(mod_changes.followed_field(entry, field) for pair in pairs for entry in pair):
            yield mod_changes.field_label(field), [tuple(mod_changes.field_value(entry, field) for entry in pair) for pair in pairs]
    if cache_key == "tech_tree":
        for old_entry, new_entry in pairs:
            # As text, because a year has no thousands separator.
            yield "Year", list(zip(map(str, mod_changes.shown_years(old_entry)), map(str, mod_changes.shown_years(new_entry))))


def _fields(cache_key, name, entry):
    if cache_key == "tech_tree":
        return mod_changes.number_fields(entry)
    return [field for fields in mod_changes.stat_sections(cache_key, name, entry).values() for field in fields]


def _levels_text(changed, level_count):
    """The first and the last level that changed, and how many others did."""
    if level_count == 1:
        return _change(*changed[0][1])
    shown = [f"{_change(*values)} (level {level})" for level, values in (changed if len(changed) <= 2 else (changed[0], changed[-1]))]
    return ", ".join(shown) + (f", and {count_label(len(changed) - 2, 'more level')}" if len(changed) > 2 else "")


def _change(old, new):
    return f"{_text(old)} → {_text(new)}"


def _text(value):
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return f"{int(value) if float(value).is_integer() else round(value, 4):,}"
    return str(value)

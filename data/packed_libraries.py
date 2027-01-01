"""Full records from library files that store shared values once.

data/json/unit_data.json groups the units by family. Each family has its identity, and each unit has only its own
statistics. A family with "follows" has no units in the file: data/unit_variants.py calculates them.
data/json/countries_data.json has the default values of a country, and each country has only its other values.
A library that already has one full record for each name does not change.

Kept free of other game imports, because data/generators and the scripts also use these functions.
"""

import copy
import json

from data.unit_variants import FAMILY_SUFFIX, VARIANTS, variant_stats

#: The fuel of the vehicles in a row of a unit that uses no fuel itself. Only the following families read it.
VEHICLE_FUEL = "vehicle_cost_fuel"


def read_library_file(cache_key, path):
    with open(path, encoding="utf-8") as handle:
        return unpack(cache_key, json.load(handle))


def unpack(cache_key, data):
    unpack_library = _UNPACKERS.get(cache_key)
    return unpack_library(data) if unpack_library else data


def unpack_units(families):
    """{unit: full record} in the order of the file."""
    library = {}
    for family, record in families.items():
        if "follows" in record:
            library.update(_following_units(family, record, families[record["follows"]]))
        elif "units" in record:
            library.update(_own_units(family, record))
        else:
            library[family] = record
    return library


def _own_units(family, record):
    for level, (name, row) in enumerate(record["units"].items(), 1):
        stats = {field: value for field, value in row.items() if field not in ("year", VEHICLE_FUEL)}
        year = row.get("year")
        label = name if year is not None else name.removeprefix(f"{family} ")
        metadata = _metadata(family, record, name, label, level, year)
        metadata.update(_weapons(record, year))
        yield name, {**stats, **record["stats"], "metadata": metadata}


def _following_units(family, record, base):
    """The units that follow each unit of the base family from the first year of this family."""
    variant = VARIANTS[family.removesuffix(FAMILY_SUFFIX)]
    for label, row in base["units"].items():
        year = row["year"]
        if year < record.get("first_year", year):
            continue
        name = record["name_prefix"] + label
        stats = {field: value for field, value in row.items() if field not in ("year", VEHICLE_FUEL)}
        stats["cost_fuel"] = row.get(VEHICLE_FUEL, row["cost_fuel"])
        stats.update(variant_stats(variant, row))
        metadata = _metadata(family, record, name, label, None, year)
        weapons = _weapons(base, year)
        if weapons:
            metadata["tactical_primary"] = weapons["tactical_primary"]
        yield name, {**stats, **record["stats"], "metadata": metadata}


def _metadata(family, record, name, label, level, year):
    """The identity of one unit. A unit with a year is an equipment stage, and any other unit is a numbered level."""
    is_stage = year is not None
    numbered = is_stage or len(record["units"]) > 1
    research = {"tech": record["tech"], **({"year": year} if is_stage else {"level": level})}
    requirements = ([{"tech": record["gate"], "level": 1}, {"tech": "infantry_type", "minimum_year": year}]
                    if "gate" in record else [dict(research)])
    return {"family": family, "tier_order": year if is_stage else level,
            "display_name": name if numbered else family,
            "research": research, "requirements": requirements,
            "tier_kind": "stage" if is_stage else "roman", "tier_label": label,
            "division_suffix": record.get("division_suffix") or (str(year) if is_stage else label if numbered else ""),
            "recruitment": dict(record["recruitment"]),
            "settings_family": family.removesuffix(FAMILY_SUFFIX),
            "production_group": record["production_group"], "ai_force_category": record["ai_force_category"]}


def _weapons(record, year):
    """The tactical weapons of the latest stage at or before this year."""
    stages = [stage for stage in record.get("weapons", ()) if stage["year"] <= year]
    return {field: value for field, value in stages[-1].items() if field != "year"} if stages else {}


def unpack_countries(data):
    """{country: full record} in the order of the file."""
    if "countries" not in data:
        return data
    defaults = data["defaults"]
    return {country: {"name": country, **copy.deepcopy(defaults), **record,
                      "research": {**defaults["research"], **record.get("research", {})}}
            for country, record in data["countries"].items()}


def pack_countries(countries, defaults):
    """Keep only the values that differ from the defaults. unpack_countries reverses it."""
    packed = {}
    for country, record in countries.items():
        default = {"name": country, **defaults}
        own = {field: value for field, value in record.items()
               if field != "research" and (field not in default or value != default[field])}
        research = {tech: level for tech, level in record.get("research", {}).items()
                    if defaults["research"].get(tech) != level}
        if research:
            own["research"] = research
        packed[country] = own
    return {"defaults": defaults, "countries": packed}


def write_countries(countries, defaults, path):
    """Write full country records to the country file, with one country in each line."""
    packed = pack_countries(countries, defaults)["countries"]
    lines = ",\n".join(f"        {json.dumps(country)}: {json.dumps(record)}" for country, record in packed.items())
    default_lines = ",\n".join(f"        {json.dumps(field)}: {json.dumps(value)}" for field, value in defaults.items())
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f'{{\n    "defaults": {{\n{default_lines}\n    }},\n    "countries": {{\n{lines}\n    }}\n}}\n')


_UNPACKERS = {"unit_library": unpack_units, "country_data": unpack_countries}

"""Focus tree condition checks and ordered rewards."""

from map_logic.scenario_options import (
    CONDITIONS, REWARDS, condition_operators, describe, parse_date, validate_parameters,
)


def validate_entries(entries, rules):
    if not isinstance(entries, list):
        raise ValueError("Focus rules must be a list.")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("kind"), str) or entry["kind"] not in rules:
            raise ValueError("Unknown focus rule.")
        validate_parameters(rules[entry["kind"]], {key: value for key, value in entry.items() if key != "kind"})


def first_unmet(world, country, conditions):
    for entry in conditions:
        rule = CONDITIONS[entry["kind"]]
        if not rule.apply(world, country, **{field: entry[field] for field in rule.fields}):
            return describe(world, entry, CONDITIONS)
    return ""


def apply_rewards(context, country, rewards):
    for entry in rewards:
        rule = REWARDS[entry["kind"]]
        parameters = {field: entry[field] for field in rule.fields
                      if field not in rule.optional_fields or field in entry}
        reason = (rule.apply(context, country, **parameters)
                  if country in context.world.nation_data else "This country is unavailable.")
        if reason:
            yield f"{describe(context.world, entry, REWARDS)}. {reason}"

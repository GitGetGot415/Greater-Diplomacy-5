"""Focus tree condition checks and ordered rewards."""

from map_logic.scenario_options import (
    CONDITIONS, RESOURCE_REWARDS, REWARDS, condition_met, condition_operators, describe, describe_parameters, entry_header,
    entry_parameters, parse_date, reward_failures, validate_parameters,
)


def validate_entries(entries, rules):
    if not isinstance(entries, list):
        raise ValueError("Focus rules must be a list.")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("kind"), str) or entry["kind"] not in rules:
            raise ValueError("Unknown focus rule.")
        if type(entry.get("negate", False)) is not bool:
            raise ValueError("Invalid focus rule.")
        validate_parameters(rules[entry["kind"]], entry_parameters(entry))


def first_unmet(world, country, conditions):
    for entry in conditions:
        if not condition_met(world, country, CONDITIONS[entry["kind"]], entry_parameters(entry), negate=entry.get("negate", False)):
            return describe(world, entry, CONDITIONS)
    return ""


def apply_rewards(context, country, rewards):
    for entry in rewards:
        rule = REWARDS[entry["kind"]]
        for target, reason in reward_failures(context, country, rule, entry_parameters(entry)):
            yield f"{describe_parameters(context.world, rule, target)}. {reason}"

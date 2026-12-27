"""Focus tree condition checks and ordered rewards."""

from map_logic.scenario_options import (
    CONDITIONS, RESOURCE_REWARDS, REWARDS, condition_met, condition_operators, describe, describe_parameters, parse_date, reward_failures,
    validate_parameters,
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
        parameters = {field: value for field, value in entry.items() if field != "kind"}
        if not condition_met(world, country, rule, parameters):
            return describe_parameters(world, rule, parameters)
    return ""


def apply_rewards(context, country, rewards):
    for entry in rewards:
        rule = REWARDS[entry["kind"]]
        parameters = {field: value for field, value in entry.items() if field != "kind"}
        for target, reason in reward_failures(context, country, rule, parameters):
            yield f"{describe_parameters(context.world, rule, target)}. {reason}"

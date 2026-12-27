"""Scenario rules that forbid one diplomatic outcome between two countries, for a whole game or until a set time.

The Scripted Events editor writes these rules to WorldState.global_rules. Each rule is

    {"country": "<country ID>", "rule": "<one of RULE_TYPES>", "target": "<country ID>",
     "strength": "<one of STRENGTHS>", "bypass_scripted_events": <bool>,
     "until": {"date": "YYYY-MM-DD"} or {"turn": <number>}}

and reads as "<country> may never <rule> <target>", for example
"German Reich may never Make Peace With Soviet Union".

"until" is optional. A rule without it never ends. A rule with it stops on that date or turn.

Each check describes the Choice that makes the action happen: who chooses, whether they are
proposing or accepting, and whether a scripted event made the choice. The rule's strength
decides which choices it binds:

  * Strong binds every choice, including a human player's.
  * Decent binds AI-controlled countries. They never propose, declare, or accept it.
  * Weak binds AI-controlled countries only when they propose or declare. They may accept.

With bypass_scripted_events on, the rule also binds choices that scripted events make,
following the strength above. With it off, scripted events may break the rule.

Rules apply only while the scenario's scripted events are enabled. Three shared gates read them:

  * action_definitions.availability refuses to draft or send a forbidden action.
    The sender chooses.
  * treaty_effects.apply_treaty_effect refuses to settle a forbidden agreement. The accepter
    chooses. An offer waits a turn for its answer, and factions and wars can change meanwhile.
  * ai_evaluation.evaluate_verdict makes an AI country refuse a forbidden proposal, so its
    answer and the acceptance forecast agree.

Scripted events mark the requests and answers they create with "scripted": True. They run
and are sent within the host's turn processing, so a player's move never needs that mark.

A rule judges every country an action binds, not only the two that exchange it. A faction
leader's peace binds its members. A faction join brings in the joiner's subjects. A call
to arms puts the country that answers it at war with each of the caller's enemies.
"""

from dataclasses import dataclass

from data import queries
import data.constants as c
from data.state_access import session_for, world_for
from data.world_nations import WorldNations
from map_logic.diplomacy import peace_scope, war_calls
from map_logic.diplomacy.puppet_actions import apply_to_puppets_recursively

DECLARE_WAR = "Declare War On"
MAKE_PEACE = "Make Peace With"
SHARE_FACTION = "Be In Faction With"
JOIN_FACTION_WITHOUT = "Join Any Faction Without"
GUARANTEE = "Guarantee Independence Of"
TRADE = "Trade With"
GRANT_ACCESS = "Grant Military Access To"

RULE_TYPES = [DECLARE_WAR, MAKE_PEACE, SHARE_FACTION, JOIN_FACTION_WITHOUT, GUARANTEE, TRADE, GRANT_ACCESS]
# The two countries in these rules are equal partners, so each rule also covers the reverse order.
MUTUAL_RULES = {MAKE_PEACE, SHARE_FACTION, TRADE}

STRONG = "Strong"
DECENT = "Decent"
WEAK = "Weak"
STRENGTHS = [STRONG, DECENT, WEAK]


@dataclass(frozen=True)
class Choice:
    """One country's decision that makes an action happen."""
    ai: bool
    accepting: bool = False
    scripted: bool = False


def _binds(rule, choice):
    if choice.scripted and not rule["bypass_scripted_events"]:
        return False
    if rule["strength"] == STRONG:
        return True
    if rule["strength"] == DECENT:
        return choice.ai
    return choice.ai and not choice.accepting


def _pair(sender, target, _nation_data):
    return [sender], [target]


def _granter_pair(sender, target, _nation_data):
    # The target of a military access request grants passage to its sender.
    return [target], [sender]


def _join_wars_sides(sender, target, nation_data):
    # The sender joins the target's wars.
    return [sender], war_calls.unshared_wars(target, sender, nation_data)


def _call_to_arms_sides(sender, target, nation_data):
    # The target answers by joining the sender's wars.
    return [target], war_calls.unshared_wars(sender, target, nation_data)


def _with_subjects(nation, nation_data):
    """A country and every subject that follows it into a faction."""
    family = [nation]
    apply_to_puppets_recursively(nation, nation_data, family.append)
    return family


def _faction_of(host, nation_data):
    faction = queries.get_country_faction(host, nation_data)
    return queries.get_faction_members(faction, nation_data) if faction else [host]


def _invite_sides(sender, target, nation_data):
    return _with_subjects(target, nation_data), _faction_of(sender, nation_data)


def _join_request_sides(sender, target, nation_data):
    return _with_subjects(sender, nation_data), _faction_of(target, nation_data)


def _create_faction_sides(sender, target, nation_data):
    return _with_subjects(sender, nation_data), _with_subjects(target, nation_data)


def _new_faction_sides(sender, target, nation_data):
    # Both countries join the new faction, so each one is a joiner.
    members = _with_subjects(sender, nation_data) + _with_subjects(target, nation_data)
    return members, members


# Each action lists the rule types it can break and the two sides each rule compares.
# A rule's country must be on the first side and its target on the second, unless the rule is mutual.
# JOIN_FACTION_WITHOUT compares the joiners with the faction, and breaks when its target is on neither side.
# Joining a faction also ends every war between the joiner and the faction's members.
_ACTION_CHECKS = {
    "WAR_DECLARATION": ((DECLARE_WAR, _pair),),
    "JOIN_WARS": ((DECLARE_WAR, _join_wars_sides),),
    "CALL_TO_ARMS": ((DECLARE_WAR, _call_to_arms_sides),),
    "CEASEFIRE": ((MAKE_PEACE, peace_scope.deal_sides),),
    "PEACE_TREATY": ((MAKE_PEACE, peace_scope.deal_sides),),
    "FACTION_INVITE": ((SHARE_FACTION, _invite_sides), (JOIN_FACTION_WITHOUT, _invite_sides), (MAKE_PEACE, _invite_sides)),
    "JOIN_FACTION_REQ": ((SHARE_FACTION, _join_request_sides), (JOIN_FACTION_WITHOUT, _join_request_sides), (MAKE_PEACE, _join_request_sides)),
    "CREATE_FACTION": ((SHARE_FACTION, _create_faction_sides), (JOIN_FACTION_WITHOUT, _new_faction_sides), (MAKE_PEACE, _create_faction_sides)),
    "GUARANTEE": ((GUARANTEE, _pair),),
    "TRADE": ((TRADE, _pair),),
    "REQ_MILITARY_ACCESS": ((GRANT_ACCESS, _granter_pair),),
}


def active_rules(context):
    """The rules in force right now. Disabling scripted events disables them too."""
    # Local import: avoids a circular import with map_logic.scenario_options.
    from map_logic import scenario_options

    if isinstance(context, dict) and not isinstance(context, WorldNations):
        # Standalone country records carry no scenario, so no rules reach them.
        return []
    world = world_for(context)
    if not queries.get_scenario_flag("use_scripted_events", c.DEFAULT_USE_SCRIPTED_EVENTS,
                                     world.scenario_settings):
        return []
    return [rule for rule in world.global_rules
            if "until" not in rule or not scenario_options.until_is_over(world, rule["country"], rule["until"])]


def names(rule, country, target):
    """Whether the rule names these two countries in this order, or in either order when mutual."""
    pair = (rule["country"], rule["target"])
    return pair == (country, target) or (rule["rule"] in MUTUAL_RULES and pair == (target, country))


def find_rule(rules, rule_type, country, target):
    """The existing rule of this type that names these two countries, or None."""
    return next((rule for rule in rules
                 if rule["rule"] == rule_type and names(rule, country, target)), None)


def describe(rule, nation_data):
    # Local import: avoids a circular import with map_logic.scenario_options.
    from map_logic import scenario_options

    country = queries.get_country_display_name(rule["country"], nation_data)
    target = queries.get_country_display_name(rule["target"], nation_data)
    if "until" in rule:
        return f"{country} may not {rule['rule'].lower()} {target} before {scenario_options.until_label(rule['until'])}"
    return f"{country} may never {rule['rule'].lower()} {target}"


def _breaks(rule, side_a, side_b, nation_data):
    if rule["rule"] == JOIN_FACTION_WITHOUT:
        return rule["country"] in side_a and rule["target"] not in side_a and rule["target"] not in side_b
    # A peace rule only matters while its two countries are at war.
    return any(names(rule, a, b) and (rule["rule"] != MAKE_PEACE or queries.are_at_war(a, b, nation_data))
               for a in side_a for b in side_b)


def is_ai_controlled(context, country):
    # Callers that pass only country records act for a human player and carry no session.
    if isinstance(context, dict):
        return False
    return country not in session_for(context).active_players


def forbidden_reason(context, sender, target, action, *, choices=None):
    """Why a global rule forbids this action from sender to target, or "" when none does.

    `choices` are the decisions that make the action happen. A rule forbids the action when
    it binds any of them. By default the sender proposes it without a scripted event.
    """
    rules = active_rules(context)
    checks = _ACTION_CHECKS.get(action)
    if not rules or not checks:
        return ""
    if choices is None:
        choices = (Choice(is_ai_controlled(context, sender)),)
    nation_data = world_for(context).nation_data
    for rule_type, sides in checks:
        side_a, side_b = sides(sender, target, nation_data)
        for rule in rules:
            if (rule["rule"] == rule_type and any(_binds(rule, choice) for choice in choices)
                    and _breaks(rule, side_a, side_b, nation_data)):
                return f"a scenario rule says {describe(rule, nation_data)}"
    return ""

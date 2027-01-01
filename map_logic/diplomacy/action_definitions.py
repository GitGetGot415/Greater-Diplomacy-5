"""Declare diplomatic categories, legality, and existing execution phases."""

from dataclasses import dataclass

import data.constants as c
from data.state_access import world_for

# Queries and the diplomacy rule modules import these definitions, so each check loads them when it runs.


@dataclass(frozen=True)
class Availability:
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class ActionDefinition:
    """Hold the facts about one diplomatic action.

    announcement: what the action says when its sender wrote nothing of their own.
        A tuple means "look this key up in ai_prompts.AI_FALLBACK_RESPONSES, and use
        the second element only if it isn't there".
    lite_response: the AI_FALLBACK_RESPONSES key the AI uses to accept this proposal, or
        to react to this one-sided action, when the LLM is not consulted. Other
        actions use a plain accept line.
    refusal_response: the AI_FALLBACK_RESPONSES key that replaces the plain reject line.
    cancelled_by_war: a simultaneous declaration of war makes this proposal moot.
    proactive_context: how an AI describes this move when it starts it ({target}).
    unilateral_notice: how an AI learns of this move when it cannot refuse ({sender}).
    proposal_notice: how an AI learns of this proposal ({sender}, {terms}).
        A notice that includes {terms} replaces the "official message" line.
    scenario_rule: the scenario rule that allows this action, as its settings key, its
        default, and the reason to give when it is off. Most actions have no such rule.
    offer_name: the noun for this proposal inside a sentence, as in "We accepted your
        volunteer offer." Without one, the display name is used.
    """
    category: str
    phase: str
    legality: object
    announcement: object = None
    lite_response: str | None = None
    refusal_response: str | None = None
    cancelled_by_war: bool = False
    proactive_context: str | None = None
    unilateral_notice: str | None = None
    proposal_notice: str | None = None
    send_handler: str | None = None
    acceptance_effect: str | None = None
    retaliation_handler: str | None = None
    message_category: str = "DIPLOMACY"
    display_name: str | None = None
    short_name: str | None = None
    scenario_rule: tuple[str, bool, str] | None = None
    offer_name: str | None = None


def _check_existing(context, sender, target, action_type, nation_data, sender_data, target_data):
    # These actions retain their effect owner's checks and existing idempotent behavior.
    # This refactor adds no independent proposal restriction for them.
    return True, ""


def _check_subject_control(context, sender, target, action_type, nation_data, sender_data, target_data):
    if target_data.get("master") != sender:
        return False, "You can only issue this action for your own puppet."
    return True, ""


def _check_division_command(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if not queries.controls_integrated_puppet(sender, target, nation_data):
        return False, "You can only command divisions of your Integrated puppets."
    return True, ""


def _check_puppet_territory(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if not queries.controls_integrated_puppet(sender, target, nation_data):
        return False, "You can only take territory from your Integrated puppets."
    return True, ""


def _check_faction_control(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if not queries.is_faction_leader(sender, nation_data):
        return False, "Only a faction leader may issue this action."
    if action_type == "KICK_FACTION_MEMBER":
        if not queries.are_in_same_faction(sender, target, nation_data):
            return False, "That country is outside your faction."
        # A puppet follows its master out of a faction. It cannot be removed alone.
        if not queries.can_choose_own_faction(target, nation_data):
            master = target_data["master"]
            if master == sender:
                return False, "Annex or release your puppet to remove it from the faction."
            master_name = queries.get_country_display_name(master, nation_data)
            return False, f"Kick {master_name} to remove its puppet from the faction."
    return True, ""


def _check_war_declaration(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if sender == target:
        return (False, 'a country cannot declare war on itself')
    if queries.are_at_war(sender, target, nation_data):
        return (False, 'the countries are already at war')
    sender_master = sender_data.get('master', '')
    target_master = target_data.get('master', '')
    sender_type = sender_data.get('puppet_type', '')
    target_type = target_data.get('puppet_type', '')
    if sender_master and sender_master != target:
        return (False, 'a puppet may only declare war on its master')
    if target_master and target_type == c.PUPPET_TYPE_INTEGRATED:
        return (False, 'integrated puppets cannot be declared on')
    if queries.are_distant_family(sender, target, nation_data):
        return (False, 'the target is under one of your puppets')
    subject_war = sender_master == target and sender_type == c.PUPPET_TYPE_AUTONOMOUS or (target_master == sender and target_type == c.PUPPET_TYPE_AUTONOMOUS)
    if queries.are_in_same_faction(sender, target, nation_data) and (not subject_war):
        return (False, 'the countries are in the same faction')
    if queries.has_active_truce(sender, target, nation_data):
        return (False, 'the countries have an active truce')
    return True, ""

def authored_war_target(sender, target, nation_data):
    """Return who a scripted event or focus declares war on when it names `target`.

    No country can declare war on an Integrated puppet, so its master takes its place.
    The master then brings the puppet into the war. The sender's own side stays unchanged,
    so that this never starts a war of independence that nobody wrote.
    """
    master, visited = target, set()
    while master not in visited and nation_data.get(master, {}).get("puppet_type") == c.PUPPET_TYPE_INTEGRATED:
        visited.add(master)
        master = nation_data[master].get("master") or master
    return target if master in (sender, nation_data.get(sender, {}).get("master")) else master


def _check_ceasefire(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with map_logic.diplomacy.peace_scope.
    from map_logic.diplomacy import peace_scope
    if not peace_scope.has_settleable_war(sender, target, nation_data):
        return (False, 'there is no war these countries may settle')
    return True, ""

def _factions_disabled(context):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    return queries.get_scenario_flag("disable_factions", c.DEFAULT_DISABLE_FACTIONS,
                                     world_for(context).scenario_settings)

def _check_faction_invite(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with map_logic.diplomacy.restrictions.
    from map_logic.diplomacy import restrictions
    if _factions_disabled(context):
        return (False, 'factions are disabled')
    leadership_error = queries.faction_request_leadership_error(sender, target, action_type, nation_data)
    if leadership_error:
        return (False, leadership_error)
    if not queries.can_choose_own_faction(target, nation_data):
        return (False, "a puppet follows its master's faction")
    if queries.get_country_faction(target, nation_data):
        return (False, f"{queries.get_country_display_name(target, nation_data)} is already in a faction")
    reason = restrictions.faction_rejoin_block_reason(sender, target, nation_data)
    return not reason, reason

def _check_join_faction_req(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with map_logic.diplomacy.restrictions.
    from map_logic.diplomacy import restrictions
    if _factions_disabled(context):
        return (False, 'factions are disabled')
    if not queries.can_choose_own_faction(sender, nation_data):
        return (False, "a puppet follows its master's faction")
    if queries.get_country_faction(sender, nation_data):
        return (False, f"{queries.get_country_display_name(sender, nation_data)} is already in a faction")
    if not queries.get_country_faction(target, nation_data):
        return (False, f"{queries.get_country_display_name(target, nation_data)} is not in a faction")
    leadership_error = queries.faction_request_leadership_error(sender, target, action_type, nation_data)
    if leadership_error:
        return (False, leadership_error)
    if queries.are_at_war(sender, target, nation_data):
        return (False, 'the countries are at war')
    reason = restrictions.faction_rejoin_block_reason(target, sender, nation_data)
    return not reason, reason

def _check_create_faction(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if _factions_disabled(context):
        return (False, 'factions are disabled')
    if not queries.can_choose_own_faction(sender, nation_data) or not queries.can_choose_own_faction(target, nation_data):
        return (False, 'puppets cannot found factions independently')
    if queries.get_country_faction(sender, nation_data) or queries.get_country_faction(target, nation_data):
        return (False, 'only two countries without a faction can found one')
    return True, ""

def _check_guarantee(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with map_logic.diplomacy.guarantees.
    from map_logic.diplomacy import guarantees
    legal, reason = guarantees.is_eligible(sender, target, nation_data)
    if not legal:
        return (False, reason)
    return True, ""

def _check_send_military_attache(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with map_logic.diplomacy.military_attaches.
    from map_logic.diplomacy import military_attaches
    if not queries.fog_of_war_enabled(world_for(context).scenario_settings):
        return False, "Without fog of war, a military attaché shows nothing new."
    return military_attaches.can_send(sender, target, nation_data)

def _check_req_military_access(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if sender == target:
        return (False, 'a country already has access to itself')
    if queries.are_at_war(sender, target, nation_data):
        return (False, 'enemies cannot request military access')
    if queries.has_military_access(sender, target, nation_data):
        return (False, 'military access is already granted')
    if not queries.needs_military_access_request(sender, target, nation_data):
        return (False, 'military access is already available')
    return True, ""

def _check_join_wars(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with map_logic.diplomacy.war_calls.
    from map_logic.diplomacy import war_calls
    if not queries.are_in_same_faction(sender, target, nation_data):
        return (False, 'the countries are not in the same faction')
    reason = war_calls.request_block_reason(action_type, sender, target, nation_data)
    return not reason, reason

def _check_leave_faction(context, sender, target, action_type, nation_data, sender_data, target_data):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if not queries.get_country_faction(sender, nation_data):
        return False, "the sender is outside a faction"
    if not queries.can_choose_own_faction(sender, nation_data):
        return False, "a puppet follows its master's faction"
    return True, ""

TRADE_DEAL_TITLE = "Trade Deal"


ACTION_DEFINITIONS = {
    "WAR_DECLARATION": ActionDefinition(
        "unilateral", "send", _check_war_declaration, message_category="WAR", display_name="Declare War",
        send_handler="_send_war_declaration", retaliation_handler="_retaliate_war_declaration",
        lite_response="BETRAYAL",
        proactive_context="declaring war on {target} to reclaim rightful core territory, you are not negotiating",
        unilateral_notice="{sender} has DECLARED WAR on us!",
    ),
    "KICK_FACTION_MEMBER": ActionDefinition(
        "unilateral", "send", _check_faction_control, message_category="FACTION",
        send_handler="_send_kick_member", display_name="Kick from Faction", retaliation_handler="_retaliate_kick_member",
        announcement=("FACTION_KICK_NOTICE", "You have been removed from the faction."),
        lite_response="FACTION_BETRAYED",
        unilateral_notice="{sender} has expelled us from the faction!",
    ),
    "LEAVE_FACTION": ActionDefinition(
        "unilateral", "send", _check_leave_faction, message_category="FACTION",
        send_handler="_send_leave_faction", retaliation_handler="_retaliate_leave_faction",
        announcement=("FACTION_DEPARTURE_NOTICE", "We have left the faction."),
        lite_response="FACTION_BETRAYED",
        unilateral_notice="{sender} has abandoned our faction!",
    ),
    "DISBAND_FACTION": ActionDefinition(
        "unilateral", "send", _check_faction_control, message_category="FACTION",
        send_handler="_send_disband_faction", retaliation_handler="_retaliate_disband_faction",
        announcement=("FACTION_DISBANDED", "We have broken our faction."),
        lite_response="FACTION_DISBANDED_REACTION",
        unilateral_notice="{sender} has disbanded our faction!",
    ),
    "CLAIM_FACTION_LEADERSHIP": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="LEADERSHIP",
        send_handler="_send_leadership_claim",
        announcement=("PROACTIVE_CLAIM_LEADERSHIP", "The pact needs a stronger hand at its head. It will be ours."),
    ),
    "JUSTIFY_WARGOAL": ActionDefinition("unilateral", "send", _check_existing, message_category="WAR", display_name="Justify War Goal", send_handler="_send_justify_wargoal"),
    "ANNEX_PUPPET": ActionDefinition("unilateral", "send", _check_subject_control, message_category="PUPPET", send_handler="_send_annex_puppet"),
    "RELEASE_PUPPET": ActionDefinition("unilateral", "send", _check_subject_control, message_category="PUPPET", send_handler="_send_release_puppet"),
    "TAKE_PUPPETS": ActionDefinition("unilateral", "send", _check_subject_control, message_category="PUPPET", send_handler="_send_take_puppets"),
    "TAKE_DIVISION_COMMAND": ActionDefinition("unilateral", "send", _check_division_command, message_category="PUPPET", send_handler="_send_division_command"),
    "RETURN_DIVISION_COMMAND": ActionDefinition("unilateral", "send", _check_division_command, message_category="PUPPET", send_handler="_send_division_command"),
    "TAKE_PUPPET_TERRITORY": ActionDefinition("unilateral", "send", _check_puppet_territory, message_category="PUPPET", send_handler="_send_take_puppet_territory"),
    "CANCEL_MILITARY_ACCESS": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="ACCESS",
        send_handler="_send_cancel_military_access", short_name="Cancel Mil. Access",
        announcement="We no longer require military access through your territory.",
    ),
    "REVOKE_MILITARY_ACCESS": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="ACCESS",
        send_handler="_send_revoke_military_access", short_name="Revoke Mil. Access",
        announcement="Your military access through our territory has been revoked.",
        lite_response="ACCESS_REVOKED",
        unilateral_notice="{sender} has revoked our military access through their territory!",
    ),
    "FORWARD_MESSAGE": ActionDefinition("unilateral", "send", _check_existing, message_category="FORWARDED", send_handler="_send_forward"),
    "RECALL_VOLUNTEERS": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="VOLUNTEERS",
        send_handler="_send_volunteer_recall",
        announcement="We are recalling our volunteer divisions.",
        lite_response="VOLUNTEERS_RECALLED",
        unilateral_notice="{sender} is recalling the volunteer divisions that fought in our war!",
    ),
    "SEND_HOME_VOLUNTEERS": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="VOLUNTEERS",
        send_handler="_send_volunteers_home",
        announcement="Your volunteer divisions are being sent home.",
    ),
    "GUARANTEE": ActionDefinition(
        "unilateral", "send", _check_guarantee, message_category="GUARANTEE", display_name="Guarantee Independence",
        scenario_rule=("allow_guarantees", c.DEFAULT_ALLOW_GUARANTEES, "Guarantees are disabled in this scenario."),
        send_handler="_send_guarantee",
        lite_response="INDEPENDENCE_GUARANTEED",
        unilateral_notice="{sender} now guarantees our independence!",
    ),
    "REVOKE_GUARANTEE": ActionDefinition("unilateral", "send", _check_existing, message_category="GUARANTEE", send_handler="_send_guarantee_revoke"),
    "WITHDRAW_MILITARY_ATTACHE": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="ATTACHÉ", display_name="Withdraw Military Attaché",
        send_handler="_send_attache_withdrawal",
        announcement="We are withdrawing our military attaché.",
    ),
    "REVOKE_MILITARY_ATTACHE": ActionDefinition(
        "unilateral", "send", _check_existing, message_category="ATTACHÉ", display_name="Revoke Military Attaché",
        send_handler="_send_attache_revoke",
        announcement="Your military attaché has been revoked.",
    ),
    "JOIN_WARS": ActionDefinition(
        "bilateral", "reply", _check_join_wars, message_category="JOIN WAR",
        send_handler="_send_announcement", acceptance_effect="_accept_war_request", retaliation_handler="_retaliate_join_wars",
        announcement=("REQUEST_JOIN_WARS", "We request permission to join your ongoing wars."),
        lite_response="ACCEPTED_HELP",
        offer_name="offer to join our wars",
        proactive_context="mobilizing our forces to join your war against {target}",
        unilateral_notice="{sender} has mobilized their forces to join our ongoing wars!",
        proposal_notice="{sender} is offering to join YOUR ongoing wars.",
    ),
    "FACTION_INVITE": ActionDefinition(
        "bilateral", "reply", _check_faction_invite, message_category="FACTION",
        send_handler="_send_offer", acceptance_effect="_accept_faction_invite", display_name="Faction Invitation", short_name="Invite to Faction",
        announcement="We invite your country to join our faction.",
        cancelled_by_war=True,
        proactive_context="inviting you into our faction, since we are on good terms and would both be stronger for it",
        proposal_notice="{sender} is inviting you to join THEIR faction.",
    ),
    "JOIN_FACTION_REQ": ActionDefinition(
        "bilateral", "reply", _check_join_faction_req, message_category="FACTION", display_name="Request to Join Faction", short_name="Req. to Join Faction",
        offer_name="faction membership request",
        send_handler="_send_offer", acceptance_effect="_accept_join_request", retaliation_handler="_retaliate_join_faction_request",
        announcement="We formally request to join your faction.",
        cancelled_by_war=True,
        proactive_context="requesting to join your faction to stand against our mutual enemies",
        proposal_notice="{sender} is requesting to join YOUR faction.",
    ),
    "CEASEFIRE": ActionDefinition(
        "bilateral", "reply", _check_ceasefire, message_category="PEACE", display_name="White Peace", offer_name="white peace offer",
        send_handler="_send_offer", acceptance_effect="_accept_peace", retaliation_handler="_retaliate_ceasefire",
        announcement="We offer a white peace.",
        cancelled_by_war=True,
        proactive_context="offering a ceasefire because our nations cannot physically reach each other",
        proposal_notice="{sender} has proposed terms to end the war. Terms: {terms}",
    ),
    "CALL_TO_ARMS": ActionDefinition(
        "bilateral", "reply", _check_join_wars, message_category="AID CALL", display_name="Call to Arms",
        send_handler="_send_announcement", acceptance_effect="_accept_war_request", retaliation_handler="_retaliate_call_to_arms",
        announcement="We request your aid in our ongoing conflicts!",
        lite_response="ANSWERED_CALL",
        proactive_context="calling you to arms in our war against {target}",
        proposal_notice="{sender} is calling YOU to arms to join THEIR ongoing wars.",
    ),
    "CREATE_FACTION": ActionDefinition(
        "bilateral", "reply", _check_create_faction, message_category="FACTION",
        send_handler="_send_offer", acceptance_effect="_accept_create_faction", retaliation_handler="_retaliate_create_faction",
        announcement="We propose establishing a new faction together.",
        offer_name="plan for a new faction",
        cancelled_by_war=True,
        proactive_context="proposing to create a new faction together to combat mutual threats",
    ),
    "PEACE_TREATY": ActionDefinition(
        "bilateral", "reply", _check_ceasefire, message_category="PEACE",
        send_handler="_send_offer", acceptance_effect="_accept_peace",
        announcement="We propose terms to end this war.",
        cancelled_by_war=True,
        proactive_context="offering terms to end the war between us, which has gone badly for us",
        proposal_notice="{sender} has proposed terms to end the war. Terms: {terms}",
    ),
    "TRADE": ActionDefinition(
        "bilateral", "reply", _check_existing, message_category="TRADE",
        send_handler="_send_offer", acceptance_effect="_accept_trade", display_name=TRADE_DEAL_TITLE,
        announcement=f"We propose a {TRADE_DEAL_TITLE.lower()}.",
        refusal_response="REJECT_TRADE",
        proactive_context="proposing an exchange of resources, each of us sending what the other lacks",
        proposal_notice=f"{{sender}} has proposed a {TRADE_DEAL_TITLE}. Terms: {{terms}}",
    ),
    "REQ_MILITARY_ACCESS": ActionDefinition(
        "bilateral", "reply", _check_req_military_access, message_category="ACCESS", display_name="Request Military Access", short_name="Request Mil. Access",
        send_handler="_send_offer", acceptance_effect="_accept_military_access",
        announcement="We formally request military access to move our troops through your territory.",
        offer_name="military access request",
        proactive_context="requesting military access through your territory since we are both fighting a common enemy",
        proposal_notice="{sender} is requesting military access to move their troops through your territory.",
    ),
    "SEND_MILITARY_ATTACHE": ActionDefinition(
        "bilateral", "reply", _check_send_military_attache, message_category="ATTACHÉ", display_name="Send Military Attaché",
        scenario_rule=("allow_military_attaches", c.DEFAULT_ALLOW_MILITARY_ATTACHES, "Military attachés are disabled in this scenario."),
        acceptance_effect="_accept_military_attache",
        announcement="We request to send a military attaché to observe your war.",
        offer_name="military attaché request",
        proactive_context="requesting to send a military attaché to observe your war",
        proposal_notice="{sender} is requesting to send a military attaché to observe your war.",
    ),
    "SEND_VOLUNTEERS": ActionDefinition(
        "bilateral", "reply", _check_existing, message_category="VOLUNTEERS",
        scenario_rule=("allow_volunteers", c.DEFAULT_ALLOW_VOLUNTEERS, "Volunteers are disabled in this scenario."),
        send_handler="_send_volunteer_offer", acceptance_effect="_accept_volunteers",
        announcement="We offer volunteer divisions for your war.",
        offer_name="volunteer offer",
    ),
}

UNILATERAL_ACTIONS = [action for action, definition in ACTION_DEFINITIONS.items() if definition.category == "unilateral"]
BILATERAL_ACTIONS = [action for action, definition in ACTION_DEFINITIONS.items() if definition.category == "bilateral"]
WAR_CANCELLED_ACTIONS = [action for action, definition in ACTION_DEFINITIONS.items() if definition.cancelled_by_war]
LITE_RESPONSE_KEYS = {action: definition.lite_response for action, definition in ACTION_DEFINITIONS.items()
                      if definition.lite_response}
REFUSAL_RESPONSE_KEYS = {action: definition.refusal_response for action, definition in ACTION_DEFINITIONS.items()
                         if definition.refusal_response}


def action_display_name(action, *, short=False):
    """Return the UI label, with a short form for narrow controls where available."""
    definition = ACTION_DEFINITIONS.get(action)
    if definition:
        if short and definition.short_name:
            return definition.short_name
        if definition.display_name:
            return definition.display_name
    return action.replace("_", " ").title()


def action_offer_name(action):
    """Return the noun for a proposal inside a sentence, such as "peace treaty"."""
    definition = ACTION_DEFINITIONS.get(action)
    if definition and definition.offer_name:
        return definition.offer_name
    return action_display_name(action).lower()


def handlers_for(field, namespace):
    """Resolve names in the owning module once its handlers have been defined."""
    handlers = {}
    for action, definition in ACTION_DEFINITIONS.items():
        name = getattr(definition, field)
        if name is not None:
            handlers[action] = namespace[name]
    return handlers


def turned_off_reason(action, scenario_settings):
    """Why the scenario rules turn this action off for every country, or "" when they allow it."""
    # Local import: avoids a circular import with data.queries.
    from data import queries
    rule = ACTION_DEFINITIONS[action].scenario_rule
    if rule is None:
        return ""
    key, default, reason = rule
    return "" if queries.get_scenario_flag(key, default, scenario_settings) else reason


def availability(context, sender, target, action, *, phase="draft", scripted=False, responses=None, allow_member_disband=False):
    """Check game rules independently of selection, player authority, and AI preference.

    `scripted` says a scripted event chose this action, which global rules may exempt.
    A focus reward can allow a member to disband its own faction at delivery.
    """
    # Local import: avoids a circular import with map_logic.diplomacy.global_rules.
    from map_logic.diplomacy import global_rules, peace_scope
    world = world_for(context)
    nation_data = world.nation_data
    sender_data, target_data = nation_data.get(sender), nation_data.get(target)
    if not isinstance(sender_data, dict) or not isinstance(target_data, dict):
        return Availability(False, "one of the countries no longer exists")
    if not isinstance(action, str):
        return Availability(False, "invalid diplomatic action")
    if action.startswith("MSG:"):
        return Availability(True)
    definition = ACTION_DEFINITIONS.get(action)
    if definition is None:
        return Availability(False, "unknown diplomatic action")
    if allow_member_disband and action == "DISBAND_FACTION" and phase == "send" and sender == target:
        # Local import: avoids a circular import with data.queries.
        from data import queries
        allowed = bool(queries.get_country_faction(sender, nation_data))
        reason = "" if allowed else "the sender is outside a faction"
    else:
        reason = turned_off_reason(action, world.scenario_settings)
        allowed = not reason
        if allowed:
            allowed, reason = definition.legality(context, sender, target, action, nation_data, sender_data, target_data)
    if allowed and action in ("PEACE_TREATY", "CEASEFIRE"):
        send_turn = world.time_manager.total_turns if phase == "send" else None
        reason = peace_scope.offer_block_reason(sender, target, nation_data, responses=responses, send_turn=send_turn)
        allowed = not reason
    if allowed:
        choice = global_rules.Choice(global_rules.is_ai_controlled(context, sender), scripted=scripted)
        reason = global_rules.forbidden_reason(context, sender, target, action, choices=(choice,))
        allowed = not reason
    return Availability(allowed, reason)

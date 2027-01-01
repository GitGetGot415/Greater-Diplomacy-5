"""Who may ask whom into a war, and which of the two ways round it is.

There are exactly two of these messages and they are mirror images:

    CALL_TO_ARMS   "come and fight in a war of ours"     -- the caller is at war
    JOIN_WARS      "let us fight in a war of yours"      -- the target is at war

Which one is correct is not a matter of taste, it is a fact about the two
countries' war lists, and until now nothing checked it. The proactive AI pass
worked it out properly (ai_diplomacy._call_faction_to_arms and
_join_faction_wars_proactively each look for wars the other side is missing),
but the branch that queues a *model's* chosen action did not: JOIN_WARS,
PEACE_TREATY and JOIN_FACTION_REQ each got a guard and CALL_TO_ARMS got a single
unguarded line. `ai_prompts` states the rule in prose to the model and hopes.

So a country in no faction, at war with nobody, could call the player to arms --
which is what `Hungary left and then asked to join in a faction war what` is a
save of:

    Hungary: faction = ""  at_war_with = []
             pending_diplomacy = {"German Reich": {"action": "CALL_TO_ARMS", ...}}

and an autonomous puppet, whose wars are by definition its master's already,
could call its own master to arms in them. It had picked the wrong one of the
pair: what it meant was "let us join you", and the fix is to send that instead
of the reverse of it.

Deliberately its own module rather than an addition to data/queries/ -- a mod
may ship its own copy of one of those files and shadow it wholesale, taking a new
function down with it. Same reasoning as map_logic/diplomacy/restrictions.py.
"""

from data import queries
from map_logic.ai import ai_prompts

CALL_TO_ARMS = "CALL_TO_ARMS"
JOIN_WARS = "JOIN_WARS"
WAR_REQUESTS = (CALL_TO_ARMS, JOIN_WARS)


def are_pledged(caller, target, nation_data):
    """Whether these two owe each other help at all.

    A faction is the ordinary answer. A master and its subject are the other
    one: a puppet is not always in its overlord's faction, and the two of them
    are bound more tightly than any pact -- pull_puppets_into_war drags a subject
    into its master's wars without asking.
    """
    if caller == target:
        return False
    if queries.are_in_same_faction(caller, target, nation_data):
        return True

    mine = nation_data.get(caller, {})
    theirs = nation_data.get(target, {})
    return mine.get("master") == target or theirs.get("master") == caller


def _unshared_enemies(country, other, nation_data):
    theirs = set(queries.get_enemies(other, nation_data))
    return [enemy for enemy in queries.get_enemies(country, nation_data) if enemy not in theirs and enemy != other]


def unshared_wars(country, other, nation_data):
    """Wars `country` is fighting that `other` is not, and could still join.

    A truce is a signed peace, and being called to arms is not a reason to tear
    one up -- join_faction_wars already refuses to, so a call naming only truced
    enemies would be answered by doing nothing at all.
    """
    return [enemy for enemy in _unshared_enemies(country, other, nation_data)
            if (enemy in nation_data and not queries.are_in_same_faction(other, enemy, nation_data))
            and not queries.has_active_truce(other, enemy, nation_data)
            and not queries.has_active_truce(enemy, other, nation_data)]


def parties(action, proposer, recipient):
    """Return the belligerent and the country being asked to join."""
    return (proposer, recipient) if action == CALL_TO_ARMS else (recipient, proposer)


def recently_settled(country, enemy, nation_data):
    """Whether the existing postwar relation marker is still active."""
    entry = nation_data[country].get("temp_modifiers", {}).get(enemy, {}).get("recent_war", 0)
    return bool(queries.modifier_value(entry))


def intended_action(caller, target, nation_data):
    """Prefer asking for help when either direction would be legal."""
    return next((action for action in WAR_REQUESTS
                 if is_honest(action, caller, target, nation_data)), None)


def is_honest(action, caller, target, nation_data):
    return action not in WAR_REQUESTS or not request_block_reason(action, caller, target, nation_data)


def request_block_reason(action, proposer, recipient, nation_data):
    """Recheck the explicitly chosen direction against current war and authority."""
    if action not in WAR_REQUESTS:
        return ""
    fighter, joiner = parties(action, proposer, recipient)
    master = nation_data.get(joiner, {}).get("master")
    if not are_pledged(proposer, recipient, nation_data):
        key = "WAR_REQUEST_NO_PLEDGE"
    elif master:
        key = "WAR_REQUEST_CONTACT_OVERLORD"
    elif not queries.get_enemies(fighter, nation_data):
        key = "WAR_REQUEST_NO_ACTIVE_WARS"
    elif queries.are_at_war(fighter, joiner, nation_data):
        key = "WAR_REQUEST_OPPOSING_SIDES"
    elif not _unshared_enemies(fighter, joiner, nation_data):
        key = "WAR_REQUEST_ALREADY_FIGHTING"
    elif not unshared_wars(fighter, joiner, nation_data):
        key = "WAR_REQUEST_TRUCES"
    else:
        return ""
    return ai_prompts.AI_FALLBACK_RESPONSES[key].format(
        fighter=queries.get_country_display_name(fighter, nation_data),
        joiner=queries.get_country_display_name(joiner, nation_data),
        master=queries.get_country_display_name(master, nation_data) if master else "")


def closed_request_text(action, proposer, recipient, reason, nation_data):
    fighter = proposer if action == CALL_TO_ARMS else recipient
    return ai_prompts.AI_FALLBACK_RESPONSES["WAR_REQUEST_CLOSED"].format(
        reason=reason, fighter=queries.get_country_display_name(fighter, nation_data))

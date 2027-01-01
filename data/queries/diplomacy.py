"""Diplomatic status: wars, military access, truces, and pending message state."""

import data.constants as c
# action_definitions imports queries, so read its tables through the module at call time.
from map_logic.diplomacy import action_definitions


def add_country_list_entry(nation_data, country, field, entry):
    """Add one entry to a country's list field, returning whether it was new."""
    entries = nation_data[country].setdefault(field, [])
    if not isinstance(entries, list):
        entries = nation_data[country][field] = []
    if entry in entries:
        return False
    entries.append(entry)
    return True


def remove_country_list_entry(nation_data, country, field, entry):
    """Remove one entry from a country's list field, dropping the field when it empties."""
    entries = nation_data.get(country, {}).get(field, [])
    if not isinstance(entries, list) or entry not in entries:
        return False
    entries.remove(entry)
    if not entries:
        nation_data[country].pop(field, None)
    return True


def country_list_entries(nation_data, country, field):
    """A country's list field in order and without repeats. A missing or malformed field is empty."""
    entries = nation_data.get(country, {}).get(field, [])
    return list(dict.fromkeys(entries)) if isinstance(entries, list) else []


def drop_ineligible_entries(nation_data, field, is_eligible):
    """Remove the entries of one list field that ``is_eligible(country, entry, nation_data)`` rejects.

    Its first result is whether the entry may stay. Empty and malformed fields
    go too. Returns the removed (country, entry) pairs.
    """
    removed = []
    for country, data in list(nation_data.items()):
        if not isinstance(data, dict) or field not in data:
            continue
        kept = []
        for entry in country_list_entries(nation_data, country, field):
            if is_eligible(country, entry, nation_data)[0]:
                kept.append(entry)
            else:
                removed.append((country, entry))
        if kept:
            data[field] = kept
        else:
            del data[field]
    return removed


def are_at_war(country_a, country_b, nation_data):
    """Returns True if country_b is in country_a's war list."""
    return country_b in get_enemies(country_a, nation_data)


def has_military_access(moving_country, target_owner, nation_data):
    """Returns True if the target_owner has granted military access to the moving_country."""
    return moving_country in nation_data.get(target_owner, {}).get("military_access", [])


def get_military_access_granted_by(country, nation_data):
    """Who this country lets march through its territory."""
    return list(nation_data.get(country, {}).get("military_access", []))


def get_military_access_granted_to(country, nation_data):
    """Whose territory this country may march through.

    Access is stored only on the granting side, so the reverse direction needs a
    sweep -- there is no index for it. Cheap enough for a panel that redraws on
    selection, but do not call it per frame on a large map.
    """
    return sorted(other for other, data in nation_data.items()
                  if isinstance(data, dict) and country in (data.get("military_access") or ()))


def can_negotiate_peace(country, other, nation_data):
    """Whether `country` may settle a war with `other` on its own authority.

    A puppet's wars are its master's business. It may still make peace WITH its
    master, since that is how an independence war ends -- the mirror of the
    existing rule that a puppet may only declare war on its master.

    Nothing enforced this before: thirteen separate paths could initiate or
    accept a peace, and none of them looked at `master`, so a subject could sign
    its own treaty while its overlord was still fighting.
    """
    master = nation_data.get(country, {}).get("master", "")
    return not master or master == other


def can_choose_own_faction(country, nation_data):
    """Whether `country` may join, be invited into, or leave a faction alone.

    A puppet's alignment is its master's, exactly as its wars are -- it follows
    its overlord in and out through pull_puppets_into_faction and its opposite,
    and has no say of its own. Nothing checked this either, so a subject could
    sit in a faction its master had never joined: in saves/Madagascar but not
    France, French Madagascar was in the Axis while Vichy France was in nothing.

    Founding a faction is deliberately not covered. finalize_create_faction
    already redirects to the master, so the puppet is not acting alone there.
    """
    return not nation_data.get(country, {}).get("master", "")


def get_enemies(country, nation_data):
    """Who a country is at war with. The one place the key name is spelled out."""
    return nation_data.get(country, {}).get("at_war_with", [])


def get_diplomatic_status(sender, target, nation_data):
    """Safely unpacks the pending diplomacy dictionary. Returns (action_string, turns_int)."""
    pending = nation_data.get(sender, {}).get("pending_diplomacy", {}).get(target, {})
    
    action = pending.get("action", "")
    turns = pending.get("turns", 0)
    
    # Failsafe
    if isinstance(action, dict): 
        action = ""
        
    return action, turns


def get_message_draft(sender, target, nation_data):
    """Returns the draft text if one exists and hasn't been sent."""
    draft_list = nation_data.get(sender, {}).get("draft_lists", {}).get(target, [])
    if draft_list:
        return "\n".join(draft_list)

    pending = nation_data.get(sender, {}).get("pending_diplomacy", {}).get(target, {})
    if isinstance(pending, dict) and pending.get("turns", 0) == 0:
        action = pending.get("action", "")
        if isinstance(action, str) and action.startswith("MSG:"):
            return action[4:]
        if not action and "message" in pending:
            return pending["message"]
    return ""


def is_diplomat_busy(sender, target, nation_data):
    """Returns True if the diplomat is currently traveling."""
    action, turns = get_diplomatic_status(sender, target, nation_data)
    is_unilateral = action in action_definitions.UNILATERAL_ACTIONS

    if is_unilateral or action.startswith("MSG:"):
        return False

    return turns > 0


def get_incoming_justifications_count(country, nation_data, id_to_province):
    """Returns the number of active claim justifications against the given country."""
    count = 0
    for other_country, data in list(nation_data.items()):
        if other_country == country: continue
        queue = data.get("claim_queue", [])
        if queue:
            q = queue[0]  # Only check the active justification
            if q.get("turns_left", 0) < c.CLAIM_TURN_NON_CORE: # Hide if made this turn
                prov = id_to_province.get(q["prov_id"])
                if prov and prov.get("owner") == country:
                    count += 1
    return count


def has_unanswered_request(country, other_country, nation_data):
    """True if other_country has a live proposal waiting on country's answer.

    The single source of truth for "this contact needs your attention" -- the map
    badge and the per-contact badge in the messages screen both read it, so they
    can never disagree about what is outstanding.
    """
    record = nation_data.get(country, {})
    choice = record.get("peace_choices", {}).get(other_country, {})
    if choice and not choice.get("selected"):
        return True
    req = nation_data.get(other_country, {}).get("pending_diplomacy", {}).get(country)
    if not isinstance(req, dict):
        return False
    if req.get("turns", 0) <= 0 or req.get("action", "") not in action_definitions.BILATERAL_ACTIONS:
        return False

    # Already answered this turn -- the reply just hasn't been processed yet.
    my_response = record.get("diplo_responses", {}).get(other_country)
    if isinstance(my_response, dict) and my_response.get("verdict"):
        return False
    return True


def get_pending_request_senders(country, nation_data):
    """Every country currently waiting on an answer from `country`.

    Iterates a snapshot of the keys: this runs from the badge-drawing path, which
    can land mid-turn while nation_data is still growing (faction war maps, newly
    released countries), and a live iterator would blow up there.
    """
    return [other for other in list(nation_data)
            if other != country and has_unanswered_request(country, other, nation_data)]


def get_unread_message_count(country, nation_data):
    """Returns the total number of unread messages and unanswered requests for a country."""
    # If the user is the spectator, count unread messages across ALL playable countries
    if country == "Spectator":
        # The message service uses queries for country names and diplomacy state.
        from map_logic.diplomacy.diplomacy_messages import system_notice_id

        # Calling get_pending_request_senders() once per playable country -- as this
        # used to -- reruns its full nation_data scan every time, which makes the
        # whole thing O(countries^2). Every pending request lives as one entry in its
        # sender's own pending_diplomacy dict, so a single pass building a
        # recipient -> count map does the exact same accounting in O(countries +
        # pending requests) instead, with identical results.
        pending_counts = {}
        for sender, sender_data in nation_data.items():
            for recipient, req in sender_data.get("pending_diplomacy", {}).items():
                if not isinstance(req, dict):
                    continue
                if req.get("turns", 0) <= 0 or req.get("action", "") not in action_definitions.BILATERAL_ACTIONS:
                    continue
                my_response = nation_data.get(recipient, {}).get("diplo_responses", {}).get(sender)
                if isinstance(my_response, dict) and my_response.get("verdict"):
                    continue
                pending_counts[recipient] = pending_counts.get(recipient, 0) + 1

        total_unread = 0
        unread_notices = set()
        for n_name, n_data in nation_data.items():
            if n_data.get("is_playable", False):
                inbox = n_data.get("inbox", [])
                for msg in inbox:
                    if msg.get("spectator_read", False):
                        continue
                    key = system_notice_id(msg)
                    if key:
                        unread_notices.add(key)
                    else:
                        total_unread += 1
                total_unread += pending_counts.get(n_name, 0)
                total_unread += sum(not choice.get("selected") for choice in tuple(n_data.get("peace_choices", {}).values()))
        return total_unread + len(unread_notices)

    # Standard logic for normal players
    inbox = nation_data.get(country, {}).get("inbox", [])
    # Ignore messages where the sender is the country itself
    unread_count = sum(1 for msg in inbox if not msg.get("read", False) and msg.get("sender") != country)
    unread_count += len(get_pending_request_senders(country, nation_data))

    return unread_count


def has_active_truce(country_a, country_b, nation_data):
    """Returns True if there is an active non-aggression pact/truce between the two countries."""
    if country_a not in nation_data: return False
    return nation_data[country_a].get("truces", {}).get(country_b, 0) > 0


def get_active_truces(country, nation_data):
    """Countries this one currently holds a truce with, mapped to turns remaining."""
    truces = nation_data.get(country, {}).get("truces", {})
    return {other: turns for other, turns in truces.items() if turns > 0}

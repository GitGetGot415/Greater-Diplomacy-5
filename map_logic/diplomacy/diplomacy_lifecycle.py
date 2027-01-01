"""Own request identity, channel writes, and permitted timing transitions.

The existing turns field remains the canonical request age. State is derived
from that age and the action. Responses have no travelling request age.
"""

import copy
from enum import Enum
import json
import uuid

import data.constants as c
from data.state_access import world_for
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, UNILATERAL_ACTIONS


class RequestState(Enum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    AWAITING_REPLY = "awaiting_reply"
    AWAITING_REACTION = "awaiting_reaction"
    EXPIRED = "expired"


def request_state(record):
    age = record.get("turns", 0)
    if age == 0:
        return RequestState.SCHEDULED if record.get("timer", 0) > 0 else RequestState.DRAFT
    if record.get("action") in BILATERAL_ACTIONS:
        return RequestState.AWAITING_REPLY if age == 1 else RequestState.EXPIRED
    return RequestState.AWAITING_REACTION


def put_request(nation_data, sender, target, action, **extra):
    """Replace one outgoing channel with a fresh identity, independent of replies."""
    channel = nation_data.setdefault(sender, {}).setdefault("pending_diplomacy", {})
    return put_request_in_channel(channel, target, action, **extra)


def put_request_in_channel(channel, target, action, **extra):
    """Support callers which already hold the canonical outgoing channel."""
    record = {"action": action, "turns": 0, "timer": 0, "request_id": uuid.uuid4().hex}
    record.update(extra)
    channel[target] = record
    return record


def remove_request(pending, target, *, request_id=None):
    record = pending.get(target)
    if target not in pending:
        return False
    if request_id is not None and record.get("request_id") != request_id:
        return False
    del pending[target]
    return True


def advance_request(record):
    """Advance at the existing pass boundary without changing processing order."""
    if record.get("timer", 0) > 0:
        raise ValueError("A scheduled request must finish its timer before delivery.")
    record["turns"] = record.get("turns", 0) + 1
    return request_state(record)


def tick_schedule(record):
    """Return true on the existing scheduled execution turn."""
    if record.get("timer", 0) <= 0:
        return True
    record["timer"] -= 1
    return record["timer"] <= 0


def put_response(nation_data, recipient, sender, verdict, action, **extra):
    """Bind an answer to the current request without creating a travelling reply."""
    request = nation_data.get(sender, {}).get("pending_diplomacy", {}).get(recipient, {})
    record = {"verdict": verdict, "action": action, "message": "",
              "request_id": request.get("request_id")}
    record.update(extra)
    nation_data.setdefault(recipient, {}).setdefault("diplo_responses", {})[sender] = record
    return record


def remove_response(responses, sender):
    if sender not in responses:
        return False
    del responses[sender]
    return True


#: Notices that a country received and will react to on the next turn. They stay
#: out of the sender's pending_diplomacy, so its next offer cannot erase them.
PENDING_REACTIONS_KEY = "pending_reactions"


def await_reaction(nation_data, sender, target, action, content=""):
    """Record that target reacts next turn to a one-sided action that sender has finished."""
    nation_data[target].setdefault(PENDING_REACTIONS_KEY, []).append(
        {"sender": sender, "action": action, "content": content})


def take_reactions(nation_data):
    """Remove and return every reaction owed from the previous turn, as AI reply tasks."""
    return [{"sender": entry["sender"], "target": country, "action": entry["action"], "content": entry["content"]}
            for country, data in nation_data.items() if isinstance(data, dict)
            for entry in data.pop(PENDING_REACTIONS_KEY, [])]


def response_matches_request(response, request):
    """A cancelled request's response cannot resolve its replacement."""
    reference = response.get("request_id")
    if reference is None:
        # Only the older-data adapter supplies this marker. Network input strips it.
        return response.get("legacy_unmatched", False)
    return (request is not None and reference == request.get("request_id")
            and response.get("action") == request.get("action"))


def canonical_response_reference(nation_data, recipient, sender, response):
    """Adapt supported older input and check references against host-owned requests."""
    return normalize_response_reference(nation_data, recipient, sender, response)


def apply_draft(nation_data, sender, pending, responses, draft_lists):
    """Install validated intent while retaining server-owned travelling requests."""
    # Message helpers import the lifecycle module during startup.
    from map_logic.diplomacy.diplomacy_messages import FORWARD_ACTION

    normalize_diplomatic_records(nation_data)
    country = nation_data[sender]
    current = country.setdefault("pending_diplomacy", {})
    in_flight = {target: copy.deepcopy(record) for target, record in current.items()
                 if record.get("turns", 0) > 0}
    for record in in_flight.values():
        if record.get("action", "").startswith("MSG:"):
            record.pop("forwarded_message", None)
            record.pop("forwarded_source", None)
    for target, intent in pending.items():
        if target in in_flight:
            original = in_flight[target]
            if original.get("action", "").startswith("MSG:") and intent.get("action") == FORWARD_ACTION:
                if intent.get("request_id") != original.get("request_id"):
                    raise ValueError("That forward refers to an expired message. Reload the current turn.")
                original["forwarded_message"] = copy.deepcopy(intent["forwarded_message"])
                original["forwarded_source"] = intent["forwarded_source"]
                continue
            # Executed unilateral actions can be replaced, as in local play.
            if (in_flight[target].get("action") not in UNILATERAL_ACTIONS
                    or intent.get("turns", 0) > 0):
                continue
        old = current.get(target)
        record = copy.deepcopy(intent)
        # Keep the host identity of an unchanged unsent draft. Client identities
        # are references and cannot establish a new authoritative identity.
        comparable = lambda entry: {key: value for key, value in entry.items() if key != "request_id"}
        identity = (old.get("request_id") if old is not None
                    and comparable(old) == comparable(record) else None)
        record.pop("request_id", None)
        action = record.pop("action")
        if identity:
            record["request_id"] = identity
        in_flight[target] = put_request(nation_data, sender, target, action, **record)
    current.clear()
    current.update(in_flight)
    answer_map = country.setdefault("diplo_responses", {})
    answer_map.clear()
    for target, response in responses.items():
        record = copy.deepcopy(response)
        verdict, action = record.pop("verdict"), record.pop("action")
        put_response(nation_data, sender, target, verdict, action, **record)
    country["draft_lists"] = copy.deepcopy(draft_lists)


def answer_ratification(nation_data, member, verdict, *, treaty_id=None):
    request = nation_data.get(member, {}).get("pending_ratification")
    if not isinstance(request, dict):
        return False
    if treaty_id is not None and treaty_id != request.get("treaty_id"):
        raise ValueError("That ratification refers to an expired treaty.")
    if verdict is None:
        request.pop("verdict", None)
    else:
        request["verdict"] = verdict
    return True


def normalize_response_reference(nation_data, recipient, sender, response):
    """Bind omitted older references and validate supplied references against host state."""
    request = nation_data.get(sender, {}).get("pending_diplomacy", {}).get(recipient)
    if request is not None:
        request = normalize_diplomatic_request(copy.deepcopy(request), sender, recipient)
    reference = response.get("request_id")
    if reference is not None:
        if (not isinstance(reference, str) or request is None
                or reference != request.get("request_id") or response.get("action") != request.get("action")):
            raise ValueError("That response refers to an expired diplomatic request.")
        return {"request_id": reference}
    existing = nation_data.get(recipient, {}).get("diplo_responses", {}).get(sender)
    if isinstance(existing, dict) and existing.get("legacy_unmatched") and response == existing:
        return {"legacy_unmatched": True}
    if request is not None and response.get("action") == request.get("action"):
        return {"request_id": request["request_id"]}
    # Older files can contain standalone responses with copied treaty terms.
    return {"legacy_unmatched": True}


def normalize_diplomatic_request(entry, sender, target):
    """Give older requests reproducible identities without gameplay randomness."""
    if not isinstance(entry, dict):
        raise ValueError("A diplomatic request must be a record.")
    identity = entry.get("request_id")
    if identity is None:
        payload = json.dumps([sender, target, entry], sort_keys=True, separators=(",", ":"))
        entry["request_id"] = uuid.uuid5(uuid.NAMESPACE_URL, "gd5:diplomacy:" + payload).hex
    elif not isinstance(identity, str) or not identity or len(identity) > 128:
        raise ValueError("A diplomatic request_id must be a nonempty string of at most 128 characters.")
    return entry


def normalize_diplomatic_records(nation_data):
    """Normalize both channels after loading requests, preserving unknown fields."""
    for sender, country in nation_data.items():
        if not isinstance(country, dict):
            continue
        pending = country.get("pending_diplomacy", {})
        for target, entry in list(pending.items()):
            pending[target] = normalize_diplomatic_request(entry, sender, target)
    for recipient, country in nation_data.items():
        if not isinstance(country, dict):
            continue
        for sender, response in country.get("diplo_responses", {}).items():
            if not isinstance(response, dict) or "request_id" in response:
                continue
            request = nation_data.get(sender, {}).get("pending_diplomacy", {}).get(recipient, {})
            if isinstance(request, dict) and request.get("action") == response.get("action"):
                response["request_id"] = request["request_id"]
            else:
                # Older saves could contain standalone responses with copied terms.
                response["legacy_unmatched"] = True
    for signatory, country in nation_data.items():
        if not isinstance(country, dict):
            continue
        treaty = country.get("pending_treaty")
        if not isinstance(treaty, dict):
            continue
        if not treaty.get("treaty_id"):
            payload = json.dumps([signatory, treaty], sort_keys=True, separators=(",", ":"))
            treaty["treaty_id"] = uuid.uuid5(uuid.NAMESPACE_URL, "gd5:ratification:" + payload).hex
        for member in treaty.get("awaiting", []):
            request = nation_data.get(member, {}).get("pending_ratification")
            if isinstance(request, dict):
                request.setdefault("treaty_id", treaty["treaty_id"])
    return nation_data


def normalize_diplomacy_channels(nation_data):
    """Give every country its diplomatic channels and identify their records."""
    for country in nation_data.values():
        country.setdefault("at_war_with", [])
        country.setdefault("guarantees", [])
        country.setdefault("military_attaches", [])
        country.setdefault("pending_diplomacy", {})
        country.setdefault("diplo_responses", {})
    return normalize_diplomatic_records(nation_data)


def reset_editor_setup(context):
    """Remove live diplomatic setup and refund held offers. Preserve historical records."""
    # These effect owners import lifecycle helpers. Load them after module initialization.
    from map_logic.diplomacy import deal_effects, faction_records, treaty_effects, volunteers

    world = world_for(context)
    volunteers.end_all_missions(context)
    faction_records.restore(context, {})
    list_fields = ("at_war_with", "puppets", "guarantees", "military_attaches", "military_access",
                   "pending_military_attache_revocations", "pending_volunteer_send_homes", PENDING_REACTIONS_KEY,
                   "return_queue", "release_puppet_queue")
    table_fields = ("relations", "wargoals", "temp_modifiers", "pending_diplomacy", "diplo_responses",
                    "diplo_cooldowns", "truces", "draft_lists", "war_durations",
                    "military_access_reasons", "volunteer_missions")
    for country, data in world.nation_data.items():
        if country in c.UNPLAYABLE_COUNTRIES or country == "WAR_PRE_MAPS":
            continue
        for request in data.get("pending_diplomacy", {}).values():
            deal_effects.release_escrow(world.nation_data, request.get("escrow"), country)
        treaty = data.get("pending_treaty", {})
        deal_effects.release_escrow(world.nation_data, treaty.get("escrow"), country)
        for opponent in list(data.get("peace_choices", {})):
            treaty_effects.close_peace_choice(world.nation_data, country, opponent)
        for field in list_fields:
            if field in data:
                data[field] = []
        for field in table_fields:
            if field in data:
                data[field] = {}
        data["master"] = ""
        data["puppet_type"] = ""
        for field in ("faction_pressure", "faction_tenure", "is_created_integrated_puppet",
                      "pending_treaty", "pending_ratification"):
            data.pop(field, None)
    world.nation_data.pop("WAR_PRE_MAPS", None)

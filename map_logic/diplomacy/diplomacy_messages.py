
from data.state_access import world_for
import copy
import uuid

import data.constants as c
from data import queries
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle

from map_logic.diplomacy import deal as deal_mod, peace_scope
from map_logic.ai import ai_prompts
from map_logic.diplomacy.action_definitions import ACTION_DEFINITIONS, BILATERAL_ACTIONS

LLM_REPLY_DIAGNOSTICS_FIELD = "llm_reply_diagnostics"
RELEASE_FAILED_ACTION = "RELEASE_PUPPET_FAILED"
RELEASE_LOST_TERRITORY_ACTION = "RELEASE_PUPPET_LOST_TERRITORY"
RELEASE_NOTICE_ACTIONS = (RELEASE_FAILED_ACTION, RELEASE_LOST_TERRITORY_ACTION)

# What kind of act a message announced, for anyone reading a list of them.
#
# A message's `type` is either TEXT or DIPLOMACY and cannot become more
# specific: the literal "DIPLOMACY" is what raises the popup and what draws the
# gold bubble, so widening it would change behaviour rather than labelling it.
# The action is recorded on the message instead and resolved through here for
# display, which is why a spectator's overview used to be a column of the word
# DIPLOMACY with a trade, a war and a faction invite all indistinguishable.
#
# An action with no entry reads DIPLOMACY, so a mod adding one is unlabelled
# rather than broken.
MESSAGE_CATEGORIES = {
    "WAR_DECLARATION": "WAR",
    "JUSTIFY_WARGOAL": "WAR",

    # Allies combining their war efforts, not a war being declared. Both of
    # these read WAR at first, which is the one thing in the column a reader
    # cannot afford to misread: "WAR" from an ally you are already fighting
    # beside looks exactly like that ally turning on you. Neither of them
    # starts a war -- CALL_TO_ARMS asks an ally into ours, JOIN_WARS asks to be
    # let into theirs.
    #
    # They shared one label on the theory that which way round it is, is on the
    # row already. It is not: the row is a sender, a receiver and a line of
    # prose, and the prose is written by a model that gets the direction wrong.
    # An autonomous puppet offering to join its master's war arrived saying "we
    # request your aid" under a label reading JOIN WAR, and the only way to tell
    # which of the two had actually been sent was to open it. "CALL TO ARMS"
    # renders at exactly the Type column's 100px with nothing to spare, so the
    # short form carries it.
    "CALL_TO_ARMS": "AID CALL",
    "JOIN_WARS": "JOIN WAR",
    "SEND_VOLUNTEERS": "VOLUNTEERS",
    "RECALL_VOLUNTEERS": "VOLUNTEERS",
    "SEND_HOME_VOLUNTEERS": "VOLUNTEERS",
    "GUARANTEE": "GUARANTEE",
    "REVOKE_GUARANTEE": "GUARANTEE",

    "CEASEFIRE": "PEACE",
    "PEACE_TREATY": "PEACE",
    # Terms your own faction leader signed on your behalf, which you may refuse
    # at the cost of your membership. Its own label because it is the one kind
    # of message where doing nothing still binds you.
    "RATIFY_TREATY": "RATIFY",

    "TRADE": "TRADE",

    "FACTION_INVITE": "FACTION",
    "JOIN_FACTION_REQ": "FACTION",
    "CREATE_FACTION": "FACTION",
    "LEAVE_FACTION": "FACTION",
    "DISBAND_FACTION": "FACTION",
    "KICK_FACTION_MEMBER": "FACTION",
    # Its own label rather than FACTION: every other row in that group is
    # somebody joining or leaving, and this one is the bloc changing hands over
    # the head of the nation that founded it.
    "CLAIM_FACTION_LEADERSHIP": "LEADERSHIP",

    "REQ_MILITARY_ACCESS": "ACCESS",
    "SEND_MILITARY_ATTACHE": "ATTACHÉ",
    "WITHDRAW_MILITARY_ATTACHE": "ATTACHÉ",
    "REVOKE_MILITARY_ATTACHE": "ATTACHÉ",
    "CANCEL_MILITARY_ACCESS": "ACCESS",
    "REVOKE_MILITARY_ACCESS": "ACCESS",
    "FORWARD_MESSAGE": "FORWARDED",

    "ANNEX_PUPPET": "PUPPET",
    "RELEASE_PUPPET": "PUPPET",
    RELEASE_FAILED_ACTION: "PUPPET",
    RELEASE_LOST_TERRITORY_ACTION: "PUPPET",
    "TAKE_PUPPETS": "PUPPET",
    "TAKE_DIVISION_COMMAND": "PUPPET",
    "RETURN_DIVISION_COMMAND": "PUPPET",
    "TAKE_PUPPET_TERRITORY": "PUPPET",

    "BREAK_ALLIANCE": "ALLIANCE",
}

SYSTEM_NOTICE_AUTHOR = "Game"
GAME_NOTICE_CONTACT = "GLOBAL_EVENTS"
SHARED_OUTCOME_ACTION = "SHARED_DIPLOMATIC_OUTCOME"
_LEGACY_AUTO_DECLINE_TEXT = "Your proposal was ignored and automatically declined."
_LEGACY_SHARED_OUTCOMES = {
    "Our requests crossed paths. We are now united!": "CROSS_FACTION_JOIN",
    "Mutual ceasefire agreements signed.": "CROSS_CEASEFIRE",
    "Our diplomats crossed paths. We stand together in all our wars!": "CROSS_CALL_TO_ARMS",
}

# ==========================================
# PENDING DIPLOMACY ACCESS
# ==========================================
# One set of accessors for the nation_data["pending_diplomacy"] dict, so
# callers never have to repeat the nested .get() chains or remember that an
# entry may be a bare action string from an older save rather than a dict.

def get_pending_map(nation_data, player_name, writable=False):
    """The player's whole outgoing-diplomacy dict. writable=True creates it."""
    if writable:
        return nation_data.setdefault(player_name, {}).setdefault("pending_diplomacy", {})
    return nation_data.get(player_name, {}).get("pending_diplomacy", {})

def get_pending(nation_data, player_name, target_name):
    """The pending entry aimed at target_name, always as a dict ({} if none)."""
    return get_pending_map(nation_data, player_name).get(target_name, {})

def get_pending_action(nation_data, player_name, target_name):
    pending = get_pending_map(nation_data, player_name)
    info = pending.get(target_name)
    return info.get("action") if info else None

def describe_trade(params, viewer_is_proposer=False, subject=None, viewer=None,
                   nation_data=None):
    """An agreement's terms in words, from one side's point of view.

    `subject` names that side instead of calling it "You", which is what a
    spectator watching two other countries needs -- "You receive" is a lie when
    the reader is not either party.

    Itemized deals describe themselves (see map_logic/diplomacy/deal.py) and are
    handed straight through. What follows is the old four-key trade dict, which
    saves written before the rework still carry: the keys are stored from the
    PROPOSER's point of view -- `give_*` is what they hand over, `take_*` what
    they ask for -- so the receiving side sees them inverted, and getting that
    backwards would mislead a player into accepting the opposite of what they
    thought.

    Returns [] when there is nothing to say, so a caller can skip the bubble.
    """

    if deal_mod.is_deal(params):
        return deal_mod.describe(params, viewer=viewer, nation_data=nation_data)

    if not isinstance(params, dict):
        return []

    incoming = {res: params.get(f"give_{res}", 0) or 0 for res in c.TRADE_RESOURCE_KEYS}
    outgoing = {res: params.get(f"take_{res}", 0) or 0 for res in c.TRADE_RESOURCE_KEYS}
    if viewer_is_proposer:
        incoming, outgoing = outgoing, incoming

    def amounts(side):
        return ", ".join(f"{int(qty)} {res.title()}"
                         for res, qty in side.items() if qty > 0)

    given, wanted = amounts(incoming), amounts(outgoing)
    who = (queries.get_country_display_name(subject, nation_data)
           if subject else "You")
    receives, gives = ("receives", "gives") if subject else ("receive", "give")
    lines = []
    lines.append(f"{who} {receives}: {given or 'nothing'}")
    lines.append(f"{who} {gives}: {wanted or 'nothing'}")

    puppet_state = params.get("puppet_state", "NONE")
    if puppet_state and puppet_state != "NONE":
        lines.append(f"Puppet terms: {puppet_state}")

    return lines


def set_pending(nation_data, player_name, target_name, action, **extra):
    """Overwrites the pending action aimed at target_name.

    Deliberately an overwrite, not a toggle: the player-facing screens replace
    a queued declaration/offer outright rather than cancelling it.
    """
    return lifecycle.put_request(nation_data, player_name, target_name, action, **extra)


def clear_pending(nation_data, player_name, target_name, only_actions=None):
    """Removes a queued action. `only_actions` limits it to matching actions.

    Returns True when something was actually removed.
    """
    pending = get_pending_map(nation_data, player_name)
    if target_name not in pending:
        return False
    if only_actions is not None:
        action = get_pending_action(nation_data, player_name, target_name)
        if action not in only_actions:
            return False
    return lifecycle.remove_request(pending, target_name)

# ==========================================
# DIPLOMATIC RESPONSE ACCESS
# ==========================================
# Answers to incoming proposals live in their own dict rather than in
# pending_diplomacy. The two are genuinely independent: a nation can have an
# offer travelling towards someone while also answering an offer travelling the
# other way, and neither may quietly overwrite the other.
#
#   nation_data[me]["diplo_responses"][sender] = {
#       "verdict": "ACCEPT" | "REJECT",
#       "action": "<the action being answered>",
#       "message": "<reply text>",
#       "parameters": {...},   # copied from their request (trades, peace terms)
#   }
#
# Responses carry no "turns": they resolve on the turn they are queued.

RESPONSE_ACCEPT = "ACCEPT"
RESPONSE_REJECT = "REJECT"

def get_response_map(nation_data, player_name, writable=False):
    """The player's whole queued-response dict. writable=True creates it."""
    if writable:
        return nation_data.setdefault(player_name, {}).setdefault("diplo_responses", {})
    return nation_data.get(player_name, {}).get("diplo_responses", {})

def get_response(nation_data, player_name, sender_name):
    """The response queued for sender_name, always as a dict ({} if none)."""
    info = get_response_map(nation_data, player_name).get(sender_name)
    return info if isinstance(info, dict) else {}

def get_response_status(nation_data, player_name, sender_name):
    """Unpacks a queued response. Returns (verdict, action), both "" if none."""
    info = get_response(nation_data, player_name, sender_name)
    return info.get("verdict", ""), info.get("action", "")

def set_response(nation_data, player_name, sender_name, verdict, action, **extra):
    """Queues an answer to sender_name's proposal. Overwrites any earlier answer."""
    pending = get_pending_map(nation_data, sender_name)
    request = pending.get(player_name)
    if request is not None:
        pending[player_name] = lifecycle.normalize_diplomatic_request(request, sender_name, player_name)
    return lifecycle.put_response(nation_data, player_name, sender_name, verdict, action, **extra)


def clear_response(nation_data, player_name, sender_name):
    """Removes a queued response. Returns True when something was removed."""
    responses = get_response_map(nation_data, player_name)
    return lifecycle.remove_response(responses, sender_name)


def save_text_drafts(nation_data, player_name, target_name, drafts):
    """Save unsent text without replacing a formal action or a message awaiting a reply."""
    data = nation_data[player_name]
    draft_lists = data.setdefault("draft_lists", {})
    existing = get_pending(nation_data, player_name, target_name)
    action = existing.get("action", "")
    unsent_text = action.startswith("MSG:") and existing.get("turns", 0) == 0
    if drafts:
        # Keep the stored list separate from the screen's editable list.
        draft_lists[target_name] = list(drafts)
        if not action or unsent_text:
            combined = "\n".join(drafts)
            # Retain request identity, timers, and fields such as cached_members.
            extra = dict(existing)
            extra.pop("action", None)
            extra["message"] = combined
            set_pending(nation_data, player_name, target_name, f"MSG:{combined}", **extra)
    else:
        draft_lists.pop(target_name, None)
        if unsent_text:
            clear_pending(nation_data, player_name, target_name)


def queue_text_message(nation_data, player_name, target_name, content):
    if player_name not in nation_data:
        return "Cannot send messages as this entity."
        
    p_data = nation_data[player_name]
    current_action = get_pending_action(nation_data, player_name, target_name)
    cur_list = list(p_data.get("draft_lists", {}).get(target_name, []))
    if not cur_list:
        # Text-only pending entries can exist without a separate draft list.
        draft = queries.get_message_draft(player_name, target_name, nation_data)
        if draft:
            cur_list = draft.split("\n")
    if content and content not in cur_list:
        cur_list.append(content)
    save_text_drafts(nation_data, player_name, target_name, cur_list)

    if current_action is not None and not current_action.startswith("MSG:"):
        return "Message draft saved alongside formal action."
        
    return "Message draft saved. Will send at end of turn."

def cancel_text_message(nation_data, player_name, target_name):
    """Safely clears a drafted text message if it hasn't been sent yet."""
    if player_name not in nation_data:
        return "No drafted message to clear."
        
    current_action = get_pending_action(nation_data, player_name, target_name)
    has_drafts = bool(nation_data[player_name].get("draft_lists", {}).get(target_name))
    if has_drafts or (current_action and current_action.startswith("MSG:")
                      and get_pending(nation_data, player_name, target_name).get("turns", 0) == 0):
        save_text_drafts(nation_data, player_name, target_name, [])
        return "Draft cleared."
    if current_action and current_action.startswith("MSG:"):
        return "Cannot undo! Message is already in transit."
    return "No drafted message to clear."


# ==========================================
# FORWARDED MESSAGE ACCESS
# ==========================================

FORWARD_ACTION = "FORWARD_MESSAGE"


def has_queued_forward(request):
    """Return whether a request holds an unsent forwarded message."""
    action = request.get("action", "")
    return action == FORWARD_ACTION or (action.startswith("MSG:") and "forwarded_message" in request)


def forward_intent(request):
    """Export an attached forward without replacing the request awaiting a reply."""
    return {"action": FORWARD_ACTION, "turns": 0, "timer": 0,
            "request_id": request["request_id"],
            "message": request["forwarded_message"]["content"],
            "forwarded_message": copy.deepcopy(request["forwarded_message"]),
            "forwarded_source": request["forwarded_source"]}


def cancel_queued_forward(nation_data, player_name, target_name):
    """Remove an unsent forward while retaining any message awaiting a reply."""
    request = get_pending(nation_data, player_name, target_name)
    if request.get("action") == FORWARD_ACTION and request.get("turns", 0) == 0:
        clear_pending(nation_data, player_name, target_name)
    elif request.get("action", "").startswith("MSG:"):
        request.pop("forwarded_message", None)
        request.pop("forwarded_source", None)


def is_forwarded(msg):
    """Whether a message carries the engine's forwarding provenance stamp."""
    return isinstance(msg, dict) and msg.get("forwarded") is True


def legacy_shared_outcome(msg):
    if msg.get("system_notice") is True and not msg.get("action"):
        return _LEGACY_SHARED_OUTCOMES.get(msg.get("content"))
    return None


def is_release_notice(msg):
    return msg.get("action") in RELEASE_NOTICE_ACTIONS


def is_system_notice(msg):
    """Recognize neutral outcomes independently of whose conversation stores them."""
    if is_forwarded(msg):
        return False
    if (is_release_notice(msg) or msg.get("action") in (peace_scope.CHOICE_ACTION, SHARED_OUTCOME_ACTION)
            or legacy_shared_outcome(msg)):
        return True
    # Older automatic declines used the original offer action for both copies.
    return _is_legacy_auto_decline(msg)


def _is_legacy_auto_decline(msg):
    content = msg.get("content")
    if (msg.get("type") != "DIPLOMACY" or msg.get("action") not in BILATERAL_ACTIONS
            or msg.get("llm") or not isinstance(content, str)):
        return False
    if content == _LEGACY_AUTO_DECLINE_TEXT:
        return True
    offer, separator, reason = content.rpartition(" was automatically declined because ")
    recipient = reason.removesuffix(" didn't reply.")
    return bool(separator and recipient and recipient != reason and offer.endswith(f"'s proposal to {recipient}"))


def system_notice_identity(msg, viewer):
    """Identify a shared notice across inboxes, including older paired copies."""
    if not is_system_notice(msg):
        return None
    legacy_outcome = legacy_shared_outcome(msg)
    if legacy_outcome:
        counterpart = msg.get("sender", "").removeprefix("To: ")
        return (legacy_outcome, msg.get("date"), frozenset((viewer, counterpart)))
    return msg.get("message_id")


def message_author_name(msg, nation_data):
    """Display the author of a received message, including diplomatic notices."""
    if is_system_notice(msg):
        return SYSTEM_NOTICE_AUTHOR
    return queries.get_country_display_name(msg.get("sender", "Unknown"), nation_data)


def automatic_decline_text(proposer, recipient, nation_data):
    return ai_prompts.AI_FALLBACK_RESPONSES["AUTOMATIC_DECLINE"].format(
        proposer=queries.get_country_display_name(proposer, nation_data),
        recipient=queries.get_country_display_name(recipient, nation_data))


def conversation_message_text(msg, viewer, nation_data):
    """Present older automatic replies from either side's point of view."""
    content = msg.get("content", "")
    if is_forwarded(msg):
        return content
    legacy_outcome = legacy_shared_outcome(msg)
    if legacy_outcome:
        return ai_prompts.AI_FALLBACK_RESPONSES[legacy_outcome]
    if msg.get("type") == "DIPLOMACY" and msg.get("action") in BILATERAL_ACTIONS and content == _LEGACY_AUTO_DECLINE_TEXT:
        sender = msg.get("sender", "")
        proposer, recipient = (sender[4:], viewer) if sender.startswith("To: ") else (viewer, sender)
        return automatic_decline_text(proposer, recipient, nation_data)
    return content


def forwarded_details(msg):
    """Returns the reader-facing provenance fields for a forwarded message.

    Old saves have no forwarding fields, so callers can use this helper without
    having to distinguish a missing field from a malformed forwarded record.
    """
    if not is_forwarded(msg):
        return None
    return {
        "original_sender": msg.get("original_sender") or "Unknown",
        "original_receiver": msg.get("original_receiver") or "Unknown",
        "original_date": msg.get("original_date") or "Unknown",
        "forwarded_by": msg.get("forwarded_by") or msg.get("sender") or "Unknown",
        "forwarded_at": msg.get("forwarded_at") or msg.get("date") or "Unknown",
        "forward_chain": msg.get("forward_chain", []),
    }


def forwarded_attribution(msg, nation_data):
    """Format the original message and forwarder with country display names."""
    details = forwarded_details(msg)
    if details is None:
        return ()
    sender = queries.get_country_display_name(details["original_sender"], nation_data, use_library=True)
    receiver = queries.get_country_display_name(details["original_receiver"], nation_data, use_library=True)
    forwarder = queries.get_country_display_name(details["forwarded_by"], nation_data, use_library=True)
    return (f"Originally sent by {sender} to {receiver} on {details['original_date']}",
            f"Forwarded by {forwarder} on {details['forwarded_at']}")


def queue_forwarded_message(nation_data, player_name, target_name, source_owner,
                            original_message):
    """Queues one authenticated forward for the end-of-turn message pass.

    The original record is copied into the pending entry. The sender cannot
    rewrite its provenance through the compose box, and the delivery pass later
    creates a fresh forwarding record with a new message/forward id.
    """
    if player_name not in nation_data:
        return "Cannot forward messages as this entity."
    if target_name not in nation_data or target_name == player_name:
        return "That country cannot receive this forwarded message."
    if not isinstance(original_message, dict) or not original_message.get("content", "") or is_system_notice(original_message):
        return "This message cannot be forwarded."

    pending = get_pending_map(nation_data, player_name, writable=True)
    existing = pending.get(target_name)
    if existing is not None:
        existing_turns = existing.get("turns", 0)
        is_text = existing.get("action", "").startswith("MSG:")
        if is_text and has_queued_forward(existing):
            return "A forwarded message is already queued for this country."
        if is_text and existing_turns > 0:
            existing["forwarded_message"] = copy.deepcopy(original_message)
            existing["forwarded_source"] = source_owner
            return "Forward queued. It will be sent at the end of the turn."
        if existing_turns > 0:
            return "A diplomatic action is already in transit to this country."
        if not is_text or existing.get("timer", 0) > 0:
            return "A diplomatic action is already pending with this country."
        # Text can travel beside the forward through the existing draft channel.
        # Copy a text-only pending entry there before replacing its action.
        draft = queries.get_message_draft(player_name, target_name, nation_data)
        drafts = nation_data[player_name].setdefault("draft_lists", {})
        if draft and not drafts.get(target_name):
            drafts[target_name] = draft.split("\n")

    set_pending(nation_data, player_name, target_name, FORWARD_ACTION,
                message=original_message.get("content", ""),
                forwarded_message=copy.deepcopy(original_message), forwarded_source=source_owner)
    return "Forward queued. It will be sent at the end of the turn."


def canonical_forward_fields(nation_data, player_name, request):
    """Resolve imported forward references against the sender's host-owned inbox."""
    submitted = request.get("forwarded_message")
    message_id = submitted.get("message_id") if isinstance(submitted, dict) else None
    if not isinstance(message_id, str) or not message_id:
        raise ValueError("A forwarded message must reference a received message.")
    for message in nation_data[player_name].get("inbox", []):
        if (message.get("message_id") == message_id
                and not message.get("sender", "").startswith("To: ") and not is_system_notice(message)):
            return {"forwarded_message": copy.deepcopy(message), "forwarded_source": player_name}
    raise ValueError("That message is not in the sender's inbox. Reload the current turn.")


def _deliver(nation_data, owner, entry):
    """File the message at the top of the nation's saved conversation history."""
    data = nation_data.get(owner)
    if not data:
        return

    inbox = data.setdefault("inbox", [])
    inbox.insert(0, entry)


def send_message(context, sender, receiver, content, msg_type="TEXT", extra=None,
                 llm=False, llm_diagnostic=""):
    """Delivers one message to the receiver and files a sent copy for the sender.

    `extra` is stamped onto both copies. It exists for the terms of a trade: the
    numbers live on the sender's pending_diplomacy entry, which is deleted the
    moment the offer resolves, so a player who accepted a trade had no way to
    see afterwards what they had agreed to. Recorded on the message itself it
    outlives the offer, and costs nothing to persist -- nation_data is
    serialized wholesale by build_save_dict. The action a message announced
    rides along the same way, for the same reason.

    `llm` records that a model wrote this line rather than the canned table
    picking one. The two used to be indistinguishable the moment they left
    ai_evaluation -- the fallback is substituted by dict.get's default and
    travels the identical path -- so there was no way to see which of the
    things a country said it had actually thought of.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    date_str = world_state.time_manager.get_date_string()

    # Delivery fields are owned by this function. In particular, an action or
    # forwarding stamp must not be able to replace the visible sender/date by
    # arriving through an arbitrary `extra` dict.
    protected = {"sender", "content", "type", "read", "spectator_read", "date",
                 "message_id", "system_notice"}
    stamp = {key: value for key, value in (extra or {}).items()
             if key not in protected}
    if llm:
        stamp["llm"] = True

    message_id = uuid.uuid4().hex

    # 1. Deliver the message to the receiver
    incoming = {
        "sender": sender, "content": content, "type": msg_type,
        "read": False, "spectator_read": False, "date": date_str,
        "message_id": message_id,
    }
    incoming.update(stamp)
    _deliver(nation_data, receiver, incoming)
    if llm_diagnostic and nation_data.get(receiver):
        diagnostics = nation_data[receiver].setdefault(LLM_REPLY_DIAGNOSTICS_FIELD, {})
        if not isinstance(diagnostics, dict):
            diagnostics = nation_data[receiver][LLM_REPLY_DIAGNOSTICS_FIELD] = {}
        diagnostics[message_id] = {"turn": world_state.time_manager.total_turns, "reason": llm_diagnostic}

    # 2. Save a "Sent" copy to the sender's inbox
    outgoing = {
        "sender": f"To: {receiver}", "content": content, "type": msg_type,
        "read": True, "spectator_read": True, "date": date_str,
        "message_id": message_id,
    }
    outgoing.update(stamp)
    _deliver(nation_data, sender, outgoing)
    return incoming


def llm_reply_diagnostic(country, message):
    diagnostics = country.get(LLM_REPLY_DIAGNOSTICS_FIELD) or {}
    record = diagnostics.get(message.get("message_id"), {}) if isinstance(diagnostics, dict) else {}
    reason = record.get("reason") if isinstance(record, dict) else None
    return reason if isinstance(reason, str) else ""


def _system_notice_entry(world, content, action, related_action):
    entry = {"content": content, "type": "DIPLOMACY", "action": action, "system_notice": True,
             "read": False, "spectator_read": False, "date": world.time_manager.get_date_string(),
             "message_id": uuid.uuid4().hex}
    if related_action is not None:
        entry["related_action"] = related_action
    return entry


def send_system_notice(context, first, second, content, action, *, related_action=None):
    """Put a shared outcome in both inboxes with the counterpart as the thread key."""
    world = world_for(context)
    entry = _system_notice_entry(world, content, action, related_action)
    _deliver(world.nation_data, first, dict(entry, sender=second))
    _deliver(world.nation_data, second, dict(entry, sender=first))


def send_release_notice(context, receiver, content, *, action):
    """Report a release outcome to the country that ordered it."""
    world = world_for(context)
    entry = _system_notice_entry(world, content, action, None)
    _deliver(world.nation_data, receiver, dict(entry, sender=GAME_NOTICE_CONTACT))


def forward_message(context, sender, receiver, original_message, source_owner=None):
    """Delivers a forwarded copy with immutable, visible provenance metadata.

    `sender` is the country doing the forwarding, while `original_sender` is
    retained from the first message in the chain. Action/terms/LLM metadata are
    carried over so a forwarded war declaration or treaty remains machine-
    readable to the next country.
    """
    world_state = world_for(context)
    if not isinstance(original_message, dict) or is_system_notice(original_message):
        return None
    content = original_message.get("content", "")
    if not content:
        return None

    source_message_id = original_message["message_id"]

    was_forwarded = is_forwarded(original_message)
    original_sender = (original_message.get("original_sender")
                       if was_forwarded else original_message.get("sender")) or "Unknown"
    original_date = (original_message.get("original_date")
                     if was_forwarded else original_message.get("date")) or "Unknown"
    original_receiver = (original_message.get("original_receiver")
                         if was_forwarded else (source_owner or sender)) or "Unknown"

    forward_chain = copy.deepcopy(original_message.get("forward_chain", [])) if was_forwarded else []
    if not isinstance(forward_chain, list):
        forward_chain = []
    date_str = world_state.time_manager.get_date_string()
    forward_chain.append({"country": sender, "date": date_str})

    extra = {
        "forwarded": True,
        "forward_id": uuid.uuid4().hex,
        "original_sender": original_sender,
        "original_receiver": original_receiver,
        "original_date": original_date,
        "forwarded_by": sender,
        "forwarded_at": date_str,
        "forwarded_from_message_id": source_message_id,
        "forward_chain": forward_chain,
    }
    for key in ("action", "parameters"):
        if key in original_message:
            extra[key] = copy.deepcopy(original_message[key])

    return send_message(context, sender, receiver, content,
                        original_message.get("type", "TEXT"), extra=extra,
                        llm=bool(original_message.get("llm")))

# ==========================================
# OUTGOING ANNOUNCEMENTS
# ==========================================

def announcement_for(action, custom_msg=""):
    """The line an outgoing action announces itself with.

    Fifteen branches of the outgoing-diplomacy pass wrote out
    `custom_msg if custom_msg else "<literal>"` by hand, and several of those
    literals were a stale copy of an AI_FALLBACK_RESPONSES entry saying the
    same thing in slightly different words.
    """
    if custom_msg:
        return custom_msg

    definition = ACTION_DEFINITIONS.get(action)
    default = definition.announcement if definition else None
    if default is None:
        # An action added to constants.py without an entry here still reaches
        # the other side's inbox rather than arriving blank.
        return f"We propose {action.replace('_', ' ').lower()}."
    if isinstance(default, tuple):
        return ai_prompts.AI_FALLBACK_RESPONSES.get(default[0], default[1])
    return default


def send_treaty_message(context, sender, receiver, action, custom_msg="", parameters=None,
                        llm=False, note=""):
    """Announces an outgoing diplomatic action to its recipient.

    A trade's `parameters` ride along on the message so its terms survive the
    offer being resolved and cleared -- see send_message. `action` rides along
    for the same reason: it lives on the sender's pending_diplomacy entry,
    which is deleted on resolution, so afterwards nothing recorded whether a
    message had been a trade offer or a declaration of war.

    `note` is whatever the sender wrote to go with the offer, as opposed to the
    itemized terms. It is quoted under them so the thread reads as one letter.
    """
    extra = {"action": action}
    request = get_pending(world_for(context).nation_data, sender, receiver)
    if request.get("request_id"):
        extra["request_id"] = request["request_id"]
    if parameters:
        extra["parameters"] = parameters

    body = announcement_for(action, custom_msg)
    if note:
        body = f"{body}\n\n\"{note}\""
    send_message(context, sender, receiver, body, "DIPLOMACY", extra=extra, llm=llm)


def message_category(msg):
    """The kind of act a message announced, for a reader scanning a list.

    Falls back to the message's own type, so a message from a save written
    before actions were recorded still reads DIPLOMACY or TEXT rather than
    going blank.
    """
    if not isinstance(msg, dict):
        return ""
    action = msg.get("action")
    if action == SHARED_OUTCOME_ACTION:
        action = msg.get("related_action", action)
    if action:
        return MESSAGE_CATEGORIES.get(action, "DIPLOMACY")
    return msg.get("type", "TEXT")

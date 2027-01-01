"""Letters: how AI countries talk to each other, and how each keeps its plans.

Every word one AI government says to another travels as an ordinary inbox
letter, the same mail a player reads and writes. A country sits at its desk,
reads the letters waiting for it, writes letters of its own, and rewrites a
private notebook of opinions and plans.

A letter changes the game in one way only: its reader's opinion of its author,
bounded by AI_OPINION_CHANGE_MAX. Agreements still need the ordinary
proposals, which the director chooses each turn with the notebook in front of
it and the countries it writes to on its menu.

AI countries follow the players' message timing (documentation/diplo_stuff.md).
The phase runs once per turn, before the proactive pass. A
country reads only mail delivered before this turn's processing: its unread
letters, and any player's plain message still awaiting its answer. The letters
it writes wait in session_state.queued_letters until the send phase
(send_queued_letters), so no country reads or reacts to them until next turn.
A sitting that answers a player's message replaces the response phase's reply
to it (answered_by_letter).
"""

from collections import namedtuple
from data.session_state import TURN_PHASES
from data.state_access import world_for, session_for
import json
import re

import data.constants as c
from data import queries
from map_logic.ai import (ai_director, ai_evaluation, ai_handler, ai_llm_runner, ai_opinion, ai_personality,
                          ai_prompts, ai_settings, ai_tuning, ai_world)
from map_logic.diplomacy import action_definitions, deal, diplomacy_messages, peace_scope


#: Stamped on both copies of a letter this phase sends. A player's plain message
#: has no stamp. It reaches the sitting through its sender's awaiting request
#: instead (awaiting_messages).
LETTER = "letter"
#: Stamped on the reader's copy once its reader has sat down with it.
LETTER_READ = "letter_read"
#: The country's private notebook, a plain string on its country record.
NOTEBOOK = "ai_notebook"
#: The turn a country last sat at its desk, for longest-waiting-first order.
LAST_SAT = "letters_last_turn"

_SENT_PREFIX = "To: "

#: A letter about an agreement. option is its candidate from the menu, and words
#: is what the model wrote, or None for a line of the formal proposal.
AgreementLetter = namedtuple("AgreementLetter", "option words")

# Plain letters can discuss existing alliances. Reserve common offer language
# for the checked agreement options, including when a provider ignores the schema.
_AGREEMENT_WORDING = re.compile(
    r"\b(?:cease[\s-]*fires?|armistices?|white peace|peace (?:treat(?:y|ies)|talks?|terms|offers?|proposals?)"
    r"|(?:make|seek|offer|propose|negotiate|discuss|sue for|agree to) peace"
    r"|(?:end|stop|halt|suspend|cease) (?:the |our |this )?(?:war|fighting|hostilities)"
    r"|(?:new|potential|proposed) (?:[a-z-]+ ){0,2}(?:alliances?|pacts?|factions?)"
    r"|mutual defen[cs]e (?:alliances?|pacts?|treat(?:y|ies)|agreements?)"
    r"|(?:join(?:ing)?|form(?:ing)?|found(?:ing)?|creat(?:e|ing)|establish(?:ing)?)"
    r" (?:[a-z-]+ ){0,3}(?:alliances?|factions?|blocs?))\b",
    re.IGNORECASE,
)


def notebook(nation_data, country):
    """What this country has written down for itself, or ""."""
    text = (nation_data.get(country) or {}).get(NOTEBOOK)
    return text if isinstance(text, str) else ""


def unread_letters(nation_data, country):
    """Letters from other AI governments this country has not read, oldest first."""
    inbox = (nation_data.get(country) or {}).get("inbox") or []
    return [msg for msg in reversed(inbox)
            if isinstance(msg, dict) and msg.get(LETTER) and not msg.get(LETTER_READ)
            and not str(msg.get("sender", "")).startswith(_SENT_PREFIX)]


def awaiting_messages(nation_data, country):
    """(sender, text) for each delivered plain message still awaiting this country's answer.

    A delivered MSG: request (turns == 1) is how the response phase finds a
    message to answer. The letter sitting reads the same requests, so the two
    agree about which messages are owed a reply.
    """
    found = []
    for sender, data in nation_data.items():
        if sender == country or not isinstance(data, dict):
            continue
        request = (data.get("pending_diplomacy") or {}).get(country)
        if (isinstance(request, dict) and request.get("turns", 0) == 1
                and str(request.get("action", "")).startswith("MSG:")):
            found.append((sender, request["action"][len("MSG:"):]))
    return found


def waiting_mail(nation_data, country):
    """Everything this country's sitting must read: unread letters, then awaited messages.

    An awaited message is shown as its inbox copy when one matches, so the
    sitting sees its date and the earlier-letters list does not repeat it.
    """
    mail = unread_letters(nation_data, country)
    inbox = (nation_data.get(country) or {}).get("inbox") or []
    for sender, text in awaiting_messages(nation_data, country):
        copy = next((msg for msg in inbox if isinstance(msg, dict)
                     and msg.get("sender") == sender and msg.get("content") == text), None)
        mail.append(copy or {"sender": sender, "content": text, "date": "", "message_id": None})
    return mail


def answered_by_letter(context, sender, recipient):
    """Whether recipient's letter sitting answered sender's message this turn.

    The response phase then sends no reply of its own, so the message is
    answered once, as a player would answer it.
    """
    return [sender, recipient] in session_for(context).letter_answers


def send_queued_letters(context):
    """Delivers this turn's AI letters. diplomacy_processor calls this in the send phase."""
    session_state = session_for(context)
    queued, session_state.queued_letters = session_state.queued_letters, []
    state = world_for(context)
    world = None
    delivered = set()
    for sender, receiver, body in queued:
        text = body
        model_wrote_text = True
        if isinstance(body, AgreementLetter):
            agreement = body.option
            model_wrote_text = body.words is not None
            if not action_definitions.availability(context, sender, receiver, agreement.action, phase="send").allowed:
                continue
            world = world or ai_world.for_screen(context)
            if agreement.action == peace_scope.PEACE_ACTION:
                terms = agreement.payload["parameters"]
                if not peace_scope.has_current_terms(terms, sender, receiver, state.nation_data):
                    continue
                if not ai_opinion.peace_verdict(world, sender, receiver, terms, state.scenario_settings).accepted:
                    continue
            elif ai_opinion.faction_alignment_refusal(world, sender, receiver):
                continue
            text = _agreement_text(body, sender, state.nation_data, world)
        diplomacy_messages.send_message(context, sender, receiver, text, "TEXT",
                                        extra={LETTER: True}, llm=model_wrote_text)
        delivered.add((receiver, sender))
    # An agreement dropped in the send phase leaves the original message owed a reply.
    session_state.letter_answers = [pair for pair in session_state.letter_answers if tuple(pair) in delivered]


def _agreement_text(letter, sender, nation_data, world):
    """The model's words, or a line of the formal proposal, above the checked terms."""
    # ai_diplomacy imports this module.
    from map_logic.ai import ai_diplomacy

    option = letter.option
    words = letter.words or ai_diplomacy.proposal_line(world, nation_data, sender, option.target, option.action)
    return "\n".join([words, *deal.describe(option.payload.get("parameters"), nation_data=nation_data)])


def _counterpart(msg):
    sender = str(msg.get("sender", ""))
    return sender[len(_SENT_PREFIX):] if sender.startswith(_SENT_PREFIX) else sender


def _is_correspondence(msg):
    """A letter or a plain message, as opposed to a proposal or a notice."""
    return isinstance(msg, dict) and msg.get("type") == "TEXT"


def correspondents(nation_data, country, alive, limit=None):
    """Countries this one has exchanged letters with, most recent first.

    Read from the inbox, which keeps a sent copy of everything, so a country
    counts whether it wrote or was written to. A player who writes to an AI
    counts too.
    """
    found = []
    for msg in (nation_data.get(country) or {}).get("inbox") or []:
        if not _is_correspondence(msg):
            continue
        other = _counterpart(msg)
        if other == country or other not in alive or other in found:
            continue
        found.append(other)
        if limit is not None and len(found) >= limit:
            break
    return found


def _thread(nation_data, country, other, skip_ids):
    """Earlier letters between the two, oldest first, as (speaker, message)."""
    shown = []
    for msg in reversed((nation_data.get(country) or {}).get("inbox") or []):
        if not _is_correspondence(msg) or msg.get("message_id") in skip_ids:
            continue
        sender = str(msg.get("sender", ""))
        if sender == other:
            speaker = other
        elif sender == _SENT_PREFIX + other:
            speaker = "You"
        else:
            continue
        shown.append((speaker, msg))
    return shown


def _earlier_letters(nation_data, country, mail, alive):
    """[(other, thread)] for the EARLIER LETTERS section: mail senders, then correspondents."""
    skip_ids = {msg.get("message_id") for msg in mail}
    others = []
    for name in [msg.get("sender") for msg in mail] + correspondents(nation_data, country, alive):
        if name not in others:
            others.append(name)
    return [(other, thread) for other in others
            if (thread := _thread(nation_data, country, other, skip_ids))]


#: Around each letter in a prompt.
QUOTE_MARK = '"'

_LETTER_INTRO = (
    "This is your desk as the head of your government: your private notebook and your "
    "diplomatic mail. Letters are the only way you speak to other governments. "
)
_DEFAULT_LETTER_STYLE = (
    "Write them the way statesmen write private letters to each other: specific, in your own voice, "
    "about real events and real interests. "
)
_LETTER_TASK = (
    "You can give your honest or calculated opinion "
    "of other countries, share or ask for information, sound out a trade, "
    "coordinate a war, warn, flatter, threaten, or turn someone down. A member "
    "of your own faction is already your ally.\n"
    "The only agreements governments can make are the ones your government can formally "
    "propose: factions, trades, military access, calls to arms, joining wars, "
    "and peace treaties. There are no other treaties. A faction is a mutual defense "
    "alliance: its members are already bound to defend each other.\n"
    "You can discuss how to work with your existing allies in your own words.\n"
    "A letter commits nobody to anything. Your government makes formal proposals separately "
    "each turn, guided by your notebook, so plan in your notebook what you want to happen.\n"
    "Write only to countries listed under WHO READS LETTERS. Answer the letters waiting for you when they deserve "
    "an answer.\n"
    f"For each letter waiting for you, give an integer from -{c.AI_OPINION_CHANGE_MAX} to "
    f"{c.AI_OPINION_CHANGE_MAX}: how much it improved or worsened your opinion of its author.\n"
    "Then rewrite your notebook in full: what you "
    "think of the countries that matter to you, in words and never as the opinion scores from "
    "your briefing, what you want, what you have promised and been "
    "promised, and what you are waiting to hear. Nobody else ever reads it.\n"
)
_LETTER_VOICE = ai_prompts.VOICE_RULE
_LETTER_REPLY = (
    ai_prompts.CONDUCT_RULE +
    "For talks about forming or joining a faction, or a peace treaty, "
    "put the ID of an option from AGREEMENTS YOU CAN DISCUSS in the agreements list, and "
    "write that letter in messages under the same ID. It goes to the country its option names, "
    "and is about that agreement and nothing else. The game adds the option's terms below your "
    "words, so never promise different ones. Do not suggest those agreements in any other letter.\n"
    "Reply ONLY with a valid JSON object of this shape:\n"
    '{"letters": [{"to": "Country", "text": "the letter"}], "agreements": ["0"], '
    '"messages": {"0": "the letter about that agreement"}, "opinions": {"Country": 0}, "notebook": "your notebook"}'
)
SYSTEM_PROMPT = _LETTER_INTRO + _DEFAULT_LETTER_STYLE + _LETTER_TASK + _LETTER_VOICE + _LETTER_REPLY


def build_prompt(world_state, country, unread, readers, alive, current_date, world=None, *, agreements=()):
    """(system, user) for one country's sitting.

    The world context comes first and is the same for every country this turn,
    and the system half names nobody, so the shared prefix survives. `world` is the turn's
    AIWorld, for the country's neighbors.
    """
    nation_data = world_state.nation_data
    lines = [ai_evaluation.get_world_context(nation_data, alive, country,
                                             current_date=current_date, world=world)]
    lines.append(f"Your temperament: "
                 f"{ai_personality.describe(nation_data, country, world_state.scenario_settings)}.")

    lines.append("\n--- YOUR PRIVATE NOTEBOOK ---")
    lines.append(notebook(nation_data, country) or "(empty: you have written nothing yet)")

    def label(other):
        return ai_evaluation.labelled(nation_data, country, other)

    lines.append("\n--- LETTERS WAITING FOR YOU ---")
    if unread:
        for msg in unread:
            lines.append(f"From {label(msg.get('sender'))}, {msg.get('date', '')}: "
                         f"{ai_prompts.quoted_text(msg.get('content', ''), QUOTE_MARK)}")
    else:
        lines.append("None.")

    earlier = []
    for other, thread in _earlier_letters(nation_data, country, unread, alive):
        earlier.append(f"With {label(other)}:")
        earlier.extend(f"  {speaker} ({msg.get('date', '')}): {ai_prompts.quoted_text(msg.get('content', ''), QUOTE_MARK)}"
                       for speaker, msg in thread)
    if earlier:
        lines.append("\n--- EARLIER LETTERS ---")
        lines.extend(earlier)

    lines.append("\n--- WHO READS LETTERS ---")
    lines.append(", ".join(label(r) for r in readers if r != country) or "Nobody.")
    lines.append("\n--- AGREEMENTS YOU CAN DISCUSS ---")
    for option in agreements:
        terms = " ".join(deal.describe(option.payload.get("parameters"), nation_data=nation_data))
        lines.append(f"[{option.cid}] {ai_tuning.AI_ACTION_PHRASES[option.action]} {label(option.target)}"
                     + (f" -- terms: {terms}" if terms else ""))
    if not agreements:
        lines.append("None. Use an empty agreements list.")
    # Not "Sit down and write.", which read as an order to write something.
    lines.append("\nWrite only the letters worth sending; an empty list of letters is fine.")
    system = SYSTEM_PROMPT
    if ai_personality.llm_behavior(nation_data, country):
        system = _LETTER_INTRO + _LETTER_TASK + ai_prompts.voice_rule(True) + _LETTER_REPLY
    return ai_prompts.quoted_text_rule() + system, "\n".join(lines)


def reply_schema(recipients, authors, agreements=()):
    """The JSON schema of SYSTEM_PROMPT's reply.

    Ollama enforces it while it generates (see ai_handler.call_ollama). A letter
    can go only to a listed recipient. The opinions name exactly the authors of
    the letters that were read, each within AI_OPINION_CHANGE_MAX. With no
    recipients, the letter list must be empty.
    """
    letter = {"type": "object", "additionalProperties": False, "required": ["to", "text"],
              "properties": {"to": {"type": "string", "enum": list(recipients)},
                             "text": {"type": "string"}}}
    letters = ({"type": "array", "items": letter}
               if recipients else {"type": "array", "maxItems": 0})
    picks = ({"type": "array", "items": {"type": "string", "enum": [option.cid for option in agreements]}}
             if agreements else {"type": "array", "maxItems": 0})
    messages = {"type": "object", "additionalProperties": False,
                "properties": {option.cid: {"type": "string"} for option in agreements}}
    opinion = {"type": "integer", "minimum": -c.AI_OPINION_CHANGE_MAX,
               "maximum": c.AI_OPINION_CHANGE_MAX}
    opinions = {"type": "object", "additionalProperties": False, "required": list(authors),
                "properties": {author: opinion for author in authors}}
    return {"type": "object", "additionalProperties": False,
            "required": ["letters", "agreements", "messages", "opinions", "notebook"],
            "properties": {"letters": letters, "agreements": picks, "messages": messages,
                           "opinions": opinions, "notebook": {"type": "string"}}}


def _resolve(name, candidates, nation_data):
    """The country ID a model meant, from an ID or a display name, or None."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    # The prompt labels readers, as in "German Reich (at war with you)", and a
    # model can copy the label into "to". A name with its own parentheses is
    # tried whole first.
    for attempt in dict.fromkeys((name, name.split(" (")[0].strip())):
        if attempt in candidates:
            return attempt
        wanted = attempt.lower()
        for candidate in candidates:
            display = queries.get_country_display_name(candidate, nation_data)
            if candidate.lower() == wanted or str(display).lower() == wanted:
                return candidate
    return None


def parse_reply(reply, country, readers, authors, nation_data, *, agreements=()):
    """(letters, opinions, notebook) from one sitting's reply.

    letters contains (recipient, text or AgreementLetter) pairs. opinions maps authors of letters this
    country read to the model's number, unclamped (queries.add_opinion_change
    bounds it). notebook is None when the reply did not give one.

    A free-form letter needs a valid recipient and nonblank text. An agreement
    comes from the menu and supplies its own recipient. Opinions apply only to
    the authors of messages the model read.
    """
    if isinstance(reply, str):
        try:
            reply = json.loads(reply)
        except (TypeError, ValueError):
            reply = None
    if not isinstance(reply, dict):
        return [], {}, None

    recipients = [r for r in readers if r != country]
    letters = []
    raw_letters = reply.get("letters")
    for raw in raw_letters if isinstance(raw_letters, list) else ():
        if not isinstance(raw, dict):
            continue
        to = _resolve(raw.get("to"), recipients, nation_data)
        text = raw.get("text")
        if not to or not ai_prompts.usable_message_text(text) or _AGREEMENT_WORDING.search(text):
            continue
        letters.append((to, text))

    by_id = {option.cid: option for option in agreements}
    messages = ai_director.messages_from(reply)
    picks = reply.get("agreements")
    for pick in picks if isinstance(picks, list) else ():
        if not isinstance(pick, (str, int)):
            continue
        option = by_id.pop(str(pick).strip(), None)
        if option is not None:
            letters.append((option.target, AgreementLetter(option, messages.get(option.cid))))

    opinions = {}
    raw_opinions = reply.get("opinions")
    for raw_name, amount in (raw_opinions.items() if isinstance(raw_opinions, dict) else ()):
        author = _resolve(raw_name, list(authors), nation_data)
        if author:
            opinions[author] = amount

    written = reply.get("notebook")
    written = written if isinstance(written, str) else None
    return letters, opinions, written


def first_sitting(nation_data, writers):
    """Give every writer a sitting, with waiting correspondence first."""

    def waited(country):
        stamp = (nation_data.get(country) or {}).get(LAST_SAT)
        return (0 if stamp is None else 1, stamp or 0, country)

    waiting = [n for n in writers if waiting_mail(nation_data, n)]
    others = [n for n in writers if n not in waiting]
    return sorted(waiting, key=waited) + sorted(others, key=waited)


def apply_reply(context, job, reply, readers, turn):
    """Queues one sitting's letters and records what its writer read and wrote.

    The letters go out in the send phase (send_queued_letters). Only an
    actual letter replaces the normal response to a waiting message.
    """
    nation_data = world_for(context).nation_data
    session_state = session_for(context)
    country = job["nation"]
    record = nation_data.setdefault(country, {})
    # Stamped whether or not the reply was usable, like the director's
    # llm_last_turn: a provider that keeps failing must not keep one country
    # at the front of the queue.
    record[LAST_SAT] = turn
    if not isinstance(reply, dict) or reply.get("error"):
        return

    letters, opinions, written = parse_reply(reply, country, readers,
                                             job["authors"], nation_data,
                                             agreements=job["agreements"])

    # Only the mail that was in front of it.
    for msg in record.get("inbox") or []:
        if msg.get("message_id") in job["letter_ids"]:
            msg[LETTER_READ] = True
    recipients = {recipient for recipient, _ in letters}
    for sender in job["answers"]:
        if sender in recipients:
            session_state.letter_answers.append([sender, country])

    for author, amount in opinions.items():
        queries.add_opinion_change(country, author, amount, nation_data)
    if written is not None:
        record[NOTEBOOK] = written
    for to, text in letters:
        session_state.queued_letters.append((country, to, text))


async def process_letters(context):
    """Runs the turn's one letter sitting. Every model-driven AI country can write.

    The loading bar counts the countries that sit, which are known before the
    work starts.
    """
    # The formal proposal builder also reads correspondence and notebooks.
    from map_logic.ai import ai_diplomacy

    world_state = world_for(context)
    session_state = session_for(context)
    session_state.progress["letters"].total = 0
    session_state.progress["letters"].completed = 0
    # Answers left by a turn that failed before its send phase must not
    # suppress this turn's replies.
    session_state.letter_answers = []
    mode = ai_settings.get_ai_mode()
    if mode == "OFF":
        return

    world = ai_world.for_screen(context)
    nation_data = world_state.nation_data
    alive = set(queries.get_living_countries(world_state.map_data))
    writers = sorted(n for n in queries.get_active_ai_countries(context)
                     if n in alive and ai_evaluation.llm_enabled_for(n, world) is True)
    if not writers:
        return

    humans = [p for p in session_state.active_players if p in alive and p not in writers]
    readers = sorted(set(writers) | set(humans))
    turn = queries.get_total_turns(world_state.time_manager)
    current_date = world_state.time_manager.get_date_string()
    my_turn_id = ai_handler.CURRENT_TURN_ID

    # Built here, on the turn's own thread, before any request goes out.
    jobs = []
    for country in first_sitting(nation_data, writers):
        mail = waiting_mail(nation_data, country)
        recipients = [r for r in readers if r != country]
        agreements = ai_diplomacy.letter_agreements(context, country, recipients, world)
        system, user = build_prompt(world_state, country, mail, readers, alive, current_date,
                                    world=world, agreements=agreements)
        authors = {msg.get("sender") for msg in mail}
        jobs.append({"nation": country, "system": system, "user": user,
                     "letter_ids": {msg.get("message_id") for msg in mail} - {None},
                     "answers": [sender for sender, _ in awaiting_messages(nation_data, country)],
                     "authors": authors,
                     "agreements": agreements,
                     "schema": reply_schema(recipients, sorted(authors), agreements)})
    if not jobs:
        return

    session_state.progress["letters"].total = len(jobs)
    ai_llm_runner.show_progress(session_state, "letters")

    def call(job):
        return ai_handler._run_provider(mode, job["system"], job["user"],
                                        my_turn_id, None, raw=True, schema=job["schema"])

    def record(job, reply):
        apply_reply(context, job, reply, readers, turn)

    def record_fallback(job):
        # Unread letters wait for the next sitting. An awaited message is
        # left to the response phase, which still answers it this turn.
        pass

    outcome = await ai_llm_runner.run_llm_batch(
        jobs, call, record, record_fallback,
        on_progress=ai_llm_runner.make_progress_counter(context, "letters"),
        should_abort=lambda: session_state.force_skip_llm,
        max_workers=queries.get_ai_threads(),
        phase=TURN_PHASES["letters"],
        describe=lambda job: queries.get_country_display_name(job["nation"], nation_data))
    ai_llm_runner.report_unserved(context, outcome, TURN_PHASES["letters"],
                                  fallback="read their letters next turn")

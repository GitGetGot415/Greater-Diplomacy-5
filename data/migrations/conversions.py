"""Every conversion rule for older GD5 saves and moves. Every rule runs on every load.

Each rule finds an older shape in the data and converts it to the current format.
A rule does nothing to current data. Do not make a rule depend on a version number.
See documentation/migration/MIGRATIONS.md.

Rules that compare saved data with the active libraries run later in the load,
when the scenario has selected its libraries. research.py and queries.refresh_unit_stats own them.
"""

import base64
import math
import re
import uuid
from functools import partial

import data.constants as c
from data.migrations.repairs import clamp_unit_level
from data.migrations.units import LEGACY_UNIT_NAMES, equipment_stage_aliases
from data.migrations.validation import container, expect, number, numeric_fields, records, repaired, research_country, text_fields
from map_logic import politics, scenario_rules


LEGACY_RESEARCH_DEFAULT_DAYS = 30


LEGACY_RESEARCH_POINTS_PER_DAY = 10


#: Notices of matching requests before shared outcomes had their own action, by their text.
LEGACY_SHARED_OUTCOMES = {
    "Our requests crossed paths. We are now united!": "CROSS_FACTION_JOIN",
    "Mutual ceasefire agreements signed.": "CROSS_WHITE_PEACE",
    "Our diplomats crossed paths. We stand together in all our wars!": "CROSS_CALL_TO_ARMS",
}


#: The action of a peace offer without terms, before every peace offer was a PEACE_TREATY.
LEGACY_WHITE_PEACE_ACTION = "CEASEFIRE"


LEGACY_AUTO_DECLINE = "Your proposal was ignored and automatically declined."


LEGACY_NAMED_AUTO_DECLINE = re.compile(r".+'s proposal to (.+) was automatically declined because \1 didn't reply\.", re.DOTALL)


#: Released scenario settings of each Unit / Building Stats category, by its Use Defaults setting.
#: Releases had no Use Defaults settings, so these values always applied.
RELEASED_CATEGORY_SETTINGS = {
    "use_default_units": ("unit_turn_overrides", "unit_disabled"),
    "use_default_buildings": ("building_turn_overrides", "building_disabled"),
    "use_default_range": ("unit_range_overrides",),
    "use_default_other": ("administrative_turn_overrides", "administrative_disabled", "conversion_turn_overrides"),
}


#: A province in the text of an older unit event report: "Infantry (tile 12)", or "Movement: from tile 12".
LEGACY_EVENT_PROVINCE = re.compile(r"(?<=\()tile (?=(?:\d+|\?\?\?)\))|(?<=: from )tile (?=\d+$)")


#: Flag and portrait fields, with the fixed size of their older raw-pixel text.
IMAGE_FIELDS = {"flag_data": c.FLAG_SIZE, "portrait_data": c.PORTRAIT_SIZE}


def convert_image_text(value, size):
    """Return older raw-pixel flag or portrait text as Base64 PNG text.

    Releases through v48 stored RGBA or RGB pixels at the fixed image size.
    PNG text starts with the PNG signature, so this rule does nothing to current text.
    Other text stays unchanged; the image reader shows unreadable text as a blank image, as before.
    """
    # Local import: avoids a circular import with data.queries.
    from data import queries
    if not isinstance(value, str) or value in ("", "DEFAULT"):
        return value
    try:
        pixels = base64.b64decode(value, validate=True)
    except ValueError:
        return value
    if pixels.startswith(queries.PNG_SIGNATURE):
        return value
    width, height = size
    if len(pixels) == width * height * 3:
        pixels = b"".join(pixels[start:start + 3] + b"\xff" for start in range(0, len(pixels), 3))
    if len(pixels) != width * height * 4:
        return value
    return queries.encode_rgba_to_b64(pixels, size)


def convert_appearance_images(record):
    """Convert the flag and portrait text of a country record, appearance, or leader entry."""
    for field, size in IMAGE_FIELDS.items():
        if field in record:
            record[field] = convert_image_text(record[field], size)


def convert_historical_leader_images(timeline):
    """Convert flag and portrait text in the Historical Leaders library."""
    if not isinstance(timeline, dict):
        return
    for entries in timeline.values():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict):
                convert_appearance_images(entry)


def remove_legacy_game_setup_preferences(settings):
    """Discard installation preferences for rules chosen per game."""
    if isinstance(settings, dict):
        settings.pop("use_scripted_events", None)
        settings.pop("use_focus_trees", None)


def convert_scenario_settings(settings):
    """Keep the player's values in older scenario settings, which have no Use Defaults settings.

    A missing Use Defaults setting means the map's defaults, so a category with older values turns it off.
    Current settings always hold every Use Defaults setting. This rule does nothing to them.
    """
    if not isinstance(settings, dict):
        return
    for flag, keys in RELEASED_CATEGORY_SETTINGS.items():
        if flag not in settings and any(settings.get(key) for key in keys):
            settings[flag] = False


def convert_scenario_interesting_countries(saved, legacy_export_settings=None):
    """Move the old export list into scenario metadata. Keep an explicit new list."""
    settings = saved.get("standalone_export_settings")
    entries = settings.pop("interesting_countries", None) if isinstance(settings, dict) else None
    if isinstance(legacy_export_settings, dict):
        entries = legacy_export_settings.get("interesting_countries", entries)
    if entries is not None:
        metadata = saved.setdefault("scenario_metadata", {})
        if isinstance(metadata, dict):
            metadata.setdefault("interesting_countries", entries)


def convert_save(save_meta, map_data):
    """Convert meta.json and map_data.json in place.

    History snapshots stay in their saved format. Only a selected history turn becomes
    live state, and convert_history_turn converts it then.
    """
    expect(save_meta, dict, "meta")
    expect(map_data, dict, "map_data")
    convert_scenario_interesting_countries(save_meta)
    convert_scenario_settings(save_meta.get("scenario_settings"))
    rename = _unit_renamer()
    nation_data = container(save_meta, "nation_data", dict, "meta", repair=True)
    _countries(nation_data, rename)
    _focus_tree(save_meta.get("default_focus_tree"), rename)
    for key, province in list(map_data.items()):
        if not isinstance(province, dict):
            del map_data[key]
            repaired(f"map_data.{key}")
            continue
        _province(province, province.get("terrain"), rename, f"map_data.{key}")
    _province_overlays(save_meta, map_data, rename, "meta")
    _convert_diplomatic_terms(nation_data)
    _convert_legacy_notices(nation_data)
    _recover_integrated_release_sources(nation_data, map_data, save_meta.get("provinces", {}))
    _convert_unit_event_report(save_meta.get("unit_event_log"))
    # Completed real-time saves made before offline_view open as spectator replays.
    realtime_match = save_meta.get("realtime_match")
    if isinstance(realtime_match, dict) and realtime_match.get("format") == "gd5-realtime-v1":
        realtime_match.setdefault("offline_view", "spectator")


def _convert_unit_event_report(report):
    """Say "province" in the details of an older report. unit_events.hidden_raiders reads this text."""
    for row in (report.get("events") if isinstance(report, dict) and isinstance(report.get("events"), list) else ()):
        if not isinstance(row, dict):
            continue
        parts = row.get("detail_parts")
        entries = [(row, "details"), *((part, "text") for part in (parts if isinstance(parts, list) else ()) if isinstance(part, dict))]
        for entry, key in entries:
            if isinstance(entry.get(key), str):
                entry[key] = LEGACY_EVENT_PROVINCE.sub("province ", entry[key])


def convert_history_turn(snapshot, map_data):
    """Convert one history snapshot in place before it becomes live state.

    map_data gives each province's terrain by JSON key.
    """
    if not isinstance(snapshot, dict):
        return  # Missing or unreadable historical turns do not prevent loading the world.
    expect(map_data, dict, "map_data")
    rename = _unit_renamer()
    nation_data = container(snapshot, "nation_data", dict, "history", repair=True)
    _countries(nation_data, rename, "history.nation_data")
    _focus_tree(snapshot.get("default_focus_tree"), rename)
    _province_overlays(snapshot, map_data, rename, "history")
    _convert_diplomatic_terms(nation_data)
    _convert_legacy_notices(nation_data)
    _recover_integrated_release_sources(nation_data, map_data, snapshot.get("provinces", {}))


def _trade_terms(terms, proposer, target, *, player_input=False):
    """Give the older {give_materials, take_fuel, puppet_state} trade fields as a deal.

    The keys are from the proposer's point of view. Other terms stay unchanged.
    A save loses a payment that is not a finite number. Player input with one is refused.
    """
    # The diplomacy package also uses migrations through the save and query modules.
    from map_logic.diplomacy import deal

    amounts = {f"{way}_{resource}": (way, resource) for way in ("give", "take") for resource in c.TRADE_RESOURCE_KEYS}
    if not isinstance(terms, dict) or deal.is_deal(terms) or not any(key in terms for key in (*amounts, "puppet_state")):
        return terms
    clauses = []
    for key, (way, resource) in amounts.items():
        amount = terms.get(key)
        if player_input and type(amount) is float:
            number(amount, f"trade.{key}")
        if type(amount) in (int, float) and 1 <= amount < math.inf:
            giver, receiver = (proposer, target) if way == "give" else (target, proposer)
            clauses.append(deal.resources_clause(giver, receiver, resource, amount))
    puppet_state = terms.get("puppet_state") or "NONE"
    if puppet_state == "RECEIVER":
        clauses.append(deal.puppet_clause(target, proposer))
    elif puppet_state != "NONE":
        clauses.append(deal.puppet_clause(proposer, target))
    return deal.new(deal.KIND_TRADE, [proposer], [target], clauses)


def _peace_terms(request, proposer, target, nation_data):
    """Give the deal for an older peace sentence, or None. An offer without a deal is already a white peace."""
    # The diplomacy package also uses migrations through the save and query modules.
    from map_logic.diplomacy import deal, peace_scope

    # Only releases before request IDs kept the terms in the message. A newer message is the leader's own words.
    terms = request.get("parameters") or ("" if "request_id" in request else request.get("message"))
    if deal.is_deal(terms):
        return None
    if isinstance(terms, dict):
        terms = terms.get("peace_type") or terms.get("terms")
    if not isinstance(terms, str) or not terms.startswith(("Demand Claims", "Surrender")):
        return None
    winner, loser = (proposer, target) if terms.startswith("Demand Claims") else (target, proposer)
    match = re.search(r"\(Territories (?:demanded|surrendered): ([\d, ]+)", terms)
    tiles = [int(tile) for tile in re.findall(r"\d+", match.group(1))] if match else []
    ours, theirs = peace_scope.deal_sides(proposer, target, nation_data)
    return deal.new(deal.KIND_PEACE, ours, theirs, [deal.tiles_clause(loser, winner, tiles, plus_originals=True)])


def _convert_diplomatic_terms(nation_data):
    """Give every offer, answer, and message a deal in place of the terms that came before deals."""
    for country, data in nation_data.items():
        if not isinstance(data, dict):
            continue
        _convert_draft_terms(country, data.get("pending_diplomacy", {}), data.get("diplo_responses", {}))
        for target, request in data.get("pending_diplomacy", {}).items():
            if isinstance(request, dict) and request.get("action") == "PEACE_TREATY":
                agreement = _peace_terms(request, country, target, nation_data)
                if agreement is not None:
                    request["parameters"] = agreement
        _merge_white_peace(country, data, nation_data)
        for message in data.get("inbox", ()):
            if "parameters" not in message:
                continue
            sender = message.get("sender")
            sender = sender if isinstance(sender, str) else ""
            proposer, target = (country, sender[4:]) if sender.startswith("To: ") else (sender, country)
            if message.get("forwarded") is True:
                proposer, target = message.get("original_sender", proposer), message.get("original_receiver", target)
            message["parameters"] = _trade_terms(message["parameters"], proposer, target)


def _merge_white_peace(country, data, nation_data):
    """Make the separate white peace action of older releases a peace treaty everywhere a country stores an action."""
    # The diplomacy package also uses migrations through the save and query modules.
    from map_logic.diplomacy import peace_scope

    _merge_white_peace_drafts(data.get("pending_diplomacy", {}), data.get("diplo_responses", {}),
                              lambda target: peace_scope.offered_peace(country, target, None, nation_data))
    choices = [offer for choice in data.get("peace_choices", {}).values() if isinstance(choice, dict)
               for offer in choice.get("offers", {}).values()]
    for record in (*data.get("inbox", ()), *data.get("ai_requests", ()), *data.get("pending_reactions", ()), *choices):
        for field in ("action", "related_action") if isinstance(record, dict) else ():
            if record.get(field) == LEGACY_WHITE_PEACE_ACTION:
                record[field] = "PEACE_TREATY"
    for cooldowns in data.get("diplo_cooldowns", {}).values():
        if isinstance(cooldowns, dict) and LEGACY_WHITE_PEACE_ACTION in cooldowns:
            cooldowns["PEACE_TREATY"] = max(cooldowns.pop(LEGACY_WHITE_PEACE_ACTION), cooldowns.get("PEACE_TREATY", 0))


def _merge_white_peace_drafts(pending, responses, terms):
    """Older white peace offers ignored their stored terms. terms gives the current ones for a target, or None."""
    for target, request in pending.items():
        if isinstance(request, dict) and request.get("action") == LEGACY_WHITE_PEACE_ACTION:
            request.update(action="PEACE_TREATY", parameters=terms(target))
            if request["parameters"] is None:
                del request["parameters"]
    for response in responses.values():
        if isinstance(response, dict) and response.get("action") == LEGACY_WHITE_PEACE_ACTION:
            response["action"] = "PEACE_TREATY"


def _convert_draft_terms(country, pending, responses, *, player_input=False):
    """Convert the trade terms on one country's offers and answers. An answer copies the other side's offer."""
    for target, request in pending.items():
        if isinstance(request, dict) and "parameters" in request:
            request["parameters"] = _trade_terms(request["parameters"], country, target, player_input=player_input)
    for proposer, response in responses.items():
        if isinstance(response, dict) and "parameters" in response:
            response["parameters"] = _trade_terms(response["parameters"], proposer, country, player_input=player_input)


def _convert_legacy_notices(nation_data):
    """Give old outcome and release notices their current action, sender, and text. Keep their read state."""
    # The diplomacy package also uses migrations through the save and query modules.
    from map_logic.diplomacy import diplomacy_messages as messages

    for country, data in nation_data.items():
        if not isinstance(data, dict) or not isinstance(data.get("inbox"), list):
            continue
        for message in data["inbox"]:
            if not isinstance(message, dict):
                continue
            if (message.get("action") == "PRIVATE_GAME_NOTICE" and message.get("sender") == messages.GAME_NOTICE_CONTACT
                    and message.get("related_action") == "RELEASE_PUPPET"):
                message["action"] = messages.RELEASE_FAILED_ACTION
                message.pop("related_action")
            _convert_outcome_notice(message, country, nation_data)
            if messages.is_game_notice(message) and not messages.is_forwarded(message):
                message["sender"] = messages.GAME_NOTICE_CONTACT
                message["system_notice"] = True
        # Older shared notices put a sent and a received copy in each inbox.
        shared = set()
        for message in list(data["inbox"]):
            if isinstance(message, dict) and message.get("action") == messages.SHARED_OUTCOME_ACTION:
                if message["message_id"] in shared:
                    data["inbox"].remove(message)
                shared.add(message["message_id"])


def _convert_outcome_notice(message, country, nation_data):
    """Give one older shared outcome or automatic decline the shared outcome action."""
    # The diplomacy package also uses migrations through the save and query modules.
    from map_logic.ai import ai_prompts
    from map_logic.diplomacy import diplomacy_messages as messages
    from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS

    content, sender, action = message.get("content"), message.get("sender"), message.get("action")
    if messages.is_forwarded(message) or not isinstance(content, str) or not isinstance(sender, str):
        return
    counterpart = sender.removeprefix("To: ")
    outcome = LEGACY_SHARED_OUTCOMES.get(content) if message.get("system_notice") is True and not action else None
    if outcome:
        identity = ":".join(("gd5:outcome", outcome, str(message.get("date")), *sorted((country, counterpart))))
        message.update(message_id=uuid.uuid5(uuid.NAMESPACE_URL, identity).hex,
                       content=ai_prompts.AI_FALLBACK_RESPONSES[outcome])
    elif message.get("type") == "DIPLOMACY" and action in BILATERAL_ACTIONS and not message.get("llm"):
        if content == LEGACY_AUTO_DECLINE:
            proposer, recipient = (counterpart, country) if sender.startswith("To: ") else (country, counterpart)
            message["content"] = messages.automatic_decline_text(proposer, recipient, nation_data)
        elif not LEGACY_NAMED_AUTO_DECLINE.fullmatch(content):
            return
        message["related_action"] = action
    else:
        return
    message.update(action=messages.SHARED_OUTCOME_ACTION, sender=counterpart, system_notice=True)


def _recover_integrated_release_sources(nation_data, map_data, overlays):
    """Identify old Integrated copies when their original name and cores agree."""
    legacy = {country: data for country, data in nation_data.items() if isinstance(data, dict)
              and data.get("is_created_integrated_puppet") and "release_source" not in data}
    if not legacy:
        return

    # The country queries and catalog also use the migration package.
    from data import queries

    footprints = {}
    for key in map_data.keys() | overlays.keys():
        geometry = map_data.get(key, {})
        base_cores = geometry.get("cores", []) if isinstance(geometry, dict) else []
        cores = overlays.get(key, {}).get("cores", base_cores)
        if isinstance(cores, list):
            for core in cores:
                if isinstance(core, str):
                    footprints.setdefault(core, set()).add(key)
    for country, data in legacy.items():
        master = data.get("master", "")
        if not isinstance(master, str) or not isinstance(nation_data.get(master), dict) or country not in footprints:
            continue
        adjective = nation_data[master].get("adjective")
        master_name = queries.get_country_display_name(master, nation_data)
        prefix = f"{adjective} " if adjective else f"{master_name}'s Protectorate of "
        name = queries.get_country_display_name(country, nation_data)
        matches = []
        for source, footprint in footprints.items():
            if source == master or source in legacy or source in c.UNPLAYABLE_COUNTRIES or footprint != footprints[country]:
                continue
            base = prefix + queries.get_country_display_name(source, nation_data, use_library=True)
            if name == base or (name.startswith(base + " ") and name[len(base) + 1:].isdigit()):
                matches.append(source)
        if len(matches) == 1:
            data["release_source"] = matches[0]


def clamp_saved_unit_levels(saved, map_data, unit_library):
    """Clamp the unit levels of live state to the active unit library.

    This is a load repair. It visits the same unit names as the conversion rules.
    """
    rename = partial(clamp_unit_level, unit_library=unit_library)
    _countries(container(saved, "nation_data", dict, "meta", repair=True), rename)
    _focus_tree(saved.get("default_focus_tree"), rename)
    for key, province in map_data.items():
        _province(province, province.get("terrain"), rename, f"map_data.{key}")
    _province_overlays(saved, map_data, rename, "meta")


def _unit_renamer(unit_library=None):
    """Give each saved unit name its current name. A library also clamps its level."""
    aliases = {**LEGACY_UNIT_NAMES, **equipment_stage_aliases()}

    def rename(name):
        name = aliases.get(name, name)
        return name if unit_library is None else clamp_unit_level(name, unit_library)
    return rename


def _province_overlays(saved, map_data, rename, path):
    for key, province in list(container(saved, "provinces", dict, path, repair=True).items()):
        if not isinstance(province, dict):
            del saved["provinces"][key]
            repaired(f"{path}.provinces.{key}")
            continue
        geometry = map_data.get(key, {})
        if not isinstance(geometry, dict):
            geometry = {}
        _province(province, geometry.get("terrain"), rename, f"{path}.provinces.{key}")


def convert_move(player_data, unit_library=None):
    """Convert tournament intents in place. Unit levels clamp to unit_library."""
    expect(player_data, dict, "move")
    rename = _unit_renamer(unit_library)
    for command, command_path in records(player_data, "player_intents", "move"):
        text_fields(command, ("type",), command_path)
        kind = command.get("type")
        if kind == "unit_order":
            text_fields(command, ("unit_id",), command_path)
            _unit_order(command.get("order"), rename, command_path + ".order", player_input=True)
        elif kind == "province_queue":
            text_fields(command, ("queue",), command_path)
            if "province_id" in command:
                number(command["province_id"], command_path + ".province_id")
            for entry, entry_path in records(command, "items", command_path):
                _production_entry(entry, entry_path, player_input=True)
                if command.get("queue") == "unit_queue":
                    _unit_queue_entry(entry, rename)
        elif kind == "country_preferences":
            _reverse_quality_axis(command, command_path, player_input=True)
            _custom_production_units(command, rename, command_path, player_input=True)
        elif kind == "country_diplomacy" and isinstance(player_data.get("country_id"), str):
            pending = container(command, "pending", dict, command_path)
            responses = container(command, "responses", dict, command_path)
            _convert_draft_terms(player_data["country_id"], pending, responses, player_input=True)
            _merge_white_peace_drafts(pending, responses, lambda target: None)  # PlayerActions adds the sides.
        elif kind == "country_appearance":
            convert_appearance_images(container(command, "appearance", dict, command_path))
        elif kind == "puppet_draft" and isinstance(command.get("appearances"), dict):
            # PlayerActions rejects other shapes with its own message.
            for appearance in command["appearances"].values():
                if isinstance(appearance, dict):
                    convert_appearance_images(appearance)


# --- Countries ---

def _reverse_quality_axis(record, path, *, player_input=False):
    """Mirror the old Quality fields so the same posture and drift survive the reversal."""
    for old, new in (("quality_value", politics.QUALITY_VALUE_KEY), ("quality_drift", politics.QUALITY_DRIFT_KEY)):
        if old not in record:
            continue
        value = record.pop(old)
        if player_input:
            converted = -number(value, f"{path}.{old}")
            if new in record and (type(record[new]) is not type(converted) or record[new] != converted):
                raise ValueError(f"{path}.{new}: conflicting Quality fields.")
        elif new in record:
            continue
        elif new == politics.QUALITY_VALUE_KEY:
            converted = -politics.clamp(value)
        else:
            try:
                converted = max(-1, min(1, -int(value or 0)))
            except (TypeError, ValueError, OverflowError):
                converted = 0
                repaired(f"{path}.{old}")
        record[new] = converted


def _countries(nation_data, rename, path="meta.nation_data"):
    for name, country in nation_data.items():
        # Pre-war border maps are keyed by faction name, not country fields.
        if name != "FACTION_WAR_MAPS":
            if not isinstance(country, dict):
                country = nation_data[name] = {}
                repaired(f"{path}.{name}")
            _country(country, rename, f"{path}.{name}")


def _country(country, rename, path):
    """Convert one country record."""
    _reverse_quality_axis(country, path)
    research_country(country, path, repair=True)
    convert_appearance_images(country)
    country.pop("allied_with", None)
    # Summits and the commitments they produced were removed. Nothing reads them.
    country.pop("ai_commitments", None)
    country.pop("summit_log", None)
    for project, _project_path in records(country, "research_queue", path, repair=True):
        days = project.get("days_remaining", LEGACY_RESEARCH_DEFAULT_DAYS)
        if "points_remaining" not in project:
            project["points_remaining"] = days * LEGACY_RESEARCH_POINTS_PER_DAY
    _custom_production_units(country, rename, path)
    for name, mission in container(country, "volunteer_missions", dict, path, repair=True).items():
        mission_path = f"{path}.volunteer_missions.{name}"
        if not isinstance(mission, dict):
            country["volunteer_missions"][name] = {}
            repaired(mission_path)
            continue
        held = container(mission, "held_units", list, mission_path, repair=True)
        valid = [entry for entry in held if isinstance(entry, dict)
                 and isinstance(entry.get("unit"), dict) and isinstance(entry["unit"].get("type"), str)]
        if len(valid) != len(held):
            held[:] = valid
            repaired(mission_path + ".held_units")
        for entry, entry_path in records(mission, "held_units", mission_path, repair=True):
            if "unit" in entry:
                _unit(entry["unit"], rename, entry_path + ".unit")
    for entry, _entry_path in records(country, "release_puppet_queue", path, repair=True):
        entry.setdefault("release_type", c.PUPPET_TYPE_INTEGRATED)
    for event, event_path in records(country, "scripted_events", path, repair=True):
        _scripted_event(event, rename, event_path)
    _focus_tree(country.get("focus_tree"), rename)
    for message, _message_path in records(country, "inbox", path, repair=True):
        if not message.get("message_id"):
            message["message_id"] = uuid.uuid4().hex
    # Older replies occupied the proposal slot and could overwrite a travelling offer.
    pending = container(country, "pending_diplomacy", dict, path, repair=True)
    container(country, "diplo_responses", dict, path, repair=True)
    responses = country.setdefault("diplo_responses", {}) if pending else {}
    for other, entry in list(pending.items()):
        if not isinstance(entry, (dict, str)):
            del pending[other]
            repaired(f"{path}.pending_diplomacy.{other}")
            continue
        action = entry.get("action") if isinstance(entry, dict) else entry
        if isinstance(entry, dict):
            text_fields(entry, ("action",), f"{path}.pending_diplomacy.{other}", repair=True)
        if not isinstance(action, str):
            continue
        for prefix, verdict in (("ACCEPT_", "ACCEPT"), ("REJECT_", "REJECT")):
            if action.startswith(prefix):
                responses[other] = {
                    "verdict": verdict, "action": action[len(prefix):],
                    "message": entry.get("message", "") if isinstance(entry, dict) else "",
                    "parameters": entry.get("parameters") if isinstance(entry, dict) else None,
                }
                del pending[other]
                break
        else:
            if isinstance(entry, str):
                # Older requests stored only the action of a delivered request.
                pending[other] = {"action": entry, "turns": 1, "timer": 0}


# --- Scripted event and focus rules ---

# Older events named a rule in "type". It was a display label with flat fields, or a rule ID with "rule_parameters".
# Current events and focus trees name a rule in "kind", and its options are in the same record.
_RULE_IDS = {
    "Research Level": "research_level", "Resource Reserve": "resource_reserve", "Political Position": "political_position",
    "Date": "date", "Owns Province": "owns_province", "Has Claim": "has_claim", "Owns Building": "owns_building",
    "Research Progress": "research_progress", "Grant Research Level": "research_level", "Grant Core": "grant_core",
    "Transfer Province": "transfer_province", "Queue Construction": "queue_building", "Advance Construction": "advance_building",
    "Add Units": "add_units", "Remove Units": "remove_units", "Transfer Units": "transfer_units", "Grant Resources": "grant_resources",
}


# Older condition labels: the rule, and whether it is reversed. The value held a list of countries.
_COUNTRY_LIST_CONDITIONS = {
    "At War With": ("at_war", False), "At Peace With": ("at_war", True),
    "In Faction With": ("in_faction_with", False), "Not In Faction With": ("in_faction_with", True),
    "Has Truce With": ("has_truce", False),
    "Country Exists": ("country_exists", False), "Country Doesn't Exist": ("country_exists", True),
    "Occupying Core Of": ("owns_core_of", False), "Occupying All Cores Of": ("owns_all_cores_of", False),
    "Occupying Claims Of": ("owns_claim_of", False), "Occupying All Claims": ("owns_all_claims_of", False),
    "Bordering": ("bordering", False), "Not Bordering": ("bordering", True),
    "Guaranteeing": ("guaranteeing", False), "Not Guaranteeing": ("guaranteeing", True),
    "Has Military Attaché": ("has_attache", False), "Doesn't Have Military Attaché": ("has_attache", True),
    "Has Military Access Through": ("has_military_access", False), "Doesn't Have Military Access Through": ("has_military_access", True),
    "Grants Military Access To": ("grants_military_access", False), "Doesn't Grant Military Access To": ("grants_military_access", True),
}


# The value held one country, or nothing for the country that has the event.
_ONE_COUNTRY_CONDITIONS = {
    "Is At War": ("in_any_war", False), "Is At Peace": ("in_any_war", True),
    "Is In Faction": ("in_faction", False), "Not In Faction": ("in_faction", True),
    "Is Faction Leader": ("faction_leader", False), "Is Puppet": ("is_puppet", False),
    "Is Player Controlled": ("player_controlled", False), "Is AI Controlled": ("player_controlled", True),
}


_REQUEST_ACTIONS = {
    "Declare War": "WAR_DECLARATION", "Join Faction": "JOIN_FACTION_REQ", "Create Faction": "CREATE_FACTION",
    "Invite to Faction": "FACTION_INVITE", "Send Ceasefire": "PEACE_TREATY", "Guarantee Independence": "GUARANTEE",
    "Send Military Attaché": "SEND_MILITARY_ATTACHE", "Request Military Access": "REQ_MILITARY_ACCESS",
}


_ANSWERED_PROPOSALS = {"Proposal": None, "Military Attaché": "SEND_MILITARY_ATTACHE", "Military Access": "REQ_MILITARY_ACCESS",
                       "Volunteer Divisions": "SEND_VOLUNTEERS"}


_NAME_ACTIONS = {"Edit Name": "name", "Edit Leader Name": "leader_name", "Edit Leader Title": "leader_title"}


# Focus conditions that named one country before they took a list.
_COUNTRY_LIST_RULES = {rule for rule, _reversed in _COUNTRY_LIST_CONDITIONS.values()}


def _scripted_event(event, rename, path):
    """Give an event its condition and action lists, and give every entry the current rule format."""
    # Recover unreadable lists from local saves.
    container(event, "conditions", list, path, repair=True)
    container(event, "actions", list, path, repair=True)
    if "conditions" not in event:
        event["conditions"] = [{
            "type": event.get("condition_type", "Turn Number"),
            "operator": "==", "value": event.get("condition_val", ""), "chain": "AND",
        }]
        event["fire_once"] = True
    if not event.get("actions") and "action_type" in event:
        event["actions"] = [{"type": event["action_type"],
                             "target": event.get("action_target", "None")}]
    for field, convert in (("conditions", _event_condition), ("actions", _event_actions)):
        if field not in event:
            continue
        converted = []
        for entry, entry_path in records(event, field, path, repair=True):
            text_fields(entry, ("kind", "type", "operator", "chain", "unit_type"), entry_path, repair=True)
            converted.extend([entry] if "kind" in entry else convert(entry))
        event[field] = converted
        for entry in converted:
            _rule_entry(entry, rename)


def _focus_tree(tree, rename):
    """Convert the rules of a focus tree. The tree's own validation reports a malformed tree."""
    for node in tree.values() if isinstance(tree, dict) else ():
        for field in ("conditions", "start_effects", "effects"):
            entries = node.get(field) if isinstance(node, dict) else None
            for entry in entries if isinstance(entries, list) else ():
                if isinstance(entry, dict):
                    _rule_entry(entry, rename)


def _rule_entry(entry, rename):
    """Convert the older rules and options that events and focus trees had in common."""
    kind = entry.get("kind")
    if not isinstance(kind, str):
        return
    if kind == "at_peace":
        entry.update(kind="at_war", negate=True)
    elif kind == "countries_at_war":
        entry["kind"] = "at_war"
        if "enemy" in entry:
            entry["countries"] = [entry.pop("enemy")]
    elif kind == "country_owns_province":
        entry["kind"] = "owns_province"
    elif kind == "set_variable":
        entry.update(kind="modify_variable", operation="Set")
    elif kind == "add_units":
        entry.setdefault("must_control", False)
    for field in ("request", "proposal"):
        if entry.get(field) == LEGACY_WHITE_PEACE_ACTION:
            entry[field] = "PEACE_TREATY"
    if entry["kind"] in _COUNTRY_LIST_RULES and "country" in entry and "countries" not in entry:
        entry["countries"] = [entry.pop("country")]
    if entry["kind"] in ("add_units", "remove_units", "transfer_units") and isinstance(entry.get("unit_type"), str):
        entry["unit_type"] = _unit_name(entry["unit_type"], rename)


def _old_options(entry):
    options = entry.get("rule_parameters")
    return options if isinstance(options, dict) else {}


def _event_condition(old):
    """Yield the current entry of an older condition. An unreadable option is left out, so the condition still never passes."""
    label, value, operator = old.get("type", ""), str(old.get("value", "")), old.get("operator", "==")
    entry = {"chain": old.get("chain", "AND"), "kind": _RULE_IDS.get(label, label)}
    reverse = False
    if "rule_parameters" in old:
        entry.update(_old_options(old))
    elif label in _COUNTRY_LIST_CONDITIONS:
        entry["kind"], reverse = _COUNTRY_LIST_CONDITIONS[label]
        countries = list(dict.fromkeys(country.strip() for country in value.split(",") if country.strip()))
        if countries:
            entry["countries"] = countries
        if reverse and len(countries) > 1:
            # "Not ... With" needed a negative result for each country.
            entry["every"] = False
        reverse = reverse or (label == "Occupying All Cores Of" and operator == "!=")
    elif label in _ONE_COUNTRY_CONDITIONS:
        entry["kind"], reverse = _ONE_COUNTRY_CONDITIONS[label]
        if value.strip():
            entry["country"] = value.strip()
    elif label == "Turn Number":
        entry.update(kind="turn", **(_count_comparison(operator, value, "turn", int) if operator != "!=" else {}))
    elif label in ("Volunteer Divisions Sent", "Volunteer Capacity Remaining"):
        entry.update(kind="volunteers_sent" if label.endswith("Sent") else "volunteer_capacity",
                     **_count_comparison(operator, value, "amount", scenario_rules.int_value))
    elif label == "Random (0.00 - 1.00)":
        entry.update(kind="random_chance", **_random_percent(operator, value))
    elif label == "Variable":
        entry.update(kind="scenario_variable", variable=old.get("variable", ""), operator=operator, value=value)
    elif label == "Received Action":
        entry.update(kind="received_action", country=value, proposal=operator)
    elif label == "Occupying Tile":
        entry.update(kind="owns_province", provinces=_unique_provinces(value))
        reverse = operator == "!="
    elif label in ("True", "False"):
        entry["kind"], reverse = "always", label == "False"
    if reverse:
        entry["negate"] = True
    yield entry


def _count_comparison(operator, value, field, parse):
    """The options that compare a count, which is never negative. Unreadable text gives none."""
    try:
        numbers = [parse(part.strip()) for part in value.split(",")]
    except (ValueError, OverflowError):
        return {}
    if operator.startswith("BETWEEN") and len(numbers) > 1:
        # The older "EXC" range left out its two limits.
        margin = 1 if operator == "BETWEEN (EXC)" else 0
        low, high = max(0, numbers[0] + margin), numbers[1] - margin
        return {"operator": scenario_rules.BETWEEN, field: low, "maximum": high} if high >= 0 else {}
    if operator not in scenario_rules.COMPARISON_OPERATORS or len(numbers) > 1:
        return {}
    if numbers[0] < 0:
        # Every count has the same result against a negative number.
        return {"operator": ">=", field: 0} if scenario_rules.compare_values(0, operator, numbers[0]) else {}
    return {"operator": operator, field: numbers[0]}


def _random_percent(operator, value):
    """The chance that a random number from 0 to 1 passed the older comparison."""
    try:
        numbers = [min(1.0, max(0.0, float(part.strip()))) for part in value.split(",")]
    except ValueError:
        return {}
    if operator.startswith("BETWEEN") and len(numbers) > 1:
        chance = max(0.0, numbers[1] - numbers[0])
    elif len(numbers) > 1 or operator not in ("==", "<", "<=", ">", ">="):
        return {}
    else:
        chance = {"<": numbers[0], ">": 1 - numbers[0], "=": 0.0}[operator[0]]
    percent = round(chance * 100, 4)
    return {"percent": int(percent) if percent.is_integer() else percent}


def _unique_provinces(text, *, digits_only=False):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    return list(dict.fromkeys(queries.parse_province_ids(text, digits_only=digits_only)))


def _event_actions(old):
    """Yield the current entries of an older action, one for each country in its target list."""
    # Local import: avoids a circular import with data.queries.
    from data import queries
    label, message, switch = old.get("type", ""), str(old.get("message", "")), bool(old.get("ai_generate", False))
    if "rule_parameters" in old or label in _RULE_IDS:
        yield {"kind": _RULE_IDS.get(label, label), **_old_options(old)}
        return
    answer, _space, proposal = label.partition(" ")
    provinces = {"provinces": _unique_provinces(message, digits_only=True)}
    per_country = None
    if label in _REQUEST_ACTIONS:
        per_country = {"kind": "draft_diplomacy", "request": _REQUEST_ACTIONS[label], "message": message, "ai_message": switch}
    elif answer in ("Accept", "Reject") and proposal in _ANSWERED_PROPOSALS:
        per_country = {"kind": "answer_proposal", "accept": answer == "Accept", "message": message}
        if _ANSWERED_PROPOSALS[proposal]:
            per_country["proposal"] = _ANSWERED_PROPOSALS[proposal]
    elif label == "Send Custom Message":
        per_country = {"kind": "send_message", "message": message, "ai_message": switch}
    elif label == "Revoke All Claims":
        per_country = {"kind": "revoke_all_claims"}
    elif label == "Give Territory":
        per_country = {"kind": "give_province", **provinces, "must_control": switch}
    elif label == "Send Trade Deal":
        per_country = {"kind": "offer_land", **provinces}
    elif label == "Request Land":
        per_country = {"kind": "request_land", **provinces, "become_puppet": switch}
    elif label == "Spawn Unit":
        unit_type = old.get("unit_type") or queries.get_unit_for_family_year(
            queries.get_unit_library(), "Infantry Type", c.DEFAULT_EQUIPMENT_YEAR)
        per_country = {"kind": "add_units", **provinces, "unit_type": unit_type, "quantity": 1, "must_control": switch}
    elif label == "Offer Volunteer Divisions":
        quantity = int(message) if message.strip().isdecimal() else 1
        per_country = {"kind": "offer_volunteers", "quantity": max(1, quantity), "up_to_capacity": bool(old.get("send_up_to", False))}
    if per_country is not None:
        targets = [target.strip() for target in str(old.get("target", "None")).split(",")]
        targets = [target for target in targets if target and target != "None"]
        # Keep an unfinished action, so that the map maker can complete it.
        yield from [{**per_country, "country": target} for target in targets] or [per_country]
    elif label in ("Queue Claims", "Revoke Claims"):
        yield {"kind": "queue_claim" if label == "Queue Claims" else "revoke_claims", **provinces}
    elif label == "Set Variable":
        yield {"kind": "modify_variable", "variable": str(old.get("target", "")), "operation": old.get("unit_type", "Set"),
               "value": str(old.get("message", "0"))}
    elif label in _NAME_ACTIONS:
        yield {"kind": "edit_name", "name_type": _NAME_ACTIONS[label], "value": message}
    elif label == "Edit Color":
        try:
            yield {"kind": "edit_color", "color": [int(part) for part in message.split(",")]}
        except ValueError:
            yield {"kind": "edit_color"}
    elif label == "Edit Flag":
        yield {"kind": "edit_flag", "flag": convert_image_text(message, c.FLAG_SIZE)}
    elif label == "Edit Portrait":
        yield {"kind": "edit_portrait", "portrait": convert_image_text(message, c.PORTRAIT_SIZE)}
    else:
        yield {"kind": label, **{field: value for field, value in old.items() if field != "type"}}


# --- Provinces ---

def _province(province, terrain, rename, path):
    """Convert one province record. terrain is the province's map terrain."""
    # Local import: avoids a circular import with data.queries.
    from data import queries
    buildings = container(province, "buildings", list, path, repair=True)
    buildings[:] = [name for name in buildings if isinstance(name, str)]
    if "deployment_queue" in province:
        for entry, entry_path in records(province, "deployment_queue", path, repair=True):
            _production_entry(entry, entry_path)
        container(province, "unit_queue", list, path, repair=True)
        container(province, "building_queue", list, path, repair=True)
        province.setdefault("unit_queue", [])
        province.setdefault("building_queue", [])
        for entry in province.pop("deployment_queue"):
            queue = "building_queue" if entry.get("order_type") == "BUILDING" else "unit_queue"
            province[queue].append(entry)
    for queue in ("unit_queue", "building_queue"):
        for entry, entry_path in records(province, queue, path, repair=True):
            _production_entry(entry, entry_path)
            if queue == "unit_queue":
                _unit_queue_entry(entry, rename)
    for queue in ("unit_queue", "building_queue"):
        entries = container(province, queue, list, path, repair=True)
        valid = [entry for entry in entries if isinstance(entry, dict) and
                      (isinstance(entry.get("unit_type" if queue == "unit_queue" else "item_name"), str)
                       or queue == "building_queue" and entry.get("order_type") in queries.ADMINISTRATIVE_ACTIONS)]
        if len(valid) != len(entries):
            entries[:] = valid
            repaired(f"{path}.{queue}")
    units = container(province, "units", list, path, repair=True)
    valid = [unit for unit in units if isinstance(unit, dict) and isinstance(unit.get("type"), str)]
    if len(valid) != len(units):
        units[:] = valid
        repaired(path + ".units")
    for unit, unit_path in records(province, "units", path, repair=True):
        _unit(unit, rename, unit_path)
        if not isinstance(unit.get("type"), str) or not queries.is_air_transport(unit):
            continue
        if not unit.get("original_type"):
            # Some older transports stored only the name wrapper.
            unit["original_type"] = unit["type"].split(" (", 1)[1][:-1]
        if unit["type"].startswith("Truck ("):
            # Aircraft no longer ride in Trucks. Unpack them on land, or move
            # them into a Convoy at sea. The transport helpers keep identity and
            # the health fraction.
            queries.revert_transport(unit)
            if terrain in c.WATER_TERRAINS:
                queries.load_transport(unit, "Convoy")
            unit["order"] = {"type": "MOVE", "path": []}


def _production_entry(entry, path, *, player_input=False):
    """Recover local production fields or validate player input, then convert countdowns."""
    text_fields(entry, ("item_name", "unit_type", "order_type"), path, repair=not player_input)
    numeric_fields(entry, ("days_remaining",), path, repair=not player_input)
    if "days_remaining" in entry:
        # The released day field takes priority over any obsolete turn countdown.
        entry["turns_remaining"] = max(1, entry.pop("days_remaining") // c.DEFAULT_DAYS_PER_TURN)
    numeric_fields(entry, ("turns_remaining", "normal_turns"), path, repair=not player_input)
    if "refund" in entry:
        refund = container(entry, "refund", dict, path, repair=not player_input)
        numeric_fields(refund, tuple("cost_" + resource for resource in c.ECON_RESOURCE_KEYS),
                       path + ".refund", repair=not player_input)
    if not player_input and "turns_remaining" not in entry:
        entry["turns_remaining"] = 1  # Complete an order whose remaining duration was lost.


# --- Unit names ---

def _unit_name(name, rename):
    """Convert an older unit identifier, including inside a transport name."""
    if not isinstance(name, str):
        return name
    for carrier in ("Truck", "Convoy"):
        prefix = carrier + " ("
        if name.startswith(prefix) and name.endswith(")"):
            inner = name[len(prefix):-1]
            return prefix + _unit_name(inner, rename) + ")"
    return rename(name)


def _unit(unit, rename, path):
    """Visit only unit fields and cargo; unknown extension data keeps its meaning."""
    text_fields(unit, ("type", "original_type"), path, repair=True)
    # Morale was removed. Combat never read it, and only tactical desertion did.
    unit.pop("morale", None)
    had_max_health = "max_health" in unit
    numeric_fields(unit, ("health", "max_health", "original_max_health", "attack", "defense", "speed"),
                   path, repair=True)
    if had_max_health and "max_health" not in unit:
        unit["max_health"] = max(1, unit.get("health", c.DEFAULT_UNIT_HP))
    order = unit.get("order")
    upgrades_to_new_type = bool(order) and order.get("type") == "UPGRADE" and order.get("target_type") != unit.get("type")
    for field in ("type", "original_type"):
        if field in unit:
            unit[field] = _unit_name(unit[field], rename)
    # An unreadable local order can be canceled without losing the unit.
    if unit.get("order") is not None and not isinstance(unit["order"], dict):
        unit["order"] = None
        repaired(path + ".order")
    order = unit.get("order")
    _unit_order(order, rename, path + ".order")
    # A level clamp can turn an upgrade into one to the unit's own type. Upgrades cost nothing to cancel.
    if upgrades_to_new_type and order.get("target_type") == unit.get("type"):
        unit["order"] = {"type": "MOVE", "path": []}
    # Local import: avoids a circular import with data.queries.
    from data import queries
    for field in queries.CARRIED_UNIT_FIELDS:
        carried_units = container(unit, field, list, path, repair=True)
        valid = [carried for carried in carried_units if isinstance(carried, dict) and isinstance(carried.get("type"), str)]
        if len(valid) != len(carried_units):
            carried_units[:] = valid
            repaired(f"{path}.{field}")
        for carried, carried_path in records(unit, field, path, repair=True):
            _unit(carried, rename, carried_path)


def _unit_order(order, rename, path, *, player_input=False):
    if order is not None:
        expect(order, dict, path)
        text_fields(order, ("type",), path, repair=not player_input)
    if isinstance(order, dict) and order.get("type") == "UPGRADE" and "target_type" in order:
        text_fields(order, ("target_type",), path, repair=not player_input)
        if "target_type" in order:
            order["target_type"] = _unit_name(order["target_type"], rename)
        elif not player_input:
            order.clear()


def _unit_queue_entry(entry, rename):
    if isinstance(entry, dict) and "unit_type" in entry:
        entry["unit_type"] = _unit_name(entry["unit_type"], rename)


def _custom_production_units(record, rename, path, *, player_input=False):
    values = container(record, "custom_production_units", list, path, repair=not player_input)
    if "custom_production_units" in record:
        choices = []
        for index, name in enumerate(values):
            if not player_input and not isinstance(name, str):
                repaired(f"{path}.custom_production_units[{index}]")
                continue
            expect(name, str, f"{path}.custom_production_units[{index}]")
            name = _unit_name(name, rename)
            if name not in choices:
                choices.append(name)
        values[:] = choices

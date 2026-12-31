"""Every conversion rule for older GD5 saves and moves. Every rule runs on every load.

Each rule finds an older shape in the data and converts it to the current format.
A rule does nothing to current data. Do not make a rule depend on a version number.
See documentation/migration/MIGRATIONS.md.

Rules that compare saved data with the active libraries run later in the load,
when the scenario has selected its libraries. research.py and queries.refresh_unit_stats own them.
"""

import base64
import re
import uuid
from functools import partial

import data.constants as c
from data.migrations.repairs import clamp_unit_level
from data.migrations.units import LEGACY_UNIT_NAMES, equipment_stage_aliases
from data.migrations.validation import container, expect, number, numeric_fields, records, repaired, research_country, text_fields
from map_logic import politics


LEGACY_RESEARCH_DEFAULT_DAYS = 30


LEGACY_RESEARCH_POINTS_PER_DAY = 10


#: Notices of matching requests before shared outcomes had their own action, by their text.
LEGACY_SHARED_OUTCOMES = {
    "Our requests crossed paths. We are now united!": "CROSS_FACTION_JOIN",
    "Mutual ceasefire agreements signed.": "CROSS_CEASEFIRE",
    "Our diplomats crossed paths. We stand together in all our wars!": "CROSS_CALL_TO_ARMS",
}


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


#: Flag and portrait fields, with the fixed size of their older raw-pixel text.
IMAGE_FIELDS = {"flag_data": c.FLAG_SIZE, "portrait_data": c.PORTRAIT_SIZE}


#: Scripted actions whose message holds flag or portrait text.
IMAGE_ACTIONS = {"Edit Flag": c.FLAG_SIZE, "Edit Portrait": c.PORTRAIT_SIZE}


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
    _nations(nation_data, rename)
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
    # Completed real-time saves made before offline_view open as spectator replays.
    realtime_match = save_meta.get("realtime_match")
    if isinstance(realtime_match, dict) and realtime_match.get("format") == "gd5-realtime-v1":
        realtime_match.setdefault("offline_view", "spectator")


def convert_history_turn(snapshot, map_data):
    """Convert one history snapshot in place before it becomes live state.

    map_data gives each province's terrain by JSON key.
    """
    if not isinstance(snapshot, dict):
        return  # Missing or unreadable historical turns do not prevent loading the world.
    expect(map_data, dict, "map_data")
    rename = _unit_renamer()
    nation_data = container(snapshot, "nation_data", dict, "history", repair=True)
    _nations(nation_data, rename, "history.nation_data")
    _province_overlays(snapshot, map_data, rename, "history")
    _convert_diplomatic_terms(nation_data)
    _convert_legacy_notices(nation_data)
    _recover_integrated_release_sources(nation_data, map_data, snapshot.get("provinces", {}))


def _trade_terms(terms, proposer, target):
    """Give the older {give_materials, take_fuel, puppet_state} trade fields as a deal.

    The keys are from the proposer's point of view. Other terms stay unchanged.
    """
    # The diplomacy package also uses migrations through the save and query modules.
    from map_logic.diplomacy import deal

    amounts = {f"{way}_{resource}": (way, resource) for way in ("give", "take") for resource in c.TRADE_RESOURCE_KEYS}
    if not isinstance(terms, dict) or deal.is_deal(terms) or not any(key in terms for key in (*amounts, "puppet_state")):
        return terms
    clauses = []
    for key, (way, resource) in amounts.items():
        amount = terms.get(key)
        if type(amount) in (int, float) and amount >= 1:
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

    terms = request.get("parameters") or request.get("message")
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
        for message in data.get("inbox", ()):
            if "parameters" not in message:
                continue
            sender = message.get("sender")
            sender = sender if isinstance(sender, str) else ""
            proposer, target = (country, sender[4:]) if sender.startswith("To: ") else (sender, country)
            if message.get("forwarded") is True:
                proposer, target = message.get("original_sender", proposer), message.get("original_receiver", target)
            message["parameters"] = _trade_terms(message["parameters"], proposer, target)


def _convert_draft_terms(country, pending, responses):
    """Convert the trade terms on one country's offers and answers. An answer copies the other side's offer."""
    for target, request in pending.items():
        if isinstance(request, dict) and "parameters" in request:
            request["parameters"] = _trade_terms(request["parameters"], country, target)
    for proposer, response in responses.items():
        if isinstance(response, dict) and "parameters" in response:
            response["parameters"] = _trade_terms(response["parameters"], proposer, country)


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
            if source == master or source in legacy or source in c.UNPLAYABLE_NATIONS or footprint != footprints[country]:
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
    _nations(container(saved, "nation_data", dict, "meta", repair=True), rename)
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
            _convert_draft_terms(player_data["country_id"], container(command, "pending", dict, command_path),
                                 container(command, "responses", dict, command_path))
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


def _nations(nation_data, rename, path="meta.nation_data"):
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


# Released event files used these display labels as type identifiers.
_SCRIPTED_CONDITION_TYPES = {
    "Research Level": "research_level", "Resource Reserve": "resource_reserve",
    "Political Position": "political_position", "Date": "date", "Owns Province": "owns_province",
    "Has Claim": "has_claim", "Owns Building": "owns_building",
}
_SCRIPTED_ACTION_TYPES = {
    "Research Progress": "research_progress", "Grant Research Level": "research_level",
    "Grant Core": "grant_core", "Transfer Province": "transfer_province", "Queue Construction": "queue_building",
    "Advance Construction": "advance_building", "Add Units": "add_units", "Remove Units": "remove_units",
    "Transfer Units": "transfer_units", "Grant Resources": "grant_resources",
}


def _scripted_event(event, rename, path):
    """Give an event the condition and action lists that replaced single fields."""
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
    for condition, condition_path in records(event, "conditions", path, repair=True):
        text_fields(condition, ("type", "operator", "chain"), condition_path, repair=True)
        if condition.get("type") in _SCRIPTED_CONDITION_TYPES:
            condition["type"] = _SCRIPTED_CONDITION_TYPES[condition["type"]]
    for action, action_path in records(event, "actions", path, repair=True):
        text_fields(action, ("type",), action_path, repair=True)
        if action.get("type") in _SCRIPTED_ACTION_TYPES:
            action["type"] = _SCRIPTED_ACTION_TYPES[action["type"]]
        if action.get("type") == "Spawn Unit":
            text_fields(action, ("unit_type",), action_path, repair=True)
            if "unit_type" in action:
                action["unit_type"] = _unit_name(action["unit_type"], rename)
        elif action.get("type") in IMAGE_ACTIONS and "message" in action:
            action["message"] = convert_image_text(action["message"], IMAGE_ACTIONS[action["type"]])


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

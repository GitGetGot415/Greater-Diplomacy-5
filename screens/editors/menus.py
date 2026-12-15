import os
import re
from datetime import datetime
import data.constants as c
from data.map import load_map, save_map
from data import queries
from data.state_access import session_for
from ui.dialogs import file_exchange, pickers
from ui.dialogs.list_select_screen import ListSelectScreen
from ui import dialogs

from data.io import country_io
from screens import editors as editor_screens
from screens.editors.edit_country import Edit_Country_Screen
from ui.widgets import text_utils
from ui.widgets.table_screen import TableScreen, TableColumn
from screens.game.research import ResearchCountrySelectScreen
from map_logic.diplomacy import diplomacy_messages
from ui.widgets.text_detail_screen import TextDetailScreen
from ui.navigation import screen_runner
from data.platform import LoadingSteps

# Row background for a message a model wrote, in the spectator's overview.
# Deliberately close to the table's own dark ground -- it has to be legible
# behind bright text and readable at a glance down a column, not shout.
MESSAGE_LLM_ROW_COLOR = (74, 50, 24)
# A separate cool-green tint makes forwarding visible even before the detail
# view is opened. LLM-written forwarded messages keep the LLM tint priority.
MESSAGE_FORWARDED_ROW_COLOR = (36, 74, 48)


# ==========================================
# EDITOR MENUS
# ==========================================
#
# Every entry point below is a plain function taking the Map_Screen as its
# first argument, which the editor attaches as a method. They almost all do the
# same three things -- refuse to open on an empty map, import a screen class
# late, run it modally -- so those three live in the helpers here and the tools
# below are reduced to what actually differs.


def _has_active_countries(map_screen):
    """Guards the tools that operate on the live nation list.

    Six of them used to carry this check written out verbatim, message and all.
    """
    if not queries.get_living_nations(map_screen.world.map_data):
        map_screen.show_feedback("No active countries on the map.")
        return False
    return True


def _launch(map_screen, screen):
    """Runs `screen` as a modal sub-screen of the editor."""
    screen_runner._run_pygame_sub_screen(map_screen, screen)


def _launch_editor_screen(map_screen, class_name, *args, needs_countries=False):
    """Opens one of screens.editors' screens, looked up by name."""
    if needs_countries and not _has_active_countries(map_screen):
        return
    _launch(map_screen, getattr(editor_screens, class_name)(map_screen, *args))


def _launch_table(map_screen, title, columns, rows, empty_message="Nothing to show.",
                  needs_countries=False, on_row_click=None, row_tint=None):
    """Opens a full-screen sortable table over `rows`."""
    if needs_countries and not _has_active_countries(map_screen):
        return
    _launch(map_screen, TableScreen(map_screen, title, columns, rows,
                                    empty_message=empty_message,
                                    on_row_click=on_row_click,
                                    row_tint=row_tint))


def editor_load_map(map_screen):
    """Opens the native folder picker to load a map folder directly into the editor."""
    def on_picked(path):
        if path:
            def load_steps():
                yield from load_map.load_map_asset_steps(map_screen, path)
                yield "Rendering Political Map..."
                map_screen.refresh_map_layers("political")

            screen_runner.run_loading(
                LoadingSteps(load_steps(), load_map.map_asset_loading_step_count(path) + 1), "Loading Map...",
                on_done=lambda _: map_screen.show_feedback("Map loaded into the editor."))

    pickers.open_file_browser(map_screen, "Select Map Folder to Edit", c.SCENARIOS_CUSTOM_DIR,
                              mode="select_folder", on_result=on_picked)


def prepare_editor_save(context, on_ready):
    """Choose a destination on the UI thread before starting background writes."""
    if not queries.can_bulk_edit_map(context):
        return
    try:
        name = queries.validated_scenario_name(session_for(context).editor_scenario_name)
        if not name:
            name = "MapExport_" + datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = save_map.editor_save_path(name)
    except ValueError as error:
        dialogs.show_error("Save Scenario", str(error))
        return

    def ready(path, overwrite):
        if queries.can_bulk_edit_map(context):
            try:
                queries.validated_scenario_name(os.path.basename(path))
            except ValueError as error:
                dialogs.show_error("Save Scenario", str(error))
                return
            on_ready(path, overwrite)

    file_exchange.choose_save_destination(path, ready, game_state=context,
                                          title="Save Scenario", directory=True, allow_copy=True)


def active_brush_label(map_screen):
    mode = map_screen.editor_mode
    if mode in ("NATION", "CORE", "CLAIM"):
        country = queries.get_country_display_name(map_screen.brush_nation, map_screen.world.nation_data)
        return f"{mode.title()} Brush: {country}"
    if mode == "BUILDING":
        building = map_screen.brush_building
        return "Building: Erase" if building == "None" else f"Building: {building}"
    if mode == "UNIT":
        unit = map_screen.brush_unit
        if unit == "None":
            return "Unit: Erase"
        return f"Unit: {queries.get_unit_display_name(unit, context=map_screen)}"
    if mode == "RESOURCE":
        resource = map_screen.brush_resource_type
        return "Resource: Erase" if resource == "None" else f"Resource: {resource} ({map_screen.brush_resource_amount})"
    return ""


def _select_brush(map_screen, mode, attr, items, title, prompt, is_enabled=None):
    """Opens a listbox, stores the pick on `attr` and arms the matching editor mode."""
    def cb(val):
        setattr(map_screen, attr, val)
        map_screen.editor_mode = mode
    pickers.open_listbox_selector(map_screen, title, prompt, items, cb, is_enabled=is_enabled,
                                  selected_value=getattr(map_screen, attr))

def _paintable_nations(map_screen):
    """The nation list offered by the Nation, Core, and Claim brushes."""
    country_ids = [n for n in map_screen.world.nation_data if n not in ["Unclaimed", "The Rot"]
                   and (n not in c.UNPLAYABLE_NATIONS or n == "None")]
    return ["Unclaimed", "The Rot", "----------"] + queries.country_picker_items(
        country_ids, map_screen.world.nation_data, sort_by_name=True)

def select_brush_nation(map_screen):
    """Choose a country for the Nation Brush."""
    _select_brush(map_screen, "NATION", "brush_nation", _paintable_nations(map_screen),
                  "Select Nation", "Select Paint Nation:")

def select_core_brush(map_screen):
    """Choose a country for the Core Brush."""
    _select_brush(map_screen, "CORE", "brush_nation", _paintable_nations(map_screen),
                  "Select Core Nation", "Select Nation to Add Cores:")

def select_claim_brush(map_screen):
    """Choose a country for the Claim Brush."""
    _select_brush(map_screen, "CLAIM", "brush_nation", _paintable_nations(map_screen),
                  "Select Claim Nation", "Select Nation to Add Claims:")

def select_building_brush(map_screen):
    """Opens a selection window for building types and sets mode to BUILDING."""
    bldg_lib = queries.get_building_library(map_screen)
    items = ["None"] + list(bldg_lib.keys()) if bldg_lib else ["None"]
    _select_brush(map_screen, "BUILDING", "brush_building", items,
                  "Select Building", "Select Building to Place:")

def spec_select_edit_country(map_screen):
    """Choose a country to edit in the map editor or as a spectator."""
    if not _has_active_countries(map_screen):
        return
    country_ids = sorted(queries.get_living_nations(map_screen.world.map_data))

    def refresh_picker():
        map_screen.refresh_ui()
        picker.items = queries.country_picker_items(country_ids, map_screen.world.nation_data)
        picker.refresh_ui()

    def open_country(country_id):
        map_screen.editing_country = country_id
        if map_screen.session.is_editor:
            screen = Edit_Country_Screen()
            screen.back_state = None
            screen.start_editor(map_screen)
            screen_runner._run_pygame_sub_screen(map_screen, screen, on_done=refresh_picker)
        else:
            map_screen.next_state, map_screen.done = "EDIT_COUNTRY", True

    items = queries.country_picker_items(country_ids, map_screen.world.nation_data)
    picker = ListSelectScreen(map_screen, "Select Nation to Edit", "Select Nation to Edit:", items, open_country,
                              close_on_select=not map_screen.session.is_editor)
    _launch(map_screen, picker)

def spec_select_research_country(map_screen):
    """Choose View or Edit and a country for the spectator research tree."""
    if not _has_active_countries(map_screen):
        return
    screen_runner._run_pygame_sub_screen(map_screen, ResearchCountrySelectScreen(map_screen))


def open_editor_date(map_screen):
    """Opens a native screen to edit the game's starting date."""
    _launch_editor_screen(map_screen, "Editor_Date_Screen")


def open_editor_metadata(map_screen):
    """Open scenario information only in an idle local editor."""
    if queries.can_bulk_edit_map(map_screen):
        _launch_editor_screen(map_screen, "Editor_Metadata_Screen")


def open_editor_economy(map_screen):
    """Opens a full-screen sortable table of every active country's detailed income."""
    if not _has_active_countries(map_screen):
        return

    active_countries = sorted(queries.get_living_nations(map_screen.world.map_data))
    all_econ = queries.calculate_all_economies(map_screen.world.map_data, map_screen.world.nation_data, context=map_screen)

    def get_stats(cid, res_key):
        d = all_econ[cid]
        bd = d["breakdown"][res_key]
        cur = int(map_screen.world.nation_data.get(cid, {}).get(res_key, 0))
        inc = int(bd["core"] + bd["non_core"] + bd["resources"])
        bld = int(bd["buildings"])
        upk = int(d["upkeep"][res_key])
        net = int(d["total_inc"][res_key] - d["upkeep"][res_key])
        return cur, inc, bld, upk, net

    rows = []
    for cid in active_countries:
        if cid not in all_econ:
            continue
        row = {"country": queries.get_country_display_name(cid, map_screen.world.nation_data)}
        for prefix, res_key in (("p", "manpower"), ("m", "materials"), ("f", "fuel")):
            cur, inc, bld, upk, net = get_stats(cid, res_key)
            row[f"{prefix}_cur"], row[f"{prefix}_inc"] = cur, inc
            row[f"{prefix}_bld"], row[f"{prefix}_upk"], row[f"{prefix}_net"] = bld, upk, net
        rows.append(row)

    columns = [TableColumn("country", "Country", 160, align="left")]
    for group, prefix in (("Manpower", "p"), ("Materials", "m"), ("Fuel", "f")):
        for stat, label in (("cur", "Cur"), ("inc", "Inc"), ("bld", "Bld"), ("upk", "Upk"), ("net", "Net")):
            columns.append(TableColumn(f"{prefix}_{stat}", label, 60, group=group))

    _launch_table(map_screen, "Global Economy Overview", columns, rows)

def open_starting_economy_editor(map_screen):
    """Opens a native screen to edit starting resources for countries currently existing on the map."""
    _launch_editor_screen(map_screen, "Starting_Economy_List_Screen", needs_countries=True)
        
def open_spectator_messages(map_screen):
    """Opens a full-screen sortable table of every message sent between active countries."""
    if not _has_active_countries(map_screen):
        return


    all_msgs = []
    seen_notices = set()
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    month_pattern = re.compile(r"\b(?:" + "|".join(months) + r")\b")

    def display_date(value):
        return month_pattern.sub(lambda match: match.group()[:3].capitalize(), str(value))

    for c_name, data in map_screen.world.nation_data.items():
        if data.get("is_playable"):
            inbox = data.get("inbox", [])
            for msg in inbox:
                msg["spectator_read"] = True
                sender = msg.get("sender", "")

                if not sender.startswith("To: "):
                    is_system = diplomacy_messages.is_system_notice(msg)
                    key = diplomacy_messages.system_notice_identity(msg, c_name) if is_system else None
                    if key:
                        if key in seen_notices:
                            continue
                        seen_notices.add(key)
                    date_str = msg.get("date", "Unknown")
                    sort_val = 0
                    try:
                        if date_str != "Unknown":
                            parts = date_str.replace(",", "").replace(" AD", "").split(" ")
                            if len(parts) >= 3:
                                d = int(parts[0])
                                m = months.index(parts[1]) if parts[1] in months else 0
                                y = int(parts[2])
                                sort_val = (y * 360) + (m * 30) + d
                    except ValueError:
                        pass

                    sender_name = queries.get_country_display_name(sender, map_screen.world.nation_data)
                    receiver_name = queries.get_country_display_name(c_name, map_screen.world.nation_data)
                    if is_system:
                        if not diplomacy_messages.is_release_notice(msg):
                            receiver_name = ", ".join(sorted((sender_name, receiver_name)))
                        sender_name = diplomacy_messages.message_author_name(msg, map_screen.world.nation_data)
                    all_msgs.append({
                        "date": date_str,
                        "date_sort": sort_val,
                        "sender": sender_name,
                        "sender_id": sender,
                        "receiver": receiver_name,
                        "receiver_id": c_name,
                        # What kind of act it was, not merely that it was
                        # diplomatic -- which is all this column could say
                        # before the action was recorded on the message.
                        "type": diplomacy_messages.message_category(msg),
                        "message": diplomacy_messages.conversation_message_text(msg, c_name, map_screen.world.nation_data),
                        "system_notice": is_system,
                        "parameters": msg.get("parameters"),
                        "llm": bool(msg.get("llm")),
                        "forwarded": diplomacy_messages.is_forwarded(msg),
                        "forwarded_by": queries.get_country_display_name(
                            msg.get("forwarded_by", ""), map_screen.world.nation_data),
                        "forwarded_at": msg.get("forwarded_at", ""),
                        "original_sender": queries.get_country_display_name(
                            msg.get("original_sender", ""), map_screen.world.nation_data),
                        "original_receiver": queries.get_country_display_name(
                            msg.get("original_receiver", ""), map_screen.world.nation_data),
                        "original_receiver_id": msg.get("original_receiver", ""),
                        "original_date": msg.get("original_date", ""),
                    })

    all_msgs.sort(key=lambda m: m["date_sort"], reverse=True)

    columns = [
        TableColumn("date", "Date", 130, fmt=display_date, sort_key=lambda r: r["date_sort"]),
        TableColumn("sender", "Sender", 120),
        TableColumn("receiver", "Receiver", 120),
        TableColumn("type", "Type", 100),
        TableColumn("message", "Message", 700, align="left", fmt=lambda v: text_utils.truncate_chars(v, 90)),
    ]
    hint = "Orange = LLM generated, Green = forwarded."

    # The column has to truncate -- there is no width at which some message
    # does not overflow -- so a row opens the whole thing instead.
    def open_message(row):
        body = row.get("message", "")

        # The sent copies are dropped above, so the surviving copy is always
        # the recipient's -- the terms read from their side, named rather than
        # called "You", since the reader is neither party. A forwarded treaty
        # still describes the original recipient's side, not the last relay.
        terms_subject = row.get("receiver_id", "They")
        if row.get("forwarded"):
            terms_subject = row.get("original_receiver_id", terms_subject)
        terms = diplomacy_messages.describe_trade(row.get("parameters"),
                                                  subject=terms_subject)
        if terms:
            body = f"{body}\n\nTerms:\n" + "\n".join(terms)

        marks = [row.get("date", ""), row.get("type", "")]
        if not row.get("system_notice"):
            marks.append("written by the model" if row.get("llm") else "standard response")
        if row.get("forwarded"):
            body = (
                ">> AUTHENTIC FORWARDED MESSAGE\n"
                f"Originally sent by {row.get('original_sender', 'Unknown')} to "
                f"{row.get('original_receiver', 'Unknown')} on "
                f"{row.get('original_date', 'Unknown')}\n"
                f"Forwarded by {row.get('forwarded_by', 'Unknown')} on "
                f"{row.get('forwarded_at', 'Unknown')}\n\n" + body
            )
            marks.append(f"forwarded by {row.get('forwarded_by', 'Unknown')}")
        _launch(map_screen, TextDetailScreen(
            map_screen,
            f"{row.get('sender', '?')} to {row.get('receiver', '?')}",
            body,
            subtitle="   |   ".join(m for m in marks if m)))

    def tint(row):
        if row.get("llm"):
            return MESSAGE_LLM_ROW_COLOR
        if row.get("forwarded"):
            return MESSAGE_FORWARDED_ROW_COLOR
        return None

    _launch_table(map_screen, f"Global Messages Overview  ({hint})", columns, all_msgs,
                  empty_message="No messages have been sent yet.",
                  on_row_click=open_message, row_tint=tint)

def open_map_research_editor(map_screen):
    """Opens a native screen to edit research for countries currently existing on the map."""
    _launch_editor_screen(map_screen, "Research_List_Screen", needs_countries=True)

def select_unit_brush(map_screen):
    """Opens a selection window for unit types and sets mode to UNIT.

    Units of families that the map's defaults disable stay in the list, disabled.
    """
    # The default library lists every unit. The map's active library omits disabled families.
    complete_library = queries.get_unit_library()
    active_library = queries.get_unit_library(map_screen)
    items = ["None", "Convoy", "Transfer", "----------"] + queries.unit_picker_items(
        complete_library, complete_library, context=map_screen)
    _select_brush(map_screen, "UNIT", "brush_unit", items,
                  "Select Unit", "Select Unit to Place:",
                  is_enabled=lambda item: not isinstance(item, tuple) or item[1] in active_library)

def open_convoy_converter(map_screen, province):
    """Opens a native screen to select which units on a tile should be converted to convoys/trucks."""
    units = province.get("units", [])
    if not units:
        map_screen.show_feedback("No units in this province to convert.")
        return

    _launch_editor_screen(map_screen, "Convoy_Converter_Screen", province)

def open_unit_transfer(map_screen, province):
    """Opens a native screen to give selected units on a tile to another country."""
    if not province.get("units"):
        map_screen.show_feedback("No units in this province to transfer.")
        return

    _launch_editor_screen(map_screen, "Unit_Transfer_Screen", province)

def select_resource_brush(map_screen):
    """Opens a native screen for picking a resource type and amount to paint."""
    _launch_editor_screen(map_screen, "Resource_Brush_Screen")

def open_diplomacy_editor(map_screen):
    """Opens a native screen to edit global relations, factions and puppets."""
    _launch_editor_screen(map_screen, "Diplomacy_Editor_Screen", needs_countries=True)


def open_bulk_editor(map_screen):
    """Open bulk setup tools only for an idle local editor."""
    if queries.can_bulk_edit_map(map_screen):
        _launch_editor_screen(map_screen, "Bulk_Edit_Screen")


def confirm_editor_data_refresh(map_screen):
    """Confirm the editor button without changing programmatic data refreshes."""
    if not queries.can_bulk_edit_map(map_screen):
        return

    def confirmed(ok):
        if ok and queries.can_bulk_edit_map(map_screen):
            map_screen.refresh_nation_data()
    dialogs.ask_yes_no(
        "Refresh Data",
        "Refresh country and unit data from the current libraries?\n"
        "This resets custom country names, adjectives, leaders, colors, flags, and portraits.\n"
        "Unit statistics are synchronized with the active unit library.", confirmed)

def open_personality_editor(map_screen):
    """Opens a native screen to set what each AI nation is like."""
    _launch_editor_screen(map_screen, "Personality_List_Screen", needs_countries=True)

def open_politics_editor(map_screen):
    """Open the starting politics picker for the map editor or spectator."""
    _launch_editor_screen(map_screen, "Politics_List_Screen", needs_countries=True)

def open_edited_countries(map_screen):
    """Opens a full-screen sortable table of countries with edited properties."""
    default_data = country_io.load_all_country_data()

    rows = []
    for c_id, current_data in map_screen.world.nation_data.items():
        if c_id in ["Unclaimed", "Ocean", "Lakes", "The Rot", "Spectator", "GLOBAL_EVENTS", "FACTION_WAR_MAPS"]:
            continue

        def_country = default_data.get(c_id, {})
        changes = {}

        # Tracking what differs from default
        c_name = current_data.get("name", c_id)
        d_name = def_country.get("name", c_id)
        if c_name != d_name: changes["name"] = c_name

        c_leader = current_data.get("leader_name", "")
        d_leader = def_country.get("leader_name", "")
        if c_leader != d_leader: changes["leader_name"] = c_leader

        c_title = current_data.get("leader_title", "")
        d_title = def_country.get("leader_title", "")
        if c_title != d_title: changes["leader_title"] = c_title

        c_flag = current_data.get("flag_data", "DEFAULT")
        if c_flag != "DEFAULT": changes["flag"] = "CUSTOM"

        c_port = current_data.get("portrait_data", "DEFAULT")
        if c_port != "DEFAULT": changes["portrait"] = "CUSTOM"

        if changes:
            rows.append({
                "id": c_id,
                "name": changes.get("name", "-"),
                "leader_name": changes.get("leader_name", "-"),
                "leader_title": changes.get("leader_title", "-"),
                "flag": changes.get("flag", "-"),
                "portrait": changes.get("portrait", "-"),
            })

    columns = [
        TableColumn("id", "ID", 150, align="left"),
        TableColumn("name", "Name", 150),
        TableColumn("leader_name", "Leader Name", 150),
        TableColumn("leader_title", "Leader Title", 150),
        TableColumn("flag", "Flag", 100),
        TableColumn("portrait", "Portrait", 100),
    ]

    _launch_table(map_screen, "Edited Countries Overview", columns, rows,
                  empty_message="No countries have been edited yet.")


def open_clear_menu(map_screen):
    """Opens a native screen to clear items from the map based on various criteria."""
    _launch_editor_screen(map_screen, "Clear_Map_Screen")

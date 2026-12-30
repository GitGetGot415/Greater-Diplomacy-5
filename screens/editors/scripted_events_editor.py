"""Native pygame port of the tkinter Scripted Events Editor.

The structure of the original is kept intact: a main window with nations down
the left and that nation's events on the right, an event window holding a
scrolling stack of conditional rows above a stack of action rows, plus the
Variables editor and the Help popup it opened.

Where the original used a ttk.Combobox, a row here shows the current value on a
button that opens the shared modal list picker -- the same thing a dropdown
does, using the picker every other converted tool already uses.
"""
import re
import pygame
import data.constants as c
from ui.background_styles import EDITOR_PANEL_STYLES
from data import queries
from ui.dialogs import pickers, province_picker, scenario_rule_editor
from map_logic.system32.time_handler import TimeHandler
from map_logic import scenario_options, scenario_rules
from map_logic.ai.scripted_events import ACTIONS, CONDITIONS, CHAIN_OPS, NUMERIC_OPS, TURN_OPS
from map_logic.diplomacy import global_rules
from ui.rendering.font_manager import fonts
from ui import dialogs
from ui.bars import ui_bars
from ui.widgets import ui_elements
from ui.navigation.modal_screen import ModalScreen
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button, TextField, make_back_button, make_info_button

from ui.navigation import screen_runner


# ==========================================
# OPTION LISTS
# ==========================================

# Longest condition/action summary shown on an event row before ellipsising.
SUMMARY_MAX_CHARS = 40

RECEIVED_ACTIONS = ["WAR_DECLARATION", "JOIN_WARS", "CALL_TO_ARMS", "CREATE_FACTION",
                    "FACTION_INVITE", "JOIN_FACTION_REQ", "TRADE", "CEASEFIRE",
                    "REQ_MILITARY_ACCESS", "SEND_MILITARY_ATTACHE", "SEND_VOLUNTEERS"]
TRIGGER_TYPES = ["AI Only", "Player Only", "Both"]

CONDITION_FIELDS = {
    "country": (["=="], "(Target Country ID, comma separated)"),
    "countries": (["=="], "(Target Country IDs, comma separated)"),
    "country_or_self": (["=="], "(Target Country ID, or blank for self)"),
    "count": (NUMERIC_OPS, "(This country's count)"),
    "random": (TURN_OPS, ""),
    "received_action": (RECEIVED_ACTIONS, "(Sender Country ID)"),
    "none": (["=="], ""),
    "compare_countries": (["==", "!="], "(Target Country IDs, comma separated)"),
    "compare_tiles": (["==", "!="], ""),
}


def _province_count(ids):
    count = len(set(ids))
    return f"{count} {'province' if count == 1 else 'provinces'}"


def _rule_items(definitions):
    return [(rule.label, key) if isinstance(rule, scenario_options.Rule) else key
            for key, rule in definitions.items()]


def _option_text(world, rule, parameters):
    try:
        scenario_options.validate_parameters(rule, parameters)
    except ValueError:
        return "Set Options"
    return scenario_options.describe_parameters(world, rule, parameters)

VAR_TYPES = ["int", "double", "string"]

HELP_TEXT = "\n".join((
    """ === EVENT TYPE ===
- AI Only: Event fires only if this country is controlled by an AI
- Player Only: Event fires only if this country is controlled by a player
- Both: Event fires if this country is controlled by either an AI or a player""", "", "=== CONDITIONALS ===",
    *("- " + entry.help_text for entry in CONDITIONS.values() if not isinstance(entry, scenario_options.Rule) and entry.help_text),
    "", "=== ACTIONS ===",
    *("- " + entry.help_text for entry in ACTIONS.values() if not isinstance(entry, scenario_options.Rule) and entry.help_text),
    "", """The AI Msg Checkbox means that you can allow the ai to generate custom text for that message
It will fallback to whatever you manually entered if the llm ai is turned off or otherwise fails""",
))

VARIABLES_HELP_TEXT = """Variables hold values that every country's scripted events share. Events check them with the Variable condition and change them with the Set Variable action.

Each variable has a unique name, a type, and a starting value:
- int: a whole number. Decimals are dropped.
- double: a number that can have decimals.
- string: text.

Variable conditions:
- int and double variables can be compared with ==, !=, >, <, >=, and <=.
- string variables can only be compared with == and !=.

Set Variable actions:
- int and double variables can be set, added to, subtracted from, multiplied, or divided. Dividing by 0 leaves the value unchanged.
- string variables can only be set.

Buttons:
- Add: creates a variable from the fields.
- Update: saves the fields to the selected variable. Renaming it also renames it in every event that uses it. Changing a number type to string changes its conditions to == and its actions to Set. Changing string to a number type resets values that are not numbers to 0. The editor asks first when events use the variable.
- Delete: removes the variable and every event that uses it. The editor asks first when events use the variable.
- Move Up and Move Down: change the order of the list."""

GLOBAL_RULES_HELP_TEXT = """Global rules stop one action. Each rule reads "<country> may never <rule> <target>". Some rules have no target.

Until Turn or Date:
- Blank: the rule never ends.
- A turn number or a date (YYYY-MM-DD): the rule ends on that turn or date.

Strength:
- Strong: binds every country, including human players.
- Decent: binds only AI countries. An AI country never proposes, declares, or accepts what the rule forbids. A human player still can.
- Weak: an AI country never proposes or declares what the rule forbids, but it may still accept it when another country proposes it.

Bypass Scripted Events?:
- On: scripted events cannot break the rule. Each event follows the rule's strength, as the country it belongs to.
- Off: scripted events can break the rule.

Only While at Peace?:
- On: the rule stops while the country is at war.

Rules only apply while scripted events are enabled in scenario settings.

- Declare War On: also covers joining a war against the target through Call to Arms or Join Wars.
- Make Peace With: covers any ceasefire or peace treaty that would end their war, including one a faction leader signs for its members.
- Be In Faction With: covers faction invitations, join requests, and new factions. Subjects that follow a joining country count.
- Join Any Faction Without: the country can only join a faction that the target is in, or start one with the target.
- Guarantee Independence Of: covers guaranteeing the target.
- Trade With: covers trade offers.
- Grant Military Access To: covers the target getting military access.
- Declare Any War: also covers joining any war through Call to Arms or Join Wars.
- Send Volunteers: covers new offers. Volunteers that already left stay.
- Move Units: covers moves and flights.
- Disband Units, Recruit Units: cover new orders.
Make Peace With, Be In Faction With, and Trade With work in both directions. The other rules work in one direction.

Rules do not stop map editor setup or spectator controls. A country that becomes a subject still joins its new master's faction, and a guarantee can still pull a country into a war."""


UNTIL_ERROR = "Use a turn number or YYYY-MM-DD, or -YYYY-MM-DD for BC. In GD5 every month has 30 days."


# ==========================================
# SHARED CHROME
# ==========================================

class _ModalScreen(ModalScreen):
    """The shared modal chrome from ui/navigation/modal_screen.py in this editor's panel style."""
    PANEL_STYLE = EDITOR_PANEL_STYLES["scripted_events"]


def _run(screen):
    return screen_runner.run_screen(screen)


# ==========================================
# HELP POPUP
# ==========================================

class _HelpScreen(_ModalScreen):
    PANEL_SIZE = (1020, 660)
    LINE_H = 20

    def __init__(self, game_state):
        super().__init__(game_state, "Scripted Events Help")
        p = self.panel_rect
        self.body_top = p.y + 56
        self.view_h = p.bottom - 70 - self.body_top

        font = fonts.get("normal")
        self.lines = []
        for raw in HELP_TEXT.split("\n"):
            self.lines.extend(text_utils.wrap_text(raw, font, p.width - 2 * self.PAD - 30) or [""])
        self.refresh_ui()

    def refresh_ui(self):
        p = self.panel_rect
        self.elements = [Button(p.centerx - 50, p.bottom - 56, "small", "red", "Close", self.exit_screen, sound_kind="back")]
        # Nothing is clickable in the body, so the text drives the scroll limit alone.
        self.scroll.limit = min(0, self.view_h - len(self.lines) * self.LINE_H)

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def draw_body(self, surface):
        p = self.panel_rect
        font = fonts.get("normal")
        clip_rect = pygame.Rect(p.x + 4, self.body_top, p.width - 8, self.view_h)
        self.draw_scrolling_lines(
            surface, self.lines, font, p.x + self.PAD, self.body_top, self.view_h, self.LINE_H, clip_rect,
            lambda line: c.COLOR_GOLD_HIGHLIGHT if line.strip().startswith("===") else (220, 220, 220))
        self.draw_list_scrollbar(surface, p.right - 26, self.body_top, self.view_h)


# ==========================================
# VARIABLES EDITOR
# ==========================================

class _VariablesScreen(_ModalScreen):
    PANEL_SIZE = (960, 580)
    LIST_W = 400
    HELP_Y = 12

    def __init__(self, game_state, map_ref):
        super().__init__(game_state, "Variables Editor")
        self.map_ref = map_ref
        self.selected = None

        p = self.panel_rect
        self.list_x = p.x + self.PAD
        self.list_top = p.y + 82
        self.list_view_h = p.bottom - 20 - self.list_top

        self.form_x = self.list_x + self.LIST_W + 24
        self.name_field = TextField(self.form_x, p.y + 104, 380, 36)
        self.value_field = TextField(self.form_x, p.y + 236, 380, 36)
        self.var_type = "int"
        self.name_field.text = ""
        self.value_field.text = "0"

        self.refresh_ui()

    @property
    def variables(self):
        return self.map_ref.world.script_variables

    @property
    def listening_for(self):
        return self.name_field.active or self.value_field.active

    # -- selection ------------------------------------------------------ #

    def select(self, index):
        self.selected = index
        v = self.variables[index]
        self.name_field.text = str(v["name"])
        self.var_type = v["type"]
        self.value_field.text = str(v["value"])
        self.name_field.active = self.value_field.active = False
        self.refresh_ui()

    # -- usage ---------------------------------------------------------- #

    def _usage(self, var_name):
        """Every (nation, event) pair that reads or writes this variable."""
        usage = []
        for nat, ndata in self.map_ref.world.nation_data.items():
            for ev in ndata.get("scripted_events", []):
                used = any(cond.get("type") == "Variable" and cond.get("variable") == var_name
                           for cond in ev.get("conditions", []))
                used = used or any(a.get("type") == "Set Variable" and a.get("target") == var_name
                                   for a in ev.get("actions", []))
                if used:
                    usage.append((nat, ev))
        return usage

    @staticmethod
    def _nations_used(usage):
        return list({u[0] for u in usage})

    # -- actions -------------------------------------------------------- #

    def add_var(self):
        name = self.name_field.text.strip()
        if not name:
            return
        if any(v["name"] == name for v in self.variables):
            dialogs.show_error("Variables Editor", "Variable name must be unique.")
            return
        self.variables.append({"name": name, "type": self.var_type, "value": self.value_field.text})
        self.refresh_ui()

    def update_var(self):
        if self.selected is None or self.selected >= len(self.variables):
            return
        idx = self.selected
        old = self.variables[idx]
        new_name = self.name_field.text.strip()
        new_type = self.var_type
        if not new_name:
            return

        if old["name"] != new_name:
            for i, v in enumerate(self.variables):
                if v["name"] == new_name and i != idx:
                    dialogs.show_error("Variables Editor", "Variable name must be unique.")
                    return

        usage = self._usage(old["name"])

        def _finish_rename_and_save():
            if old["name"] != new_name and usage:
                for _nat, ev in usage:
                    for cond in ev.get("conditions", []):
                        if cond.get("type") == "Variable" and cond.get("variable") == old["name"]:
                            cond["variable"] = new_name
                    for a in ev.get("actions", []):
                        if a.get("type") == "Set Variable" and a.get("target") == old["name"]:
                            a["target"] = new_name

            self.variables[idx] = {"name": new_name, "type": new_type, "value": self.value_field.text}
            self.refresh_ui()

        def _coerce_to_string(ok):
            if not ok:
                return
            for _nat, ev in usage:
                for cond in ev.get("conditions", []):
                    if cond.get("type") == "Variable" and cond.get("variable") == old["name"]:
                        if cond.get("operator") not in scenario_rules.TEXT_COMPARISON_OPERATORS:
                            cond["operator"] = "=="
                for a in ev.get("actions", []):
                    if a.get("type") == "Set Variable" and a.get("target") == old["name"]:
                        if a.get("unit_type") != "Set":
                            a["unit_type"] = "Set"
            _finish_rename_and_save()

        def _coerce_to_numeric(ok):
            if not ok:
                return
            for _nat, ev in usage:
                for cond in ev.get("conditions", []):
                    if cond.get("type") == "Variable" and cond.get("variable") == old["name"]:
                        try:
                            float(cond.get("value", "0"))
                        except ValueError:
                            cond["value"] = "0"
                for a in ev.get("actions", []):
                    if a.get("type") == "Set Variable" and a.get("target") == old["name"]:
                        try:
                            float(a.get("message", "0"))
                        except ValueError:
                            a["message"] = "0"
            _finish_rename_and_save()

        if old["type"] in ("int", "double") and new_type == "string" and usage:
            msg = (f"Changing to string will force all non-equals conditionals to '==' and "
                   f"non-set actions to 'Set'.\nCountries using: {', '.join(self._nations_used(usage))}\n"
                   f"Events affected: {len(usage)}\nProceed?")
            dialogs.ask_yes_no("Variables Editor", msg, _coerce_to_string)
            return

        if old["type"] == "string" and new_type in ("int", "double") and usage:
            msg = (f"Changing to int/double will reset non-numerical condition/action values to '0'.\n"
                   f"Countries using: {', '.join(self._nations_used(usage))}\n"
                   f"Events affected: {len(usage)}\nProceed?")
            dialogs.ask_yes_no("Variables Editor", msg, _coerce_to_numeric)
            return

        _finish_rename_and_save()

    def delete_var(self):
        if self.selected is None or self.selected >= len(self.variables):
            return
        idx = self.selected
        var = self.variables[idx]
        usage = self._usage(var["name"])

        def _finish():
            self.variables.pop(idx)
            self.selected = None
            self.refresh_ui()

        if usage:
            msg = (f"Deleting this variable will delete {len(usage)} events across countries: "
                   f"{', '.join(self._nations_used(usage))}.\nProceed?")

            def on_confirm(ok):
                if not ok:
                    return
                for nat, ev in usage:
                    if ev in self.map_ref.world.nation_data[nat].get("scripted_events", []):
                        self.map_ref.world.nation_data[nat]["scripted_events"].remove(ev)
                _finish()

            dialogs.ask_yes_no("Variables Editor", msg, on_confirm)
            return

        _finish()

    def _move(self, delta):
        if self.selected is None:
            return
        idx = self.selected
        new_idx = idx + delta
        if 0 <= new_idx < len(self.variables):
            self.variables.insert(new_idx, self.variables.pop(idx))
            self.selected = new_idx
            self.refresh_ui()

    # -- rendering ------------------------------------------------------ #

    def show_help(self):
        dialogs.show_info("Variables", VARIABLES_HELP_TEXT, align="left")

    def refresh_ui(self):
        p = self.panel_rect
        info_w = c.SIZES["scenario_setting_info"][0]
        self.elements = [
            Button(p.x + self.PAD, p.bottom - 56, "small", "red", "Close", self.exit_screen, sound_kind="back"),
            make_info_button(p.right - self.PAD - info_w, p.y + self.HELP_Y, self.show_help),
        ]

        self.pane("vars").content_rect = pygame.Rect(self.list_x, self.list_top, self.LIST_W, self.list_view_h)
        self.scroll.content_rect = self.pane("vars").content_rect
        for i, y in self.pane_rows("vars", len(self.variables), self.list_top, self.list_view_h, row_h=30):
            v = self.variables[i]
            btn = self.button(self.list_x, y, self.LIST_W - 24, "blue",
                              text_utils.truncate_chars(f"{v['name']} ({v['type']}) = {v['value']}", 40),
                              lambda idx=i: self.select(idx), sound_kind="select_sub_category")
            btn.is_selected = i == self.selected
            btn.is_scrollable = True
            btn.click_guard = self.pane("vars").guard
            self.elements.append(btn)

        self.elements += [self.name_field, self.value_field]
        self.elements.append(self.combo(self.form_x, p.y + 170, 380, self.var_type, VAR_TYPES,
                                        "Variable Type", lambda v: self._assign("var_type", v)))

        row_y = p.y + 300
        for i, (label, color, cb) in enumerate((("Add", "blue", self.add_var),
                                                ("Update", "orange", self.update_var),
                                                ("Delete", "red", self.delete_var))):
            self.elements.append(self.button(self.form_x + i * 128, row_y, 120, color, label, cb))

        self.elements.append(self.button(self.form_x, row_y + 44, 184, "light_blue", "Move Up ^",
                                         lambda: self._move(-1)))
        self.elements.append(self.button(self.form_x + 192, row_y + 44, 184, "light_blue", "Move Down v",
                                         lambda: self._move(1)))

    def additional_events(self, event):
        self.route_pane_scroll(event, {"vars": pygame.Rect(self.list_x, self.list_top,
                                                      self.LIST_W, self.list_view_h)})

    def draw_body(self, surface):
        p = self.panel_rect
        self.label(surface, "Variables:", (self.list_x, self.list_top - 20))
        self.label(surface, "Name:", (self.form_x, p.y + 84))
        self.label(surface, "Type:", (self.form_x, p.y + 150))
        self.label(surface, "Starting Value:", (self.form_x, p.y + 216))

        if not self.variables:
            self.label(surface, "No variables yet.", (self.list_x + 4, self.list_top + 6), c.UI_TEXT_MUTED)

        self.draw_list_scrollbar(surface, self.list_x + self.LIST_W - 18, self.list_top,
                                 self.list_view_h, scroll=self.pane("vars"))


# ==========================================
# GLOBAL RULES EDITOR
# ==========================================

class _GlobalRulesScreen(_ModalScreen):
    """Rules for the whole game or until a set time, such as "German Reich may never make peace with Soviet Union".

    map_logic/diplomacy/global_rules.py owns their meaning and enforcement.
    """
    PANEL_SIZE = (1240, 580)
    LIST_W = 760
    FORM_W = 400
    ROW_H = 30
    # Each form field is a label with its picker 20px below it.
    FORM_TOP = 84
    FORM_STEP = 66
    # The Bypass Scripted Events? toggle labels itself, so the buttons sit this far below its top.
    TOGGLE_TO_BUTTONS = 50
    HELP_Y = 12

    def __init__(self, game_state, map_ref):
        super().__init__(game_state, "Global Rules")
        self.map_ref = map_ref
        self.selected = None
        self.country = ""
        self.rule_type = global_rules.RULE_TYPES[0]
        self.target = ""
        self.strength = global_rules.STRONG
        self.bypass_scripted_events = True
        self.peace_only = False

        nation_data = map_ref.world.nation_data
        # Unlike event targets, rules can name countries that do not exist yet,
        # such as a country released partway through the game.
        country_ids = sorted((cid for cid in nation_data if cid not in c.UNPLAYABLE_NATIONS),
                             key=lambda cid: queries.get_country_display_name(cid, nation_data).lower())
        self.country_items = queries.country_picker_items(country_ids, nation_data)

        p = self.panel_rect
        self.list_x = p.x + self.PAD
        self.list_top = p.y + 82
        self.list_view_h = p.bottom - 20 - self.list_top
        self.form_x = self.list_x + self.LIST_W + 24
        self.until_field = TextField(self.form_x, self._field_y(4) + 20, self.FORM_W, 36)
        self.refresh_ui()

    @property
    def rules(self):
        return self.map_ref.world.global_rules

    @property
    def listening_for(self):
        return self.until_field.active

    def select(self, index):
        self.selected = index
        rule = self.rules[index]
        self.country, self.rule_type, self.target = rule["country"], rule["rule"], rule["target"]
        self.strength = rule["strength"]
        self.bypass_scripted_events = rule["bypass_scripted_events"]
        self.peace_only = rule.get("peace_only", False)
        self.until_field.text = scenario_options.until_text(rule["until"]) if "until" in rule else ""
        self.until_field.active = False
        self.refresh_ui()

    def _rule_from_form(self, replacing=None):
        """The rule that the form describes, or None after an error message."""
        names_target = self.rule_type not in global_rules.COUNTRY_RULES
        target = self.target if names_target else ""
        if not self.country or (names_target and not target):
            dialogs.show_error("Global Rules", "Choose both countries." if names_target else "Choose a country.")
            return None
        if self.country == target:
            dialogs.show_error("Global Rules", "A rule needs two different countries.")
            return None
        others = [rule for rule in self.rules if rule is not replacing]
        if global_rules.find_rule(others, self.rule_type, self.country, target):
            dialogs.show_error("Global Rules", "That rule already exists.")
            return None
        rule = {"country": self.country, "rule": self.rule_type, "target": target, "strength": self.strength,
                "bypass_scripted_events": self.bypass_scripted_events or self.rule_type in global_rules.UNIT_RULES}
        if not names_target:
            rule["peace_only"] = self.peace_only
        if self.until_field.text.strip():
            until = scenario_options.parse_until(self.until_field.text)
            if until is None:
                dialogs.show_error("Global Rules", UNTIL_ERROR)
                return None
            rule["until"] = until
        return rule

    def add_rule(self):
        rule = self._rule_from_form()
        if rule is not None:
            self.rules.append(rule)
            self.select(len(self.rules) - 1)

    def update_rule(self):
        if self.selected is None or self.selected >= len(self.rules):
            return
        rule = self._rule_from_form(replacing=self.rules[self.selected])
        if rule is not None:
            self.rules[self.selected] = rule
            self.select(self.selected)

    def delete_rule(self):
        if self.selected is None or self.selected >= len(self.rules):
            return
        self.rules.pop(self.selected)
        self.selected = None
        self.refresh_ui()

    def _country_combo(self, y, attr, title):
        country = getattr(self, attr)
        name = queries.get_country_display_name(country, self.map_ref.world.nation_data) if country else "-"
        return self.combo(self.form_x, y, self.FORM_W, country, self.country_items, title,
                          lambda v: self._assign(attr, v), display_value=name)

    def _field_y(self, index):
        """The top of form field `index`'s label, as a screen y."""
        return self.panel_rect.y + self.FORM_TOP + index * self.FORM_STEP

    def show_help(self):
        dialogs.show_info("Global Rules", GLOBAL_RULES_HELP_TEXT, align="left")

    def refresh_ui(self):
        p = self.panel_rect
        info_w = c.SIZES["scenario_setting_info"][0]
        self.elements = [
            Button(self.form_x, p.bottom - 56, "small", "red", "Close", self.exit_screen, sound_kind="back"),
            make_info_button(p.right - self.PAD - info_w, p.y + self.HELP_Y, self.show_help),
        ]

        self.pane("rules").content_rect = pygame.Rect(self.list_x, self.list_top, self.LIST_W, self.list_view_h)
        self.scroll.content_rect = self.pane("rules").content_rect
        row_w = self.LIST_W - 24
        for i, y in self.pane_rows("rules", len(self.rules), self.list_top, self.list_view_h, row_h=self.ROW_H):
            rule = self.rules[i]
            tags = rule["strength"] if rule["bypass_scripted_events"] else f"{rule['strength']}, Events Can Break"
            text = f"[{tags}] {global_rules.describe(rule, self.map_ref.world.nation_data)}"
            btn = self.button(self.list_x, y, row_w, "blue", text_utils.truncate_chars(text, row_w // 8),
                              lambda idx=i: self.select(idx), sound_kind="select_sub_category")
            btn.is_selected = i == self.selected
            btn.is_scrollable = True
            btn.click_guard = self.pane("rules").guard
            self.elements.append(btn)

        picker_y = [self._field_y(i) + 20 for i in range(4)]
        toggle_y = self._field_y(5)
        buttons_y = toggle_y + self.TOGGLE_TO_BUTTONS
        self.elements += [
            self._country_combo(picker_y[0], "country", "Country"),
            self.combo(self.form_x, picker_y[1], self.FORM_W, self.rule_type, global_rules.RULE_TYPES,
                       "Rule", lambda v: self._assign("rule_type", v)),
            self.toggle(self.form_x, picker_y[2], self.FORM_W, self.peace_only, "Only While at Peace?",
                        lambda: self._assign("peace_only", not self.peace_only))
            if self.rule_type in global_rules.COUNTRY_RULES else
            self._country_combo(picker_y[2], "target", "Target Country"),
            self.combo(self.form_x, picker_y[3], self.FORM_W, self.strength, global_rules.STRENGTHS,
                       "Strength", lambda v: self._assign("strength", v)),
            self.until_field,
            self.button(self.form_x, buttons_y, 120, "blue", "Add", self.add_rule),
        ]
        if self.rule_type not in global_rules.UNIT_RULES:
            self.elements.append(self.toggle(
                self.form_x, toggle_y, self.FORM_W, self.bypass_scripted_events, "Bypass Scripted Events?",
                lambda: self._assign("bypass_scripted_events", not self.bypass_scripted_events)))
        for x, color, text, callback in ((128, "blue", "Update", self.update_rule), (256, "red", "Delete", self.delete_rule)):
            btn = self.button(self.form_x + x, buttons_y, 120, color, text, callback)
            btn.apply_state(enabled=self.selected is not None, color=color)
            self.elements.append(btn)

    def additional_events(self, event):
        self.route_pane_scroll(event, {"rules": self.pane("rules").content_rect})

    def draw_body(self, surface):
        self.label(surface, "Rules:", (self.list_x, self.list_top - 20))
        for i, text in enumerate(("Country:", "May Never:", "Target Country:", "Strength:", "Until Turn or Date (blank = never ends):")):
            if text == "Target Country:" and self.rule_type in global_rules.COUNTRY_RULES:
                continue
            self.label(surface, text, (self.form_x, self._field_y(i)))
        self.draw_list_scrollbar(surface, self.list_x + self.LIST_W - 18, self.list_top,
                                 self.list_view_h, scroll=self.pane("rules"))


# ==========================================
# AI WAR WAIT EDITOR
# ==========================================

class _AIWarWaitScreen(_ModalScreen):
    """The first turn or date on which AI countries may declare war, for all countries or for one.

    map_logic/scenario_options.py owns the meaning of WorldState.ai_war_waits.
    """
    PANEL_SIZE = (960, 580)
    LIST_W = 460
    FORM_W = 380
    ROW_H = 30

    def __init__(self, game_state, map_ref):
        super().__init__(game_state, "AI War Wait")
        self.map_ref = map_ref
        self.country = scenario_options.ALL_COUNTRIES

        nation_data = map_ref.world.nation_data
        # Like global rules, a wait can name a country that does not exist yet.
        country_ids = sorted((cid for cid in nation_data if cid not in c.UNPLAYABLE_NATIONS),
                             key=lambda cid: queries.get_country_display_name(cid, nation_data).lower())
        self.country_items = [("All Countries", scenario_options.ALL_COUNTRIES),
                              *queries.country_picker_items(country_ids, nation_data)]

        p = self.panel_rect
        self.list_x = p.x + self.PAD
        self.list_top = p.y + 82
        self.list_view_h = p.bottom - 20 - self.list_top
        self.form_x = self.list_x + self.LIST_W + 24
        self.until_field = TextField(self.form_x, p.y + 170, self.FORM_W, 36)
        self.select(self.country)

    @property
    def waits(self):
        return self.map_ref.world.ai_war_waits

    @property
    def listening_for(self):
        return self.until_field.active

    def _country_name(self, country):
        if country == scenario_options.ALL_COUNTRIES:
            return "All Countries"
        return queries.get_country_display_name(country, self.map_ref.world.nation_data)

    def select(self, country):
        self.country = country
        self.until_field.text = scenario_options.until_text(self.waits[country]) if country in self.waits else ""
        self.until_field.active = False
        self.refresh_ui()

    def set_wait(self):
        until = scenario_options.parse_until(self.until_field.text)
        if until is None:
            dialogs.show_error("AI War Wait", UNTIL_ERROR)
            return
        self.waits[self.country] = until
        self.select(self.country)

    def delete_wait(self):
        self.waits.pop(self.country, None)
        self.select(self.country)

    def refresh_ui(self):
        p = self.panel_rect
        self.elements = [Button(self.form_x, p.bottom - 56, "small", "red", "Close", self.exit_screen, sound_kind="back")]

        self.pane("waits").content_rect = pygame.Rect(self.list_x, self.list_top, self.LIST_W, self.list_view_h)
        self.scroll.content_rect = self.pane("waits").content_rect
        row_w = self.LIST_W - 24
        countries = sorted(self.waits, key=lambda country: (country != scenario_options.ALL_COUNTRIES, self._country_name(country).lower()))
        for i, y in self.pane_rows("waits", len(countries), self.list_top, self.list_view_h, row_h=self.ROW_H):
            country, until = countries[i], self.waits[countries[i]]
            text = f"{self._country_name(country)}: {scenario_options.until_label(until)}"
            btn = self.button(self.list_x, y, row_w, "blue", text_utils.truncate_chars(text, row_w // 9),
                              lambda cid=country: self.select(cid), sound_kind="select_sub_category")
            btn.is_selected = country == self.country
            btn.is_scrollable = True
            btn.click_guard = self.pane("waits").guard
            self.elements.append(btn)

        delete_btn = self.button(self.form_x + 128, p.y + 224, 120, "red", "Delete", self.delete_wait)
        delete_btn.apply_state(enabled=self.country in self.waits, color="red")
        self.elements += [
            self.combo(self.form_x, p.y + 104, self.FORM_W, self.country, self.country_items, "Country", self.select,
                       display_value=self._country_name(self.country)),
            self.until_field,
            self.button(self.form_x, p.y + 224, 120, "blue", "Set", self.set_wait),
            delete_btn,
        ]

    def additional_events(self, event):
        self.route_pane_scroll(event, {"waits": self.pane("waits").content_rect})

    def draw_body(self, surface):
        p = self.panel_rect
        self.label(surface, "No War Declarations Before:", (self.list_x, self.list_top - 20))
        self.label(surface, "Country:", (self.form_x, p.y + 84))
        self.label(surface, "Turn or Date (YYYY-MM-DD):", (self.form_x, p.y + 150))
        if not self.waits:
            self.label(surface, "No waits yet.", (self.list_x + 4, self.list_top + 6), c.UI_TEXT_MUTED)
        self.draw_list_scrollbar(surface, self.list_x + self.LIST_W - 18, self.list_top,
                                 self.list_view_h, scroll=self.pane("waits"))


# ==========================================
# EVENT WINDOW
# ==========================================

class _CondRow:
    """One conditional, holding a live TextField for its value."""
    def __init__(self, data=None):
        data = data or {}
        self.chain = data.get("chain", "AND")
        self.type = data.get("type", "Turn Number")
        self.variable = data.get("variable", "")
        self.operator = data.get("operator", "==")
        self.parameters = data.get("rule_parameters")
        self.field = TextField(0, 0, 140, 28, str(data.get("value", "")))

    def to_dict(self):
        definition = CONDITIONS.get(self.type)
        if isinstance(definition, scenario_options.Rule):
            return {"chain": self.chain, "type": self.type, "rule_parameters": self.parameters}
        return {"chain": self.chain, "type": self.type, "variable": self.variable,
                "operator": self.operator, "value": self.field.text}


class _ActRow:
    """One action. `field` is the single message store the original kept in msg_var:
    the color string and the image base64 live in it too, and the entry is simply
    not shown for the action types that write it through a picker instead."""
    def __init__(self, data=None):
        data = data or {}
        self.type = data.get("type", "Declare War")
        self.target = data.get("target", "None")
        self.unit_type = data.get("unit_type") or queries.get_unit_for_family_year(
            queries.get_unit_library(), "Infantry Type", c.DEFAULT_EQUIPMENT_YEAR)
        self.ai_generate = bool(data.get("ai_generate", False))
        self.send_up_to = bool(data.get("send_up_to", False))
        self.parameters = data.get("rule_parameters")
        self.field = TextField(0, 0, 220, 28, str(data.get("message", "")))

    def to_dict(self):
        definition = ACTIONS.get(self.type)
        if isinstance(definition, scenario_options.Rule):
            return {"type": self.type, "rule_parameters": self.parameters}
        return {"type": self.type, "target": self.target, "unit_type": self.unit_type,
                "message": self.field.text, "ai_generate": self.ai_generate,
                "send_up_to": self.send_up_to}


class _EventEditScreen(_ModalScreen):
    LIST_VIEW_H = 204
    #: The condition and action types that a new row can use.
    CONDITION_TYPES = CONDITIONS
    ACTION_TYPES = ACTIONS
    #: Set it to a pick_technology function of scenario_rule_editor.edit_fields to replace the Research screen.
    pick_technology = None

    def __init__(self, game_state, map_ref, target, event_idx=None):
        super().__init__(game_state, "")
        self.map_ref = map_ref
        self.target = target
        self.event_idx = event_idx
        self.saved = False
        self.title = self.event_title()
        event_data = self.stored_event()

        conds_data = event_data.get("conditions") or [{"chain": "AND", "type": "Turn Number",
                                                       "operator": "==", "value": ""}]
        acts_data = event_data.get("actions", [])

        self.conds = [_CondRow(d) for d in conds_data]
        self.acts = [_ActRow(d) for d in acts_data]
        self.fire_once = event_data.get("fire_once", True)
        self.trigger_type = event_data.get("trigger_type", "AI Only")

        world = map_ref.world
        country_ids = sorted(queries.get_living_nations(world.map_data))
        self.country_items = [("None", "None"), *queries.country_picker_items(country_ids, world.nation_data)]
        self.country_labels = {country: label for label, country in self.country_items}
        # The default library lists every unit. The world's active library omits disabled families,
        # which the Spawn Unit picker lists as disabled.
        self.unit_library = queries.get_unit_library()
        self.unit_types = list(self.unit_library)
        self.enabled_unit_types = set(queries.get_unit_library(map_ref))

        p = self.panel_rect
        self.list_x = p.x + self.PAD
        self.cond_top = p.y + 126
        self.act_top = p.y + 362
        self.btn_col_x = p.right - self.PAD - 100
        self._previews = []

        self.refresh_ui()

    @property
    def listening_for(self):
        return any(r.field.active for r in self.conds) or any(r.field.active for r in self.acts)

    # -- the event's place in the map ------------------------------------ #

    def event_title(self):
        verb = "Edit" if self.event_idx is not None else "Add"
        return f"{verb} Event: {queries.get_country_display_name(self.target, self.map_ref.world.nation_data)}"

    def stored_event(self):
        """The event to edit, or an empty one."""
        if self.event_idx is None:
            return {}
        return self.map_ref.world.nation_data[self.target]["scripted_events"][self.event_idx]

    def store_event(self, event):
        events = self.map_ref.world.nation_data.setdefault(self.target, {}).setdefault("scripted_events", [])
        if self.event_idx is not None:
            events[self.event_idx] = event
        else:
            events.append(event)

    # -- condition semantics -------------------------------------------- #

    def _date_string(self, turns_str):
        """The in-game date(s) a turn number lands on, as the original showed in grey."""
        nums = re.findall(r'\d+', turns_str)
        if not nums:
            return ""
        tm = self.map_ref.world.time_manager
        dpt = self.map_ref.world.scenario_settings.get("base_days_per_turn", c.DEFAULT_DAYS_PER_TURN)
        out = []
        for num in nums[:2]:  # Max 2 for BETWEEN intervals
            temp_time = TimeHandler(start_year=tm.year)
            temp_time.day = tm.day
            temp_time.month_index = tm.month_index
            temp_time.process_time(int(num) * dpt)
            out.append(temp_time.get_date_string())
        return " / ".join(out)

    def cond_options(self, row):
        """Return operators and the hint for the selected field."""
        definition = CONDITIONS.get(row.type)
        field = definition.field if definition else "country"
        if field == "variable":
            record = scenario_rules.script_variable(self.map_ref.world, row.variable)
            return scenario_rules.variable_operators(record), ""
        if field == "turn":
            dates = self._date_string(row.field.text)
            return TURN_OPS, f"({dates})" if dates else ""
        return CONDITION_FIELDS[field]

    # -- row edits ------------------------------------------------------ #

    def _set(self, row, attr, value):
        if attr == "type" and row.type != value:
            definition = (CONDITIONS if row in self.conds else ACTIONS).get(value)
            # A rule without options needs no visit to the option pickers.
            row.parameters = {} if isinstance(definition, scenario_options.Rule) and not definition.fields else None
            row.field.active = False
            if value == "Variable" and row.operator in scenario_rules.RANGE_OPERATORS:
                row.operator = "=="
        setattr(row, attr, value)
        self.refresh_ui()

    def _option_button(self, row, rule, x, y):
        label = _option_text(self.map_ref.world, rule, row.parameters)
        button = self.button(x, y, 430, "light_blue", label, lambda: self._edit_option(row, rule))
        button.fit_text = button.fit_single_line = True
        return button

    def _edit_option(self, row, rule):
        def redraw():
            surface = pygame.display.get_surface()
            if surface is not None:
                self.draw(surface)

        def choose(title, prompt, items, select, back, *, is_enabled=None):
            scenario_rule_editor.choose_option(self, title, prompt, items, select, back, redraw=redraw, is_enabled=is_enabled)

        scenario_rule_editor.edit_fields(
            self.map_ref, self.target, rule, row.parameters if isinstance(row.parameters, dict) else {},
            lambda parameters: self._set(row, "parameters", parameters), redraw, choose=choose, redraw=redraw,
            pick_technology=self.pick_technology)

    def _province_button(self, row, x, y, width, *, include_water=False, condition=False):
        initial = queries.parse_province_ids(row.field.text, digits_only=not condition)
        label = f"Pick on Map ({len(set(initial))})" if initial else "Pick on Map"

        def picked(ids):
            if ids is not None and ids != initial:
                row.field.text = ", ".join(map(str, ids))
                self.refresh_ui()

        def open_picker():
            row.field.active = False
            province_picker.pick_provinces(self.map_ref, picked, initial_ids=initial,
                                           multiple=True, include_water=include_water)

        return self.button(x, y, width, "light_blue", label, open_picker)

    def _move_row(self, rows, row, delta, pin_first):
        idx = rows.index(row)
        new_idx = idx + delta
        # The primary IF condition is pinned to the top, as in the original.
        low = 1 if pin_first else 0
        if idx >= low and low <= new_idx < len(rows):
            rows.insert(new_idx, rows.pop(idx))
            self.refresh_ui()

    def _remove_row(self, rows, row):
        rows.remove(row)
        self.refresh_ui()

    def add_condition(self):
        self.conds.append(_CondRow())
        self.refresh_ui()

    def add_action(self):
        self.acts.append(_ActRow())
        self.refresh_ui()

    # -- action pickers ------------------------------------------------- #

    def pick_color(self, row):
        try:
            initial = tuple(int(v) for v in row.field.text.split(","))[:3]
        except ValueError:
            initial = ()
        if len(initial) != 3:
            initial = (150, 150, 150)
        def on_chosen(chosen):
            if chosen:
                row.field.text = f"{int(chosen[0])},{int(chosen[1])},{int(chosen[2])}"
            self.refresh_ui()

        pickers.ask_color(self.map_screen, "Choose color", initial, on_chosen)

    def pick_image(self, row):
        def on_picked(path):
            if path:
                try:
                    img = pygame.image.load(path).convert_alpha()
                    size = c.PORTRAIT_SIZE if ACTIONS[row.type].field == "portrait" else c.FLAG_SIZE
                    row.field.text = queries.encode_surf_to_b64(pygame.transform.scale(img, size))
                except (pygame.error, OSError) as e:
                    dialogs.show_error("Scripted Events", f"Could not load image: {e}")
            self.refresh_ui()

        pickers.open_file_browser(self.map_screen, "Select Image", c.ASSETS_DIR,
                                  extensions=[".png", ".jpg", ".jpeg", ".bmp"], on_result=on_picked)

    # -- saving --------------------------------------------------------- #

    def save_event(self):
        for rows, definitions in ((self.conds, CONDITIONS), (self.acts, ACTIONS)):
            for row in rows:
                definition = definitions.get(row.type)
                if isinstance(definition, scenario_options.Rule):
                    try:
                        scenario_options.validate_parameters(definition, row.parameters)
                    except ValueError as error:
                        dialogs.show_error("Event Options", str(error))
                        return
        self.store_event({
            "conditions": [r.to_dict() for r in self.conds],
            "actions": [r.to_dict() for r in self.acts],
            "fire_once": self.fire_once,
            "trigger_type": self.trigger_type,
        })
        self.saved = True
        self.exit_screen()

    # -- layout --------------------------------------------------------- #

    def _row_controls(self, rows, row, index, y, pin_first):
        """The ^ / v / X column every row carries on its right-hand end."""
        out = []
        if pin_first and index == 0:
            return out
        out.append(self.button(self.btn_col_x, y + 2, 30, "light_blue", "^",
                               lambda: self._move_row(rows, row, -1, pin_first), preset="tiny_square"))
        out.append(self.button(self.btn_col_x + 34, y + 2, 30, "light_blue", "v",
                               lambda: self._move_row(rows, row, 1, pin_first), preset="tiny_square"))
        out.append(self.button(self.btn_col_x + 68, y + 2, 30, "red", "X",
                               lambda: self._remove_row(rows, row), preset="tiny_square"))
        return out

    def _build_cond_row(self, row, index, y):
        els = []
        x = self.list_x
        if index == 0:
            els.append(self.button(x, y + 2, 76, "grey", "IF", lambda: None))
            els[-1].apply_state(enabled=False)
        else:
            els.append(self.combo(x, y + 2, 76, row.chain, CHAIN_OPS, "Chain",
                                  lambda v: self._set(row, "chain", v), color="orange"))
        x += 82

        definition = CONDITIONS.get(row.type)
        els.append(self.combo(x, y + 2, 200, row.type, _rule_items(self.CONDITION_TYPES), "Condition Type",
                              lambda v: self._set(row, "type", v),
                              display_value=definition.label if isinstance(definition, scenario_options.Rule) else None))
        x += 206

        if isinstance(definition, scenario_options.Rule):
            els.append(self._option_button(row, definition, x, y + 2))
            return els + self._row_controls(self.conds, row, index, y, pin_first=True)

        is_variable = definition and definition.field == "variable"
        if is_variable:
            els.append(self.combo(x, y + 2, 170, row.variable or "-",
                                  scenario_rules.script_variable_names(self.map_ref.world), "Variable",
                                  lambda v: self._set(row, "variable", v)))
            x += 176

        ops, hint = self.cond_options(row)
        # Keep an existing unsupported variable range until the maker replaces it.
        if row.operator not in ops and not (is_variable and row.operator in scenario_rules.RANGE_OPERATORS):
            row.operator = ops[0]
        els.append(self.combo(x, y + 2, 155, row.operator, ops, "Operator",
                              lambda v: self._set(row, "operator", v)))
        x += 161

        if definition and definition.field == "compare_tiles":
            els.append(self._province_button(row, x, y + 2, row.field.rect.width, include_water=True, condition=True))
        else:
            row.field.rect.topleft = (x, y + 3)
            els.append(row.field)
            self._hints.append((hint, x + 146, y))
        els += self._row_controls(self.conds, row, index, y, pin_first=True)
        return els

    def _build_act_row(self, row, index, y):
        definition = ACTIONS.get(row.type)
        els = [self.combo(self.list_x, y + 2, 200, row.type, _rule_items(self.ACTION_TYPES), "Action Type",
                          lambda v: self._set(row, "type", v),
                          display_value=definition.label if isinstance(definition, scenario_options.Rule) else None)]
        x = self.list_x + 206
        if isinstance(definition, scenario_options.Rule):
            els.append(self._option_button(row, definition, x, y + 2))
            return els + self._row_controls(self.acts, row, index, y, pin_first=False)
        field = definition.field if definition else "message"

        def target_combo(options=None, title="Target"):
            nonlocal x
            display_value = None
            if options is None:
                options = self.country_items
                display_value = self.country_labels.get(row.target, row.target)
            els.append(self.combo(x, y + 2, 180, row.target, options, title,
                                  lambda v: self._set(row, "target", v), display_value=display_value))
            x += 186

        def message_field():
            nonlocal x
            row.field.rect.topleft = (x, y + 3)
            els.append(row.field)
            x += 226

        def province_field(*, include_water=False):
            nonlocal x
            els.append(self._province_button(row, x, y + 2, row.field.rect.width, include_water=include_water))
            x += 226

        def flag_toggle(text):
            nonlocal x
            toggle = self.toggle(x, y + 2, 160, row.ai_generate, text,
                                 lambda: self._set(row, "ai_generate", not row.ai_generate))
            toggle.text = ui_elements.checkbox_label(text, row.ai_generate)
            toggle.fit_text = toggle.fit_single_line = True
            els.append(toggle)
            x += 166

        if field == "variable":
            world = self.map_ref.world
            target_combo(scenario_rules.script_variable_names(world), "Variable")
            modes = scenario_rules.variable_math_operators(scenario_rules.script_variable(world, row.target))
            if row.unit_type not in modes:
                row.unit_type = modes[0]
            els.append(self.combo(x, y + 2, 250, row.unit_type, modes, "Operation",
                                  lambda v: self._set(row, "unit_type", v)))
            x += 256
            message_field()
        elif field == "color":
            row.target = "None"
            els.append(self.button(x, y + 2, 130, "purple", "Pick Color", lambda: self.pick_color(row)))
            x += 136
            self._previews.append(("color", row.field.text, pygame.Rect(x, y + 3, 60, 28)))
            x += 66
        elif field in ("flag", "portrait"):
            row.target = "None"
            els.append(self.button(x, y + 2, 150, "purple", "Browse Image", lambda: self.pick_image(row)))
            x += 156
            kind = field
            self._previews.append((kind, row.field.text, pygame.Rect(x, y + 2, 46, 30)))
            x += 52
        elif field == "text":
            row.target = "None"
            message_field()
        elif field == "provinces":
            row.target = "None"
            province_field()
        elif field == "target":
            target_combo()
        elif field == "territory":
            target_combo()
            province_field(include_water=True)
            flag_toggle("Must Control")
        elif field in ("land_offer", "land_request"):
            target_combo()
            province_field()
            if field == "land_request":
                flag_toggle("Vassalize Them")
        elif field == "unit":
            target_combo()
            # unit_type doubles as the Set Variable operation, so a row switched over
            # from that can arrive holding "Add"/"Set"; snap it back to a real unit.
            if row.unit_type not in self.unit_types and self.unit_types:
                row.unit_type = next((name for name in self.unit_types if name in self.enabled_unit_types),
                                     self.unit_types[0])
            els.append(self.combo(x, y + 2, 250, row.unit_type,
                                  queries.unit_picker_items(self.unit_types, self.unit_library, context=self.map_ref),
                                  "Unit Type", lambda v: self._set(row, "unit_type", v),
                                  display_value=queries.get_unit_display_name(row.unit_type, self.unit_library,
                                                                              context=self.map_ref),
                                  is_enabled=lambda item: item[1] in self.enabled_unit_types))
            x += 256
            province_field(include_water=True)
            flag_toggle("Must Control")
        elif field == "volunteers":
            target_combo()
            message_field()
            els.append(self.toggle(x, y + 2, 200, row.send_up_to, "Use Available Capacity",
                                   lambda: self._set(row, "send_up_to", not row.send_up_to)))
        else:
            target_combo()
            message_field()
            flag_toggle("AI Msg")

        els += self._row_controls(self.acts, row, index, y, pin_first=False)
        return els

    def refresh_ui(self):
        p = self.panel_rect
        self._hints = []
        self._previews = []

        self.elements = [
            self.toggle(p.x + self.PAD, p.y + 56, 380, self.fire_once, "Single-Time Event (Fire Only Once)",
                        lambda: self._assign("fire_once", not self.fire_once)),
            self.combo(p.x + 410, p.y + 56, 240, f"Trigger: {self.trigger_type}", TRIGGER_TYPES,
                       "Trigger Type", lambda v: self._assign("trigger_type", v)),
            self.button(p.right - self.PAD - 170, p.y + 56, 170, "blue", "Help / Info", self.show_help),
        ]

        self.pane("conds").content_rect = pygame.Rect(self.list_x, self.cond_top, self.panel_rect.width - 40, self.LIST_VIEW_H)
        self.pane("acts").content_rect = pygame.Rect(self.list_x, self.act_top, self.panel_rect.width - 40, self.LIST_VIEW_H)

        for i, y in self.pane_rows("conds", len(self.conds), self.cond_top, self.LIST_VIEW_H):
            for element in self._build_cond_row(self.conds[i], i, y):
                self.add_pane_row("conds", element)

        for i, y in self.pane_rows("acts", len(self.acts), self.act_top, self.LIST_VIEW_H):
            for element in self._build_act_row(self.acts[i], i, y):
                self.add_pane_row("acts", element)

        btn_y = p.bottom - 62
        self.elements += [
            self.button(p.x + self.PAD, btn_y, 200, "blue", "Add Conditional", self.add_condition, preset="medium"),
            self.button(p.x + self.PAD + 210, btn_y, 200, "purple", "Add Action", self.add_action, preset="medium"),
            self.button(p.x + self.PAD + 430, btn_y, 200, "green", "Save Event", self.save_event, preset="medium"),
            self.button(p.right - self.PAD - 120, btn_y, 120, "red", "Cancel", self.exit_screen, preset="medium", sound_kind="back"),
        ]

    def show_help(self):
        _run(_HelpScreen(self.map_screen))
        self.refresh_ui()

    def pane_rects(self):
        return {name: self.pane(name).content_rect for name in ("conds", "acts")}

    def additional_events(self, event):
        self.route_pane_scroll(event)

    def draw_elements(self, surface):
        self.draw_panes(surface)

    def draw_body(self, surface):
        p = self.panel_rect
        self.label(surface, "Conditionals:", (self.list_x, self.cond_top - 20), preset="normal")
        self.label(surface, "Actions:", (self.list_x, self.act_top - 20), preset="normal")

        for band_top in (self.cond_top, self.act_top):
            ui_elements.draw_pixel_background(
                surface, pygame.Rect(p.x + 8, band_top - 4, p.width - 16, self.LIST_VIEW_H + 8),
                EDITOR_PANEL_STYLES["scripted_event_lists"])

        small = fonts.get("small")
        with ui_bars.clip_scroll_region(surface, self.pane("conds").content_rect):
            for hint, x, y in self._hints:
                if hint:
                    surface.blit(small.render(hint, True, (150, 150, 165)),
                                 (x, y + self.ROW_HEIGHT // 2 - 8))

        with ui_bars.clip_scroll_region(surface, self.pane("acts").content_rect):
            for kind, payload, rect in self._previews:
                self._draw_preview(surface, kind, payload, rect)

        if not self.acts:
            self.label(surface, "No actions yet -- add one below.",
                       (self.list_x + 4, self.act_top + 8), c.UI_TEXT_MUTED)

        self.draw_list_scrollbar(surface, p.right - 26, self.cond_top, self.LIST_VIEW_H,
                                 scroll=self.pane("conds"))
        self.draw_list_scrollbar(surface, p.right - 26, self.act_top, self.LIST_VIEW_H,
                                 scroll=self.pane("acts"))

    def _draw_preview(self, surface, kind, payload, rect):
        """Swatch for Edit Color, thumbnail for Edit Flag/Portrait.

        The tkinter version had to round-trip the surface through a temp PNG to
        show it; pygame just blits it.
        """
        if kind == "color":
            try:
                color = tuple(int(v) for v in payload.split(","))[:3]
            except (ValueError, AttributeError):
                color = (128, 128, 128)
            pygame.draw.rect(surface, color if len(color) == 3 else (128, 128, 128), rect)
            pygame.draw.rect(surface, c.COLOR_WHITE, rect, 1)
            return

        size = c.PORTRAIT_SIZE if kind == "portrait" else c.FLAG_SIZE
        try:
            surf = queries.decode_b64_to_surf(payload, size, is_portrait=(kind == "portrait"),
                                              country_name=self.target)
            scale = min(rect.width / surf.get_width(), rect.height / surf.get_height())
            thumb = pygame.transform.smoothscale(surf, (max(1, int(surf.get_width() * scale)),
                                                        max(1, int(surf.get_height() * scale))))
            surface.blit(thumb, thumb.get_rect(center=rect.center))
        except pygame.error:
            pygame.draw.rect(surface, (128, 128, 128), rect)
        pygame.draw.rect(surface, c.COLOR_WHITE, rect, 1)


# ==========================================
# MAIN EDITOR
# ==========================================

def condition_summaries(context, event):
    """One short text for each condition of an event. Each one after the first starts with its chain word."""
    summaries = []
    for index, condition in enumerate(event.get("conditions", [])):
        prefix = "" if index == 0 else f" {condition.get('chain', 'AND')} "
        definition = CONDITIONS.get(condition.get("type"))
        negation = "!= " if condition.get("operator") == "!=" else ""
        if isinstance(definition, scenario_options.Rule):
            text = _option_text(context.world, definition, condition.get("rule_parameters"))
        elif condition.get("type") == "Turn Number":
            text = f"Turn {condition.get('operator', '==')} {condition.get('value')}"
        elif condition.get("type") == "Variable":
            text = f"Var {condition.get('variable', '')} {condition.get('operator', '==')} {condition.get('value')}"
        elif definition and definition.field == "compare_tiles":
            text = f"{condition['type']} {negation}({_province_count(queries.parse_province_ids(condition.get('value', '')))})"
        else:
            text = f"{condition.get('type')} {negation}{condition.get('value')}"
        summaries.append(prefix + text)
    return summaries


def action_summaries(context, event):
    """One short text for each action of an event."""
    summaries = []
    for action in event.get("actions", []):
        kind, target = action.get("type"), action.get("target")
        definition = ACTIONS.get(kind)
        if isinstance(definition, scenario_options.Rule):
            text = _option_text(context.world, definition, action.get("rule_parameters"))
        elif kind == "Send Custom Message":
            text = f"MSG to '{target}'"
        elif definition and definition.edits_identity:
            text = f"{kind}: '{action.get('message')}'"
        elif definition and definition.field == "provinces":
            text = f"{kind} ({_province_count(queries.parse_province_ids(action.get('message', ''), digits_only=True))})"
        elif kind in ("Revoke All Claims", "Give Territory"):
            text = f"{kind} {'for' if kind == 'Revoke All Claims' else 'to'} '{target}'"
        elif kind == "Spawn Unit":
            text = f"Spawn {queries.get_unit_display_name(action.get('unit_type', 'Unit'), context=context)} for '{target}'"
        elif kind == "Set Variable":
            text = f"Set Var '{target}' {action.get('unit_type', '')} {action.get('message')}"
        else:
            text = f"{kind} '{target}'"
        summaries.append(text)
    return summaries


class Scripted_Events_Editor_Screen(_ModalScreen):
    NAT_W = 260
    # Left column, top to bottom, as offsets from the panel top: Back, Global Rules, AI War Wait,
    # the nation list, then Variables. The nation list fills the space between.
    BACK_Y = 16
    GLOBAL_RULES_Y = 62
    AI_WAR_WAIT_Y = 104
    NATIONS_TOP = 166
    VARIABLES_Y = 624
    VARIABLES_GAP = 12

    def __init__(self, map_ref):
        super().__init__(map_ref, "Scripted Events Editor")
        self.map_ref = map_ref
        self.countries = sorted(queries.get_living_nations(map_ref.world.map_data))
        self.target = None
        self.selected_event = None

        p = self.panel_rect
        self.nat_x = p.x + self.PAD
        self.nations_top = p.y + self.NATIONS_TOP
        self.nations_view_h = self.VARIABLES_Y - self.VARIABLES_GAP - self.NATIONS_TOP

        self.events_x = self.nat_x + self.NAT_W + 40
        self.events_top = p.y + 130
        self.events_view_h = 490

        self.refresh_ui()

    def _events(self):
        if not self.target:
            return []
        return self.map_ref.world.nation_data.get(self.target, {}).setdefault("scripted_events", [])

    # -- summaries ------------------------------------------------------ #

    def _event_summary(self, evt, index):
        """The one-line description the original listbox showed, verbatim."""
        full_cond_str = text_utils.truncate_chars("".join(condition_summaries(self.map_ref, evt)), SUMMARY_MAX_CHARS)

        act_str = text_utils.truncate_chars(f"Then {', '.join(action_summaries(self.map_ref, evt))}", SUMMARY_MAX_CHARS)

        once_str = " [Once]" if evt.get("fire_once", True) else " [Repeat]"
        return f"{index + 1}. If {full_cond_str} -> {act_str}{once_str}"

    # -- actions -------------------------------------------------------- #

    def select_nation(self, cid):
        self.target = cid
        self.selected_event = None
        self.pane("events").value = 0
        self.refresh_ui()

    def select_event(self, index):
        self.selected_event = index
        self.refresh_ui()

    def open_event(self, event_idx=None):
        if not self.target:
            dialogs.show_warning("Scripted Events Editor", "Select a country first.")
            return
        _run(_EventEditScreen(self.map_screen, self.map_ref, self.target, event_idx))
        self.refresh_ui()

    def edit_event(self):
        if self.selected_event is not None:
            self.open_event(self.selected_event)

    def remove_event(self):
        events = self._events()
        idx = self.selected_event
        if idx is None or not (0 <= idx < len(events)):
            return
        events.pop(idx)
        self.selected_event = None
        self.refresh_ui()

    def move_event(self, delta):
        events = self._events()
        idx = self.selected_event
        if idx is None:
            return
        new_idx = idx + delta
        if 0 <= new_idx < len(events):
            events.insert(new_idx, events.pop(idx))
            self.selected_event = new_idx
            self.refresh_ui()

    def open_variables(self):
        _run(_VariablesScreen(self.map_screen, self.map_ref))
        self.refresh_ui()

    def open_global_rules(self):
        _run(_GlobalRulesScreen(self.map_screen, self.map_ref))
        self.refresh_ui()

    def open_ai_war_wait(self):
        _run(_AIWarWaitScreen(self.map_screen, self.map_ref))
        self.refresh_ui()

    # -- rendering ------------------------------------------------------ #

    def refresh_ui(self):
        p = self.panel_rect
        self.elements = [
            make_back_button(self.exit_screen, pos=(self.nat_x, p.y + self.BACK_Y)),
            self.button(self.nat_x, p.y + self.GLOBAL_RULES_Y, self.NAT_W - 24, "green", "Global Rules",
                        self.open_global_rules),
            self.button(self.nat_x, p.y + self.AI_WAR_WAIT_Y, self.NAT_W - 24, "green", "AI War Wait",
                        self.open_ai_war_wait),
            self.button(self.nat_x, p.y + self.VARIABLES_Y, self.NAT_W - 24, "orange", "Variables",
                        self.open_variables),
        ]

        self.pane("nations").content_rect = pygame.Rect(self.nat_x, self.nations_top, self.NAT_W, self.nations_view_h)
        self.pane("events").content_rect = pygame.Rect(self.events_x, self.events_top,
                                           self.panel_rect.right - self.events_x, self.events_view_h)

        for i, y in self.pane_rows("nations", len(self.countries), self.nations_top,
                                 self.nations_view_h, row_h=30):
            cid = self.countries[i]
            color = "blue" if self.map_ref.world.nation_data.get(cid, {}).get("scripted_events") else "grey"
            btn = self.button(self.nat_x, y, self.NAT_W - 24, color, text_utils.truncate_chars(cid, 26),
                              lambda cc=cid: self.select_nation(cc), sound_kind="select_category")
            btn.is_selected = cid == self.target
            self.add_pane_row("nations", btn)

        events = self._events()
        row_w = p.right - self.PAD - self.events_x - 20
        for i, y in self.pane_rows("events", len(events), self.events_top, self.events_view_h):
            btn = self.button(self.events_x, y, row_w, "blue",
                              text_utils.truncate_chars(self._event_summary(events[i], i), row_w // 9),
                              lambda idx=i: self.select_event(idx), sound_kind="select_sub_category")
            btn.is_selected = i == self.selected_event
            self.add_pane_row("events", btn)

        btn_y = p.bottom - 62
        has_sel = self.selected_event is not None
        add_btn = self.button(self.events_x, btn_y, 200, "blue", "Add New Event",
                              lambda: self.open_event(None), preset="medium")
        self.elements.append(add_btn)

        for x_off, width, color, label, cb in ((210, 110, "orange", "Edit", self.edit_event),
                                                (330, 60, "light_blue", "^", lambda: self.move_event(-1)),
                                                (398, 60, "light_blue", "v", lambda: self.move_event(1))):
            btn = self.button(self.events_x + x_off, btn_y, width, color, label, cb, preset="medium")
            btn.apply_state(enabled=has_sel, color=color)
            self.elements.append(btn)

        remove_btn = self.button(p.right - self.PAD - 160, btn_y, 160, "red", "Remove",
                                 self.remove_event, preset="medium")
        remove_btn.apply_state(enabled=has_sel, color="red")
        self.elements.append(remove_btn)

    def pane_rects(self):
        return {name: self.pane(name).content_rect for name in ("nations", "events")}

    def additional_events(self, event):
        self.route_pane_scroll(event)

    def draw_elements(self, surface):
        self.draw_panes(surface)

    def draw_body(self, surface):
        p = self.panel_rect
        self.label(surface, "Countries:", (self.nat_x, self.nations_top - 20))
        pygame.draw.line(surface, (70, 70, 95), (self.events_x - 20, p.y + 46),
                         (self.events_x - 20, p.bottom - 16), 1)

        heading = "Select a country..." if not self.target else f"Events for: {self.target}"
        surface.blit(fonts.get("heading2").render(heading, True, c.COLOR_GOLD_HIGHLIGHT),
                     (self.events_x, p.y + 88))

        if self.target and not self._events():
            self.label(surface, "No events for this country yet.",
                       (self.events_x + 4, self.events_top + 8), c.UI_TEXT_MUTED)

        self.draw_list_scrollbar(surface, self.nat_x + self.NAT_W - 18, self.nations_top,
                                 self.nations_view_h, scroll=self.pane("nations"))
        self.draw_list_scrollbar(surface, p.right - 26, self.events_top, self.events_view_h,
                                 scroll=self.pane("events"))


def open_scripted_events_editor(map_screen):
    active_countries = queries.get_living_nations(map_screen.world.map_data)
    if not active_countries:
        map_screen.show_feedback("No active countries on the map.")
        return

    _run(Scripted_Events_Editor_Screen(map_screen))
    map_screen.hovered_province = None

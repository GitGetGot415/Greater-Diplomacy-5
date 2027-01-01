"""Native pygame replacements for the map editor's convoy/resource/clear
tkinter tool windows -- see screens/editors/__init__.py."""
import pygame
import data.constants as c
from ui.background_styles import EDITOR_PANEL_STYLES
from data import queries
from ui.dialogs import pickers
from ui.dialogs.list_select_screen import ListSelectScreen
from ui.navigation.screen import EditorOverlayScreen
from ui.navigation.screen_runner import _run_pygame_sub_screen
from ui.widgets.ui_elements import Button, TextField, checkbox_label, make_back_button, toggle_color
from ui import dialogs
from ui.rendering.font_manager import fonts

class _ProvinceUnitChecklistScreen(EditorOverlayScreen):
    """Shared checklist modal for toggling units on one province."""
    scroll_anywhere = True
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_CONFIRM
    PANEL_STYLE = EDITOR_PANEL_STYLES["convoy_converter"]
    CONFIRM_REQUIRES_SELECTION = False

    def __init__(self, map_screen, province):
        super().__init__(map_screen, pygame.Rect(0, 0, 560, c.SCREEN_HEIGHT - 160))
        self.province = province
        self.selected = self._initial_selected(province)
        self.refresh_ui()

    def _initial_selected(self, _province):
        return set()

    def toggle(self, idx):
        if idx in self.selected:
            self.selected.discard(idx)
        else:
            self.selected.add(idx)
        self.refresh_ui()

    def refresh_ui(self):
        p = self.panel_rect
        confirm = self._confirm_button(p)
        if self.CONFIRM_REQUIRES_SELECTION:
            confirm.disabled = not self.selected
        self.elements = [make_back_button(self.exit_screen, style="map"), confirm]

        units = self.province.get("units", [])
        row_top = p.y + 70
        view_h = p.height - 140
        row_x = p.x + 20
        row_w = p.width - 40
        cull_top, cull_bottom = p.y + 60, p.bottom - 70
        self.scroll.content_rect = pygame.Rect(p.x, cull_top, p.width, cull_bottom - cull_top)
        for i, y in self.layout_list_rows(len(units), 40, row_top, view_h=view_h,
                                          cull_top=cull_top, cull_bottom=cull_bottom):
            checked = i in self.selected
            label = checkbox_label(self._row_label(units[i]), checked)
            btn = Button(row_x, y, "list_row", toggle_color(checked), label, lambda ii=i: self.toggle(ii))
            btn.rect.width = row_w
            self.add_list_row(btn)

        self.list_view_h = view_h

    def draw_content(self, surface):
        p = self.panel_rect
        self.draw_panel(surface)
        self.draw_list_scrollbar(surface, p.right - 15, p.y + 70, self.list_view_h)


# ==========================================
# CONVOY / TRUCK CONVERTER
# ==========================================

class Convoy_Converter_Screen(_ProvinceUnitChecklistScreen):
    PANEL_TITLE = "Convert Units"

    def __init__(self, map_screen, province):
        self.unit_lib = queries.get_unit_library(map_screen)
        super().__init__(map_screen, province)

    def _initial_selected(self, province):
        return {i for i, unit in enumerate(province.get("units", [])) if queries.is_in_transport(unit)}

    def _confirm_button(self, p):
        return Button(self.centered_x("medium"), p.bottom - 55, "medium", "green", "Save Changes", self.save)

    def _row_label(self, unit):
        name = queries.get_base_unit_type(unit)
        is_naval = self.unit_lib.get(name, {}).get("naval_unit", False)
        suffix = "(Truck)" if is_naval else "(Convoy)"
        return f"{queries.get_unit_display_name(name, self.unit_lib)} {suffix}"

    def save(self):
        units = self.province.get("units", [])
        changes = [(unit, index in self.selected) for index, unit in enumerate(units)
                   if (index in self.selected) != queries.is_in_transport(unit)]
        if changes:
            queries.save_editor_state(self.map_screen)
        for unit, want in changes:
            if want:
                name = unit.get("type", "Unknown")
                is_naval = self.unit_lib.get(name, {}).get("naval_unit", False)
                target = "Truck" if is_naval else "Convoy"
                queries.load_transport(unit, target, context=self.map_screen)
            else:
                queries.revert_transport(unit, context=self.map_screen)

        if changes:
            self.map_screen.queue_editor_visual_refresh()
        self.map_screen.show_feedback("Unit transport status updated.")
        self.done = True


# ==========================================
# UNIT TRANSFER
# ==========================================

class Unit_Transfer_Screen(_ProvinceUnitChecklistScreen):
    """Pick units on one tile, then pick the country that receives them."""
    PANEL_TITLE = "Transfer Units"
    CONFIRM_REQUIRES_SELECTION = True

    def _confirm_button(self, p):
        return Button(self.centered_x("medium"), p.bottom - 55, "medium", "green", "Confirm", self.pick_country)

    def _row_label(self, unit):
        name = queries.get_unit_display_name(unit.get("type", "Unknown"), context=self.map_screen)
        owner = queries.get_country_display_name(unit.get("owner", "Unclaimed"), self.map_screen.world.nation_data)
        return f"{name} ({owner})"

    def pick_country(self):
        if not self.selected:
            return
        units = self.province.get("units", [])
        chosen = [units[i] for i in sorted(self.selected)]

        def picked(country_id):
            try:
                count = queries.transfer_editor_units(self.map_screen, chosen, country_id)
            except ValueError as error:
                dialogs.show_error("Transfer Units", str(error))
                return
            name = queries.get_country_display_name(country_id, self.map_screen.world.nation_data)
            noun = "unit" if count == 1 else "units"
            self.map_screen.show_feedback(f"Transferred {count} {noun} to {name}" if count else "No units changed.")
            self.done = True

        pickers.open_listbox_selector(self.map_screen, "Transfer Units", "Select the new owner:",
                                      queries.editor_unit_owner_choices(self.map_screen), picked)

# ==========================================
# RESOURCE BRUSH
# ==========================================

class Resource_Brush_Screen(EditorOverlayScreen):
    RESOURCE_TYPES = [*c.NATURAL_RESOURCE_OUTPUTS, "None"]
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_SPECIAL
    PANEL_STYLE = EDITOR_PANEL_STYLES["resource_brush"]
    PANEL_TITLE = "Resource Brush"

    def __init__(self, map_screen):
        super().__init__(map_screen, pygame.Rect(0, 0, 400, 300))
        self.selected_resource = map_screen.brush_resource_type
        self.amount_field = TextField(0, 0, 150, 40, map_screen.brush_resource_amount, numeric=True)
        self.refresh_ui()

    def refresh_ui(self):
        p = self.panel_rect
        self.amount_field.rect.topleft = (p.centerx - 75, p.y + 190)

        self.elements = [
            make_back_button(self.exit_screen, style="map"),
            Button(self.centered_x("medium"), p.y + 90, "medium", "blue", f"Resource: {self.selected_resource}", self.pick_resource),
            Button(p.centerx - 100, p.bottom - 55, "medium", "purple", "Confirm", self.confirm),
            self.amount_field,
        ]

    def pick_resource(self):
        pickers.open_attribute_picker(self, "selected_resource", "Select Resource Type",
                                      "Select a resource type:", self.RESOURCE_TYPES)

    def confirm(self):
        try:
            amt = int(self.amount_field.text)
        except ValueError:
            dialogs.show_error("Resource Brush", "Amount must be a whole number.")
            return

        self.map_screen.brush_resource_type = self.selected_resource
        self.map_screen.brush_resource_amount = amt
        self.map_screen.editor_mode = "RESOURCE"

        self.done = True

    def draw_content(self, surface):
        p = self.panel_rect
        self.draw_panel(surface)

        label = fonts.get("normal").render("Amount:", True, c.UI_TEXT_BRIGHT)
        surface.blit(label, label.get_rect(midright=(p.centerx - 85, p.y + 210)))

# ==========================================
# BULK MAP CHANGES
# ==========================================

class Bulk_Edit_Screen(EditorOverlayScreen):
    """Choose map-wide setup changes through shared editor rules."""
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_SPECIAL
    PANEL_STYLE = EDITOR_PANEL_STYLES["resource_brush"]
    PANEL_TITLE = "Bulk Edit Map"
    PANEL_WIDTH, PANEL_HEIGHT = 620, 400
    BUTTON_TOP, BUTTON_GAP = 90, 60
    RECRUITMENT_TITLE = "Add Recruitment Buildings to Factories"

    def __init__(self, map_screen):
        super().__init__(map_screen, pygame.Rect(0, 0, self.PANEL_WIDTH, self.PANEL_HEIGHT))
        self.refresh_ui()

    def refresh_ui(self):
        p = self.panel_rect
        self.elements = [make_back_button(self.exit_screen, style="map")]
        actions = (
            ("Set All Buildings", "grey", self.pick_buildings),
            (self.RECRUITMENT_TITLE, "blue", self.pick_recruitment_buildings),
            ("Set Army by Research Year", "green", self.pick_units),
            ("Reset All Diplomacy", "red", self.reset_diplomacy),
            ("Clear Map Items", "pink", self.open_clear_menu),
        )
        for row, (label, color, callback) in enumerate(actions):
            button = Button(p.x + 40, p.y + self.BUTTON_TOP + row * self.BUTTON_GAP,
                            "editor_ui", color, label, callback)
            button.rect.width = p.width - 80
            button.disabled = not queries.can_bulk_edit_map(self.map_screen)
            self.elements.append(button)

    def open_clear_menu(self):
        # Menus imports this screen through the editors package during startup.
        from screens.editors import menus

        if queries.can_bulk_edit_map(self.map_screen):
            menus.open_clear_menu(self.map_screen)

    def confirm_change(self, message, action, *, close_steps=(), on_decline=None):
        def confirmed(ok):
            if not ok:
                if on_decline is not None:
                    on_decline()
                return
            try:
                feedback = action()
            except ValueError as error:
                dialogs.show_error("Bulk Edit", str(error))
                return
            for step in close_steps:
                step.exit_screen()
            self.map_screen.show_feedback(feedback)
        dialogs.ask_yes_no("Bulk Edit Map", message, confirmed)

    def _open_step_picker(self, title, prompt, items, on_select):
        picker = ListSelectScreen(self, title, prompt, items, lambda value: on_select(value, picker), close_on_select=False)
        _run_pygame_sub_screen(self.map_screen, picker)

    def pick_buildings(self):
        items = [(label, group) for group, label in queries.EDITOR_BUILDING_GROUPS.items()]
        self._open_step_picker("Set All Buildings", "Select the building type to change:", items, self.pick_building_level)

    def pick_building_level(self, group, group_picker):
        label = queries.EDITOR_BUILDING_GROUPS[group]
        targets = queries.editor_building_targets(self.map_screen, group)
        if not targets:
            group_picker.exit_screen()
            self.map_screen.show_feedback(f"No {label.lower()} in the active building library.")
            return

        def selected(target, level_picker):
            self.confirm_change(
                f"Set all existing {label.lower()} to {target}?\n"
                f"Only provinces with existing {label.lower()} are changed.\n"
                "Other buildings stay unchanged. Map Undo can reverse this change.",
                lambda: f"Updated {queries.set_editor_buildings(self.map_screen, group, target)} {label.lower()}.",
                close_steps=(level_picker, group_picker))
        self._open_step_picker(f"Set All {label}", "Select the target building level:", targets, selected)

    def pick_recruitment_buildings(self):
        levels = queries.editor_recruitment_building_levels(self.map_screen)
        if not levels:
            self.map_screen.show_feedback("No recruitment buildings in the active building library.")
            return

        modes = {"same": "Same as Factory Level", "double": "2x Factory Level", "fixed": "Fixed Level"}

        def confirm(mode, label, close_steps, level=None):
            def apply():
                count = queries.add_editor_recruitment_buildings(self.map_screen, mode, level)
                noun = "building" if count == 1 else "buildings"
                return f"Added {count} recruitment {noun}."

            self.confirm_change(
                f"Add recruitment buildings to factories?\n"
                f"{label} (maximum level {max(levels)})\n"
                "Provinces with a recruitment building keep it.\n"
                "Use Map Undo to reverse this change.", apply, close_steps=close_steps)

        def selected(mode, mode_picker):
            if mode == "fixed":
                items = [(f"Level {level}", level) for level in sorted(levels)]
                self._open_step_picker("Fixed Recruitment Level", "Select a level:", items,
                                       lambda level, picker: confirm(mode, f"Fixed Level {level}", (picker, mode_picker), level))
            else:
                confirm(mode, modes[mode], (mode_picker,))

        self._open_step_picker("Add Recruitment Buildings", "Select how to set the level:",
                               [(label, mode) for mode, label in modes.items()], selected)

    def pick_units(self):
        prompt = ("Enter the research year. Each family uses its latest equipment available by that year.\n"
                  "Families with no equipment by that year stay unchanged.")

        def selected(value):
            if value is None:
                return

            def apply():
                changed, skipped = queries.set_editor_units(self.map_screen, "year", value)
                return f"Updated {changed} units. Skipped {skipped} units without matching equipment."

            def return_to_year():
                # Give the reopened prompt a background without the closed confirmation.
                self.draw(pygame.display.get_surface())
                ask_year(value)

            self.confirm_change(
                f"Set all placed army, naval, and air units to research year {value}?\n"
                "Unit families and HP percentages stay unchanged.\n"
                "Orders on changed units are cleared. Map Undo can reverse this change.", apply,
                on_decline=return_to_year)

        def ask_year(initial):
            dialogs.ask_integer("Set Army Equipment", prompt, selected, minvalue=1, initial=initial)

        ask_year(self.map_screen.world.time_manager.year)

    def reset_diplomacy(self):
        def apply():
            queries.reset_editor_diplomacy(self.map_screen)
            return "Diplomacy reset for all countries."
        self.confirm_change(
            "Reset wars, factions, puppets, agreements, and diplomatic requests for all countries?\n"
            "Volunteers and resources held for offers return home. Territory, cores, and message history stay unchanged.\n"
            "This clears Map Undo and Redo history. Save a copy first if you need the current setup.", apply)


class Clear_Map_Screen(EditorOverlayScreen):
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_DANGER
    PANEL_STYLE = EDITOR_PANEL_STYLES["clear_map"]
    PANEL_TITLE = "Clear Map Items"

    OPTIONS = [
        "all units", "all buildings", "all resources",
        "all units from (x) country", "all units from (x) country outside its land",
        "all buildings on (x) countries territory",
        "all resources on (x) countries territory", "all (x) units", "all (x) resources",
        "all (x) units from country (x)", "all (x) resources on (x) countries territory",
    ]
    RESOURCE_TYPES = list(c.NATURAL_RESOURCE_OUTPUTS)

    def __init__(self, map_screen):
        super().__init__(map_screen, pygame.Rect(0, 0, 600, 420))

        self.selected_option = self.OPTIONS[0]
        self.selected_country = ""
        self.selected_unit_type = ""
        self.selected_resource_type = ""

        # Unit owners are included so a country with units but no land can still be picked.
        existing_owners = {p.get("owner") for p in map_screen.world.map_data.values()}
        existing_unit_types = set()
        for prov in map_screen.world.map_data.values():
            for unit in prov.get("units", []):
                existing_owners.add(unit.get("owner"))
                if "type" in unit:
                    existing_unit_types.add(unit["type"])
        self.available_countries = sorted(n for n in existing_owners if n and n not in c.PAINTABLE_SPECIAL_OWNERS)
        self.available_unit_types = sorted(existing_unit_types)

        self.refresh_ui()

    def needs_country(self):
        return "country" in self.selected_option or "countries" in self.selected_option

    def needs_unit_type(self):
        return self.selected_option in ("all (x) units", "all (x) units from country (x)")

    def needs_resource_type(self):
        return self.selected_option in ("all (x) resources", "all (x) resources on (x) countries territory")

    def refresh_ui(self):
        p = self.panel_rect
        opt_btn = Button(p.x + 30, p.y + 90, "large", "blue", self.selected_option, self.pick_option)
        opt_btn.rect.width = p.width - 60

        self.elements = [
            make_back_button(self.exit_screen, style="map"),
            Button(self.centered_x("editor_ui"), p.bottom - 55, "editor_ui", "red", "Confirm Clear", self.confirm_clear),
            opt_btn,
        ]

        rows = []
        if self.needs_country():
            rows.append((f"Country: {self.selected_country or 'Select Country...'}", self.pick_country))
        if self.needs_unit_type():
            label = queries.get_unit_display_name(self.selected_unit_type, context=self.map_screen) or "Select Unit..."
            rows.append((f"Unit: {label}", self.pick_unit_type))
        if self.needs_resource_type():
            rows.append((f"Resource: {self.selected_resource_type or 'Select Resource...'}", self.pick_resource_type))
        for row, (text, callback) in enumerate(rows):
            btn = Button(p.x + 30, p.y + 190 + row * 60, "editor_ui", "orange", text, callback)
            btn.rect.width = p.width - 60
            self.elements.append(btn)

    def pick_option(self):
        pickers.open_attribute_picker(self, "selected_option", "Select What to Clear", "Select an option:", self.OPTIONS)

    def pick_country(self):
        pickers.open_attribute_picker(self, "selected_country", "Select Country", "Select a country:",
                                      queries.country_picker_items(self.available_countries,
                                                                   self.map_screen.world.nation_data))

    def pick_unit_type(self):
        pickers.open_attribute_picker(self, "selected_unit_type", "Select Unit Type", "Select a unit type:",
                                      queries.unit_picker_items(self.available_unit_types, context=self.map_screen))

    def pick_resource_type(self):
        pickers.open_attribute_picker(self, "selected_resource_type", "Select Resource", "Select a resource:",
                                      self.RESOURCE_TYPES)

    def confirm_clear(self):
        opt = self.selected_option
        c_val = self.selected_country
        u_val = self.selected_unit_type
        r_val = self.selected_resource_type

        if self.needs_country() and not c_val:
            dialogs.show_error("Clear Map Items", "Please select a country.")
            return
        if self.needs_unit_type() and not u_val:
            dialogs.show_error("Clear Map Items", "Please select a unit type.")
            return
        if self.needs_resource_type() and not r_val:
            dialogs.show_error("Clear Map Items", "Please select a resource type.")
            return

        msg = f"Are you sure you want to clear:\n{opt}"
        if c_val and self.needs_country(): msg += f"\nCountry: {c_val}"
        if u_val and self.needs_unit_type():
            msg += f"\nUnit: {queries.get_unit_display_name(u_val, context=self.map_screen)}"
        if r_val and self.needs_resource_type(): msg += f"\nResource: {r_val}"

        def on_confirm(ok):
            if not ok:
                return

            map_data = self.map_screen.world.map_data
            for prov_id, prov_data in map_data.items():
                owner = prov_data.get("owner", "Unclaimed")

                if "countries territory" in opt and owner != c_val:
                    continue

                if "units" in opt:
                    if opt in ("all units", "all units from (x) country"):
                        if opt == "all units from (x) country":
                            prov_data["units"] = [u for u in prov_data.get("units", []) if u.get("owner") != c_val]
                        else:
                            prov_data["units"] = []
                    elif opt == "all units from (x) country outside its land":
                        # Water tiles have no country owner, so ships at sea are kept.
                        if owner != c_val and owner not in c.WATER_COUNTRIES:
                            prov_data["units"] = [u for u in prov_data.get("units", []) if u.get("owner") != c_val]
                    elif opt == "all (x) units":
                        prov_data["units"] = [u for u in prov_data.get("units", []) if u.get("type") != u_val]
                    elif opt == "all (x) units from country (x)":
                        prov_data["units"] = [u for u in prov_data.get("units", [])
                                              if not (u.get("type") == u_val and u.get("owner") == c_val)]

                if "buildings" in opt:
                    prov_data["buildings"] = []

                if "resources" in opt:
                    if opt in ("all resources", "all resources on (x) countries territory"):
                        prov_data["resources"] = {}
                        if "resource" in prov_data:
                            del prov_data["resource"]
                    elif opt in ("all (x) resources", "all (x) resources on (x) countries territory"):
                        if isinstance(prov_data.get("resources"), dict) and r_val in prov_data["resources"]:
                            del prov_data["resources"][r_val]
                        if prov_data.get("resource", {}).get("type") == r_val:
                            del prov_data["resource"]

            self.map_screen.refresh_all_maps()
            self.map_screen.show_feedback("Map cleared according to criteria.")
            self.done = True

        dialogs.ask_yes_no("Clear Map Items", msg, on_confirm)

"""Native pygame replacements for the map editor's date and starting-economy
tkinter tool windows -- see screens/editors/__init__.py."""
import copy
import pygame
import data.constants as c
from ui.background_styles import EDITOR_PANEL_STYLES
from data import queries
from data.platform import IS_WEB
from ui.navigation import screen_runner
from ui.navigation.screen import EditorFormScreen, EditorOverlayScreen, NationListOverlayScreen
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button, TextField, make_back_button
from ui import dialogs
from ui.dialogs import pickers


class Editor_Metadata_Screen(EditorFormScreen):
    """Edit scenario information as a draft until Apply is selected."""
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_EDIT
    PANEL_STYLE = EDITOR_PANEL_STYLES["metadata"]
    PANEL_TITLE = "Metadata"
    PANEL_WIDTH, PANEL_HEIGHT = 780, 360
    FIELD_LEFT, FIELD_HEIGHT = 205, 40
    FIELD_CENTER_OFFSET = FIELD_LEFT - PANEL_WIDTH // 2
    DESCRIPTION_LABEL_CHARS = 72
    ACTION_LABEL = "Apply Metadata"
    ACTION_BUTTON_GAP = 10

    def __init__(self, map_screen):
        super().__init__(map_screen, pygame.Rect(0, 0, self.PANEL_WIDTH, self.PANEL_HEIGHT))
        metadata = queries.normalized_scenario_metadata(map_screen.world.scenario_metadata)
        self.interesting_countries = metadata.get("interesting_countries", [])
        self.description = metadata["description"]
        self.orig_name = map_screen.session.editor_scenario_name
        self.orig_author = metadata["author"]
        self.orig_description = self.description
        self.orig_interesting_countries = copy.deepcopy(self.interesting_countries)
        values = (("name", "Scenario Name:", self.orig_name),
                  ("author", "Author:", self.orig_author))
        self.fields = {key: TextField(0, 0, self.PANEL_WIDTH - self.FIELD_LEFT - 30,
                                     self.FIELD_HEIGHT, value, label=label)
                       for key, label, value in values}
        self.refresh_ui()

    def has_unsaved_changes(self):
        return (self.fields["name"].text != self.orig_name
                or self.fields["author"].text != self.orig_author
                or self.description != self.orig_description
                or self.interesting_countries != self.orig_interesting_countries)

    def exit_screen(self):
        if self.has_unsaved_changes():
            dialogs.ask_yes_no(
                "Unsaved Changes",
                "Your changes will not be saved unless you click Apply Metadata. Discard unsaved changes?",
                lambda confirmed: super(Editor_Metadata_Screen, self).exit_screen() if confirmed else None,
                yes_label="Discard", no_label="Cancel")
        else:
            super().exit_screen()

    def apply(self):
        try:
            queries.set_editor_metadata(self.map_screen, self.fields["name"].text,
                                        self.fields["author"].text, self.description,
                                        interesting_countries=self.interesting_countries)
        except ValueError as error:
            dialogs.show_error("Metadata", str(error))
            return
        self.map_screen.show_feedback("Scenario metadata updated. Save the map to write it to disk.")
        self.done = True

    def refresh_ui(self):
        super().refresh_ui()
        p = self.panel_rect
        description_label = text_utils.truncate_chars(self.description, self.DESCRIPTION_LABEL_CHARS) or "Set Description"
        self.description_button = Button(
            p.centerx + self.FIELD_CENTER_OFFSET, p.y + self.FIELD_TOP + len(self.fields) * self.FIELD_GAP,
            (self.PANEL_WIDTH - self.FIELD_LEFT - 30, self.FIELD_HEIGHT), "blue", description_label,
            self.edit_description)
        self.description_button.fit_text = True
        self.elements.append(self.description_button)
        action = self.action_button.rect
        countries_button = Button(action.left - c.SIZES["medium"][0] - self.ACTION_BUTTON_GAP, action.y,
                                  "medium", "blue", "Interesting Countries", self.open_interesting_countries)
        countries_button.fit_text = True
        countries_button.apply_state(enabled=queries.can_bulk_edit_map(self.map_screen), color="blue")
        self.elements.append(countries_button)
        export_button = Button(action.right + self.ACTION_BUTTON_GAP, action.y, "medium", "blue",
                               "Standalone Export", self.open_standalone_export)
        export_button.fit_text = True
        # The web build cannot write a game folder for players to run.
        export_button.apply_state(enabled=not IS_WEB, color="blue")

        self.elements.append(export_button)

    def draw_content(self, surface):
        super().draw_content(surface)
        label_surf = fonts.get("normal").render("Description:", True, c.UI_TEXT_BRIGHT)
        surface.blit(label_surf, label_surf.get_rect(
            midright=(self.description_button.rect.x - 10, self.description_button.rect.centery)))

    def edit_description(self):
        def answered(text):
            if text is not None:
                self.description = text
                self.refresh_ui()

        dialogs.ask_multiline_string("Scenario Description", self.fields["name"].text.strip(), answered,
                                     initial=self.description)

    def open_interesting_countries(self):
        if queries.can_bulk_edit_map(self.map_screen):
            screen_runner._run_pygame_sub_screen(
                self.map_screen, Editor_Interesting_Countries_Screen(self.map_screen, self.interesting_countries))

    def open_standalone_export(self):
        """Close this form and open the separate Standalone Export screen."""
        self.done = True
        self.map_screen.change_state("STANDALONE_EXPORT")


class Editor_Interesting_Countries_Screen(EditorOverlayScreen):
    """Edit the country list in the parent Metadata form's draft."""
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_EDIT
    PANEL_STYLE = EDITOR_PANEL_STYLES["metadata"]
    PANEL_TITLE = "Interesting Countries"
    PANEL_SIZE = (780, 460)
    PADDING = 20
    GAP = 10
    ADD_TOP = 64
    ADD_SIZE = (140, 36)
    LIST_GAP = 44
    ROW_HEIGHT = 42
    ROW_BUTTON_HEIGHT = 36
    RANK_WIDTH, NAME_WIDTH, DESCRIPTION_WIDTH, REMOVE_WIDTH = 80, 170, 350, 70
    DESCRIPTION_MAX_LENGTH = 600
    DESCRIPTION_LABEL_CHARS = 48
    RANK_LABELS = {"major": "Major", "minor": "Minor"}
    RANK_COLORS = {"major": "orange", "minor": "light_blue"}

    def __init__(self, map_screen, entries):
        super().__init__(map_screen, pygame.Rect((0, 0), self.PANEL_SIZE))
        self.entries = entries
        world = map_screen.world
        self.playable = queries.playable_start_countries(world.map_data, world.nation_data)
        self.refresh_ui()

    def available_countries(self):
        listed = {entry["country"] for entry in self.entries}
        return [country for country in self.playable if country not in listed]

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, style="map")]
        panel = self.panel_rect
        left, add_top = panel.left + self.PADDING, panel.top + self.ADD_TOP
        add_width, add_height = self.ADD_SIZE
        add_x = panel.right - self.PADDING - 2 * add_width - self.GAP
        available = bool(self.available_countries())
        for index, rank in enumerate(queries.INTERESTING_COUNTRY_RANKS):
            color = self.RANK_COLORS[rank]
            button = Button(add_x + index * (add_width + self.GAP), add_top, self.ADD_SIZE,
                            color, f"Add {self.RANK_LABELS[rank]}", lambda rank=rank: self.add_country(rank))
            button.apply_state(enabled=available, color=color)
            self.elements.append(button)

        name_x = left + self.RANK_WIDTH + self.GAP
        description_x = name_x + self.NAME_WIDTH + self.GAP
        remove_x = description_x + self.DESCRIPTION_WIDTH + self.GAP
        top = add_top + add_height + self.LIST_GAP
        bottom = panel.bottom - self.PADDING
        self.scroll.content_rect = pygame.Rect(left, top, remove_x + self.REMOVE_WIDTH - left, bottom - top)
        font = fonts.get("normal")
        self.column_labels = [(font.render(label, True, c.UI_TEXT_MUTED), (x, top - 25))
                              for label, x in (("Rank", left), ("Country", name_x), ("Description", description_x))]
        self.row_labels = []
        entries = queries.ordered_interesting_countries(self.entries)
        self.scroll.value = max(self.scroll.value, min(0, bottom - top - len(entries) * self.ROW_HEIGHT))
        for index, y in self.layout_list_rows(len(entries), self.ROW_HEIGHT, top, cull_top=top, cull_bottom=bottom):
            entry = entries[index]
            country, rank = entry["country"], entry["rank"]
            other_rank = "minor" if rank == "major" else "major"
            self.add_row_button(left, y, self.RANK_WIDTH, self.RANK_COLORS[rank], self.RANK_LABELS[rank],
                                lambda country=country, rank=other_rank: self.update_country(country, rank=rank))
            name = queries.get_country_display_name(country, self.map_screen.world.nation_data)
            label = font.render(text_utils.fit_text(name, font, self.NAME_WIDTH), True, c.UI_TEXT_MUTED)
            self.row_labels.append((label, label.get_rect(midleft=(name_x, y + self.ROW_BUTTON_HEIGHT // 2))))
            description = text_utils.truncate_chars(entry["description"], self.DESCRIPTION_LABEL_CHARS) or "Set Description"
            self.add_row_button(description_x, y, self.DESCRIPTION_WIDTH, "blue", description,
                                lambda country=country: self.edit_description(country))
            self.add_row_button(remove_x, y, self.REMOVE_WIDTH, "red", "Remove",
                                lambda country=country: self.remove_country(country))

    def add_row_button(self, x, y, width, color, label, callback):
        button = Button(x, y, (width, self.ROW_BUTTON_HEIGHT), color, label, callback)
        button.fit_text = True
        self.add_list_row(button)

    def draw_content(self, surface):
        super().draw_content(surface)
        surface.blits(self.column_labels)
        area = self.scroll.content_rect
        self.draw_list_scrollbar(surface, area.right + self.GAP, area.top, area.height)

    def draw_scroll_backdrop(self, surface):
        surface.blits(self.row_labels)

    def add_country(self, rank):
        items = queries.country_picker_items(self.available_countries(), self.map_screen.world.nation_data)

        def chosen(country):
            self.entries.append({"country": country, "rank": rank, "description": ""})
            self.refresh_ui()

        pickers.open_listbox_selector(self, f"Add {self.RANK_LABELS[rank]} Country", "Choose a country:", items, chosen)

    def update_country(self, country, **changes):
        entry = next(entry for entry in self.entries if entry["country"] == country)
        entry.update(changes)
        self.refresh_ui()

    def remove_country(self, country):
        self.entries[:] = [entry for entry in self.entries if entry["country"] != country]
        self.refresh_ui()

    def edit_description(self, country):
        entry = next(entry for entry in self.entries if entry["country"] == country)

        def answered(text):
            if text is not None:
                self.update_country(country, description=text)

        dialogs.ask_multiline_string(
            "Country Description", queries.get_country_display_name(country, self.map_screen.world.nation_data),
            answered, initial=entry["description"], max_length=self.DESCRIPTION_MAX_LENGTH)

# ==========================================
# SET START DATE
# ==========================================

class Editor_Date_Screen(EditorFormScreen):
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_EDIT
    PANEL_STYLE = EDITOR_PANEL_STYLES["date"]
    PANEL_TITLE = "Set Start Date"
    FIELD_CENTER_OFFSET = -30
    ACTION_LABEL = "Apply Date"
    ACTION_COLOR = "orange"

    def __init__(self, map_screen):
        super().__init__(map_screen, pygame.Rect(0, 0, 440, 420))

        tm = map_screen.world.time_manager
        dpt = queries.get_days_per_turn(map_screen.world.scenario_settings)
        values = (("day", "Day (1-30):", tm.day), ("month", "Month (1-12):", tm.month_index + 1),
                  ("year", "Year:", tm.year), ("days_per_turn", "Days/Turn:", dpt))
        self.fields = {key: TextField(0, 0, 160, 40, str(value), numeric=True, label=label)
                       for key, label, value in values}

        self.refresh_ui()

    def apply(self):
        try:
            d = int(self.fields["day"].text)
            m = int(self.fields["month"].text) - 1
            y = int(self.fields["year"].text)
            b_dpt = int(self.fields["days_per_turn"].text)
        except ValueError:
            dialogs.show_error("Error", "Please enter valid integers.")
            return

        if not (1 <= d <= 30):
            dialogs.show_error("Error", "Day must be between 1 and 30.")
            return
        if not (0 <= m <= 11):
            dialogs.show_error("Error", "Month must be between 1 and 12.")
            return
        if b_dpt <= 0:
            dialogs.show_error("Error", "Days per turn must be positive.")
            return

        tm = self.map_screen.world.time_manager
        tm.day, tm.month_index, tm.year = d, m, y
        self.map_screen.world.scenario_settings["base_days_per_turn"] = b_dpt
        self.map_screen.world.scenario_settings["days_per_turn"] = "Default"
        queries.save_scenario_settings(self.map_screen.world.scenario_settings)

        feedback = "Date & Turn Rate set!"
        if queries.get_scenario_flag("force_time_appropriate_research",
                                     c.DEFAULT_FORCE_TIME_APPROPRIATE_RESEARCH,
                                     self.map_screen.world.scenario_settings):
            queries.apply_time_appropriate_research_to_map(self.map_screen, y)
            feedback = f"Date & Turn Rate set! Research re-aligned to {y}."

        self.map_screen.show_feedback(feedback)
        self.done = True

# ==========================================
# STARTING ECONOMY EDITOR
# ==========================================

class Starting_Economy_Edit_Screen(EditorFormScreen):
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_INFO
    PANEL_STYLE = EDITOR_PANEL_STYLES["starting_economy"]
    FIELD_CENTER_OFFSET = -20
    FIELD_TOP = 90
    FIELD_GAP = 60
    ACTION_LABEL = "Save Economy"

    def __init__(self, map_screen, country_id):
        super().__init__(map_screen, pygame.Rect(0, 0, 400, 360))
        self.country_id = country_id

        data = map_screen.world.nation_data.get(country_id, {})
        self.fields = {}
        for res in c.ECON_RESOURCE_KEYS:
            self.fields[res] = TextField(0, 0, 160, 40, str(int(data.get(res, 0))), numeric=True,
                                         label=f"{res.capitalize()}:")

        self.refresh_ui()

    def apply(self):
        data = self.map_screen.world.nation_data.get(self.country_id)
        if data:
            for res, field in self.fields.items():
                try:
                    data[res] = int(field.text)
                except ValueError:
                    pass
            self.map_screen.show_feedback("Saved economy for " + queries.get_country_display_name(
                self.country_id, self.map_screen.world.nation_data))
        self.done = True

    def get_panel_title(self):
        return queries.get_country_display_name(self.country_id, self.map_screen.world.nation_data) + " Economy"


class Starting_Economy_List_Screen(NationListOverlayScreen):
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_CONFIRM
    PANEL_STYLE = EDITOR_PANEL_STYLES["starting_economy_list"]
    PANEL_TITLE = "Starting Economy Editor"
    EDIT_SCREEN = Starting_Economy_Edit_Screen

    def list_header_elements(self):
        p = self.panel_rect
        return [
            Button(p.right - 120, p.y + 20, "small", "red", "Reset All", self.reset_all),
        ]

    def country_button(self, country_id, x, y):
        is_modified = any(self.map_screen.world.nation_data.get(country_id, {}).get(res, 0) != 0
                          for res in c.ECON_RESOURCE_KEYS)
        country_name = queries.get_country_display_name(country_id, self.map_screen.world.nation_data)
        label = f"[MODIFIED] {country_name}" if is_modified else country_name
        return Button(x, y, "list_row", "blue", label,
                      lambda cid=country_id: self.edit(cid))

    def reset_all(self):
        def on_confirm(ok):
            if not ok:
                return
            for cid in self.active_countries:
                if cid in self.map_screen.world.nation_data:
                    for res in c.ECON_RESOURCE_KEYS:
                        self.map_screen.world.nation_data[cid][res] = 0
            self.map_screen.show_feedback("Reset starting economy for all nations!")
            self.done = True

        dialogs.ask_yes_no("Confirm Reset", "Are you sure you want to reset every starting economy to 0?", on_confirm)

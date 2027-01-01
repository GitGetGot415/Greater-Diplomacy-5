import os

import pygame
from data import mod_changes
from ui import dialogs
from ui.dialogs import file_exchange
from ui.widgets.content_browser import ContentBrowserScreen, ContentEntry, ContentRow
from ui.widgets.text_utils import fit_text
from ui.widgets.ui_elements import Button, make_back_button, make_info_button, make_on_off_button
from ui.rendering.font_manager import fonts
from screens.editors import mod_maker
import data.constants as c
from data.platform import IS_WEB
import mod_loader

# The bright shades of this screen's orange and red buttons.
REQUEST_TEXT_COLOR = c.UI_COLORS["orange"][1]
ERROR_TEXT_COLOR = c.UI_COLORS["red"][1]
TOP_BUTTON_Y = 24
TOP_BUTTON_SIZE = (160, 40)
TOP_BUTTON_GAP = 8

MODS_HELP = (
    "A mod changes the game. Some mods change only data, such as unit stats, and contain no code. "
    "They cannot harm your computer, and they take effect at once. A game in progress gets the changes when you load it again. "
    "Changed images and sounds need a restart.\n\n"
    "A mod with Python code can change any part of the game. "
    "A mod with JavaScript code can change only the rules of the game and the results of some calculations. "
    "The game gives it no access to your files or the network.\n\n"
    "Scenario settings have priority over the data of a mod. If Unit / Building Stats and a mod change the same value, "
    "that game uses the value from Unit / Building Stats. A mod with code can still change the result.\n\n"
    "Restart the game after you change a mod with code."
)

ACCESS_HELP = (
    "A mod with Python code is Restricted or Unrestricted, and a new mod is Restricted.\n\n"
    "Restricted: the game blocks the mod when it tries to read, write, or delete files, list folders, "
    "start programs, or open network connections. This includes game code that the mod runs. "
    "If a Restricted mod tries one of these, the game turns the mod off.\n\n"
    "Unrestricted: the mod can do everything that the game can do, including use your files and the network.\n\n"
    "Restricted does not make a mod safe. A mod that is made to get around these limits can do so. "
    "Any mod with Python code can also read game data, such as your settings and API keys. "
    "Only install mods from people you trust.\n\n"
    "\"This mod asks to be Unrestricted\": the mod needs more access. It stays Restricted until you "
    "set it to Unrestricted.\n"
    "\"This mod is always Restricted\": the mod cannot be set to Unrestricted.\n\n"
    "In the browser version, every mod with Python code is Unrestricted."
)


class Mods(ContentBrowserScreen):
    """The list of the mod folders in mods/, with an ON/OFF button for each, and the details of the selected mod.

    A mod without code applies as soon as the player turns it on. A mod with code
    changes functions while the game loads (see mod_loader.py), so its changes
    wait for a restart.

    Each mod with Python is also independently sandboxed or unsandboxed (sandboxed by
    default). The screen calls these Restricted and Unrestricted: the sandbox
    blocks a mod's direct file, process and network access, but a determined
    mod can get around it, so the labels must not promise safety. See
    mod_loader.py's "Sandboxing" section for what it does and doesn't protect
    against. On web the sandbox does not apply, so the sandbox button shows
    "Unrestricted (web)" and is disabled.
    """
    back_state = "MENU"
    title = "Mods"
    content_label = "mods"
    list_caption = "Name / Author"
    show_map_preview = False
    SORTS = (("name", "A-Z"), ("reverse_name", "Z-A"), ("recent", "Modified"))
    ACTION_COUNT = 3
    PRIMARY_ACTION_HEIGHT = 0
    # The restart message is below the panels.
    BOTTOM_MARGIN = 44
    RESTART_TEXT_Y = c.SCREEN_HEIGHT - 32
    SWITCH_WIDTH = 60
    SWITCH_GAP = 6
    # In the details panel, below its top edge: the author, and the text that scrolls.
    AUTHOR_Y = 54
    DETAIL_TEXT_Y = 90
    # The Restricted button, above the row of actions.
    ACCESS_HEIGHT = 32
    ACCESS_GAP = 12
    ACCESS_BUTTON_X = 76
    ACCESS_BUTTON_WIDTH = 170

    def __init__(self):
        super().__init__()
        self.bg_color = (30, 40, 30)
        self.restart_text = ""
        # on_enter reads the mods, so that the game does not read them all when it starts.
        self.browser_directory = self.managed_dir
        self.refresh_ui()

    def on_enter(self, app, previous):
        if isinstance(previous, mod_maker.ModMakerScreen):
            mod_changes.reload_content()
            # Stay at the mod that the player edited or made.
            self.selected_entry = ContentEntry(previous.mod.id, mod_loader.mod_path(previous.mod.id), 0, "")
        # Other screens can change enabled_mods.json: the game turns off a
        # Restricted mod wherever it tries a blocked operation.
        self.reload_entries()
        if self.selected_entry is None and self.filtered_entries:
            self.select_entry(self.filtered_entries[0])

    @property
    def managed_dir(self):
        return c.MODS_DIR

    # ------------------------------------------------------------------ #
    #                              THE MODS                               #
    # ------------------------------------------------------------------ #

    def read_directory(self, directory):
        """Every mod folder. Saving a mod writes its mod.json, so that file has the time of the last change."""
        paths = {mod_id: mod_loader.mod_path(mod_id) for mod_id in mod_loader.mod_folders()}
        return [ContentEntry(mod_id, path, os.path.getmtime(os.path.join(path, mod_loader.MOD_FILE)), "")
                for mod_id, path in paths.items()], ""

    def summary_for(self, entry):
        if entry.path not in self.summary_cache:
            self.summary_cache[entry.path] = mod_loader.describe_mod(entry.name)
        return self.summary_cache[entry.path]

    def entry_label(self, entry):
        return self.summary_for(entry)["name"]

    def _settings_changed(self):
        mod_changes.apply_settings()
        self.reload_entries()

    def toggle_mod(self, mod_id):
        mod_loader.set_mod_enabled(mod_id, not mod_loader.is_mod_enabled(mod_id))
        self._settings_changed()

    def toggle_sandbox(self, mod_id):
        mod_loader.set_mod_sandboxed(mod_id, not mod_loader.is_mod_sandboxed(mod_id))
        self._settings_changed()

    def delete_item(self, name):
        super().delete_item(name)
        mod_loader.set_mod_enabled(name, None)
        self._settings_changed()

    @staticmethod
    def can_toggle(info):
        # A broken mod can still be turned off.
        return info["valid"] or info["enabled"]

    def activate_selected(self):
        """Enter turns the selected mod on or off."""
        if self.selected_entry and self.can_toggle(self.summary_for(self.selected_entry)):
            self.toggle_mod(self.selected_entry.name)

    def show_help(self):
        dialogs.show_info("Mods", MODS_HELP, align="left")

    def show_access_help(self):
        dialogs.show_info("Restricted and Unrestricted Mods", ACCESS_HELP, align="left")

    # ------------------------------------------------------------------ #
    #                               LAYOUT                                #
    # ------------------------------------------------------------------ #

    @property
    def selected_info(self):
        return self.summary_for(self.selected_entry) if self.selected_entry else None

    def layout_browser(self):
        super().layout_browser()
        self.access_y = self.action_top - self.ACCESS_GAP - self.ACCESS_HEIGHT
        rect = self.regions["details"]
        bottom = self.access_y if self.selected_info and self.selected_info["has_code"] else self.action_top
        rect.y = self.detail_panel.y + self.DETAIL_TEXT_Y
        rect.height = bottom - self.ACCESS_GAP - rect.y

    def refresh_ui(self):
        self.build_browser(self.managed_dir, "No mods installed yet.")
        width, height = TOP_BUTTON_SIZE
        create_x = c.SCREEN_WIDTH - self.MARGIN - width
        import_x = create_x - TOP_BUTTON_GAP - width
        info_width, info_height = c.SIZES["scenario_setting_info"]
        self.elements.extend([
            make_back_button(self.exit_screen),
            make_info_button(import_x - TOP_BUTTON_GAP - info_width, TOP_BUTTON_Y, self.show_help, (height - info_height) // 2),
            Button(import_x, TOP_BUTTON_Y, TOP_BUTTON_SIZE, "green", "Import Mod",
                   lambda: file_exchange.import_mod(self, self._settings_changed), font_preset="button_small"),
            Button(create_x, TOP_BUTTON_Y, TOP_BUTTON_SIZE, "green", "Create Mod",
                   lambda: mod_maker.create_mod(self), font_preset="button_small"),
        ])
        waiting = [self.entry_label(entry) for entry in self.entries if self.summary_for(entry)["restart"]]
        self.restart_text = f"Restart the game to apply: {', '.join(waiting)}" if waiting else ""
        info = self.selected_info
        if info:
            # The player can correct a mistake in the code in the Mod Maker.
            self.add_browser_action("Edit", lambda: self.call_selected(lambda mod_id: mod_maker.open_mod_maker(self, mod_id)),
                                    0, "blue", enabled=info["editable"])
            self.add_browser_action("Export", lambda: self.call_selected(
                lambda mod_id: file_exchange.export_mod(mod_id, game_state=self)), 1, "green")
            self.add_browser_action("Delete…", lambda: self.call_selected(self.start_delete), 2, "red")
            if info["has_python"]:
                self._add_access_button(info)
            else:
                self.access_note_x = self.regions["details"].x + self.ACCESS_BUTTON_X

    def make_content_row(self, rect, entry):
        info = self.summary_for(entry)
        state = mod_maker.mod_state(info)
        self._add_switch(rect, entry, info)
        author = f"by {info['author']}" if info["author"] else ""
        row_rect = pygame.Rect(rect.x, rect.y, rect.width - self.SWITCH_WIDTH - self.SWITCH_GAP, rect.height)
        return ContentRow(row_rect, info["name"], state.text or author, self.selected_entry == entry,
                          lambda: self.toggle_entry(entry), color=state.color, note_color=c.UI_TEXT_BRIGHT)

    def _add_switch(self, rect, entry, info):
        switch = make_on_off_button(rect.right - self.SWITCH_WIDTH, rect.y, info["enabled"], lambda: self.toggle_mod(entry.name))
        switch.rect.size = self.SWITCH_WIDTH, rect.height
        switch.disabled = not self.can_toggle(info)
        self.add_pane_row("items", switch)

    def _add_access_button(self, info):
        sandboxed, sandbox_active = info["sandboxed"], info["sandbox_active"]
        # Green/red when the setting the next launch uses (the user's toggle, or
        # Restricted for a sandbox=on mod) already matches what's actually
        # running, orange/yellow -- with the label itself switched to the
        # "-ing..." form -- when it's queued but won't take effect until a restart.
        # On web the audit hook cannot see browser calls (platform.window), so the
        # setting protects nothing. Do not show a sandbox state there.
        if IS_WEB:
            color, label = "red", "Unrestricted (web)"
        elif sandboxed and sandbox_active:
            color, label = "green", "Restricted"
        elif not sandboxed and not sandbox_active:
            color, label = "red", "Unrestricted"
        elif sandboxed:
            color, label = "orange", "Restricting..."
        else:
            color, label = "yellow", "Unrestricting..."
        button = Button(self.regions["details"].x + self.ACCESS_BUTTON_X, self.access_y,
                        (self.ACCESS_BUTTON_WIDTH, self.ACCESS_HEIGHT), color, label,
                        lambda: self.call_selected(self.toggle_sandbox), font_preset="button_small")
        # A sandbox=on mod is always Restricted, so its toggle could change nothing.
        button.disabled = not info["valid"] or IS_WEB or info["sandbox_request"] == "on"
        info_height = c.SIZES["scenario_setting_info"][1]
        help_button = make_info_button(button.rect.right + self.ACCESS_GAP, self.access_y, self.show_access_help,
                                       (self.ACCESS_HEIGHT - info_height) // 2)
        self.access_note_x = help_button.rect.right + self.ACCESS_GAP
        self.elements += [button, help_button]

    def access_note(self, info):
        """(text, color) of the mod's own request, which the button alone does not show. Web has no sandbox.

        JavaScript has no button, so the note says what it can use.
        """
        if info["has_code"] and not info["has_python"]:
            return "Game rules only (JavaScript)", c.UI_TEXT_LIGHT
        if not IS_WEB and info["requests_unrestricted"]:
            return "This mod asks to be Unrestricted", REQUEST_TEXT_COLOR
        if not IS_WEB and info["sandbox_request"] == "on":
            return "This mod is always Restricted", c.UI_TEXT_LIGHT
        return "", c.UI_TEXT_LIGHT

    def selected_detail_texts(self):
        """What needs attention first, then the description and what the mod contains."""
        info = self.selected_info
        if info is None:
            return []
        state = mod_maker.mod_state(info)
        parts = []
        if info["error"]:
            parts.append((f"{state.text}: {info['error']}", ERROR_TEXT_COLOR))
        elif state.text:
            parts.append((state.text, REQUEST_TEXT_COLOR))
        problems = mod_changes.problems(self.selected_entry.name)
        parts += [(f"Skipped: {problem}", REQUEST_TEXT_COLOR) for problem in problems]
        if info["changed_targets"] and not problems:
            parts.append(("The game changed since this mod was made, so it can work differently", REQUEST_TEXT_COLOR))
        categories = mod_maker.changed_categories(info)
        for text in (info["description"], f"Changes: {', '.join(categories)}" if categories else ""):
            if text:
                parts += ["", text] if parts else [text]
        return parts

    # ------------------------------------------------------------------ #
    #                              RENDERING                              #
    # ------------------------------------------------------------------ #

    def additional_draw(self, surface):
        super().additional_draw(surface)
        info, x = self.selected_info, self.regions["details"].x
        if info and info["author"]:
            author = fit_text(f"by {info['author']}", fonts.get("normal"), self.regions["details"].width)
            surface.blit(fonts.get("normal").render(author, True, c.UI_TEXT_BRIGHT), (x, self.detail_panel.y + self.AUTHOR_Y))
        if info and info["has_code"]:
            font, center_y = fonts.get("normal"), self.access_y + self.ACCESS_HEIGHT // 2
            note, color = self.access_note(info)
            for text, text_color, text_x in (("Access:", c.UI_TEXT_LIGHT, x), (note, color, self.access_note_x)):
                image = font.render(text, True, text_color)
                surface.blit(image, image.get_rect(midleft=(text_x, center_y)))
        if self.restart_text:
            text = fit_text(self.restart_text, fonts.get("normal"), c.SCREEN_WIDTH - 2 * self.MARGIN)
            fonts.draw_text_with_shadow(surface, text, self.MARGIN, self.RESTART_TEXT_Y, "normal", REQUEST_TEXT_COLOR)

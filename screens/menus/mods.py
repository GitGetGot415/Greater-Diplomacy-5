import pygame
from data import mod_changes, queries
from ui import dialogs
from ui.dialogs import file_exchange
from ui.navigation.screen import FolderListState
from ui.widgets.ui_elements import Button, make_back_button, make_info_button
from ui.rendering.font_manager import fonts
from screens.editors import mod_maker
import data.constants as c
from data.platform import IS_WEB
import mod_loader

SUBTEXT_COLOR = (180, 180, 180)
# The bright shades of this screen's orange and red buttons.
REQUEST_TEXT_COLOR = c.UI_COLORS["orange"][1]
ERROR_TEXT_COLOR = c.UI_COLORS["red"][1]
HELP_BUTTON_GAP = 10  # between Import Mod and its help button
CREATE_BUTTON_X = c.SCREEN_WIDTH - 220

MODS_HELP = (
    "A mod changes the game. Some mods change only data, such as unit stats, and contain no code. "
    "They cannot harm your computer, and they take effect at once. A game in progress gets the changes when you load it again. "
    "Changed images and sounds need a restart.\n\n"
    "A mod with code can change any part of the game. It is Restricted or Unrestricted, and a new mod is Restricted. "
    "Restart the game after you change one of these mods.\n\n"
    "Restricted: the game blocks the mod when it tries to read, write, or delete files, list folders, "
    "start programs, or open network connections. This includes game code that the mod runs. "
    "If a Restricted mod tries one of these, the game turns the mod off.\n\n"
    "Unrestricted: the mod can do everything that the game can do, including use your files and the network.\n\n"
    "Restricted does not make a mod safe. A mod that is made to get around these limits can do so. "
    "Any mod with code can also read game data, such as your settings and API keys. "
    "Only install mods from people you trust.\n\n"
    "\"This mod asks to be Unrestricted\": the mod needs more access. It stays Restricted until you "
    "set it to Unrestricted.\n"
    "\"This mod is always Restricted\": the mod cannot be set to Unrestricted.\n\n"
    "In the browser version, every mod with code is Unrestricted."
)


class Mods(FolderListState):
    """Create/import/list/edit/toggle/delete screen for the mod folders in mods/.

    A mod without code applies as soon as the player turns it on. A mod with code
    changes functions while the game loads (see mod_loader.py), so its changes
    wait for a restart.

    Each mod with code is also independently sandboxed or unsandboxed (sandboxed by
    default). The screen calls these Restricted and Unrestricted: the sandbox
    blocks a mod's direct file, process and network access, but a determined
    mod can get around it, so the labels must not promise safety. See
    mod_loader.py's "Sandboxing" section for what it does and doesn't protect
    against. On web the sandbox does not apply, so the sandbox button shows
    "Unrestricted (web)" and is disabled.
    """
    _row_subtext = ()

    back_state = "MENU"
    title = "Mods"

    ROW_HEIGHT = 60
    ROW_TOP = 130
    # Each row: the name, then the buttons at these places (x, width).
    NAME_BUTTON = (20, 615)
    EDIT_BUTTON = (645, 90)
    EXPORT_BUTTON = (745, 90)
    SANDBOX_BUTTON = (845, 150)
    DELETE_BUTTON_X = 1005

    def __init__(self):
        super().__init__()
        self.bg_color = (30, 40, 30)
        self.mods = {}
        self.refresh_ui()

    def on_enter(self, app, previous):
        # Other screens can change enabled_mods.json: the game turns off a
        # Restricted mod wherever it tries a blocked operation.
        self.reload_mods()

    @property
    def managed_dir(self):
        return c.MODS_DIR

    def reload_mods(self):
        """Read every mod again. Scrolling redraws the rows from this copy."""
        self.mods = {mod_id: mod_loader.describe_mod(mod_id) for mod_id in mod_loader.mod_folders()}
        self.refresh_ui()

    def _settings_changed(self):
        mod_changes.reload_content()
        queries.sync_persisted_dir(self.managed_dir)
        self.reload_mods()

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

    def show_help(self):
        dialogs.show_info("Restricted and Unrestricted Mods", MODS_HELP, align="left")

    def refresh_ui(self):
        import_btn = Button(160, 20, "medium", "green", "Import Mod",
                            lambda: file_exchange.import_mod(self, self._settings_changed))
        create_btn = Button(CREATE_BUTTON_X, 20, "medium", "green", "Create Mod",
                            lambda: mod_maker.create_mod(self, self._settings_changed))
        self.elements = [make_back_button(self.exit_screen), import_btn, create_btn]
        for el in self.elements:
            el.text_align = "left"
        help_y_offset = (import_btn.rect.height - c.SIZES["scenario_setting_info"][1]) // 2
        self.elements.append(make_info_button(import_btn.rect.right + HELP_BUTTON_GAP, import_btn.rect.y,
                                              self.show_help, help_y_offset))

        self._row_subtext = []
        mods = list(self.mods)
        self.scroll.content_rect = pygame.Rect(0, 110, c.SCREEN_WIDTH, (c.SCREEN_HEIGHT - 50) - 110)
        for i, btn_y in self.layout_list_rows(len(mods), self.ROW_HEIGHT, self.ROW_TOP):
            self._add_row(mods[i], self.mods[mods[i]], btn_y)

    def _add_row(self, mod_id, info, btn_y):
        enabled, active = info["enabled"], info["active"]
        sandboxed, sandbox_active = info["sandboxed"], info["sandbox_active"]

        # enabled/active (and sandboxed/sandbox_active) can disagree for a mod with
        # code, because toggling here only edits enabled_mods.json -- install()
        # already ran at process start and won't re-run until restart, so "active"
        # and "sandbox_active" are both frozen at launch-time.
        if not info["valid"]:
            name_color, state_label = "grey", "[ERROR]                             "
        elif enabled and active:
            name_color, state_label = "green",  "[TRUE]                               "
        elif not enabled and not active:
            name_color, state_label = "red",    "[FALSE]                             "
        elif enabled and not active:
            name_color, state_label = "orange", "[TRUE ON RESTART]      "
        else:
            name_color, state_label = "yellow",   "[FALSE ON RESTART]   "

        # Same four-color scheme as the enabled/disabled state above, applied
        # to Restricted/Unrestricted: green/red when the setting the next
        # launch uses (the user's toggle, or Restricted for a sandbox=on mod)
        # already matches what's actually running, orange/yellow -- with the
        # label itself switched to the "-ing..." form -- when it's queued but
        # won't take effect until a restart.
        # On web the audit hook cannot see browser calls (platform.window), so the
        # setting protects nothing. Do not show a sandbox state there.
        if not info["has_code"]:
            sandbox_color, sandbox_label = "grey", "No Code"
        elif IS_WEB:
            sandbox_color, sandbox_label = "red", "Unrestricted (web)"
        elif sandboxed and sandbox_active:
            sandbox_color, sandbox_label = "green", "Restricted"
        elif not sandboxed and not sandbox_active:
            sandbox_color, sandbox_label = "red", "Unrestricted"
        elif sandboxed and not sandbox_active:
            sandbox_color, sandbox_label = "orange", "Restricting..."
        else:
            sandbox_color, sandbox_label = "yellow", "Unrestricting..."

        x, width = self.NAME_BUTTON
        name_btn = Button(x, btn_y, "save_file", name_color, f"{state_label} {info['name']}",
                          lambda: self.toggle_mod(mod_id))
        name_btn.text_align = "left"
        name_btn.rect.width = width
        # A broken mod can still be turned off.
        name_btn.disabled = not info["valid"] and not enabled
        self.add_list_row(name_btn)

        edit_btn = self._add_row_button(self.EDIT_BUTTON, btn_y, "blue", "Edit",
                                        lambda: mod_maker.open_mod_maker(self, mod_id, self._settings_changed))
        # The player can correct a mistake in the code in the Mod Maker.
        edit_btn.disabled = not info["editable"]
        self._add_row_button(self.EXPORT_BUTTON, btn_y, "blue", "Export",
                             lambda: file_exchange.export_mod(mod_id, game_state=self))

        sandbox_btn = self._add_row_button(self.SANDBOX_BUTTON, btn_y, sandbox_color, sandbox_label,
                                           lambda: self.toggle_sandbox(mod_id))
        # A sandbox=on mod is always Restricted, so its toggle could change nothing.
        sandbox_btn.disabled = (not info["valid"] or not info["has_code"] or IS_WEB
                                or info["sandbox_request"] == "on")

        del_btn = Button(self.DELETE_BUTTON_X, btn_y, "tiny_square", "red", "X",
                         lambda: self.start_delete(mod_id))
        del_btn.text_align = "left"
        self.add_list_row(del_btn)
        self._row_subtext.append((self._notes(mod_id, info), 25, btn_y + 32))

    def _add_row_button(self, place, btn_y, color, label, callback):
        x, width = place
        button = Button(x, btn_y, "tiny_square", color, label, callback, font_preset="tiny")
        button.rect.width = width
        return self.add_list_row(button)

    @staticmethod
    def _notes(mod_id, info):
        """(text, color) parts drawn one after another: errors in red, and what needs attention in orange."""
        parts = []
        if info["author"]:
            parts.append((f"by {info['author']}  ", SUBTEXT_COLOR))
        if info["error"]:
            return [*parts, (f"({info['error']})", ERROR_TEXT_COLOR)]
        if info["has_code"] and not IS_WEB:
            # The mod's own request, which the sandbox button alone does not show. Web has no sandbox.
            if info["requests_unrestricted"]:
                parts.append(("(this mod asks to be Unrestricted)  ", REQUEST_TEXT_COLOR))
            elif info["sandbox_request"] == "on":
                parts.append(("(this mod is always Restricted)  ", SUBTEXT_COLOR))
        problems = mod_changes.problems(mod_id)
        if problems:
            more = f", and {len(problems) - 1} more" if len(problems) > 1 else ""
            parts.append((f"(skipped: {problems[0]}{more})  ", REQUEST_TEXT_COLOR))
        elif info["changed_targets"]:
            parts.append(("(the game changed since this mod was made, so it can work differently)  ", REQUEST_TEXT_COLOR))
        if info["description"]:
            parts.append((info["description"], SUBTEXT_COLOR))
        return parts

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def additional_draw(self, surface):
        clip = surface.get_clip()
        surface.set_clip(self.scroll.content_rect)
        for parts, x, y in self._row_subtext:
            for text, color in parts:
                x += fonts.draw_text_with_shadow(surface, text, x, y, "small", color)[0]
        surface.set_clip(clip)

        if not self.mods:
            fonts.draw_text_with_shadow(surface, "No mods installed yet.", 25, self.ROW_TOP,
                                        "normal", SUBTEXT_COLOR)

        fonts.draw_text_with_shadow(surface, "Restart the game to apply changes to mods with code.",
                                    20, c.SCREEN_HEIGHT - 35, "small", SUBTEXT_COLOR)

        self.draw_list_scrollbar(surface, c.SCREEN_WIDTH - 40, self.ROW_TOP, c.SCREEN_HEIGHT - 200)

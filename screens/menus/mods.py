import os
import pygame
from data import queries
from ui.dialogs import file_exchange
from ui.navigation.screen import FolderListState
from ui.widgets.ui_elements import Button, make_back_button
from ui.rendering.font_manager import fonts
import data.constants as c
from data.platform import IS_WEB
import mod_loader

SUBTEXT_COLOR = (180, 180, 180)
# The bright shades of this screen's orange and red buttons.
REQUEST_TEXT_COLOR = c.UI_COLORS["orange"][1]
ERROR_TEXT_COLOR = c.UI_COLORS["red"][1]

class Mods(FolderListState):
    """Import/list/toggle/delete screen for .py source-patch mods.

    mod_loader.py applies enabled mods at process start by substituting their
    source in for the target module's real file -- nothing on disk is ever
    overwritten, so toggling a mod off or deleting it here just reverts to the
    real file next launch. Nothing here can affect the game that's already
    running: Python only imports a module once per process, so every change
    made on this screen needs a restart to take effect.

    Each mod is also independently sandboxed or unsandboxed (sandboxed by
    default). The screen calls these Restricted and Unrestricted: the sandbox
    blocks a mod's direct file, process and network access, but a determined
    mod can get around it, so the labels must not promise safety. See
    mod_loader.py's "Sandboxing" section for what it does and doesn't protect
    against. On web the sandbox does not apply, so the sandbox button shows
    "Unrestricted (web)" and is disabled.
    """
    _row_subtext = ()

    back_state = "MENU"
    title = "MODS"

    ROW_HEIGHT = 60
    ROW_TOP = 130

    def __init__(self):
        super().__init__()
        self.bg_color = (30, 40, 30)
        self.refresh_ui()

    def on_enter(self, app, previous):
        # Other screens can change enabled_mods.json: the game turns off a
        # Restricted mod wherever it tries a blocked operation.
        self.refresh_ui()

    @property
    def managed_dir(self):
        return c.MODS_DIR

    def list_folders(self, directory=None):
        # mod_loader.mod_files() is the single source of truth for what
        # counts as a mod (also creates mods/ if it's missing).
        return mod_loader.mod_files()

    def toggle_mod(self, filename):
        info = mod_loader.describe_mod(filename)
        new_enabled = not info["enabled"]

        # Enabling a mod that targets the same file as another already-enabled
        # mod would make which one applies depend on scan order -- keep it
        # deterministic by turning the other one off instead of just letting
        # mod_loader.install() silently skip it at next launch.
        if new_enabled and info["valid"]:
            for other in self.list_folders():
                if other == filename:
                    continue
                other_info = mod_loader.describe_mod(other)
                if other_info["enabled"] and other_info["valid"] and other_info["module"] == info["module"]:
                    mod_loader.set_mod_enabled(other, False)

        mod_loader.set_mod_enabled(filename, new_enabled)
        queries.sync_persisted_dir(self.managed_dir)
        self.refresh_ui()

    def toggle_sandbox(self, filename):
        mod_loader.set_mod_sandboxed(filename, not mod_loader.is_mod_sandboxed(filename))
        queries.sync_persisted_dir(self.managed_dir)
        self.refresh_ui()

    def delete_item(self, name):
        path = os.path.join(self.managed_dir, name)
        if os.path.exists(path):
            os.remove(path)
            mod_loader.set_mod_enabled(name, None)
            queries.sync_persisted_dir(self.managed_dir)
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [
            make_back_button(self.exit_screen),
            Button(160, 20, "medium", "green", "Import Mod (.py)",
                   lambda: file_exchange.import_mod_file(self, self.refresh_ui)),
        ]
        for el in self.elements:
            el.text_align = "left"

        self._row_subtext = []
        mods = self.list_folders()
        self.scroll.content_rect = pygame.Rect(0, 110, c.SCREEN_WIDTH, (c.SCREEN_HEIGHT - 50) - 110)
        for i, btn_y in self.layout_list_rows(len(mods), self.ROW_HEIGHT, self.ROW_TOP):
            self._add_row(mods[i], btn_y)

    def _add_row(self, filename, btn_y):
        info = mod_loader.describe_mod(filename)
        enabled, active = info["enabled"], info["active"]
        sandboxed, sandbox_active = info["sandboxed"], info["sandbox_active"]

        # enabled/active (and sandboxed/sandbox_active) can disagree because
        # toggling here only edits enabled_mods.json -- install() already ran
        # at process start and won't re-run until restart, so "active" and
        # "sandbox_active" are both frozen at launch-time.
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
        if IS_WEB:
            sandbox_color, sandbox_label = "red", "Unrestricted (web)"
        elif sandboxed and sandbox_active:
            sandbox_color, sandbox_label = "green", "Restricted"
        elif not sandboxed and not sandbox_active:
            sandbox_color, sandbox_label = "red", "Unrestricted"
        elif sandboxed and not sandbox_active:
            sandbox_color, sandbox_label = "orange", "Restricting..."
        else:
            sandbox_color, sandbox_label = "yellow", "Unrestricting..."

        name_btn = Button(20, btn_y, "save_file", name_color, f"{state_label} {filename}",
                          lambda f=filename: self.toggle_mod(f))
        name_btn.text_align = "left"
        name_btn.rect.width = 815
        name_btn.disabled = not info["valid"]
        self.add_list_row(name_btn)

        sandbox_btn = Button(845, btn_y, "tiny_square", sandbox_color, sandbox_label,
                             lambda f=filename: self.toggle_sandbox(f), font_preset="tiny")
        sandbox_btn.rect.width = 150
        # A sandbox=on mod is always Restricted, so its toggle could change nothing.
        sandbox_btn.disabled = not info["valid"] or IS_WEB or info["sandbox_request"] == "on"
        self.add_list_row(sandbox_btn)

        del_btn = Button(1005, btn_y, "tiny_square", "red", "X",
                         lambda f=filename: self.start_delete(f))
        del_btn.text_align = "left"
        self.add_list_row(del_btn)

        # (text, color) parts drawn one after another: errors in red, a request to be Unrestricted in orange.
        parts = [(f"-> {info['target']}  ", SUBTEXT_COLOR)] if info["target"] else []
        if info["error"]:
            parts.append((f"({info['error']})" if parts else info["error"], ERROR_TEXT_COLOR))
        elif not IS_WEB:
            # The mod's own request, which the sandbox button alone does not show. Web has no sandbox.
            if info["requests_unrestricted"]:
                parts.append(("(this mod asks to be Unrestricted)", REQUEST_TEXT_COLOR))
            elif info["sandbox_request"] == "on":
                parts.append(("(this mod is always Restricted)", SUBTEXT_COLOR))
        self._row_subtext.append((parts, 25, btn_y + 32))

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def additional_draw(self, surface):
        clip = surface.get_clip()
        surface.set_clip(self.scroll.content_rect)
        for parts, x, y in self._row_subtext:
            for text, color in parts:
                x += fonts.draw_text_with_shadow(surface, text, x, y, "small", color)[0]
        surface.set_clip(clip)

        if not self.list_folders():
            fonts.draw_text_with_shadow(surface, "No mods installed yet.", 25, self.ROW_TOP,
                                        "normal", SUBTEXT_COLOR)

        fonts.draw_text_with_shadow(surface, "Restart the game for changes to take effect.",
                                    20, c.SCREEN_HEIGHT - 35, "small", SUBTEXT_COLOR)

        self.draw_list_scrollbar(surface, c.SCREEN_WIDTH - 40, self.ROW_TOP, c.SCREEN_HEIGHT - 200)

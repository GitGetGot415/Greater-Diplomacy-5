"""Play with Open Doctrines: join an Open Doctrines host from a GD5 client.

The bridge (libmygrant) runs on its own threads and answers with a real-time
invite. This screen only gathers the few choices, runs the one-time data
preparation, shows the bridge's status in plain words, and then feeds the invite
into Realtime_Join, GD5's own join-by-invite path. Everything after that is an
ordinary real-time match.
"""

import data.constants as c
from data.multiplayer.crossplay import manager
from map_logic.imports import odtl
from ui import dialogs
from ui.dialogs import pickers
from ui.navigation.screen import Screen
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button, make_back_button

PHASE_COLORS = {manager.FAILED: (240, 130, 130), manager.PREPARING: (240, 200, 90),
                manager.STARTING: (240, 200, 90)}
READY_COLOR = (120, 220, 150)
VALUE_CHARS = 26


class Crossplay_Join(Screen):
    """The Play with Open Doctrines panel."""
    back_state = "MULTIPLAYER_MENU"
    title = "Play with Open Doctrines"
    title_y = 35
    bg_color = (12, 28, 50)

    ROW_Y = (100, 165, 230)
    ACTION_Y = (310, 380)
    STATUS_Y = 460
    STATUS_WIDTH = 760

    def __init__(self):
        super().__init__()
        self.app = None
        self.refresh_ui()

    @property
    def crossplay(self):
        return manager.get()

    def on_enter(self, app, previous):
        self.app = app
        if not manager.available():
            return
        cp = self.crossplay
        if not cp.od_dir:
            cp.od_dir = odtl.open_doctrines_from_locator()
        self.refresh_ui()

    # -- layout --------------------------------------------------------------

    def _value(self, text, empty):
        return text_utils.fit_path(text, fonts.get("small"), 330) if text else empty

    def refresh_ui(self):
        if not manager.available():
            # Unreachable from the menu without the library; keeps start-up free of cross-play work.
            self.elements = [make_back_button(self.exit_screen)]
            return
        cp = self.crossplay
        busy = cp.phase in (manager.PREPARING, manager.STARTING)
        prepared = cp.is_prepared()
        folder_ok = bool(manager.od_install_root(cp.od_dir))
        self.elements = [
            Button("centered-190", self.ROW_Y[0], "medium", "blue", "OD Folder", self.choose_folder),
            Button("centered-190", self.ROW_Y[1], "medium", "blue", "OD Host", self.edit_host),
            Button("centered-190", self.ROW_Y[2], "medium", "blue",
                   "Account Token: SET" if cp.token else "Account Token", self.edit_token),
        ]
        if busy and cp.phase == manager.PREPARING:
            self.elements.append(Button("centered-190", self.ACTION_Y[0], "medium", "orange",
                                        "Cancel Preparing", self.cancel))
        elif prepared:
            self.elements.append(Button("centered-190", self.ACTION_Y[0], "medium", "grey",
                                        "Data Is Prepared", lambda: None, sound_kind=None))
        else:
            self.elements.append(Button("centered-190", self.ACTION_Y[0], "medium",
                                        "purple" if folder_ok else "grey",
                                        "Prepare Data" if folder_ok else "Choose Folder First",
                                        self.prepare))
        if cp.phase == manager.STARTING:
            self.elements.append(Button("centered-190", self.ACTION_Y[1], "medium", "red", "Stop", self.stop))
        else:
            can_join = prepared and bool(manager.websocket_url(cp.host)) and not busy
            self.elements.append(Button("centered-190", self.ACTION_Y[1], "medium", "green" if can_join else "grey",
                                        "Join", self.join))
        self.elements.append(make_back_button(self.exit_screen))

    # -- actions -------------------------------------------------------------

    def choose_folder(self):
        cp = self.crossplay

        def picked(path):
            if not path:
                return
            if not manager.od_install_root(path):
                dialogs.show_error("Not Open Doctrines",
                                   "That folder has no data/STDmaps/map.odmap, so it is not an Open Doctrines install.")
                return
            cp.od_dir = path
            cp.save_settings()
            self.refresh_ui()

        pickers.ask_directory(self, "Select the Open Doctrines folder", cp.od_dir or odtl.game_root(), picked)

    def edit_host(self):
        cp = self.crossplay

        def saved(value):
            if value is not None:
                cp.host = value.strip()
                cp.save_settings()
                self.refresh_ui()
        dialogs.ask_string("Open Doctrines Host", "Address of the Open Doctrines host, for example example.org:27015:",
                           saved, initial=cp.host)

    def edit_token(self):
        cp = self.crossplay

        def saved(value):
            if value is not None:
                cp.token = value.strip()
                self.refresh_ui()
        dialogs.ask_string("Account Token", "Account token, if the host asks for one (blank for none). It is not saved:",
                           saved, initial=cp.token)

    def prepare(self):
        error = self.crossplay.start_prepare()
        if error:
            dialogs.show_error("Cannot Prepare", error)
        self.refresh_ui()

    def cancel(self):
        self.crossplay.cancel_prepare()
        self.refresh_ui()

    def join(self):
        cp = self.crossplay
        join_screen = self.app.states["REALTIME_JOIN"]
        cp.player_name = join_screen.name
        error = cp.start_session()
        if error:
            dialogs.show_error("Cannot Join", error)
        self.refresh_ui()

    def stop(self):
        self.crossplay.stop()
        self.refresh_ui()

    def hand_over(self, invite):
        """Gives the bridge's invite to the ordinary join screen and connects there."""
        join_screen = self.app.states["REALTIME_JOIN"]
        join_screen.invite_text = invite
        join_screen.reconnect_token = ""
        join_screen.refresh_ui()
        self.go_to("REALTIME_JOIN")
        join_screen.connect()

    def handle_back_key(self):
        self.exit_screen()

    def exit_screen(self):
        manager.stop_if_running()
        if manager.available():
            self.crossplay.cancel_prepare()
        super().exit_screen()

    # -- frame ---------------------------------------------------------------

    def update(self):
        if not manager.available():
            super().update()
            return
        cp = self.crossplay
        before = cp.phase
        cp.update()
        if cp.phase == manager.STARTING:
            invite = cp.take_invite()
            if invite and self.app is not None:
                self.hand_over(invite)
                return
        if cp.phase != before:
            if cp.phase == manager.FAILED:
                dialogs.show_error("Cross-play Stopped", cp.message)
            self.refresh_ui()
        super().update()

    def additional_draw(self, surface):
        if not manager.available():
            return
        cp = self.crossplay
        small = fonts.get("small")
        value_x = c.SCREEN_WIDTH // 2 + 20
        for y, text, empty in ((self.ROW_Y[0], cp.od_dir, "Not chosen"),
                               (self.ROW_Y[1], cp.host, "Not entered"),
                               (self.ROW_Y[2], "", "")):
            if y == self.ROW_Y[2]:
                text, empty = ("Kept until you quit the game" if cp.token else ""), "Optional"
            fonts.draw_text_with_shadow(surface, self._value(text, empty), value_x, y + 14, "small", (200, 205, 215))
        status = cp.message
        if cp.phase == manager.STARTING:
            status = cp.session_status().get("message", "") or cp.message
        if not status and cp.is_prepared():
            status = "Cross-play data is ready."
        if not status and not manager.od_install_root(cp.od_dir):
            status = "Choose the Open Doctrines folder to begin."
        if status:
            color = PHASE_COLORS.get(cp.phase, READY_COLOR)
            y = self.STATUS_Y
            for line in text_utils.wrap_text(status, small, self.STATUS_WIDTH)[:4]:
                text_surface = small.render(line, True, color)
                surface.blit(text_surface, text_surface.get_rect(midtop=(c.SCREEN_WIDTH // 2, y)))
                y += 22

"""Show a scenario's interesting countries during new game setup."""
import pygame

import data.constants as c
from data import queries
from data.platform import LoadingSteps
from screens.game import map_launch
from screens.menus.menu import (MENU_BUTTON_PANEL_BORDER_COLOR, MENU_BUTTON_PANEL_BORDER_WIDTH, MENU_BUTTON_PANEL_COLOR,
                                MENU_BUTTON_PANEL_GRADIENT_STRENGTH, MENU_BUTTON_PANEL_PADDING)
from screens.setup import player_setup
from ui.navigation.screen import Screen
from ui.rendering.font_manager import fonts
from ui.rendering.standalone_background import StandaloneBackground
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button, draw_pixel_panel, make_back_button, toggle_color

# --- Layout. Each group moves with its own top value. ---
SIDE_MARGIN = 20
CARD_GAP = 10
MAJOR_TOP = 90
MAJOR_CARD_SIZE = (140, 220)
MAJOR_PORTRAIT_SCALE = 2
MAJOR_FLAG_SIZE = (75, 50)
MINOR_TOP = MAJOR_TOP + MAJOR_CARD_SIZE[1] + 15
MINOR_BUTTON_SIZE = (70, 50)
INFO_TOP = 460
INFO_HEIGHT = 170
INFO_PANEL_WIDTH = 420
INFO_PADDING = 12
SELECT_BUTTON_BOTTOM_MARGIN = 20
PANEL_COLOR = (45, 45, 50)
PANEL_BORDER_COLOR = (15, 15, 15)
TEXT_COLOR = (230, 230, 230)
MUTED_TEXT_COLOR = (170, 170, 170)


class Country_Select_Screen(Screen):
    """Choose an interesting country, or Other Countries to choose on the map."""
    back_state = "MENU"
    title = "SELECT COUNTRY"

    def __init__(self, *, preview=False):
        super().__init__()
        self.preview = preview
        self.scenario_path = None
        self.nation_data = {}
        self.entries = []
        self.selected = None
        self.chosen_country = None
        self.clear_pending_country = False
        self.images = {}
        # The main menu's background. None before the selector first opens.
        self.background = None
        # The panel behind the title and country buttons. refresh_ui sizes it.
        self.panel_rect = pygame.Rect(0, 0, 0, 0)

    def on_enter(self, app, previous):
        if previous is app.states.get("MAP"):
            self.back_state = "MAP"
            self.scenario_path = None
            self.bg_color = app.states["NEW_GAME"].bg_color
            self.show(previous.world.nation_data, previous.playable_interesting_countries,
                      app.states["MENU"].standalone_settings, initial_country=previous.pending_selection)
            return
        self.scenario_path, nation_data, entries = previous.country_selection
        previous.country_selection = None
        if previous is app.states.get("NEW_GAME"):
            self.back_state = "NEW_GAME"
            self.bg_color = previous.bg_color
            self.show(nation_data, entries)
        else:
            self.back_state = "MENU"
            self.show(nation_data, entries, previous.standalone_settings)

    def show(self, nation_data, entries, settings=None, *, initial_country=None):
        """Show the recommendations with the first country selected."""
        self.background = StandaloneBackground(settings) if settings is not None else None
        self.nation_data, self.entries = nation_data, entries
        self.images = {entry["country"]: self._images(entry["country"]) for entry in self.entries}
        self.selected = self.entries[0]["country"] if self.entries else None
        if initial_country in self.images:
            self.selected = initial_country
        self.chosen_country = None
        self.clear_pending_country = False
        self.refresh_ui()

    def _images(self, country):
        record = self.nation_data.get(country, {})
        portrait = queries.decode_b64_to_surf(record.get("portrait_data", "DEFAULT"), c.PORTRAIT_SIZE,
                                              is_portrait=True, country_name=country)
        flag = queries.decode_b64_to_surf(record.get("flag_data", "DEFAULT"), c.FLAG_SIZE, country_name=country)
        large_portrait = pygame.transform.scale(
            portrait, (c.PORTRAIT_SIZE[0] * MAJOR_PORTRAIT_SCALE, c.PORTRAIT_SIZE[1] * MAJOR_PORTRAIT_SCALE))
        return {"portrait": large_portrait, "card_flag": pygame.transform.scale(flag, MAJOR_FLAG_SIZE), "flag": flag}

    def name(self, country):
        return queries.get_country_display_name(country, self.nation_data)

    def _card_image(self, country):
        """Portrait, flag, and name stacked into one major country card."""
        images = self.images[country]
        width = MAJOR_CARD_SIZE[0] - 10
        name = fonts.get("small").render(text_utils.fit_text(self.name(country), fonts.get("small"), width),
                                         True, TEXT_COLOR)
        parts = (images["portrait"], images["card_flag"], name)
        card = pygame.Surface((width, sum(part.get_height() for part in parts) + 2 * CARD_GAP), pygame.SRCALPHA)
        y = 0
        for part in parts:
            card.blit(part, part.get_rect(midtop=(width // 2, y)))
            y += part.get_height() + CARD_GAP
        return card

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]
        majors = [entry for entry in self.entries if entry["rank"] == "major"]
        minors = [entry for entry in self.entries if entry["rank"] == "minor"]

        # Other Countries sits after the major cards, so the row holds one more card than there are majors.
        available = c.SCREEN_WIDTH - 2 * SIDE_MARGIN
        card_width = min(MAJOR_CARD_SIZE[0], (available - len(majors) * CARD_GAP) // (len(majors) + 1))
        row_width = (len(majors) + 1) * card_width + len(majors) * CARD_GAP
        x = (c.SCREEN_WIDTH - row_width) // 2
        for entry in majors:
            country = entry["country"]
            self.elements.append(Button(x, MAJOR_TOP, (card_width, MAJOR_CARD_SIZE[1]),
                                        toggle_color(country == self.selected), self.name(country),
                                        lambda country=country: self.select(country),
                                        image=self._card_image(country), show_text=False))
            x += card_width + CARD_GAP
        other = Button(x, MAJOR_TOP, (card_width, MAJOR_CARD_SIZE[1]), "blue", "Other Countries",
                       self.choose_on_map)
        other.fit_text = True
        other.apply_state(enabled=not self.preview, color="blue")
        self.elements.append(other)

        per_row = max(1, (available + CARD_GAP) // (MINOR_BUTTON_SIZE[0] + CARD_GAP))
        for index, entry in enumerate(minors):
            row, column = divmod(index, per_row)
            count = min(per_row, len(minors) - row * per_row)
            left = (c.SCREEN_WIDTH - (count * MINOR_BUTTON_SIZE[0] + (count - 1) * CARD_GAP)) // 2
            country = entry["country"]
            self.elements.append(Button(left + column * (MINOR_BUTTON_SIZE[0] + CARD_GAP),
                                        MINOR_TOP + row * (MINOR_BUTTON_SIZE[1] + CARD_GAP),
                                        MINOR_BUTTON_SIZE, toggle_color(country == self.selected),
                                        self.name(country), lambda country=country: self.select(country),
                                        image=self.images[country]["flag"], show_text=False))

        select_height = c.SIZES["medium"][1]
        select = Button("centered", c.SCREEN_HEIGHT - SELECT_BUTTON_BOTTOM_MARGIN - select_height, "medium",
                        "green", "Select Country", self.start)
        select.apply_state(enabled=self.selected is not None and not self.preview, color="green")
        self.elements.append(select)

        # The main menu's button panel sits behind the title and every country button.
        font = fonts.get(self.title_preset)
        title = pygame.Rect(0, self.title_y, font.size(self.title)[0], font.get_height())
        title.centerx = c.SCREEN_WIDTH // 2
        cards = [button for button in self.elements if button.rect.top >= MAJOR_TOP and button is not select]
        self.panel_rect = title.unionall([button.rect for button in cards]).inflate(
            2 * MENU_BUTTON_PANEL_PADDING, 2 * MENU_BUTTON_PANEL_PADDING)

    def select(self, country):
        self.selected = country
        self.refresh_ui()

    def start(self):
        """Open the map with the selected country ready to confirm."""
        if self.preview:
            return
        self.chosen_country = self.selected
        self.go_to("MAP")

    def choose_on_map(self):
        """Go to the map so the player can choose any playable country."""
        if self.preview:
            return
        self.chosen_country = None
        self.clear_pending_country = self.back_state == "MAP"
        self.go_to("MAP")

    def prepare_map(self, app):
        if self.back_state != "MAP":
            map_launch.open_new_map(app, load_path=self.scenario_path, is_scenario=True)
        self._apply_country_choice(app.states["MAP"])
        return True

    def _apply_country_choice(self, map_screen):
        if self.chosen_country:
            player_setup.preselect_player_country(map_screen, self.chosen_country)
        elif self.clear_pending_country and map_screen.pending_selection:
            player_setup.cancel_selection(map_screen, sound_kind=None)

    def prepare_map_steps(self, app):
        if self.back_state == "MAP":
            return None
        steps = map_launch.open_new_map_steps(app, load_path=self.scenario_path, is_scenario=True)

        def load_then_preselect():
            loaded = yield from steps
            if loaded:
                self._apply_country_choice(app.states["MAP"])
            return loaded

        return LoadingSteps(load_then_preselect(), steps.total)

    def draw_background(self, surface):
        if self.background is None:
            super().draw_background(surface)
        else:
            self.background.draw(surface)
        # Drawn here, before the title, so the title and buttons sit on the panel.
        draw_pixel_panel(surface, self.panel_rect, MENU_BUTTON_PANEL_COLOR, MENU_BUTTON_PANEL_BORDER_COLOR,
                         gradient_strength=MENU_BUTTON_PANEL_GRADIENT_STRENGTH,
                         border_width=MENU_BUTTON_PANEL_BORDER_WIDTH)

    def additional_draw(self, surface):
        entry = next((entry for entry in self.entries if entry["country"] == self.selected), None)
        if entry is None:
            return
        country = entry["country"]
        info = pygame.Rect(SIDE_MARGIN, INFO_TOP, INFO_PANEL_WIDTH, INFO_HEIGHT)
        history = pygame.Rect(info.right + CARD_GAP, INFO_TOP,
                              c.SCREEN_WIDTH - SIDE_MARGIN - info.right - CARD_GAP, INFO_HEIGHT)
        for rect in (info, history):
            draw_pixel_panel(surface, rect, PANEL_COLOR, PANEL_BORDER_COLOR)

        portrait = self.images[country]["portrait"]
        surface.blit(portrait, (info.x + INFO_PADDING, info.y + INFO_PADDING))
        text_x = info.x + 2 * INFO_PADDING + portrait.get_width()
        text_width = info.right - INFO_PADDING - text_x
        record = self.nation_data.get(country, {})
        leader = " ".join(part for part in (record.get("leader_title", ""), record.get("leader_name", "")) if part)
        y = info.y + INFO_PADDING
        for text, preset, color in ((self.name(country), "heading2", TEXT_COLOR), (leader, "normal", MUTED_TEXT_COLOR)):
            if text:
                font = fonts.get(preset)
                surface.blit(font.render(text_utils.fit_text(text, font, text_width), True, color), (text_x, y))
                y += font.get_height() + 6

        font = fonts.get("normal")
        lines = text_utils.wrap_text(entry["description"], font, history.width - 2 * INFO_PADDING,
                                     max_lines=(history.height - 2 * INFO_PADDING) // font.get_linesize(),
                                     ellipsis=c.ELLIPSIS)
        for index, line in enumerate(lines):
            surface.blit(font.render(line, True, TEXT_COLOR),
                         (history.x + INFO_PADDING, history.y + INFO_PADDING + index * font.get_linesize()))

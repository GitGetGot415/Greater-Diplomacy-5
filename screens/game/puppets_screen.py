import copy
import pygame
import data.constants as c
from data import queries
from ui.dialogs import pickers
from ui.widgets import flag_icons
from ui.navigation.modal_screen import ModalScreen
from ui.navigation.screen import MapOverlayScreen, Screen
from ui.widgets.ui_elements import Button, Slider, make_back_button, make_choice_button, make_toggle_button, on_off_color
from ui.rendering.font_manager import fonts
from ui.rendering import map_renderer, overlay_renderer, refresh_map, unit_boxes
from ui.bars import ui_bars
from ui.background_styles import PUPPET_PANEL_STYLES
from ui.navigation.screen_runner import _run_pygame_sub_screen
from ui.widgets.text_utils import fit_text, wrap_text

from data.io import country_io
from map_logic.diplomacy.player_diplomacy_actions import can_edit_diplomacy
from map_logic.diplomacy import diplomacy_messages, diplomacy_processor, puppet_actions
from data.number_utils import count_label


class Puppets_Screen(Screen):
    back_state = "MAP"
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_INFO
    PANEL_STYLE = PUPPET_PANEL_STYLES["subjects"]
    TITLE_PRESET = "heading1"
    TITLE_Y_OFFSET = 20
    PANEL_SIZE = (960, 520)
    PADDING = 24
    HEADER_HEIGHT = 84
    LIST_WIDTH = 280
    COLUMN_GAP = 24
    CONTROL_GAP = 16
    CONTROL_HEIGHT = 40
    CREATE_BUTTON_WIDTH = 180
    ROW_HEIGHT = 60
    ROW_GAP = 6
    ROW_TEXT_PADDING = 24
    ROW_FLAG_SIZE = (30, 20)
    ROW_FLAG_GAP = 10
    SCROLLBAR_WIDTH = 12
    SCROLLBAR_GAP = 8
    NAME_HEIGHT = 64
    HEADER_FLAG_SIZE = (72, 48)
    HEADER_FLAG_GAP = 16
    STATUS_HEIGHT = 26
    SIDE_BUTTON_GAP = 8
    RESOURCE_TOP = 160
    RESOURCE_ROW_HEIGHT = 56
    SLIDER_WIDTH = 320
    RESOURCE_TOTAL_GAP = 24
    ACTIONS = (
        ("Edit", None, "blue", "edit_puppet"),
        ("Release", "RELEASE_PUPPET", "orange", "queue_release"),
        ("Annex", "ANNEX_PUPPET", "red", "queue_annex"),
        ("Take Puppets", "TAKE_PUPPETS", "purple", "queue_take_puppets"),
    )

    def __init__(self, map_screen=None):
        super().__init__()
        self.player = None
        self.bg_color = (25, 30, 40)
        self.panel_rect = pygame.Rect((0, 0), self.PANEL_SIZE)
        self.panel_rect.center = (c.SCREEN_WIDTH // 2, c.SCREEN_HEIGHT // 2)
        inner = self.panel_rect.inflate(-2 * self.PADDING, -2 * self.PADDING)
        body_top = self.panel_rect.top + self.HEADER_HEIGHT
        self.list_rect = pygame.Rect(inner.left, body_top, self.LIST_WIDTH,
                                     inner.bottom - body_top - self.CONTROL_HEIGHT - self.CONTROL_GAP)
        self.scroll.content_rect = self.list_rect
        detail_left = self.list_rect.right + self.COLUMN_GAP
        self.detail_rect = pygame.Rect(detail_left, body_top, inner.right - detail_left,
                                      inner.bottom - body_top)
        self.selected_subject = None
        self.scroll.value = 0
        self._projection = None
        self.resource_totals = []
        if map_screen is not None:
            self.start_puppets(map_screen)

    def on_enter(self, app, previous):
        map_screen = app.states["MAP"]
        if (previous is app.states["EDIT_COUNTRY"] and self.map_screen is map_screen
                and self.player == map_screen.session.player_country):
            self.return_from_release()
        else:
            self.start_puppets(map_screen)

    def start_puppets(self, map_screen):
        self.map_screen = map_screen
        self.player = map_screen.session.player_country
        self.selected_subject = None
        self.scroll.value = 0
        self._projection = None
        self.refresh_ui()

    def subjects(self):
        return self.map_screen.world.nation_data.get(self.player, {}).get("puppets", [])

    def owns_subject(self, subject, integrated=False):
        if self.player != self.map_screen.session.player_country:
            return False
        nations = self.map_screen.world.nation_data
        if integrated:
            return queries.controls_integrated_puppet(self.player, subject, nations)
        return subject in self.subjects() and nations.get(subject, {}).get("master") == self.player

    def can_edit_realtime(self):
        return (not (self.map_screen.session.is_editor or self.map_screen.session.tactical_mode)
                and self.player == self.map_screen.session.player_country
                and queries.require_realtime_turn_open(self.map_screen, "subjects"))

    def can_edit_subject(self, subject, integrated=False):
        return self.can_edit_realtime() and self.owns_subject(subject, integrated)

    def select_subject(self, subject):
        if subject not in self.subjects() or subject == self.selected_subject:
            return
        self.selected_subject = subject
        self._projection = None
        self.refresh_ui()

    def refresh_ui(self):
        p = self.panel_rect
        header_y = p.top + self.TITLE_Y_OFFSET
        back = make_back_button(self.exit_screen, pos=(p.left + self.PADDING, header_y))
        self.elements = [back]
        create = Button(p.right - self.PADDING - self.CREATE_BUTTON_WIDTH, header_y,
                        (self.CREATE_BUTTON_WIDTH, self.CONTROL_HEIGHT),
                        "blue", "Create Country", self.open_create_puppet)
        editable = (not (self.map_screen.session.is_editor or self.map_screen.session.tactical_mode)
                    and self.player == self.map_screen.session.player_country
                    and queries.realtime_turn_open(self.map_screen))
        create.apply_state(enabled=editable and queries.can_release_nations_for(self.map_screen, self.player), color="blue")
        self.elements.append(create)
        edit_all = Button(back.rect.right + self.CONTROL_GAP, header_y, "small", "blue", "Edit All", self.open_edit_all)
        edit_all.apply_state(enabled=editable, color="blue")
        self.elements.append(edit_all)
        self.master_label = None
        player_data = self.map_screen.world.nation_data.get(self.player, {})
        master = player_data.get("master", "")
        if master:
            font = fonts.get("normal")
            name = queries.get_country_display_name(master, self.map_screen.world.nation_data)
            text = f"{player_data.get('puppet_type', c.PUPPET_TYPE_AUTONOMOUS)} subject of: {name}"
            self.master_label = font.render(fit_text(text, font, p.width - 2 * self.PADDING),
                                            True, c.UI_TEXT_MUTED)

        subjects = self.subjects()
        if self.selected_subject not in subjects:
            self.selected_subject = subjects[0] if subjects else None
            self._projection = None
        self.scroll.limit = min(0, self.list_rect.height - len(subjects) * self.ROW_HEIGHT)
        self.scroll.value = max(self.scroll.limit, min(0, self.scroll.value))
        row_width = self.list_rect.width - self.SCROLLBAR_WIDTH - self.SCROLLBAR_GAP
        guard = self.content_hover_guard()
        font = fonts.get("normal")
        for index, subject in enumerate(subjects):
            y = self.list_rect.top + index * self.ROW_HEIGHT + self.scroll.value
            if y + self.ROW_HEIGHT <= self.list_rect.top or y >= self.list_rect.bottom:
                continue
            data = self.map_screen.world.nation_data.get(subject, {})
            name = queries.get_country_display_name(subject, self.map_screen.world.nation_data)
            text_width = row_width - self.ROW_TEXT_PADDING - self.ROW_FLAG_SIZE[0] - self.ROW_FLAG_GAP
            label = fit_text(name, font, text_width)
            label += "\n" + data.get("puppet_type", c.PUPPET_TYPE_AUTONOMOUS)
            button = Button(self.list_rect.left, y, (row_width, self.ROW_HEIGHT - self.ROW_GAP),
                            "blue", label, lambda nation=subject: self.select_subject(nation), font_preset="normal",
                            image=flag_icons.flag_surface(subject, self.map_screen.world.nation_data, self.ROW_FLAG_SIZE),
                            sound_kind="select_category")
            button.text_align = "left"
            button.is_selected = subject == self.selected_subject
            button.is_scrollable = True
            button.click_guard = guard
            self.elements.append(button)

        width = (self.list_rect.width - self.CONTROL_GAP) // 2
        for column, (label, direction) in enumerate((("Move Up", -1), ("Move Down", 1))):
            button = Button(self.list_rect.left + column * (width + self.CONTROL_GAP),
                            self.detail_rect.bottom - self.CONTROL_HEIGHT, (width, self.CONTROL_HEIGHT),
                            "blue", label, lambda step=direction: self.move_selected(step), font_preset="normal")
            index = subjects.index(self.selected_subject) if self.selected_subject else -1
            button.apply_state(enabled=editable and self.owns_subject(self.selected_subject)
                               and 0 <= index + direction < len(subjects), color="blue")
            self.elements.append(button)
        self.scroll.track, self.scroll.handle = ui_bars.get_standard_scrollbar_rects(
            self.scroll.value, self.scroll.limit, self.list_rect.right - self.SCROLLBAR_WIDTH,
            self.list_rect.top, self.list_rect.height, self.SCROLLBAR_WIDTH)
        self._prepare_details(editable)

    def _prepare_details(self, editable):
        detail = self.detail_rect
        self.detail_surface = pygame.Surface(detail.size, pygame.SRCALPHA)
        self.resource_totals = []
        subject = self.selected_subject
        font = fonts.get("normal")
        if subject is None:
            text = font.render("You currently control no subjects.", True, c.UI_TEXT_MUTED)
            self.detail_surface.blit(text, (0, 0))
            return

        data = self.map_screen.world.nation_data[subject]
        integrated = data.get("puppet_type") == c.PUPPET_TYPE_INTEGRATED
        name = queries.get_country_display_name(subject, self.map_screen.world.nation_data)
        heading = fonts.get("heading2")
        flag = flag_icons.flag_surface(subject, self.map_screen.world.nation_data, self.HEADER_FLAG_SIZE)
        self.detail_surface.blit(flag, (0, (self.NAME_HEIGHT - flag.get_height()) // 2))
        name_x = self.HEADER_FLAG_SIZE[0] + self.HEADER_FLAG_GAP
        name_width = detail.width - name_x
        lines = wrap_text(name, heading, name_width, break_long_words=True)
        line_height = self.NAME_HEIGHT // 2
        for index, line in enumerate(lines[:2]):
            if index == 1 and len(lines) > 2:
                line = fit_text(" ".join(lines[1:]), heading, name_width)
            self.detail_surface.blit(heading.render(line, True, c.UI_TEXT_BRIGHT), (name_x, index * line_height))

        subject_count = len(data.get("puppets", []))
        info = f"{data.get('puppet_type', c.PUPPET_TYPE_AUTONOMOUS)} | Subjects: {subject_count}"
        self.detail_surface.blit(font.render(info, True, c.COLOR_GOLD_HIGHLIGHT if integrated else c.UI_TEXT_LIGHT),
                                 (0, self.NAME_HEIGHT))
        pending, turns = queries.get_diplomatic_status(self.player, subject, self.map_screen.world.nation_data)
        if pending:
            status = "Pending: " + pending.replace("_", " ").title()
            if turns:
                status += f" ({count_label(turns, 'turn')})"
            self.detail_surface.blit(font.render(fit_text(status, font, detail.width - self.CREATE_BUTTON_WIDTH - self.CONTROL_GAP), True, c.UI_TEXT_MUTED),
                                     (0, self.NAME_HEIGHT + self.STATUS_HEIGHT))

        units_button = Button(detail.right - self.CREATE_BUTTON_WIDTH, detail.top + self.NAME_HEIGHT,
                              (self.CREATE_BUTTON_WIDTH, self.CONTROL_HEIGHT), "blue", "Units",
                              lambda: self.open_divisions(subject))
        units_button.apply_state(enabled=editable and self.owns_subject(subject, integrated=True))
        self.elements.append(units_button)
        territory_button = Button(units_button.rect.x, units_button.rect.bottom + self.SIDE_BUTTON_GAP,
                                  (self.CREATE_BUTTON_WIDTH, self.CONTROL_HEIGHT), "blue", "Territory",
                                  lambda: self.open_territory(subject))
        territory_button.apply_state(enabled=editable and self.owns_subject(subject, integrated=True))
        self.elements.append(territory_button)

        siphon = queries.get_siphon_rates(data) if integrated else {}
        can_edit_siphon = editable and self.owns_subject(subject, integrated=True)
        for index, resource in enumerate(c.ECON_RESOURCE_KEYS):
            slider = Slider(detail.left, detail.top + self.RESOURCE_TOP + index * self.RESOURCE_ROW_HEIGHT,
                            self.SLIDER_WIDTH, resource.title(), min(siphon.get(resource, 0), c.MAX_PUPPET_SIPHON),
                            lambda value, nation=subject, key=resource: self.set_siphon(nation, key, value),
                            visual_max=c.MAX_PUPPET_SIPHON, allowed_max=c.MAX_PUPPET_SIPHON)
            slider.disabled = not can_edit_siphon
            self.elements.append(slider)
        if integrated:
            self._prepare_resource_totals()

        action_width = (detail.width - self.CONTROL_GAP) // 2
        actions_top = detail.bottom - 2 * self.CONTROL_HEIGHT - self.CONTROL_GAP
        for index, (label, action, color, method) in enumerate(self.ACTIONS):
            undo = action is not None and pending == action
            text = ("Undo Take" if action == "TAKE_PUPPETS" else "Undo " + label) if undo else label
            button = Button(detail.left + (index % 2) * (action_width + self.CONTROL_GAP),
                            actions_top + (index // 2) * (self.CONTROL_HEIGHT + self.CONTROL_GAP),
                            (action_width, self.CONTROL_HEIGHT), color, text,
                            lambda callback=getattr(self, method), nation=subject: callback(nation))
            allowed = self.owns_subject(subject, integrated=label != "Release")
            if action == "TAKE_PUPPETS":
                allowed = allowed and bool(subject_count)
            button.apply_state(enabled=editable and allowed, color=color)
            button.fit_text = True
            button.fit_single_line = True
            self.elements.append(button)

    def _prepare_resource_totals(self):
        # The modal pauses map processing. Selection, slider input, and return from release invalidate this cache.
        if self._projection is None:
            self._projection = queries.get_economy_projections(
                self.selected_subject, self.map_screen.world.map_data, self.map_screen.world.nation_data, context=self.map_screen)
        _, _, breakdown = self._projection
        font = fonts.get("normal")
        width = self.detail_rect.width - self.SLIDER_WIDTH - self.RESOURCE_TOTAL_GAP
        self.resource_totals = [font.render(fit_text(
            f"Taking: {queries.format_number(abs(breakdown.get(resource, {}).get('siphon', 0)))}", font, width),
            True, c.UI_TEXT_LIGHT) for resource in c.ECON_RESOURCE_KEYS]

    def _store_siphon(self, puppet, res, slider_val):
        if (not self.can_edit_subject(puppet, integrated=True)
                or res not in c.ECON_RESOURCE_KEYS or not 0 <= slider_val <= c.MAX_PUPPET_SIPHON):
            return False
        queries.get_siphon_rates(self.map_screen.world.nation_data[puppet])[res] = slider_val
        return True

    def set_siphon(self, puppet, res, slider_val):
        if self._store_siphon(puppet, res, slider_val):
            self._projection = None
            self._prepare_resource_totals()

    def integrated_subjects(self):
        return [subject for subject in self.subjects() if self.owns_subject(subject, integrated=True)]

    def set_all_siphons(self, res, slider_val):
        # The totals refresh once, when Edit All closes.
        for puppet in self.integrated_subjects():
            self._store_siphon(puppet, res, slider_val)

    def set_new_puppet_siphon(self, res, slider_val):
        if (not self.can_edit_realtime()
                or res not in c.ECON_RESOURCE_KEYS or not 0 <= slider_val <= c.MAX_PUPPET_SIPHON):
            return
        player_data = self.map_screen.world.nation_data[self.player]
        player_data["new_puppet_siphon_rates"] = {**queries.get_new_puppet_siphon_rates(player_data), res: slider_val}

    def open_edit_all(self):
        if self.can_edit_realtime():
            _run_pygame_sub_screen(self.map_screen, Edit_All_Puppets_Screen(self), on_done=self.return_from_release)

    def move_selected(self, direction):
        subjects = self.subjects()
        if self.selected_subject in subjects:
            self.move_puppet(subjects.index(self.selected_subject), direction)

    def move_puppet(self, index, direction):
        if not self.can_edit_realtime():
            return
        puppets = self.subjects()
        new_index = index + direction
        if (0 <= index < len(puppets) and 0 <= new_index < len(puppets)
                and self.owns_subject(puppets[index])):
            puppets[index], puppets[new_index] = puppets[new_index], puppets[index]
            row_top = new_index * self.ROW_HEIGHT
            self.scroll.value = min(-row_top, max(self.scroll.value,
                self.list_rect.height - row_top - self.ROW_HEIGHT))
        self.refresh_ui()

    def edit_puppet(self, puppet):
        if not self.can_edit_subject(puppet, integrated=True):
            return
        self.map_screen.editing_country = puppet
        self.go_to("EDIT_COUNTRY")

    def queue_annex(self, puppet):
        if not self.can_edit_subject(puppet, integrated=True):
            return
        self.queue_diplomacy_action(puppet, "ANNEX_PUPPET")

    def queue_take_puppets(self, puppet):
        if (not self.can_edit_subject(puppet, integrated=True)
                or not self.map_screen.world.nation_data[puppet].get("puppets")):
            return
        self.queue_diplomacy_action(puppet, "TAKE_PUPPETS")

    def queue_release(self, puppet):
        if not self.can_edit_subject(puppet):
            return
        self.queue_diplomacy_action(puppet, "RELEASE_PUPPET")

    def open_divisions(self, puppet):
        if self.can_edit_subject(puppet, integrated=True):
            screen = Puppet_Divisions_Screen(self.map_screen, puppet)
            _run_pygame_sub_screen(self.map_screen, screen, on_done=self.refresh_ui)

    def open_territory(self, puppet):
        if self.can_edit_subject(puppet, integrated=True):
            screen = Puppet_Territory_Screen(self.map_screen, puppet)
            _run_pygame_sub_screen(self.map_screen, screen, on_done=self.refresh_ui)

    def open_create_puppet(self):
        if (not self.can_edit_realtime()
                or not queries.can_release_nations_for(self.map_screen, self.player)):
            return
        screen = Create_Puppet_Screen(self.map_screen)
        _run_pygame_sub_screen(self.map_screen, screen, on_done=self.return_from_release)

    def return_from_release(self):
        self._projection = None
        self.refresh_ui()

    def additional_events(self, event):
        if event.type == pygame.MOUSEWHEEL and not self.list_rect.collidepoint(pygame.mouse.get_pos()):
            return
        self.handle_list_scroll(event, content=True)

    def additional_draw(self, surface):
        ui_bars.draw_screen_panel(surface, self, "Puppets")
        if self.master_label:
            surface.blit(self.master_label, self.master_label.get_rect(
                midtop=(self.panel_rect.centerx, self.list_rect.top - self.PADDING)))
        surface.blit(self.detail_surface, self.detail_rect)
        for index, label in enumerate(self.resource_totals):
            surface.blit(label, (self.detail_rect.left + self.SLIDER_WIDTH + self.RESOURCE_TOTAL_GAP,
                                 self.detail_rect.top + self.RESOURCE_TOP + index * self.RESOURCE_ROW_HEIGHT))
        self.draw_list_scrollbar(surface, self.list_rect.right - self.SCROLLBAR_WIDTH,
                                 self.list_rect.top, self.list_rect.height, self.SCROLLBAR_WIDTH)


class Edit_All_Puppets_Screen(ModalScreen):
    """Draft siphon rates for every Integrated puppet, and for the ones created later. Save applies them."""
    PANEL_SIZE = (440, 640)
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_INFO
    PANEL_STYLE = PUPPET_PANEL_STYLES["subjects"]
    PADDING = 24
    TITLE_Y_OFFSET = 26
    GROUP_TOPS = (90, 330)
    GROUP_TITLES = ("All Integrated Puppets", "New Integrated Puppets")
    SLIDER_TOP = 70
    SLIDER_ROW_HEIGHT = 56

    def __init__(self, puppets_screen):
        super().__init__(puppets_screen.map_screen, "Edit All")
        self.puppets_screen = puppets_screen
        # One {resource: rate} per group. It holds only the sliders that the player moved.
        self.drafts = ({}, {})
        self.refresh_ui()

    def _saved_rates(self, group):
        puppets = self.puppets_screen
        nations = self.map_screen.world.nation_data
        if group == 0:
            return [queries.get_siphon_rates(nations[subject]) for subject in puppets.integrated_subjects()]
        return [queries.get_new_puppet_siphon_rates(nations[puppets.player])]

    def has_unsaved_changes(self):
        return any(rates.get(resource, 0) != value for group, draft in enumerate(self.drafts)
                   for rates in self._saved_rates(group) for resource, value in draft.items())

    def save(self):
        puppets = self.puppets_screen
        if not puppets.can_edit_realtime():
            return
        for draft, store in zip(self.drafts, (puppets.set_all_siphons, puppets.set_new_puppet_siphon)):
            for resource, value in draft.items():
                store(resource, value)
        self.finish_exit()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, pos=(self.panel_rect.left + self.PADDING,
                                                                 self.panel_rect.top + self.puppets_screen.TITLE_Y_OFFSET))]
        for group, draft in enumerate(self.drafts):
            saved = self._saved_rates(group)
            for index, resource in enumerate(c.ECON_RESOURCE_KEYS):
                self._add_slider(group, index, resource, [draft.get(resource, rates.get(resource, 0)) for rates in saved])
        width, height = c.SIZES["medium"]
        self.elements.append(Button(self.panel_rect.centerx - width // 2, self.panel_rect.bottom - self.PADDING - height,
                                    "medium", "green", "Save Changes", self.save))

    def _add_slider(self, group, index, resource, values):
        rates = [min(value, c.MAX_PUPPET_SIPHON) for value in values]
        label = resource.title()

        def changed(value):
            slider.text = label
            self.drafts[group][resource] = value

        slider = Slider(self.panel_rect.left + self.PADDING,
                        self.panel_rect.top + self.GROUP_TOPS[group] + self.SLIDER_TOP + index * self.SLIDER_ROW_HEIGHT,
                        self.panel_rect.width - 2 * self.PADDING,
                        # A label with a colon replaces the percentage until the slider moves.
                        f"{label}: Mixed" if len(set(rates)) > 1 else label,
                        sum(rates) / len(rates) if rates else 0, changed,
                        visual_max=c.MAX_PUPPET_SIPHON, allowed_max=c.MAX_PUPPET_SIPHON)
        slider.disabled = not rates
        self.elements.append(slider)

    def draw_body(self, surface):
        for title, top in zip(self.GROUP_TITLES, self.GROUP_TOPS):
            self.label(surface, title, (self.panel_rect.left + self.PADDING, self.panel_rect.top + top),
                       c.COLOR_GOLD_HIGHLIGHT, "heading2")


class Create_Puppet_Screen(MapOverlayScreen):
    overlay_alpha = 0
    # Keep the land visible beside the nation creation controls.
    CENTER_PANEL = False
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_INFO_OVER_MAP
    PANEL_STYLE = PUPPET_PANEL_STYLES["release_nations"]
    TITLE_PRESET = "heading2"
    RELEASE_TYPE_Y = 60
    RELEASE_TYPE_BUTTON_SIZE = (125, 40)
    RELEASE_TYPE_BUTTON_GAP = 10
    KEEP_CORES_Y = 110
    ROW_TOP = 170
    ROW_HEIGHT = 50
    ROW_DIVIDER_COLOR = (80, 85, 95)
    CONTENT_TOP = 160
    CONTENT_BOTTOM_GAP = 30
    ROW_TEXT_WIDTH = 272
    ROW_BUTTON_SIZE = (64, 42)
    ROW_BUTTON_GAP = 4
    ROW_ACTION_LABELS = {
        puppet_actions.RELEASE_RESTORE: "Spawn",
        puppet_actions.RELEASE_ADD_LAND: "Add Land",
        puppet_actions.RELEASE_RETURN_LAND: "Return Land",
        puppet_actions.RELEASE_CREATE: "Create Separate",
    }
    RELEASE_TYPE_STYLES = {
        c.PUPPET_TYPE_INTEGRATED: ("yellow", c.COLOR_GOLD_HIGHLIGHT),
        c.PUPPET_TYPE_AUTONOMOUS: ("green", c.COLOR_SUCCESS_GREEN),
        c.PUPPET_RELEASE_INDEPENDENT: ("blue", c.UI_ACCENT_BLUE),
    }
    RELEASE_COLORS = ((255, 105, 180), (105, 255, 180), (105, 180, 255), (255, 255, 105), (255, 150, 100))

    def __init__(self, map_screen, country_id=None):
        super().__init__(map_screen, pygame.Rect(80, 120, 450, c.SCREEN_HEIGHT - 240))
        self.releasing_country = self.player if country_id is None else country_id
        self.keep_cores = False
        self.release_type = c.PUPPET_TYPE_INTEGRATED
        self._preview_inputs = None
        self.refresh_ui()

    def get_panel_title(self):
        return "Create Country: " + queries.get_country_display_name(
            self.releasing_country, self.map_screen.world.nation_data)

    def can_edit_realtime(self):
        if not queries.can_release_nations_for(self.map_screen, self.releasing_country):
            self.map_screen.show_feedback("You cannot create countries from this country.")
            return False
        return can_edit_diplomacy(self.map_screen)

    def set_release_type(self, release_type):
        if not self.can_edit_realtime():
            return
        if release_type not in c.PUPPET_RELEASE_TYPES:
            raise ValueError("Unknown country creation type.")
        self.release_type = release_type
        self.refresh_ui()

    def toggle_keep_cores(self):
        if not self.can_edit_realtime():
            return
        self.keep_cores = not self.keep_cores
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, style="map")]
        enabled = queries.can_release_nations_for(self.map_screen, self.releasing_country)
        width, height = self.RELEASE_TYPE_BUTTON_SIZE
        group_width = len(c.PUPPET_RELEASE_TYPES) * width + (len(c.PUPPET_RELEASE_TYPES) - 1) * self.RELEASE_TYPE_BUTTON_GAP
        start_x = self.panel_rect.centerx - group_width // 2
        for index, release_type in enumerate(c.PUPPET_RELEASE_TYPES):
            button_palette, _ = self.RELEASE_TYPE_STYLES[release_type]
            button = Button(start_x + index * (width + self.RELEASE_TYPE_BUTTON_GAP),
                            self.panel_rect.y + self.RELEASE_TYPE_Y, (width, height), button_palette, release_type,
                            lambda value=release_type: self.set_release_type(value))
            button.apply_state(enabled=enabled, color=button_palette)
            button.is_selected = enabled and self.release_type == release_type
            self.elements.append(button)
        keep = make_toggle_button(self.centered_x("medium"), self.panel_rect.y + self.KEEP_CORES_Y,
                                  "medium", "Keep Cores", self.keep_cores, self.toggle_keep_cores)
        keep.apply_state(enabled=enabled, color=on_off_color(self.keep_cores))
        self.elements.append(keep)

        self.scroll.content_rect = pygame.Rect(self.panel_rect.x + 5, self.panel_rect.y + self.CONTENT_TOP,
                                               self.panel_rect.width - 10,
                                               self.panel_rect.height - self.CONTENT_TOP - self.CONTENT_BOTTOM_GAP)
        world = self.map_screen.world
        queue = world.nation_data.get(self.releasing_country, {}).get("release_puppet_queue", [])
        queued = {entry["core_nation"]: entry for entry in queue}
        self.valid_subjects = sorted(queries.puppet_release_candidates(self.releasing_country, world.map_data,
                                                                       world.nation_data) | set(queued))
        plans, reserved = puppet_actions.queued_puppet_release_plans(world.map_data, world.nation_data,
                                                                    self.releasing_country, queue)
        self.refresh_preview(queue, plans)
        self.scroll.limit = min(0, self.scroll.content_rect.height - len(self.valid_subjects) * self.ROW_HEIGHT)
        self.scroll.value = max(self.scroll.limit, min(0, self.scroll.value))

        self.release_row_surfaces = []
        row_font = fonts.get("normal")
        detail_font = fonts.get("small")
        button_width, button_height = self.ROW_BUTTON_SIZE
        create_x = self.panel_rect.right - button_width - 20
        primary_x = create_x - button_width - self.ROW_BUTTON_GAP
        for index, subject in enumerate(self.valid_subjects):
            entry = queued.get(subject)
            release_type = entry["release_type"] if entry else self.release_type
            plan = plans[subject] if entry else self.plan_release(subject, reserved)
            choose_recipient = not entry and len(plan.matching_subjects) > 1
            display_country = subject if choose_recipient else plan.country or subject
            name = queries.get_country_display_name(display_country, world.nation_data, use_library=True)
            y = self.panel_rect.y + self.ROW_TOP + index * self.ROW_HEIGHT + (self.ROW_HEIGHT - button_height) // 2
            detail = self.release_description(plan, release_type)
            button_palette, queued_color = self.RELEASE_TYPE_STYLES[release_type]
            text_color = queued_color if entry else c.UI_TEXT_LIGHT
            destination = entry.get("destination") if entry else None
            cancel_on_right = isinstance(destination, dict) and destination.get("action") == puppet_actions.RELEASE_CREATE
            primary_action = plan.blocked_action if cancel_on_right else plan.action or plan.blocked_action
            primary_label = self.ROW_ACTION_LABELS.get(primary_action, "Release").replace(" Land", "\nLand")
            create_label = self.ROW_ACTION_LABELS[puppet_actions.RELEASE_CREATE].replace(" ", "\n")
            primary_callback = create_callback = None

            if entry:
                if not plan.action and isinstance(destination, dict):
                    action = self.ROW_ACTION_LABELS.get(destination.get("action"), "Release")
                    target = queries.get_country_display_name(destination.get("country") or subject,
                                                              world.nation_data, use_library=True)
                    name = f"{action} {target}"
                cancel = lambda value=subject: self.cancel_queue(value)
                if cancel_on_right:
                    create_label, create_callback = "Cancel", cancel
                else:
                    primary_label, primary_callback = "Cancel", cancel
            else:
                separate = plan.separate_destination()
                if choose_recipient:
                    primary_callback = lambda value=subject, options=plan: self.choose_release_recipient(value, options)
                elif plan.action:
                    primary_callback = lambda value=subject, target=plan.destination(): self.queue_creation(value, target)
                if separate:
                    create_callback = lambda value=subject, target=separate: self.queue_creation(value, target)
                    if not plan.action:
                        detail = f"{plan.reason} {self.release_count(plan)}."

            self.add_release_button(primary_x, y, primary_label, primary_callback, enabled and primary_callback is not None,
                                    "red" if entry and not cancel_on_right else button_palette)
            self.add_release_button(create_x, y, create_label, create_callback, enabled and create_callback is not None,
                                    "red" if cancel_on_right else button_palette, font_preset="button_small" if cancel_on_right else "small")

            self.release_row_surfaces.append((
                row_font.render(fit_text(name, row_font, self.ROW_TEXT_WIDTH), True, text_color),
                detail_font.render(fit_text(detail, detail_font, self.ROW_TEXT_WIDTH), True, text_color),
            ))

    def plan_release(self, subject, reserved):
        world = self.map_screen.world
        return puppet_actions.plan_puppet_release(world.map_data, world.nation_data, self.releasing_country, subject,
                                                  self.release_type, self.keep_cores, reserved=reserved)

    def choose_release_recipient(self, subject, plan):
        if not self.can_edit_realtime():
            return

        def selected(country):
            self.queue_creation(subject, {"action": puppet_actions.RELEASE_ADD_LAND, "country": country})

        items = queries.country_picker_items(plan.matching_subjects, self.map_screen.world.nation_data)
        pickers.open_listbox_selector(self, "Add Land", f"Transfer {self.release_count(plan)}. Select the recipient.", items, selected)

    def add_release_button(self, x, y, label, callback, enabled, palette, *, font_preset="button_small"):
        button = Button(x, y + self.scroll.value, self.ROW_BUTTON_SIZE, palette, label, callback, font_preset=font_preset)
        button.apply_state(enabled=enabled, color=palette)
        button.is_scrollable = True
        button.click_guard = self.content_hover_guard()
        button.base_y = y
        self.elements.append(button)

    @staticmethod
    def release_count(plan):
        count = len(plan.provinces)
        return f"{count} {'province' if count == 1 else 'provinces'}"

    def release_description(self, plan, release_type):
        if not plan.action:
            return plan.reason
        kind = f" · {release_type}" if plan.action != puppet_actions.RELEASE_RETURN_LAND else ""
        return f"{self.ROW_ACTION_LABELS[plan.action]} · {self.release_count(plan)}{kind}"

    def refresh_preview(self, queue, plans):
        if not queue:
            self._preview_inputs = None
            self.preview_map = None
            return
        world = self.map_screen.world
        master = self.releasing_country
        master_color = world.nation_data.get(master, {}).get("color", country_io.DEFAULT_NATION_COLOR)[:3]
        palette = sorted(self.RELEASE_COLORS, reverse=True,
                         key=lambda color: sum((channel - base) ** 2 for channel, base in zip(color, master_color)))
        colors = {entry["core_nation"]: palette[index % len(palette)] for index, entry in enumerate(queue)}
        owner_colors = {master: master_color}
        transfers = {}
        for subject, plan in plans.items():
            if not plan.action:
                continue
            owner = plan.country or ("release", subject)
            owner_colors.setdefault(owner, colors[subject])
            transfers.update((province["id"], owner) for province in plan.provinces)
        if not transfers:
            self._preview_inputs = None
            self.preview_map = None
            return

        inputs = (self.map_screen.id_map, self.map_screen._presentation_cache_revision, owner_colors, transfers)
        if inputs == self._preview_inputs:
            return
        self.preview_map = refresh_map.build_ownership_preview_map(self.map_screen, owner_colors, transfers)
        self._preview_inputs = inputs

    def update(self):
        super().update()
        for element in self.elements:
            if getattr(element, "is_scrollable", False):
                element.rect.y = element.base_y + self.scroll.value

    def queue_creation(self, subject, destination=None):
        if not self.can_edit_realtime():
            return
        country = self.map_screen.world.nation_data[self.releasing_country]
        queue = country.get("release_puppet_queue", [])
        order = {"core_nation": subject, "keep_cores": self.keep_cores, "release_type": self.release_type}
        if destination is not None:
            order["destination"] = destination
        try:
            canonical = puppet_actions.canonical_puppet_release_queue(
                self.map_screen.world.map_data, self.map_screen.world.nation_data,
                self.releasing_country, queue + [order], queue)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            self.refresh_ui()
            return
        country.setdefault("release_puppet_queue", [])[:] = canonical
        self.map_screen.show_feedback("Release queued (1 turn).")
        self.refresh_ui()

    def cancel_queue(self, subject):
        if not self.can_edit_realtime():
            return
        queue = self.map_screen.world.nation_data[self.releasing_country].get("release_puppet_queue", [])
        queue[:] = [entry for entry in queue if entry["core_nation"] != subject]
        self.refresh_ui()

    def draw_overlay_map(self, surface):
        if self.preview_map is None:
            super().draw_overlay_map(surface)
        else:
            refresh_map.draw_ownership_preview_map(surface, self.map_screen, self.preview_map, show_names=False)

    def draw_content(self, surface):
        self.draw_panel(surface)
        if not self.valid_subjects:
            font = fonts.get("normal")
            surface.blit(font.render("No countries available to create.", True, c.UI_TEXT_MUTED),
                         (self.panel_rect.x + 30, self.panel_rect.y + self.ROW_TOP))
        else:
            with ui_bars.clip_scroll_region(surface, self.scroll.content_rect):
                for index, (name, detail) in enumerate(self.release_row_surfaces):
                    y = self.panel_rect.y + self.ROW_TOP + index * self.ROW_HEIGHT + self.scroll.value
                    surface.blit(name, (self.panel_rect.x + 20, y + 3))
                    surface.blit(detail, (self.panel_rect.x + 20, y + 24))
                    if index < len(self.release_row_surfaces) - 1:
                        divider_y = y + self.ROW_HEIGHT - 1
                        pygame.draw.line(surface, self.ROW_DIVIDER_COLOR,
                                         (self.panel_rect.left + 20, divider_y), (self.panel_rect.right - 20, divider_y))
        self.draw_list_scrollbar(surface, self.panel_rect.right - 15, self.scroll.content_rect.y,
                                 self.scroll.content_rect.height, width=10)


class Puppet_Divisions_Screen(MapOverlayScreen):
    """Choose divisions on the same map and camera used by the live game."""

    overlay_alpha = 0
    BAR_HEIGHT = 48
    CARD_WIDTH = 272
    CARD_HEIGHT = 38
    CARD_ROWS = 6
    SCROLLBAR_WIDTH = 12
    TAKE = puppet_actions.TAKE_DIVISION_COMMAND
    RETURN = puppet_actions.RETURN_DIVISION_COMMAND

    def __init__(self, map_screen, subject):
        super().__init__(map_screen)
        self.subject = subject
        self.original_camera = map_screen.camera
        self.preview_camera = copy.deepcopy(map_screen.camera)
        world = map_screen.world
        self.color = map_screen.nation_colors.get(subject, c.UI_TEXT_LIGHT)
        self.preview = refresh_map.build_ownership_preview_map(map_screen, {subject: self.color}, {})
        self.title = queries.get_country_display_name(subject, world.nation_data)
        pending = self.pending()
        self.action = pending.get("action") if pending.get("action") in puppet_actions.DIVISION_COMMAND_ACTIONS else self.TAKE
        self.selected = set()
        self.hitboxes = []
        self.stack = ()
        self.refresh_stacks()
        map_screen.camera = self.preview_camera
        if not map_screen.focus_camera_on_country(subject) and self.stacks:
            map_screen.focus_camera_on_position(self.stacks[0][0])
        self.refresh_ui()

    def refresh_stacks(self):
        world = self.map_screen.world
        self.stacks = []
        self.hitboxes.clear()
        for province in world.map_data.values():
            units = [unit for unit in province.get("units", ()) if self.can_select(unit)
                     and queries.is_unit_visible_on_map(unit, self.player, province, world.nation_data, self.map_screen.visible_provinces)]
            if units:
                best = queries.get_best_unit_by_defense_then_attack_then_speed(units)
                if best:
                    self.stacks.append((province["center"], units, unit_boxes.unit_symbol_name(best)))

    def pending(self):
        return diplomacy_messages.get_pending(self.map_screen.world.nation_data, self.player, self.subject)

    def close_stack(self):
        self.stack = ()
        self.panel_rect = None
        self.scroll.content_rect = None
        self.scroll.value = 0
        self.scroll.track = self.scroll.handle = None

    def choose_action(self, action):
        self.action = action
        self.selected.clear()
        self.close_stack()
        self.refresh_stacks()
        self.refresh_ui()

    def can_select(self, unit):
        return puppet_actions.division_command_eligible(
            unit, self.player, self.subject, self.map_screen.world.nation_data, self.action)

    def toggle_division(self, unit):
        if not self.can_select(unit):
            return
        self.selected.symmetric_difference_update((unit["unit_id"],))
        self.refresh_ui()

    def open_stack(self, position, units):
        self.close_stack()
        if len(units) == 1:
            self.toggle_division(units[0])
            self.refresh_ui()
            return
        self.stack = units
        height = self.CARD_HEIGHT * min(len(units), self.CARD_ROWS)
        self.panel_rect = pygame.Rect(position, (self.CARD_WIDTH, height))
        self.panel_rect.clamp_ip(pygame.Rect(0, self.BAR_HEIGHT, c.SCREEN_WIDTH, c.SCREEN_HEIGHT - 2 * self.BAR_HEIGHT))
        self.scroll.content_rect = self.panel_rect
        self.scroll.limit = height - len(units) * self.CARD_HEIGHT
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, pos=(12, 8))]
        for index, (action, label) in enumerate(((self.TAKE, "Available"), (self.RETURN, "Under Your Command"))):
            self.elements.append(make_choice_button(c.SCREEN_WIDTH - 428 + index * 208, 8, (200, 32), label,
                                                    self.action == action, lambda value=action: self.choose_action(value), font_preset="small"))
        pending = self.pending()
        undo = pending.get("action") == self.action and pending.get("turns", 0) == 0
        label = "Take Command" if self.action == self.TAKE else "Return Command"
        commit = Button(c.SCREEN_WIDTH - 256, c.SCREEN_HEIGHT - 40, (244, 32), "blue",
                        f"Undo {label}" if undo else f"{label} ({len(self.selected)})", self.commit, font_preset="small")
        commit.apply_state(enabled=undo or bool(self.selected))
        self.elements.append(commit)
        if self.stack:
            guard = self.content_hover_guard()
            for index, unit in enumerate(self.stack):
                y = self.panel_rect.top + self.scroll.value + index * self.CARD_HEIGHT
                if y >= self.panel_rect.bottom or y + self.CARD_HEIGHT <= self.panel_rect.top:
                    continue
                name = unit.get("custom_name") or queries.get_unit_display_name(unit["type"], context=self.map_screen)
                card = make_choice_button(self.panel_rect.left, y, (self.CARD_WIDTH - self.SCROLLBAR_WIDTH, self.CARD_HEIGHT),
                                          name, unit.get("unit_id") in self.selected, lambda value=unit: self.toggle_division(value),
                                          enabled=self.can_select(unit), font_preset="small")
                card.fit_text = True
                card.is_scrollable = True
                card.click_guard = guard
                self.elements.append(card)

    def commit(self):
        world = self.map_screen.world
        if (self.player != self.map_screen.session.player_country or not self.map_screen.can_select_map_units()
                or self.map_screen.session.tactical_mode
                or not queries.controls_integrated_puppet(self.player, self.subject, world.nation_data)):
            self.map_screen.show_feedback("Division command is unavailable.")
            return
        taking = self.action == self.TAKE
        message = "We are taking command of the selected divisions." if taking else "We are returning command of the selected divisions."
        previous = self.pending()
        result = diplomacy_processor.toggle_diplomacy_action(
            self.map_screen, self.player, self.subject, self.action, message,
            parameters={"unit_ids": sorted(self.selected)})
        self.map_screen.show_feedback(result)
        if self.pending() != previous:
            self.map_screen.invalidate_map_presentation_cache()
            self.selected.clear()
            self.close_stack()
        self.refresh_ui()

    def finish_exit(self):
        self.map_screen.camera = self.original_camera
        super().finish_exit()

    def exit_screen(self):
        if self.stack:
            self.close_stack()
            self.refresh_ui()
        else:
            super().exit_screen()

    def is_over_ui(self, pos=None):
        pos = pygame.mouse.get_pos() if pos is None else pos
        return (pos[1] < self.BAR_HEIGHT or pos[1] >= c.SCREEN_HEIGHT - self.BAR_HEIGHT
                or bool(self.panel_rect and self.panel_rect.collidepoint(pos)))

    def touch_map_at(self, position):
        return None if self.is_over_ui(position) else self.map_screen

    def additional_events(self, event):
        pos = getattr(event, "pos", pygame.mouse.get_pos())
        if self.panel_rect and (self.panel_rect.collidepoint(pos) or self.scroll.bar_drag or self.is_content_dragging()):
            if self.handle_list_scroll(event, content=True):
                return
        on_ui = self.is_over_ui(pos)
        if not on_ui or event.type == pygame.MOUSEBUTTONUP:
            self.map_screen.camera.handle_input(event, self.map_screen, on_ui, allow_right_drag=True)
        if not on_ui and event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            for rect, units in reversed(self.hitboxes):
                if rect.collidepoint(pos):
                    self.open_stack(pos, units)
                    break
            else:
                self.close_stack()
                self.refresh_ui()

    def draw_overlay_map(self, surface):
        map_renderer.draw_base_map(self.map_screen, surface, self.preview)

    def draw_content(self, surface):
        map_screen = self.map_screen
        world = map_screen.world
        self.hitboxes.clear()
        pending = self.pending()
        pending_ids = set(pending.get("parameters", {}).get("unit_ids", ())) if pending.get("action") in puppet_actions.DIVISION_COMMAND_ACTIONS else set()
        offsets = (0, -world.map_w, world.map_w) if world.loop_map else (0,)
        width, height, _scale = unit_boxes.unit_box_size(map_screen)
        for center, units, symbol in self.stacks:
            keys = {unit.get("unit_id") for unit in units}
            border = c.COLOR_GOLD_HIGHLIGHT if keys & self.selected else c.UI_ACCENT_BLUE if keys & pending_ids else self.color
            icon = unit_boxes.unit_box(symbol, border, len(units), False, (width, height), owner=self.subject)
            for offset in offsets:
                rect = icon.get_rect(center=queries.world_to_screen(center, map_screen, offset))
                if rect.colliderect(surface.get_rect()):
                    surface.blit(icon, rect)
                    self.hitboxes.append((rect, units))
        for y in (0, c.SCREEN_HEIGHT - self.BAR_HEIGHT):
            ui_bars.draw_translucent_panel(surface, pygame.Rect(0, y, c.SCREEN_WIDTH, self.BAR_HEIGHT), (28, 32, 42, 235))
        font = fonts.get("normal")
        surface.blit(font.render(fit_text(self.title, font, c.SCREEN_WIDTH - 560), True, c.UI_TEXT_LIGHT), (124, 12))
        if pending_ids:
            surface.blit(font.render(f"Pending divisions: {len(pending_ids)}", True, c.UI_TEXT_LIGHT), (16, c.SCREEN_HEIGHT - 35))
        if self.panel_rect:
            ui_bars.draw_translucent_panel(surface, self.panel_rect, (28, 32, 42, 235))
            self.draw_list_scrollbar(surface, self.panel_rect.right - self.SCROLLBAR_WIDTH,
                                     self.panel_rect.top, self.panel_rect.height, self.SCROLLBAR_WIDTH)


class Puppet_Territory_Screen(MapOverlayScreen):
    """Choose a puppet's provinces on the same map and camera used by the live game."""

    overlay_alpha = 0
    BAR_HEIGHT = Puppet_Divisions_Screen.BAR_HEIGHT
    SELECTION_MARKER_RADIUS = 7
    ACTION = puppet_actions.TAKE_PUPPET_TERRITORY

    def __init__(self, map_screen, subject):
        super().__init__(map_screen)
        self.subject = subject
        self.original_camera = map_screen.camera
        self.preview_camera = copy.deepcopy(map_screen.camera)
        self.color = map_screen.nation_colors.get(subject, c.UI_TEXT_LIGHT)
        self.preview = refresh_map.build_ownership_preview_map(map_screen, {subject: self.color}, {})
        self.title = queries.get_country_display_name(subject, map_screen.world.nation_data)
        self.selected = set()
        map_screen.camera = self.preview_camera
        map_screen.focus_camera_on_country(subject)
        self.refresh_ui()

    def pending(self):
        return diplomacy_messages.get_pending(self.map_screen.world.nation_data, self.player, self.subject)

    def pending_ids(self):
        pending = self.pending()
        return set(pending.get("parameters", {}).get("province_ids", ())) if pending.get("action") == self.ACTION else set()

    def drafted(self):
        """Whether an unsent territory declaration to this puppet is waiting for the turn."""
        pending = self.pending()
        return pending.get("action") == self.ACTION and pending.get("turns", 0) == 0

    def toggle_province(self, province):
        # A drafted declaration fixes the selection until it is undone.
        if self.drafted() or not puppet_actions.puppet_territory_eligible(province, self.subject):
            return
        self.selected.symmetric_difference_update((province["id"],))
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, pos=(12, 8))]
        undo = self.drafted()
        commit = Button(c.SCREEN_WIDTH - 256, c.SCREEN_HEIGHT - 40, (244, 32), "blue",
                        "Undo Take Territory" if undo else f"Take Territory ({len(self.selected)})",
                        self.commit, font_preset="small")
        commit.apply_state(enabled=undo or bool(self.selected))
        self.elements.append(commit)

    def commit(self):
        world = self.map_screen.world
        if (self.player != self.map_screen.session.player_country or not self.map_screen.can_select_map_units()
                or self.map_screen.session.tactical_mode
                or not queries.controls_integrated_puppet(self.player, self.subject, world.nation_data)):
            self.map_screen.show_feedback("Taking territory is unavailable.")
            return
        previous = self.pending()
        # Undo returns the drafted provinces to the selection; a new draft holds them instead.
        restored = self.pending_ids() if self.drafted() else set()
        result = diplomacy_processor.toggle_diplomacy_action(
            self.map_screen, self.player, self.subject, self.ACTION, "We are taking the selected territory.",
            parameters={"province_ids": sorted(self.selected)})
        self.map_screen.show_feedback(result)
        if self.pending() != previous:
            self.selected = restored
        self.refresh_ui()

    def finish_exit(self):
        self.map_screen.camera = self.original_camera
        super().finish_exit()

    def is_over_ui(self, pos=None):
        pos = pygame.mouse.get_pos() if pos is None else pos
        return pos[1] < self.BAR_HEIGHT or pos[1] >= c.SCREEN_HEIGHT - self.BAR_HEIGHT

    def touch_map_at(self, position):
        return None if self.is_over_ui(position) else self.map_screen

    def additional_events(self, event):
        pos = getattr(event, "pos", pygame.mouse.get_pos())
        on_ui = self.is_over_ui(pos)
        if not on_ui or event.type == pygame.MOUSEBUTTONUP:
            self.map_screen.camera.handle_input(event, self.map_screen, on_ui, allow_right_drag=True)
        if not on_ui and event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            province = self.get_clicked_province(pos)
            if province:
                self.toggle_province(province)

    def draw_overlay_map(self, surface):
        map_renderer.draw_base_map(self.map_screen, surface, self.preview)

    def draw_content(self, surface):
        pending_ids = self.pending_ids()
        for province_id, color in ([(key, c.UI_ACCENT_BLUE) for key in pending_ids - self.selected]
                                   + [(key, c.COLOR_GOLD_HIGHLIGHT) for key in self.selected]):
            overlay_renderer.draw_map_highlight(surface, self.map_screen, province_id, color,
                                                base_radius=self.SELECTION_MARKER_RADIUS)
        for y in (0, c.SCREEN_HEIGHT - self.BAR_HEIGHT):
            ui_bars.draw_translucent_panel(surface, pygame.Rect(0, y, c.SCREEN_WIDTH, self.BAR_HEIGHT), (28, 32, 42, 235))
        font = fonts.get("normal")
        surface.blit(font.render(fit_text(self.title, font, c.SCREEN_WIDTH - 560), True, c.UI_TEXT_LIGHT), (124, 12))
        if pending_ids:
            surface.blit(font.render(f"Pending provinces: {len(pending_ids)}", True, c.UI_TEXT_LIGHT), (16, c.SCREEN_HEIGHT - 35))


def open_puppets_menu(map_screen):
    if map_screen.session.player_country == "Spectator":
        if (map_screen.session.is_networked
                or map_screen.session.is_editor or map_screen.session.tactical_mode):
            map_screen.show_feedback("Spectators can create countries only in a local strategic game.")
            return

        def selected(country_id):
            if queries.can_release_nations_for(map_screen, country_id):
                _run_pygame_sub_screen(map_screen, Create_Puppet_Screen(map_screen, country_id))

        countries = sorted(queries.get_living_nations(map_screen.world.map_data))
        pickers.open_listbox_selector(map_screen, "Create Country", "Choose the country to create a new country from:",
                                      queries.country_picker_items(countries, map_screen.world.nation_data), selected,
                                      close_on_select=False)
        return
    map_screen.change_state("PUPPETS")

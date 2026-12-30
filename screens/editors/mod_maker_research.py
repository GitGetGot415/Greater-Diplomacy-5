"""The Mod Maker's view of one research: its place, year, and size, with a preview of the whole tab.

The preview uses the same button sizes as the research screen. The player drags a button to another row or year, and
drags its corner to change its size. A click on the button of another research opens that one.
"""

import copy
from typing import NamedTuple

import pygame

import data.constants as c
from data import mod_changes, queries, research_display
from data.number_utils import count_label
from screens.editors.mod_maker_list import ACCENT_COLORS, PLAIN_COLORS
from screens.game.research import NodeLook, entity_name, node_look
from ui import sound_effects
from ui.background_styles import EDITOR_PANEL_STYLES
from ui.dialogs import pickers
from ui.rendering.font_manager import fonts
from ui.widgets.scroll_state import ScrollState
from ui.widgets.ui_elements import TextField, draw_pixel_background, draw_pixel_panel


class Node(NamedTuple):
    """One button of the preview. The rectangle has no scroll."""
    tech: str
    level: int
    rect: pygame.Rect
    look: NodeLook


class ResearchView:
    """The place and size of the open item's research."""
    #: (key, label, width) of the fields, from left to right. The years are different for all levels and for one level.
    ALL_YEARS_FIELDS, ONE_YEAR_FIELDS = (("first", "First Year", 80), ("gap", "Years Between", 100)), (("year", "Year", 80),)
    ROW_FIELD, SIZE_FIELDS = ("row", "Row", 60), (("width", "Width", 80), ("height", "Height", 80), ("icon_scale", "Icon Size", 80))
    TAB_W, GAP, FIELDS_H, AXIS_H = 130, 14, 62, 26
    #: The part of the research screen that the preview shows, from the first row to below the last one.
    TOP, HEIGHT = 160, 480
    CORNER, THRESHOLD, WHEEL_STEP = 14, 4, 70
    OVERLAP_COLOR = c.UI_COLORS["red"][1]

    def __init__(self, maker):
        self.maker = maker
        self.nodes = []
        #: {research: the number of the level that the player changes, or 0 for all levels}
        self._levels = {}
        #: The (research, level) that the preview showed last in its center. The level is 0 for all levels.
        self._centered = None
        self.scroll = ScrollState("x")
        self._drag = None
        self._problem = None

    # ------------------------------------------------------------------ #
    #                              THE DRAFT                              #
    # ------------------------------------------------------------------ #

    @property
    def tech(self):
        return self.maker.content.techs(self.maker.category, self.maker.item)[0]

    @property
    def level(self):
        """The number of the level that the fields show, or 1 for all levels. A research can have other levels than its unit."""
        return max(1, min(self._levels.get(self.tech, 0), len(self.entry["years"])))

    @property
    def level_count(self):
        """The number of levels, with those after the last year of the timeline."""
        return len(self._own_years)

    @property
    def shows_all_levels(self):
        return self.level_count > 1 and not self._levels.get(self.tech)

    @property
    def _own_years(self):
        """The years without the changes of the draft."""
        return self.maker.content.library("tech_tree")[self.tech]["years"]

    @property
    def fields(self):
        return self.ROW_FIELD, *(self.ALL_YEARS_FIELDS if self.shows_all_levels else self.ONE_YEAR_FIELDS), *self.SIZE_FIELDS

    def show_level(self, level):
        self._levels[self.tech] = level
        self.maker.refresh_ui()

    def pick_level(self):
        def color(level):
            return "orange" if (f"years.{level - 1}" if level else "years") in self._changes(mod_changes.RESEARCH_FILE) else "blue"

        levels = [("All Levels", 0), *((f"{level}: {year}", level) for level, year in enumerate(self.entry["years"], 1))]
        pickers.open_listbox_selector(self.maker, "Level", "Level:", levels, self.show_level,
                                      selected_value=0 if self.shows_all_levels else self.level, row_color=color)

    @property
    def entry(self):
        return self.maker.content.research()[0][self.tech]

    def _changes(self, file_name):
        return self.maker.data.get(file_name, {}).get(self.tech, {})

    def _set_display(self, field, value):
        self.maker.set_change((mod_changes.DISPLAY_FILE, self.tech, field), value)

    def values(self, level=None):
        """{field: the value that the game uses with this draft} for one level, or for the open one"""
        display, level = self.maker.content.research()[1], level or self.level
        settings = research_display.node_settings(self.tech, self.entry["category"], level, changes=display,
                                                  large_icon=self._has_large_icon(level))
        width, height = research_display.button_dimensions(settings["button_size"])
        years = self._all_years(self._changes(mod_changes.RESEARCH_FILE).get("years"))
        gaps = {later - earlier for earlier, later in zip(years, years[1:])}
        return {"row": research_display.technology_row(self.tech, display), "year": self.entry["years"][level - 1],
                "first": years[0], "gap": gaps.pop() if len(gaps) == 1 else None,
                "width": width, "height": height, "icon_scale": settings["icon_scale"]}

    def _all_years(self, change):
        """The years after a change of all levels, or the own years without a change that fits."""
        try:
            return mod_changes.all_years(self._own_years, change) if change else self._own_years
        except ValueError:
            return self._own_years

    def _has_large_icon(self, level):
        return research_display.has_large_icon(self.tech, level, self.maker.content.library("building_library"))

    def type_field(self, key, text):
        """Store a number that fits. Another number changes nothing, and the status bar shows why."""
        try:
            number = float(text)
        except ValueError:
            self._problem = None
            return
        rows = len(research_display.get_config()["layout"]["row_y"])
        low, high = {"row": (1, rows), "year": (c.START_YEAR, c.END_YEAR), "first": (c.START_YEAR, c.END_YEAR),
                     "gap": (1, c.END_YEAR - c.START_YEAR), "width": research_display.WIDTH_LIMITS,
                     "height": research_display.HEIGHT_LIMITS, "icon_scale": research_display.ICON_SCALE_LIMITS}[key]
        label = next(label for field, label, _width in self.fields if field == key)
        self._problem = None if low <= number <= high else f"{label}: use {low} to {high}."
        if self._problem:
            return
        number = number if key == "icon_scale" else int(number)
        if key in ("year", "first", "gap"):
            changes = dict(self._changes(mod_changes.RESEARCH_FILE))
            if key == "year":
                changes[f"years.{self.level - 1}"] = {"set": number}
            else:
                changes["years"] = self._change_of_all_years(key, number, changes.get("years"))
                if not changes["years"]:
                    del changes["years"]
            problem = mod_changes.years_problem(self.tech, mod_changes.changed_years(self._own_years, changes))
            if problem:
                self._problem = f"{label}: {problem}."
                return
            self._replace_research(changes)
        elif key in ("width", "height"):
            size = self.values()
            size[key] = number
            self._set_display("button_size", [size["width"], size["height"]])
        else:
            self._set_display(key, number)
        self._build_nodes()

    def _change_of_all_years(self, key, number, before):
        """The change of all levels with a new first year or gap. It has only what is different in the game."""
        # A new first year replaces every earlier move, but it keeps the gap.
        others = {name: value for name, value in before.items() if (name == "gap") == (key == "first")} if isinstance(before, dict) else {}
        change = {**others, key: number}
        return others if self._all_years(others) == self._all_years(change) else change

    def move_years(self, distance, years, start):
        """Give every level its year in `years` and a distance, if the first level stays in the timeline. `start` has the changes for `years`."""
        changes = copy.deepcopy(start)
        for field, change in start.items():
            if field.startswith("years.") and isinstance(change, dict) and "set" in change:
                changes[field]["set"] += distance
        moved = changes.pop("years", None)
        if isinstance(moved, dict) and "first" in moved:
            moved = self._change_of_all_years("first", self._all_years(moved)[0] + distance, moved)
        else:
            moved = {**(moved if isinstance(moved, dict) else {})}
            moved["add"] = moved.get("add", 0) + distance
            if not moved["add"]:
                del moved["add"]
        if moved:
            changes["years"] = moved
        before = self._changes(mod_changes.RESEARCH_FILE)
        self._replace_research(changes)
        # The game refuses years that do not fit, and then uses its own. Levels can go behind the end of the timeline, and come back.
        if any(new != year + distance for new, year in zip(self.entry["years"], years)):
            self._replace_research(before)

    def _replace_research(self, changes):
        self.maker.set_change((mod_changes.RESEARCH_FILE, self.tech), changes or None)

    def pick_tab(self):
        def picked(category):
            self.maker.set_change((mod_changes.RESEARCH_FILE, self.tech, "category"), {"set": category})
            self.maker.refresh_ui()

        pickers.open_listbox_selector(self.maker, "Research Tab", "Tab:", [(name.title(), name) for name in mod_changes.research_categories()],
                                      picked, selected_value=self.entry["category"])

    def is_changed(self):
        return bool(self._changes(mod_changes.DISPLAY_FILE)) or any(
            field == "category" or field.split(".")[0] == "years" for field in self._changes(mod_changes.RESEARCH_FILE))

    def reset(self):
        tech = self.tech
        self.maker.set_change((mod_changes.DISPLAY_FILE, tech), None)
        for field in list(self._changes(mod_changes.RESEARCH_FILE)):
            if field == "category" or field.split(".")[0] == "years":
                self.maker.set_change((mod_changes.RESEARCH_FILE, tech, field), None)
        self._centered = None
        self.maker.refresh_ui()

    def problem(self):
        if self._problem:
            return self._problem
        missing = self.level_count - len(self.entry["years"])
        messages = [f"{count_label(missing, 'level')} {'is' if missing == 1 else 'are'} after {c.END_YEAR}."] if missing else []
        tree, units = self.maker.content.research()[0], self.maker.content.library("unit_library")
        names = [queries.get_unit_display_name(entity_name(tree, node.tech, node.level), units)
                 for node in self.nodes if node[:2] in self._overlaps and node.tech != self.tech]
        if names:
            messages.append(f"This button covers {', '.join(names)}.")
        return " ".join(messages) or None

    # ------------------------------------------------------------------ #
    #                               LAYOUT                                #
    # ------------------------------------------------------------------ #

    @property
    def preview_rect(self):
        area = self.maker.content_rect
        top = area.y + self.maker.HEADER_H + self.FIELDS_H
        return pygame.Rect(area.x, top, area.width, area.bottom - self.maker.SCROLLBAR_W - top)

    @property
    def _scale(self):
        return min(1.0, (self.preview_rect.height - self.AXIS_H) / self.HEIGHT)

    @property
    def _year_width(self):
        return research_display.get_config()["layout"]["pixels_per_year"] * self._scale

    def _row_center(self, row):
        layout = research_display.get_config()["layout"]
        return self.preview_rect.y + self.AXIS_H + (research_display.row_y(row) + layout["row_center_offset"] - self.TOP) * self._scale

    def build(self):
        """Add the fields, and prepare the buttons of the preview."""
        maker = self.maker
        # The new fields show the values of the draft.
        self._problem = None
        x, y = maker.content_rect.x, maker.content_rect.y + maker.HEADER_H + 20
        tab = maker.button(x, y, self.TAB_W, "light_blue", self.entry["category"].title(), self.pick_tab, preset="tiny_square")
        reset = maker.button(maker.content_rect.right - maker.RESET_W, y, maker.RESET_W, "red", "Reset", self.reset, preset="tiny_square")
        reset.disabled = not self.is_changed()
        self._labels = [("Tab", x)]
        elements = [tab, reset]
        x += self.TAB_W + self.GAP
        values = self.values()
        for key, label, width in self.fields:
            value = values[key]
            field = TextField(x, y, width, maker.FIELD_H, "" if value is None else f"{value:.6g}", numeric=True, decimal=key == "icon_scale",
                              max_length=6, on_change=lambda text, k=key: self.type_field(k, text))
            field.disabled = key in ("year", "first", "gap") and mod_changes.has_fixed_years(self.tech)
            elements.append(field)
            self._labels.append((label, x))
            x += width + self.GAP
        for element in elements:
            element.rect.height = maker.FIELD_H
        maker.elements += elements
        self._build_nodes()

    def _build_nodes(self):
        tree, display = self.maker.content.research()
        buildings, category, scale = self.maker.content.library("building_library"), self.entry["category"], self._scale
        self.nodes = []
        for tech, entry in tree.items():
            if entry["category"] != category:
                continue
            center_y = self._row_center(research_display.technology_row(tech, display))
            for level, year in enumerate(entry.get("years", ()), 1):
                look = node_look(tree, buildings, tech, level, changes=display)
                rect = pygame.Rect(0, 0, max(1, round(look.size[0] * scale)), max(1, round(look.size[1] * scale)))
                rect.center = round((year - c.START_YEAR) * self._year_width), round(center_y)
                self.nodes.append(Node(tech, level, rect, look))
        # The open research is above the others.
        self.nodes.sort(key=lambda node: node.tech == self.tech)
        own, others = ([node for node in self.nodes if (node.tech == self.tech) == is_own] for is_own in (True, False))
        self._overlaps = {part[:2] for node in own for other in others if node.rect.colliderect(other.rect) for part in (node, other)}
        self._center()
        self._limit_scroll()

    def _center(self):
        """Move to another research or level when it opens. The preview stays in place for all levels of the same research."""
        before, self._centered = self._centered, (self.tech, 0 if self.shows_all_levels else self.level)
        if self._centered == before or self.is_dragging or before and self.shows_all_levels and before[0] == self.tech:
            return
        node = next(node for node in self.nodes if node[:2] == (self.tech, self.level))
        self.scroll.value = self.preview_rect.width // 2 - node.rect.centerx

    def _is_open(self, node):
        """Whether the fields change this button."""
        return node.tech == self.tech and (self.shows_all_levels or node.level == self.level)

    def _limit_scroll(self):
        # The first and the last year can go to the center.
        middle = self.preview_rect.width // 2
        self.scroll.limit, self.scroll.upper_limit = middle - (c.END_YEAR - c.START_YEAR) * self._year_width, middle
        self.scroll.scroll_by(0)

    def _placed(self, node):
        """The rectangle of a button on the screen."""
        return node.rect.move(round(self.preview_rect.x + self.scroll.value), 0)

    def _corner(self, node):
        rect = pygame.Rect(0, 0, self.CORNER, self.CORNER)
        rect.bottomright = self._placed(node).bottomright
        return rect

    # ------------------------------------------------------------------ #
    #                              THE MOUSE                              #
    # ------------------------------------------------------------------ #

    @property
    def is_dragging(self):
        return self._drag is not None

    def handle_event(self, event):
        """Use an event before the elements of the screen get it. Returns whether they must not get it."""
        if event.type == pygame.MOUSEWHEEL and self.preview_rect.collidepoint(pygame.mouse.get_pos()):
            self.scroll.scroll_by((event.y or -event.x) * self.WHEEL_STEP)
            return True
        if self._use_scrollbar(event):
            # The fields also get the press, so that the player stops typing.
            return event.type != pygame.MOUSEBUTTONDOWN
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 and self.preview_rect.collidepoint(event.pos):
            self._press(event.pos)
            # The fields also get the click, so that the player stops typing.
            return False
        if self._drag is None:
            return False
        if event.type == pygame.MOUSEMOTION:
            if not event.buttons[0]:
                self.cancel_drag()
                return False
            self._move(event.pos)
            return True
        if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self._release()
            return True
        if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
            self.cancel_drag()
            return True
        return False

    def _use_scrollbar(self, event):
        """Move the preview with the scrollbar below it. Returns whether the event was for the scrollbar."""
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            return self.scroll.press_scrollbar(event.pos)
        if not self.scroll.bar_drag:
            return False
        if event.type == pygame.MOUSEMOTION and event.buttons[0]:
            self.scroll.snap(event.pos)
            return True
        if event.type == pygame.MOUSEMOTION or event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.scroll.cancel()
        return event.type == pygame.MOUSEBUTTONUP

    def _node_at(self, position):
        """The top button at a position in the preview, or None."""
        return next((node for node in reversed(self.nodes) if self._placed(node).collidepoint(position)), None)

    def hovered_node(self):
        """The button under the mouse that a click opens, or None."""
        position, menu = pygame.mouse.get_pos(), self.maker.menu
        if (not self.preview_rect.collidepoint(position) or menu and menu.rect.collidepoint(position)
                or self.scroll.bar_drag or self._drag and self._drag["is_active"]):
            return None
        node = self._node_at(position)
        return node if node and (self.shows_all_levels or not self._is_open(node)) else None

    def _press(self, position):
        node = self._node_at(position)
        kind = "scroll"
        if node and node.tech == self.tech:
            kind = "resize" if self._corner(node).collidepoint(position) else "move"
            if not self._is_open(node):
                # The preview stays where it is.
                self._centered = self.tech, node.level
                self.show_level(node.level)
        values = self.values(node.level if kind == "resize" else None)
        self._drag = {"kind": kind, "start": position, "scroll": self.scroll.value, "values": values, "is_active": False,
                      "years": list(self.entry["years"]), "pressed": node,
                      "saved": {name: copy.deepcopy(self._changes(name)) for name in (mod_changes.RESEARCH_FILE, mod_changes.DISPLAY_FILE)}}

    def _release(self):
        """End a drag. A press without a drag opens the button's research and level."""
        node, is_click = self._drag["pressed"], not self._drag["is_active"]
        self._drag = None
        if not is_click or node is None or self._is_open(node) and not self.shows_all_levels:
            self.maker.refresh_ui()
            return
        sound_effects.play_ui_sound("select_sub_category")
        # The preview stays where it is.
        self._levels[node.tech], self._centered = node.level, (node.tech, node.level)
        self.maker.show(*self.maker.content.item_with(node.tech))

    def _move(self, position):
        drag = self._drag
        x, y = position[0] - drag["start"][0], position[1] - drag["start"][1]
        if not drag["is_active"] and max(abs(x), abs(y)) < self.THRESHOLD:
            return
        drag["is_active"] = True
        if drag["kind"] == "scroll":
            self.scroll.value = drag["scroll"] + x
            self._limit_scroll()
            return
        if drag["kind"] == "resize":
            self._resize(x, y)
        else:
            self._move_button(x, y)
        self.maker.refresh_ui()

    def _resize(self, x, y):
        # The center stays in place, so the button grows on both sides. An art style can draw a button at another scale.
        size, node = [], self._drag["pressed"]
        for distance, key, shown, limits in ((x, "width", node.rect.width, research_display.WIDTH_LIMITS),
                                             (y, "height", node.rect.height, research_display.HEIGHT_LIMITS)):
            before = self._drag["values"][key]
            size.append(max(limits[0], min(limits[1], round(before + 2 * distance * before / shown))))
        if size != [self._drag["values"]["width"], self._drag["values"]["height"]]:
            self._set_display("button_size", size)

    def _move_button(self, x, y):
        center = self._drag["pressed"].rect.centery + y
        rows = range(1, len(research_display.get_config()["layout"]["row_y"]) + 1)
        row = min(rows, key=lambda row: abs(self._row_center(row) - center))
        start = self._drag["values"]["row"]
        # A small move of a button without a row of its own must not give it one.
        is_new_row = row != start and (start is not None or abs(y) > abs(self._row_center(row) - center))
        self._set_display("row", row if is_new_row else self._drag["saved"][mod_changes.DISPLAY_FILE].get("row"))
        if not mod_changes.has_fixed_years(self.tech):
            self.move_years(round(x / self._year_width), self._drag["years"], self._drag["saved"][mod_changes.RESEARCH_FILE])

    def cancel_drag(self):
        """Stop a drag and go back to the place and size before it."""
        self.scroll.cancel()
        if self._drag is None:
            return
        saved, was_active = self._drag["saved"], self._drag["is_active"]
        self._drag = None
        if was_active:
            for file_name, changes in saved.items():
                self.maker.set_change((file_name, self.tech), changes or None)
            self.maker.refresh_ui()

    # ------------------------------------------------------------------ #
    #                              RENDERING                              #
    # ------------------------------------------------------------------ #

    def draw(self, surface):
        maker, area = self.maker, self.preview_rect
        for label, x in self._labels:
            maker.label(surface, label, (x, maker.content_rect.y + maker.HEADER_H))
        draw_pixel_background(surface, area, EDITOR_PANEL_STYLES["mod_maker_list"])
        clip = surface.get_clip()
        surface.set_clip(area)
        self._draw_years(surface, area)
        hovered = self.hovered_node()
        for node in self.nodes:
            rect = self._placed(node)
            if not rect.colliderect(area):
                continue
            is_own, is_open = node.tech == self.tech, self._is_open(node)
            border = self.OVERLAP_COLOR if node[:2] in self._overlaps else c.UI_TEXT_BRIGHT if is_open else None
            color = (ACCENT_COLORS if is_own else PLAIN_COLORS)[node is hovered]
            draw_pixel_panel(surface, rect, color, border, gradient_strength=0.5,
                             border_width=2 if border else 0)
            icon = maker.content.symbol(node.look.icon_name, node.look.icon_scale * self._scale)
            if icon:
                surface.blit(icon, icon.get_rect(center=rect.center))
            if is_open:
                corner = self._corner(node)
                for step in range(3, self.CORNER, 4):
                    surface.fill(c.UI_TEXT_BRIGHT, (corner.right - step, corner.bottom - 4, 2, 2))
                    surface.fill(c.UI_TEXT_BRIGHT, (corner.right - 4, corner.bottom - step, 2, 2))
        surface.set_clip(clip)
        self.scroll.draw_scrollbar(surface, area.x, area.bottom, area.width, maker.SCROLLBAR_W)

    def _draw_years(self, surface, area):
        font = fonts.get("small")
        first = max(c.START_YEAR, c.START_YEAR + int(-self.scroll.value // self._year_width))
        last = min(c.END_YEAR, first + int(area.width // self._year_width) + 2)
        for year in range(first, last + 1):
            x = round(area.x + self.scroll.value + (year - c.START_YEAR) * self._year_width)
            surface.fill(PLAIN_COLORS[0], (x, area.y + self.AXIS_H - 4, 1, area.height))
            label = font.render(str(year), True, c.UI_TEXT_LIGHT)
            surface.blit(label, label.get_rect(midtop=(x, area.y + 3)))

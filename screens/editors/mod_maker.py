"""The Mod Maker: make a data mod in the game, without a text editor.

It edits one mod folder in mods/. The mod stores only what it changes, so an update of the game keeps every other
value current. data/mod_changes.py owns the format of the changes and their effect. This screen only shows them.
"""

import copy
import os
import shutil
from typing import NamedTuple

import pygame

import data.constants as c
import mod_loader
from data import mod_changes, queries
from data.platform import sync_persisted_dir
from screens.editors import mod_maker_pages
from ui import dialogs
from ui.background_styles import EDITOR_PANEL_STYLES
from ui.dialogs import file_exchange
from ui.navigation import screen_runner
from ui.navigation.modal_screen import ModalScreen
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import TextField, make_back_button

# The mod that the player opened last in this session. Edit buttons in the game open this mod.
_open_mod = None

OPERATION_LABELS = {"set": "Set", "multiply": "x", "add": "+"}


class Category(NamedTuple):
    label: str
    #: The library that this category changes, or None.
    cache_key: str = None
    #: The class of the page that shows this category, or None for the Mod Maker's own details and number rows.
    page: type = None


#: {tab: Category}, in tab order. A tab with a library has the name of its data file.
CATEGORIES = {
    "details": Category("Details"),
    "units": Category("Units", "unit_library"),
    "buildings": Category("Buildings", "building_library"),
    "research": Category("Research", "tech_tree"),
    mod_changes.RULES_FILE: Category("Rules"),
    mod_changes.EVENTS_FILE: Category("Events", page=mod_maker_pages.EventsPage),
    "text": Category("Text", page=mod_maker_pages.TextPage),
    "art": Category("Art", page=mod_maker_pages.ArtPage),
    "sounds": Category("Sounds", page=mod_maker_pages.SoundsPage),
}
#: (mod.json key, label, field height)
DETAILS = (("name", "Name", 34), ("author", "Author", 34), ("version", "Version", 34), ("description", "Description", 120))


class ValueRow(NamedTuple):
    """One number that a mod can change."""
    #: The keys that lead to the change inside the mod's data.
    path: tuple
    label: str
    #: The game's own values. A family has one for each level.
    values: list
    minimum: float
    maximum: float = None


class ModMakerScreen(ModalScreen):
    PANEL_STYLE = EDITOR_PANEL_STYLES["mod_maker"]
    ROW_HEIGHT = 40

    TAB_Y, TAB_H, TAB_GAP = 50, 34, 6
    CONTENT_Y = 98
    FOOTER_Y = 56
    ITEMS_W = 300
    ITEM_ROW_H = 34
    SEARCH_H = 30
    COLUMN_GAP = 24
    SCROLLBAR_W = 15
    HEADER_H = 40
    COLUMNS_H = 24
    FIELD_H = 28
    # Columns of a value row, from the left edge of the values.
    GAME_X, OPERATION_X, FIELD_X, RESULT_X = 260, 440, 500, 620
    OPERATION_W, FIELD_W, RESET_W = 50, 110, 70
    DETAIL_W = 620

    def __init__(self, game_state, mod_id, *, game=None, category="details", item=None):
        self.mod = mod_loader.read_mod(mod_loader.mod_path(mod_id))
        super().__init__(game_state, f"Mod Maker: {self.mod.name}")
        self.game = game
        self.manifest = {key: self.mod.manifest.get(key, "") for key, _label, _height in DETAILS}
        self.data = copy.deepcopy(self.mod.data)
        #: {name of a game asset: the file that replaces it, or an image that is not saved yet}
        self.files = dict(self.mod.assets)
        self._remember_saved()
        self._pages = {}
        self._libraries = {}
        self._families = {}
        #: {path of a value: the operation that its button shows}, for values without a change.
        self._operations = {}
        area = self.content_rect
        self.search = TextField(area.x, area.y, self.ITEMS_W, self.SEARCH_H, on_change=self._search)
        self.category = category
        self.item = self.scope = None
        self._open_item(item)
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                              THE DRAFT                              #
    # ------------------------------------------------------------------ #

    def _remember_saved(self):
        self._saved = copy.deepcopy((self.manifest, self.data))
        self._saved_files = dict(self.files)

    def has_unsaved_changes(self):
        return (self.manifest, self.data) != self._saved or self.files != self._saved_files

    def change_at(self, path):
        """The mod's change of one value, or None."""
        node = self.data
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return None
            node = node[key]
        return node

    def set_change(self, path, change):
        """Store one change. None removes it, and its empty parents, from the mod."""
        if change is not None:
            node = self.data
            for key in path[:-1]:
                node = node.setdefault(key, {})
            node[path[-1]] = change
            return
        parents = [self.data]
        for key in path[:-1]:
            if key not in parents[-1]:
                return
            parents.append(parents[-1][key])
        parents[-1].pop(path[-1], None)
        for parent, key in zip(reversed(parents[:-1]), reversed(path[:-1])):
            if not parent[key]:
                del parent[key]

    def save(self):
        """Write the mod. Returns whether that worked."""
        if not self.manifest["name"].strip():
            dialogs.show_error("Mod Maker", "Enter a name for the mod.")
            return False
        try:
            # Another program can change mod.json, so keep the keys that this screen does not show.
            mod_loader.write_manifest(self.mod.path, {**mod_loader.read_mod(self.mod.path).manifest, **self.manifest})
            mod_loader.write_mod_data(self.mod.id, self.data)
            self._write_files()
        except (OSError, pygame.error) as error:
            dialogs.show_error("Mod Maker", f"Could not save the mod: {error}")
            return False
        sync_persisted_dir(c.MODS_DIR)
        self.title = f"Mod Maker: {self.manifest['name']}"
        self._remember_saved()
        if mod_loader.is_mod_active(self.mod.id):
            self._apply()
        self.refresh_ui()
        return True

    def _write_files(self):
        """Write the images and sounds that changed. Files that the mod got from outside the Mod Maker stay."""
        for name in self._saved_files.keys() - self.files.keys():
            if os.path.isfile(self._saved_files[name]):
                os.remove(self._saved_files[name])
        for name, source in self.files.items():
            target = mod_loader.asset_path(self.mod.id, name)
            if source == target:
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if isinstance(source, pygame.Surface):
                pygame.image.save(source, target)
            else:
                shutil.copyfile(source, target)
            self.files[name] = target

    def _apply(self):
        mod_changes.reload_content(self.game)

    def test(self):
        """Save the mod, turn it on, and apply it."""
        if not self.save():
            return
        mod_loader.set_mod_enabled(self.mod.id, True)
        sync_persisted_dir(c.MODS_DIR)
        self._apply()
        message = "The mod is on."
        if self.mod.has_code and not mod_loader.is_mod_active(self.mod.id):
            message += " It contains code, so restart the game to use it."
        elif self.game is not None:
            message += " This game uses its changes now."
        else:
            message += " Start or load a game to see its changes."
        if self.files:
            message += "\n\nRestart the game to use its art and sounds."
        problems = mod_changes.problems(self.mod.id)
        if problems:
            message += "\n\nThe game skipped these changes:\n" + "\n".join(problems)
        dialogs.show_info("Test Mod", message)

    def export(self):
        if self.save():
            file_exchange.export_mod(self.mod.id, game_state=self)

    def create_code_file(self):
        path = mod_loader.create_code_file(self.mod.id)
        self.mod.code_files = self.mod.code_files or [path]
        sync_persisted_dir(c.MODS_DIR)
        self.refresh_ui()
        dialogs.show_info("Code File", f"Edit this file in any text editor:\n{os.path.abspath(path)}\n\n"
                                       "Turn the mod on, then restart the game to run it.")

    # ------------------------------------------------------------------ #
    #                               CONTENT                               #
    # ------------------------------------------------------------------ #

    @property
    def page(self):
        """The page of the open category, or None. It opens once, because some pages read many files."""
        page_type = CATEGORIES[self.category].page
        if page_type is not None and self.category not in self._pages:
            self._pages[self.category] = page_type(self)
        return self._pages.get(self.category)

    def _library(self):
        cache_key = CATEGORIES[self.category].cache_key
        if cache_key not in self._libraries:
            self._libraries[cache_key] = queries.read_shipped_json(cache_key)
        return self._libraries[cache_key]

    def _members(self):
        """{family: names of its entries} for the open category."""
        if self.category not in self._families:
            families = {}
            for name, entry in self._library().items():
                families.setdefault(mod_changes.content_family(CATEGORIES[self.category].cache_key, name, entry), []).append(name)
            self._families[self.category] = families
        return self._families[self.category]

    def items(self):
        """(label, key) for the left list of the open category."""
        if self.page:
            return self.page.items()
        if self.category == mod_changes.RULES_FILE:
            return [(name, name) for name in dict.fromkeys(rule.category for rule in mod_changes.RULES.values())]
        if self.category == "research":
            return [(queries.get_tech_display_name(name), name) for name in self._library()]
        return [(name, name) for name in self._members()]

    def is_changed(self, item):
        if self.page:
            return self.page.is_changed(item)
        changes = self.data.get(self.category, {})
        if self.category == mod_changes.RULES_FILE:
            return any(name in changes for name, rule in mod_changes.RULES.items() if rule.category == item)
        return item in changes or any(name in changes for name in self._members().get(item, ()))

    def value_rows(self):
        """Every number of the open item."""
        if self.category == mod_changes.RULES_FILE:
            return [ValueRow((mod_changes.RULES_FILE, name), rule.label, [mod_changes.base_rule(name)], rule.minimum, rule.maximum)
                    for name, rule in mod_changes.RULES.items() if rule.category == self.item]
        library = self._library()
        members = self._members()[self.item] if self.scope == self.item else [self.scope]
        entries = [library[name] for name in members]
        rows = []
        for field in dict.fromkeys(field for entry in entries for field in mod_changes.number_fields(entry)):
            minimum = mod_changes.MINIMUMS.get(field, 0)
            values = [value for entry in entries if (value := mod_changes.field_value(entry, field)) is not None]
            # One level starts from the change of its whole family.
            family_change = self.change_at((self.category, self.item, field)) if self.scope != self.item else None
            values = [_changed_or_same(value, family_change, minimum) for value in values]
            rows.append(ValueRow((self.category, self.scope, field), mod_changes.field_label(field), values, minimum))
        return rows

    def select_category(self, category):
        self.category = category
        self.search.text = ""
        self.search.active = False
        self.pane("items").value = 0
        self._open_item(None)
        self.refresh_ui()

    def select_item(self, item):
        self._open_item(item)
        self.refresh_ui()

    def _open_item(self, item):
        """Open one entry of the left list. A single level opens its family and then that level."""
        keys = [key for _label, key in self.items()] if self.category != "details" else []
        scope = item
        if item not in keys:
            families = self._members() if CATEGORIES[self.category].cache_key else {}
            item = next((family for family, names in families.items() if item in names), None)
            if item is None:
                item = scope = keys[0] if keys else None
        self.item, self.scope = item, scope
        self.pane("values").value = 0

    # ------------------------------------------------------------------ #
    #                            ONE VALUE ROW                            #
    # ------------------------------------------------------------------ #

    def _operation(self, path):
        change = self.change_at(path)
        if isinstance(change, dict) and len(change) == 1:
            return next(iter(change))
        return "set" if change is not None else self._operations.get(path, "set")

    def next_operation(self, path):
        """Go to the next of Set, x, and +, and keep the number that the player typed."""
        operations = mod_changes.OPERATIONS
        operation = operations[(operations.index(self._operation(path)) + 1) % len(operations)]
        change = self.change_at(path)
        self._operations[path] = operation
        if change is not None:
            self.set_change(path, {operation: change[self._operation(path)] if isinstance(change, dict) else change})
        self.refresh_ui()

    def type_value(self, path, text):
        """Store what the player typed. Text that is not a number yet removes the change."""
        number = _parse_number(text)
        operation = self._operation(path)
        self._operations[path] = operation
        self.set_change(path, None if number is None else {operation: number})

    def reset_value(self, path):
        self._operations.pop(path, None)
        self.set_change(path, None)
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                               LAYOUT                                #
    # ------------------------------------------------------------------ #

    @property
    def content_rect(self):
        p = self.panel_rect
        top = p.y + self.CONTENT_Y
        return pygame.Rect(p.x + self.PAD, top, p.width - 2 * self.PAD, p.bottom - self.FOOTER_Y - 14 - top)

    @property
    def values_rect(self):
        area = self.content_rect
        x = area.x + self.ITEMS_W + self.COLUMN_GAP
        y = area.y + self.HEADER_H + self.COLUMNS_H
        return pygame.Rect(x, y, area.right - x, area.bottom - y)

    def pane_rects(self):
        if self.category == "details":
            return {}
        area = self.content_rect
        top = area.y + self.SEARCH_H + 8
        # The Events page has its Add Event button below the list.
        bottom = area.bottom - (44 if self.category == mod_changes.EVENTS_FILE else 0)
        return {"items": pygame.Rect(area.x, top, self.ITEMS_W, bottom - top), "values": self.values_rect}

    def refresh_ui(self):
        p = self.panel_rect
        self.elements = []
        tab_w = (p.width - 2 * self.PAD + self.TAB_GAP) // len(CATEGORIES) - self.TAB_GAP
        for index, (key, category) in enumerate(CATEGORIES.items()):
            tab = self.button(p.x + self.PAD + index * (tab_w + self.TAB_GAP), p.y + self.TAB_Y, tab_w,
                              "green" if key == self.category else "light_blue", category.label,
                              lambda k=key: self.select_category(k), sound_kind="select_category")
            tab.rect.height = self.TAB_H
            tab.is_selected = key == self.category
            self.elements.append(tab)
        for name, rect in self.pane_rects().items():
            self.pane(name).content_rect = rect
        self._rows = []
        if self.category == "details":
            self._add_details()
        else:
            self._add_items()
            if self.page:
                self.pane("values").limit = 0
                self.page.build(self.values_rect)
            else:
                self._add_values()
        self._add_footer()

    def _add_footer(self):
        p = self.panel_rect
        y = p.bottom - self.FOOTER_Y
        self.elements += [
            make_back_button(self.exit_screen, pos=(p.x + self.PAD, y)),
            self.button(p.centerx - 235, y, 150, "green", "Save", self.save, preset="small"),
            self.button(p.centerx - 75, y, 150, "blue", "Test", self.test, preset="small"),
            self.button(p.centerx + 85, y, 150, "blue", "Export", self.export, preset="small"),
        ]

    def _add_details(self):
        area = self.content_rect
        y = area.y
        for key, _label, height in DETAILS:
            field = TextField(area.x, y + 22, self.DETAIL_W, height, self.manifest[key], wrap=height > 40,
                              on_change=lambda text, k=key: self.manifest.__setitem__(k, text))
            self.elements.append(field)
            y += height + 34
        if not self.mod.has_code:
            self.elements.append(self.button(area.x, y + 10, 200, "purple", "Create Code File", self.create_code_file,
                                             preset="small"))

    def _add_items(self):
        rect = self.pane_rects()["items"]
        self.elements.append(self.search)
        items = text_utils.filter_picker_items(self.items(), self.search.text)
        for index, y in self.pane_rows("items", len(items), rect.y, rect.height, self.ITEM_ROW_H):
            label, key = items[index]
            width = self.ITEMS_W - self.SCROLLBAR_W - 6
            button = self.button(rect.x, y, width, "orange" if self.is_changed(key) else "blue",
                                 text_utils.truncate_chars(label, width // 9), lambda k=key: self.select_item(k),
                                 sound_kind="select_sub_category")
            button.is_selected = key == self.item
            self.add_pane_row("items", button)

    def _search(self, _text):
        self.pane("items").value = 0
        self.refresh_ui()

    def _add_values(self):
        area, rect = self.content_rect, self.values_rect
        members = [] if self.category == mod_changes.RULES_FILE else self._members()[self.item]
        if members and members != [self.item]:
            self.elements.append(self.combo(area.right - 330, area.y, 330, self.scope,
                                            [("All Levels", self.item), *((name, name) for name in members)], "Level",
                                            lambda scope: self._assign("scope", scope),
                                            display_value="All Levels" if self.scope == self.item else self.scope))
        rows = self.value_rows()
        for index, y in self.pane_rows("values", len(rows), rect.y, rect.height):
            row = rows[index]
            self._rows.append((row, y))
            self._add_value_row(row, rect, y)

    def _add_value_row(self, row, rect, y):
        change = self.change_at(row.path)
        # A mod made by hand can combine operations. The player can only reset such a change here.
        simple = change is None or not isinstance(change, dict) or len(change) == 1
        operation = self._operation(row.path)
        button_y = y + (self.ROW_HEIGHT - self.FIELD_H) // 2
        operation_button = self.button(rect.x + self.OPERATION_X, button_y, self.OPERATION_W, "light_blue",
                                       OPERATION_LABELS[operation] if simple else "...",
                                       lambda: self.next_operation(row.path), preset="tiny_square")
        operation_button.disabled = not simple
        number = change.get(operation) if isinstance(change, dict) else change
        field = TextField(rect.x + self.FIELD_X, button_y, self.FIELD_W, self.FIELD_H,
                          "" if number is None or not simple else _number_text(number), numeric=True, decimal=True, max_length=12,
                          on_change=lambda text: self.type_value(row.path, text))
        field.disabled = not simple
        reset = self.button(rect.right - self.SCROLLBAR_W - self.RESET_W - 10, button_y, self.RESET_W, "red", "Reset",
                            lambda: self.reset_value(row.path), preset="tiny_square")
        for element in (operation_button, field, reset):
            element.rect.height = self.FIELD_H
            self.add_pane_row("values", element)

    def additional_events(self, event):
        self.route_pane_scroll(event)

    # ------------------------------------------------------------------ #
    #                              RENDERING                              #
    # ------------------------------------------------------------------ #

    def draw_elements(self, surface):
        self.draw_panes(surface, backdrops={"values": self._draw_values})

    def draw_body(self, surface):
        area = self.content_rect
        if self.category == "details":
            y = area.y
            for _key, label, height in DETAILS:
                self.label(surface, label, (area.x, y))
                y += height + 34
            return
        rect = self.values_rect
        item_label = next((label for label, key in self.items() if key == self.item), "")
        surface.blit(fonts.get("heading2").render(item_label, True, c.COLOR_GOLD_HIGHLIGHT), (rect.x, area.y + 4))
        if self.page:
            self.page.draw(surface, rect)
        else:
            for x, text in ((self.GAME_X, "Game"), (self.OPERATION_X, "Change"), (self.RESULT_X, "New Value")):
                self.label(surface, text, (rect.x + x, rect.y - self.COLUMNS_H + 4))
        for name, pane in self.pane_rects().items():
            self.draw_pane_scrollbar(surface, name, pane.right - self.SCROLLBAR_W, pane.y, pane.height)

    def _draw_values(self, surface):
        if self.page:
            self.page.draw_rows(surface)
            return
        font = fonts.get("normal")
        x = self.values_rect.x
        for row, y in self._rows:
            text_y = y + (self.ROW_HEIGHT - font.get_height()) // 2
            change = self.change_at(row.path)
            surface.blit(font.render(row.label, True, c.UI_TEXT_BRIGHT), (x, text_y))
            surface.blit(font.render(_range_text(row.values), True, c.UI_TEXT_LIGHT), (x + self.GAME_X, text_y))
            if change is None:
                continue
            try:
                result = _range_text([mod_changes.changed_value(value, change, row.minimum, row.maximum) for value in row.values])
                color = c.COLOR_SUCCESS_GREEN
            except ValueError as error:
                result, color = str(error), c.UI_COLORS["red"][1]
            surface.blit(font.render(result, True, color), (x + self.RESULT_X, text_y))


def _changed_or_same(value, change, minimum):
    if change is None:
        return value
    try:
        return mod_changes.changed_value(value, change, minimum)
    except ValueError:
        # The family's own row shows this error.
        return value


def _parse_number(text):
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def _number_text(value):
    return f"{value:.6g}" if isinstance(value, float) else str(value)


def _range_text(values):
    low, high = min(values), max(values)
    return _number_text(low) if low == high else f"{_number_text(low)} to {_number_text(high)}"


# ============================================================================ #
#                                  OPENING                                     #
# ============================================================================ #

def open_mod_maker(game_state, mod_id, on_done=None, **options):
    """Open one mod. Edit buttons in the game then change this mod until the player opens another."""
    global _open_mod
    _open_mod = mod_id
    screen_runner.run_screen(lambda: ModMakerScreen(game_state, mod_id, **options),
                             on_done=lambda _screen: on_done() if on_done else None)


def create_mod(game_state, on_done=None):
    """Ask for a name, make an empty mod, and open it."""
    def named(name):
        if not name or not name.strip():
            return
        try:
            mod_id = mod_loader.create_mod(name.strip())
        except OSError as error:
            dialogs.show_error("Create Mod", f"Could not make the mod: {error}")
            return
        sync_persisted_dir(c.MODS_DIR)
        open_mod_maker(game_state, mod_id, on_done)

    dialogs.ask_string("Create Mod", "Name:", named, allow_empty=False, max_length=40)


def editable_mod(game):
    """The mod that Edit buttons in this game change, or None. Players in one multiplayer game need the same rules."""
    if _open_mod is None or game.session.is_networked:
        return None
    mod = mod_loader.read_mod(mod_loader.mod_path(_open_mod))
    return None if mod.error else _open_mod

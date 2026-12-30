"""The Mod Maker: make a mod in the game, without another program.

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
import modding
from data import mod_changes, mod_code, queries
from data.io import mod_assets
from data.platform import sync_persisted_dir
from screens.editors import mod_maker_pages
from screens.editors.mod_maker_list import BUTTON_COLORS, CHANGED_COLOR, ContextMenu, EditorTab, EditorTabRow, MenuRow
from ui import dialogs, sound_effects
from ui.background_styles import EDITOR_PANEL_STYLES
from ui.dialogs import file_exchange
from ui.dialogs.file_browser_screen import FileBrowserScreen
from ui.navigation.modal_screen import ModalScreen
from ui.navigation.screen import Screen
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button, TextField, draw_pixel_background, make_back_button, make_toggle_button

# The mod that the player opened last in this session. Edit buttons in the game open this mod.
_open_mod = None
# The (category, item) that the Mod Maker shows first when it opens.
_open_at = ("details", None)

OPERATION_LABELS = {"set": "Set", "multiply": "x", "add": "+"}


class Category(NamedTuple):
    label: str
    #: The library that this category changes, or None.
    cache_key: str = None
    #: The class of the page that shows this category, or None for the Mod Maker's own details and number rows.
    page: type = None


#: {tab: Category}, in tab order. A tab with a library has the name of its data file, and also shows the research of its items.
CATEGORIES = {
    "details": Category("Details"),
    "code": Category("Code", page=mod_maker_pages.CodePage),
    "units": Category("Units", "unit_library"),
    "buildings": Category("Buildings", "building_library"),
    mod_changes.RULES_FILE: Category("Rules"),
    "text": Category("Text", page=mod_maker_pages.TextPage),
    "art": Category("Art", page=mod_maker_pages.ArtPage),
    "sounds": Category("Sounds", page=mod_maker_pages.SoundsPage),
}
#: (mod.json key, label, field height)
DETAILS = (("name", "Name", 34), ("author", "Author", 34), ("description", "Description", 120))


#: {result of mod_loader.waits_for_restart: label}
RESTART_LABELS = {"on": "On after restart", "off": "Off after restart", "changes": "Changes after restart"}


class ModState(NamedTuple):
    """How the Mods screen and the Mod Maker show whether a mod is on."""
    text: str
    color: str


def mod_state(info):
    """The ModState for a result of mod_loader.describe_mod. A mod that is simply on or off needs no text."""
    if info["error"]:
        return ModState("Error", "red")
    if info["restart"]:
        return ModState(RESTART_LABELS[info["restart"]], "orange")
    return ModState("", "green" if info["enabled"] else "grey")


def _research_tabs(names):
    """The keys of the CATEGORIES that show some of this research."""
    return {key for key, items in mod_changes.research_items().items() if any(tech in names for techs in items.values() for tech in techs)}


def changed_tabs(data, assets, has_code):
    """The keys of the CATEGORIES that have content in a mod, in tab order.

    `data` has {data file: the names that it changes}, and `assets` has names.
    """
    sounds = [name for name in assets if name.lower().endswith(mod_assets.SOUND_EXTENSIONS)]
    changed = {*data, *_research_tabs(data.get(mod_changes.RESEARCH_FILE, ())), *(("code",) if has_code else ()), *(("sounds",) if sounds else ()),
               *(("art",) if len(assets) > len(sounds) else ())}
    return [key for key in CATEGORIES if key in changed]


def changed_categories(info):
    """The labels of the tabs that have content in a mod, from a result of mod_loader.describe_mod."""
    return [CATEGORIES[key].label for key in changed_tabs(info["data"], info["assets"], info["has_code"])]


class ListFolder(NamedTuple):
    """The key of a folder in the list of units or buildings."""
    category: str
    label: str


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
    """A screen with the layout of a code editor: a title bar, the tabs, the list, the open items, and a status bar.

    It uses only the widgets of ModalScreen, and not the frozen parent screen and the popup panel.
    """
    ROW_HEIGHT = 40
    title_preset = "heading2"

    TITLE_BAR_H, STATUS_BAR_H = 56, 26
    title_y = 14
    HEADER_BUTTON_W, HEADER_GAP = 110, 8
    TITLE_W = 510
    TABS_W, TAB_H = 116, 42
    LIST_W, LIST_PAD = 256, 8
    LIST_CAPTION_H = 30
    EDITOR_TAB_H = 34
    LIST_BUTTON_STEP = 36
    ITEM_ROW_H = 28
    SEARCH_H = 30
    SCROLLBAR_W = 15
    HEADER_H = 40
    COLUMNS_H = 24
    FIELD_H = 28
    # Columns of a value row, from the left edge of the values.
    GAME_X, OPERATION_X, FIELD_X, RESULT_X = 260, 440, 500, 620
    OPERATION_W, FIELD_W, RESET_W = 50, 110, 70
    DETAIL_W = 620

    def __init__(self):
        super().__init__(None, "Mod Maker")
        self.background = None
        self.mod = None
        self._pages = {}
        #: The open items, from left to right, and the one that the player sees. The details are not one of them.
        self.editor_tabs, self.active_tab = [], None
        self.category = "details"
        self.manifest = dict.fromkeys((key for key, _label, _height in DETAILS), "")
        self.refresh_ui()

    def on_enter(self, app, previous):
        in_game = previous is app.states["PRODUCTION"]
        self.back_state = "PRODUCTION" if in_game else "MODS"
        self.open(_open_mod, app.states["MAP"] if in_game else None, *_open_at)

    def open(self, mod_id, game=None, category="details", item=None, tabs=()):
        """Start a new draft of one mod. `game` is the game that a save changes at once, or None. `tabs` are open items."""
        self.mod = mod_loader.read_mod(mod_loader.mod_path(mod_id))
        self.title = f"Mod Maker: {self.mod.name}"
        self.map_screen = game
        self.scrolls.clear()
        self.manifest = {key: self.mod.manifest.get(key, "") for key, _label, _height in DETAILS} | {"name": self.mod.name}
        self.data = copy.deepcopy(self.mod.data)
        #: {name of a game asset: the file that replaces it, or an image that is not saved yet}
        self.files = dict(self.mod.assets)
        self.code = mod_code.CodeDraft(os.path.join(self.mod.path, mod_loader.CODE_DIR), self.mod.code_files,
                                        self.mod.manifest.get("code_order", ()))
        self._remember_saved()
        self._pages = {}
        self._libraries = {}
        self._families = {}
        #: Each ListFolder that hides its items.
        self._closed_folders = set()
        #: {path of a value: the operation that its button shows}, for values without a change.
        self._operations = {}
        self.editor_tabs, self.active_tab = list(tabs), None
        #: Whether the next layout scrolls the list and the tabs to the open item.
        self._reveals = False
        #: (tab, time) of the last click on an item, to find a double click.
        self._last_click = None, 0
        area = self.list_rect
        self.search = TextField(area.x + self.LIST_PAD, area.y + self.LIST_CAPTION_H, area.width - 2 * self.LIST_PAD, self.SEARCH_H,
                                on_change=self._search)
        self.category = category
        self._open_item(item)
        self.read_state()
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                              ON AND OFF                             #
    # ------------------------------------------------------------------ #

    def read_state(self):
        """Read again whether the saved mod is on and what waits for a restart."""
        self.info = mod_loader.describe_mod(self.mod.id)

    def toggle_mod(self):
        mod_loader.set_mod_enabled(self.mod.id, not self.info["enabled"])
        mod_changes.apply_settings(self.map_screen)
        self.read_state()
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                              THE DRAFT                              #
    # ------------------------------------------------------------------ #

    def _remember_saved(self):
        self._saved = copy.deepcopy((self.manifest, self.data))
        self._saved_files = dict(self.files)

    def has_unsaved_changes(self):
        return (self.manifest, self.data) != self._saved or self.files != self._saved_files or self.code.changed

    def unsaved_tabs(self):
        """The keys of the CATEGORIES with changes that are not saved yet."""
        manifest, data = self._saved
        tabs = {key for key in CATEGORIES if self.data.get(key, {}) != data.get(key, {})}
        research = {*self.data.get(mod_changes.RESEARCH_FILE, {}), *data.get(mod_changes.RESEARCH_FILE, {})}
        tabs |= _research_tabs({name for name in research if self.is_unsaved_change(mod_changes.RESEARCH_FILE, name)})
        tabs |= {key for key, changed in (("details", self.manifest != manifest), ("code", self.code.changed)) if changed}
        return tabs | {"sounds" if name.lower().endswith(mod_assets.SOUND_EXTENSIONS) else "art"
                       for name in self.files.keys() | self._saved_files.keys() if self.is_unsaved_file(name)}

    def is_unsaved_file(self, name):
        return self.files.get(name) != self._saved_files.get(name)

    def is_unsaved_change(self, file_name, name):
        return self.data.get(file_name, {}).get(name) != self._saved[1].get(file_name, {}).get(name)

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
        self._store_change(path, change)
        self.show_changes()

    def _store_change(self, path, change):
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

    def save(self, retry=None):
        """Write the mod. Returns whether that worked.

        If another program changed the same code file, the player chooses a version first, and then `retry` runs.
        """
        name = self.manifest["name"].strip()
        error = mod_loader.name_error(name, self.mod.id) if name != self.mod.id else None
        if error:
            dialogs.show_error("Mod Maker", error)
            return False
        try:
            conflict = self.code.conflict()
            if conflict:
                self._ask_about_conflict(conflict, retry or self.save)
                return False
            # Another program can change mod.json, so keep the keys that this screen does not show.
            details = {key: text for key, text in self.manifest.items() if key != "name"}
            manifest = {**mod_loader.read_mod(self.mod.path).manifest, **details}
            manifest.pop("code_order", None)
            if self.code.order:
                manifest["code_order"] = self.code.order
            mod_loader.write_manifest(self.mod.path, manifest)
            mod_loader.write_mod_data(self.mod.id, self.data)
            self._write_files()
            self.code.write()
            if name != self.mod.id:
                self._rename(name)
        except (OSError, UnicodeDecodeError, pygame.error, modding.ModError) as error:
            dialogs.show_error("Mod Maker", f"Could not save the mod: {error}")
            return False
        sync_persisted_dir(c.MODS_DIR)
        self.manifest["name"] = name
        self._remember_saved()
        if mod_loader.is_mod_active(self.mod.id) or mod_loader.is_mod_enabled(self.mod.id):
            mod_changes.reload_content(self.map_screen)
        self.read_state()
        self.refresh_ui()
        return True

    def _rename(self, name):
        """Give the saved mod its new name, and open it again, because the files of the draft are in the renamed folder."""
        global _open_mod
        old_id, old_path = self.mod.id, self.mod.path
        mod_loader.rename_mod(old_id, name)
        if _open_mod == old_id:
            _open_mod = name
        game, item = self.map_screen, self.item
        if game is not None:
            game.world.mod_data = mod_loader.with_current_ids(game.world.mod_data)
        paths = {path: os.path.join(mod_loader.mod_path(name), os.path.relpath(path, old_path)) for path in self.code.files}
        self.move_tabs("code", paths)
        self.open(name, game, self.category, paths.get(item, item), self.editor_tabs)

    def _ask_about_conflict(self, path, retry):
        def answered(keep_mine):
            if keep_mine is not None:
                self.code.resolve(path, keep_mine)
                self.refresh_ui()
                retry()

        dialogs.ask_yes_no("File Changed", f"Another program changed {os.path.basename(path)} after you opened it.", answered,
                           yes_label="Keep Mine", no_label="Use Other", back_label="Cancel")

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

    def export(self):
        if self.save(retry=self.export):
            file_exchange.export_mod(self.mod.id, game_state=self)

    # ------------------------------------------------------------------ #
    #                               CONTENT                               #
    # ------------------------------------------------------------------ #

    @property
    def page(self):
        """The page of the open category, or None."""
        return self._page_of(self.category)

    def _page_of(self, category):
        """The page of a category, or None. It opens once, because some pages read many files."""
        page_type = CATEGORIES[category].page
        if page_type is not None and category not in self._pages:
            self._pages[category] = page_type(self)
        return self._pages.get(category)

    def _library(self, cache_key):
        if cache_key not in self._libraries:
            self._libraries[cache_key] = queries.read_shipped_json(cache_key)
        return self._libraries[cache_key]

    def _members(self):
        """{family: names of its entries} for the open category."""
        if self.category not in self._families:
            families, cache_key = {}, CATEGORIES[self.category].cache_key
            for name, entry in self._library(cache_key).items():
                families.setdefault(mod_changes.content_family(cache_key, name, entry), []).append(name)
            self._families[self.category] = families
        return self._families[self.category]

    def items(self):
        """(label, key) for the left list of the open category."""
        if self.page:
            return self.page.items()
        if self.category == mod_changes.RULES_FILE:
            return [(name, name) for name in dict.fromkeys(rule.category for rule in mod_changes.RULES.values())]
        return [item for items in self._folders().values() for item in items]

    def _folders(self):
        """{ListFolder: (label, key) of its items} for the open category, which has a library."""
        families = self._members()
        # Research that unlocks no unit or building is an item too.
        research = [name for name in mod_changes.research_items()[self.category] if name not in families]
        return {ListFolder(self.category, CATEGORIES[self.category].label): [(name, name) for name in families],
                ListFolder(self.category, "Research Only"): [(queries.get_tech_display_name(name), name) for name in research]}

    def _tree_rows(self):
        """The rows of a list with folders, as in Page.tree_rows, or None for a plain list."""
        if self.page:
            return self.page.tree_rows()
        if not CATEGORIES[self.category].cache_key:
            return None
        rows = []
        for folder, items in self._folders().items():
            is_open = folder not in self._closed_folders
            rows.append((folder.label, folder, 0, is_open))
            if is_open:
                rows += [(label, key, 1, None) for label, key in items]
        return rows

    def _change_places(self, item, category):
        """(data file, name) of each place that can have changes of one item, or of the items in a folder of the open category."""
        if isinstance(item, ListFolder):
            return [place for _label, key in self._folders()[item] for place in self._change_places(key, category)]
        if category == mod_changes.RULES_FILE:
            return [(category, name) for name, rule in mod_changes.RULES.items() if rule.category == item]
        return [(category, item), *((mod_changes.RESEARCH_FILE, tech) for tech in mod_changes.research_items()[category].get(item, ()))]

    def is_changed(self, item, category):
        page = self._page_of(category)
        if page:
            return page.is_changed(item)
        return any(name in self.data.get(file_name, {}) for file_name, name in self._change_places(item, category))

    def is_unsaved(self, item, category):
        page = self._page_of(category)
        if page:
            return page.is_unsaved(item)
        return any(self.is_unsaved_change(*place) for place in self._change_places(item, category))

    def value_rows(self):
        """Every number of the open item."""
        if self.category == mod_changes.RULES_FILE:
            return [ValueRow((mod_changes.RULES_FILE, name), rule.label, [mod_changes.base_rule(name)], rule.minimum, rule.maximum)
                    for name, rule in mod_changes.RULES.items() if rule.category == self.item]
        library, tree = self._library(CATEGORIES[self.category].cache_key), self._library("tech_tree")
        rows = []
        for file_name, name in self._change_places(self.item, self.category):
            if file_name == mod_changes.RESEARCH_FILE:
                entries = [tree[name]]
            else:
                entries = [library[member] for member in self._members().get(name, ())]
            for field in dict.fromkeys(field for entry in entries for field in mod_changes.number_fields(entry)):
                minimum = mod_changes.MINIMUMS.get(field, 0)
                values = [value for entry in entries if (value := mod_changes.field_value(entry, field)) is not None]
                rows.append(ValueRow((file_name, name, field), mod_changes.field_label(field), values, minimum))
        return rows

    def select_category(self, category):
        """Open a category at the item that the player used last in it, if that is still open."""
        self._show(category, max((tab for tab in self.editor_tabs if tab.category == category), key=lambda tab: tab.used, default=None))

    def _show(self, category, tab=None):
        if category != self.category:
            self.category = category
            self.search.text = ""
            self.search.active = False
            self.pane("items").value = 0
        self._open_item(tab and tab.item)
        self.refresh_ui()

    def select_item(self, item):
        self._open_item(item)
        self.refresh_ui()

    def select_row(self, key):
        """Click a row of the list. A click on a folder opens or closes it. A page can also have rows that are not items."""
        if isinstance(key, ListFolder):
            self._closed_folders ^= {key}
            self.refresh_ui()
        elif not (self.page and self.page.click_row(key)):
            self.select_item(key)
            self._keep_after_double_click()

    # ------------------------------------------------------------------ #
    #                             OPEN ITEMS                              #
    # ------------------------------------------------------------------ #

    def _keep_after_double_click(self):
        """The second quick click on an item keeps its tab."""
        tab, now = self.active_tab, pygame.time.get_ticks()
        if self._last_click[0] is tab and now - self._last_click[1] <= FileBrowserScreen.DOUBLE_CLICK_MS:
            tab.is_preview = False
        self._last_click = tab, now

    def click_tab(self, tab):
        self._show(tab.category, tab)
        self._keep_after_double_click()

    def close_tab(self, tab):
        """Close an open item. Its changes stay in the draft. The details show when no item is open."""
        self.editor_tabs.remove(tab)
        if tab is not self.active_tab:
            self.refresh_ui()
            return
        last = max(self.editor_tabs, key=lambda other: other.used, default=None)
        self._show(last.category if last else "details", last)

    def move_tabs(self, category, items):
        """Follow items that have a new key. `items` has {old key: new key}."""
        for tab in self.editor_tabs:
            if tab.category == category:
                tab.item = items.get(tab.item, tab.item)

    def _new_tab(self, item):
        """Add a tab in the place of the preview, or behind the open tab."""
        tab = EditorTab(self.category, item)
        preview = next((index for index, other in enumerate(self.editor_tabs) if other.is_preview), None)
        if preview is not None:
            self.editor_tabs[preview] = tab
        elif self.active_tab in self.editor_tabs:
            self.editor_tabs.insert(self.editor_tabs.index(self.active_tab) + 1, tab)
        else:
            self.editor_tabs.append(tab)
        return tab

    def _open_item(self, item):
        """Open one entry of the left list. The name of a single level opens its family."""
        if self.active_tab:
            self.active_tab.scroll = self.pane("values").value
        labels = {key: label for label, key in self.items()} if self.category != "details" else {}
        keys = list(labels)
        if item not in keys:
            families = self._members() if CATEGORIES[self.category].cache_key else {}
            item = next((family for family, names in families.items() if item in names), None) or (self.page and self.page.default_item()) or (keys[0] if keys else None)
        # A deleted file is not open any more.
        self.editor_tabs = [tab for tab in self.editor_tabs if tab.category != self.category or tab.item in labels]
        tab = None
        if item is not None:
            tab = next((tab for tab in self.editor_tabs if (tab.category, tab.item) == (self.category, item)), None) or self._new_tab(item)
            tab.used = max(other.used for other in self.editor_tabs) + 1
        for other in self.editor_tabs:
            if other.category == self.category:
                other.label = labels[other.item]
        if tab is not self.active_tab:
            self._reveals = tab is not None
            if tab and self.page:
                self.page.reveal(item)
            elif tab and CATEGORIES[self.category].cache_key:
                self._closed_folders -= {folder for folder, items in self._folders().items() if item in (key for _label, key in items)}
        self.active_tab, self.item = tab, item
        self.pane("values").value = tab.scroll if tab else 0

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
    def tabs_rect(self):
        return pygame.Rect(0, self.TITLE_BAR_H, self.TABS_W, c.SCREEN_HEIGHT - self.TITLE_BAR_H - self.STATUS_BAR_H)

    @property
    def list_rect(self):
        area = self.tabs_rect
        return pygame.Rect(area.right, area.y, self.LIST_W, area.height)

    @property
    def editor_tabs_rect(self):
        """The row of open items above the open one. It stays in place for the details, so that no tab moves under the mouse."""
        area = self.list_rect
        return pygame.Rect(area.right, area.y, c.SCREEN_WIDTH - area.right, self.EDITOR_TAB_H if self.editor_tabs else 0)

    @property
    def editor_rect(self):
        """The area of the open item. The details have no list, so they use its area too."""
        area, top = self.tabs_rect if self.category == "details" else self.list_rect, self.editor_tabs_rect.bottom
        return pygame.Rect(area.right, top, c.SCREEN_WIDTH - area.right, area.bottom - top)

    @property
    def status_rect(self):
        return pygame.Rect(0, c.SCREEN_HEIGHT - self.STATUS_BAR_H, c.SCREEN_WIDTH, self.STATUS_BAR_H)

    @property
    def content_rect(self):
        return self.editor_rect.inflate(-2 * self.PAD, -2 * self.PAD)

    @property
    def values_rect(self):
        area = self.content_rect
        y = area.y + self.HEADER_H + self.COLUMNS_H
        return pygame.Rect(area.x, y, area.width, area.bottom - y)

    def pane_scroll_axis(self, name):
        return "x" if name == "editor_tabs" else "y"

    def pane_rects(self):
        rects = {"editor_tabs": self.editor_tabs_rect} if self.editor_tabs else {}
        if self.category == "details":
            return rects
        area = self.list_rect
        above, below = (self.LIST_BUTTON_STEP if buttons else 0 for buttons in self._list_buttons())
        top = self.search.rect.bottom + self.LIST_PAD + above
        rects["items"] = pygame.Rect(area.x, top, area.width, area.bottom - self.LIST_PAD - below - top)
        if not self.page or self.page.HAS_ROWS:
            rects["values"] = self.values_rect
        return rects

    def refresh_ui(self):
        #: The open right-click menu, and the item that it belongs to.
        self.menu = self._menu_item = None
        self.elements = [make_back_button(self.exit_screen, pos=(self.HEADER_GAP, self.HEADER_GAP))]
        if self.mod is None:
            return
        #: The controls whose color or state follows the draft: {tab or item: button}, and (path, field, button) for each Reset.
        self._tabs, self.item_rows, self._resets = {}, {}, []
        self._add_header()
        for index, (key, category) in enumerate(CATEGORIES.items()):
            tab = MenuRow(pygame.Rect(0, self.tabs_rect.y + index * self.TAB_H, self.TABS_W, self.TAB_H), category.label,
                          key == self.category, lambda k=key: self.select_category(k), sound_kind="select_category")
            self.elements.append(tab)
            self._tabs[key] = tab
        for name, rect in self.pane_rects().items():
            self.pane(name).content_rect = rect
        self._add_editor_tabs()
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
        self._reveals = False
        self.show_changes()

    def show_changes(self):
        """Update the controls that follow the draft. The fields stay, so the player can continue to type."""
        changed = changed_tabs({name: changes for name, changes in self.data.items() if changes}, self.files, bool(self.code.paths))
        unsaved = self.unsaved_tabs()
        for key, tab in self._tabs.items():
            tab.text_color = CHANGED_COLOR if key in changed else c.UI_TEXT_LIGHT
            tab.unsaved = key in unsaved
        for key, row in self.item_rows.items():
            row.text_color = CHANGED_COLOR if self.is_changed(key, self.category) else c.UI_TEXT_LIGHT
            row.unsaved = self.is_unsaved(key, self.category)
        for row in self.editor_tab_rows:
            tab = row.tab
            row.text_color = CHANGED_COLOR if self.is_changed(tab.item, tab.category) else c.UI_TEXT_LIGHT
            row.unsaved = self.is_unsaved(tab.item, tab.category)
            tab.is_preview = tab.is_preview and not row.unsaved
        for path, field, button in self._resets:
            # Reset also clears a chosen operation, and text that is not a number yet.
            button.disabled = self.change_at(path) is None and not field.text and self._operation(path) == "set"
        self._save_button.disabled = not self.has_unsaved_changes()

    def _set_detail(self, key, text):
        self.manifest[key] = text
        self.show_changes()

    def _add_header(self):
        width, y = self.HEADER_BUTTON_W, self.HEADER_GAP
        step = width + self.HEADER_GAP
        x = c.SCREEN_WIDTH - step
        toggle = make_toggle_button(x - 2 * step, y, (width, c.SIZES["small"][1]), "Mod", self.info["enabled"], self.toggle_mod,
                                    font_preset="button_small")
        # A broken mod can still be turned off.
        toggle.disabled = not self.info["valid"] and not self.info["enabled"]
        self._save_button = self.button(x - step, y, width, "green", "Save", self.save, preset="small")
        self.elements += [toggle, self._save_button, self.button(x, y, width, "light_blue", "Export", self.export, preset="small")]

    def _add_details(self):
        area = self.content_rect
        y = area.y
        for key, _label, height in DETAILS:
            field = TextField(area.x, y + 22, self.DETAIL_W, height, self.manifest[key], wrap=height > 40,
                              on_change=lambda text, k=key: self._set_detail(k, text))
            self.elements.append(field)
            y += height + 34

    def _icon(self, item, category):
        page = self._page_of(category)
        return page.icon(item) if page else None

    def _add_editor_tabs(self):
        """Add the open items. The mouse wheel and a drag move them sideways when the row is too short."""
        area, pane = self.editor_tabs_rect, self.pane("editor_tabs")
        # Two files can have one name in different folders. Then their tabs show the folders.
        names = [tab.label.rsplit("/", 1)[-1] for tab in self.editor_tabs]
        self.editor_tab_rows, x = [], 0
        for tab, name in zip(self.editor_tabs, names):
            row = EditorTabRow(x, area.y, area.height, tab, name if names.count(name) == 1 else tab.label, tab is self.active_tab,
                               lambda t=tab: self.click_tab(t), lambda t=tab: self.close_tab(t), icon=self._icon(tab.item, tab.category))
            self.editor_tab_rows.append(row)
            x = row.rect.right
        pane.limit = min(0, area.width - x)
        shown = next((row.rect for row in self.editor_tab_rows if self._reveals and row.is_selected), None)
        if shown:
            pane.value = max(min(pane.value, area.width - shown.right), -shown.x)
        pane.scroll_by(0)
        pane.guard = self.content_hover_guard(pane)
        for row in self.editor_tab_rows:
            row.rect.x += area.x + pane.value
            self.add_pane_row("editor_tabs", row)

    def _add_items(self):
        rect = self.pane_rects()["items"]
        self.elements.append(self.search)
        tree = None if self.search.text else self._tree_rows()
        # (label, key, the folders around it, whether a folder is open)
        items = tree or [(label, key, 0, None) for label, key in text_utils.filter_picker_items(self.items(), self.search.text)]
        if self._reveals:
            keys = [key for _label, key, _depth, _is_open in items]
            self.pane("items").ensure_row_visible(keys.index(self.item) if self.item in keys else None, self.ITEM_ROW_H, rect.height)
        for index, y in self.pane_rows("items", len(items), rect.y, rect.height, self.ITEM_ROW_H):
            label, key, depth, is_open = items[index]
            row = MenuRow(pygame.Rect(rect.x, y, rect.width - self.SCROLLBAR_W, self.ITEM_ROW_H), label, key == self.item,
                          lambda k=key: self.select_row(k), sound_kind="select_sub_category", depth=depth, is_open=is_open,
                          icon=self._icon(key, self.category))
            self.item_rows[key] = row
            self.add_pane_row("items", row)
        search = self.search.rect
        for buttons, y in zip(self._list_buttons(), (search.bottom + self.LIST_PAD, rect.bottom + self.LIST_PAD // 2)):
            # The buttons of one group share the width of the list.
            step = (search.width + self.LIST_PAD) // max(1, len(buttons))
            for index, (label, color, callback) in enumerate(buttons):
                self.elements.append(self.button(search.x + index * step, y, step - self.LIST_PAD, color, label, callback))

    def _list_buttons(self):
        """The buttons above and below the list."""
        return (self.page.top_buttons(), self.page.bottom_buttons()) if self.page else ((), ())

    def _search(self, _text):
        self.pane("items").value = 0
        self.refresh_ui()

    def _add_values(self):
        rect = self.values_rect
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
        self._resets.append((row.path, field, reset))
        for element in (operation_button, field, reset):
            element.rect.height = self.FIELD_H
            self.add_pane_row("values", element)

    def button(self, x, y, width, color, *args, **options):
        button = super().button(x, y, width, color, *args, **options)
        if color in BUTTON_COLORS:
            button.set_colors(*BUTTON_COLORS[color])
        return button

    def _item_with_menu_at(self, position):
        """The key of the list item at a place, if this item has a right-click menu. Otherwise None."""
        if self.page is None or not self.pane_rects()["items"].collidepoint(position):
            return None
        return next((key for key, row in self.item_rows.items() if row.rect.collidepoint(position) and self.page.item_menu(key)), None)

    def has_secondary_action_at(self, position):
        # On a phone, holding a finger on the item is the right click.
        return self._item_with_menu_at(position) is not None

    def _open_menu(self, item, position):
        self.menu = ContextMenu(position, self.page.item_menu(item), self._close_menu)
        self._menu_item = item
        self._cover_buttons()

    def _close_menu(self):
        self.menu = self._menu_item = None
        self._cover_buttons()

    def _cover_buttons(self):
        """Show no hover color on the buttons under the menu."""
        for element in self.elements:
            if isinstance(element, Button):
                element.hover_blocker = self.menu

    @property
    def listening_for(self):
        # The menu and a drag use every key, so that Escape stops only them.
        return self.menu is not None or self.page is not None and self.page.dragged_item is not None or super().listening_for

    def handle_events(self, events):
        for event in events:
            used = self.menu.handle_event(event) if self.menu else self.page is not None and self.page.handle_event(event)
            if not used and self.mod is not None and mod_maker_pages.is_shortcut(event, pygame.K_s):
                self._press_save()
            elif not used:
                super().handle_events([event])

    def _press_save(self):
        """Save with the keyboard. The player continues to type in the same field."""
        if self._save_button.disabled:
            return
        sound_effects.play_ui_sound(self._save_button.sound_kind)
        index = next((index for index, element in enumerate(self.elements) if isinstance(element, TextField) and element.active), None)
        typing = None if index is None else self.elements[index]
        self.save()
        if typing and index < len(self.elements) and isinstance(self.elements[index], TextField):
            self.elements[index].take_focus(typing)

    def cancel_pointer_input(self, *, keep_drag=False):
        super().cancel_pointer_input()
        if self.page and not keep_drag:
            self.page.cancel_drag()

    def additional_events(self, event):
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 3:
            item = self._item_with_menu_at(event.pos)
            if item is not None:
                self._open_menu(item, event.pos)
                return
        self.route_pane_scroll(event)

    def handle_back_key(self):
        if self.page and self.page.stop_finding():
            return
        # A code field uses Escape and every other key while the player types in it.
        if not (self.page and self.page.is_typing):
            super().handle_back_key()

    def update(self):
        if self.page:
            self.page.update()

    # ------------------------------------------------------------------ #
    #                              RENDERING                              #
    # ------------------------------------------------------------------ #

    def get_title(self):
        return text_utils.fit_text(self.title, fonts.get(self.title_preset), self.TITLE_W)

    def draw(self, surface):
        if self.mod is not None:
            marked = {self._menu_item, *(self.page.marked_rows() if self.page else ())}
            for key, row in self.item_rows.items():
                row.is_marked = key in marked
                # A dragged row shows only at the mouse, and its place stays free.
                row.visible = not self.page or key != self.page.dragged_item
        # ModalScreen draws the parent screen and a popup panel.
        Screen.draw(self, surface)
        if self.page:
            self.page.draw_over(surface)
        if self.menu:
            self.menu.draw(surface)

    def draw_elements(self, surface):
        self.draw_panes(surface, backdrops={"values": self._draw_values})

    def draw_background(self, surface):
        panels = [("_title", pygame.Rect(0, 0, c.SCREEN_WIDTH, self.TITLE_BAR_H)), ("_tabs", self.tabs_rect), ("", self.editor_rect),
                  ("_status", self.status_rect)]
        if self.category != "details":
            panels.append(("_list", self.list_rect))
        if self.editor_tabs:
            area = self.editor_tabs_rect
            panels.append(("_list", pygame.Rect(self.editor_rect.x, area.y, area.right - self.editor_rect.x, area.height)))
        for name, rect in panels:
            draw_pixel_background(surface, rect, EDITOR_PANEL_STYLES[f"mod_maker{name}"])

    def _draw_status(self, surface):
        """The mistake in the open item on the left. The place of the caret and what the mod waits for on the right."""
        font, bar = fonts.get("small"), self.status_rect
        state = mod_state(self.info)
        right = bar.right
        if state.text:
            right -= font.size(state.text)[0] + 2 * self.PAD
            self._draw_status_part(surface, pygame.Rect(right, bar.y, bar.right - right, bar.height), state.color, state.text)
        place = self.page.place() if self.page else None
        if place:
            label = font.render(place, True, c.COLOR_WHITE)
            right -= label.get_width() + self.PAD
            surface.blit(label, label.get_rect(midleft=(right, bar.centery)))
        problem = self.page.problem() if self.page else None
        if problem:
            text = text_utils.fit_text(problem, font, right - 3 * self.PAD)
            self._draw_status_part(surface, pygame.Rect(0, bar.y, font.size(text)[0] + 2 * self.PAD, bar.height), "red", text)

    def _draw_status_part(self, surface, rect, color, text):
        draw_pixel_background(surface, rect, {**EDITOR_PANEL_STYLES["mod_maker_status"], "color": c.UI_COLORS[color][0]})
        label = fonts.get("small").render(text, True, c.COLOR_WHITE)
        surface.blit(label, label.get_rect(center=rect.center))

    def additional_draw(self, surface):
        if self.mod is None:
            return
        self._draw_status(surface)
        area = self.content_rect
        if self.category == "details":
            y = area.y
            for _key, label, height in DETAILS:
                self.label(surface, label, (area.x, y))
                y += height + 34
            return
        self.label(surface, CATEGORIES[self.category].label.upper(), (self.search.rect.x, self.list_rect.y + self.LIST_PAD), c.UI_TEXT_LIGHT)
        rect = self.values_rect
        item_label = next((label for label, key in self.items() if key == self.item), "")
        font = fonts.get("heading2")
        item_label = text_utils.fit_text(item_label, font, rect.width - (self.page.header_buttons_w if self.page else 0))
        surface.blit(font.render(item_label, True, c.UI_TEXT_BRIGHT), (rect.x, area.y + 4))
        if self.page:
            self.page.draw(surface, rect)
        else:
            for x, text in ((self.GAME_X, "Game"), (self.OPERATION_X, "Change"), (self.RESULT_X, "New Value")):
                self.label(surface, text, (rect.x + x, rect.y - self.COLUMNS_H + 4))
        for name, pane in self.pane_rects().items():
            if name != "editor_tabs":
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

def open_mod_maker(screen, mod_id, category="details", item=None):
    """Go from a screen to one mod. Edit buttons in the game then change this mod until the player opens another."""
    global _open_mod, _open_at
    _open_mod, _open_at = mod_id, (category, item)
    screen.go_to("MOD_MAKER")


def create_mod(screen, name=""):
    """Ask for a name, make an empty mod, and open it. `name` is the text that the player starts with."""
    def named(name):
        if not name or not name.strip():
            return
        try:
            mod_id = mod_loader.create_mod(name.strip())
        except modding.ModError as error:
            # The player returns to the typed name after the message.
            create_mod(screen, name)
            dialogs.show_error("Create Mod", str(error))
            return
        except OSError as error:
            dialogs.show_error("Create Mod", f"Could not make the mod: {error}")
            return
        sync_persisted_dir(c.MODS_DIR)
        open_mod_maker(screen, mod_id)

    dialogs.ask_string("Create Mod", "Name:", named, initial=name, allow_empty=False, max_length=40)


def editable_mod(game):
    """The mod that Edit buttons in this game change, or None. Players in one multiplayer game need the same rules.

    The mod must be on, because a saved change of another mod does nothing in this game.
    """
    if _open_mod is None or game.session.is_networked or not mod_loader.is_mod_active(_open_mod):
        return None
    mod = mod_loader.read_mod(mod_loader.mod_path(_open_mod))
    return None if mod.error else _open_mod

"""The Mod Maker: make a mod in the game, without another program.

It edits one mod folder in mods/. The mod stores only what it changes, so an update of the game keeps every other
value current. data/mod_changes.py owns the format of the changes and their effect. This screen only shows them.
"""

import copy
import os
from pathlib import Path
from typing import NamedTuple

import pygame

import data.constants as c
import mod_loader
import modding
from data import formulas, mod_changes, mod_code, mod_items, queries, unit_variants
from data.io import mod_assets
from data.platform import downloads_dir, sync_persisted_dir
from screens.editors import mod_maker_formula, mod_maker_items, mod_maker_pages, mod_maker_research
from screens.editors.mod_maker_list import (ACCENT_COLORS, BUTTON_COLORS, CHANGED_COLOR, PLAIN_COLORS, EditorTab, EditorTabRow,
                                            MenuRow, NameEdit, OwnRow, is_shortcut)
from ui import dialogs, sound_effects
from ui.background_styles import EDITOR_PANEL_STYLES
from ui.dialogs import file_exchange, pickers
from ui.dialogs.file_browser_screen import FileBrowserScreen, icon_image
from ui.navigation import screen_runner
from ui.navigation.modal_screen import ModalScreen
from ui.navigation.screen import Screen
from ui.rendering import symbol_loader
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import (OVERLAY_BUTTON_GAP, OVERLAY_BUTTON_SIZE, TextField, draw_pixel_background, make_back_button,
                                    make_info_button, make_overlay_buttons)

# The mod that the player opened last in this session. Edit buttons in the game open this mod.
_open_mod = None
# The (category, item) that the Mod Maker shows first when it opens.
_open_at = ("details", None)

OPERATION_LABELS = {"set": "Set", "multiply": "x", "add": "+", mod_changes.FORMULA: "="}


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


#: The data files with changes of research. The tabs of units and buildings show them.
RESEARCH_FILES = (mod_changes.RESEARCH_FILE, mod_changes.DISPLAY_FILE)


def _research_tabs(names):
    """The keys of the CATEGORIES that show some of the game's own research."""
    return {key for key, items in mod_changes.research_items().items() if any(tech in names for techs in items.values() for tech in techs)}


def changed_tabs(data, assets, has_code):
    """The keys of the CATEGORIES that have content in a mod, in tab order.

    `data` has {data file: the names that it changes}, and `assets` has names.
    """
    changed = {*data, *_research_tabs({name for file_name in RESEARCH_FILES for name in data.get(file_name, ())}),
               *(("code",) if has_code else ()), *map(_asset_tab, assets)}
    return [key for key in CATEGORIES if key in changed]


def _asset_tab(name):
    """The key of the category that shows an image or a sound of a mod."""
    return "sounds" if name.lower().endswith(mod_assets.SOUND_EXTENSIONS) else mod_maker_items.image_category(name) or "art"


def changed_categories(info):
    """The labels of the tabs that have content in a mod, from a result of mod_loader.describe_mod."""
    return [CATEGORIES[key].label for key in changed_tabs(info["data"], info["assets"], info["has_code"])]


class ListFolder(NamedTuple):
    """The key of a folder in the list of units or buildings."""
    category: str
    label: str


class ValueRow(NamedTuple):
    """One number, or one On/Off value, that a mod can change."""
    #: The keys that lead to the change inside the mod's data.
    path: tuple
    label: str
    #: The game's own values. A family has one for each level.
    values: list
    minimum: float
    maximum: float = None
    section: str = None
    #: The level of a unit or building for each value.
    names: tuple = ()
    #: The text in the place of the game's own values, or None.
    game_text: str = None

    @property
    def is_flag(self):
        return isinstance(self.values[0], bool)


class FormulaPart(NamedTuple):
    """One of the lines that the open formula covers, below the row of its value."""
    row: ValueRow
    index: int


class ItemRow(NamedTuple):
    """One line about a new unit or building."""
    label: str
    text: str
    #: Makes the controls of the line for its y position.
    make: object = lambda y: ()
    icon: object = None


class ModMakerScreen(ModalScreen):
    """A screen with the layout of a code editor: a title bar, the tabs, the list, the open items, and a status bar.

    It uses only the widgets of ModalScreen, and not the frozen parent screen and the popup panel.
    """
    ROW_HEIGHT = 40
    title_preset = "heading2"

    TITLE_BAR_H, STATUS_BAR_H = 56, 26
    title_y = 14
    HEADER_BUTTON_W, HEADER_GAP = 110, 8
    #: The "|" between two groups of buttons.
    SEPARATOR_W = 6
    TITLE_W = 510
    TABS_W, TAB_H = 116, 42
    LIST_W, LIST_PAD = 256, 8
    LIST_CAPTION_H = 30
    EDITOR_TAB_H = 34
    LIST_BUTTON_STEP = 36
    LIST_ICON_GAP = 4
    ITEM_ROW_H = 28
    SEARCH_H = 30
    SCROLLBAR_W = 15
    HEADER_H = 40
    COLUMNS_H = 24
    FIELD_H = 28
    # Columns of a value row, from the left edge of the values.
    GAME_X, OPERATION_X, FIELD_X, RESULT_X = 300, 440, 500, 620
    OPERATION_W, FIELD_W, RESET_W = 50, 110, 70
    DETAIL_W = 620
    LEVEL_W, VIEW_W = 120, 180

    def __init__(self):
        super().__init__(None, "Mod Maker")
        self.background = None
        self.controller = None
        self.mod = None
        self._pages = {}
        self.name_edit = NameEdit(self)
        #: The open items, from left to right, and the one that the player sees. The details are not one of them.
        self.editor_tabs, self.active_tab = [], None
        self.category = "details"
        self.manifest = dict.fromkeys((key for key, _label, _height in DETAILS), "")
        self.refresh_ui()

    def on_enter(self, app, previous):
        self.controller = app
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
        self.code = mod_code.CodeDraft(os.path.join(self.mod.path, mod_loader.CODE_DIR), self.mod.language, self.mod.manifest.get("code_order", ()))
        self._remember_saved()
        self._pages = {}
        self.content = mod_maker_items.DraftContent(self)
        self.research_view = mod_maker_research.ResearchView(self)
        self.formula = mod_maker_formula.FormulaEditor(self)
        #: Whether an item with research shows its place in the research screen, and not its numbers.
        self._shows_research = False
        #: The ID of the level that the player changes, or None for all levels.
        self.level = None
        #: The mistake in the number of levels that the player typed, or None.
        self._levels_problem = None
        #: Each ListFolder that hides its items.
        self._closed_folders = set()
        #: {path of a value: the operation that its button shows}, for values without a change.
        self._operations = {}
        self.editor_tabs, self.active_tab = list(tabs), None
        #: Whether the next layout scrolls the list and the tabs to the open item.
        self._reveals = False
        #: (tab, time) of the last click on an item, to find a double click.
        self._last_click = None, 0
        self.name_edit = NameEdit(self)
        area = self.list_rect
        self.search = TextField(area.x + self.LIST_PAD, area.y + self.LIST_CAPTION_H, area.width - 2 * self.LIST_PAD, self.SEARCH_H,
                                on_change=self._search)
        self.category = category
        self._open_item(item)
        self.read_state()
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                            THE SAVED MOD                            #
    # ------------------------------------------------------------------ #

    def read_state(self):
        """Read again whether the saved mod is on and what waits for a restart."""
        self.info = mod_loader.describe_mod(self.mod.id)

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
        research = {name for file_name in RESEARCH_FILES for name in (*self.data.get(file_name, {}), *data.get(file_name, {}))
                    if self.is_unsaved_change(file_name, name)}
        tabs |= _research_tabs(research)
        tabs |= {category for category, item in self.content.additions if research.intersection(self.content.techs(category, item))}
        tabs |= {key for key, changed in (("details", self.manifest != manifest), ("code", self.code.changed)) if changed}
        return tabs | {_asset_tab(name) for name in self.files.keys() | self._saved_files.keys() if self.is_unsaved_file(name)}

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
        self.content.clear()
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
        mod_maker_items.remove_lost_changes(self)
        try:
            conflict = self.code.conflict()
            if conflict:
                self._ask_about_conflict(conflict, retry or self.save)
                return False
            # Another program can change mod.json, so keep the keys that this screen does not show.
            details = {key: text for key, text in self.manifest.items() if key != "name"}
            manifest = {**mod_loader.read_mod(self.mod.path).manifest, **details}
            for key, value, default in (("language", self.code.language, "python"), ("code_order", self.code.order, [])):
                manifest.pop(key, None)
                if value != default:
                    manifest[key] = value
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
        targets = {name: mod_loader.asset_path(self.mod.id, name) for name in self.files}
        # Read every file first. The image of a renamed item comes from a file that this save removes or replaces.
        changed = {name: source if isinstance(source, pygame.Surface) else Path(source).read_bytes()
                   for name, source in self.files.items() if source != targets[name]}
        for name in self._saved_files.keys() - self.files.keys():
            if os.path.isfile(self._saved_files[name]):
                os.remove(self._saved_files[name])
        for name, source in changed.items():
            target = targets[name]
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if isinstance(source, pygame.Surface):
                pygame.image.save(source, target)
            else:
                Path(target).write_bytes(source)
            self.files[name] = target
        self.content.clear_images()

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

    def _members(self):
        """{family: names of its entries} for the open category."""
        return self.content.members(self.category, CATEGORIES[self.category].cache_key)

    @property
    def addition(self):
        """The mod_items.Addition of the open item, or None for the game's own content."""
        return self.content.additions.get((self.category, self.item))

    def level_names(self):
        """The entries of the open unit or building, from the first level to the last one."""
        return self._members().get(self.item, []) if CATEGORIES[self.category].cache_key else []

    @property
    def shows_research(self):
        """Whether the preview of the research screen is open."""
        return bool(self._shows_research and self.item is not None and CATEGORIES[self.category].cache_key
                    and self.content.techs(self.category, self.item))

    def items(self):
        """(label, key) for the left list of the open category."""
        if self.page:
            return self.page.items()
        if self.category == mod_changes.RULES_FILE:
            return [(name, name) for name in dict.fromkeys(rule.category for rule in mod_changes.RULES.values())]
        return [item for folder in self._folders() for item in self._folder_items(folder)]

    def _folder_items(self, folder):
        """(label, key) of the items in a folder of the open category, and in the folders inside it."""
        for label, key in self._all_folders()[folder]:
            if isinstance(key, ListFolder):
                yield from self._folder_items(key)
            else:
                yield label, key

    def _all_folders(self):
        """The _folders, and the folders inside them: a unit is in one folder with the units that follow it."""
        folders = {}
        for folder, items in self._folders().items():
            rows = folders[folder] = []
            for label, key in items:
                group = unit_variants.unit_group(key) if self.category == "units" else ()
                if not group:
                    rows.append((label, key))
                    continue
                inner = ListFolder(self.category, group[0])
                if inner not in folders:
                    folders[inner] = []
                    rows.append((inner.label, inner))
                folders[inner].append((label, key))
        return folders

    def _folders(self):
        """{ListFolder: (label, key) of its items} for the open category, which has a library."""
        families = self._members()
        new = [name for name in families if (self.category, name) in self.content.additions]
        # Research that unlocks no unit or building is an item too.
        research = [name for name in mod_changes.research_items()[self.category] if name not in families]
        label = CATEGORIES[self.category].label
        return {**({ListFolder(self.category, f"New {label}"): [(name, name) for name in new]} if new else {}),
                ListFolder(self.category, label): [(name, name) for name in families if name not in new],
                ListFolder(self.category, "Research Only"): [(queries.get_tech_display_name(name), name) for name in research]}

    def _tree_rows(self):
        """The rows of a list with folders, as in Page.tree_rows, or None for a plain list."""
        if self.page:
            return self.page.tree_rows()
        if not CATEGORIES[self.category].cache_key:
            return None
        folders, rows = self._all_folders(), []

        def add(folder, depth):
            is_open = folder not in self._closed_folders
            rows.append((folder.label, folder, depth, is_open))
            for label, key in folders[folder] if is_open else ():
                if isinstance(key, ListFolder):
                    add(key, depth + 1)
                else:
                    rows.append((label, key, depth + 1, None))

        for folder in self._folders():
            add(folder, 0)
        return rows

    def _change_places(self, item, category):
        """(data file, name) of each place that can have changes of one item, or of the items in a folder of the open category."""
        if isinstance(item, ListFolder):
            # The folder of the new items goes away with the last one.
            return [place for _label, key in self._all_folders().get(item, ()) for place in self._change_places(key, category)]
        if category == mod_changes.RULES_FILE:
            return [(category, name) for name, rule in mod_changes.RULES.items() if rule.category == item]
        levels = self.content.members(category, CATEGORIES[category].cache_key).get(item, ())
        return [(category, item), *((category, level) for level in levels if level != item),
                *((file_name, tech) for file_name in RESEARCH_FILES for tech in self.content.techs(category, item))]

    def is_changed(self, item, category):
        page = self._page_of(category)
        if page:
            return page.is_changed(item)
        return any(name in self.data.get(file_name, {}) for file_name, name in self._change_places(item, category))

    def _is_unsaved_image(self, item, category):
        if isinstance(item, ListFolder):
            return any(self._is_unsaved_image(key, category) for _label, key in self._all_folders().get(item, ()))
        return category in mod_maker_items.KINDS and self.is_unsaved_file(mod_maker_items.image_name(category, item))

    def is_unsaved(self, item, category):
        page = self._page_of(category)
        if page:
            return page.is_unsaved(item)
        return (any(self.is_unsaved_change(*place) for place in self._change_places(item, category))
                or self._is_unsaved_image(item, category) and mod_items.is_new_name(item if isinstance(item, str) else ""))

    def value_rows(self):
        """Every number and On/Off value of the open item, or of its open level."""
        if self.category == mod_changes.RULES_FILE:
            return [ValueRow((mod_changes.RULES_FILE, name), rule.label, [mod_changes.base_rule(name)], rule.minimum, rule.maximum, rule.section)
                    for name, rule in mod_changes.RULES.items() if rule.category == self.item]
        cache_key = CATEGORIES[self.category].cache_key
        library, members, rows = self.content.library(cache_key), self.level_names(), []
        sections = {}
        for name in [self.level] if self.level else members:
            for section, fields in mod_changes.stat_sections(cache_key, name, library[name]).items():
                sections.setdefault(section, {}).update(dict.fromkeys(fields))
        for section, fields in sections.items():
            rows += [self._value_row(library, members, field, section) for field in fields]
        if self.level is None:
            tree = self.content.library("tech_tree")
            for tech in self.content.techs(self.category, self.item):
                rows += [ValueRow((mod_changes.RESEARCH_FILE, tech, field), mod_changes.field_label(field), [mod_changes.field_value(tree[tech], field)],
                                  mod_changes.MINIMUMS.get(field, 0), section="Research") for field in mod_changes.number_fields(tree[tech])]
        return rows

    def _value_row(self, library, members, field, section):
        """The ValueRow of one stat, for the open level or for all levels."""
        values = mod_changes.level_values({name: library[name] for name in ([self.level] if self.level else members)}, field)
        minimum = min(mod_changes.field_minimum(library[name], field) for name in values)
        followed = {mod_changes.followed_field(library[name], field) for name in values}
        source = followed.pop() if len(followed) == 1 else None
        return ValueRow((self.category, self.level or self.item, field), mod_changes.field_label(field), list(values.values()), minimum,
                        section=section, names=tuple(values), game_text=source and f"Same as normal {mod_changes.field_label(source)}")

    def new_values(self, row):
        """The values of a row with the changes of this mod. Raises ValueError for a change that does not fit."""
        if row.names:
            values, problems = self._new_level_values(row.path[-1])
            problem = next((problems[name] for name in row.names if name in problems), None)
            if problem:
                raise problem
            return [values[name] for name in row.names]
        change = self.change_at(row.path)
        return [value if change is None else mod_changes.changed_value(value, change, row.minimum, row.maximum) for value in row.values]

    def _new_level_values(self, field):
        """({level: new value}, {level: its mistake}) of one stat in all levels of the open unit or building."""
        key = self.category, self.item, field
        if key not in self.content.new_values:
            library = self.content.library_before(self.item, CATEGORIES[self.category].cache_key)
            entries, problems = {name: library[name] for name in self.level_names()}, {}
            base = mod_changes.unit_base(library, self._members(), self.item)
            values = mod_changes.level_values(entries, field)
            # The change of all levels is before the changes of single levels. An item with the name of its only level has one change.
            for name in dict.fromkeys((self.item, *values)):
                change = self.change_at((self.category, name, field))
                if change is None:
                    continue
                levels = [name] if name in values else list(values)
                try:
                    if mod_changes.is_formula(change):
                        new = mod_changes.formula_values(entries, values, field, change, lambda: self.content.research()[0], base)
                    else:
                        new = {level: mod_changes.changed_value(values[level], change, mod_changes.field_minimum(entries[level], field))
                               for level in levels}
                except ValueError as problem:
                    problems.update(dict.fromkeys(levels, problem))
                    continue
                for level in levels:
                    values[level] = new[level]
                    problems.pop(level, None)
            self.content.new_values[key] = values, problems
        return self.content.new_values[key]

    def has_change(self, row):
        """Whether the mod changes a value itself, or changes the unit that this unit follows."""
        paths = [(self.category, name, row.path[-1]) for name in (self.item, *row.names)] if row.names else [row.path]
        if any(self.change_at(path) is not None for path in paths):
            return True
        # A value that is the same as another one of this unit has no number of its own.
        return bool(row.names and not row.game_text) and self.new_values(row) != row.values

    def select_category(self, category):
        """Open a category at the item that the player used last in it, if that is still open."""
        last = max((tab for tab in self.editor_tabs if tab.category == category), key=lambda tab: tab.used, default=None)
        self.show(category, last and last.item)

    def show(self, category, item=None):
        """Open an item of any category, or for None the first one."""
        if category != self.category:
            self.category = category
            self.search.text = ""
            self.search.active = False
            self.pane("items").value = 0
        self._open_item(item)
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
        self.show(tab.category, tab.item)
        self._keep_after_double_click()

    def close_tab(self, tab):
        """Close an open item. Its changes stay in the draft. The details show when no item is open."""
        self.editor_tabs.remove(tab)
        if tab is not self.active_tab:
            self.refresh_ui()
            return
        last = max(self.editor_tabs, key=lambda other: other.used, default=None)
        self.show(last.category if last else "details", last and last.item)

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
            self.level = self._levels_problem = self.formula.path = None
            if tab and self.page:
                self.page.reveal(item)
            elif tab and CATEGORIES[self.category].cache_key:
                self._closed_folders -= {folder for folder in self._all_folders() if item in (key for _label, key in self._folder_items(folder))}
        self.active_tab, self.item = tab, item
        if self.level not in self.level_names():
            self.level = None
        self.pane("values").value = tab.scroll if tab else 0

    # ------------------------------------------------------------------ #
    #                            ONE VALUE ROW                            #
    # ------------------------------------------------------------------ #

    def _operation(self, path):
        change = self.change_at(path)
        if isinstance(change, dict) and len(change) == 1:
            return next(iter(change))
        return "set" if change is not None else self._operations.get(path, "set")

    def _can_use_formula(self, path):
        """Whether a value has a different number for each level of a unit or building, so that a formula is useful."""
        return path[:2] == (self.category, self.item) and len(self.level_names()) > 1

    def next_operation(self, path):
        """Go to the next of Set, x, +, and =, and keep the number and the formula that the player typed."""
        operations = [*mod_changes.OPERATIONS, *([mod_changes.FORMULA] if self._can_use_formula(path) else [])]
        before, change = self._operation(path), self.change_at(path)
        operation = operations[(operations.index(before) + 1) % len(operations)]
        if mod_changes.FORMULA in (before, operation):
            change = self.formula.switch(path, operation)
        elif change is not None:
            change = {operation: change[before] if isinstance(change, dict) else change}
        self._operations[path] = operation
        self.set_change(path, change)
        if operation == mod_changes.FORMULA:
            self.formula.open(path)
        else:
            self.refresh_ui()

    def set_formula(self, path, text):
        """Store the formula that the player typed. It stays in the draft with a mistake, and the status bar shows the mistake."""
        self._operations[path] = mod_changes.FORMULA
        self.set_change(path, {mod_changes.FORMULA: text} if text.strip() else None)

    def type_value(self, path, text):
        """Store what the player typed. Text that is not a number yet removes the change."""
        number = _parse_number(text)
        operation = self._operation(path)
        self._operations[path] = operation
        self.set_change(path, None if number is None else {operation: number})

    def reset_value(self, path):
        self._operations.pop(path, None)
        self.formula.forget(path)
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
        above, below = (self.LIST_BUTTON_STEP * len(rows) for rows in self._list_buttons())
        top = self.search.rect.bottom + self.LIST_PAD + above
        rects["items"] = pygame.Rect(area.x, top, area.width, area.bottom - self.LIST_PAD - below - top)
        if self.page.HAS_ROWS if self.page else not self.shows_research:
            rects["values"] = self.values_rect
        return rects

    def refresh_ui(self):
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
        #: (visible line, y), and (ValueRow, area) of the open formula, or None when the player does not see it.
        self._rows, self._formula_area = [], None
        if self.category == "details":
            self._add_details()
        else:
            self._add_items()
            if self.page:
                self.pane("values").limit = 0
                self.page.build(self.values_rect)
            else:
                self._add_view_buttons()
                if self.shows_research:
                    self.research_view.build()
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
            button.disabled = self.change_at(path) is None and self._operation(path) == "set" and not field.text
        self._save_button.disabled = not self.has_unsaved_changes()

    def _set_detail(self, key, text):
        self.manifest[key] = text
        self.show_changes()

    def open_overlay(self, state):
        """Open Settings or Music. Back returns to the same draft."""
        # Settings can change the art of the units in the lists.
        screen_runner.open_state_over(self.controller, state, self, self.refresh_ui)

    @property
    def _header_separator_x(self):
        """The center of the "|" at the right of Back."""
        return self.HEADER_GAP + c.SIZES["small"][0] + self.HEADER_GAP + self.SEPARATOR_W // 2

    def _add_header(self):
        width, y = self.HEADER_BUTTON_W, self.HEADER_GAP
        right = self._header_separator_x + self.SEPARATOR_W // 2 + self.HEADER_GAP + 2 * OVERLAY_BUTTON_SIZE[0] + OVERLAY_BUTTON_GAP
        for button in make_overlay_buttons(right, self.open_overlay, top=y):
            button.set_colors(*PLAIN_COLORS)
            self.elements.append(button)
        step = width + self.HEADER_GAP
        x = c.SCREEN_WIDTH - step
        self._save_button = self.button(x - step, y, width, "green", "Save", self.save, preset="small")
        self.elements += [self._save_button, self.button(x, y, width, "light_blue", "Export", self.export, preset="small")]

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
            area, options = pygame.Rect(rect.x, y, rect.width - self.SCROLLBAR_W, self.ITEM_ROW_H), {"depth": depth, "is_open": is_open}
            options["icon"] = self._icon(key, self.category)
            select, actions = lambda k=key: self.select_row(k), self._row_actions(key)
            if actions:
                delete, rename = actions
                row = OwnRow(area, label, key == self.item, select, delete, lambda k=key, start=rename: self._click_name(k, start), **options)
            else:
                row = MenuRow(area, label, key == self.item, select, sound_kind="select_sub_category", **options)
            self.item_rows[key] = row
            self.add_pane_row("items", row)
        self.name_edit.place()
        for rows, y in zip(self._list_buttons(), (self.search.rect.bottom + self.LIST_PAD, rect.bottom + self.LIST_PAD // 2)):
            for index, buttons in enumerate(rows):
                self._add_list_buttons(y + index * self.LIST_BUTTON_STEP, buttons)

    def _row_actions(self, key):
        """(delete, rename) of an item that the mod itself has, or None for another item."""
        if self.page:
            return self.page.row_actions(key)
        if (self.category, key) in self.content.additions:
            return lambda: mod_maker_items.start_delete_item(self, key), lambda: mod_maker_items.start_rename_item(self, key)
        return None

    def _click_name(self, key, start_rename):
        is_open = key == self.item or self.page is not None and key in self.page.marked_rows()
        self.name_edit.click(key, is_open, start_rename)

    def _add_list_buttons(self, y, buttons):
        """Add one row of buttons. They share the width of the list, but a "?" button at the left is only a square."""
        x, right = self.search.rect.x, self.search.rect.right + self.LIST_PAD
        if buttons[0][0] == "?":
            self.elements.append(make_info_button(x, y, buttons[0][2]))
            x += c.SIZES["scenario_setting_info"][0] + self.LIST_PAD
            buttons = buttons[1:]
        step = (right - x) // len(buttons)
        for index, (label, color, callback, *icon) in enumerate(buttons):
            button = self.button(x + index * step, y, step - self.LIST_PAD, color, label, callback)
            if icon:
                # The image and the text must fit side by side.
                button.image, button.image_label_gap, button.font = icon_image(*icon), self.LIST_ICON_GAP, fonts.get("tiny")
            self.elements.append(button)

    def _list_buttons(self):
        """The rows of buttons above and below the list."""
        if self.category in mod_maker_items.KINDS:
            word = mod_maker_items.KINDS[self.category][0]
            return (((f"New {word}", "green", lambda: mod_maker_items.start_new_item(self)),),), ()
        return (self.page.top_buttons(), self.page.bottom_buttons()) if self.page else ((), ())

    def _search(self, _text):
        self.pane("items").value = 0
        self.refresh_ui()

    # -- the views of a unit, building, or research ---------------------- #

    def _view_buttons(self):
        """(label, width, callback) of the buttons at the right of the item's name, from right to left."""
        if self.page or not CATEGORIES[self.category].cache_key or self.item is None:
            return []
        buttons = []
        if self.content.techs(self.category, self.item):
            buttons.append(("Stats" if self.shows_research else "Research Appearance", self.VIEW_W, self.toggle_research))
        if self.shows_research:
            if self.research_view.level_count > 1:
                label = "All Levels" if self.research_view.shows_all_levels else f"Level {self.research_view.level}"
                buttons.append((label, self.LEVEL_W, self.research_view.pick_level))
        elif len(names := self.level_names()) > 1:
            label = f"Level {names.index(self.level) + 1}" if self.level else "All Levels"
            buttons.append((label, self.LEVEL_W, self.pick_level))
        return buttons

    def _add_view_buttons(self):
        x = self.content_rect.right
        for label, width, callback in self._view_buttons():
            x -= width
            self.elements.append(self.button(x, self.content_rect.y, width, "light_blue", label, callback, preset="small"))
            x -= self.HEADER_GAP

    def toggle_research(self):
        self._shows_research = not self._shows_research
        self.refresh_ui()

    def pick_level(self):
        library = self.content.library(CATEGORIES[self.category].cache_key)
        levels = [(f"{number}: {queries.get_unit_display_name(name, library)}" if self.category == "units" else f"{number}: {name}", name)
                  for number, name in enumerate(self.level_names(), 1)]
        pickers.open_listbox_selector(self, "Level", "Level:", [("All Levels", ""), *levels], self.show_level, selected_value=self.level or "",
                                      row_color=lambda name: "orange" if self.has_level_change(name) else "blue")

    def has_level_change(self, name):
        """Whether the mod changes a value of one level itself. An empty name is the page of all levels."""
        if self.data.get(self.category, {}).get(name or self.item, {}).keys() - set(mod_items.ITEM_FIELDS):
            return True
        tree, changes = self.content.library("tech_tree"), self.data.get(mod_changes.RESEARCH_FILE, {})
        return not name and any(field in changes.get(tech, {}) for tech in self.content.techs(self.category, self.item)
                                for field in mod_changes.number_fields(tree[tech]))

    def show_level(self, name):
        """Show the numbers of one level. An empty name shows all levels."""
        self.level = name or None
        self.pane("values").value = 0
        self.refresh_ui()

    def _add_values(self):
        rect, pane = self.values_rect, self.pane("values")
        rows = self._page_rows()
        # The page is shorter after a formula closes.
        pane.limit = min(0, rect.height - len(rows) * self.ROW_HEIGHT)
        pane.scroll_by(0)
        for index, y in self.pane_rows("values", len(rows), rect.y, rect.height):
            row = rows[index]
            if isinstance(row, FormulaPart):
                if self._formula_area is None:
                    area = pygame.Rect(rect.x, y - row.index * self.ROW_HEIGHT, rect.width - self.SCROLLBAR_W, self.formula.ROWS * self.ROW_HEIGHT)
                    self._formula_area = row.row, area
                    self.formula.build(row.row, area)
                continue
            self._rows.append((row, y))
            if isinstance(row, ValueRow):
                self._add_value_row(row, rect, y)
            elif isinstance(row, ItemRow):
                for element in row.make(y + (self.ROW_HEIGHT - self.FIELD_H) // 2):
                    element.rect.height = self.FIELD_H
                    self.add_pane_row("values", element)

    def _page_rows(self):
        """The lines of the open item: a ValueRow, an ItemRow, the name of a section, or a FormulaPart."""
        rows = []
        if self.addition and self.level is None:
            rows += [f"New {mod_maker_items.KINDS[self.category][0]}", *self._item_rows()]
        values = self.value_rows()
        # One section needs no name.
        named = bool(rows) or len({row.section for row in values}) > 1
        for before, row in zip([None, *values], values):
            if named and (before is None or before.section != row.section):
                rows.append(row.section)
            rows.append(row)
            if self._shows_formula(row):
                rows += [FormulaPart(row, index) for index in range(self.formula.ROWS)]
        return rows

    def _shows_formula(self, row):
        return row.path == self.formula.path and self._operation(row.path) == mod_changes.FORMULA and self._can_use_formula(row.path)

    def reveal_formula(self):
        """Scroll to the open formula and the row of its value."""
        rows, pane = self._page_rows(), self.pane("values")
        last = max((index for index, row in enumerate(rows) if isinstance(row, FormulaPart)), default=None)
        if last is not None:
            for index in (last, last - self.formula.ROWS):
                pane.ensure_row_visible(index, self.ROW_HEIGHT, self.values_rect.height)

    def _item_rows(self):
        """What makes the open new unit or building."""
        item, fields = self.addition.item, self.data[self.category][self.item]
        x, right = self.values_rect.x + self.FIELD_X, self.values_rect.right - self.SCROLLBAR_W - 10
        delete = lambda y: [self.button(right - self.RESET_W, y, self.RESET_W, "red", "Delete",
                                        lambda: mod_maker_items.start_delete_item(self, self.item), preset="tiny_square")]
        rows = [ItemRow("Based On", str(fields["based_on"]), delete)]
        if item is None:
            return rows
        own_research = bool(item.tech)

        def levels(y):
            return [TextField(x, y, self.FIELD_W, self.FIELD_H, str(len(item.entries)), numeric=True, max_length=3, on_change=self.type_levels)]

        def research(y):
            return [self._flag_button(x, y, own_research, lambda: self.set_own_research(not own_research))]

        def image(y):
            reset = self.button(right - self.RESET_W, y, self.RESET_W, "red", "Reset", lambda: self.set_image(None), preset="tiny_square")
            reset.disabled = mod_maker_items.image_name(self.category, self.item) not in self.files
            return [self.button(x, y, self.FIELD_W, "light_blue", "Choose", self.choose_image, preset="tiny_square"), reset]

        icon = self.content.symbol(next(iter(item.entries)), 1)
        if icon:
            width, height = icon.get_size()
            scale = min(self.FIELD_W / width, self.FIELD_H / height)
            # Pixel art keeps its shape at a whole scale.
            scale = int(scale) if scale >= 1 else scale
            icon = pygame.transform.scale(icon, (max(1, int(width * scale)), max(1, int(height * scale))))
        return [*rows, ItemRow("Levels", "", levels), ItemRow("Own Research", "", research), ItemRow("Image", "", image, icon)]

    def _flag_button(self, x, y, is_on, callback):
        button = self.button(x, y, self.FIELD_W, "grey", "On" if is_on else "Off", callback, preset="tiny_square")
        button.set_colors(*(ACCENT_COLORS if is_on else PLAIN_COLORS))
        return button

    def type_levels(self, text):
        """Change the number of levels. A number that does not fit changes nothing, and the status bar shows why."""
        fields = self.data[self.category][self.item]
        limit = mod_items.max_levels(self.category, fields["based_on"], fields.get("own_research", True))
        self._levels_problem = None if text.isdigit() and 1 <= int(text) <= limit else f"Levels: use 1 to {limit}."
        if self._levels_problem is None:
            self.set_change((self.category, self.item, "levels"), int(text))
            self._keep_typing(self.refresh_ui)

    def set_own_research(self, own_research):
        """Give the open new item its own research, or unlock its levels with the research of the original."""
        fields = self.data[self.category][self.item]
        limit = mod_items.max_levels(self.category, fields["based_on"], own_research)
        if fields.get("levels", 1) > limit:
            self._store_change((self.category, self.item, "levels"), limit)
        self.set_change((self.category, self.item, "own_research"), own_research)
        self.refresh_ui()

    def choose_image(self):
        original = self.addition.item.originals[0]

        def picked(path):
            if path:
                mod_maker_pages.load_image("Choose Image", path, lambda: symbol_loader.get_native_size(original, style="classic"), self.set_image)

        pickers.open_file_browser(self, "Select File", downloads_dir(), extensions=list(mod_maker_pages.ArtPage.EXTENSIONS), on_result=picked)

    def set_image(self, image):
        """Give the open new item its own image, or for None the image of the original."""
        name = mod_maker_items.image_name(self.category, self.item)
        self.files.pop(name, None)
        if image is not None:
            self.files[name] = image
        self.refresh_ui()

    def toggle_flag(self, row):
        """Turn an On/Off value to the other state. The change goes away when the game has this state."""
        wanted = not self.new_values(row)[0]
        self.set_change(row.path, None)
        if any(value is not wanted for value in self.new_values(row)):
            self.set_change(row.path, {"set": wanted})
        self.refresh_ui()

    def _add_value_row(self, row, rect, y):
        change = self.change_at(row.path)
        # A mod made by hand can combine operations, or use a formula for one level. The player can only reset such a change here.
        simple = change is None or not isinstance(change, dict) or len(change) == 1
        if mod_changes.is_formula(change) and not self._can_use_formula(row.path):
            simple = False
        operation = self._operation(row.path)
        button_y = y + (self.ROW_HEIGHT - self.FIELD_H) // 2
        if row.is_flag:
            self._add_flag_row(row, rect, button_y)
            return
        operation_button = self.button(rect.x + self.OPERATION_X, button_y, self.OPERATION_W, "light_blue",
                                       OPERATION_LABELS[operation] if simple else "...",
                                       lambda: self.next_operation(row.path), preset="tiny_square")
        operation_button.disabled = not simple
        if simple and operation == mod_changes.FORMULA:
            operation_button.set_colors(*ACCENT_COLORS)
        if simple and operation == mod_changes.FORMULA:
            field = self._formula_button(row, rect.x + self.FIELD_X, button_y)
        else:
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

    def _formula_button(self, row, x, y):
        """The button in the place of the number: the examples of the open formula, or a closed formula that opens again."""
        if self._shows_formula(row):
            label, callback = "Examples", self.formula.pick_example
        else:
            label = text_utils.fit_text(self.formula.text(row.path) or "Edit", fonts.get("button_small"), self.FIELD_W - 12)
            callback = lambda: self.formula.open(row.path)
        button = self.button(x, y, self.FIELD_W, "grey", label, callback, preset="tiny_square")
        button.set_colors(*PLAIN_COLORS)
        return button

    def _add_flag_row(self, row, rect, y):
        is_on = self.new_values(row)[0]
        reset = self.button(rect.right - self.SCROLLBAR_W - self.RESET_W - 10, y, self.RESET_W, "red", "Reset",
                            lambda: self.reset_value(row.path), preset="tiny_square")
        reset.disabled = self.change_at(row.path) is None
        for element in (self._flag_button(rect.x + self.FIELD_X, y, is_on, lambda: self.toggle_flag(row)), reset):
            element.rect.height = self.FIELD_H
            self.add_pane_row("values", element)

    def button(self, x, y, width, color, *args, **options):
        button = super().button(x, y, width, color, *args, **options)
        if color in BUTTON_COLORS:
            button.set_colors(*BUTTON_COLORS[color])
        return button

    def has_secondary_action_at(self, position):
        # On a phone, holding a finger on a file starts to drag it.
        return self.page is not None and self.page.can_drag_at(position)

    @property
    def listening_for(self):
        # A drag uses every key, so that Escape stops only the drag.
        return (self.page is not None and self.page.dragged_item is not None
                or self.shows_research and self.research_view.is_dragging or super().listening_for)

    def handle_events(self, events):
        for event in events:
            used = self.name_edit.handle_event(event)
            if not used and not self.name_edit.is_active:
                view = self.page or self.shows_research and self.research_view
                used = view and view.handle_event(event)
            if not used and self.mod is not None and is_shortcut(event, pygame.K_s):
                self._press_save()
            elif not used:
                super().handle_events([event])

    def _press_save(self):
        """Save with the keyboard. The player continues to type in the same field."""
        if self._save_button.disabled:
            return
        sound_effects.play_ui_sound(self._save_button.sound_kind)
        self._keep_typing(self.save)

    def _keep_typing(self, action):
        """Do something that builds the fields again. The player continues to type in the same field."""
        index = next((index for index, element in enumerate(self.elements) if isinstance(element, TextField) and element.active), None)
        typing = None if index is None else self.elements[index]
        action()
        if typing and index < len(self.elements) and isinstance(self.elements[index], TextField):
            self.elements[index].take_focus(typing)

    def cancel_pointer_input(self, *, keep_drag=False):
        super().cancel_pointer_input()
        if not keep_drag:
            (self.page or self.research_view).cancel_drag()

    def additional_events(self, event):
        self.route_pane_scroll(event)

    def handle_back_key(self):
        if self.name_edit.is_active:
            self.name_edit.cancel()
            return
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
            marked = self.page.marked_rows() if self.page else ()
            for key, row in self.item_rows.items():
                row.is_marked = key in marked
                # A dragged row shows only at the mouse, and its place stays free.
                row.visible = not self.page or key != self.page.dragged_item
        # ModalScreen draws the parent screen and a popup panel.
        Screen.draw(self, surface)
        if self.page:
            self.page.draw_over(surface)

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
        problem = self.problem()
        if problem:
            text = text_utils.fit_text(problem, font, right - 3 * self.PAD)
            self._draw_status_part(surface, pygame.Rect(0, bar.y, font.size(text)[0] + 2 * self.PAD, bar.height), "red", text)

    def problem(self):
        """The mistake in the open item, for the status bar, or None."""
        if self.page:
            return self.page.problem()
        if self.item is None or not CATEGORIES[self.category].cache_key:
            return None
        if self.shows_research:
            return self.research_view.problem()
        return self._levels_problem or self.addition and self.addition.problem or self._formula_problem()

    def _formula_problem(self):
        """The first mistake in a formula of the open unit or building, or None."""
        for field, change in self.data.get(self.category, {}).get(self.item, {}).items():
            if mod_changes.is_formula(change):
                problem = next(iter(self._new_level_values(field)[1].values()), None)
                if problem:
                    return f"{mod_changes.field_label(field)}: {problem}."
        return None

    def draw_separator(self, surface, x, y):
        """Draw a "|" between two buttons with the top edge y."""
        text = fonts.get("normal").render("|", True, c.UI_TEXT_MUTED)
        surface.blit(text, text.get_rect(center=(x, y + c.SIZES["small"][1] // 2)))

    def _draw_status_part(self, surface, rect, color, text):
        draw_pixel_background(surface, rect, {**EDITOR_PANEL_STYLES["mod_maker_status"], "color": c.UI_COLORS[color][0]})
        label = fonts.get("small").render(text, True, c.COLOR_WHITE)
        surface.blit(label, label.get_rect(center=rect.center))

    def additional_draw(self, surface):
        if self.mod is None:
            return
        self._draw_status(surface)
        self.draw_separator(surface, self._header_separator_x, self.HEADER_GAP)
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
        buttons_w = self.page.header_buttons_w if self.page else sum(width + self.HEADER_GAP for _label, width, _on in self._view_buttons())
        item_label = text_utils.fit_text(item_label, font, rect.width - buttons_w)
        surface.blit(font.render(item_label, True, c.UI_TEXT_BRIGHT), (rect.x, area.y + 4))
        if self.page:
            self.page.draw(surface, rect)
        elif self.shows_research:
            self.research_view.draw(surface)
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
        if self._formula_area:
            self.formula.draw(surface, *self._formula_area)
        font = fonts.get("normal")
        x = self.values_rect.x
        result_w = self.values_rect.width - self.SCROLLBAR_W - self.RESET_W - 20 - self.RESULT_X
        for row, y in self._rows:
            text_y = y + (self.ROW_HEIGHT - font.get_height()) // 2
            if isinstance(row, str):
                self.label(surface, row.upper(), (x, y + self.ROW_HEIGHT - 20), c.UI_TEXT_LIGHT)
                continue
            if isinstance(row, ItemRow):
                surface.blit(font.render(row.label, True, c.UI_TEXT_BRIGHT), (x, text_y))
                surface.blit(font.render(row.text, True, c.UI_TEXT_LIGHT), (x + self.GAME_X, text_y))
                if row.icon:
                    surface.blit(row.icon, row.icon.get_rect(midleft=(x + self.GAME_X, y + self.ROW_HEIGHT // 2)))
                continue
            surface.blit(font.render(row.label, True, c.UI_TEXT_BRIGHT), (x, text_y))
            # The text is wider than the numbers.
            game = fonts.get("small" if row.game_text else "normal").render(row.game_text or _range_text(row.values), True, c.UI_TEXT_LIGHT)
            surface.blit(game, (x + self.GAME_X, y + (self.ROW_HEIGHT - game.get_height()) // 2))
            if not self.has_change(row):
                continue
            try:
                result = _range_text(self.new_values(row))
                color = c.COLOR_SUCCESS_GREEN
            except ValueError as error:
                # The status bar shows what is wrong with a formula.
                result, color = "Mistake" if isinstance(error, formulas.FormulaError) else str(error), c.UI_COLORS["red"][1]
            surface.blit(font.render(text_utils.fit_text(result, font, result_w), True, color), (x + self.RESULT_X, text_y))


def _parse_number(text):
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def _number_text(value):
    return f"{value:.6g}" if isinstance(value, float) else str(value)


def _range_text(values):
    if isinstance(values[0], bool):
        return " / ".join(text for value, text in ((True, "On"), (False, "Off")) if value in values)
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

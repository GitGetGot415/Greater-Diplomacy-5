"""The Mod Maker's pages for text, images, sounds, and code. screens/editors/mod_maker.py shows them.

A page lists its items on the left and shows the open item on the right. It changes only the draft of the Mod Maker,
which saves the mod.
"""

import os

import pygame

import data.constants as c
import mod_loader
from data import mod_changes, mod_code, queries
from data.io import mod_assets
from data.platform import downloads_dir, sync_persisted_dir
from screens.editors.function_browser import FunctionBrowser
from screens.editors.mod_maker_list import FileRow, ListDrag
from ui import dialogs, mobile_keyboard, sound_effects
from ui.dialogs import pickers
from ui.dialogs.file_browser_screen import FileBrowserScreen, file_icon_name, icon_image
from ui.navigation import screen_runner
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.code_field import CodeField, file_language
from ui.widgets.ui_elements import TextField, make_info_button


def is_shortcut(event, key):
    """Whether an event is Ctrl, or Cmd on a Mac, with a key."""
    # AltGr reports Ctrl and Alt, and some keyboards type a letter with it.
    return (event.type == pygame.KEYDOWN and event.key == key and bool(event.mod & (pygame.KMOD_CTRL | pygame.KMOD_GUI))
            and not event.mod & (pygame.KMOD_ALT | pygame.KMOD_SHIFT))


class Page:
    """One tab of the Mod Maker."""
    LINE_H = 24
    #: Whether the page fills the "values" pane. Another page places its elements itself.
    HAS_ROWS = True
    #: The width of the buttons on the right of the item's name.
    header_buttons_w = 0
    #: Whether a field of the page uses every key, Escape included.
    is_typing = False

    def __init__(self, maker):
        self.maker = maker

    def items(self):
        """(label, key) for the left list."""
        raise NotImplementedError

    def is_changed(self, key):
        """Whether the mod changes an item of the game."""
        raise NotImplementedError

    def is_unsaved(self, key):
        raise NotImplementedError

    def top_buttons(self):
        """The rows of buttons between the search and the list. Each button is (label, color, callback)."""
        return ()

    def bottom_buttons(self):
        """The rows of buttons below the list, as in top_buttons."""
        return ()

    def make_row(self, rect, label, key, *, depth, is_open):
        """The row of an item in the list, or None for the usual one."""

    def can_drag_at(self, position):
        """Whether the player can drag the row of the list at a place."""
        return False

    def tree_rows(self):
        """(label, key, the number of folders around it, whether a folder is open) of each row, or None for a plain list.

        The last value is None for an item that is not a folder.
        """

    def icon(self, key):
        """A small image in front of the name of an item, or None."""

    def marked_rows(self):
        """The keys of the rows that are lit, although they are not the open item."""
        return ()

    def default_item(self):
        """The item that opens first, or None for the first one of the list."""

    def click_row(self, key):
        """Click a row that is not an item. Returns whether the page used the click."""
        return False

    #: The key of the row that the player drags, or None.
    dragged_item = None

    def reveal(self, key):
        """Make sure that the list has a row for an item that opens."""

    def handle_event(self, event):
        """Use an event before the elements of the screen get it. Returns whether they must not get it."""
        return False

    def cancel_drag(self):
        """Stop a drag without a change."""

    def draw_over(self, surface):
        """Draw above every element of the screen."""

    def stop_finding(self):
        """Close the search in the open item, or the field for a new name. Returns whether one was open."""
        return False

    def problem(self):
        """The mistake in the open item, for the status bar, or None."""

    def place(self):
        """Where the player types in the open item, for the status bar, or None."""

    def build(self, rect):
        """Add the elements of the open item. `rect` is the area below the item's name."""

    def draw(self, surface, rect):
        """Draw what is not an element, in the same area."""

    def draw_rows(self, surface):
        """Draw behind the rows of the "values" pane."""

    def update(self):
        """Do work that waits until the player stops typing."""

    @property
    def item(self):
        return self.maker.item


# ============================================================================ #
#                                   TEXT                                       #
# ============================================================================ #

class TextPage(Page):
    """What AI countries say when no model writes the message."""
    REMOVE_W = 40

    def __init__(self, maker):
        super().__init__(maker)
        self.library = queries.read_shipped_json("ai_responses")
        self._rows = []

    def items(self):
        return [(" ".join(word if word in ("AI", "GD4") else word.title() for word in key.split("_")), key)
                for key in self.library if not key.startswith("_")]

    def _changes(self):
        return self.maker.data.get("text", {})

    def is_changed(self, key):
        return key in self._changes()

    def is_unsaved(self, key):
        return self.maker.is_unsaved_change("text", key)

    def problem(self):
        original = self.library[self.item]
        problem = mod_changes.text_problem(original, self._changes().get(self.item, original))
        return problem and problem[:1].upper() + problem[1:]

    def groups(self):
        """The conditions and lines of the open entry, in the mod's version. A hand-made entry can have a wrong shape."""
        try:
            groups = mod_changes.text_groups(self._changes().get(self.item, self.library[self.item]))
        except ValueError:
            groups = mod_changes.text_groups(self.library[self.item])
        return [(when, list(lines)) for when, lines in groups]

    def store(self, groups):
        same = groups == mod_changes.text_groups(self.library[self.item])
        self.maker.set_change(("text", self.item), None if same else mod_changes.text_entry(groups))

    def set_line(self, group, line, text):
        groups = self.groups()
        groups[group][1][line] = text
        self.store(groups)

    def add_line(self, group):
        groups = self.groups()
        groups[group][1].append("")
        self.store(groups)
        self.maker.refresh_ui()

    def remove_line(self, group, line):
        groups = self.groups()
        del groups[group][1][line]
        self.store(groups)
        self.maker.refresh_ui()

    def reset(self):
        self.maker.set_change(("text", self.item), None)
        self.maker.refresh_ui()

    def build(self, rect):
        maker = self.maker
        if self.is_changed(self.item):
            maker.elements.append(maker.button(maker.content_rect.right - 100, maker.content_rect.y, 100, "red", "Reset",
                                               self.reset, preset="small"))
        rows = [(group, line) for group, (_when, lines) in enumerate(self.groups()) for line in (None, *range(len(lines)))]
        groups = self.groups()
        self._rows = []
        for index, y in maker.pane_rows("values", len(rows), rect.y, rect.height):
            group, line = rows[index]
            when, lines = groups[group]
            top = y + (maker.ROW_HEIGHT - maker.FIELD_H) // 2
            right = rect.right - maker.SCROLLBAR_W - 10
            if line is None:
                self._rows.append((_condition_text(when), top))
                elements = [maker.button(right - 110, top, 110, "blue", "Add Line", lambda g=group: self.add_line(g),
                                         preset="tiny_square")]
            else:
                elements = [TextField(rect.x, top, right - self.REMOVE_W - 8 - rect.x, maker.FIELD_H, lines[line],
                                      on_change=lambda text, g=group, n=line: self.set_line(g, n, text)),
                            maker.button(right - self.REMOVE_W, top, self.REMOVE_W, "red", "X",
                                         lambda g=group, n=line: self.remove_line(g, n), preset="tiny_square")]
                # The game needs at least one line for each group.
                elements[1].disabled = len(lines) == 1
            for element in elements:
                element.rect.height = maker.FIELD_H
                maker.add_pane_row("values", element)

    def draw(self, surface, rect):
        placeholders = mod_changes.text_placeholders(self.library[self.item])
        if placeholders:
            names = ", ".join("{" + name + "}" for name in sorted(placeholders))
            self.maker.label(surface, f"Placeholders: {names}", (rect.x, rect.y - self.LINE_H))

    def draw_rows(self, surface):
        for text, y in self._rows:
            self.maker.label(surface, text, (self.maker.values_rect.x, y + 4), c.UI_TEXT_BRIGHT, preset="normal")


def _condition_text(when):
    parts = []
    for name, wanted in when.items():
        label = name.replace("_", " ").title()
        if isinstance(wanted, bool):
            parts.append(label if wanted else f"Not {label}")
        else:
            options = wanted if isinstance(wanted, list) else [wanted]
            parts.append(f"{label}: {' or '.join(str(option).title() for option in options)}")
    return ", ".join(parts) or "Any Situation"


# ============================================================================ #
#                             IMAGES AND SOUNDS                                #
# ============================================================================ #

class _AssetPage(Page):
    """Replace one of the game's own files. Subclasses say which files and how to show them."""
    BUTTON_W = 180
    EXTENSIONS = ()

    def __init__(self, maker):
        super().__init__(maker)
        self.assets = self.game_files()
        # The sounds are all in one folder, so their labels need no folder name.
        names = sorted(self.assets, key=str.casefold)
        folders = {os.path.dirname(name) for name in names}
        self._items = [(os.path.splitext(os.path.basename(name) if len(folders) == 1 else name)[0], name) for name in names]

    def game_files(self):
        """{asset name: the game's own file}"""
        raise NotImplementedError

    def items(self):
        return self._items

    def _replacement_names(self, key):
        """Every name that the mod's file for an asset can have. A sound can have another extension."""
        stem, extension = os.path.splitext(key)
        return [stem + other for other in dict.fromkeys((extension, *self.EXTENSIONS))]

    def replacement_name(self, key):
        """The name of the mod's file for an asset, or None."""
        return next((name for name in self._replacement_names(key) if name in self.maker.files), None)

    def is_changed(self, key):
        return self.replacement_name(key) is not None

    def is_unsaved(self, key):
        return any(self.maker.is_unsaved_file(name) for name in self._replacement_names(key))

    def store(self, name, source):
        self._forget()
        self.maker.files[name] = source
        self.maker.refresh_ui()

    def _forget(self):
        while (name := self.replacement_name(self.item)) is not None:
            del self.maker.files[name]

    def reset(self):
        self._forget()
        self.maker.refresh_ui()

    def choose(self):
        def picked(path):
            if path:
                self.use_file(path)

        pickers.open_file_browser(self.maker, "Select File", downloads_dir(), extensions=list(self.EXTENSIONS), on_result=picked)

    def use_file(self, path):
        raise NotImplementedError

    def build(self, rect):
        maker = self.maker
        y = rect.bottom - 34
        maker.elements.append(maker.button(rect.x, y, self.BUTTON_W, "blue", "Replace", self.choose, preset="small"))
        if self.is_changed(self.item):
            maker.elements.append(maker.button(rect.x + self.BUTTON_W + 20, y, self.BUTTON_W, "red", "Reset", self.reset,
                                               preset="small"))


class ArtPage(_AssetPage):
    EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp")
    BOX_GAP = 40

    def __init__(self, maker):
        super().__init__(maker)
        self._previews = {}

    def game_files(self):
        return mod_assets.replaceable_images()

    def use_file(self, path):
        load_image("Replace Image", path, lambda: pygame.image.load(self.assets[self.item]).get_size(),
                   lambda image: self.store(self.item, image))

    def _preview(self, source, limit):
        """(image that fits the limit, its real size) or None for a file that cannot load."""
        if source not in self._previews:
            try:
                image = source if isinstance(source, pygame.Surface) else pygame.image.load(source).convert_alpha()
            except (pygame.error, OSError):
                self._previews[source] = None
            else:
                width, height = image.get_size()
                scale = min(limit[0] / width, limit[1] / height)
                # Pixel art keeps its shape at a whole scale.
                scale = max(1, int(scale)) if scale >= 1 else scale
                size = max(1, int(width * scale)), max(1, int(height * scale))
                self._previews[source] = pygame.transform.scale(image, size), (width, height)
        return self._previews[source]

    def draw(self, surface, rect):
        width = (rect.width - self.BOX_GAP) // 2
        limit = width, rect.height - 34 - 2 * self.LINE_H
        sources = [("Game", self.assets[self.item])]
        name = self.replacement_name(self.item)
        if name:
            sources.append(("New", self.maker.files[name]))
        for index, (label, source) in enumerate(sources):
            x = rect.x + index * (width + self.BOX_GAP)
            preview = self._preview(source, limit)
            size = _size_text(preview[1]) if preview else "This file cannot load."
            self.maker.label(surface, f"{label}: {size}", (x, rect.y), c.UI_TEXT_BRIGHT, preset="normal")
            if preview:
                surface.blit(preview[0], (x, rect.y + self.LINE_H + 6))


def load_image(title, path, game_size, on_image):
    """Load an image, and ask about its size if the game's image has another. `game_size` returns that size or None."""
    try:
        image = pygame.image.load(path).convert_alpha()
        size = game_size() or image.get_size()
    except (pygame.error, OSError) as error:
        dialogs.show_error(title, f"Could not load the image: {error}")
        return
    if image.get_size() == size:
        on_image(image)
        return

    def answered(resize):
        if resize is not None:
            on_image(pygame.transform.scale(image, size) if resize else image)

    dialogs.ask_yes_no("Image Size", f"The game's image is {_size_text(size)}. This image is {_size_text(image.get_size())}.",
                       answered, yes_label="Resize", no_label="Keep Size", back_label="Cancel")


def _size_text(size):
    return f"{size[0]} x {size[1]}"


class SoundsPage(_AssetPage):
    EXTENSIONS = mod_assets.SOUND_EXTENSIONS

    def game_files(self):
        return {mod_assets.asset_name(path): path for path in
                (c.SOUND_CLICK_PATH, c.SOUND_SLIDER_PATH, *sound_effects.MUSIC_UI_SOUND_PATHS.values())}

    def use_file(self, path):
        try:
            sound_effects.open_sound_file(path)
        except ValueError as error:
            dialogs.show_error("Replace Sound", f"Could not load the sound: {error}")
            return
        self.store(os.path.splitext(self.item)[0] + os.path.splitext(path)[1].lower(), path)

    def play(self, path):
        try:
            sound_effects.open_sound_file(path)()
        except ValueError as error:
            dialogs.show_error("Play Sound", f"Could not play the sound: {error}")

    def build(self, rect):
        super().build(rect)
        maker = self.maker
        sources = [("Play Game Sound", self.assets[self.item])]
        name = self.replacement_name(self.item)
        if name:
            sources.append(("Play New Sound", maker.files[name]))
        for index, (label, path) in enumerate(sources):
            maker.elements.append(maker.button(rect.x + index * (self.BUTTON_W + 20), rect.y, self.BUTTON_W, "green", label,
                                               lambda path=path: self.play(path), preset="small", sound_kind=None))


# ============================================================================ #
#                                   CODE                                       #
# ============================================================================ #

CODE_HELP_TEXT = """The code of a mod changes the game's code while the game runs. The game's own files stay the same.

FIND FUNCTION
A function is a part of the code that does one task, such as the calculation of income. Pick a function, and how to change it:
- Before: your code runs before the function.
- After: your code runs after the function and can change its result.
- Wrap: your code runs in place of the function and can still use it.
- Replace: you get a copy of the function to edit. The game uses your copy.
The green entries are events, such as the end of a turn. Add makes a function that runs at that time.

FIND CONSTANT
A constant is a value in the code, such as the combat width.
- Change: adds a line that gives the constant a new value.
- Insert: puts the name of the constant at the text cursor, so your code can use its value.

PRIORITY
Code has priority over the other categories. If Rules sets the combat width to 20 and your code sets it to 30, the game uses 30. If your code changes a function, it also decides the result of that function, even if the function uses values from Rules, Units, or Buildings.

To run new code, save the mod, turn it on in the Mods screen, and restart the game."""

SCRIPT_HELP_TEXT = """JavaScript changes the rules of the game and the results of some functions. It cannot change anything else, and it cannot use your files or the network.

FIND FUNCTION
A function is a part of the game that does one task, such as the calculation of a price. After adds code that gets the result of the function and can change it. The other values say what the result is for. The result must depend only on these values, because the game keeps it.

FIND CONSTANT
A constant is a rule of the game, such as the combat width.
- Change: adds a line that gives the constant a new value.
- Insert: puts the name of the constant at the text cursor, so your code can use its value.

LIMITS
The game changes a value that is too low or too high to the nearest value that works. If the code makes a mistake or runs for too long, the game turns the mod off. Dates and random numbers do not work, because every player in a multiplayer game needs the same results.

PRIORITY
The code runs after the Rules category of the same mod.

To run new code, save the mod, turn it on in the Mods screen, and restart the game."""


FILES_HELP_TEXT = """You can make files and folders with any name and type, such as main.py, main.js, or notes.txt. A name without an extension becomes a code file of the type of this mod. Click the cross at the left of a file to delete it. Click the name of the open file to rename it. Drag a file to move it. Folders work in the same way.

TYPE
The type decides which file the game starts. The game does not run the code files of the other type, so a mod can keep both. A mod without code files needs no start file, and its other changes still work.

PYTHON
- Needs main.py. The game starts only this file.
- Other .py files run if main.py imports them. A new file gets its import in main.py. The game checks every .py file, so a mistake in one of them stops the mod.
- Can change almost every function and constant of the game, use events such as the end of a turn, and add new things.
- Works on the desktop and on the web.
- Can harm the computer of a player who imports the mod. The Restricted setting blocks its direct use of files, programs, and the network, but it is not complete protection.

JAVASCRIPT
- Needs main.js. The game runs only this file, so other .js files do nothing.
- Can change the rules of the game and the results of {functions} functions. Find Function and Find Constant show them.
- Cannot use events, screens, images, files, programs, or the network. This makes it safer for the players who import your mod.
- Has no dates and no random numbers, and the game stops code that runs for too long.
- Works only on the desktop.

OTHER FILES
The game does not use files such as notes.txt or README.md. They stay in the mod when you export it."""


class CodePage(Page):
    """The files in the mod's code folder, and the language that the game runs. The player can also edit the files in another program."""
    HAS_ROWS = False
    BUTTON_W = 130
    BUTTON_GAP = 8
    #: {language of the mod: the color of the Type button}
    LANGUAGE_COLORS = {"python": "blue", "javascript": "blue"}
    HELP_W, HELP_H = c.SIZES["scenario_setting_info"]
    #: The button that opens the search in the open file. The search takes its place.
    FIND_OPEN_W = 70
    #: The search: its field, the number of matches, and three square buttons.
    FIND_W, FIND_COUNT_W, FIND_BUTTON_W, FIND_GAP = 170, 84, 30, 4
    FIND_ROW_W = FIND_W + FIND_COUNT_W + 3 * (FIND_BUTTON_W + FIND_GAP)
    MAX_NAME_LENGTH = 40
    #: The time without a key before the page looks for a mistake, because a line is often wrong while the player types it.
    CHECK_DELAY_MS = 600

    def __init__(self, maker):
        super().__init__(maker)
        #: {path: the field that edits it}. A field keeps its caret and undo steps while another file is open.
        self._fields = {}
        #: (line, message) of the first mistake in the open file, and the (file, text) that it belongs to.
        self._problem, self._checked = None, None
        self._typed_at = 0
        #: The folders that hide their content, and the folder that the player clicked last.
        self._closed, self._folder = set(), None
        self._drag = ListDrag(self)
        #: The path of the file or folder that gets a new name, and the field in the list where the player types it.
        self._renamed, self._name_field = None, None
        #: (path, time) of the last click on a name, to find a double click.
        self._last_name_click = None, 0
        #: The field with the text that the player searches for, or None while the search is closed.
        self._find = None
        self._find_buttons = []

    def items(self):
        code = self.maker.code
        return [(entry.name, code.path(entry.name)) for entry in code.tree() if not entry.is_folder]

    def tree_rows(self):
        code = self.maker.code
        return [(entry.name.rsplit("/", 1)[-1], code.path(entry.name), entry.name.count("/"),
                 entry.name not in self._closed if entry.is_folder else None)
                for entry in code.tree() if not any(entry.name.startswith(f"{folder}/") for folder in self._closed)]

    def icon(self, path):
        code = self.maker.code
        return None if code.name(path) in code.folders else icon_image(file_icon_name(path))

    def marked_rows(self):
        code = self.maker.code
        return [code.path(self._folder)] if self._folder in code.folders else []

    def default_item(self):
        code = self.maker.code
        return code.main if code.main in code.paths else None

    def click_row(self, path):
        """Open or close a folder. New files then go into this folder."""
        name = self.maker.code.name(path)
        if name not in self.maker.code.folders:
            self._folder = None
            return False
        self._closed ^= {name}
        self._folder = name
        self.maker.refresh_ui()
        return True

    @property
    def folder(self):
        """Where a new file or folder goes: the folder that the player clicked, or the folder of the open file."""
        if self._folder in self.maker.code.folders:
            return self._folder
        return self.maker.code.name(self.item).rpartition("/")[0] if self.item else ""

    @property
    def dragged_item(self):
        return self._drag.key if self._drag.is_active else None

    def reveal(self, path):
        name = self.maker.code.name(path)
        self._closed = {folder for folder in self._closed if not name.startswith(f"{folder}/")}

    def handle_event(self, event):
        if self.is_renaming:
            return self._handle_rename_event(event)
        return self._drag.handle_event(event) or event.type == pygame.KEYDOWN and self.field is not None and self._use_find_key(event)

    def cancel_drag(self):
        self._drag.cancel()

    def draw_over(self, surface):
        self._drag.draw(surface)

    def drop(self, path, target):
        """Move the dragged file or folder."""
        code = self.maker.code
        name = code.name(path)
        if not target.placed and target.folder == name.rpartition("/")[0]:
            return
        error = code.move_error(name, target.folder)
        if error:
            dialogs.show_error("Move File", error)
            return
        self._moved(name, target.folder, code.move(name, target.folder, target.before, placed=target.placed))

    def _moved(self, name, folder, paths):
        """Follow a file or a folder that moved. `paths` has {old path: new path} of the files."""
        for old, new in paths.items():
            if old in self._fields:
                # The field keeps its caret and undo steps.
                field = self._fields.pop(old)
                field.on_change = lambda text, path=new: self._typed(path, text)
                self._fields[new] = field
        self.maker.move_tabs("code", paths)
        self._closed &= self.maker.code.folders
        self._closed.discard(folder)
        self._files_changed(paths.get(self.item, self.item))

    def is_changed(self, key):
        # Every code file belongs to the mod, so none of them changes a file of the game.
        return False

    def is_unsaved(self, key):
        code = self.maker.code
        name = code.name(key)
        return code.is_folder_changed(name) if name in code.folders else code.is_changed(key)

    def top_buttons(self):
        return (((f"Type: {mod_loader.LANGUAGES[self.maker.code.language]}", self.LANGUAGE_COLORS[self.maker.code.language], self.next_language),),
                (("?", None, self.show_files_help), ("New File", "light_blue", self.start_new_file), ("New Folder", "light_blue", self.start_new_folder)))

    def bottom_buttons(self):
        return ((("Delete Code", "red", self.start_delete),),) if self.maker.code.files or self.maker.code.folders else ()

    def next_language(self):
        """Change which file the game starts."""
        self.maker.code.next_language()
        self._checked = None
        self.maker.refresh_ui()

    def show_files_help(self):
        dialogs.show_info("Files", FILES_HELP_TEXT.format(functions=len(mod_code.script_functions())), align="left")

    def make_row(self, rect, label, path, *, depth, is_open):
        row = FileRow(rect, label, path == self.item, lambda: self.maker.select_row(path), lambda: self.start_delete_item(self.maker.code.name(path)),
                      lambda: self.click_name(path), depth=depth, is_open=is_open, icon=self.icon(path))
        row.is_renaming = path == self._renamed
        return row

    def can_drag_at(self, position):
        return self._drag.can_start_at(position)

    def problem(self):
        if self.field and self._problem and self._checked == (self.item, self.field.text):
            line, message = self._problem
            return f"Line {line}: {message}"
        return self.maker.code.start_problem

    # -- the search in the open file ------------------------------------ #

    @property
    def header_buttons_w(self):
        return self.HELP_W + 2 * self.BUTTON_W + self.maker.SEPARATOR_W + 5 * self.BUTTON_GAP + (self.FIND_ROW_W if self._find else self.FIND_OPEN_W)

    def _use_find_key(self, event):
        """Use a key for the search. Returns whether the elements of the screen must not get it."""
        if is_shortcut(event, pygame.K_f):
            self.start_finding()
        elif self._find and event.key == pygame.K_ESCAPE:
            self.stop_finding()
            self.field.active = True
        elif self._find and self._find.active and event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.field.go_to_match(-1 if event.mod & pygame.KMOD_SHIFT else 1)
        else:
            return False
        return True

    def start_finding(self):
        """Open the search, or go back to it. It starts with the text that the player selected in one line."""
        selected = self.field.selected_text
        if self._find is None:
            self._find = TextField(0, 0, self.FIND_W, self.FIND_BUTTON_W, on_change=self._find_text)
        if selected and "\n" not in selected:
            self._find.set_text(selected)
        self.field.active = self.maker.search.active = False
        self._find.active = True
        self.maker.refresh_ui()

    def stop_finding(self):
        if self.is_renaming:
            self.cancel_rename()
            return True
        if self._find is None or self.field is None:
            return False
        self._find = None
        self.maker.refresh_ui()
        return True

    def _find_text(self, text):
        self.field.set_query(text)
        self.field.go_to_match(0)

    def _build_find(self):
        """Add the search, or the button that opens it, to the left of Find Constant, so that it hides no code."""
        maker, find = self.maker, self._find
        self.field.set_query(find.text if find else "")
        self._find_buttons = []
        area = maker.content_rect
        x = area.right - self.header_buttons_w + self.BUTTON_GAP
        if not find:
            maker.elements.append(maker.button(x, area.y, self.FIND_OPEN_W, "blue", "Find", self.start_finding, preset="small"))
            return
        y = area.y + (c.SIZES["small"][1] - self.FIND_BUTTON_W) // 2
        find.rect.topleft = x, y
        maker.elements.append(find)
        x += self.FIND_W + self.FIND_COUNT_W
        for label, callback in (("<", lambda: self.field.go_to_match(-1)), (">", lambda: self.field.go_to_match(1)), ("X", self.stop_finding)):
            button = maker.button(x + self.FIND_GAP, y, self.FIND_BUTTON_W, "light_blue", label, callback, preset="tiny_square")
            maker.elements.append(button)
            self._find_buttons.append(button)
            x += self.FIND_BUTTON_W + self.FIND_GAP

    def find_count(self):
        """How many matches the file has, and which one is selected."""
        count = len(self.field.matches)
        if not self._find.text or not count:
            return "No results" if self._find.text else ""
        return f"{self.field.match_number or '?'} of {count}"

    def place(self):
        return "Ln {}, Col {}".format(*self.field.caret_position) if self.field else None

    @property
    def field(self):
        """The field of the open file, or None for a file that cannot be read."""
        return self._fields.get(self.item) if self.item in self.maker.code.texts else None

    @property
    def is_renaming(self):
        return self._renamed is not None

    @property
    def is_typing(self):
        return self.is_renaming or self.field is not None and self.field.active

    @staticmethod
    def _is_name_char(char):
        return char.isprintable() and not mod_loader.ILLEGAL_FILE_NAME_CHARS.search(char)

    def _ask_name(self, title, on_name, folder="", **options):
        """Ask for the name of a new file or folder."""
        dialogs.ask_string(title, f"Name, in {folder}:" if folder else "Name:", lambda name: on_name(name.strip()) if name and name.strip() else None,
                           allow_empty=False, is_valid_char=self._is_name_char, max_length=self.MAX_NAME_LENGTH, **options)

    def start_new_file(self):
        """Ask for the name of a new file, or for a template."""
        templates = [(name, self.maker.code.new_file_error(name, self.folder) is None) for name in mod_code.STARTER_FILES]
        self._ask_name("New File", self.new_file, folder=self.folder, choices_label="Templates:", choices=templates)

    def new_file(self, name):
        code, folder = self.maker.code, self.folder
        error = code.new_file_error(name, folder)
        if error:
            dialogs.show_error("New File", error)
            return
        path = code.new_file(name, folder)
        self._closed.discard(folder)
        self._files_changed(path)
        self.field.active = True

    def start_new_folder(self):
        """Ask for the name of a new folder."""
        self._ask_name("New Folder", self.new_folder, folder=self.folder)

    def new_folder(self, name):
        code, folder = self.maker.code, self.folder
        error = code.new_folder_error(name, folder)
        if error:
            dialogs.show_error("New Folder", error)
            return
        self._closed.discard(folder)
        self._folder = code.new_folder(name, folder)
        self.maker.refresh_ui()

    def click_name(self, path):
        """Click the name of a row. The first click opens the file or the folder, and the next one edits the name."""
        now = pygame.time.get_ticks()
        is_double = self._last_name_click[0] == path and now - self._last_name_click[1] <= FileBrowserScreen.DOUBLE_CLICK_MS
        self._last_name_click = path, now
        is_folder = self.maker.code.name(path) in self.maker.code.folders
        # A double click keeps the tab of a file, and it opens and closes a folder.
        if not is_double and (path in self.marked_rows() if is_folder else path == self.item):
            self.start_rename(path)
        else:
            self.maker.select_row(path)

    def start_rename(self, path):
        """Edit the name of a file or a folder in its row."""
        name = path.rsplit(os.sep, 1)[-1]
        field = TextField(0, 0, 0, 0, name, max_length=self.MAX_NAME_LENGTH, font_preset="button_small", pad_x=4)
        field._valid_char = self._is_name_char
        # The player usually keeps the extension.
        field._place_caret(0)
        field._place_caret(len(os.path.splitext(name)[0]), extend=True)
        for other in (self.field, self._find, self.maker.search):
            if other:
                other.active = False
        field.active = True
        self._renamed, self._name_field = path, field
        self.maker.refresh_ui()

    def cancel_rename(self):
        self._renamed = None
        self.maker.refresh_ui()

    def finish_rename(self):
        """Use the name that the player typed. Returns whether that worked. The player can correct a name with an error."""
        path, name = self._renamed, self.maker.code.name(self._renamed)
        new_name = self._name_field.text.strip()
        if not new_name or new_name == name.rsplit("/", 1)[-1]:
            self.cancel_rename()
            return True
        self._renamed = None
        if self.rename(name, new_name):
            return True
        self._renamed, self._name_field.active = path, True
        return False

    def _handle_rename_event(self, event):
        """Use an event while the player types a name. Returns whether the elements of the screen must not get it."""
        if event.type == mobile_keyboard.KEYBOARD_DISMISSED or event.type == pygame.KEYDOWN and event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.finish_rename()
            return True
        if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
            self.cancel_rename()
            return True
        if is_shortcut(event, pygame.K_s):
            return not self.finish_rename()
        # The other buttons are the mouse wheel.
        if event.type != pygame.MOUSEBUTTONDOWN or event.button > 3:
            return False
        pane = self.maker.pane_rects()["items"]
        if self._name_field in self.maker.elements and self._name_field.rect.clip(pane).collidepoint(event.pos):
            return False
        # A click on something else keeps the new name, and then does its own work.
        rows = list(self.maker.item_rows)
        if not self.finish_rename():
            return True
        # The new name can move the rows, so a click on the list could reach the wrong one.
        moved = list(self.maker.item_rows) != rows and pane.collidepoint(event.pos)
        return moved or self.handle_event(event)

    def rename(self, name, new_name):
        """Rename a file or a folder. Returns whether the name is possible."""
        code = self.maker.code
        error = code.rename_error(name, new_name)
        if error:
            dialogs.show_error("Rename Folder" if name in code.folders else "Rename File", error)
            return False
        self._moved(name, name.rpartition("/")[0], code.rename(name, new_name))
        return True

    def start_delete_item(self, name):
        is_folder = name in self.maker.code.folders
        text = f"Delete {name} and everything in it?" if is_folder else f"Delete {name}?"
        dialogs.ask_yes_no("Delete Folder" if is_folder else "Delete File", f"{text} Save deletes it from the mod.",
                           lambda confirmed: self.delete_item(name) if confirmed else None, destructive=True)

    def delete_item(self, name):
        code = self.maker.code
        if name in code.folders:
            code.delete_folder(name)
        else:
            code.delete_file(code.path(name))
        self._fields = {path: field for path, field in self._fields.items() if path in code.paths}
        self._files_changed(self.item if self.item in code.files else None)

    def _files_changed(self, path):
        """Show the new imports in the files, and open a file. The change of each file is one step for undo."""
        self._checked = None
        for changed, field in list(self._fields.items()):
            text = self.maker.code.texts.get(changed)
            if text is not None and field.text != text:
                field.apply_edit(text, 0)
        self.maker.select_item(path)

    def start_delete(self):
        """Opens the popup that asks the player to confirm the deletion."""
        dialogs.ask_yes_no("Delete Code", f"Delete the code folder of '{self.maker.mod.name}' and everything in it? This cannot be undone.",
                           lambda confirmed: self.confirm_delete() if confirmed else None, destructive=True)

    def confirm_delete(self):
        """Ask again, because the other changes to a mod wait for Save and this one does not."""
        dialogs.ask_yes_no("ARE YOU SURE ABOUT THIS?",
                           "This deletes the code NOW, not when you save. "
                           "You cannot get it back by leaving the mod without saving.",
                           lambda confirmed: self.delete() if confirmed else None, destructive=True)

    def delete(self):
        try:
            mod_loader.delete_code(self.maker.mod.id)
        except OSError as error:
            dialogs.show_error("Delete Code", f"Could not delete all of the code: {error}")
        # A failed deletion can leave some of the files.
        self.maker.code.forget_deleted()
        self._fields = {path: field for path, field in self._fields.items() if path in self.maker.code.paths}
        sync_persisted_dir(c.MODS_DIR)
        self.maker.read_state()
        self.maker.select_item(None)

    def show_help(self):
        dialogs.show_info("Code Help", SCRIPT_HELP_TEXT if self.maker.code.language == "javascript" else CODE_HELP_TEXT, align="left")

    def find_function(self, *, constants=False):
        """Open the search for functions or constants. The first time, it reads the game's code."""
        def show(_result=None):
            screen_runner.run_screen(lambda: FunctionBrowser(self.maker, self.add_code, constants=constants, language=self.field.language))

        if mod_code.all_functions():
            show()
        else:
            screen_runner.run_loading(mod_code.function_steps(), on_done=show)

    def add_code(self, item, kind):
        """Add the code for an event, a function, or a constant to the open file."""
        field = self.field
        text, caret = (mod_code.add_script_code(field.text, item, kind, field.selection) if self.maker.code.language == "javascript"
                       else mod_code.add_constant(field.text, item, kind, field.selection) if item.is_constant
                       else mod_code.add_snippet(field.text, item, kind))
        field.apply_edit(text, caret)
        field.active = True

    def _typed(self, path, text):
        was_unsaved = self.is_unsaved(path)
        self.maker.code.texts[path] = text
        self._typed_at = pygame.time.get_ticks()
        if self.is_unsaved(path) != was_unsaved:
            self.maker.refresh_ui()

    def _check(self):
        """Look for the first mistake in a file that the game runs."""
        code, text = self.maker.code, self.field.text
        if not code.is_run(self.item):
            self._problem = None
        elif code.language == "javascript":
            self._problem = mod_code.script_problem(text)
        else:
            self._problem = (mod_loader.code_problem(text)
                             or mod_code.import_problem(text, code.name(self.item), [code.name(path) for path in code.files]))
        self._checked = self.item, text
        self.field.error_line = self._problem[0] if self._problem else None

    def update(self):
        self._drag.update()
        for button in self._find_buttons[:2]:
            button.disabled = not (self.field and self.field.matches)
        if self.field and self._checked != (self.item, self.field.text) and pygame.time.get_ticks() - self._typed_at >= self.CHECK_DELAY_MS:
            self._check()

    def build(self, rect):
        maker = self.maker
        maker.code.refresh()
        if self._renamed in maker.item_rows:
            self._name_field.rect = maker.item_rows[self._renamed].field_rect()
            maker.add_pane_row("items", self._name_field)
        if self.item is None:
            return
        text = maker.code.texts.get(self.item)
        x, y = maker.content_rect.right - self.HELP_W, maker.content_rect.y
        maker.elements.append(make_info_button(x, y, self.show_help, (c.SIZES["small"][1] - self.HELP_H) // 2))
        x -= self.BUTTON_GAP
        for label, callback in (("Find Function", self.find_function), ("Find Constant", lambda: self.find_function(constants=True))):
            x -= self.BUTTON_W
            button = maker.button(x, y, self.BUTTON_W, "blue", label, callback, preset="small")
            button.disabled = text is None or not maker.code.is_run(self.item)
            maker.elements.append(button)
            x -= self.BUTTON_GAP
        if text is None:
            self._find_buttons = []
            return
        if self.item not in self._fields:
            self._fields[self.item] = CodeField(*rect, text, on_change=lambda new, path=self.item: self._typed(path, new))
        elif self.field.text != text:
            # Another program changed the file.
            self.field.set_text(text)
        self.field.language = file_language(self.item)
        for path, field in self._fields.items():
            field.active = field.active and path == self.item
        maker.elements.append(self.field)
        self._build_find()

    def draw(self, surface, rect):
        maker = self.maker
        if self.item is None:
            maker.label(surface, "This mod has no code.", (rect.x, rect.y), c.UI_TEXT_MUTED, preset="normal")
            return
        if self.field is None:
            error = maker.code.errors.get(self.item)
            text = f"Could not read the file: {error}" if error else "The Mod Maker cannot show this file, because it is not text or is too large."
            maker.label(surface, text, (rect.x, rect.y), c.UI_TEXT_BRIGHT, preset="normal")
        else:
            area = maker.content_rect
            # Between the search in the open file and the searches in the game's code.
            x = area.right - self.HELP_W - 2 * self.BUTTON_W - 3 * self.BUTTON_GAP - maker.SEPARATOR_W // 2
            maker.draw_separator(surface, x, area.y)
            if self._find:
                box = self._find.rect
                text = fonts.get("small").render(self.find_count(), True, c.UI_TEXT_LIGHT)
                surface.blit(text, text.get_rect(center=(box.right + self.FIND_COUNT_W // 2, box.centery)))
        path = text_utils.fit_path(os.path.abspath(self.item), fonts.get("small"), rect.width)
        maker.label(surface, path, (rect.x, rect.y - self.LINE_H), c.UI_TEXT_MUTED)

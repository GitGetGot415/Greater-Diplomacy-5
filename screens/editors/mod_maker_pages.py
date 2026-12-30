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
from ui import dialogs, sound_effects
from ui.dialogs import pickers
from ui.dialogs.base import DialogScreen, open_dialog
from ui.navigation import screen_runner
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.code_field import CodeField
from ui.widgets.ui_elements import TextField


class Page:
    """One tab of the Mod Maker."""
    LINE_H = 24
    #: Whether the page fills the "values" pane. Another page places its elements itself.
    HAS_ROWS = True
    #: The width of the buttons on the right of the item's name.
    HEADER_BUTTONS_W = 0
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
        """(label, color, callback) of the buttons between the search and the list."""
        return ()

    def bottom_buttons(self):
        """(label, color, callback) of the buttons below the list."""
        return ()

    #: A page whose items have a menu makes this a method. It gets the key of the item that the player right-clicked.
    open_item_menu = None

    def problem(self):
        """The mistake in the open item, for the status bar, or None."""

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
        try:
            image = pygame.image.load(path).convert_alpha()
            size = pygame.image.load(self.assets[self.item]).get_size()
        except (pygame.error, OSError) as error:
            dialogs.show_error("Replace Image", f"Could not load the image: {error}")
            return
        if image.get_size() == size:
            self.store(self.item, image)
            return

        def answered(resize):
            if resize is not None:
                self.store(self.item, pygame.transform.scale(image, size) if resize else image)

        dialogs.ask_yes_no("Image Size", f"The game's image is {_size_text(size)}. This image is {_size_text(image.get_size())}.",
                           answered, yes_label="Resize", no_label="Keep Size", back_label="Cancel")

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

class FileMenu(DialogScreen):
    """What the player can do with one code file. It answers "rename", "delete", or None."""
    BUTTON_SIZE = (130, 40)
    BUTTON_GAP = 20

    def __init__(self, surface, name, *, is_main, can_rename):
        super().__init__(surface, name, "The mod starts with this file, so you cannot rename or delete it." if is_main else "")
        width, height = self.BUTTON_SIZE
        x = self.panel_rect.centerx - (3 * width + 2 * self.BUTTON_GAP) // 2
        for label, color, action, enabled in (("Rename", "blue", "rename", can_rename and not is_main), ("Delete", "red", "delete", not is_main),
                                              ("Cancel", "light_blue", None, True)):
            rect = pygame.Rect(x, self.panel_rect.bottom - 55, width, height)
            button = self.add_button(rect, label, *c.UI_COLORS[color], lambda action=action: self.answer(action))
            button.disabled = not enabled
            x += width + self.BUTTON_GAP


class CodePage(Page):
    """The mod's Python files. The player can also edit them in another program."""
    HAS_ROWS = False
    BUTTON_W = 130
    BUTTON_GAP = 8
    HEADER_BUTTONS_W = BUTTON_W + BUTTON_GAP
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

    def items(self):
        code = self.maker.code
        return [(code.name(path), path) for path in code.paths]

    def is_changed(self, key):
        # Every code file belongs to the mod, so none of them changes a file of the game.
        return False

    def is_unsaved(self, key):
        return self.maker.code.is_changed(key)

    def top_buttons(self):
        return () if self.item is None else (("New File", "green", self.start_new_file),)

    def bottom_buttons(self):
        return () if self.item is None else (("Delete Code", "red", self.start_delete),)

    def open_item_menu(self, path):
        code = self.maker.code
        actions = {"rename": self.start_rename_file, "delete": self.start_delete_file}
        open_dialog(lambda surface: FileMenu(surface, code.name(path), is_main=path == code.main, can_rename=path in code.texts),
                    lambda action: actions[action](path) if action else None)

    def problem(self):
        if self.field and self._problem and self._checked == (self.item, self.field.text):
            line, message = self._problem
            return f"Line {line}: {message}"
        return None

    @property
    def field(self):
        """The field of the open file, or None for a file that cannot be read."""
        return self._fields.get(self.item) if self.item in self.maker.code.texts else None

    @property
    def is_typing(self):
        return self.field is not None and self.field.active

    def create(self):
        self.maker.code.add(mod_loader.create_code_file(self.maker.mod.id))
        sync_persisted_dir(c.MODS_DIR)
        self.maker.read_state()
        self.maker.select_item(self.maker.code.paths[0])

    def _ask_name(self, title, on_name, initial=""):
        dialogs.ask_string(title, "Name:", lambda name: on_name(name) if name else None, initial=initial, allow_empty=False,
                           is_valid_char=lambda char: char.isascii() and (char.isalnum() or char == "_"), max_length=self.MAX_NAME_LENGTH)

    def start_new_file(self):
        """Ask for the name of a new file."""
        self._ask_name("New File", self.new_file)

    def new_file(self, name):
        error = self.maker.code.new_file_error(name)
        if error:
            dialogs.show_error("New File", error)
            return
        self._files_changed(self.maker.code.new_file(name))
        self.field.active = True

    def start_rename_file(self, path):
        """Ask for the new name of a file."""
        name = os.path.splitext(os.path.basename(path))[0]
        self._ask_name("Rename File", lambda new_name: self.rename_file(path, new_name), initial=name)

    def rename_file(self, path, name):
        code = self.maker.code
        error = code.rename_error(path, name)
        if error:
            dialogs.show_error("Rename File", error)
            return
        new_path = code.rename_file(path, name)
        if path in self._fields:
            # The field keeps its caret and undo steps.
            self._fields[new_path] = self._fields.pop(path)
            self._fields[new_path].on_change = lambda text: self._typed(new_path, text)
        self._files_changed(new_path if self.item == path else self.item)

    def start_delete_file(self, path):
        dialogs.ask_yes_no("Delete File", f"Delete {self.maker.code.name(path)}? Save deletes it from the mod.",
                           lambda confirmed: self.delete_file(path) if confirmed else None, destructive=True)

    def delete_file(self, path):
        self.maker.code.delete_file(path)
        self._fields.pop(path, None)
        self._files_changed(self.maker.code.main if self.item == path else self.item)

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

    def find_function(self):
        """Open the function search. The first time, it reads the game's functions."""
        def show(_result=None):
            screen_runner.run_screen(lambda: FunctionBrowser(self.maker, self.add_code))

        if mod_code.all_functions():
            show()
        else:
            screen_runner.run_loading(mod_code.function_steps(), on_done=show)

    def add_code(self, item, kind):
        """Add the code for an event or a function to the open file."""
        field = self.field
        text, caret = mod_code.add_snippet(field.text, item, kind)
        field.apply_edit(text, caret)
        field.active = True

    def _typed(self, path, text):
        was_unsaved = self.is_unsaved(path)
        self.maker.code.texts[path] = text
        self._typed_at = pygame.time.get_ticks()
        if self.is_unsaved(path) != was_unsaved:
            self.maker.refresh_ui()

    def _check(self):
        code, text = self.maker.code, self.field.text
        self._problem = (mod_loader.code_problem(text)
                         or mod_code.import_problem(text, code.name(self.item), [code.name(path) for path in code.paths]))
        self._checked = self.item, text
        self.field.error_line = self._problem[0] if self._problem else None

    def update(self):
        if self.field and self._checked != (self.item, self.field.text) and pygame.time.get_ticks() - self._typed_at >= self.CHECK_DELAY_MS:
            self._check()

    def build(self, rect):
        maker = self.maker
        maker.code.refresh()
        if self.item is None:
            maker.elements.append(maker.button(rect.x, rect.y + 34, 200, "green", "Create Code", self.create, preset="small"))
            return
        text = maker.code.texts.get(self.item)
        button = maker.button(maker.content_rect.right - self.BUTTON_W, maker.content_rect.y, self.BUTTON_W, "blue", "Find Function",
                              self.find_function, preset="small")
        button.disabled = text is None
        maker.elements.append(button)
        if text is None:
            return
        if self.item not in self._fields:
            self._fields[self.item] = CodeField(*rect, text, on_change=lambda new, path=self.item: self._typed(path, new))
        elif self.field.text != text:
            # Another program changed the file.
            self.field.set_text(text)
        for path, field in self._fields.items():
            field.active = field.active and path == self.item
        maker.elements.append(self.field)

    def draw(self, surface, rect):
        maker = self.maker
        if self.item is None:
            maker.label(surface, "This mod has no code.", (rect.x, rect.y), c.UI_TEXT_MUTED, preset="normal")
            return
        if self.field is None:
            maker.label(surface, f"Could not read the file: {maker.code.errors.get(self.item)}", (rect.x, rect.y), c.UI_TEXT_BRIGHT,
                        preset="normal")
        path = text_utils.fit_path(os.path.abspath(self.item), fonts.get("small"), rect.width)
        maker.label(surface, path, (rect.x, rect.y - self.LINE_H), c.UI_TEXT_MUTED)

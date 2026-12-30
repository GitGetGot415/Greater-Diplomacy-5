"""The Mod Maker's pages for text, images, sounds, and code. screens/editors/mod_maker.py shows them.

A page lists its items on the left and shows the open item on the right. It changes only the draft of the Mod Maker,
which saves the mod.
"""

import os

import pygame

import data.constants as c
import mod_loader
from data import mod_changes, queries
from data.io import mod_assets
from data.platform import downloads_dir, sync_persisted_dir
from ui import dialogs, sound_effects
from ui.dialogs import pickers
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import TextField


class Page:
    """One tab of the Mod Maker."""
    LINE_H = 24

    def __init__(self, maker):
        self.maker = maker

    def items(self):
        """(label, key) for the left list."""
        raise NotImplementedError

    def is_changed(self, key):
        raise NotImplementedError

    def build(self, rect):
        """Add the elements of the open item. `rect` is the area below the item's name."""

    def draw(self, surface, rect):
        """Draw what is not an element, in the same area."""

    def draw_rows(self, surface):
        """Draw behind the rows of the "values" pane."""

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
        original = self.library[self.item]
        problem = mod_changes.text_problem(original, self._changes().get(self.item, original))
        placeholders = mod_changes.text_placeholders(original)
        if problem:
            self.maker.label(surface, problem[:1].upper() + problem[1:], (rect.x, rect.y - self.LINE_H), c.UI_COLORS["red"][1])
        elif placeholders:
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

    def replacement_name(self, key):
        """The name of the mod's file for an asset, or None. A sound can have another extension."""
        stem = os.path.splitext(key)[0]
        return next((stem + extension for extension in (os.path.splitext(key)[1], *self.EXTENSIONS)
                     if stem + extension in self.maker.files), None)

    def is_changed(self, key):
        return self.replacement_name(key) is not None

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

class CodePage(Page):
    """The mod's Python files, to read. The player edits them in a text editor."""
    CODE_LINE_H = 22
    TAB_SPACES = 4
    DELETE_W = 150

    def __init__(self, maker):
        super().__init__(maker)
        #: The open file's wrapped lines, and the file and time that they belong to.
        self._lines, self._read = [], None
        self._rows = []

    def items(self):
        root = os.path.join(self.maker.mod.path, mod_loader.CODE_DIR)
        return [(os.path.relpath(path, root).replace(os.sep, "/"), path) for path in self.maker.mod.code_files]

    def is_changed(self, key):
        return False

    def create(self):
        path = mod_loader.create_code_file(self.maker.mod.id)
        self.maker.mod.code_files = [path]
        sync_persisted_dir(c.MODS_DIR)
        self.maker.select_item(path)

    def start_delete(self):
        """Opens the popup that asks the player to confirm the deletion."""
        dialogs.ask_yes_no("Delete Code", f"Delete the code folder of '{self.maker.mod.name}' and everything in it? This cannot be undone.",
                           lambda confirmed: self.delete() if confirmed else None, destructive=True)

    def delete(self):
        mod = self.maker.mod
        try:
            mod_loader.delete_code(mod.id)
        except OSError as error:
            dialogs.show_error("Delete Code", f"Could not delete all of the code: {error}")
        # A failed deletion can leave some of the files.
        mod.code_files = [path for path in mod.code_files if os.path.isfile(path)]
        sync_persisted_dir(c.MODS_DIR)
        self.maker.select_item(None)

    def lines(self, width):
        """The open file as lines that fit the width. It reads the file again after another program changes it."""
        try:
            read = self.item, os.path.getmtime(self.item)
            if read != self._read:
                with open(self.item, encoding="utf-8-sig", errors="replace") as f:
                    text = f.read().expandtabs(self.TAB_SPACES)
                font = fonts.get("normal")
                self._lines = [line[start:end] for line in text.splitlines()
                               for start, end in text_utils.wrap_paragraph_spans(line, font, width)]
                self._read = read
        except OSError as error:
            self._lines, self._read = [f"Could not read the file: {error}"], None
        return self._lines

    def build(self, rect):
        maker = self.maker
        self._rows = []
        if self.item is None:
            maker.elements.append(maker.button(rect.x, rect.y + 34, 200, "green", "Create Code", self.create, preset="small"))
            return
        maker.elements.append(maker.button(maker.content_rect.right - self.DELETE_W, maker.content_rect.y, self.DELETE_W, "red",
                                           "Delete Code", self.start_delete, preset="small"))
        lines = self.lines(rect.width - maker.SCROLLBAR_W - 10)
        self._rows = [(lines[index], y) for index, y in
                      maker.pane_rows("values", len(lines), rect.y, rect.height, self.CODE_LINE_H)]

    def draw(self, surface, rect):
        if self.item is None:
            self.maker.label(surface, "This mod has no code.", (rect.x, rect.y), c.UI_TEXT_MUTED, preset="normal")
            return
        path = text_utils.fit_path(os.path.abspath(self.item), fonts.get("small"), rect.width)
        self.maker.label(surface, path, (rect.x, rect.y - self.LINE_H))

    def draw_rows(self, surface):
        for text, y in self._rows:
            self.maker.label(surface, text, (self.maker.values_rect.x, y), c.UI_TEXT_BRIGHT, preset="normal")

"""The Mod Maker's pages for text, events, images, and sounds. screens/editors/mod_maker.py shows them.

A page lists its items on the left and shows the open item on the right. It changes only the draft of the Mod Maker,
which saves the mod.
"""

import copy
import os
import types
import uuid

import pygame

import data.constants as c
from data import mod_changes, queries
from data.game_state import WorldState
from data.io import mod_assets
from data.platform import downloads_dir
from data.session_state import SessionState
from map_logic import scenario_options
from map_logic.ai.scripted_events import ACTIONS, CONDITIONS
from screens.editors import scripted_events_editor
from ui import dialogs, sound_effects
from ui.dialogs import pickers, scenario_rule_editor
from ui.navigation import screen_runner
from ui.widgets import text_utils
from ui.widgets.ui_elements import TextField

#: Event options that name provinces or variables. These belong to one map, but a mod's event runs on every map.
MAP_FIELDS = {"variable", "compare_tiles", "provinces", "territory", "land_offer", "land_request", "unit"}
EVERY_COUNTRY = "Every Country"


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
#                                  EVENTS                                      #
# ============================================================================ #

def _works_on_every_map(definition):
    if isinstance(definition, scenario_options.Rule):
        return not {"provinces", "variable"} & set(definition.fields)
    return definition.field not in MAP_FIELDS


def _every_country_world():
    """A context for the event editor's lists, with every country of the game alive. It has no real map."""
    world = WorldState()
    world.nation_data = copy.deepcopy(queries.get_country_data())
    countries = [name for name in world.nation_data if name not in c.UNPLAYABLE_NATIONS]
    world.map_data = {index: {"owner": name, "cores": [name]} for index, name in enumerate(countries)}
    return types.SimpleNamespace(world=world, session=SessionState())


class ModEventEditScreen(scripted_events_editor._EventEditScreen):
    """The scripted event window for an event that belongs to a mod instead of a map."""
    CONDITION_TYPES = {key: value for key, value in CONDITIONS.items() if _works_on_every_map(value)}
    ACTION_TYPES = {key: value for key, value in ACTIONS.items() if _works_on_every_map(value)}

    def __init__(self, maker, context, event, on_save):
        self.event = event
        self.on_save = on_save
        super().__init__(maker, context, event["country"])

    def event_title(self):
        return f"Event: {self.event['name']}"

    def stored_event(self):
        return self.event

    def store_event(self, event):
        self.on_save({**self.event, **event})

    def save_event(self):
        if not self.acts:
            dialogs.show_error("Event Options", "Add at least one action.")
            return
        super().save_event()

    def pick_technology(self, select, initial):
        levels = [(f"{queries.get_tech_display_name(name)} {level}", (name, level))
                  for name, tech in queries.get_tech_tree().items() for level in range(1, tech["max_lvl"] + 1)]
        scenario_rule_editor.choose_option(self, "Technology", "Select a technology and level:", levels, select,
                                           lambda: select(None), redraw=lambda: None)


class EventsPage(Page):
    """Events that run on every map: when this is true, do that."""
    NAME_W = 420

    def __init__(self, maker):
        super().__init__(maker)
        self._context = None

    @property
    def context(self):
        if self._context is None:
            self._context = _every_country_world()
        return self._context

    def _events(self):
        return {key: event for key, event in self.maker.data.get(mod_changes.EVENTS_FILE, {}).items() if isinstance(event, dict)}

    def items(self):
        return [(str(event.get("name") or key), key) for key, event in self._events().items()]

    def is_changed(self, key):
        return True

    def event(self):
        """The open event, with every key that the editor reads."""
        return {"name": self.item, "country": "", "trigger_type": "Both", "fire_once": True, "conditions": [], "actions": [],
                **self._events()[self.item]}

    def store(self, key, event):
        self.maker.set_change((mod_changes.EVENTS_FILE, key), event)

    def assign(self, name, value):
        self.store(self.item, {**self.event(), name: value})

    def add(self):
        def named(name):
            if not name or not name.strip():
                return
            # Saved games refer to this ID, so it never changes and never comes from the name.
            key = uuid.uuid4().hex[:12]

            def save(event):
                self.store(key, event)
                self.maker.select_item(key)

            self._open({"name": name.strip(), "country": "", "trigger_type": "Both"}, save)

        dialogs.ask_string("Add Event", "Name:", named, allow_empty=False, max_length=40)

    def edit(self):
        key = self.item
        self._open(self.event(), lambda event: (self.store(key, event), self.maker.refresh_ui()))

    def _open(self, event, on_save):
        screen_runner.run_screen(lambda: ModEventEditScreen(self.maker, self.context, event, on_save))

    def remove(self):
        def confirmed(answer):
            if answer:
                self.store(self.item, None)
                self.maker.select_item(None)

        dialogs.ask_yes_no("Delete Event", f"Delete {self.event()['name']}?", confirmed, yes_label="Delete", no_label="Cancel")

    def _set_country(self, country):
        self.assign("country", country)
        self.maker.refresh_ui()

    def build(self, rect):
        maker, area = self.maker, self.maker.content_rect
        maker.elements.append(maker.button(area.x, area.bottom - 34, maker.ITEMS_W, "green", "Add Event", self.add, preset="small"))
        if self.item is None:
            return
        event = self.event()
        nations = self.context.world.nation_data
        countries = queries.country_picker_items(sorted(queries.get_living_nations(self.context.world.map_data)), nations)
        label = queries.get_country_display_name(event["country"], nations) if event["country"] else EVERY_COUNTRY
        maker.elements += [
            TextField(rect.x, rect.y, self.NAME_W, 34, event["name"], max_length=40,
                      on_change=lambda text: self.assign("name", text)),
            maker.combo(rect.x + self.NAME_W + 20, rect.y, 300, event["country"], [(EVERY_COUNTRY, ""), *countries], "Country",
                        self._set_country, display_value=label),
            maker.button(rect.x, rect.bottom - 34, 300, "blue", "Edit Conditions and Actions", self.edit, preset="small"),
            maker.button(rect.x + 320, rect.bottom - 34, 150, "red", "Delete", self.remove, preset="small"),
        ]

    def draw(self, surface, rect):
        maker = self.maker
        if self.item is None:
            maker.label(surface, "This mod has no events.", (rect.x, rect.y), c.UI_TEXT_MUTED, preset="normal")
            return
        event = self.event()
        maker.label(surface, "Name", (rect.x, rect.y - 20))
        maker.label(surface, "Country", (rect.x + self.NAME_W + 20, rect.y - 20))
        once = "Once for Each Country" if event["fire_once"] else "Every Turn"
        lines = [(f"{event['trigger_type']}, {once}", c.UI_TEXT_LIGHT)]
        for title, texts in (("If", scripted_events_editor.condition_summaries(self.context, event)),
                             ("Then", scripted_events_editor.action_summaries(self.context, event))):
            lines += [("", c.UI_TEXT_LIGHT), (title, c.COLOR_GOLD_HIGHLIGHT), *((text.strip(), c.UI_TEXT_BRIGHT) for text in texts)]
        y = rect.y + 56
        limit = rect.bottom - 34 - self.LINE_H
        for text, color in lines:
            if y > limit - self.LINE_H:
                maker.label(surface, "...", (rect.x, y), c.UI_TEXT_MUTED, preset="normal")
                break
            maker.label(surface, text_utils.truncate_chars(text, rect.width // 9), (rect.x, y), color, preset="normal")
            y += self.LINE_H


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

"""New units and buildings in the Mod Maker, and the content that a draft makes with them.

data/mod_items.py owns the rules of a new item. This module only edits its fields.
"""

import copy
import os

import pygame

import mod_loader
from data import formulas, mod_changes, mod_items, queries, research_display
from data.io import mod_assets
from data.queries.unit_info import base_item_name_from_text
from ui import dialogs
from ui.dialogs import pickers
from ui.rendering import symbol_loader

#: {category: (the word for one item, the folder of its images)}
KINDS = {"units": ("Unit", mod_assets.asset_name(symbol_loader.CLASSIC_UNIT_ART_DIR)),
         "buildings": ("Building", mod_assets.asset_name(symbol_loader.BUILDINGS_DIR))}


def image_name(category, item):
    """The name of the file that a mod uses for the image of a new item."""
    return f"{KINDS[category][1]}/{item}{mod_assets.IMAGE_EXTENSION}"


def image_category(name):
    """The category of the new item that an image belongs to, or None for an image of the game."""
    folder, file = os.path.split(name)
    stem = os.path.splitext(file)[0]
    return next((category for category, (_word, own) in KINDS.items() if folder == own and mod_items.is_new_name(stem)
                 and not mod_items.name_problem(stem)), None)


class DraftContent:
    """The game's content together with the new items of one draft. The other mods do not count."""

    def __init__(self, maker):
        self.maker = maker
        self._shipped = {}
        #: {the file or the image of a new item: the loaded image}
        self._images = {}
        #: The (category, name) of every new item that the draft had since it opened.
        self.seen_items = set()
        self.clear()

    def clear(self):
        """Forget what depends on the draft, after a change of it."""
        self._additions = None
        self._libraries, self._families, self._research = {}, {}, None
        #: {(category, item, field): ({level: new value}, {level: its mistake})}
        self.new_values = {}
        self._changes = {}

    def clear_images(self):
        """Forget the loaded images, because a save can put another image in a file."""
        self._images = {}

    def _read(self, cache_key):
        if cache_key not in self._shipped:
            self._shipped[cache_key] = queries.read_shipped_json(cache_key)
        return self._shipped[cache_key]

    def _mod(self):
        return mod_loader.Mod(self.maker.mod.id, "", data=self.maker.data)

    @property
    def additions(self):
        """{(category, name): mod_items.Addition} of the new items."""
        if self._additions is None:
            self._additions = {(addition.file_name, addition.name): addition for addition in mod_items.additions([self._mod()])}
            self.seen_items |= self._additions.keys()
        return self._additions

    def item(self, category, name):
        """The NewItem with a name, or None for the game's own content and for an item with a mistake."""
        addition = self.additions.get((category, name))
        return addition and addition.item

    def library(self, cache_key):
        """The game's own values and the new items, without the other changes of the draft."""
        if cache_key not in self._libraries:
            library = dict(self._read(cache_key))
            mod_items.add_items(cache_key, library, [addition.item for addition in self.additions.values() if addition.item])
            self._libraries[cache_key] = library
        return self._libraries[cache_key]

    def changes(self, cache_key):
        """The mod_changes.LibraryChanges of the draft. It has its own library, in which the values change when something needs them."""
        if cache_key not in self._changes:
            self._changes[cache_key] = mod_changes.LibraryChanges(
                cache_key, dict(self.library(cache_key)), [self._mod()], self.additions.values(), lambda: self.research()[0])
        return self._changes[cache_key]

    def members(self, category, cache_key):
        """{family: names of its entries}"""
        if category not in self._families:
            families = {}
            for name, entry in self.library(cache_key).items():
                families.setdefault(mod_changes.content_family(cache_key, name, entry), []).append(name)
            # An item with a mistake has no entries, but the player must be able to delete it.
            families.update((name, []) for file_name, name in self.additions if file_name == category and name not in families)
            self._families[category] = families
        return self._families[category]

    def research(self):
        """(the tech tree with all changes of the draft, its appearance settings for each research)"""
        if self._research is None:
            mod, tree = self._mod(), copy.deepcopy(self._read("tech_tree"))
            mod_changes.apply_changes("tech_tree", tree, [mod])
            items = [addition.item for addition in self.additions.values() if addition.item]
            self._research = tree, research_display.with_mods([mod], tree, items)
        return self._research

    def image(self, category, item):
        """The mod's own image of a new item, or None."""
        source = self.maker.files.get(image_name(category, item))
        if source is not None and source not in self._images:
            try:
                self._images[source] = source if isinstance(source, pygame.Surface) else pygame.image.load(source).convert_alpha()
            except (pygame.error, OSError):
                self._images[source] = None
        return self._images.get(source)

    def symbol(self, name, zoom):
        """The icon of a unit, building, or research. A new item shows its image from the draft, or that of its original."""
        for (category, item), addition in self.additions.items():
            if addition.item and name in addition.item.entries:
                image = self.image(category, item)
                if image:
                    return pygame.transform.scale(image, symbol_loader.scaled_size(image, zoom))
                name = addition.item.originals[list(addition.item.entries).index(name)]
        return symbol_loader.get_symbol(name, zoom)

    def techs(self, category, item):
        """The research of one item in the list."""
        if (category, item) in self.additions:
            new = self.item(category, item)
            return [new.tech_key] if new and new.tech else []
        return mod_changes.research_items()[category].get(item, [])

    def item_with(self, tech):
        """The (category, name) of the first item that shows a research."""
        new = [(key, [addition.item.tech_key]) for key, addition in self.additions.items() if addition.item]
        own = [((category, name), techs) for category, items in mod_changes.research_items().items() for name, techs in items.items()]
        return next(key for key, techs in new + own if techs[:1] == [tech])


# ============================================================================ #
#                          MAKE, RENAME, AND DELETE                            #
# ============================================================================ #

def start_new_item(maker, name=""):
    """Ask for a name, and then for the unit or building that the new one copies."""
    category = maker.category
    title = f"New {KINDS[category][0]}"

    def named(name):
        if not name or not name.strip():
            return
        name = name.strip()
        problem = mod_items.name_problem(name, [other for _category, other in maker.content.additions])
        if problem:
            # The player returns to the typed name after the message.
            start_new_item(maker, name)
            dialogs.show_error(title, problem)
            return
        _pick_original(maker, title, lambda based_on: add_item(maker, category, name, based_on))

    dialogs.ask_string(title, "Name:", named, initial=name, allow_empty=False, max_length=mod_items.NAME_LENGTH)


def _pick_original(maker, title, on_pick):
    """Choose a family, and then its first level if it has more than one."""
    category = maker.category
    families = mod_items.families(category)

    def picked(family):
        levels = families[family]
        if len(levels) == 1:
            on_pick(family)
            return
        library = maker.content.library(mod_items.LIBRARIES[category])
        labels = [(queries.get_unit_display_name(level.name, library), level.name) for level in levels]
        pickers.open_listbox_selector(maker, title, "First Level:", labels, lambda name: on_pick(family if name == levels[0].name else name))

    pickers.open_listbox_selector(maker, title, "Based On:", [(family, family) for family in families], picked)


def add_item(maker, category, name, based_on):
    maker.set_change((category, name), {"based_on": based_on})
    maker.select_item(name)


def start_rename_item(maker, name):
    """Edit the name of a new item in its row."""
    maker.name_edit.start(name, name, lambda new_name: rename_item(maker, name, new_name), mod_items.NAME_LENGTH)


def rename_item(maker, name, new_name):
    """Rename a new item, with the changes of its levels and research and with its image. Returns whether the name is possible."""
    category, data = maker.category, maker.data
    others = [other for other_category, other in maker.content.additions if (other_category, other) != (category, name)]
    problem = mod_items.name_problem(new_name, others)
    if problem:
        dialogs.show_error(f"Rename {KINDS[category][0]}", problem)
        return False
    # A deleted item with the new name can still have changes in the draft.
    remove_lost_changes(maker)
    _rename_in_formulas(maker, name, new_name)
    levels = {key: new_name + key[len(name):] for key in data[category]
              if key == name or base_item_name_from_text(key) == name and (category, key) not in maker.content.additions}
    _move_changes(data[category], levels)
    old_tech, new_tech = mod_items.tech_key(name), mod_items.tech_key(new_name)
    # An item with a mistake can have the name of another item, which keeps its research.
    if old_tech not in map(mod_items.tech_key, others):
        for file_name in (mod_changes.RESEARCH_FILE, mod_changes.DISPLAY_FILE):
            _move_changes(data.get(file_name, {}), {old_tech: new_tech})
    image = maker.files.pop(image_name(category, name), None)
    if image is not None:
        maker.files[image_name(category, new_name)] = image
    maker.content.clear()
    maker.move_tabs(category, {name: new_name})
    maker.level = levels.get(maker.level, maker.level)
    maker.select_item(new_name if maker.item == name else maker.item)
    return True


def _rename_in_formulas(maker, name, new_name):
    """Give a new item its new word in the formulas that use it."""
    old_changes = maker.content.changes(mod_items.LIBRARIES[maker.category])
    # The words of a name with a mistake do not exist, so nothing uses them.
    if name not in old_changes.families:
        return
    word = next(word for word, reference in old_changes.words.items() if reference == (name, None))
    for fields in maker.data[maker.category].values():
        for field, change in fields.items():
            if not mod_changes.is_formula(change) or not isinstance(change[mod_changes.FORMULA], str):
                continue
            words = {old: formulas.word(new_name) + old[len(word):]
                     for old, family, _stat in old_changes.references(change[mod_changes.FORMULA], field) if family == name}
            change[mod_changes.FORMULA] = formulas.WORD.sub(lambda match: words.get(match[0].lower(), match[0]), change[mod_changes.FORMULA])


def _move_changes(changes, names):
    """Give changes new names, {old: new}. They keep their order, which is the order of the list."""
    moved = [(names.get(name, name), change) for name, change in changes.items() if name in names or name not in names.values()]
    changes.clear()
    changes.update(moved)


def start_delete_item(maker, name):
    word = KINDS[maker.category][0]
    dialogs.ask_yes_no(f"Delete {word}", f"Delete '{name}'? Save deletes it from the mod.",
                       lambda confirmed: delete_item(maker, name) if confirmed else None, destructive=True)


def delete_item(maker, name):
    maker.files.pop(image_name(maker.category, name), None)
    maker.set_change((maker.category, name), None)
    # Another open item stays open.
    maker.select_item(maker.item)


def remove_lost_changes(maker):
    """Remove the changes of levels and research that the new items of this draft do not have any more."""
    content, data = maker.content, maker.data
    tree = content.library("tech_tree")
    for category, name in content.seen_items:
        entries = getattr(content.item(category, name), "entries", {})
        if (category, name) in content.additions and not entries:
            # The item has a mistake. Its levels can come back when the player corrects it.
            continue
        for changed in list(data.get(category, {})):
            if changed != name and base_item_name_from_text(changed) == name and changed not in entries:
                maker.set_change((category, changed), None)
        tech = mod_items.tech_key(name)
        for file_name in (mod_changes.RESEARCH_FILE, mod_changes.DISPLAY_FILE):
            for field in list(data.get(file_name, {}).get(tech, {})):
                if tech not in tree or field.startswith("years.") and int(field.split(".")[1]) >= len(tree[tech]["years"]):
                    maker.set_change((file_name, tech, field), None)

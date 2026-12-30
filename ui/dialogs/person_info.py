import os
from fnmatch import fnmatchcase
from pathlib import Path
import webbrowser
import pygame
import data.constants as c
from data.io import mod_assets
from ui.rendering.font_manager import fonts
from ui.dialogs.base import open_dialog
from ui.widgets import text_utils
from ui.dialogs.message_box import _MessageModal

_LINK_COLOR = (100, 100, 255)
_LINK_HOVER_COLOR = (255, 255, 0)
_IMAGE_SIZE = 40
_IMAGE_TEXT_GAP = 12
_IMAGE_ROW_GAP = 8
_IMAGE_COLUMNS = 2
_IMAGE_COLUMN_GAP = 20
_CONTENT_GAP = 20


def _credit_patterns(image, key):
    """Read an "include" or "exclude" entry: one glob or a list of globs."""
    patterns = image.get(key, [])
    if isinstance(patterns, str):
        patterns = [patterns]
    return [pattern.replace("\\", "/") for pattern in patterns]


def _matches_credit_pattern(path, relative, patterns):
    return any(fnmatchcase(path.name, pattern) or fnmatchcase(relative, pattern) for pattern in patterns)


def expand_credit_images(images):
    """Expand PNG directories at popup creation, preserving descriptor order.

    Directory entries optionally recurse, keep only files that match "include"
    globs, and leave out files that match "exclude" globs. Both match the filename
    or the relative path. Relative labels distinguish identically named art in culture
    subfolders. Explicit image paths and their custom labels remain supported.
    Reopening the popup discovers newly added files; drawing never scans disk.
    """
    expanded = []
    for image in images or []:
        if ("path" in image) == ("directory" in image):
            raise ValueError("A credits image entry needs exactly one of 'path' or 'directory'.")
        if "path" in image:
            expanded.append(dict(image))
            continue
        directory = Path(image["directory"])
        if not directory.is_dir():
            raise NotADirectoryError(f"Credits image directory does not exist: {directory}")
        include = _credit_patterns(image, "include")
        exclude = _credit_patterns(image, "exclude")
        files = directory.rglob("*") if image.get("recursive", False) else directory.iterdir()
        files = sorted((path for path in files if path.is_file() and path.suffix.lower() == ".png"),
                       key=lambda path: (path.relative_to(directory).as_posix().casefold(),
                                         path.relative_to(directory).as_posix()))
        for path in files:
            relative = path.relative_to(directory).as_posix()
            if ((include and not _matches_credit_pattern(path, relative, include))
                    or _matches_credit_pattern(path, relative, exclude)):
                continue
            expanded.append({"path": path.as_posix(), "text": relative})
    return expanded


class _PersonInfoModal(_MessageModal):
    """The blue information popup for a Credits entry: a title, an optional
    free-text info section, optional labeled images, and clickable links below it.

    Scrolling comes from _MessageModal, the same as every other message popup."""

    def __init__(self, surface, name, info_text, links, align="center", images=None):
        self.align = align if align in ("left", "center", "right") else "center"
        self.BODY_ALIGN = self.align
        self.links = links or []
        self.link_font = fonts.get("normal")
        self.image_rows = []
        images = expand_credit_images(images)
        self.image_columns = min(_IMAGE_COLUMNS, len(images))

        # Load and fit images/labels once when opening the popup, keeping draw
        # cache-only. Nearest-neighbor scaling preserves the pixel artwork.
        box_w = min(self.BOX_MAX_W, surface.get_width() - 40)
        columns = max(1, self.image_columns)
        cell_w = (box_w - 2 * self.TEXT_MARGIN - _IMAGE_COLUMN_GAP * (columns - 1)) // columns
        label_w = max(1, cell_w - _IMAGE_SIZE - _IMAGE_TEXT_GAP)
        loaded_images = {}
        for image in images:
            path = image["path"]
            if path not in loaded_images:
                source = mod_assets.load_image(path)
                scale = _IMAGE_SIZE / max(source.get_size())
                size = tuple(max(1, round(dimension * scale)) for dimension in source.get_size())
                loaded_images[path] = pygame.transform.scale(source, size)
            label = image.get("text", os.path.basename(path))
            lines = text_utils.wrap_text(label, self.link_font, label_w)
            labels = [self.link_font.render(line, True, c.UI_TEXT_LIGHT) for line in lines]
            text_h = len(labels) * (self.link_font.get_height() + 2)
            self.image_rows.append({
                "image": loaded_images[path], "labels": labels,
                "height": max(_IMAGE_SIZE, text_h),
                "width": _IMAGE_SIZE + _IMAGE_TEXT_GAP + max((s.get_width() for s in labels), default=0),
            })
        grid_rows = [self.image_rows[i:i + columns]
                     for i in range(0, len(self.image_rows), columns)]
        images_h = sum(max(cell["height"] for cell in row) + _IMAGE_ROW_GAP for row in grid_rows)

        links_h = len(self.links) * (self.link_font.get_height() + 8)
        super().__init__(surface, name, info_text, "info",
                         extra_h=images_h + (_CONTENT_GAP if self.image_rows else 0)
                         + links_h + (_CONTENT_GAP if self.links else 0))

        self.name = name
        left_x, right_x = self.content_rect.left, self.content_rect.right
        self.link_rects = []
        y = self.panel_rect.y + self.BODY_DY + self.body_height()
        if self.image_rows:
            y += _CONTENT_GAP
            for grid_row in grid_rows:
                row_h = max(cell["height"] for cell in grid_row)
                for column, cell in enumerate(grid_row):
                    cell_left = left_x + column * (cell_w + _IMAGE_COLUMN_GAP)
                    if self.align == "left":
                        x = cell_left
                    elif self.align == "right":
                        x = cell_left + cell_w - cell["width"]
                    else:
                        x = cell_left + (cell_w - cell["width"]) // 2
                    cell["rect"] = pygame.Rect(x, y, cell["width"], row_h)
                    cell["image_rect"] = cell["image"].get_rect(
                        center=(x + _IMAGE_SIZE // 2, cell["rect"].centery))
                y += row_h + _IMAGE_ROW_GAP
        y += _CONTENT_GAP if self.links else 0
        for link in self.links:
            w = self.link_font.size(link.get("text", ""))[0]
            if self.align == "left":
                x = left_x
            elif self.align == "right":
                x = right_x - w
            else:
                x = self.panel_rect.centerx - w // 2
            self.link_rects.append(pygame.Rect(x, y, w, self.link_font.get_height()))
            y += self.link_font.get_height() + 8
        self.set_content_bottom(y)

    def handle_content_click(self, pos):
        for rect, link in zip(self.link_rects, self.links):
            if link.get("url") and rect.move(0, self.scroll.value).collidepoint(pos):
                webbrowser.open(link["url"])
                return True
        return False

    def draw_extra_content(self, surface):
        mx, my = pygame.mouse.get_pos()
        for row in self.image_rows:
            surface.blit(row["image"], row["image_rect"].move(0, self.scroll.value))
            text_h = len(row["labels"]) * (self.link_font.get_height() + 2)
            y = row["rect"].centery - text_h // 2 + self.scroll.value
            for label in row["labels"]:
                surface.blit(label, (row["rect"].left + _IMAGE_SIZE + _IMAGE_TEXT_GAP, y))
                y += self.link_font.get_height() + 2
        for rect, link in zip(self.link_rects, self.links):
            rect = rect.move(0, self.scroll.value)
            has_url = bool(link.get("url"))
            is_hovered = has_url and rect.collidepoint(mx, my)
            color = _LINK_HOVER_COLOR if is_hovered else (_LINK_COLOR if has_url else c.UI_TEXT_LIGHT)
            surface.blit(self.link_font.render(link.get("text", ""), True, color), rect.topleft)
            if is_hovered:
                pygame.draw.line(surface, color, (rect.left, rect.bottom), (rect.right, rect.bottom), 2)

def show_person_info(name, info_text="", links=None, align="center", on_result=None, *, images=None):
    """Popup with free-text info about `name`, plus a list of clickable links below it.

    links is a list of {"text": str, "url": str} dicts; each renders as its own
    clickable line and opens its url in a browser when clicked. align controls
    the info text's horizontal alignment: "left", "center" (default), or "right".
    images is a list of {"path": str, "text": str} entries displayed in two
    columns between the info and links. Entries may instead use "directory",
    optional "recursive": True, "include" and "exclude": [filename/relative-path globs].
    Only PNG files are discovered. Labels default to filenames/relative paths. Overflow
    content scrolls like every message popup (see _MessageModal) while OK stays visible.
    """
    open_dialog(lambda surface: _PersonInfoModal(surface, name, info_text, links, align, images),
                on_result)

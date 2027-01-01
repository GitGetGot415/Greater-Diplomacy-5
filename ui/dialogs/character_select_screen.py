"""Modal image grid and the character portrait picker.

Originally the main menu's Hildehrand button just toggled between two
hardcoded images (assets/images/Hildehrand F.png / M.png). This replaces that
with a picker over every portrait in assets/characters/ (Aamari, Hildehrand's
F and M subfolders, Pierre, Rachel, Yasmine, ...), so it stays useful as more
characters/variants are added without any code change.
"""
import os

import pygame

import data.constants as c
from data.io import mod_assets
from ui.widgets import text_utils
from ui.navigation.modal_screen import ModalScreen
from ui.widgets.ui_elements import Button
from ui.rendering.font_manager import fonts

from ui import dialogs
from ui.dialogs import file_exchange
from data.platform import CHARACTERS_DIR, CUSTOM_SUBDIR, sync_persisted_dir
from data.queries.content import DEFAULT_PORTRAIT, discover_character_images, is_custom_portrait


def _label_for(rel_path):
    parts = rel_path.split("/")
    # The "Custom" folder itself is just where imported portraits live, not
    # part of anyone's name -- drop it so a custom tile reads e.g. "Photo"
    # instead of "Custom Photo".
    if is_custom_portrait(rel_path):
        parts = parts[1:]
    parts[-1] = os.path.splitext(parts[-1])[0]
    return " ".join(parts)


def _load_thumbnail(path, max_w, max_h):
    raw = mod_assets.load_image(path).convert_alpha()
    w, h = raw.get_size()
    if w <= 0 or h <= 0:
        return raw
    scale = min(max_w / w, max_h / h)
    size = (max(1, int(w * scale)), max(1, int(h * scale)))
    # Matches view_assets.py's rule: smoothscale only when shrinking, since
    # nearest-neighbour keeps pixel art crisp when enlarging.
    if scale >= 1.0:
        return pygame.transform.scale(raw, size)
    return pygame.transform.smoothscale(raw, size)


class ImageSelectScreen(ModalScreen):
    """Scrollable thumbnails for choosing an image from a supplied directory."""

    COLUMNS = 8
    TILE_GAP = 8
    TILE_SIZE = c.SIZES["character_portrait_tile"]
    GRID_WIDTH = COLUMNS * TILE_SIZE[0] + (COLUMNS - 1) * TILE_GAP
    PANEL_SIDE_PAD = 38
    PANEL_SIZE = (GRID_WIDTH + 2 * PANEL_SIDE_PAD, 640)
    THUMB_PAD = 8
    LABEL_HEIGHT = 24
    GRID_TOP = 90
    LABEL_MAX_WIDTH = TILE_SIZE[0] - 2 * THUMB_PAD
    LABEL_FONT = "tiny"
    EMPTY_TEXT = "No images found."

    def __init__(self, game_state, title, directory, images, on_confirm, *, current_path=None, leading_tile=None, tile_height=None):
        super().__init__(game_state, title)
        self.on_confirm = on_confirm
        self.current_path = current_path
        self.directory = directory
        self.images = images
        self.leading_tile = leading_tile
        self.tile_size = self.TILE_SIZE if tile_height is None else (self.TILE_SIZE[0], tile_height)
        self.thumbnail_size = (self.LABEL_MAX_WIDTH, self.tile_size[1] - 2 * self.THUMB_PAD - self.LABEL_HEIGHT)
        self._thumbnails = {}
        self._center_current_on_open = True
        self.refresh_ui()

    def select(self, rel_path):
        self.on_confirm(rel_path)
        self.exit_screen()

    def _thumbnail(self, rel_path):
        thumb = self._thumbnails.get(rel_path)
        if rel_path not in self._thumbnails:
            try:
                thumb = _load_thumbnail(os.path.join(self.directory, rel_path), *self.thumbnail_size)
            except (pygame.error, OSError):
                thumb = None
            self._thumbnails[rel_path] = thumb
        return thumb

    def refresh_ui(self):
        self.elements = [Button(self.panel_rect.x + 20, self.panel_rect.y + 20, "small", "red",
                                "Cancel", self.exit_screen, sound_kind="back")]

        tile_w, tile_h = self.tile_size
        cols = self.COLUMNS
        grid_x = self.panel_rect.centerx - self.GRID_WIDTH // 2
        grid_top = self.panel_rect.y + self.GRID_TOP

        first_image_slot = int(self.leading_tile is not None)
        total_slots = first_image_slot + len(self.images)
        rows = max(1, (total_slots + cols - 1) // cols)
        row_h = tile_h + self.TILE_GAP
        cull_top, cull_bottom = grid_top, self.panel_rect.bottom - 20
        view_h = cull_bottom - grid_top
        self.scroll.content_rect = pygame.Rect(self.panel_rect.x, cull_top, self.panel_rect.width,
                                               cull_bottom - cull_top)

        if self._center_current_on_open:
            self._center_current_on_open = False
            if self.current_path in self.images:
                row = (self.images.index(self.current_path) + first_image_slot) // cols
                desired = view_h // 2 - (row * row_h + tile_h // 2)
                self.scroll.value = max(min(0, view_h - rows * row_h), min(0, desired))

        font = fonts.get(self.LABEL_FONT)
        for row, y in self.layout_list_rows(rows, row_h, grid_top, view_h=view_h,
                                            cull_top=cull_top, cull_bottom=cull_bottom):
            for col in range(cols):
                idx = row * cols + col
                if idx >= total_slots:
                    break
                x = grid_x + col * (tile_w + self.TILE_GAP)
                if idx < first_image_slot:
                    self.leading_tile(x, y)
                    continue
                self._image_tile(self.images[idx - first_image_slot], x, y, font)

    def _image_tile(self, rel_path, x, y, font, *, label=None, color="blue", label_width=None):
        label = text_utils.fit_text(label or os.path.splitext(rel_path)[0], font, label_width or self.LABEL_MAX_WIDTH)
        btn = Button(x, y, self.tile_size, color, label,
                     lambda p=rel_path: self.select(p), image=self._thumbnail(rel_path),
                     show_text=True, layout="vertical", font_preset=self.LABEL_FONT, sound_kind="select_sub_category")
        btn.is_selected = (rel_path == self.current_path)
        return self.add_list_row(btn)

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def draw_body(self, surface):
        if not self.images:
            msg = fonts.get("normal").render(self.EMPTY_TEXT, True, c.UI_TEXT_LIGHT)
            surface.blit(msg, msg.get_rect(center=self.panel_rect.center))

    def draw_foreground(self, surface):
        self.draw_list_scrollbar(surface, self.panel_rect.right - 30, self.panel_rect.y + self.GRID_TOP,
                                 self.panel_rect.height - self.GRID_TOP - 20)


class CharacterSelectScreen(ImageSelectScreen):
    """Pick, import, or delete a character portrait for the menu."""

    EMPTY_TEXT = "No character portraits found."

    def __init__(self, game_state, current_path, on_confirm):
        super().__init__(game_state, "Select a Portrait", CHARACTERS_DIR, discover_character_images(), on_confirm,
                         current_path=current_path, leading_tile=self._add_tile)

    def add_custom_portrait(self):
        """Opens a file picker (starting in Downloads) and copies whatever
        image is chosen into assets/characters/custom/, then refreshes the
        grid so it shows up right away -- no trust warning, since unlike a
        mod import this can't run any code, it's just a picture. Only a
        portrait with the same file name asks before it is replaced."""
        file_exchange.import_character_portrait(self, on_success=self._on_custom_imported)

    def _on_custom_imported(self, rel_path):
        # A replaced portrait keeps its path, so drop the old thumbnail.
        self._thumbnails.pop(rel_path, None)
        self.images = discover_character_images()
        self.refresh_ui()

    def start_delete_custom(self, rel_path):
        dialogs.ask_yes_no("Delete Portrait", f"Delete '{_label_for(rel_path)}'? This cannot be undone.",
                           lambda confirmed: self.delete_custom(rel_path) if confirmed else None)

    def delete_custom(self, rel_path):
        path = os.path.join(CHARACTERS_DIR, rel_path)
        if os.path.exists(path):
            os.remove(path)
            sync_persisted_dir(os.path.join(CHARACTERS_DIR, CUSTOM_SUBDIR))
        # Deleting the portrait currently in use elsewhere would leave that
        # screen holding a path that no longer resolves on the next load --
        # fall back to the default rather than leaving a dangling reference.
        if self.current_path == rel_path:
            self.current_path = DEFAULT_PORTRAIT
            self.on_confirm(DEFAULT_PORTRAIT)
        self.images = discover_character_images()
        self.refresh_ui()

    def _add_tile(self, x, y):
        btn = Button(x, y, "character_portrait_tile", "green", "+ Add New",
                    self.add_custom_portrait, show_text=True, font_preset="small")
        self.add_list_row(btn)

    def _image_tile(self, rel_path, x, y, font):
        custom = is_custom_portrait(rel_path)
        delete_width = c.SIZES["tiny_square"][0]
        label_width = self.TILE_SIZE[0] - 2 * delete_width - self.THUMB_PAD if custom else None
        btn = super()._image_tile(rel_path, x, y, font, label=_label_for(rel_path), color="purple" if custom else "blue", label_width=label_width)
        if custom:
            # Sits flush in the tile's top-right corner, on top of it in both
            # z-order (appended after) and click priority (the tile's own
            # guard below refuses clicks landing inside the X's rect).
            del_btn = Button(btn.rect.right - delete_width, y, "tiny_square", "red", "X",
                             lambda p=rel_path: self.start_delete_custom(p))

            scroll_guard = self.scroll.guard
            def tile_guard(dbtn=del_btn, sg=scroll_guard):
                return not dbtn.rect.collidepoint(pygame.mouse.get_pos()) and sg()
            btn.click_guard = tile_guard

            self.add_list_row(del_btn)

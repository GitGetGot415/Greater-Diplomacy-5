"""List every factory in the player's country with its unit and building queues."""
import pygame
from data import queries
from data.number_utils import count_label
from screens.game import map_input
from ui import sound_effects
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.table_screen import TableColumn, TableScreen

# ==========================================
# LAYOUT
# ==========================================

FACTORY_WIDTH = 180
TILE_WIDTH = 100
UNITS_WIDTH = 450
BUILDINGS_WIDTH = 290
CELL_PADDING = 12

# A press that moves farther than this drags the list instead of clicking a row.
CLICK_MOVE_LIMIT = 5

QUEUE_COLUMNS = (("unit_queue", "Unit Queue", UNITS_WIDTH), ("building_queue", "Building Queue", BUILDINGS_WIDTH))


def factory_table_rows(map_screen):
    """Build one row per factory, with empty queues at the top."""
    world = map_screen.world
    library = queries.get_unit_library(map_screen)
    rows = []
    for factory in queries.get_factories(map_screen.session.player_country, world.map_data):
        province = factory["province"]
        paused = queries.is_province_in_active_combat(province, world.nation_data)
        row = factory | {"tile": province["id"]}
        for queue, _label, width in QUEUE_COLUMNS:
            orders = province.get(queue, ())
            row[queue] = queue_label(orders, paused, library, width - CELL_PADDING)
            row[f"{queue}_sort"] = (True, paused, orders[0]["turns_remaining"]) if orders else (False,)
        rows.append(row)
    rows.sort(key=lambda row: [row[f"{queue}_sort"] for queue, _label, _width in QUEUE_COLUMNS])
    return rows


def queue_label(orders, paused, unit_library, width):
    """Name the order in progress and count the ones waiting behind it. Only the name is shortened to fit."""
    if not orders:
        return "Empty"
    current = orders[0]
    name = (queries.get_unit_display_name(current["unit_type"], unit_library) if "unit_type" in current
            else current["item_name"])
    ready = "Paused (combat)" if paused else count_label(current["turns_remaining"], "turn")
    waiting = f", +{len(orders) - 1} more" if len(orders) > 1 else ""
    status = f" - {ready}{waiting}"
    font = fonts.get("small")
    return text_utils.fit_text(name, font, width - font.size(status)[0]) + status


class Production_Queues_Screen(TableScreen):
    def __init__(self, map_screen):
        self.press_position = None
        super().__init__(map_screen, "Production Queues", [
            TableColumn("name", "Factory", FACTORY_WIDTH, align="left", sort_key=lambda row: row["level"]),
            TableColumn("tile", "Tile", TILE_WIDTH),
            *(TableColumn(queue, label, width, align="left", sort_key=lambda row, queue=queue: row[f"{queue}_sort"])
              for queue, label, width in QUEUE_COLUMNS),
        ], factory_table_rows(map_screen), empty_message="You have no factories.", on_row_click=self.show_tile)

    def additional_events(self, event):
        # Rows act on release, so a drag scrolls the list instead of leaving the screen.
        self.handle_list_scroll(event, content=True)
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.press_position = event.pos
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1 and self.press_position is not None:
            moved = max(abs(event.pos[axis] - self.press_position[axis]) for axis in (0, 1))
            self.press_position = None
            if moved <= CLICK_MOVE_LIMIT:
                self.click_row(event.pos)

    def click_row(self, position):
        # A row half-scrolled under the header is drawn clipped, so check the visible region too.
        clip = self.scroll.content_rect
        if clip is None or not clip.collidepoint(position):
            return
        row = next((row for rect, row in self.row_hitboxes if rect.collidepoint(position)), None)
        if row is not None:
            self.on_row_click(row)

    def show_tile(self, row):
        """Close the table and select the factory's province on the map."""
        self.exit_screen()
        map_input.select_province(self.map_screen, row["province"])
        sound_effects.play_ui_sound("click_province")

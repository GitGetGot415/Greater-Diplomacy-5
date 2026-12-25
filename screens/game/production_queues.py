"""List every unit and building order in the player's provinces."""
import pygame
import data.constants as c
from data import queries
from data.number_utils import count_label
from screens.game import map_input, recruit_ui
from ui import sound_effects
from ui.rendering.font_manager import fonts
from ui.widgets.table_screen import TableColumn, TableScreen
from ui.widgets.ui_elements import Button

# ==========================================
# LAYOUT
# ==========================================

ORDER_WIDTH = 380
TYPE_WIDTH = 130
TILE_WIDTH = 120
POSITION_WIDTH = 130
READY_WIDTH = 200
CANCEL_WIDTH = 60

FILTER_Y = 65
FILTER_SIZE = (130, 28)
FILTER_GAP = 10

# A press that moves farther than this drags the list instead of clicking a row.
CLICK_MOVE_LIMIT = 5

FILTERS = ((None, "All"), ("unit_queue", "Units"), ("building_queue", "Buildings"))
TYPE_LABELS = {"unit_queue": "Unit", "building_queue": "Building"}


def queue_table_rows(map_screen):
    """Build display rows, with the orders that finish first at the top."""
    world = map_screen.world
    library = queries.get_unit_library(map_screen)
    rows = []
    for entry in queries.get_queued_production(map_screen.session.player_country, world.map_data, world.nation_data):
        item = entry["item"]
        name = (queries.get_unit_display_name(item["unit_type"], library) if entry["queue"] == "unit_queue"
                else item["item_name"])
        rows.append(entry | {
            "name": name, "type": TYPE_LABELS[entry["queue"]], "tile": entry["province"]["id"],
            "ready": "Paused (combat)" if entry["paused"] else count_label(entry["turns"], "turn")})
    rows.sort(key=ready_sort_key)
    return rows


def ready_sort_key(row):
    return row["paused"], row["turns"]


class Production_Queues_Screen(TableScreen):
    HEADER_Y = 108
    ROW_TOP = 150

    def __init__(self, map_screen):
        self.queue_filter = None
        self.press_position = None
        box_size = recruit_ui.CANCEL_BOX_SIZE
        cancel_box = pygame.Surface((box_size, box_size))
        recruit_ui.draw_cancel_box(cancel_box, fonts.get("button"), 0, 0)
        self.all_rows = queue_table_rows(map_screen)
        super().__init__(map_screen, "Production Queues", [
            TableColumn("name", "Order", ORDER_WIDTH, align="left"),
            TableColumn("type", "Type", TYPE_WIDTH),
            TableColumn("tile", "Tile", TILE_WIDTH),
            TableColumn("position", "Position", POSITION_WIDTH),
            TableColumn("ready", "Ready In", READY_WIDTH, sort_key=ready_sort_key),
            TableColumn("cancel", "", CANCEL_WIDTH, render=lambda _row: cancel_box),
        ], list(self.all_rows), empty_message="Nothing is in production.", on_row_click=self.show_tile)

    def refresh_ui(self):
        super().refresh_ui()
        # The cancel column comes last and has nothing to sort by.
        self.elements.pop()
        x = (c.SCREEN_WIDTH - len(FILTERS) * FILTER_SIZE[0] - (len(FILTERS) - 1) * FILTER_GAP) // 2
        for queue, label in FILTERS:
            color = "orange" if self.queue_filter == queue else "blue"
            self.elements.append(Button(x, FILTER_Y, FILTER_SIZE, color, label,
                                        lambda value=queue: self.set_filter(value), font_preset="button_small"))
            x += FILTER_SIZE[0] + FILTER_GAP

    def set_filter(self, queue):
        if self.queue_filter == queue:
            return
        self.queue_filter = queue
        self.rows = [row for row in self.all_rows if queue in (None, row["queue"])]
        self.row_hitboxes = []
        self.scroll.value = 0
        self.scroll.limit = 0
        self.sort_reverse.clear()
        self.refresh_ui()

    def reload_rows(self):
        """Read the queues again after a cancellation and keep the displayed order."""
        self.all_rows = queue_table_rows(self.map_screen)
        current = {id(row["item"]): row for row in self.all_rows}
        self.rows = [current[id(row["item"])] for row in self.rows if id(row["item"]) in current]
        self.row_hitboxes = []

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
        if not self.rows or clip is None or not clip.collidepoint(position):
            return
        for rect, row in self.row_hitboxes:
            if not rect.collidepoint(position):
                continue
            cancel_cell = pygame.Rect(rect.right - CANCEL_WIDTH, rect.y, CANCEL_WIDTH, rect.height)
            if not cancel_cell.collidepoint(position):
                self.on_row_click(row)
            elif cancel_cell.inflate(recruit_ui.CANCEL_BOX_SIZE - CANCEL_WIDTH, 0).collidepoint(position):
                sound_effects.play_ui_sound("click")
                recruit_ui.cancel_order(self.map_screen, row["province"], row["queue"], row["item"], self.reload_rows)
            return

    def show_tile(self, row):
        """Close the table and select the order's province on the map."""
        self.exit_screen()
        map_input.select_province(self.map_screen, row["province"])
        sound_effects.play_ui_sound("click_province")

    def draw(self, surface):
        super().draw(surface)
        self.draw_feedback(surface)

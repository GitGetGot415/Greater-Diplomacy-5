"""List every unit and building order in the player's provinces, and every factory."""
import pygame
import data.constants as c
from data import queries
from data.number_utils import count_label
from screens.game import map_input, recruit_ui
from ui import sound_effects
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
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

# The Factories view fills the same total width, so the table does not move.
FACTORY_WIDTH = 180
FACTORY_TILE_WIDTH = 100
FACTORY_BUILDINGS_WIDTH = 290
FACTORY_UNITS_WIDTH = (ORDER_WIDTH + TYPE_WIDTH + TILE_WIDTH + POSITION_WIDTH + READY_WIDTH + CANCEL_WIDTH
                       - FACTORY_WIDTH - FACTORY_TILE_WIDTH - FACTORY_BUILDINGS_WIDTH)
CELL_PADDING = 12

FILTER_Y = 65
FILTER_SIZE = (130, 28)
FILTER_GAP = 10

# A press that moves farther than this drags the list instead of clicking a row.
CLICK_MOVE_LIMIT = 5

FACTORIES_VIEW = "factories"
VIEWS = ((None, "All"), ("unit_queue", "Units"), ("building_queue", "Buildings"), (FACTORIES_VIEW, "Factories"))
TYPE_LABELS = {"unit_queue": "Unit", "building_queue": "Building"}
FACTORY_QUEUE_WIDTHS = {"unit_queue": FACTORY_UNITS_WIDTH, "building_queue": FACTORY_BUILDINGS_WIDTH}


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


def factory_table_rows(map_screen, order_rows):
    """Build one row per factory from the prepared order rows, with empty queues at the top."""
    queued = {}
    for row in order_rows:
        queued.setdefault((id(row["province"]), row["queue"]), []).append(row)
    rows = []
    for factory in queries.get_factories(map_screen.session.player_country, map_screen.world.map_data):
        province = factory["province"]
        row = factory | {"tile": province["id"]}
        for queue, width in FACTORY_QUEUE_WIDTHS.items():
            row[queue] = queued.get((id(province), queue), [])
            row[f"{queue}_label"] = queue_label(row[queue], width - CELL_PADDING)
        rows.append(row)
    rows.sort(key=lambda row: [queue_sort_key(row[queue]) for queue in TYPE_LABELS])
    return rows


def queue_sort_key(orders):
    return (True, *ready_sort_key(orders[0])) if orders else (False,)


def queue_label(orders, width):
    """Name the order in progress and count the ones waiting behind it. Only the name is shortened to fit."""
    if not orders:
        return "Empty"
    waiting = f", +{len(orders) - 1} more" if len(orders) > 1 else ""
    status = f" - {orders[0]['ready']}{waiting}"
    font = fonts.get("small")
    return text_utils.fit_text(orders[0]["name"], font, width - font.size(status)[0]) + status


class Production_Queues_Screen(TableScreen):
    HEADER_Y = 108
    ROW_TOP = 150

    def __init__(self, map_screen):
        self.view = None
        self.press_position = None
        box_size = recruit_ui.CANCEL_BOX_SIZE
        cancel_box = pygame.Surface((box_size, box_size))
        recruit_ui.draw_cancel_box(cancel_box, fonts.get("button"), 0, 0)
        self.all_rows = queue_table_rows(map_screen)
        self.order_columns = [
            TableColumn("name", "Order", ORDER_WIDTH, align="left"),
            TableColumn("type", "Type", TYPE_WIDTH),
            TableColumn("tile", "Tile", TILE_WIDTH),
            TableColumn("position", "Position", POSITION_WIDTH),
            TableColumn("ready", "Ready In", READY_WIDTH, sort_key=ready_sort_key),
            TableColumn("cancel", "", CANCEL_WIDTH, render=lambda _row: cancel_box),
        ]
        self.factory_columns = [
            TableColumn("name", "Factory", FACTORY_WIDTH, align="left", sort_key=lambda row: row["level"]),
            TableColumn("tile", "Tile", FACTORY_TILE_WIDTH),
            *(TableColumn(f"{queue}_label", f"{label} Queue", FACTORY_QUEUE_WIDTHS[queue], align="left",
                          sort_key=lambda row, queue=queue: queue_sort_key(row[queue]))
              for queue, label in TYPE_LABELS.items()),
        ]
        super().__init__(map_screen, "Production Queues", self.order_columns, list(self.all_rows),
                         empty_message="Nothing is in production.", on_row_click=self.show_tile)

    def refresh_ui(self):
        super().refresh_ui()
        if self.view != FACTORIES_VIEW:
            # The cancel column comes last and has nothing to sort by.
            self.elements.pop()
        x = (c.SCREEN_WIDTH - len(VIEWS) * FILTER_SIZE[0] - (len(VIEWS) - 1) * FILTER_GAP) // 2
        for view, label in VIEWS:
            color = "orange" if self.view == view else "blue"
            self.elements.append(Button(x, FILTER_Y, FILTER_SIZE, color, label,
                                        lambda value=view: self.set_view(value), font_preset="button_small"))
            x += FILTER_SIZE[0] + FILTER_GAP

    def set_view(self, view):
        if self.view == view:
            return
        self.view = view
        if view == FACTORIES_VIEW:
            self.columns = self.factory_columns
            self.rows = factory_table_rows(self.map_screen, self.all_rows)
            self.empty_message = "You have no factories."
        else:
            self.columns = self.order_columns
            self.rows = [row for row in self.all_rows if view in (None, row["queue"])]
            self.empty_message = "Nothing is in production."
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
            if self.view == FACTORIES_VIEW or not cancel_cell.collidepoint(position):
                self.on_row_click(row)
            elif cancel_cell.inflate(recruit_ui.CANCEL_BOX_SIZE - CANCEL_WIDTH, 0).collidepoint(position):
                sound_effects.play_ui_sound("click")
                recruit_ui.cancel_order(self.map_screen, row["province"], row["queue"], row["item"], self.reload_rows)
            return

    def show_tile(self, row):
        """Close the table and select the row's province on the map."""
        self.exit_screen()
        map_input.select_province(self.map_screen, row["province"])
        sound_effects.play_ui_sound("click_province")

    def draw(self, surface):
        super().draw(surface)
        self.draw_feedback(surface)

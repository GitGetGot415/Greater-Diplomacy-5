"""The national focus board for players and spectators."""

import pygame

import data.constants as c
from data import queries
from map_logic import focus_rules, focus_trees
from ui.dialogs import pickers
from ui.navigation.screen import Screen
from ui.rendering.font_manager import fonts
from ui.widgets import ui_elements
from ui.widgets.text_utils import wrap_text


MARGIN = 22
GAP = 18
BOARD_TOP = 106
DETAIL_WIDTH = 345
NODE_SIZE = (164, 54)
NODE_STEP = (196, 96)
BOARD_COLOR = (30, 36, 53)
DETAIL_COLOR = (40, 47, 64)
LINK_COLOR = (127, 145, 161)
LINK_ARROW_LENGTH = 10
LINK_ARROW_HALF_WIDTH = 5
STATUS = {
    "available": ("Available", "blue"),
    "queued": ("Selected", "orange"),
    "active": ("In Progress", "orange"),
    "completed": ("Complete", "green"),
    "locked": ("Locked", "grey"),
}


def _draw_prerequisite(surface, prerequisite, focus):
    """Connect the facing edges, with an arrow pointing into the unlocked focus."""
    if prerequisite.bottom < focus.top or focus.bottom < prerequisite.top:
        if prerequisite.centery < focus.centery:
            start, end = prerequisite.midbottom, focus.midtop
        else:
            start, end = prerequisite.midtop, focus.midbottom
        middle = (start[1] + end[1]) // 2
        bends = ((start[0], middle), (end[0], middle))
    elif prerequisite.right < focus.left or focus.right < prerequisite.left:
        if prerequisite.centerx < focus.centerx:
            start, end = prerequisite.midright, focus.midleft
        else:
            start, end = prerequisite.midleft, focus.midright
        middle = (start[0] + end[0]) // 2
        bends = ((middle, start[1]), (middle, end[1]))
    else:
        return  # Nodes can overlap while the editor moves them.

    pygame.draw.lines(surface, LINK_COLOR, False, (start, *bends, end), 2)
    direction = pygame.Vector2(end) - bends[-1]
    if direction.length_squared() > LINK_ARROW_LENGTH ** 2:
        direction.normalize_ip()
        tip = pygame.Vector2(end) - direction
        base = tip - direction * LINK_ARROW_LENGTH
        wing = pygame.Vector2(-direction.y, direction.x) * LINK_ARROW_HALF_WIDTH
        pygame.draw.polygon(surface, LINK_COLOR, (tip, base + wing, base - wing))


def open_focus_tree(map_screen):
    if map_screen.session.is_editor:
        if queries.can_bulk_edit_map(map_screen):
            map_screen.change_state("FOCUS_TREE_EDITOR")
        return
    if not focus_trees.enabled(map_screen.world):
        return
    if map_screen.session.player_country == "Spectator":
        country_ids = queries.get_living_nations(map_screen.world.map_data)
        items = queries.country_picker_items(sorted(country_ids), map_screen.world.nation_data)
        items = [item for item in items if focus_trees.tree_for(map_screen.world, item[1])]
        if items:
            pickers.open_listbox_selector(map_screen, "Focus Trees", "Select Country", items,
                                          lambda country: _open_country_tree(map_screen, country))
    else:
        _open_country_tree(map_screen, map_screen.session.player_country)


def _open_country_tree(map_screen, country_id):
    map_screen.viewing_focus_country = country_id
    map_screen.change_state("FOCUS_TREE")


class FocusTreeScreen(Screen):
    back_state = "MAP"
    bg_color = (20, 24, 39)

    def on_enter(self, app, previous):
        map_screen = app.states["MAP"]
        self.open_board(map_screen, map_screen.viewing_focus_country or map_screen.session.player_country)

    def open_board(self, map_screen, country_id):
        self.map_screen = map_screen
        self.country_id = country_id
        self.done = False
        self.next_state = None
        self.selected = None
        self.pan_x.value = self.pan_y.value = 0
        self.details_scroll.value = 0
        self.refresh_ui()

    @property
    def pan_x(self):
        return self.scroll_state("board_x", "x")

    @property
    def pan_y(self):
        return self.scroll_state("board_y")

    @property
    def details_scroll(self):
        return self.scroll_state("details")

    def get_title(self):
        return f"{queries.get_country_display_name(self.country_id, self.map_screen.world.nation_data)} Focus Tree"

    def can_select(self):
        session = self.map_screen.session
        return (focus_trees.enabled(self.map_screen.world) and self.country_id == session.player_country
                and not session.tactical_mode and not session.is_editor
                and not session.ai_is_thinking and not session.selection_mode and queries.realtime_turn_open(self.map_screen))

    def board_data(self):
        world = self.map_screen.world
        session = self.map_screen.session
        private = session.is_networked and session.player_country != self.country_id
        return (focus_trees.tree_for(world, self.country_id),
                {} if private else focus_trees.progress_for(world, self.country_id), not private)

    def refresh_ui(self):
        self.tree, self.progress, show_status = self.board_data()
        self.elements = [ui_elements.make_back_button(self.exit_screen, style="map")]
        self.board = pygame.Rect(MARGIN, BOARD_TOP, c.SCREEN_WIDTH - 2 * MARGIN - DETAIL_WIDTH - GAP,
                                 c.SCREEN_HEIGHT - BOARD_TOP - MARGIN)
        self.details = pygame.Rect(self.board.right + GAP, self.board.top, DETAIL_WIDTH, self.board.height)
        self.details_scroll.content_rect = self.details.inflate(-2 * GAP, -2 * GAP - 50).move(0, -25)
        self.pan_x.content_rect = self.pan_y.content_rect = self.board
        self.positions = {key: node.get("position", [index % 3, index // 3])
                          for index, (key, node) in enumerate(self.tree.items())}
        self._set_board_bounds()
        world = self.map_screen.world
        self.states = {key: focus_trees.node_status(self.tree, self.progress, key, world=world, country_id=self.country_id)
                       if show_status else ("hidden", "")
                       for key in self.tree}
        if self.selected not in self.tree:
            self.selected = self.progress.get("active") or self.progress.get("queued")
        if self.selected not in self.tree:
            self.selected = next(iter(self.tree), None)
        self._node_buttons()
        self._detail_panel()

    def _set_board_bounds(self):
        self.board_origin = tuple(min(0, min((xy[axis] for xy in self.positions.values()), default=0)) for axis in (0, 1))
        for axis, scroll in enumerate((self.pan_x, self.pan_y)):
            max_pos = max((xy[axis] for xy in self.positions.values()), default=0)
            span = (max_pos - self.board_origin[axis]) * NODE_STEP[axis] + NODE_SIZE[axis] + 2 * GAP
            scroll.limit = min(0, self.board.size[axis] - span)
            scroll.value = max(scroll.limit, min(0, scroll.value))

    def _node_buttons(self):
        self.nodes = {}
        for node_id, node in self.tree.items():
            state, _ = self.states[node_id]
            status, color = STATUS.get(state, ("", "blue"))
            label = f"{node['name']}\n{status}" if status else node["name"]
            button = ui_elements.Button(0, 0, NODE_SIZE, color, label,
                                        lambda key=node_id: self.select(key), font_preset="small")
            button.fit_text = True
            button.is_selected = node_id == self.selected
            button.click_guard = self.content_hover_guard(self.pan_x)
            self.nodes[node_id] = button
            self.elements.append(button)
        self._position_nodes()

    def _position_nodes(self):
        for node_id, button in self.nodes.items():
            x, y = self.positions[node_id]
            button.rect.topleft = (
                self.board.x + GAP + (x - self.board_origin[0]) * NODE_STEP[0] + self.pan_x.value,
                self.board.y + GAP + (y - self.board_origin[1]) * NODE_STEP[1] + self.pan_y.value,
            )

    def select(self, node_id):
        self.selected = node_id
        self.details_scroll.value = 0
        self.refresh_ui()

    def _detail_panel(self):
        self.detail_lines = []
        if self.selected is None:
            return
        node = self.tree[self.selected]
        state, reason = self.states[self.selected]
        parts = [node["name"], node.get("description", ""), f"Duration: {node['turns']} turns"]
        if state == "active":
            parts.append(f"Turns remaining: {self.progress['turns_remaining']}")
        requires_any = focus_trees.prerequisite_mode(node) == "any"
        separator = " or " if requires_any else ", "
        requirements = separator.join(self.tree[key]["name"] for key in node.get("prerequisites", []))
        excluded = ", ".join(self.tree[key]["name"] for key in focus_trees.exclusive_nodes(self.tree, self.selected))
        rewards = ", ".join(f"+{amount:,} {resource.title()}" for resource, amount in node.get("rewards", {}).items())
        if requirements:
            parts.append(f"Prerequisites: {requirements}")
        if excluded:
            parts.append(f"Mutually exclusive: {excluded}")
        if rewards:
            parts.append(f"Reward: {rewards}")
        world = self.map_screen.world
        parts.extend(f"Requires: {focus_rules.describe(world, entry, focus_rules.CONDITIONS)}" for entry in node.get("conditions", []))
        parts.extend(f"Reward: {focus_rules.describe(world, entry, focus_rules.REWARDS)}" for entry in node.get("effects", []))
        parts.extend(f"Skipped: {message}" for message in self.progress.get("skipped_rewards", {}).get(self.selected, []))
        if reason:
            parts.append(reason)
        font = fonts.get("normal")
        self.detail_lines = [font.render(line, True, c.UI_TEXT_BRIGHT) for part in parts if part
                             for line in wrap_text(part, font, self.details_scroll.content_rect.width - GAP)]
        self.detail_line_height = font.get_linesize() + 4
        self.details_scroll.limit = min(0, self.details_scroll.content_rect.height - len(self.detail_lines) * self.detail_line_height)
        self.details_scroll.value = max(self.details_scroll.limit, self.details_scroll.value)
        if self.can_select():
            undo = state == "queued"
            button = ui_elements.Button(self.details.x + GAP, self.details.bottom - 50, (155, 34),
                                        "orange" if undo else "blue", "Undo Selection" if undo else "Start Focus",
                                        self.change_focus)
            button.disabled = state not in ("available", "queued")
            self.elements.append(button)

    def change_focus(self):
        if not self.can_select():
            return
        world = self.map_screen.world
        if self.selected == focus_trees.progress_for(world, self.country_id).get("queued"):
            focus_trees.undo_selection(world, self.country_id)
        else:
            try:
                focus_trees.queue_focus(world, self.country_id, self.selected)
            except ValueError as error:
                self.map_screen.show_feedback(str(error))
        self.refresh_ui()

    def additional_events(self, event):
        if event.type == pygame.MOUSEWHEEL:
            pointer = pygame.mouse.get_pos()
            if self.details_scroll.content_rect.collidepoint(pointer):
                self.scroll_by(event, self.details_scroll)
            elif self.board.collidepoint(pointer):
                self.pan_y.scroll_by(event.y * self.scroll_speed)
                self.pan_x.scroll_by(-event.x * self.scroll_speed)
                self._position_nodes()
        moved_x = self.handle_content_drag(event, self.pan_x, refresh=False)
        moved_y = self.handle_content_drag(event, self.pan_y, refresh=False)
        if moved_x or moved_y:
            self._position_nodes()

    def board_heading(self):
        subject = self.map_screen.world.nation_data.get(self.country_id, {})
        source = "Country Tree" if subject.get("focus_tree") else "Default Tree"
        active = self.tree.get(self.progress.get("active"))
        if active:
            remaining = self.progress["turns_remaining"]
            source += f"  •  {active['name']}  •  {remaining} turn{'s' if remaining != 1 else ''} left"
        return source

    def additional_draw(self, surface):
        ui_elements.draw_pixel_panel(surface, self.board, BOARD_COLOR, gradient_strength=0.35, recessed=True)
        ui_elements.draw_pixel_panel(surface, self.details, DETAIL_COLOR, gradient_strength=0.35)
        heading = self.board_heading()
        if heading:
            label = fonts.get("normal").render(heading, True, c.UI_TEXT_BRIGHT)
            surface.blit(label, (self.board.x, self.board.y - 30))
        old_clip = surface.get_clip()
        surface.set_clip(old_clip.clip(self.board))
        for node_id, node in self.tree.items():
            focus = self.nodes[node_id].rect
            for parent_id in node.get("prerequisites", []):
                _draw_prerequisite(surface, self.nodes[parent_id].rect, focus)
        for button in self.nodes.values():
            button.draw(surface)
        surface.set_clip(old_clip.clip(self.details_scroll.content_rect))
        x, y = self.details_scroll.content_rect.topleft
        for index, line in enumerate(self.detail_lines):
            surface.blit(line, (x, y + self.details_scroll.value + index * self.detail_line_height))
        surface.set_clip(old_clip)

    def draw_elements(self, surface):
        nodes = set(self.nodes.values())
        for element in self.elements:
            if element not in nodes:
                element.draw(surface)

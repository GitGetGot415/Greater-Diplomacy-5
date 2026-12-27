"""The national focus board for players and spectators."""

from dataclasses import dataclass, field
from functools import cache
from itertools import product

import pygame

import data.constants as c
from data import queries
from map_logic import focus_rules, focus_trees
from ui.dialogs import pickers
from ui.navigation import screen_runner
from ui.navigation.screen import Screen
from ui.rendering.font_manager import fonts
from ui.widgets import ui_elements
from ui.widgets.text_utils import render_inline_text, wrap_text
from data.number_utils import count_label


MARGIN = 22
GAP = 18
BOARD_TOP = 106
DETAIL_WIDTH = 345
DETAIL_LINE_GAP = 4
DETAIL_BLOCK_GAP = 8
DETAIL_SECTION_GAP = 10
DETAIL_INDENT = 10
DETAIL_SCROLLBAR_WIDTH = 15
DETAIL_SCROLLBAR_MARGIN = 8
DETAIL_DIVIDER_COLOR = (75, 86, 110)
DETAIL_WARNING_COLOR = c.UI_COLORS["pink"][1]
NODE_SIZE = (164, 54)
NODE_STEP = (196, 96)
BOARD_COLOR = (30, 36, 53)
DETAIL_COLOR = (40, 47, 64)
LINK_COLOR = (127, 145, 161)
LINK_ARROW_LENGTH = 10
LINK_ARROW_HALF_WIDTH = 5
LINK_DASH = (4, 4)  # Dash and gap of a "Require Any" prerequisite's dotted line.
LINK_TRACK_STEP = 8
LINK_VERTICAL_TRACK_LIFT = 10
LINK_CROSSING_GAP = 4  # Half the gap in the interrupted line.
EXCLUSIVE_ARROW_COLOR = c.COLOR_SUCCESS_GREEN
EXCLUSIVE_MARK_COLOR = c.UI_COLORS["red"][1]
EXCLUSIVE_MARK_RADIUS = 8  # The "!" sits on a disc of the board's color that cuts the link.
EXCLUSIVE_MARK_GAP = 10  # From the middle of the link to the base of each middle arrow.
STATUS = {
    "available": ("Available", "blue"),
    "queued": ("Selected", "orange"),
    "active": ("In Progress", "orange"),
    "completed": ("Complete", "green"),
    "locked": ("Locked", "grey"),
}
STATUS_TEXT_COLORS = {
    "available": c.UI_ACCENT_BLUE,
    "queued": c.UI_COLORS["orange"][1],
    "active": c.COLOR_GOLD_HIGHLIGHT,
    "completed": c.COLOR_SUCCESS_GREEN,
    "locked": c.UI_TEXT_MUTED,
}


def _draw_arrow(surface, color, tip, direction):
    """An arrowhead with its tip at `tip`, pointing along the unit vector `direction`."""
    tip = pygame.Vector2(tip)
    base = tip - direction * LINK_ARROW_LENGTH
    wing = pygame.Vector2(-direction.y, direction.x) * LINK_ARROW_HALF_WIDTH
    pygame.draw.polygon(surface, color, (tip, base + wing, base - wing))


def _facing_edges(first, second):
    """The middles of two nodes' facing edges, or None while they overlap."""
    if first.right < second.left:
        return first.midright, second.midleft
    if second.right < first.left:
        return first.midleft, second.midright
    if first.bottom < second.top:
        return first.midbottom, second.midtop
    if second.bottom < first.top:
        return first.midtop, second.midbottom
    return None


def _draw_exclusive(surface, first, second, first_chosen, second_chosen):
    """Link two mutually exclusive focuses with arrows into both and a "!" between, as HoI4
    does. Once one is chosen only the arrow into it is left."""
    edges = _facing_edges(first, second)
    if edges is None:
        return
    start, end = (pygame.Vector2(point) for point in edges)
    length = start.distance_to(end)
    if length <= 2 * LINK_ARROW_LENGTH:
        return
    direction = (end - start).normalize()
    pygame.draw.line(surface, LINK_COLOR, start, end, 2)
    undecided = not first_chosen and not second_chosen
    if first_chosen or undecided:
        _draw_arrow(surface, EXCLUSIVE_ARROW_COLOR, start + direction, -direction)
    if second_chosen or undecided:
        _draw_arrow(surface, EXCLUSIVE_ARROW_COLOR, end - direction, direction)
    # Between the end arrows, as room allows: the "!", then an arrow out to each side of it.
    reach = EXCLUSIVE_MARK_GAP + LINK_ARROW_LENGTH
    middle = (start + end) / 2
    if undecided and length >= 2 * (LINK_ARROW_LENGTH + reach):
        _draw_arrow(surface, EXCLUSIVE_ARROW_COLOR, middle - direction * reach, -direction)
        _draw_arrow(surface, EXCLUSIVE_ARROW_COLOR, middle + direction * reach, direction)
    if undecided and length >= 2 * (LINK_ARROW_LENGTH + EXCLUSIVE_MARK_RADIUS):
        pygame.draw.circle(surface, BOARD_COLOR, middle, EXCLUSIVE_MARK_RADIUS)
        mark = fonts.get_size(18, bold=True).render("!", True, EXCLUSIVE_MARK_COLOR)
        surface.blit(mark, mark.get_rect(center=middle))


@dataclass(frozen=True)
class _LinkSegment:
    axis: int
    track: int
    low: int
    high: int

    def point(self, position):
        return (self.track, position) if self.axis else (position, self.track)

    def contains(self, point):
        return point[1 - self.axis] == self.track and self.low <= point[self.axis] <= self.high


@dataclass
class _PrerequisiteLink:
    parent_id: str
    focus_id: str
    any_of: bool
    path: tuple
    segments: tuple
    gaps: dict = field(default_factory=dict)


def _prerequisite_paths(parent, focus, lanes, detour_bounds):
    """Leave the bottom downward and enter the top downward, even for a focus in a higher row."""
    start_x, start_y = parent.midbottom
    end_x, end_y = focus.midtop
    first_track = start_y + LINK_TRACK_STEP
    last_track = end_y - LINK_ARROW_LENGTH - 2
    preferred = (start_y + end_y) // 2 - LINK_VERTICAL_TRACK_LIFT
    tracks = (preferred, preferred - LINK_TRACK_STEP, preferred + LINK_TRACK_STEP, first_track, last_track)

    if first_track <= last_track:
        if start_x == end_x:
            yield ((start_x, start_y), (end_x, end_y))
        else:
            for track in dict.fromkeys(tracks):
                if first_track <= track <= last_track:
                    yield ((start_x, start_y), (start_x, track), (end_x, track), (end_x, end_y))

    # A detour uses the row gaps at both ends and a vertical lane between columns.
    lower, upper = sorted((start_x, end_x))
    nearby_lanes = sorted(lanes, key=lambda x: (max(lower - x, x - upper, 0), abs(2 * x - lower - upper), x))
    shifts = (0, LINK_TRACK_STEP, 2 * LINK_TRACK_STEP, LINK_TRACK_STEP // 2)
    top, bottom = detour_bounds
    exits = [first_track + shift for shift in shifts if first_track + shift <= bottom]
    entries = [last_track - shift for shift in shifts if last_track - shift >= top]
    detour_tracks = [(leave, enter) for leave, enter in product(exits, entries) if start_y >= end_y or leave < enter]
    for lane in nearby_lanes:
        for leave, enter in detour_tracks:
            yield ((start_x, start_y), (start_x, leave), (lane, leave), (lane, enter), (end_x, enter), (end_x, end_y))


def _link_segments(path):
    segments = []
    for start, end in zip(path, path[1:]):
        if start != end:
            axis = int(start[0] == end[0])
            low, high = sorted((start[axis], end[axis]))
            segments.append(_LinkSegment(axis, start[1 - axis], low, high))
    return tuple(segments)


def _link_crossing(first, second, shared_endpoint):
    if first.axis == second.axis:
        return None
    point = first.point(second.track)
    if not first.contains(point) or not second.contains(point):
        return None
    if shared_endpoint and any(point[piece.axis] in (piece.low, piece.high) for piece in (first, second)):
        return None  # Keep junctions on paths that share a focus edge.
    return point


def _segment_cost(segment, earlier_segments, obstacles):
    start, end = segment.point(segment.low), segment.point(segment.high)
    blocked = sum(bool(rect.clipline(start, end)) for rect in obstacles)
    overlaps = crossings = 0
    for other, shared_endpoint, same_style in earlier_segments:
        if segment.axis == other.axis:
            # Solid and dotted branches can share the vertical stem at a focus edge.
            may_share_track = shared_endpoint and (same_style or segment.axis == 1)
            if (not may_share_track and abs(segment.track - other.track) < LINK_TRACK_STEP
                    and max(segment.low, other.low) <= min(segment.high, other.high)):
                overlaps += 1
        elif _link_crossing(segment, other, shared_endpoint) is not None:
            crossings += 1
    return blocked, overlaps, crossings


def _mark_link_crossings(link, other, shared_endpoint):
    def gap_preference(segment, point):
        position = point[segment.axis]
        room = min(position - segment.low, segment.high - position)
        # Prefer a break on a straight segment. If both are straight, break the horizontal one.
        return (room < LINK_CROSSING_GAP, segment.axis)

    for segment in link.segments:
        for previous in other.segments:
            point = _link_crossing(segment, previous, shared_endpoint)
            if point is None:
                continue
            cut = min(((link, segment), (other, previous)), key=lambda pair: gap_preference(pair[1], point))[0]
            for piece in cut.segments:
                if piece.contains(point):
                    cut.gaps.setdefault(piece, set()).add(point[piece.axis])


def _route_prerequisites(tree, rects):
    """Route every prerequisite link around other focuses, given each focus's board rect."""
    connections = []
    for focus_id, node in tree.items():
        prerequisites = node.get("prerequisites", [])
        any_of = focus_trees.prerequisite_mode(node) == "any" and len(prerequisites) > 1
        connections.extend((parent_id, focus_id, any_of) for parent_id in prerequisites)
    if not connections:
        return []

    def branches_across_row(connection):
        parent_id, focus_id, _ = connection
        parent, focus = rects[parent_id], rects[focus_id]
        return parent.centerx != focus.centerx and focus.top - parent.top == NODE_STEP[1]

    # Give the upper track to the outgoing branch where it meets an incoming turn.
    departure_columns = {(rects[parent_id].centerx, rects[focus_id].top)
                         for parent_id, focus_id, any_of in connections if branches_across_row((parent_id, focus_id, any_of))}
    connections.sort(key=lambda connection: branches_across_row(connection) and rects[connection[1]].midtop in departure_columns)

    lanes = {x for rect in rects.values() for x in (rect.left - LINK_TRACK_STEP, rect.right + LINK_TRACK_STEP)}
    detour_bounds = (min(0, min(rect.top for rect in rects.values())) - GAP + 2,
                     max(rect.bottom for rect in rects.values()) + GAP - 2)
    links = []
    for parent_id, focus_id, any_of in connections:
        earlier_links = [(link, link.parent_id == parent_id or link.focus_id == focus_id) for link in links]
        earlier_segments = [(segment, shared, link.any_of == any_of) for link, shared in earlier_links for segment in link.segments]
        obstacles = [rect for key, rect in rects.items() if key not in (parent_id, focus_id)]

        @cache
        def segment_cost(segment):
            return _segment_cost(segment, earlier_segments, obstacles)

        best_cost = None
        for path in _prerequisite_paths(rects[parent_id], rects[focus_id], lanes, detour_bounds):
            segments = _link_segments(path)
            cost = tuple(sum(counts) for counts in zip(*(segment_cost(segment) for segment in segments)))
            if best_cost is None or cost < best_cost:
                best_path, best_segments, best_cost = path, segments, cost
            if cost == (0, 0, 0):
                break
        link = _PrerequisiteLink(parent_id, focus_id, any_of, best_path, best_segments)
        for other, shared in earlier_links:
            _mark_link_crossings(link, other, shared)
        links.append(link)
    return links


def _draw_prerequisite(surface, link, offset):
    """Draw a routed link with an arrow pointing into the unlocked focus."""
    dash, gap = LINK_DASH
    period = dash + gap
    for segment in link.segments:
        start = segment.low
        gaps = sorted(link.gaps.get(segment, ()))
        for crossing in (*gaps, segment.high + LINK_CROSSING_GAP):
            end = crossing - LINK_CROSSING_GAP
            if end > start:
                if link.any_of:
                    # Keep dashes aligned on a shared track, including on either side of a gap.
                    for position in range(start - start % period, end, period):
                        dash_start, dash_end = max(start, position), min(position + dash, end)
                        if dash_end > dash_start:
                            pygame.draw.line(surface, LINK_COLOR, offset + segment.point(dash_start),
                                             offset + segment.point(dash_end), 2)
                else:
                    pygame.draw.line(surface, LINK_COLOR, offset + segment.point(start),
                                     offset + segment.point(end), 2)
            start = max(start, crossing + LINK_CROSSING_GAP)

    _draw_arrow(surface, LINK_COLOR, offset + link.path[-1], pygame.Vector2(0, 1))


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
            def view_country(country_id):
                screen = FocusTreeScreen()
                screen.back_state = None
                screen.open_board(map_screen, country_id)
                screen_runner._run_pygame_sub_screen(map_screen, screen)

            pickers.open_listbox_selector(map_screen, "Focus Trees", "Select Country", items,
                                          view_country, close_on_select=False)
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
        self._route_links()
        self.exclusion_pairs = sorted((key, other) for key in self.tree for other in focus_trees.exclusive_nodes(self.tree, key)
                                      if key < other)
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

    def _board_offset(self):
        column, row = self.board_origin
        return (self.board.x + GAP - column * NODE_STEP[0] + self.pan_x.value,
                self.board.y + GAP - row * NODE_STEP[1] + self.pan_y.value)

    def _position_nodes(self):
        offset_x, offset_y = self._board_offset()
        for node_id, button in self.nodes.items():
            x, y = self.positions[node_id]
            button.rect.topleft = (offset_x + x * NODE_STEP[0], offset_y + y * NODE_STEP[1])

    def _route_links(self):
        """Route the prerequisite links in board space, so panning only moves them."""
        offset_x, offset_y = self._board_offset()
        rects = {key: button.rect.move(-offset_x, -offset_y) for key, button in self.nodes.items()}
        self.prerequisite_links = _route_prerequisites(self.tree, rects)

    def select(self, node_id):
        self.selected = node_id
        self.details_scroll.value = 0
        self.refresh_ui()

    def _detail_scrollbar_x(self):
        return self.details.right - DETAIL_SCROLLBAR_WIDTH - DETAIL_SCROLLBAR_MARGIN

    def _detail_panel(self):
        self.detail_items = []
        self.details_scroll.limit = 0
        if self.selected is None:
            return
        node = self.tree[self.selected]
        state, reason = self.states[self.selected]
        world = self.map_screen.world
        title_font = fonts.get_size(22, bold=True)
        section_font = fonts.get_size(16, bold=True)
        body_font = fonts.get("normal")
        small_font = fonts.get("small")
        wrap_width = self._detail_scrollbar_x() - self.details_scroll.content_rect.left - 10
        cursor_y = 0

        def add_lines(text, font, color, *, x_offset=0, gap=DETAIL_LINE_GAP):
            nonlocal cursor_y
            lines = wrap_text(text, font, max(1, wrap_width - x_offset))
            step = font.get_linesize() + gap
            for line in lines:
                if line:
                    self.detail_items.append((x_offset, cursor_y, font.render(line, True, color)))
                cursor_y += step
            return len(lines) * step - gap if lines else 0

        def add_divider():
            nonlocal cursor_y
            cursor_y += 4
            divider = pygame.Surface((wrap_width, 2))
            divider.fill(DETAIL_DIVIDER_COLOR)
            self.detail_items.append((0, cursor_y, divider))
            cursor_y += 2 + DETAIL_BLOCK_GAP

        def add_pair(label, value, value_color=c.UI_TEXT_BRIGHT, *, font=body_font):
            nonlocal cursor_y
            label_surf = font.render(label, True, c.UI_TEXT_DIM)
            value_surf = font.render(value, True, value_color)
            if label_surf.get_width() + value_surf.get_width() <= wrap_width:
                height = max(label_surf.get_height(), value_surf.get_height())
                row = pygame.Surface((label_surf.get_width() + value_surf.get_width(), height), pygame.SRCALPHA)
                row.blit(label_surf, (0, 0))
                row.blit(value_surf, (label_surf.get_width(), 0))
                self.detail_items.append((0, cursor_y, row))
                cursor_y += font.get_linesize() + DETAIL_LINE_GAP
            else:
                add_lines(f"{label}{value}", font, value_color)

        def add_section_heading(title, color=c.UI_TEXT_DIM):
            nonlocal cursor_y
            cursor_y += DETAIL_SECTION_GAP - DETAIL_LINE_GAP
            add_lines(title, section_font, color, gap=2)

        def add_reward_entry(entry):
            nonlocal cursor_y
            description = focus_rules.describe(world, entry, focus_rules.REWARDS)
            if entry.get("kind") in focus_rules.RESOURCE_REWARDS:
                icon_name = ui_elements.RESOURCE_ICONS.get(entry.get("resource"))
                icon = ui_elements.scale_icon(icon_name, max(12, body_font.get_height() - 2)) if icon_name else None
                if icon is not None:
                    lines = render_inline_text([("• ", None), (description, icon)], body_font,
                                               max(1, wrap_width - DETAIL_INDENT), c.COLOR_SUCCESS_GREEN, wrap=True)
                    for line_surf in lines:
                        self.detail_items.append((DETAIL_INDENT, cursor_y, line_surf))
                        cursor_y += max(body_font.get_linesize(), line_surf.get_height()) + DETAIL_LINE_GAP
                    return
            add_lines(f"• {description}", body_font, c.COLOR_SUCCESS_GREEN, x_offset=DETAIL_INDENT)

        add_lines(node["name"], title_font, c.COLOR_GOLD_HIGHLIGHT, gap=2)
        status_label, _ = STATUS.get(state, ("", "blue"))
        if status_label:
            add_pair("Status: ", status_label, STATUS_TEXT_COLORS.get(state, c.UI_TEXT_LIGHT), font=small_font)
        add_divider()

        description = node.get("description", "").strip()
        if description:
            desc_y = cursor_y
            desc_height = add_lines(description, small_font, c.UI_TEXT_LIGHT, x_offset=DETAIL_INDENT, gap=3)
            if desc_height > 0:
                accent_bar = pygame.Surface((3, desc_height))
                accent_bar.fill(c.UI_ACCENT_BLUE)
                self.detail_items.append((0, desc_y, accent_bar))
            cursor_y += DETAIL_BLOCK_GAP

        turns = node["turns"]
        add_pair("Duration: ", count_label(turns, "turn"))
        if state == "active":
            add_pair("Time Left: ", count_label(self.progress["turns_remaining"], "turn"), c.COLOR_GOLD_HIGHLIGHT)

        completed = set(self.progress.get("completed", []))
        chosen = completed | ({self.progress["active"]} if self.progress.get("active") else set())
        prerequisites = node.get("prerequisites", [])
        if prerequisites:
            requires_any = focus_trees.prerequisite_mode(node) == "any" and len(prerequisites) > 1
            add_section_heading("Prerequisites (Any)" if requires_any else "Prerequisites")
            for key in prerequisites:
                color = c.COLOR_SUCCESS_GREEN if state != "hidden" and key in completed else c.UI_TEXT_BRIGHT
                add_lines(f"• {self.tree[key]['name']}", body_font, color, x_offset=DETAIL_INDENT)

        excluded = focus_trees.exclusive_nodes(self.tree, self.selected)
        if excluded:
            add_section_heading("Mutually Exclusive")
            for key in excluded:
                color = DETAIL_WARNING_COLOR if state != "hidden" and key in chosen else c.UI_TEXT_BRIGHT
                add_lines(f"• {self.tree[key]['name']}", body_font, color, x_offset=DETAIL_INDENT)

        conditions = node.get("conditions", [])
        if conditions:
            add_section_heading("Start Conditions")
            for entry in conditions:
                add_lines(f"• {focus_rules.describe(world, entry, focus_rules.CONDITIONS)}",
                          body_font, c.UI_TEXT_BRIGHT, x_offset=DETAIL_INDENT)

        for field, heading in (("start_effects", "Starting Rewards"), ("effects", "Completion Rewards")):
            entries = node.get(field, [])
            if entries:
                add_section_heading(heading)
                for entry in entries:
                    add_reward_entry(entry)

        skipped = self.progress.get("skipped_rewards", {}).get(self.selected, [])
        if skipped:
            add_section_heading("Skipped Rewards", color=DETAIL_WARNING_COLOR)
            for message in skipped:
                add_lines(f"• {message}", small_font, c.UI_TEXT_LIGHT, x_offset=DETAIL_INDENT)

        if reason:
            cursor_y += 4
            add_divider()
            reason_color = DETAIL_WARNING_COLOR if state == "locked" else STATUS_TEXT_COLORS.get(state, c.UI_TEXT_LIGHT)
            add_lines(reason, small_font, reason_color)

        self.details_scroll.limit = min(0, self.details_scroll.content_rect.height - cursor_y)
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
            if self.details.collidepoint(pointer):
                self.scroll_by(event, self.details_scroll)
            elif self.board.collidepoint(pointer):
                self.pan_y.scroll_by(event.y * self.scroll_speed)
                self.pan_x.scroll_by(-event.x * self.scroll_speed)
                self._position_nodes()
            return
        if self.handle_list_scroll(event, self.details_scroll, content=True):
            return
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
            source += f"  •  {active['name']}  •  {count_label(remaining, 'turn')} left"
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
        # A focus counts as chosen from its selection on.
        chosen = {key for key, (state, _reason) in self.states.items() if state in ("queued", "active", "completed")}
        for first, second in self.exclusion_pairs:
            _draw_exclusive(surface, self.nodes[first].rect, self.nodes[second].rect, first in chosen, second in chosen)
        offset = pygame.Vector2(self._board_offset())
        for link in self.prerequisite_links:
            _draw_prerequisite(surface, link, offset)
        for button in self.nodes.values():
            button.draw(surface)
        surface.set_clip(old_clip.clip(self.details_scroll.content_rect))
        x, y = self.details_scroll.content_rect.topleft
        for x_offset, y_offset, item in self.detail_items:
            surface.blit(item, (x + x_offset, y + self.details_scroll.value + y_offset))
        surface.set_clip(old_clip)
        self.draw_list_scrollbar(surface, self._detail_scrollbar_x(), self.details_scroll.content_rect.top,
                                 self.details_scroll.content_rect.height, width=DETAIL_SCROLLBAR_WIDTH,
                                 scroll=self.details_scroll)

    def draw_elements(self, surface):
        nodes = set(self.nodes.values())
        for element in self.elements:
            if element not in nodes:
                element.draw(surface)

"""One tile's battle as both battle screens read it: the lanes, who the player
commands, and the lane rows and outlook that the two screens draw the same way.

The overview panel (screens/game/battle_screen.py) creates this view and lends
it to the editor (screens/game/battle_editor.py), so the selected lane and the
battle data have one copy.
"""

import pygame

import data.constants as c
from data import queries
from data.number_utils import count_label
from map_logic.actions import unit_actions
from map_logic.system32 import combat_forecast, combat_rules
from ui.bars import ui_bars
from ui.panels import sidebar_info
from ui.rendering import symbol_loader
from ui.rendering.font_manager import fonts
from ui.widgets import flag_icons
from ui.widgets.text_utils import wrap_text
from ui.widgets.ui_elements import get_bombardment_stat_entries, get_combat_stat_entries


LANE_ROW_H = 42
LANE_ROW_PADDING = 8
#: Flags a lane row shows per side before it gives up and counts the rest.
LANE_FLAGS_SHOWN = 2
UNIT_ICON_SIZE = 48


class BattleView:
    """The battle on `province` as `player_country` sees it."""

    def __init__(self, map_screen, province):
        self.map_screen = map_screen
        self.province = province
        self.player = map_screen.session.player_country
        self.selected_lane = 0
        # Hotseat and fog of war: the same rule the Orders panel uses. A province you
        # cannot see is not one whose order of battle you get to read.
        self.visible = False

    def rebuild(self, *, unit_icon_size=(UNIT_ICON_SIZE, UNIT_ICON_SIZE)):
        """Re-reads the battle. Called after every change, so slot counts and
        lane membership update as the player edits rather than on close."""
        self.visible = queries.is_province_visible(self.map_screen, self.province["id"])
        self.combat_width = combat_rules.combat_width_for_terrain(
            self.province.get("terrain"))
        self.battle = combat_rules.build_battle(
            [self.province.get("units", [])], self.map_screen.world.nation_data,
            width=self.combat_width, terrain=self.province.get("terrain"), tiles=(self.province,))
        self.combat_row_data = {}
        for unit in self.province.get("units", []):
            profile = self.battle.profiles.get(id(unit), unit)
            with queries.combat_supply(queries.presentation_supply(self.map_screen)):
                row = sidebar_info.unit_roster_row(profile, self.province, self.map_screen.world.nation_data, True)
            combat_owner = queries.get_unit_combat_owner(unit)
            row["unit_icon"] = symbol_loader.get_symbol(
                unit["type"], zoom=1, country=combat_owner,
                color=self.map_screen.country_colors.get(combat_owner, c.UI_TEXT_LIGHT),
                fit_size=unit_icon_size)
            row["entries"] = get_combat_stat_entries(
                row["attack"], row["defense"], int(profile.get("health", 0)),
                row["speed"], labeled=False, defense_bonus=row["fort"])
            if row["bombard"] is not None:
                row["entries"].extend(get_bombardment_stat_entries(*row["bombard"], labeled=False))
            self.combat_row_data[id(unit)] = row
        if self.selected_lane >= len(self.battle.lanes):
            self.selected_lane = 0

    def my_lanes(self):
        """The lanes this player holds a side in, which are the editable ones."""
        return [lane for lane in self.battle.lanes
                if self.is_mine(lane.a) or self.is_mine(lane.b)]

    def current(self):
        """(lane, near, far) for the selected lane, or (None, None, None).

        `near` is the player's side when they hold one, so their own units are
        always in the same column. Otherwise it is simply lane.a: a battle you
        are not in is still worth watching, and both halves of it are shown --
        read-only, since you command nobody in either.
        """
        if not self.battle.lanes:
            return None, None, None
        lane = self.battle.lanes[min(self.selected_lane, len(self.battle.lanes) - 1)]
        return (lane,) + self.near_far(lane)

    def is_mine(self, side):
        return side is not None and any(
            unit.get("owner") == self.player or unit_actions.unit_permission(self.map_screen, self.player, unit)
            for unit in side.front + side.reserve)

    def near_far(self, lane):
        """A lane's two sides, the player's first when they hold one.

        Every reading of a lane orders it this way -- the row in the list, the
        summary line, the two columns -- so a player never has to work out which
        half of "6 v 3" is theirs.
        """
        if self.is_mine(lane.b):
            return lane.b, lane.a
        return lane.a, lane.b

    @staticmethod
    def side_units(side):
        """All units visually contributing to a combat side.

        `side.countries` is intentionally the effective military allegiance, so
        a volunteer is listed under its host there.  The battle UI instead
        uses actual owners for its flags and roster identity.
        """
        return list(getattr(side, "front", ())) + list(getattr(side, "reserve", ()))

    def side_display_countries(self, side):
        """Actual owners in stable order for a side's visual presentation."""
        countries = []
        for unit in self.side_units(side):
            owner = unit.get("owner")
            if owner and owner not in countries:
                countries.append(owner)
        # An empty side still has the countries that would fill it.
        return countries or list(side.countries)

    def my_units(self):
        """The units on this tile the player may actually give orders to.

        In tactical mode a player commands one division, not a country, so the
        lane manager has to narrow to it the same way the Orders screen does --
        otherwise the one screen you open in the middle of a battle is the one
        that hands you the whole army back.
        """
        return [u for u in self.province.get("units", [])
                if unit_actions.unit_permission(self.map_screen, self.player, u)
                and not queries.unit_is_air_drop_recovering(u)]

    def can_command(self, unit):
        """Whether this particular unit takes orders from the player."""
        return any(u is unit for u in self.my_units())

    def seated(self):
        """ids of every unit holding a front slot in any lane on this tile."""
        return {id(u) for lane in self.battle.lanes
                for side in (lane.a, lane.b) for u in side.front}

    def bench(self):
        """Our units in no front rank anywhere -- the pool a lane draws from."""
        seated = self.seated()
        return [u for u in self.my_units() if id(u) not in seated]

    def side_bench(self, side):
        """The whole side's reserves: ours first, then everyone else's here.

        An ally's reserves are not the player's to move. They are still
        important to show in the side's column:
        they are what steps into the front rank as it dies, so a side that looks
        outnumbered three to six may be nothing of the kind. Showing only our
        own made every fight look like we were holding it alone.

        "Everyone else" includes our own country's other divisions in tactical
        mode, where the player commands one of them and the rest are the host's
        -- the same units the front column already lists without giving away.
        """
        seated = self.seated()
        mine = self.bench()
        commanded = {id(u) for u in mine}

        side_unit_ids = {id(unit) for unit in self.side_units(side)}
        rest = [u for u in self.province.get("units", [])
                if id(u) in side_unit_ids
                and id(u) not in seated and id(u) not in commanded]
        # Grouped by country so the flags read as blocks; sorted() is stable, so
        # within a country they keep the order they stand in on the tile.
        display_countries = self.side_display_countries(side)
        rest.sort(key=lambda u: display_countries.index(u.get("owner")))
        return mine + rest

    def composition(self, side):
        """`Vichy France 5 · German Reich 1` -- a side's members and how many units each has here."""
        counts = {}
        for unit in self.side_units(side):
            owner = unit.get("owner", "?")
            counts[owner] = counts.get(owner, 0) + 1
        return "  +  ".join(
            f"{queries.get_country_display_name(country, self.map_screen.world.nation_data)} {count}"
            for country, count in counts.items())

    def estimate_outcome(self, lane):
        """Project this lane independently, including its waiting reserves."""
        sides = [
            list(lane.a.front) + list(lane.a.reserve),
            list(lane.b.front) + list(lane.b.reserve),
        ]
        with queries.combat_supply(queries.presentation_supply(self.map_screen)):
            return combat_forecast.estimated_combat_outcome(
                sides, self.map_screen.world.nation_data, province=self.province)

    def draw_side_flags(self, surface, side, x, rect, font, width, max_flags=None):
        """A side's flags in a row inside `width`, counting the ones that do not fit.

        A truncated list of flags is worse than a short one with a number: it
        looks like the whole side is two countries. The count itself is left out
        only when there is no room for it beside a single flag.
        """
        countries = self.side_display_countries(side)
        shown = min(len(countries), max_flags or len(countries))
        while shown > 1 and self._flags_width(side, font, shown) > width:
            shown -= 1
        for country in countries[:shown]:
            x = flag_icons.draw_flag_centered(surface, country, self.map_screen.world.nation_data,
                                              x, rect.y, rect.height)
        extra = len(countries) - shown
        if extra > 0 and self._flags_width(side, font, shown) <= width:
            more = font.render(f"+{extra}", True, c.UI_TEXT_MUTED)
            surface.blit(more, (x, rect.y + (rect.height - font.get_height()) // 2))
            x += more.get_width() + 6
        return x

    def _flags_width(self, side, font, max_flags):
        """The width of `max_flags` flags and the count of the countries left out."""
        total = len(self.side_display_countries(side))
        shown = min(total, max_flags)
        flags = shown * (flag_icons.ROW_FLAG_SIZE[0] + 6)
        return flags + (font.size(f"+{total - shown}")[0] + 6 if total > shown else 0)

    def lane_label(self, lane, size, sides):
        """The text and flags of one lane row: `1.  [flag][flag]  v  [flag][flag]   6 v 3`.

        `sides` is the ((side, front count), (side, front count)) to show, in order.
        A Button renders one string and a side is a row of flags, so the row's
        button stays blank and this surface goes over it.
        """
        label = pygame.Surface(size, pygame.SRCALPHA)
        rect = label.get_rect()
        small = fonts.get("small")
        top = (rect.height - small.get_height()) // 2
        number = small.render(f"{lane.index + 1}.", True, c.UI_TEXT_LIGHT)
        versus = small.render("v", True, c.UI_TEXT_MUTED)
        tally = small.render(f"{sides[0][1]} v {sides[1][1]}", True, c.UI_TEXT_MUTED)
        tally_x = rect.right - LANE_ROW_PADDING - tally.get_width()
        x = LANE_ROW_PADDING
        label.blit(number, (x, top))
        x += number.get_width() + 6
        # The first side may use the room that the second side does not need.
        flags_w = tally_x - x - versus.get_width() - 6
        second_w = min(flags_w // 2, self._flags_width(sides[1][0], small, LANE_FLAGS_SHOWN))
        x = self.draw_side_flags(label, sides[0][0], x, rect, small, flags_w - second_w, LANE_FLAGS_SHOWN)
        label.blit(versus, (x, top))
        x += versus.get_width() + 6
        self.draw_side_flags(label, sides[1][0], x, rect, small, tally_x - x, LANE_FLAGS_SHOWN)
        label.blit(tally, (tally_x, top))
        return label

    def draw_outcome(self, surface, lane, rect, outcome):
        """The projected winner of a lane, for the overview and the editor's narrow column."""
        ui_bars.draw_translucent_panel(
            surface, rect, (0, 0, 0, 90),
            border_color=c.UI_TEXT_MUTED, border_width=1)

        small = fonts.get("small")
        heading = small.render(f"LANE {lane.index + 1} OUTLOOK", True, c.UI_TEXT_DIM)
        surface.blit(heading, (rect.x + 8, rect.y + 4))

        outcome = outcome or {}
        winner_index = outcome.get("winner_side")
        if winner_index is None:
            for index, line in enumerate(wrap_text("No clear winner expected", small, rect.width - 16)):
                surface.blit(small.render(line, True, c.UI_TEXT_MUTED),
                             (rect.x + 8, rect.y + 24 + index * small.get_height()))
            return

        side = (lane.a, lane.b)[winner_index]
        turns = outcome.get("turns")
        if turns is None:
            turns_text = "time unknown"
        elif turns == 0:
            turns_text = "already winning"
        else:
            turns_text = f"in {count_label(turns, 'turn')}"

        line_y = rect.y + 24
        prefix = small.render("Expected winner:", True, c.UI_TEXT_LIGHT)
        surface.blit(prefix, (rect.x + 8, line_y))
        x = rect.x + 8 + prefix.get_width() + 8
        turn_surf = small.render(turns_text, True, c.UI_TEXT_LIGHT)
        turn_x = rect.right - 8 - turn_surf.get_width()
        available_width = max(1, turn_x - x - 8)
        turn_y = line_y
        if available_width < flag_icons.ROW_FLAG_SIZE[0]:
            # Stack the same winner, flags and duration inside narrow panels.
            x = rect.x + 8
            line_y += small.get_height() + 4
            available_width = max(1, rect.width - 16)
            turn_x = x
            turn_y = line_y + small.get_height() + 4

        line_rect = pygame.Rect(x, line_y, max(1, available_width), small.get_height())
        self.draw_side_flags(surface, side, x, line_rect, small, available_width)
        surface.blit(turn_surf, (turn_x, turn_y))

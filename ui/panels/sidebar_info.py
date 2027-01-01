from dataclasses import dataclass
from functools import lru_cache

import pygame
import data.constants as c
from ui.rendering.font_manager import fonts
from data import queries
from ui.bars import ui_bars
from ui.widgets.ui_elements import ICON_SPEED, RESOURCE_ICONS, draw_bombardment_stats, draw_combat_stats, draw_icon_row
from ui.widgets import flag_icons
from ui.widgets.text_utils import fit_text
from map_logic.system32 import combat_rules
from data.io import country_io


# ==========================================
# LAYOUT
# ==========================================

SIDEBAR_INFO_X = 900
SIDEBAR_INFO_Y = 70
SIDEBAR_INFO_WIDTH = 370
SIDEBAR_INFO_HEIGHT = 640 # Sized to fit the terrain image and buildings list
SUPPLY_HIGHLIGHT_COLOR = (158, 58, 104, 160)
FUEL_HIGHLIGHT_COLOR = (102, 61, 166, 160)
CARGO_HIGHLIGHT_COLOR = (170, 42, 42, 160)
DETAIL_HIGHLIGHT_PADDING = 4
DETAIL_HIGHLIGHT_RIGHT_INSET = 10

# Define the area for the sidebar info panel utilizing constants
info_rect = pygame.Rect(SIDEBAR_INFO_X, SIDEBAR_INFO_Y, SIDEBAR_INFO_WIDTH, SIDEBAR_INFO_HEIGHT)


class _Blits(list):
    """Store prepared images and positions for the next frame."""

    def blit(self, source, position):
        self.append((source, position))


@dataclass
class _ProvinceSidebar:
    province: dict
    header: list
    rows: list
    scroll_rect: pygame.Rect
    portrait: list


def unit_roster_row(profile, province, nation_data, is_combat, *, library=None):
    """Presentation numbers derived from the shared damage/defense rules."""
    library = queries.get_unit_library(nation_data) if library is None else library
    stats = library.get(profile.get("type", ""), {})
    damage = combat_rules.effective_damage_multiplier(profile, nation_data, province=province if is_combat else None)
    defense = combat_rules.defense_multiplier(profile, nation_data) if is_combat else 1
    bombard = queries.get_bombardment_stats(stats) and queries.get_bombardment_stats(queries.with_library_stats(profile, library))
    return {
        "profile": profile,
        "attack": profile.get("attack", 0) * damage,
        "defense": profile.get("defense", 0) * defense,
        "speed": queries.unit_movement_speed(profile),
        "fort": queries.get_fort_defense_bonus(
            province, profile, nation_data, combat_active=is_combat),
        "bombard": (bombard[0] * damage, bombard[1]) if bombard else None,
    }


def format_supply_percentage(fraction):
    percent = f"{fraction:.0%}"
    return "<100%" if fraction < 1 and percent == "100%" else percent


def unit_fuel_readout(unit, fuel, speed, library, nation_data):
    if queries.get_live_unit_upkeep(unit, library, nation_data)["fuel"] > 0:
        return format_supply_percentage(fuel), speed - unit.get("speed", c.DEFAULT_UNIT_SPD)
    return None


def unit_supply_shortage_details(unit, status, speed, library, nation_data):
    """Supply and fuel details shown when visible coverage falls short."""
    details = {}
    if status is None:
        return details
    manpower, materials, fuel = status.fractions
    if manpower < 1 or materials < 1:
        entries = ((RESOURCE_ICONS["manpower"], format_supply_percentage(manpower)),
                   (RESOURCE_ICONS["materials"], format_supply_percentage(materials)))
        details["supply"] = f"Supply {format_supply_percentage(status.readiness)}   ", entries
    if fuel < 1 and (fuel_readout := unit_fuel_readout(unit, fuel, speed, library, nation_data)):
        details["fuel"] = fuel_readout
    return details


def prepare_unit_roster(map_screen, province):
    """Cache one province's ground battle and stats at a selection/state boundary."""
    units = queries.filter_visible_units(
        province.get("units", []), map_screen.session.player_country, province, map_screen.world.nation_data)
    is_combat = queries.is_province_in_active_combat(province, map_screen.world.nation_data)
    battle = combat_rules.build_battle(
        [units], map_screen.world.nation_data, terrain=province.get("terrain"), tiles=(province,))
    rows = {}
    supply = queries.presentation_supply(map_screen)
    library = queries.get_unit_library(map_screen)
    with queries.combat_supply(supply):
        for unit in units:
            profile = battle.profiles.get(id(unit), unit)
            row = rows[id(unit)] = unit_roster_row(profile, province, map_screen.world.nation_data, is_combat, library=library)
            if carried := list(queries.units_with_air_cargo([unit]))[1:]:
                aboard = {id(plane) for plane in unit.get("carrier_aircraft", ())}
                row["carried"] = [("Aircraft" if id(member) in aboard else "Cargo",
                                   member.get("custom_name") or queries.get_condensed_unit_name(member["type"], library, context=map_screen),
                                   queries.format_health_percent(member)) for member in carried]
            status = queries.unit_supply_status(supply, unit)
            row.update(unit_supply_shortage_details(unit, status, row["speed"], library, map_screen.world.nation_data))
    # Standalone UI fixtures may not have Map's presentation cache yet.
    cache = map_screen._unit_roster_cache
    if cache is None:
        cache = map_screen._unit_roster_cache = {}
    cache[province["id"]] = (is_combat, battle, rows)
    return units


class _UnitRoster:
    """Draws a province's unit list from top to bottom. y is the top of the next line."""

    def __init__(self, map_screen, surface, province, x, y, width):
        self.map_screen = map_screen
        self.surface = surface
        self.font = map_screen.small_font
        self.text_x = x + 10
        self.right_edge = x + width
        self.y = y
        # Who is actually fighting whom, read off the same rule the turn
        # resolves by. A country can stand in the middle of a battle on military
        # access without being in it, and listing it as a side -- with its top
        # units highlighted as the ones dealing damage -- was simply untrue.
        self.is_combat, self.battle, self.rows = map_screen._unit_roster_cache[province["id"]]

    def add_line(self, text, color, height, indent=0):
        self.surface.blit(self.font.render(text, True, color), (self.text_x + indent, self.y))
        self.y += height

    def _draw_highlight(self, x, color):
        """Highlight one detail line. Return the width of the highlight."""
        left = x - DETAIL_HIGHLIGHT_PADDING
        width = self.right_edge - DETAIL_HIGHLIGHT_RIGHT_INSET - left
        ui_bars.draw_translucent_panel(self.surface, pygame.Rect(left, self.y, width, self.font.get_height()), color)
        return width

    def _draw_details(self, row, x):
        """Draw the supply, fuel, and cargo lines of one unit."""
        height = self.font.get_height()
        icon_size = max(1, height - 2)
        if supply := row.get("supply"):
            label, entries = supply
            self._draw_highlight(x, SUPPLY_HIGHLIGHT_COLOR)
            draw_icon_row(self.surface, self.font, label, entries, x, self.y, c.UI_TEXT_BRIGHT, icon_size=icon_size)
            self.y += height
        if fuel := row.get("fuel"):
            percent, speed_change = fuel
            self._draw_highlight(x, FUEL_HIGHLIGHT_COLOR)
            end_x = draw_icon_row(self.surface, self.font, "Fuel: ", ((RESOURCE_ICONS["fuel"], percent),),
                                  x, self.y, c.UI_TEXT_BRIGHT, icon_size=icon_size)
            if speed_change < 0:
                draw_icon_row(self.surface, self.font, f"{speed_change:+g} ", ((ICON_SPEED, ""),),
                              end_x, self.y, c.UI_TEXT_BRIGHT, icon_size=icon_size)
            self.y += height
        for kind, name, health in row.get("carried", ()):
            width = self._draw_highlight(x, CARGO_HIGHLIGHT_COLOR)
            name_width = width - 2 * DETAIL_HIGHLIGHT_PADDING - self.font.size(f" {health}")[0]
            label = fit_text(f"{kind}: {name}", self.font, name_width)
            self.surface.blit(self.font.render(f"{label} {health}", True, c.UI_TEXT_BRIGHT), (x, self.y))
            self.y += height

    def draw_unit(self, unit, in_front=False):
        """Draw one unit's name, health, and stats. A highlight shows a unit of the front rank.

        A garrison row shows the owner's flag. A battle lists units below their country instead.
        """
        row = self.rows[id(unit)]
        profile = row["profile"]
        bombard = row["bombard"]
        x = self.text_x + (10 if self.is_combat else 5)
        detail_x = x + 10
        if in_front:
            detail_lines = sum(key in row for key in ("supply", "fuel")) + len(row.get("carried", ()))
            height = 20 + (18 if bombard is not None else 0) + self.font.get_height() * detail_lines
            left = self.text_x + 5
            ui_bars.draw_translucent_panel(self.surface, pygame.Rect(left, self.y - 1, self.right_edge - left - 10, height),
                                           (*c.COLOR_SUCCESS_GREEN, 55))

        # Dimmed for anything that is in a battle but not in its front rank.
        name_color = c.UI_TEXT_LIGHT if in_front or not self.is_combat else c.UI_TEXT_MUTED
        name = self.font.render(f"- {queries.get_condensed_unit_name(profile.get('type', 'Unit'))}", True, name_color)
        self.surface.blit(name, (x, self.y))
        x += name.get_width() + 4
        health = self.font.render(queries.format_health_percent(profile), True, c.UI_TEXT_MUTED)
        self.surface.blit(health, (x, self.y))
        x += health.get_width() + (6 if self.is_combat else 4)
        if not self.is_combat:
            x = flag_icons.draw_flag_centered(self.surface, unit.get("owner", "Unknown"), self.map_screen.world.nation_data,
                                              x, self.y, name.get_height())
        draw_combat_stats(self.surface, self.font, "", row["attack"], row["defense"],
                          int(profile.get("health", 0)), row["speed"], x, self.y, c.UI_TEXT_LIGHT, labeled=False,
                          defense_bonus=row["fort"] if self.is_combat else 0)
        self.y += 20
        self._draw_details(row, detail_x)
        if bombard is not None:
            draw_bombardment_stats(self.surface, self.font, *bombard, detail_x, self.y, c.UI_TEXT_LIGHT,
                                   base_text="", labeled=False)
            self.y += 18

    def draw_side(self, country, units, front_ids=(), reserve_count=0):
        """Draw the units of one country in one lane. front_ids are the units that fire.

        The units are handed in rather than filtered out of the tile, because a
        country holding a slot in two lanes appears twice and must not list its
        whole army under each of them.
        """
        nation_data = self.map_screen.world.nation_data
        name_x = flag_icons.draw_flag_centered(self.surface, country, nation_data, self.text_x, self.y, self.font.get_height())
        color = self.map_screen.country_colors.get(country, country_io.DEFAULT_COUNTRY_COLOR)
        title = self.font.render(f"{queries.get_country_display_name(country, nation_data)}:", True, color)
        self.surface.blit(title, (name_x, self.y))
        # The split is the thing worth reading at a glance: a country with
        # forty units and six in the front rank is not fielding forty.
        if front_ids or reserve_count:
            tally = self.font.render(f"{len(front_ids)} front / {reserve_count} reserve", True, c.UI_TEXT_MUTED)
            self.surface.blit(tally, (self.right_edge - 10 - tally.get_width(), self.y))
        self.y += 22
        for unit in units:
            self.draw_unit(unit, id(unit) in front_ids)
        self.y += 10

    def draw_battle(self, units):
        """Draw the battle by lane, because damage never crosses between lanes.

        Inside a lane the rows are per country, since a side is a coalition and
        each member has its own share of the width.
        """
        for lane in self.battle.lanes:
            self.add_line(f"LANE {lane.index + 1}  -  {len(lane.a.front)} v {len(lane.b.front)}"
                          f"  of {lane.slots}", c.UI_TEXT_MUTED, 20)
            for side in (lane.a, lane.b):
                for member in side.members:
                    self.draw_side(member.country, [*member.front, *member.reserve],
                                   {id(unit) for unit in member.front}, len(member.reserve))

        # Everyone else is here by military access, by a war that is not
        # being fought on this tile, or because the enemy they came for
        # could not spare a unit for them. They are worth showing -- they
        # are in the way, and they may join -- but they are not in a lane.
        if self.battle.bystanders:
            self.add_line("--- PRESENT, NOT ENGAGED ---", c.UI_TEXT_MUTED, 22)
            for country in self.battle.bystanders:
                self.draw_side(country, [unit for unit in units if unit.get("owner") == country])


def draw_unit_roster(map_screen, surface, province, units, is_visible, x, y, width):
    """Draws the ACTIVE GARRISON / COMBAT ZONE unit list for `province`, top-left
    anchored at (x, y) and wrapped to `width`. `units` should already be fog-of-war
    filtered (see queries.filter_visible_units); `is_visible` is the province's own
    fog-of-war state.

    prepare_unit_roster must run at the selection/state boundary. Returns the
    y-coordinate immediately below the last row drawn.
    """
    roster = _UnitRoster(map_screen, surface, province, x, y, width)
    title, color = (("--- COMBAT ZONE ---", (255, 50, 50)) if roster.is_combat
                    else ("--- ACTIVE GARRISON ---", c.COLOR_WHITE))
    surface.blit(map_screen.font.render(title, True, color), (roster.text_x, y))
    roster.y += 25
    partial = map_screen.partial_visible_provinces
    if not is_visible:
        is_known = units and partial is not None and province["id"] in partial
        roster.add_line("- ? (Unknown Units)" if is_known else "(Hidden by Fog of War)", c.UI_TEXT_MUTED, 25, indent=5)
    elif not units:
        roster.add_line("(Empty)", c.UI_TEXT_MUTED, 25, indent=5)
    elif roster.is_combat:
        roster.draw_battle(units)
    else:
        for unit in units:
            roster.draw_unit(unit)
    return roster.y


@lru_cache(maxsize=32)
def _terrain_picture(terrain):
    original = ui_bars.get_ui_image(f"{terrain.title()}.png", directory=c.TERRAINS_DIR)
    width = SIDEBAR_INFO_WIDTH - 20
    picture = pygame.transform.scale(original, (width, width // 3))
    pygame.draw.rect(picture, (100, 100, 100), picture.get_rect(), 2)
    return picture


def _prepare_owner_portrait(map_screen, owner_id):
    portrait = _Blits()
    if owner_id in c.UNPLAYABLE_COUNTRIES:
        return portrait

    owner = map_screen.world.nation_data.get(owner_id, {})
    name = owner.get("leader_name", "Unknown Leader")
    title = owner.get("leader_title", "Unknown Title").strip()
    pixels = queries.decode_b64_to_surf(owner.get("portrait_data", "DEFAULT"), c.PORTRAIT_SIZE,
                                       is_portrait=True, country_name=owner_id)
    size = 160 if name or title else 200
    picture = pygame.transform.scale(pixels, (size, size))
    pygame.draw.rect(picture, (200, 200, 200), picture.get_rect(), 2)
    x, y = c.UI_LEFT_OFFSET + 20, 80
    portrait.blit(picture, (x, y))
    fonts.draw_text_with_shadow(portrait, name, x, y + size + 5, "heading2")
    if title:
        fonts.draw_text_with_shadow(portrait, title, x, y + size + 35, "normal", text_color=c.UI_TEXT_LIGHT)
    return portrait


def prepare_province_sidebar(map_screen, province):
    """Prepare the province readout, including only the details visible to this player."""
    units = prepare_unit_roster(map_screen, province)
    visible = queries.is_province_visible(map_screen, province["id"])
    owner_id = province.get("owner", "Unclaimed")
    owner = queries.get_country_display_name(owner_id, map_screen.world.nation_data)
    terrain = province.get("terrain", "Unknown")
    font = map_screen.small_font

    header, rows = _Blits(), _Blits()
    picture = _terrain_picture(terrain)
    x, y = info_rect.x + 10, info_rect.y + 10
    header.blit(picture, (x, y))
    y += picture.get_height() + 10
    for line in (f"Province ID: {province['id']}", f"Owner: {owner.upper()}",
                 f"Terrain: {terrain.replace('_', ' ').upper()}"):
        header.blit(font.render(line, True, c.COLOR_WHITE), (x, y))
        y += 25

    y += 10
    scroll_rect = pygame.Rect(info_rect.x, y, info_rect.width, info_rect.bottom - y)
    rows.blit(map_screen.font.render("--- Buildings ---", True, c.COLOR_WHITE), (x, y))
    y += 25
    buildings = province.get("buildings", ())
    if visible and buildings:
        for building in buildings:
            rows.blit(font.render(f"- {building}", True, c.UI_TEXT_LIGHT), (x + 5, y))
            y += 20
    else:
        label = "(None)" if visible else "(Hidden by Fog of War)"
        rows.blit(font.render(label, True, c.UI_TEXT_MUTED), (x + 5, y))
        y += 25

    bottom = draw_unit_roster(map_screen, rows, province, units, visible, info_rect.x, y + 10, info_rect.width)
    scroll_max = max(0, bottom - scroll_rect.bottom)
    presentation = _ProvinceSidebar(province, header, rows, scroll_rect,
                                   _prepare_owner_portrait(map_screen, owner_id))
    map_screen._province_sidebar = presentation
    scroll = map_screen.scroll_state("sidebar")
    scroll.content_rect = scroll_rect
    scroll.value = max(0, min(scroll.value, scroll_max))
    return presentation


def _selected_sidebar(map_screen):
    province = map_screen.selected_province
    if province is None:
        return None
    presentation = map_screen._province_sidebar
    if presentation is None or presentation.province is not province:
        # A tool may assign the selection directly before drawing its first frame.
        presentation = prepare_province_sidebar(map_screen, province)
    return presentation


def draw_sidebar_info(map_screen, surface):
    """Draw the cached province header and scrollable details."""
    ui_bars.draw_translucent_panel(surface, info_rect, (30, 30, 30, 200),
                                   border_color=c.UI_TEXT_LIGHT, border_width=1)
    presentation = _selected_sidebar(map_screen)
    if presentation is None:
        return
    surface.blits(presentation.header, doreturn=False)
    rect = presentation.scroll_rect
    offset = map_screen.scroll_state("sidebar").value
    visible_rows = [(image, (x, y - offset)) for image, (x, y) in presentation.rows
                    if y - offset < rect.bottom and y - offset + image.get_height() > rect.top]
    with ui_bars.clip_scroll_region(surface, rect):
        surface.blits(visible_rows, doreturn=False)


def draw_owner_portrait(map_screen, surface):
    presentation = _selected_sidebar(map_screen)
    if presentation is not None:
        surface.blits(presentation.portrait, doreturn=False)

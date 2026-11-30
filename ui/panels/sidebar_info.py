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

TERRAINS_DIR = "assets/terrains"

# Small inline flag icon used in the garrison list, matching the FLAG_SIZE aspect ratio
GARRISON_FLAG_SIZE = flag_icons.ROW_FLAG_SIZE

# How fast the mouse wheel scrolls the Buildings/Garrison area
SIDEBAR_SCROLL_STEP = c.SCROLL_STEP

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
    return {
        "profile": profile,
        "attack": profile.get("attack", 0) * damage,
        "defense": profile.get("defense", 0) * defense,
        "speed": queries.unit_movement_speed(profile),
        "fort": queries.get_fort_defense_bonus(
            province, profile, nation_data, combat_active=is_combat),
        "bombard": (profile.get("bombard_attack", stats.get("bombard_attack", 0)) * damage,
                     profile.get("bombard_range", stats.get("bombard_range", 0)))
                   if "bombard_attack" in stats else None,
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
            if cargo := unit.get("air_cargo"):
                row["cargo"] = [(member.get("custom_name") or queries.get_condensed_unit_name(member["type"], library, context=map_screen),
                                 queries.format_health_percent(member)) for member in cargo]
            status = queries.unit_supply_status(supply, unit)
            row.update(unit_supply_shortage_details(unit, status, row["speed"], library, map_screen.world.nation_data))
    # Standalone UI fixtures may not have Map's presentation cache yet.
    cache = map_screen._unit_roster_cache
    if cache is None:
        cache = map_screen._unit_roster_cache = {}
    cache[province["id"]] = (is_combat, battle, rows)
    return units


def draw_unit_roster(map_screen, surface, province, units, is_visible, x, y, width):
    """Draws the ACTIVE GARRISON / COMBAT ZONE unit list for `province`, top-left
    anchored at (x, y) and wrapped to `width`. `units` should already be fog-of-war
    filtered (see queries.filter_visible_units); `is_visible` is the province's own
    fog-of-war state.

    prepare_unit_roster must run at the selection/state boundary. Returns the
    y-coordinate immediately below the last row drawn.
    """
    text_x = x + 10
    right_edge = x + width
    current_y = y

    # Who is actually fighting whom, read off the same rule the turn
    # resolves by. A nation can stand in the middle of a battle on military
    # access without being in it, and listing it as a side -- with its top
    # units highlighted as the ones dealing damage -- was simply untrue.
    is_combat, battle, rows = map_screen._unit_roster_cache[province["id"]]

    def draw_detail_lines(row, row_x, y):
        font = map_screen.small_font
        height = font.get_height()
        icon_size = max(1, height - 2)
        end_y = y
        highlight_x = row_x - DETAIL_HIGHLIGHT_PADDING
        highlight_width = right_edge - DETAIL_HIGHLIGHT_RIGHT_INSET - highlight_x
        supply = row.get("supply")
        if supply:
            label, entries = supply
            ui_bars.draw_translucent_panel(surface, pygame.Rect(highlight_x, end_y, highlight_width, height), SUPPLY_HIGHLIGHT_COLOR)
            draw_icon_row(surface, font, label, entries, row_x, end_y, c.UI_TEXT_BRIGHT, icon_size=icon_size)
            end_y += height
        fuel = row.get("fuel")
        if fuel:
            percent, speed_change = fuel
            ui_bars.draw_translucent_panel(surface, pygame.Rect(highlight_x, end_y, highlight_width, height), FUEL_HIGHLIGHT_COLOR)
            end_x = draw_icon_row(surface, font, "Fuel: ", ((RESOURCE_ICONS["fuel"], percent),),
                                  row_x, end_y, c.UI_TEXT_BRIGHT, icon_size=icon_size)
            if speed_change < 0:
                draw_icon_row(surface, font, f"{speed_change:+g} ", ((ICON_SPEED, ""),),
                              end_x, end_y, c.UI_TEXT_BRIGHT, icon_size=icon_size)
            end_y += height
        for name, health in row.get("cargo", ()):
            ui_bars.draw_translucent_panel(surface, pygame.Rect(highlight_x, end_y, highlight_width, height), CARGO_HIGHLIGHT_COLOR)
            name_width = highlight_width - 2 * DETAIL_HIGHLIGHT_PADDING - font.size(f" {health}")[0]
            label = fit_text(f"Cargo: {name}", font, name_width)
            surface.blit(font.render(f"{label} {health}", True, c.UI_TEXT_BRIGHT), (row_x, end_y))
            end_y += height
        return end_y - y

    # --- Active Garrison / Combat Zone ---
    # While a fight is active, the Combat Zone display (grouped by side) fully
    # replaces the Active Garrison list rather than both showing side by side.
    if is_combat:
        header = map_screen.font.render("--- COMBAT ZONE ---", True, (255, 50, 50))
    else:
        header = map_screen.font.render("--- ACTIVE GARRISON ---", True, (255, 255, 255))
    surface.blit(header, (text_x, current_y))
    current_y += 25

    if not is_visible:
        if map_screen.partial_visible_provinces is not None and province["id"] in map_screen.partial_visible_provinces and units:
            txt = map_screen.small_font.render("- ? (Unknown Units)", True, c.UI_TEXT_MUTED)
            surface.blit(txt, (text_x + 5, current_y))
            current_y += 25
        else:
            txt = map_screen.small_font.render("(Hidden by Fog of War)", True, c.UI_TEXT_MUTED)
            surface.blit(txt, (text_x + 5, current_y))
            current_y += 25
    elif not units:
        txt = map_screen.small_font.render("(Empty)", True, c.UI_TEXT_MUTED)
        surface.blit(txt, (text_x + 5, current_y))
        current_y += 25
    elif is_combat:
        def draw_side(side_id, side_units, front_ids=None, reserve_count=0):
            """One nation's rows in one lane. `front_ids` are the fighters.

            The rows are handed in rather than filtered out of the tile,
            because a nation holding a slot in two lanes appears twice and
            must not list its whole army under each of them.
            """
            nonlocal current_y

            side_display = queries.get_country_display_name(side_id, map_screen.world.nation_data)
            side_color = map_screen.nation_colors.get(side_id, (200, 200, 200))

            # Flag next to the side/category name -- individual unit rows below stay as-is
            name_x = flag_icons.draw_flag_centered(
                surface, side_id, map_screen.world.nation_data, text_x, current_y,
                map_screen.small_font.get_height())

            title = map_screen.small_font.render(f"{side_display}:", True, side_color)
            surface.blit(title, (name_x, current_y))

            # The split is the thing worth reading at a glance: a nation with
            # forty units and six in the front rank is not fielding forty.
            if front_ids or reserve_count:
                tally = map_screen.small_font.render(
                    f"{len(front_ids)} front / {reserve_count} reserve", True, c.UI_TEXT_MUTED)
                surface.blit(tally, (right_edge - 10 - tally.get_width(), current_y))
            current_y += 22

            # Highlighted rows are the front rank -- the units that will
            # actually trade fire -- read straight off the resolver's answer
            # rather than restated here. A side not in this fight fires
            # nothing, so nothing of theirs is highlighted however good it is.
            engaged_ids = front_ids or set()
            for u in side_units:
                row = rows[id(u)]
                profile = row["profile"]
                u_name = queries.get_condensed_unit_name(profile.get("type", "Unit"))
                has_bombard = row["bombard"] is not None
                detail_lines = sum(key in row for key in ("supply", "fuel")) + len(row.get("cargo", ()))
                row_height = 20 + (18 if has_bombard else 0) + map_screen.small_font.get_height() * detail_lines

                in_front = id(u) in engaged_ids
                if in_front:
                    highlight_w = right_edge - (text_x + 5) - 10
                    ui_bars.draw_translucent_panel(surface, pygame.Rect(text_x + 5, current_y - 1, highlight_w, row_height),
                                                   (*c.COLOR_SUCCESS_GREEN, 55))

                row_x = text_x + 10

                # Unit name, dimmed for anything not in the front rank
                name_color = c.UI_TEXT_LIGHT if in_front else c.UI_TEXT_MUTED
                name_surf = map_screen.small_font.render(f"- {u_name}", True, name_color)
                surface.blit(name_surf, (row_x, current_y))
                row_x += name_surf.get_width() + 4

                hp_surf = map_screen.small_font.render(
                    queries.format_health_percent(profile), True, c.UI_TEXT_MUTED)
                surface.blit(hp_surf, (row_x, current_y))
                row_x += hp_surf.get_width() + 6

                # Condensed, icon-based combat stats, matching the garrison list
                draw_combat_stats(
                    surface, map_screen.small_font, "",
                    row["attack"], row["defense"],
                    int(profile.get("health", 0)), row["speed"],
                    row_x, current_y, (200, 200, 200), labeled=False,
                    defense_bonus=row["fort"]
                )

                current_y += 20
                current_y += draw_detail_lines(row, text_x + 20, current_y)

                # Bombardment stats on their own indented line, only for units that can bombard
                if has_bombard:
                    draw_bombardment_stats(
                        surface, map_screen.small_font,
                        *row["bombard"],
                        text_x + 20, current_y, (200, 200, 200), base_text="", labeled=False
                    )
                    current_y += 18

            current_y += 10

        # Grouped by lane, because that is the unit of the fight: damage
        # never crosses between them, so listing every nation in one column
        # would show a battle that is not happening. Inside a lane the rows
        # are per nation, since a side is a coalition and each member has
        # its own share of the width.
        for lane in battle.lanes:
            heading = map_screen.small_font.render(
                f"LANE {lane.index + 1}  -  {len(lane.a.front)} v {len(lane.b.front)}"
                f"  of {lane.slots}", True, c.UI_TEXT_MUTED)
            surface.blit(heading, (text_x, current_y))
            current_y += 20

            for lane_side in (lane.a, lane.b):
                for member in lane_side.members:
                    draw_side(member.nation,
                              list(member.front) + list(member.reserve),
                              front_ids={id(u) for u in member.front},
                              reserve_count=len(member.reserve))

        # Everyone else is here by military access, by a war that is not
        # being fought on this tile, or because the enemy they came for
        # could not spare a unit for them. They are worth showing -- they
        # are in the way, and they may join -- but they are not in a lane.
        if battle.bystanders:
            header = map_screen.small_font.render("--- PRESENT, NOT ENGAGED ---", True, c.UI_TEXT_MUTED)
            surface.blit(header, (text_x, current_y))
            current_y += 22
            for side_id in battle.bystanders:
                draw_side(side_id, [u for u in units if u.get("owner") == side_id])
    else:
        for u in units:
            row = rows[id(u)]
            profile = row["profile"]
            u_name = queries.get_condensed_unit_name(profile.get("type", "Unit"))
            u_owner_id = u.get("owner", "Unknown")

            row_x = text_x + 5

            # Unit name
            name_surf = map_screen.small_font.render(f"- {u_name}", True, c.UI_TEXT_LIGHT)
            surface.blit(name_surf, (row_x, current_y))
            row_x += name_surf.get_width() + 4

            hp_surf = map_screen.small_font.render(
                queries.format_health_percent(profile), True, c.UI_TEXT_MUTED)
            surface.blit(hp_surf, (row_x, current_y))
            row_x += hp_surf.get_width() + 4

            # Owner flag instead of a country name string
            row_x = flag_icons.draw_flag_centered(
                surface, u_owner_id, map_screen.world.nation_data, row_x, current_y,
                name_surf.get_height())

            # Condensed, icon-based combat stats, matching the production tab's style
            draw_combat_stats(
                surface, map_screen.small_font, "",
                row["attack"], row["defense"], int(profile.get("health", 0)), row["speed"],
                row_x, current_y, (200, 200, 200), labeled=False
            )

            current_y += 20
            current_y += draw_detail_lines(row, text_x + 15, current_y)

            # Bombardment stats on their own indented line, only for units that can bombard
            if row["bombard"] is not None:
                draw_bombardment_stats(
                    surface, map_screen.small_font,
                    *row["bombard"],
                    text_x + 15, current_y, (200, 200, 200), base_text="", labeled=False
                )
                current_y += 18

    return current_y


@lru_cache(maxsize=32)
def _terrain_picture(terrain):
    original = ui_bars.get_ui_image(f"{terrain.title()}.png", directory=TERRAINS_DIR)
    width = SIDEBAR_INFO_WIDTH - 20
    picture = pygame.transform.scale(original, (width, width // 3))
    pygame.draw.rect(picture, (100, 100, 100), picture.get_rect(), 2)
    return picture


def _prepare_owner_portrait(map_screen, owner_id):
    portrait = _Blits()
    if owner_id in c.UNPLAYABLE_NATIONS:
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
        fonts.draw_text_with_shadow(portrait, title, x, y + size + 35, "normal", text_color=(200, 200, 200))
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
        header.blit(font.render(line, True, (255, 255, 255)), (x, y))
        y += 25

    y += 10
    scroll_rect = pygame.Rect(info_rect.x, y, info_rect.width, info_rect.bottom - y)
    rows.blit(map_screen.font.render("--- BUILDINGS ---", True, (255, 255, 255)), (x, y))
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
    map_screen.sidebar_scroll_max = scroll_max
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

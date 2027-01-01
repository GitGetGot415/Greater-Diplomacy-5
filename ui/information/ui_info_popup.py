import pygame
import data.constants as c
from data import queries
from map_logic.diplomacy import guarantees
from map_logic.diplomacy import military_attaches
from map_logic.diplomacy import volunteers
from ui.bars import ui_bars
from ui.widgets.text_utils import fit_text
from ui.widgets.ui_elements import draw_pixel_panel
from data.number_utils import count_label

# ==========================================
# CONTENT LIMITS
# ==========================================

DIPLOMATIC_INFO_TITLE = "Diplomatic Info"

# --- Define the split boxes using the centralized constants ---
dip_rect = pygame.Rect(*c.PROVINCE_UI["diplomatic_box"])

RELATION_ROW_HEIGHT = 20
RELATION_GAP = 4
RELATION_ROW_RECTS = (
    pygame.Rect(dip_rect.x, dip_rect.y - RELATION_GAP - 2 * RELATION_ROW_HEIGHT, dip_rect.width, RELATION_ROW_HEIGHT),
    pygame.Rect(dip_rect.x, dip_rect.y - RELATION_GAP - RELATION_ROW_HEIGHT, dip_rect.width, RELATION_ROW_HEIGHT),
)
RELATION_DROPDOWN_WIDTH = 264
RELATION_PADDING = 7
RELATION_BG = (40, 30, 40)
RELATION_HOVER_BG = (63, 49, 74)
RELATION_BORDER = (150, 100, 250)
RELATION_NEGATIVE = (255, 145, 145)
RELATION_LABELS = ("Their opinion", "Your opinion")
RELATION_FACTORS = {
    "war": "At war",
    "faction": "Same faction",
    "shared_enemy": "Shared enemy",
    "political_affinity": "Political affinity",
    "economic_affinity": "Economic affinity",
    "political_reputation": "Political reputation",
    "overlord": "Overlord's view of subject",
    "subject": "Subject's view of overlord",
}
TEMPORARY_RELATION_FACTORS = {
    "recent_war": "Recent war",
    "recent_faction": "Recent faction departure",
    "recent_trade": "Recent trade",
    "deposed": "Deposed as faction leader",
    "removed_cores": "Removed cores",
    "general": "General opinion",
}


def _relation_factor_text(kind, detail):
    if kind == "claims":
        return f"Disputed provinces ({detail})"
    if kind == "temporary":
        name, entry = detail
        label = TEMPORARY_RELATION_FACTORS.get(name, "Other opinion modifier")
        decay, turns = queries.modifier_decay(entry), queries.modifier_turns(entry)
        timing = []
        if decay:
            timing.append(f"fades {decay}/turn")
        if turns is not None:
            timing.append(f"{count_label(turns, 'turn')} left")
        return f"{label} ({', '.join(timing)})" if timing else label
    return RELATION_FACTORS[kind]


def prepare_relation_indicators(map_screen):
    """Update directional opinions when the selection or map state changes."""
    province = map_screen.selected_province
    player = map_screen.session.player_country
    owner = province.get("owner") if province else None
    nation_data = map_screen.world.nation_data
    if (owner == player or owner not in nation_data or player not in nation_data
            or owner in c.UNPLAYABLE_NATIONS or player in c.UNPLAYABLE_NATIONS
            or map_screen.session.selection_mode):
        map_screen._relation_indicator_cache = None
        return

    key = (owner, player, map_screen._presentation_cache_revision)
    cached = map_screen._relation_indicator_cache
    if cached is not None and cached[0] == key:
        return

    their_factors, your_factors = queries.get_mutual_relation_breakdowns(
        owner, player, nation_data, map_screen.world.id_to_province)
    owner_name = queries.get_country_display_name(owner, nation_data)
    titles = (f"{owner_name}'s opinion of you", f"Your opinion of {owner_name}")
    opinions = []
    for title, factors in zip(titles, (their_factors, your_factors)):
        lines = tuple((_relation_factor_text(kind, detail), value) for kind, value, detail in factors if value)
        opinions.append((title, sum(value for _, value in lines), lines))
    map_screen._relation_indicator_cache = key, tuple(opinions)


def _relation_indicators(map_screen):
    cached = map_screen._relation_indicator_cache
    province = map_screen.selected_province
    if cached is None or not province or map_screen.session.selection_mode:
        return ()
    key = (province.get("owner"), map_screen.session.player_country, map_screen._presentation_cache_revision)
    return cached[1] if cached[0] == key else ()


def relation_indicator_at_position(map_screen, position):
    """Return the direction under the pointer, if its indicator is visible."""
    if _relation_indicators(map_screen):
        for index, rect in enumerate(RELATION_ROW_RECTS):
            if rect.collidepoint(position):
                return index
    return None


def _render_relation_value(font, value):
    color = c.COLOR_SUCCESS_GREEN if value > 0 else RELATION_NEGATIVE if value < 0 else c.UI_TEXT_LIGHT
    return font.render(f"{value:+d}" if value else "0", True, color)


def _draw_relation_breakdown(surface, font, opinion):
    title, _, lines = opinion
    line_height = font.get_linesize() + 2
    rect = pygame.Rect(dip_rect.x, RELATION_ROW_RECTS[-1].bottom, RELATION_DROPDOWN_WIDTH,
                       2 * RELATION_PADDING + (1 + max(1, len(lines))) * line_height)
    draw_pixel_panel(surface, rect, RELATION_BG, RELATION_BORDER, border_width=1)
    left, right = rect.left + RELATION_PADDING, rect.right - RELATION_PADDING
    y = rect.top + RELATION_PADDING
    surface.blit(font.render(fit_text(title, font, right - left), True, c.UI_TEXT_BRIGHT), (left, y))
    y += line_height
    if not lines:
        surface.blit(font.render("No active modifiers", True, c.UI_TEXT_LIGHT), (left, y))
    for label, value in lines:
        number = _render_relation_value(font, value)
        label = fit_text(label, font, right - left - number.get_width() - RELATION_PADDING)
        surface.blit(font.render(label, True, c.UI_TEXT_LIGHT), (left, y))
        surface.blit(number, (right - number.get_width(), y))
        y += line_height


def draw_relation_indicators(map_screen, surface):
    opinions = _relation_indicators(map_screen)
    if not opinions:
        return
    hovered = relation_indicator_at_position(map_screen, pygame.mouse.get_pos())
    font = map_screen.small_font
    for index, (rect, label, (_, score, _)) in enumerate(zip(RELATION_ROW_RECTS, RELATION_LABELS, opinions)):
        color = RELATION_HOVER_BG if index == hovered else RELATION_BG
        draw_pixel_panel(surface, rect, color, RELATION_BORDER, border_width=1)
        number = _render_relation_value(font, score)
        width = rect.width - 3 * RELATION_PADDING - number.get_width()
        caption = font.render(fit_text(label, font, width), True, c.UI_TEXT_BRIGHT)
        surface.blit(caption, caption.get_rect(midleft=(rect.left + RELATION_PADDING, rect.centery)))
        surface.blit(number, number.get_rect(midright=(rect.right - RELATION_PADDING, rect.centery)))
    if hovered is not None:
        _draw_relation_breakdown(surface, font, opinions[hovered])


def _volunteer_lists(map_screen, country):
    """(hosts, donors, notes) of the country's volunteers. The notes give the unit count of each donor.

    The count searches the map, so the lists change only with the selection, the viewer, or the map state.
    """
    visible = map_screen.visible_provinces
    key = (country, queries.get_viewing_country(map_screen), map_screen._presentation_cache_revision, visible)
    cached = map_screen._volunteer_list_cache
    if cached is not None and cached[0] == key:
        return cached[1]

    nation_data = map_screen.world.nation_data
    hosts, donors, notes = [], [], {}
    for host in volunteers.hosts_for(country, nation_data):
        count, exact = volunteers.known_unit_count(map_screen, country, host, visible)
        # A mission stays in the save until the next turn after its last unit dies.
        if count or not exact:
            hosts.append(host)
    for donor in volunteers.volunteers_from(country, nation_data):
        count, exact = volunteers.known_unit_count(map_screen, donor, country, visible)
        if count or not exact:
            donors.append(donor)
        if count:
            notes[donor] = count_label(count, "unit" if exact else "visible unit")
    map_screen._volunteer_list_cache = key, (hosts, donors, notes)
    return hosts, donors, notes


def _draw_country_list(map_screen, surface, y_offset, label, color, countries, notes=None):
    """Draw one titled country list of the diplomatic panel, or nothing when empty. Returns the next line's position.

    `notes` can give a country a second line.
    """
    if not countries:
        return y_offset
    surface.blit(map_screen.small_font.render(label, True, color), (dip_rect.x + 10, y_offset))
    y_offset += 20
    for country in countries:
        name = queries.get_country_display_name(country, map_screen.world.nation_data)
        surface.blit(map_screen.small_font.render(f" - {name}", True, c.UI_TEXT_LIGHT), (dip_rect.x + 10, y_offset))
        y_offset += 20
        if notes and country in notes:
            surface.blit(map_screen.small_font.render(f"   {notes[country]}", True, c.UI_TEXT_MUTED), (dip_rect.x + 10, y_offset))
            y_offset += 20
    return y_offset


def draw_unit_info(map_screen, surface):
    map_screen.scroll_state("diplomatic").content_rect = None
    if not map_screen.selected_province:
        return

    owner = map_screen.selected_province.get("owner", "Unclaimed")

    # --- Diplomatic Info (Faction & Wars) ---
    if owner not in c.UNPLAYABLE_NATIONS:
        # Diplomatic Box (Replaced Faction Box)
        pygame.draw.rect(surface, (40, 30, 40), dip_rect)
        pygame.draw.rect(surface, (150, 100, 250), dip_rect, 2)

        dip_title = map_screen.font.render(DIPLOMATIC_INFO_TITLE, True, c.COLOR_WHITE)
        surface.blit(dip_title, (dip_rect.x + 10, dip_rect.y + 10))

        # --- SCROLLABLE BODY ---
        # Faction rosters, puppet lists and war lists can all run long, so the
        # body below the title is clipped and scrolled with the mouse wheel
        # instead of being truncated with an "(...and more)" line.
        body_rect = pygame.Rect(dip_rect.x, dip_rect.y + 40, dip_rect.width, dip_rect.bottom - (dip_rect.y + 40))
        map_screen.scroll_state("diplomatic").content_rect = body_rect

        scroll_max = map_screen.diplomatic_scroll_max
        scroll_offset = max(0, min(map_screen.scroll_state("diplomatic").value, scroll_max))

        body_top = body_rect.y
        y_offset = body_top - scroll_offset

        with ui_bars.clip_scroll_region(surface, body_rect):
            # Guarantees are the first diplomatic fact: they decide who joins
            # a new war before factions or access do.
            nation_data = map_screen.world.nation_data
            for label, color, countries in (
                    ("Guaranteeing:", c.COLOR_GOLD_HIGHLIGHT, guarantees.guaranteed_targets(owner, nation_data)),
                    ("Guaranteed By:", (150, 200, 255), guarantees.guarantors_of(owner, nation_data)),
                    ("Military Attachés With:", (255, 180, 100), military_attaches.hosts_for(owner, nation_data)),
                    ("Hosts Attachés From:", (255, 210, 150), military_attaches.attaches_from(owner, nation_data))):
                y_offset = _draw_country_list(map_screen, surface, y_offset, label, color, countries)

            volunteer_hosts, volunteer_donors, volunteer_notes = _volunteer_lists(map_screen, owner)
            y_offset = _draw_country_list(map_screen, surface, y_offset, "Volunteers To:", (255, 180, 100), volunteer_hosts)
            y_offset = _draw_country_list(map_screen, surface, y_offset, "Volunteers From:", (255, 210, 150),
                                          volunteer_donors, volunteer_notes)

            faction_name = queries.get_country_faction(owner, map_screen.world.nation_data)

            if not faction_name:
                surface.blit(map_screen.small_font.render("No Faction", True, c.UI_TEXT_MUTED), (dip_rect.x + 10, y_offset))
                y_offset += 30
            else:
                y_offset = _draw_country_list(map_screen, surface, y_offset, faction_name, c.COLOR_SUCCESS_GREEN,
                                              queries.get_faction_members(faction_name, nation_data))

            # --- MAP PUPPET HIERARCHY ---
            master = map_screen.world.nation_data.get(owner, {}).get("master", "")
            if master:
                m_disp = map_screen.world.nation_data.get(master, {}).get("name", master)
                surface.blit(map_screen.small_font.render(f"Master: {m_disp}", True, (255, 150, 150)), (dip_rect.x + 10, y_offset))
                y_offset += 20

            y_offset = _draw_country_list(map_screen, surface, y_offset, "Puppets:", c.COLOR_GOLD_HIGHLIGHT,
                                          nation_data.get(owner, {}).get("puppets", []))

            # Keep war info so players know who this nation is fighting
            y_offset = _draw_country_list(map_screen, surface, y_offset, "At War With:", (255, 100, 100),
                                          queries.get_enemies(owner, nation_data))

            # Truces don't show up anywhere else, but they're the reason a
            # recent enemy can't be attacked again yet.
            truces = queries.get_active_truces(owner, map_screen.world.nation_data)
            if truces:
                surface.blit(map_screen.small_font.render("Truce With:", True, (200, 200, 100)), (dip_rect.x + 10, y_offset))
                y_offset += 20
                for t, turns_left in truces.items():
                    t_disp = queries.get_country_display_name(t, map_screen.world.nation_data)
                    surface.blit(map_screen.small_font.render(f" - {t_disp} ({count_label(turns_left, 'turn')})", True, c.UI_TEXT_LIGHT), (dip_rect.x + 10, y_offset))
                    y_offset += 20

            # --- MILITARY ACCESS, BOTH WAYS ---
            # Access is one-way and stored only on the granting side, so the two
            # directions list actual grants. Passage from a faction or master
            # does not give the country a grant it can cancel or revoke.
            for label, color, countries in (
                    ("Grants Passage To:", c.COLOR_GOLD_HIGHLIGHT,
                     queries.get_military_access_granted_by(owner, nation_data)),
                    ("Granted Passage Through:", (150, 200, 255),
                     queries.get_military_access_granted_to(owner, nation_data))):
                y_offset = _draw_country_list(map_screen, surface, y_offset, label, color, countries)

        # Re-derive the scroll limit from what was actually drawn this frame.
        content_height = (y_offset + scroll_offset) - body_top
        map_screen.diplomatic_scroll_max = max(0, content_height - body_rect.height)
        map_screen.scroll_state("diplomatic").value = min(scroll_offset, map_screen.diplomatic_scroll_max)

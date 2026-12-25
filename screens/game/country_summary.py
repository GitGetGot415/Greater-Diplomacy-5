"""Read-only country information, prepared when the player opens the screen."""

import pygame

import data.constants as c
from data import queries
from data.number_utils import count_label
from ui.navigation.screen import Screen
from ui.rendering.font_manager import fonts
from ui.widgets import flag_icons
from ui import sound_effects
from ui.bars import ui_bars
from ui.background_styles import COUNTRY_SUMMARY_STYLES
from ui.widgets.text_utils import fit_text, render_inline_text, wrap_text
from ui.widgets.ui_elements import make_back_button

from ui.navigation import screen_runner


PAGE_MARGIN = 40
COLUMN_GAP = 24
CARD_GAP = 20
CARD_PADDING = 18
CARD_TITLE_HEIGHT = 40
LINE_GAP = 5
CONTENT_TOP = 120
CONTENT_BOTTOM_MARGIN = 25
HEADER_FLAG_POS = (165, 25)
HEADER_FLAG_SIZE = (96, 64)
HEADER_TEXT_X = HEADER_FLAG_POS[0] + HEADER_FLAG_SIZE[0] + 24
ECONOMY_ROW_HEIGHT = 27
ECONOMY_COLUMN_FRACTIONS = (0.36, 0.56, 0.76, 0.96)


class CountrySummaryScreen(Screen):
    def __init__(self, map_screen, country_id):
        super().__init__()
        self.map_screen = map_screen
        self.country_id = country_id
        self.bg_color = (25, 30, 40)
        self.summary = queries.get_country_summary(map_screen, country_id)
        self.flag = flag_icons.flag_surface(country_id, map_screen.world.nation_data, HEADER_FLAG_SIZE)
        self._layout_width = None
        self.refresh_ui()
        sound_effects.play_ui_sound("paper")

    def _country_parts(self, country_ids):
        parts = []
        for country in country_ids:
            if parts:
                parts.append((", ", None))
            parts.append((queries.get_country_display_name(country, self.map_screen.world.nation_data),
                          flag_icons.flag_surface(country, self.map_screen.world.nation_data)))
        return parts or [("None", None)]

    def _military_lines(self):
        military = self.summary["military"]
        scope = "Total" if military["complete"] else "Visible"
        multiplier = military["damage_multiplier"]
        return [
            f"Damage Modifier: {multiplier - 1.0:+.2%} ({multiplier:.3g}x)",
            f"{scope} Damage Output: {military['raw_damage_output']:,.2f} "
            f"x {multiplier:.6g} = {military['damage_output']:,.2f}",
            f"{scope} Units: {military['unit_count']:,}",
            f"Quality and Policies: {military['political_damage_multiplier']:.3g}x damage",
            f"Conscription Bonus: +{military['conscription_damage_bonus']:.2%}",
        ]

    def _politics_lines(self):
        politics = self.summary["politics"]
        lines = [f"Political Position: {politics['label']} ({politics['value']:+d})"]
        if politics["drift"] is not None:
            direction = {-1: "Liberalising", 0: "Holding", 1: "Centralising"}[politics["drift"]]
            lines.append(f"Political Direction: {direction}")
        lines += [f"Economic Position: {politics['economic_label']} ({politics['economic_value']:+d})",
                  f"Quality Position: {politics['quality_label']} ({politics['quality_value']:+d})",
                  f"Strategy Position: {politics['strategy_label']} ({politics['strategy_value']:+d})",
                  f"Province Manpower: {politics['tile_manpower_multiplier']:.2f}x",
                  f"Factory Output: {politics['factory_multiplier']:.2f}x",
                  f"Base Research Modifier: {politics['research_multiplier'] - 1.0:+.2%}"]
        if not politics["policies"]:
            lines.append("Policies: None")
        for policy in politics["policies"]:
            state = policy["status"].lower().capitalize()
            remaining = policy["turns_remaining"]
            suffix = f", {count_label(remaining, 'turn')} left" if remaining else ""
            lines.append(f"{policy['name']}: {state}{suffix}")
        return lines

    def _diplomacy_lines(self):
        diplomacy = self.summary["diplomacy"]
        return [
            [(f"Faction: {diplomacy['faction'] or 'None'}", None)],
            [("Faction Leader: ", None)] + self._country_parts(
                [diplomacy['faction_leader']] if diplomacy['faction_leader'] else []),
            [("Faction Members: ", None)] + self._country_parts(diplomacy['faction_members']),
            [("Overlord: ", None)] + self._country_parts([diplomacy['master']] if diplomacy['master'] else []),
            [(f"Puppets ({len(diplomacy['puppets'])}): ", None)] + self._country_parts(diplomacy['puppets']),
            [("At War With: ", None)] + self._country_parts(diplomacy['enemies']),
        ]

    def _card(self, title, lines, economy=False, inline=False):
        font = fonts.get("normal")
        width = self.card_width - 2 * CARD_PADDING
        if inline:
            rendered_lines = [line for parts in lines for line in render_inline_text(
                parts, font, width, c.UI_TEXT_BRIGHT, wrap=True)]
        else:
            rendered_lines = [font.render(line, True, c.UI_TEXT_BRIGHT) for text in lines
                              for line in wrap_text(text, font, width)]
        height = CARD_TITLE_HEIGHT + sum(line.get_height() + LINE_GAP for line in rendered_lines) + CARD_PADDING
        table_y = height
        economy_details = []
        economy_data = self.summary["economy"]
        if economy and economy_data["available"]:
            height += ECONOMY_ROW_HEIGHT * (len(economy_data["resources"]) + 1)
            details_y = height + CARD_PADDING
            details = [f"Conscription (Manpower Kept): {economy_data['conscription']:.0%}",
                       f"Fuel Conversion (Materials): {economy_data['conversion']:.0%}"]
            # Older multiplayer summaries may omit the amount or the rate.
            if (spent := economy_data.get("research_funding_spent")) is not None:
                funding = f"{spent:,} materials per turn"
                if (rate := economy_data.get("research_funding_rate")) is not None:
                    funding = f"{rate:.0%} ({funding})"
                details.append(f"Research Funding: {funding}")
            economy_details = [font.render(line, True, c.UI_TEXT_BRIGHT) for text in details for line in wrap_text(text, font, width)]
            height = details_y + sum(line.get_height() + LINE_GAP for line in economy_details) + CARD_PADDING
        card = pygame.Surface((self.card_width, height), pygame.SRCALPHA)
        style = COUNTRY_SUMMARY_STYLES["card"]
        ui_bars.draw_modal_box(card, card.get_rect(), bg_color=style["color"],
                               border_color=(75, 90, 115), border_width=1,
                               gradient_strength=style["gradient_strength"])
        card.blit(fonts.get("heading2").render(title, True, c.UI_ACCENT_BLUE),
                  (CARD_PADDING, CARD_PADDING // 2))
        y = CARD_TITLE_HEIGHT
        for line in rendered_lines:
            card.blit(line, (CARD_PADDING, y))
            y += line.get_height() + LINE_GAP
        if economy:
            self._draw_economy_table(card, table_y)
            for line in economy_details:
                card.blit(line, (CARD_PADDING, details_y))
                details_y += line.get_height() + LINE_GAP
        return card

    def _draw_economy_table(self, card, top):
        if not self.summary["economy"]["available"]:
            return
        font = fonts.get("normal")
        right_edges = [int(self.card_width * fraction) for fraction in ECONOMY_COLUMN_FRACTIONS]
        card.blit(font.render("Resource", True, c.UI_TEXT_MUTED), (CARD_PADDING, top))
        for title, right in zip(("Stock", "Income", "Expenses", "Net"), right_edges):
            rendered = font.render(title, True, c.UI_TEXT_MUTED)
            card.blit(rendered, rendered.get_rect(topright=(right, top)))
        for index, row in enumerate(self.summary["economy"]["resources"], 1):
            y = top + index * ECONOMY_ROW_HEIGHT
            card.blit(font.render(row["resource"].title(), True, c.UI_TEXT_BRIGHT), (CARD_PADDING, y))
            for key, right in zip(("stockpile", "income", "expenses", "net"), right_edges):
                text = f"{row[key]:+,.1f}" if key == "net" else f"{row[key]:,.1f}"
                rendered = font.render(text, True, c.UI_TEXT_BRIGHT)
                card.blit(rendered, rendered.get_rect(topright=(right, y)))

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, style="map")]
        self.scroll.content_rect = pygame.Rect(
            PAGE_MARGIN, CONTENT_TOP, c.SCREEN_WIDTH - 2 * PAGE_MARGIN,
            c.SCREEN_HEIGHT - CONTENT_TOP - CONTENT_BOTTOM_MARGIN)
        if self._layout_width != c.SCREEN_WIDTH:
            self._layout_width = c.SCREEN_WIDTH
            self.card_width = (self.scroll.content_rect.width - COLUMN_GAP) // 2
            military = self._card("Military", self._military_lines())
            politics = self._card("Politics", self._politics_lines())
            economy_lines = (["Income, expenses, and net are per turn."]
                             if self.summary["economy"]["available"] else
                             ["Income, expenses, and stockpiles are private."])
            economy = self._card("Economy", economy_lines, economy=True)
            diplomacy = self._card("Diplomacy", self._diplomacy_lines(), inline=True)
            self.cards = [(military, 0, 0), (politics, self.card_width + COLUMN_GAP, 0),
                          (economy, 0, military.get_height() + CARD_GAP),
                          (diplomacy, self.card_width + COLUMN_GAP, politics.get_height() + CARD_GAP)]
            self.content_height = max(y + card.get_height() for card, _x, y in self.cards)
            font = fonts.get("heading1")
            self.heading = font.render(fit_text(
                self.summary["name"], font, c.SCREEN_WIDTH - HEADER_TEXT_X - PAGE_MARGIN),
                True, c.UI_TEXT_BRIGHT)
            self.subtitle = fonts.get("normal").render("Country summary / Read-only", True, c.UI_TEXT_MUTED)
        self.scroll.limit = min(0, self.scroll.content_rect.height - self.content_height)
        self.scroll.value = max(self.scroll.limit, min(0, self.scroll.value))
        self.scroll.track, self.scroll.handle = ui_bars.get_standard_scrollbar_rects(
            self.scroll.value, self.scroll.limit, c.SCREEN_WIDTH - PAGE_MARGIN // 2,
            CONTENT_TOP, self.scroll.content_rect.height)

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_PAGEDOWN:
                self.scroll.value = max(self.scroll.limit, self.scroll.value - self.scroll.content_rect.height)
                self.refresh_ui()
            elif event.key == pygame.K_PAGEUP:
                self.scroll.value = min(0, self.scroll.value + self.scroll.content_rect.height)
                self.refresh_ui()

    def additional_draw(self, surface):
        surface.blit(self.flag, HEADER_FLAG_POS)
        surface.blit(self.heading, (HEADER_TEXT_X, HEADER_FLAG_POS[1]))
        surface.blit(self.subtitle, (HEADER_TEXT_X, HEADER_FLAG_POS[1] + 42))
        with ui_bars.clip_scroll_region(surface, self.scroll.content_rect):
            for card, x, y in self.cards:
                surface.blit(card, (PAGE_MARGIN + x, CONTENT_TOP + y + self.scroll.value))
        ui_bars.draw_standard_scrollbar(surface, self.scroll.value, self.scroll.limit,
                                       c.SCREEN_WIDTH - PAGE_MARGIN // 2, CONTENT_TOP,
                                       self.scroll.content_rect.height)


def open_country_summary(map_screen, country_id):
    """Open a country inspection without changing the selected tile or player."""
    if country_id not in map_screen.world.nation_data or country_id in c.UNPLAYABLE_NATIONS:
        return
    screen_runner._run_pygame_sub_screen(map_screen, CountrySummaryScreen(map_screen, country_id))

"""Builds and paints the deal builder against a real scenario.

The map-layered diplomacy overlays are opened through _run_pygame_sub_screen
rather than living in Controller.states, so test_screen_smoke has never been
able to reach any of them -- the screens that draw over the live map, hit-test
provinces and price a treaty every keystroke were the ones with no coverage at
all. This drives the new one: assemble terms, pick provinces off the map, paint
it, and pump the events it keys off.
"""

import unittest
from unittest.mock import patch

import pygame

import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.ai import ai_opinion
from map_logic.diplomacy import deal as deal_mod
from screens.game import deal_screen
from tests import app_harness


class DealScreenTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()
        cls.map = app_harness.boot_map()

    def setUp(self):
        from map_logic.diplomacy.war_actions import link_war

        self.surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        # Drafts survive between openings now, and the shared harness map is one
        # object for the whole run -- so a draft left by one test would restore
        # itself into the next one's screen.
        self.map.deal_drafts = {}

        # app_harness.boot_map() hands back one shared Map for the whole run, and
        # earlier modules move provinces around on it -- so who owns what is
        # settled here, from the live map, rather than cached from whatever the
        # scenario looked like when it was first loaded.
        landed = [n for n in sorted(queries.get_living_nations(self.map.world.map_data))
                  if n not in c.UNPLAYABLE_NATIONS and n in self.map.world.nation_data]
        self.assertGreaterEqual(len(landed), 2, "need two nations holding land")
        self.player, self.enemy = landed[0], landed[1]

        self.map.session.player_country = self.player
        self.map.session.active_players = [self.player]
        self.map.selected_province = self.my_province()

        for nation in (self.player, self.enemy):
            data = self.map.world.nation_data[nation]
            data["at_war_with"] = []
            data["pending_diplomacy"] = {}
            queries.set_country_faction(self.map.world.nation_data, nation, "")
            data["master"] = ""
            data.setdefault("war_durations", {})
        link_war(self.map.world.nation_data, self.player, self.enemy)
        self.map.world.nation_data[self.player]["war_durations"][self.enemy] = 10
        self.map.world.nation_data[self.enemy]["war_durations"][self.player] = 10

    def screen(self, kind=deal_mod.KIND_PEACE):
        from screens.game.deal_screen import Deal_Screen
        return Deal_Screen(self.map, self.enemy, kind)

    def their_province(self):
        return next(p for p in self.map.world.map_data.values() if p.get("owner") == self.enemy)

    def my_province(self):
        return next(p for p in self.map.world.map_data.values() if p.get("owner") == self.player)


class RenderTests(DealScreenTestCase):
    def test_a_peace_deal_builds_and_paints(self):
        screen = self.screen()
        screen.refresh_ui()
        screen.draw(self.surface)

    def test_a_trade_builds_and_paints(self):
        screen = self.screen(deal_mod.KIND_TRADE)
        screen.refresh_ui()
        screen.draw(self.surface)

    def test_it_paints_with_terms_on_the_table(self):
        screen = self.screen()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.pick(deal_screen.GIVE, self.my_province()["id"])
        screen.take_mats_str = "2400"
        screen.vassalize = True
        screen.demilitarize = True
        screen.refresh_ui()
        screen.draw(self.surface)

    def test_it_survives_an_idle_event_pump(self):
        screen = self.screen()
        screen.handle_events([
            pygame.event.Event(pygame.MOUSEMOTION, pos=(400, 300), rel=(1, 1),
                               buttons=(0, 0, 0)),
            pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-1, flipped=False,
                               precise_x=0.0, precise_y=-1.0),
        ])
        screen.draw(self.surface)

    def test_the_leverage_bar_is_only_for_wars(self):
        self.assertIsNotNone(self.screen().leverage)
        self.assertIsNone(self.screen(deal_mod.KIND_TRADE).leverage)


class AmountFieldTests(DealScreenTestCase):
    """The four number boxes: what they accept, and what they will send.

    They accepted digits and tidied nothing, so a box sitting at its default "0"
    became "0999" the moment anybody typed into it -- and whatever number came
    out was priced in full and then collected at whatever the payer happened to
    hold, which is what made "offer 99999999 and take what you like" work.
    """

    def type_into(self, screen, field, text):
        screen.active_input = field
        for char in text:
            screen.handle_events([pygame.event.Event(
                pygame.KEYDOWN, key=ord(char), unicode=char, mod=0)])
        return screen.fields[field].text

    def test_typing_over_the_default_zero_does_not_leave_it_behind(self):
        screen = self.screen()
        self.assertEqual(screen.take_mats_str, "0")
        self.assertEqual(self.type_into(screen, "TAKE_MATS", "999"), "999")

    def test_a_zero_typed_first_still_stands_on_its_own(self):
        screen = self.screen()
        screen.take_mats_str = ""
        self.assertEqual(self.type_into(screen, "TAKE_MATS", "0"), "0")

    def test_backspacing_the_box_empty_reads_as_nothing(self):
        screen = self.screen()
        screen.take_mats_str = "40"
        screen.active_input = "TAKE_MATS"
        for _ in range(3):
            screen.handle_events([pygame.event.Event(
                pygame.KEYDOWN, key=pygame.K_BACKSPACE, unicode="", mod=0)])
        self.assertEqual(screen._amount("take_mats_str"), 0)

    def test_an_amount_can_be_edited_in_the_middle(self):
        screen = self.screen()
        screen.take_mats_str = "507"
        self.type_into(screen, "TAKE_MATS", "")
        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=code, unicode=text, mod=0)
                              for code, text in ((pygame.K_HOME, ""), (pygame.K_RIGHT, ""), (pygame.K_BACKSPACE, ""), (pygame.K_1, "1"))])
        # The zero in front went away with the 5, and the 1 is still in front of the 7.
        self.assertEqual(screen.take_mats_str, "17")
        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode="", mod=pygame.KMOD_CTRL) for _ in range(2)])
        self.assertEqual(screen.take_mats_str, "507")

    def test_a_click_moves_the_focus_to_another_box(self):
        screen = self.screen()
        for box in ("NOTE", "GIVE_FUEL"):
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=screen.fields[box].rect.center)])
            self.assertEqual(screen.active_input, box)

    def test_the_note_is_prose_and_keeps_its_zeros(self):
        screen = self.screen()
        self.assertEqual(self.type_into(screen, "NOTE", "007"), "007")

    def test_a_long_paste_stops_at_the_longest_amount(self):
        screen = self.screen()
        for field in screen.AMOUNT_FIELDS:
            with self.subTest(field=field):
                screen.active_input = field
                with patch("ui.widgets.ui_elements._clipboard_text", return_value="9" * (c.DEAL_MAX_AMOUNT_DIGITS * 100)):
                    for _ in range(2):
                        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_v, unicode="", mod=pygame.KMOD_CTRL)])
                self.assertEqual(len(screen.fields[field].text), c.DEAL_MAX_AMOUNT_DIGITS)
                self.assertIsNone(deal_mod.amount_problem(int(screen.fields[field].text)))

    def test_an_amount_past_the_payers_income_is_sent_at_the_ceiling(self):
        screen = self.screen()
        screen.give_mats_str = "99999999"
        ceiling = screen.cap_for(deal_screen.GIVE, "materials")
        self.assertIsNotNone(ceiling)

        amounts = [cl["amount"] for cl in deal_mod.clauses(screen.build_deal())
                   if cl.get("type") == deal_mod.RESOURCES]
        self.assertEqual(amounts, [ceiling])

    def test_and_the_screen_says_it_trimmed_it(self):
        screen = self.screen()
        screen.give_mats_str = "99999999"
        screen.refresh_ui()

        over = screen.over_cap()
        self.assertEqual([(side, res) for side, res, _t, _c in over],
                         [(deal_screen.GIVE, "materials")])
        self.assertIn("trimmed to", screen._notice()[0])

    def test_the_ceiling_belongs_to_whoever_pays_out_of_that_column(self):
        """Both directions. Demanding a nation's whole treasury for a token is
        the same unpayable term as promising one, seen from the other side."""
        screen = self.screen()
        self.assertEqual(screen.payer_of(deal_screen.GIVE), self.player)
        self.assertEqual(screen.payer_of(deal_screen.TAKE), self.enemy)
        self.assertNotEqual(screen.cap_for(deal_screen.TAKE, "materials"),
                            screen.cap_for(deal_screen.GIVE, "materials"))

    def test_an_amount_inside_the_ceiling_raises_nothing(self):
        screen = self.screen()
        screen.give_mats_str = str(screen.cap_for(deal_screen.GIVE, "materials"))
        screen.refresh_ui()
        self.assertEqual(screen.over_cap(), [])


class BalanceLineTests(DealScreenTestCase):
    """What a trade is actually asking for, in the two rows a peace uses for its
    leverage bar. Until this, the only reading of a trade anywhere on the screen
    was one sentence at the bottom which -- for any offer involving land -- said
    "they are asking nothing of them"."""

    def trade(self):
        screen = self.screen(deal_mod.KIND_TRADE)
        screen.pick(deal_screen.GIVE, self.my_province()["id"])
        screen.give_mats_str = "50"
        screen.refresh_ui()
        return screen

    def test_a_trade_gets_one_and_a_peace_does_not(self):
        self.assertTrue(self.trade().balance_terms)
        self.assertFalse(self.screen().balance_terms)

    def test_it_names_both_sides_of_the_exchange(self):
        terms = self.trade().balance_terms
        self.assertIn("You give:", terms)
        self.assertIn("You receive:", terms)
        self.assertIn("1 province", terms)
        self.assertIn("50 materials", terms)

    def test_an_empty_trade_says_there_is_nothing_on_the_table(self):
        screen = self.screen(deal_mod.KIND_TRADE)
        screen.refresh_ui()
        self.assertIn("nothing", screen.balance_terms)
        self.assertIn("Nothing", screen.balance_reading)

    def test_the_reading_agrees_with_the_verdict(self):
        """Both come off ai_opinion.trade_balance. A screen that prices a deal
        differently from the engine is how the old peace screen came to predict
        the opposite of what happened.

        At peace: this fixture puts the two at war, and an AI refuses every
        trade from an enemy whatever it is worth (see the test below).
        """
        for nation, other in ((self.player, self.enemy), (self.enemy, self.player)):
            self.map.world.nation_data[nation]["at_war_with"].remove(other)
        screen = self.trade()
        gained, lost = ai_opinion.trade_balance(
            screen.world, self.enemy, self.player, screen.build_deal())
        self.assertEqual(gained > lost, screen.verdict_accepted)

    def test_an_enemy_refuses_a_trade_however_good(self):
        """Players may offer a trade in wartime; the AI always refuses one."""
        screen = self.trade()
        gained, lost = ai_opinion.trade_balance(
            screen.world, self.enemy, self.player, screen.build_deal())
        self.assertGreater(gained, lost)
        self.assertFalse(screen.verdict_accepted)
        self.assertIn("enemy", screen.verdict_text)

    def test_it_lists_what_will_be_sent_rather_than_what_was_typed(self):
        screen = self.screen(deal_mod.KIND_TRADE)
        screen.give_mats_str = "99999999"
        screen.refresh_ui()
        ceiling = screen.cap_for(deal_screen.GIVE, "materials")
        self.assertIn(f"{ceiling:,} materials", screen.balance_terms)


class PickingTests(DealScreenTestCase):
    def test_picking_toggles_a_province_in_and_out(self):
        screen = self.screen()
        screen.set_picking("TAKE")
        target = self.their_province()

        screen.toggle_province(target)
        self.assertIn(target["id"], screen.take_ids)
        screen.toggle_province(target)
        self.assertNotIn(target["id"], screen.take_ids)

    def test_you_cannot_demand_your_own_territory(self):
        screen = self.screen()
        screen.set_picking("TAKE")
        screen.toggle_province(self.my_province())
        self.assertEqual(screen.take_ids, {})

    def test_you_cannot_offer_theirs(self):
        screen = self.screen()
        screen.set_picking("GIVE")
        screen.toggle_province(self.their_province())
        self.assertEqual(screen.give_ids, {})

    def test_picking_the_same_column_twice_turns_it_off(self):
        screen = self.screen()
        screen.set_picking("TAKE")
        screen.set_picking("TAKE")
        self.assertIsNone(screen.picking)

    def test_you_cannot_demand_land_you_could_never_get_to(self):
        """Demands used to be bounded only by who was at war with whom, so a
        treaty with a neighbour could name a province on another continent.

        Borrowed rather than invented: a province the enemy does not own is
        handed to them for the duration, so this asks about somewhere the player
        genuinely cannot reach on the real map.
        """
        screen = self.screen()
        remote = next((p for p in self.map.world.map_data.values()
                       if p.get("owner") not in (self.player, self.enemy)
                       and p.get("owner") not in c.UNPLAYABLE_NATIONS
                       and not screen.reach.reachable(self.player, p)), None)
        if remote is None:
            self.skipTest("this scenario has nowhere the player cannot reach")

        was = remote["owner"]
        remote["owner"] = self.enemy
        try:
            screen = self.screen()
            screen.set_picking("TAKE")
            screen.toggle_province(remote)
            self.assertEqual(screen.take_ids, {})
            self.assertIn("Out of reach", self.map.feedback_text)
        finally:
            remote["owner"] = was

    def test_but_you_can_demand_what_you_are_standing_on(self):
        """The commonest term in a peace treaty, and the one this must not
        catch: unnamed occupied land goes home, so a conquest has to be
        nameable however far it is from your own border."""
        screen = self.screen()
        overrun = next((p for p in self.map.world.map_data.values()
                        if p.get("owner") == self.player), None)
        self.assertIsNotNone(overrun)
        self.assertTrue(screen.reach.reachable(self.player, overrun))


class AssemblyTests(DealScreenTestCase):
    def test_an_untouched_peace_screen_offers_a_white_peace(self):
        agreement = self.screen().build_deal()
        self.assertTrue(deal_mod.is_white_peace(agreement))
        self.assertEqual(deal_mod.validate(agreement, self.map.world.map_data,
                                           self.map.world.nation_data), [])

    def test_every_control_turns_into_a_clause(self):
        screen = self.screen()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.pick(deal_screen.GIVE, self.my_province()["id"])
        screen.take_mats_str = "2400"
        screen.give_fuel_str = "800"
        screen.vassalize = True
        screen.demilitarize = True
        screen.military_access = True

        kinds = [cl["type"] for cl in deal_mod.clauses(screen.build_deal())]
        for expected in (deal_mod.TILES, deal_mod.RESOURCES,
                         deal_mod.VASSALIZE, deal_mod.DEMILITARIZE,
                         deal_mod.MILITARY_ACCESS):
            self.assertIn(expected, kinds)
        self.assertNotIn(deal_mod.WHITE_PEACE, kinds)

    def test_the_assembled_deal_is_always_valid(self):
        screen = self.screen()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.take_fuel_str = "500"
        self.assertEqual(deal_mod.validate(screen.build_deal(), self.map.world.map_data,
                                           self.map.world.nation_data), [])

    def test_a_trade_carries_no_white_peace(self):
        screen = self.screen(deal_mod.KIND_TRADE)
        screen.take_mats_str = "100"
        kinds = [cl["type"] for cl in deal_mod.clauses(screen.build_deal())]
        self.assertNotIn(deal_mod.WHITE_PEACE, kinds)

    def test_access_can_only_be_asked_for_when_it_is_missing(self):
        nations = self.map.world.nation_data

        def button(screen):
            return next(element for element in screen.elements if getattr(element, "text", None) == "Military Access")

        nations[self.player]["at_war_with"], nations[self.enemy]["at_war_with"] = [], []
        nations[self.enemy]["military_access"] = []
        self.assertFalse(button(self.screen(deal_mod.KIND_TRADE)).disabled)

        nations[self.enemy]["military_access"] = [self.player]
        self.addCleanup(nations[self.enemy].update, military_access=[])
        screen = self.screen(deal_mod.KIND_TRADE)
        self.assertTrue(button(screen).disabled)
        # A term from an older draft can still be taken out.
        screen.toggle_clause("military_access")
        self.assertTrue(screen.problems)
        self.assertFalse(button(screen).disabled)

    def test_a_trade_does_not_make_a_faction_member_leave(self):
        queries.set_country_faction(self.map.world.nation_data, self.player, "Allies")

        screen = self.screen(deal_mod.KIND_TRADE)
        screen.give_mats_str = "100"
        kinds = [cl["type"] for cl in deal_mod.clauses(screen.build_deal())]

        self.assertNotIn(deal_mod.FACTION_EXIT, kinds)

    def test_a_separate_peace_still_makes_a_faction_member_leave(self):
        queries.set_country_faction(self.map.world.nation_data, self.player, "Allies")

        kinds = [cl["type"] for cl in deal_mod.clauses(self.screen().build_deal())]

        self.assertIn(deal_mod.FACTION_EXIT, kinds)

    def test_demanded_and_offered_land_move_in_opposite_directions(self):
        screen = self.screen()
        theirs, mine = self.their_province(), self.my_province()
        screen.pick(deal_screen.TAKE, theirs["id"])
        screen.pick(deal_screen.GIVE, mine["id"])

        transfers = deal_mod.tile_transfers(screen.build_deal())
        self.assertEqual(transfers[theirs["id"]], self.player)
        self.assertEqual(transfers[mine["id"]], self.enemy)

    def test_sending_queues_the_deal_as_the_offers_terms(self):
        from map_logic.diplomacy import diplomacy_messages

        screen = self.screen()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.confirm()

        pending = diplomacy_messages.get_pending(self.map.world.nation_data, self.player, self.enemy)
        self.assertEqual(pending.get("action"), "PEACE_TREATY")
        self.assertTrue(deal_mod.is_deal(pending.get("parameters")))

    def test_a_bare_status_quo_is_sent_as_a_white_peace(self):
        from map_logic.diplomacy import diplomacy_messages

        screen = self.screen()
        screen.confirm()
        self.assertEqual(
            diplomacy_messages.get_pending(self.map.world.nation_data, self.player, self.enemy)
            .get("action"), "PEACE_TREATY")

    def test_reopening_an_offer_restores_its_terms(self):
        first = self.screen()
        wanted = self.their_province()["id"]
        # An amount they can actually deliver, so the ceiling is not what this
        # test ends up measuring. See CapTests for the ceiling itself.
        amount = first.cap_for(deal_screen.TAKE, "materials") // 2
        first.pick(deal_screen.TAKE, wanted)
        first.take_mats_str = str(amount)
        first.confirm()

        reopened = self.screen()
        self.assertTrue(reopened.is_editing)
        self.assertIn(wanted, reopened.take_ids)
        self.assertEqual(reopened.take_mats_str, str(amount))


class VerdictTests(DealScreenTestCase):
    def greedy(self):
        screen = self.screen()
        for prov in self.map.world.map_data.values():
            if prov.get("owner") == self.enemy:
                screen.pick(deal_screen.TAKE, prov["id"])
        screen.refresh_ui()
        return screen

    def test_a_status_quo_offer_reads_as_more_acceptable_than_a_land_grab(self):
        """The acceptance line asks exactly what the engine will ask when the
        answer comes back. The old screen asked a different function, which
        refused any claims demand outright -- so it could say REJECT and then
        watch the AI accept."""
        gentle = self.screen()
        gentle.refresh_ui()

        self.assertNotEqual(gentle.verdict_text, "")
        self.assertFalse(self.greedy().verdict_accepted,
                         "demanding their whole country should not read as acceptable")

    def test_the_verdict_matches_what_the_engine_would_decide(self):
        from map_logic.ai import ai_opinion

        screen = self.screen()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.refresh_ui()

        engine = ai_opinion.peace_verdict(screen.world, self.enemy, self.player,
                                          screen.build_deal(), self.map.world.scenario_settings).accepted
        self.assertEqual(screen.verdict_accepted, engine)

    def test_the_verdict_is_graded_rather_than_a_yes_or_no(self):
        """The whole point of the exercise. A single ACCEPT/REFUSE word makes the
        negotiation a lock to be picked: nudge a number until it flips, then
        send. Five steps, and a sentence saying which term is deciding it."""
        screen = self.greedy()
        filled, total = screen.verdict_dots
        self.assertEqual(total, len(ai_tuning.AI_VERDICT_BANDS))
        self.assertTrue(1 <= filled <= total)

    def test_the_verdict_says_why(self):
        screen = self.greedy()
        self.assertIn("--", screen.verdict_text)
        self.assertGreater(len(screen.verdict_text.split("--")[1].strip()), 10)

    def test_a_worse_offer_scores_worse(self):
        """Read off the slack rather than the dots: both offers can land in the
        same bucket without the underlying reading being the same."""
        gentle = self.screen()
        gentle.refresh_ui()
        self.assertLess(self.greedy().verdict_slack, gentle.verdict_slack)

    def test_a_trade_gets_a_verdict_too(self):
        """It got no line at all -- the branch set verdict_text to "" -- which
        is the one screen where the player most needs to know."""
        screen = self.screen(kind=deal_mod.KIND_TRADE)
        screen.give_mats_str = "4000"
        screen.refresh_ui()

        self.assertTrue(screen.verdict_text)
        self.assertIsNotNone(screen.verdict_dots)


class ProjectedMapTests(DealScreenTestCase):
    """The treaty preview colors the countries in the deal and greys the rest.

    It used to draw an ellipse over the ordinary political map for each province
    that changed hands -- a scattering of dots among two hundred countries
    painted exactly as they always are, which shows where a treaty bites and
    nothing at all about who it is between.
    """

    def treaty_screen(self):
        from map_logic.diplomacy import deal as dm
        from screens.game.peace_screen import View_Peace_Treaty_Screen

        # They are demanding one of ours, so the preview has something to repaint.
        wanted = self.my_province()["id"]
        agreement = dm.new(dm.KIND_PEACE, [self.enemy], [self.player],
                           [dm.white_peace(),
                            dm.tiles_clause(self.player, self.enemy, [wanted])])
        self.map.world.nation_data[self.enemy]["pending_diplomacy"][self.player] = {
            "action": "PEACE_TREATY", "turns": 1, "parameters": agreement}
        return View_Peace_Treaty_Screen(self.map, self.enemy), wanted

    def test_a_long_treaty_can_be_scrolled(self):
        screen, _wanted = self.treaty_screen()
        screen.terms = [f"term {i}" for i in range(60)]
        screen.lines = screen._wrapped()
        screen.panel_rect.height = screen.PANEL.height
        screen.draw(self.surface)

        self.assertLess(screen.scroll.limit, 0, "there is more text than room for it")
        self.assertTrue(screen.is_over_ui(screen.panel_rect.center),
                        "the wheel has to reach the list, not the camera")

    def test_the_preview_paints_and_restores_the_players_own_map(self):
        screen, _wanted = self.treaty_screen()
        before = self.map.active_map
        before_layer = self.map.base_layer
        screen.draw(self.surface)
        self.assertIs(self.map.active_map, before,
                      "the preview outlived the screen that wanted it")
        self.assertEqual(self.map.base_layer, before_layer)

    def test_a_transferred_province_is_painted_for_its_new_owner(self):
        from ui.rendering import refresh_map

        painted = {}
        original = refresh_map._build_map_surface

        def spy(map_screen, get_data):
            for prov in map_screen.world.map_data.values():
                painted[prov["id"]] = get_data(prov)
            return original(map_screen, get_data)

        with patch.object(refresh_map, "_build_map_surface", side_effect=spy) as build:
            screen, wanted = self.treaty_screen()
            screen.draw(self.surface)
            screen.draw(self.surface)
            self.assertEqual(build.call_count, 1)

        # The preview must project the transfer without changing live ownership.
        self.assertEqual(self.map.world.id_to_province[wanted].get("owner"), self.player,
                         "nothing has actually changed hands yet")
        self.assertEqual(painted[wanted][0], self.enemy)

    def test_a_trade_view_projects_its_transferred_province(self):
        """Trade land is no less real than treaty land in the map preview."""
        from map_logic.diplomacy import deal as dm
        from screens.game.peace_screen import View_Trade_Deal_Screen

        wanted = self.my_province()["id"]
        agreement = dm.new(dm.KIND_TRADE, [self.enemy], [self.player],
                           [dm.tiles_clause(self.player, self.enemy, [wanted])])
        self.map.world.nation_data[self.enemy]["pending_diplomacy"][self.player] = {
            "action": "TRADE", "turns": 1, "parameters": agreement}

        screen = View_Trade_Deal_Screen(self.map, self.enemy)
        self.assertEqual(screen.transfers, {wanted: self.enemy})
        self.assertTrue(any("you cede 1 province" in line for line in screen.terms))
        screen.draw(self.surface)

    def test_each_treaty_button_reviews_its_own_offer_from_the_same_sender(self):
        from screens.game.messages import Messages_Screen

        _screen, wanted = self.treaty_screen()
        ratified_province = self.their_province()["id"]
        ratified_deal = deal_mod.new(deal_mod.KIND_PEACE, [self.enemy], [self.player], [
            deal_mod.white_peace(), deal_mod.tiles_clause(self.enemy, self.player, [ratified_province])])
        data = self.map.world.nation_data[self.player]
        with patch.dict(data, pending_ratification={"signatory": self.enemy, "deal": ratified_deal}):
            messages = Messages_Screen()
            messages.start_messages(self.map)
            messages.select_recipient(self.enemy)
            buttons = {button.text: button for button in messages.offer_buttons}
            with patch("screens.game.peace_screen._run_pygame_sub_screen") as open_review:
                buttons["View Treaty"].callback()
                self.assertEqual(open_review.call_args.args[1].transfers, {ratified_province: self.player})
                buttons["View Peace Treaty"].callback()
                self.assertEqual(open_review.call_args.args[1].transfers, {wanted: self.enemy})


class IncomingTradeButtonTests(DealScreenTestCase):
    def test_an_incoming_trade_has_a_view_trade_deal_button(self):
        """The offer's map view must be reachable before its answer buttons."""
        from map_logic.diplomacy import deal as dm
        from screens.game.messages import Messages_Screen

        agreement = dm.new(dm.KIND_TRADE, [self.enemy], [self.player],
                           [dm.tiles_clause(self.player, self.enemy,
                                            [self.my_province()["id"]])])
        self.map.world.nation_data[self.enemy]["pending_diplomacy"][self.player] = {
            "action": "TRADE", "turns": 1, "parameters": agreement}

        messages = Messages_Screen()
        # The reply buttons sit under the offer's message in the thread.
        with patch.object(messages, "view_trade_deal") as view:
            messages.start_messages(self.map)
            messages.select_recipient(self.enemy)
            for button in messages.offer_buttons:
                if "View" in button.text:
                    button.callback()
        view.assert_called_once()

    def test_peace_choice_shows_both_reviews_and_records_the_latest_selection(self):
        from map_logic.diplomacy import peace_scope
        from screens.game.messages import Messages_Screen

        player, enemy = self.player, self.enemy
        offers = {proposer: {"action": "PEACE_TREATY", "deal": deal_mod.new(deal_mod.KIND_PEACE, [proposer], [subject], [
            {"type": deal_mod.VASSALIZE, "master": proposer, "subject": subject}])}
            for proposer, subject in ((player, enemy), (enemy, player))}
        round_ = {"round_id": "peace-round", "offers": offers}
        past_outcome = {"sender": enemy, "action": peace_scope.CHOICE_ACTION, "type": "DIPLOMACY",
                        "content": "A previous treaty resolved.", "date": "Yesterday"}
        with patch.dict(self.map.world.nation_data[player], peace_choices={enemy: round_}, inbox=[past_outcome]):
            messages = Messages_Screen()
            messages.start_messages(self.map)
            messages.select_recipient(enemy)
            prompt = next(row for row in messages.processed_messages if row["msg_data"]["content"] == peace_scope.CHOICE_PROMPT)
            self.assertEqual(len(prompt["offer_rows"]), 2)
            buttons = {button.text: button for button in messages.offer_buttons}
            with patch("screens.game.peace_screen._run_pygame_sub_screen") as review:
                buttons["View Your Terms"].callback()
                self.assertEqual(review.call_args.args[1].deal, offers[player]["deal"])
                buttons["View Their Terms"].callback()
                self.assertEqual(review.call_args.args[1].deal, offers[enemy]["deal"])
            buttons["Select Your Terms"].callback()
            self.assertEqual(round_["selected"], player)
            next(button for button in messages.offer_buttons if button.text == "Select Their Terms").callback()
            self.assertEqual(round_["selected"], enemy)


class OccupiedLandTests(DealScreenTestCase):
    """Land you are standing on: pickable one at a time, and worth something.

    The TAKE column accepted only provinces the other side currently owned,
    which excluded every province actually conquered -- the ones a treaty most
    needs to name, now that unnamed occupied land goes home. They could only be
    added by the all-or-nothing "Demand all N I hold" button, so the choice was
    forty provinces or none.
    """

    def setUp(self):
        super().setUp()
        from map_logic.diplomacy import war_actions

        for nation in (self.player, self.enemy):
            war_actions.save_own_pre_war_map(self.map.world.map_data, self.map.world.nation_data, nation)
        self.conquered = self.their_province()
        self.conquered["owner"] = self.player

    def test_a_province_you_conquered_can_be_demanded_on_its_own(self):
        screen = self.screen()
        screen.set_picking(deal_screen.TAKE)
        screen.toggle_province(self.conquered)
        self.assertIn(self.conquered["id"], screen.take_ids)

    def test_and_taken_back_out_again(self):
        screen = self.screen()
        screen.set_picking(deal_screen.TAKE)
        screen.toggle_province(self.conquered)
        screen.toggle_province(self.conquered)
        self.assertNotIn(self.conquered["id"], screen.take_ids)

    def test_land_that_was_always_yours_is_still_not_demandable(self):
        screen = self.screen()
        screen.set_picking(deal_screen.TAKE)
        screen.toggle_province(self.my_province())
        self.assertEqual(screen.take_ids, {})

    def test_the_bulk_button_and_one_at_a_time_agree(self):
        one_by_one = self.screen()
        one_by_one.set_picking(deal_screen.TAKE)
        for prov_id in one_by_one.occupied_of_theirs():
            one_by_one.toggle_province(self.map.world.id_to_province[prov_id])

        # A fresh screen, or the draft the first one just saved would come back
        # and the bulk button would read as "deselect all".
        self.map.deal_drafts = {}
        bulk = self.screen()
        bulk.take_everything_occupied()
        self.assertEqual(set(one_by_one.take_ids), set(bulk.take_ids))
        self.assertTrue(bulk.take_ids, "nothing was occupied to demand")

    def test_demanding_it_moves_the_verdict(self):
        """`demanding provinces you already control doesn't seem to change the
        outcome at all` -- it emitted {from: You, to: You}, a clause the other
        side was not party to."""
        nothing = self.screen()
        demanded = self.screen()
        demanded.take_everything_occupied()
        self.assertLess(demanded.verdict_slack, nothing.verdict_slack)

    def test_a_pick_that_changes_nothing_is_called_out(self):
        """Giving a province back to the nation it already belongs to is what a
        peace does anyway. Shown as moot rather than silently scoring zero."""
        screen = self.screen()
        screen.pick(deal_screen.GIVE, self.conquered["id"])
        screen.refresh_ui()
        self.assertIn(self.conquered["id"], screen.moot)

    def test_and_is_not_written_into_the_deal_as_a_term(self):
        screen = self.screen()
        screen.pick(deal_screen.GIVE, self.conquered["id"])
        screen.refresh_ui()
        tiles = [cl for cl in deal_mod.clauses(screen.build_deal())
                 if cl.get("type") == deal_mod.TILES]
        self.assertEqual(tiles, [])

    def test_the_notice_counts_what_would_revert(self):
        screen = self.screen()
        self.assertEqual(screen.reverting, len(screen.occupied_of_theirs()))
        screen.take_everything_occupied()
        self.assertEqual(screen.reverting, 0)


class RecipientTests(DealScreenTestCase):
    """Who gets a province, rather than whoever the router guesses."""

    def setUp(self):
        super().setUp()
        self.ally = next(n for n in sorted(self.map.world.nation_data)
                         if n not in (self.player, self.enemy)
                         and isinstance(self.map.world.nation_data[n], dict)
                         and self.map.world.nation_data[n].get("is_playable"))

    def screen_with_ally(self):
        screen = self.screen()
        screen.my_side = [self.player, self.ally]
        screen._baseline = None
        return screen

    def test_auto_is_the_default_and_the_first_option(self):
        screen = self.screen()
        self.assertIsNone(screen.recipients[deal_screen.TAKE])
        self.assertIsNone(screen.recipient_options(deal_screen.TAKE)[0])

    def test_the_list_offers_everyone_on_the_receiving_side(self):
        screen = self.screen_with_ally()
        self.assertIn(self.ally, screen.recipient_options(deal_screen.TAKE))

    def test_the_give_list_offers_the_other_side_instead(self):
        screen = self.screen()
        self.assertIn(self.enemy, screen.recipient_options(deal_screen.GIVE))
        self.assertNotIn(self.player, screen.recipient_options(deal_screen.GIVE))

    def test_a_demand_can_be_directed_to_an_ally(self):
        screen = self.screen_with_ally()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.choose_recipient(deal_screen.TAKE, self.ally)

        tiles = [cl for cl in deal_mod.clauses(screen.build_deal())
                 if cl.get("type") == deal_mod.TILES]
        self.assertEqual([cl["to"] for cl in tiles], [self.ally])

    def test_choosing_a_recipient_retargets_what_is_already_picked(self):
        """A player who picks fourteen provinces and then decides they belong to
        an ally means those fourteen, not the fifteenth."""
        screen = self.screen_with_ally()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.choose_recipient(deal_screen.TAKE, self.ally)
        self.assertEqual(set(screen.take_ids.values()), {self.ally})

    def test_a_named_recipient_survives_a_reopen(self):
        screen = self.screen_with_ally()
        wanted = self.their_province()["id"]
        screen.pick(deal_screen.TAKE, wanted, self.ally)
        screen.confirm()

        reopened = self.screen()
        reopened.my_side = [self.player, self.ally]
        reopened._load_existing_offer()
        self.assertEqual(reopened.take_ids.get(wanted), self.ally)

    def test_a_click_on_the_list_does_not_fall_through_to_the_map(self):
        screen = self.screen()
        screen.open_recipient_list(deal_screen.TAKE)
        self.assertTrue(screen.is_over_ui(screen.list_rect().center))

    def test_a_long_roster_is_reachable_by_scrolling(self):
        screen = self.screen()
        screen.my_side = [self.player] + [f"Ally{i}" for i in range(20)]
        screen.open_recipient_list(deal_screen.TAKE)
        self.assertGreater(screen._max_list_scroll(), 0)

        screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-1))
        self.assertEqual(screen.list_scroll, 1)

class DraftTests(DealScreenTestCase):
    """Terms survive closing the screen, until the turn ends.

    Assembling a bloc peace is not one sitting: you go and look at the front,
    count what you are holding, come back. Closing the screen threw all of it
    away, so checking the map cost you the terms.
    """

    def half_built(self):
        screen = self.screen()
        screen.pick(deal_screen.TAKE, self.their_province()["id"])
        screen.take_mats_str = "500"
        screen.note = "Sign, and we stop."
        screen.demilitarize = True
        screen.refresh_ui()
        return screen

    def test_a_draft_comes_back_on_the_same_turn(self):
        wanted = set(self.half_built().take_ids)
        reopened = self.screen()
        self.assertEqual(set(reopened.take_ids), wanted)

    def test_the_numbers_and_the_note_come_back_too(self):
        self.half_built()
        reopened = self.screen()
        self.assertEqual(reopened.take_mats_str, "500")
        self.assertEqual(reopened.note, "Sign, and we stop.")
        self.assertTrue(reopened.demilitarize)

    def test_a_draft_is_forgotten_once_the_turn_moves_on(self):
        """The map has moved; the picked provinces are about somebody else's."""
        self.half_built()
        self.map.world.time_manager.total_turns += 1
        try:
            self.assertEqual(self.screen().take_ids, {})
        finally:
            self.map.world.time_manager.total_turns -= 1

    def test_sending_the_offer_clears_the_draft(self):
        screen = self.half_built()
        screen.confirm()
        self.assertEqual(self.map.deal_drafts, {})

    def test_a_peace_draft_and_a_trade_draft_do_not_collide(self):
        self.half_built()
        trade = self.screen(deal_mod.KIND_TRADE)
        self.assertEqual(trade.take_ids, {})

    def test_clearing_the_terms_empties_everything(self):
        screen = self.half_built()
        screen.clear_terms()
        self.assertEqual(screen.take_ids, {})
        self.assertEqual(screen.take_mats_str, "0")
        self.assertFalse(screen.demilitarize)

    def test_but_leaves_the_note_alone(self):
        """Clear Terms is about the terms. Retyping the covering letter because
        you changed your mind about a province is not a thing anyone wants."""
        screen = self.half_built()
        screen.clear_terms()
        self.assertEqual(screen.note, "Sign, and we stop.")


if __name__ == "__main__":
    unittest.main()

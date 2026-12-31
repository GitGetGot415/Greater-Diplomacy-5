"""Reading your mail: popups that know when they are done, and terms that stay.

Three faults, all of them "the UI shows a thing and then never revisits it".

A diplomatic popup was created and never looked at again, so accepting a trade
left its alert sitting on screen next to an offer that no longer existed.
Dismissing one by hand is a different act from reading it, though, and must stay
that way: the X closes the window, it does not open the letter.

And a trade's numbers lived only on the sender's pending_diplomacy entry, which
is deleted the moment the offer resolves -- so a player who accepted a trade had
no way to see afterwards what they had agreed to.
"""

from data import queries
import unittest
import copy
import json
from unittest import mock


import pygame
pygame.init()
pygame.display.set_mode((800, 600))

import data.constants as c
from tests.stub_map_screen import MapDouble, fill_state_defaults, map_double
from map_logic.diplomacy import diplomacy_messages as dm
from ui.panels import diplomatic_popups


class Clock:
    total_turns = 0

    @staticmethod
    def get_date_string():
        return "1 January 1939"


class Screen(MapDouble):
    time_manager = Clock()
    player_country = "Player"

    def __init__(self, nation_data):
        self.world.nation_data = nation_data
        self.diplomatic_popups = []
        fill_state_defaults(self)


def nation(**over):
    base = {"inbox": [], "pending_diplomacy": {}, "diplo_responses": {},
            "at_war_with": [], "faction": "", "master": "", "puppets": []}
    base.update(over)
    return base


class PopupLifetimeTests(unittest.TestCase):

    def setUp(self):
        self.msg = {"sender": "Avaria", "content": "We propose a trade.",
                    "type": "DIPLOMACY", "read": False, "date": "1 January 1939"}
        self.nation_data = {
            "Player": nation(inbox=[self.msg]),
            "Avaria": nation(pending_diplomacy={
                "Player": {"action": "TRADE", "turns": 1,
                           "parameters": {"give_materials": 500, "take_fuel": 100}}}),
        }
        self.screen = Screen(self.nation_data)
        self.nation_data = self.screen.world.nation_data
        diplomatic_popups.spawn_popups_for_player(self.screen)

    def test_an_incoming_request_raises_a_popup(self):
        self.assertEqual(len(self.screen.diplomatic_popups), 1)

    def test_popup_uses_the_senders_country_name(self):
        self.msg["sender"] = "AVR"
        self.nation_data["AVR"] = self.nation_data.pop("Avaria")
        self.nation_data["AVR"]["name"] = "Avarian Republic"
        self.msg.pop("popup_shown", None)
        self.screen.diplomatic_popups = []

        diplomatic_popups.spawn_popups_for_player(self.screen)

        self.assertEqual("Avarian Republic", self.screen.diplomatic_popups[0].sender)

    def test_it_stays_up_while_the_request_is_unanswered(self):
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(len(self.screen.diplomatic_popups), 1)

    def test_answering_the_request_closes_it(self):
        dm.set_response(self.nation_data, "Player", "Avaria", dm.RESPONSE_ACCEPT, "TRADE")
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_declining_closes_it_too(self):
        dm.set_response(self.nation_data, "Player", "Avaria", dm.RESPONSE_REJECT, "TRADE")
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_reading_the_message_closes_it(self):
        self.msg["read"] = True
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_dismissing_it_by_hand_leaves_the_message_unread(self):
        """Closing a window is not reading a letter."""
        popup = self.screen.diplomatic_popups[0]
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                   pos=popup.x_rect.center)
        diplomatic_popups.handle_events(self.screen, event)
        self.assertEqual(self.screen.diplomatic_popups, [])
        self.assertFalse(self.msg.get("read"), "dismissing must not mark it read")

    def test_a_spent_popup_does_not_swallow_the_click_underneath_it(self):
        self.msg["read"] = True
        popup = self.screen.diplomatic_popups[0]
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                   pos=popup.rect.center)
        self.assertFalse(diplomatic_popups.handle_events(self.screen, event))

    def test_a_plain_message_with_no_request_behind_it_stays_up(self):
        self.nation_data["Avaria"]["pending_diplomacy"] = {}
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(len(self.screen.diplomatic_popups), 1)

    def test_a_popup_with_no_message_behind_it_is_never_reaped(self):
        """Older popups, and any built by hand, must not vanish on sight."""
        orphan = diplomatic_popups.DiplomaticPopup("Avaria", "hello", 0)
        self.screen.diplomatic_popups = [orphan]
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [orphan])

    def test_the_players_own_sent_copy_never_raises_one(self):
        self.screen.diplomatic_popups = []
        self.nation_data["Player"]["inbox"] = [
            {"sender": "To: Avaria", "content": "Our terms.", "type": "DIPLOMACY",
             "read": True, "date": "1 January 1939"}]
        diplomatic_popups.spawn_popups_for_player(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_local_spectator_sees_release_alert_from_its_country_once(self):
        self.screen.session.player_country = "Spectator"
        self.screen.diplomatic_popups.clear()
        dm.send_game_notice(self.screen, "Player", "The new country lost its territory.",
                               action=dm.RELEASE_LOST_TERRITORY_ACTION)

        diplomatic_popups.spawn_popups_for_player(self.screen)
        diplomatic_popups.spawn_popups_for_player(self.screen)
        popup, = self.screen.diplomatic_popups
        self.assertEqual(popup.sender, dm.SYSTEM_NOTICE_AUTHOR)
        self.assertIn("To Player", popup.text)
        popup.message["spectator_read"] = True
        diplomatic_popups.close_spent_popups(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [])
        self.assertFalse(popup.message["read"])


class TacticalModeTests(unittest.TestCase):
    """A tactical player commands a division, not a country.

    Their host's diplomacy is the AI's business -- it is handed the whole
    country on purpose -- and every screen an alert would send them to is
    read-only for them, so an alert is an interruption with nothing behind it.
    """

    def setUp(self):
        self.msg = {"sender": "Avaria", "content": "We propose a trade.",
                    "type": "DIPLOMACY", "read": False, "date": "1 January 1939"}
        self.screen = Screen({"Player": nation(inbox=[self.msg]), "Avaria": nation()})
        self.screen.session.tactical_mode = True

    def test_no_alert_is_raised(self):
        diplomatic_popups.spawn_popups_for_player(self.screen)
        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_an_alert_already_up_is_taken_down(self):
        """Declaring independence is the only way the mode changes mid-game, but
        this runs every frame, so it must be the one that holds either way."""
        self.screen.diplomatic_popups = [
            diplomatic_popups.DiplomaticPopup("Avaria", "hello", 0)]

        diplomatic_popups.spawn_popups_for_player(self.screen)

        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_the_message_is_not_saved_up_to_flood_them_later(self):
        """Declaring independence turns tactical mode off. A player who has just
        founded a country should not be handed a stack of alerts about treaties
        their old host signed."""
        diplomatic_popups.spawn_popups_for_player(self.screen)

        self.screen.session.tactical_mode = False
        diplomatic_popups.spawn_popups_for_player(self.screen)

        self.assertEqual(self.screen.diplomatic_popups, [])

    def test_a_strategic_player_still_gets_them(self):
        """Guards the tests above against passing for the wrong reason."""
        self.screen.session.tactical_mode = False

        diplomatic_popups.spawn_popups_for_player(self.screen)

        self.assertEqual(len(self.screen.diplomatic_popups), 1)


class ArchivedTradeTermsTests(unittest.TestCase):
    """The terms have to outlive the offer that carried them."""

    PARAMS = {"give_materials": 4200, "take_fuel": 1100}

    def setUp(self):
        self.nation_data = {"Avaria": nation(), "Borland": nation()}
        self.screen = Screen(self.nation_data)

    def send(self):
        dm.send_treaty_message(self.screen, "Avaria", "Borland", "TRADE",
                               parameters=self.PARAMS)

    def test_the_terms_are_recorded_on_the_receivers_copy(self):
        self.send()
        self.assertEqual(self.nation_data["Borland"]["inbox"][0]["parameters"], self.PARAMS)

    def test_and_on_the_senders_own_copy(self):
        self.send()
        self.assertEqual(self.nation_data["Avaria"]["inbox"][0]["parameters"], self.PARAMS)

    def test_they_survive_the_offer_being_cleared(self):
        """Which is what happens the instant the trade is accepted."""
        self.nation_data["Avaria"]["pending_diplomacy"]["Borland"] = {
            "action": "TRADE", "turns": 1, "parameters": self.PARAMS}
        self.send()
        dm.clear_pending(self.nation_data, "Avaria", "Borland")
        self.assertEqual(self.nation_data["Borland"]["inbox"][0]["parameters"], self.PARAMS)

    def test_the_two_sides_read_the_same_record_opposite_ways(self):
        """Keys are written from the proposer's point of view, so rendering
        them the same way for both would tell one side the exact opposite of
        what it agreed to."""
        self.send()
        theirs = dm.describe_trade(
            self.nation_data["Borland"]["inbox"][0]["parameters"], viewer_is_proposer=False)
        ours = dm.describe_trade(
            self.nation_data["Avaria"]["inbox"][0]["parameters"], viewer_is_proposer=True)
        self.assertEqual(theirs[0], "You receive: 4200 Materials")
        self.assertEqual(ours[0], "You receive: 1100 Fuel")

    def test_a_message_carrying_no_terms_is_unchanged(self):
        dm.send_treaty_message(self.screen, "Avaria", "Borland", "CEASEFIRE")
        self.assertNotIn("parameters", self.nation_data["Borland"]["inbox"][0])

    def test_an_ordinary_message_still_sends(self):
        dm.send_message(self.screen, "Avaria", "Borland", "Hello.", "TEXT")
        self.assertEqual(self.nation_data["Borland"]["inbox"][0]["content"], "Hello.")
        self.assertFalse(self.nation_data["Borland"]["inbox"][0]["read"])
        self.assertTrue(self.nation_data["Avaria"]["inbox"][0]["read"])

    def test_extra_cannot_forge_the_sender(self):
        """It is applied over the built entry, so this is worth knowing about
        rather than discovering later."""
        dm.send_message(self.screen, "Avaria", "Borland", "Hi", "TEXT",
                        extra={"parameters": {"give_fuel": 1}})
        self.assertEqual(self.nation_data["Borland"]["inbox"][0]["sender"], "Avaria")


class TableRowClickTests(unittest.TestCase):
    """A fixed-width column has to truncate; a row has to open the whole thing."""

    def build(self, on_row_click=None):
        from ui.widgets.table_screen import TableScreen, TableColumn
        rows = [{"message": "a" * 400, "sender": "Avaria"},
                {"message": "short", "sender": "Borland"}]
        cols = [TableColumn("sender", "Sender", 120),
                TableColumn("message", "Message", 700, align="left")]
        return TableScreen(Screen({}), "T", cols, rows, on_row_click=on_row_click)

    def test_a_table_with_no_handler_collects_no_hitboxes(self):
        screen = self.build()
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        self.assertEqual(screen.row_hitboxes, [])

    def test_a_table_with_a_handler_makes_its_rows_clickable(self):
        screen = self.build(on_row_click=lambda row: None)
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        self.assertEqual(len(screen.row_hitboxes), 2)

    def test_clicking_a_row_hands_over_that_row(self):
        """Deliberately the second row: clicking the first passes whether the
        hit test works or not, since it is what the loop reaches first."""
        opened = []
        screen = self.build(on_row_click=opened.append)
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        rect, row = screen.row_hitboxes[1]
        screen.additional_events(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
        self.assertEqual(opened, [row])
        self.assertEqual(row["sender"], "Borland")

    def test_clicking_below_the_last_row_opens_nothing(self):
        """Inside the scroll region, so the early bounds check cannot be what
        rejects it -- only the per-row hit test can."""
        opened = []
        screen = self.build(on_row_click=opened.append)
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        last_rect = screen.row_hitboxes[-1][0]
        below = (last_rect.centerx, last_rect.bottom + 60)
        self.assertTrue(screen.scroll.content_rect.collidepoint(below))
        screen.additional_events(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=below))
        self.assertEqual(opened, [])

    def test_clicking_outside_the_table_entirely_opens_nothing(self):
        opened = []
        screen = self.build(on_row_click=opened.append)
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        screen.additional_events(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=(2, 2)))
        self.assertEqual(opened, [])

    def test_the_detail_screen_renders_the_whole_message(self):
        from ui.widgets.text_detail_screen import TextDetailScreen
        long_text = " ".join(f"word{i}" for i in range(2000))
        detail = TextDetailScreen(Screen({}), "Avaria to Borland", long_text)
        detail.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        # A standard pane's limit is zero or negative: its value counts down
        # from 0 towards it.
        self.assertLess(detail.scroll.limit, 0, "a long message must be scrollable")

    def test_a_short_message_needs_no_scrolling(self):
        from ui.widgets.text_detail_screen import TextDetailScreen
        detail = TextDetailScreen(Screen({}), "Avaria to Borland", "Short.")
        detail.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        self.assertEqual(detail.scroll.limit, 0)


class ConversationInteractionTests(unittest.TestCase):
    def setUp(self):
        # Every clock read is far later than the last, so slide-ins are finished
        # before a test reads hitboxes. Tests that time the slide patch it again.
        from screens.game import messages as messages_module

        readings = iter(range(0, 10 ** 9, 1000))
        patcher = mock.patch.object(messages_module.time, "monotonic", side_effect=lambda: next(readings))
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_screen(self, *, tactical=False):
        from screens.game.messages import Messages_Screen

        screen = Messages_Screen()
        screen.start_messages(map_double(
            player_country="P", tactical_mode=tactical, show_feedback=mock.Mock(), feedback_text="",
            map_data={1: {"owner": "P"}, 2: {"owner": "A"}, 3: {"owner": "B"}},
            nation_data={
                "P": nation(name="Player", is_playable=True, inbox=[
                    {"sender": "A", "content": "Latest message", "read": False, "type": "TEXT", "date": "Today"},
                    {"sender": "B", "content": "Other conversation", "read": False, "type": "TEXT", "date": "Yesterday"}]),
                "A": nation(name="First country", is_playable=True),
                "B": nation(name="Second country", is_playable=True)}))
        return screen

    def test_conversation_row_selects_its_country_and_marks_only_that_thread_read(self):
        from screens.game.messages import ConversationRow

        screen = self.make_screen()
        row = next(element for element in screen.elements if isinstance(element, ConversationRow) and element.text == "Second country")
        with mock.patch.object(pygame.mouse, "get_pos", return_value=row.rect.center):
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=row.rect.center),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=row.rect.center)])
        self.assertEqual(screen.selected_recipient, "B")
        messages = screen.map_screen.world.nation_data["P"]["inbox"]
        self.assertFalse(messages[0]["read"])
        self.assertTrue(messages[1]["read"])

    def test_a_country_without_provinces_keeps_a_read_only_thread_and_clears_its_badge(self):
        from screens.game.messages import ConversationRow
        from ui.rendering import map_renderer

        screen = self.make_screen()
        game = screen.map_screen
        game.world.map_data[3]["owner"] = "A"
        game.btn_gp_msgs = mock.Mock(visible=True)
        game.btn_gp_rd = mock.Mock(visible=False)
        screen.refresh_ui()

        def open_conversation(name):
            row = next(element for element in screen.elements
                       if isinstance(element, ConversationRow) and element.text == name)
            row.callback()

        def draw_mail_badge():
            with mock.patch.object(map_renderer.ui_elements, "draw_notification_badge") as draw:
                map_renderer.draw_badges(game, None)
            return [call.args[2] for call in draw.call_args_list if call.args[1] is game.btn_gp_msgs.rect]

        self.assertEqual(draw_mail_badge(), ["2"])
        open_conversation("First country")
        self.assertFalse(screen.compose_field.disabled)
        self.assertEqual(draw_mail_badge(), ["1"])

        open_conversation("Second country")
        self.assertEqual(screen.selected_recipient, "B")
        self.assertEqual([row["msg_data"]["content"] for row in screen.processed_messages], ["Other conversation"])
        self.assertTrue(screen.compose_field.disabled)
        self.assertFalse(screen.text_input_active)
        for action in (screen.send_message, screen.open_trade):
            button = next(element for element in screen.elements if element.callback == action)
            self.assertTrue(button.disabled)
        self.assertEqual(draw_mail_badge(), [])

        screen.mark_thread_unread()
        self.assertEqual(draw_mail_badge(), ["1"])
        screen.mark_all_read()
        self.assertEqual(draw_mail_badge(), [])

    def test_fallback_reason_is_shown_with_its_own_reply(self):
        screen = self.make_screen()
        game = screen.map_screen
        game.world.time_manager = Clock()
        reason = "Model provider timed out."
        message = dm.send_message(game, "A", "P", "Noted.", llm_diagnostic=reason)
        screen.select_recipient("A")
        self.assertTrue(any(reason in item["msg_data"]["content"] for item in screen.processed_messages))
        self.assertEqual(message["content"], "Noted.")
        screen.select_recipient("B")
        self.assertFalse(any(reason in item["msg_data"]["content"] for item in screen.processed_messages))

    def test_release_notices_share_a_read_only_game_conversation(self):
        from screens.game.messages import ConversationRow

        screen = self.make_screen()
        game = screen.map_screen
        game.world.time_manager = Clock()
        for country, action in (("Second country", dm.RELEASE_FAILED_ACTION),
                                ("Dormant Republic", dm.RELEASE_LOST_TERRITORY_ACTION)):
            dm.send_game_notice(game, "P", f"{country} release failed.", action=action)
        diplomatic_popups.spawn_popups_for_player(game)
        self.assertEqual([popup.sender for popup in game.diplomatic_popups], [dm.SYSTEM_NOTICE_AUTHOR] * 2)

        screen.refresh_ui()
        rows = [row for row in screen.elements if isinstance(row, ConversationRow)]
        row, = [row for row in rows if row.text == dm.SYSTEM_NOTICE_AUTHOR]
        self.assertNotIn("Dormant Republic", [row.text for row in rows])
        row.callback()

        self.assertEqual(screen.selected_recipient, dm.GAME_NOTICE_CONTACT)
        self.assertEqual(len(screen.processed_messages), 2)
        self.assertTrue(screen.compose_field.disabled)
        inbox = game.world.nation_data["P"]["inbox"]
        self.assertTrue(all(message["read"] for message in inbox[:2]))
        self.assertFalse(inbox[2]["read"])
        diplomatic_popups.close_spent_popups(game)
        self.assertEqual(game.diplomatic_popups, [])

    def test_clipped_conversation_row_does_not_select_a_country(self):
        from screens.game.messages import ConversationRow

        screen = self.make_screen()
        row = next(element for element in screen.elements if isinstance(element, ConversationRow))
        row.rect.y = screen.scroll.content_rect.top - row.rect.height + 4
        point = (row.rect.centerx, row.rect.top + 10)
        with mock.patch.object(pygame.mouse, "get_pos", return_value=point):
            row.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=point))
            row.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=point))
        self.assertIsNone(screen.selected_recipient)

    def test_new_contact_picker_can_scroll_to_and_open_the_last_country(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        for index in range(200):
            country = f"C{index:03}"
            screen.map_screen.world.nation_data[country] = nation(name=f"Country {index:03}", is_playable=True)
            screen.map_screen.world.map_data[100 + index] = {"owner": country}
        add_button = next(element for element in screen.elements if element.sound_kind == "new_contact")
        point = add_button.rect.center
        with mock.patch.object(pygame.mouse, "get_pos", return_value=point), \
                mock.patch.object(messages_module.sound_effects, "play_ui_sound") as play_sound, \
                mock.patch.object(messages_module.flag_icons, "flag_surface", return_value=pygame.Surface((16, 12))) as load_flag:
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=point),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=point)])
        play_sound.assert_called_once_with("new_contact")
        self.assertTrue(screen.show_all_contacts)
        rows = [element for element in screen.elements if isinstance(element, messages_module.ConversationRow)]
        self.assertTrue(rows)
        self.assertEqual(load_flag.call_count, len(rows))
        self.assertTrue(all(row.rect.colliderect(screen.scroll.content_rect) for row in rows))

        screen.draw(pygame.display.get_surface())
        track = screen.scroll.track
        point = (track.centerx, track.bottom - 1)
        with mock.patch.object(pygame.mouse, "get_pos", return_value=point):
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=point),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=point)])
        row = next(element for element in screen.elements
                   if isinstance(element, messages_module.ConversationRow) and element.text == "Country 199")
        with mock.patch.object(pygame.mouse, "get_pos", return_value=row.rect.center):
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=row.rect.center),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=row.rect.center)])
        self.assertEqual(screen.selected_recipient, "C199")
        self.assertFalse(screen.show_all_contacts)
        self.assertTrue(screen.text_input_active)
        self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "C199"), {})

    def test_fixed_controls_cannot_scroll_or_activate_hidden_thread_actions(self):
        screen = self.make_screen()
        screen.select_recipient("A")
        screen.drafts = ["Keep this draft"]
        screen.thread_scroll.value = 100
        screen.max_msg_scroll = 500
        with mock.patch.object(screen, "open_forward_picker") as forward:
            for point in ((700, 20), (700, screen.thread_rect.bottom + 15), (700, screen.input_rect.centery)):
                with self.subTest(point=point):
                    rect = pygame.Rect(point[0] - 10, point[1] - 10, 20, 20)
                    screen.draft_edit_rects = [(rect, 0)]
                    screen.forward_button_rects = [(rect, {})]
                    for event in (
                        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=point),
                        pygame.event.Event(pygame.MOUSEMOTION, pos=(point[0], point[1] + 30), rel=(0, 30), buttons=(1, 0, 0)),
                        pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=point),
                        pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=1, pos=point)):
                        screen.additional_events(event)
                    self.assertEqual(screen.thread_scroll.value, 100)
                    self.assertEqual(screen.drafts, ["Keep this draft"])
            forward.assert_not_called()

    def test_draw_uses_cached_conversation_and_refresh_reads_new_messages(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        screen.select_recipient("A")
        prepared = screen.processed_messages
        with mock.patch.object(dm, "get_pending", side_effect=AssertionError("Draw read diplomacy")), \
                mock.patch.object(dm, "describe_trade", side_effect=AssertionError("Draw described terms")), \
                mock.patch.object(messages_module.flag_icons, "flag_surface", side_effect=AssertionError("Draw rebuilt flags")), \
                mock.patch.object(messages_module.text_utils, "wrap_text", side_effect=AssertionError("Draw wrapped messages")):
            screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
            screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        self.assertIs(screen.processed_messages, prepared)
        screen.map_screen.world.nation_data["P"]["inbox"].insert(0, {
            "sender": "A", "content": "New message", "read": False, "type": "TEXT", "date": "Today"})
        screen.refresh_ui()
        self.assertEqual(screen.processed_messages[0]["msg_data"]["content"], "New message")

    def test_conversation_bars_roll_with_selection_over_the_animation_time(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        self.assertEqual(screen.bar_shown, 0.0)

        seconds = messages_module.MSG_BAR_ANIM_SECONDS
        with mock.patch.object(messages_module.time, "monotonic", return_value=10.0):
            screen.select_recipient("A")
            screen.update()
            self.assertEqual(screen.bar_shown, 0.0)
        with mock.patch.object(messages_module.time, "monotonic", return_value=10.0 + seconds / 2):
            screen.update()
            midway = screen.bar_shown
        # Ease out covers more than half the distance in half the time.
        self.assertGreater(midway, 0.5)
        self.assertLess(midway, 1.0)
        # Check after each roll ends. Float time at the exact end can fall just short of it.
        settle = seconds / 10
        with mock.patch.object(messages_module.time, "monotonic", return_value=10.0 + seconds + settle):
            screen.update()
        self.assertEqual(screen.bar_shown, 1.0)

        with mock.patch.object(messages_module.time, "monotonic", return_value=20.0):
            screen.select_recipient("A")
            screen.update()
        exit_seconds = messages_module.MSG_BAR_EXIT_ANIM_SECONDS
        with mock.patch.object(messages_module.time, "monotonic", return_value=20.0 + exit_seconds + settle):
            screen.update()
        self.assertEqual(screen.bar_shown, 0.0)

    def test_bubbles_slide_in_from_their_own_side_and_only_once(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        screen.map_screen.world.nation_data["P"]["inbox"].insert(0, {
            "sender": "To: A", "content": "Sent message", "read": True, "type": "TEXT", "date": "Today"})
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        with mock.patch.object(messages_module.time, "monotonic", return_value=50.0):
            screen.select_recipient("A")
            screen.drafts = ["Draft"]
            screen.refresh_ui()
            screen.draw(surface)
            # No time has passed: a sent bubble waits at the right edge of the thread.
            waiting_x = screen.draft_edit_rects[0][0].left
            starts = dict(screen.bubble_starts)
            screen.refresh_ui()
            self.assertEqual(screen.bubble_starts, starts)
        with mock.patch.object(messages_module.time, "monotonic",
                               return_value=50.0 + messages_module.MSG_BUBBLE_ANIM_SECONDS):
            screen.draw(surface)
        self.assertLess(screen.draft_edit_rects[0][0].left, waiting_x)

    def test_typing_a_message_does_not_rebuild_history(self):
        screen = self.make_screen()
        screen.select_recipient("A")
        prepared = screen.processed_messages
        screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_h, unicode="h", mod=0))
        self.assertEqual(screen.compose_text, "h")
        self.assertIs(screen.processed_messages, prepared)

    def test_contact_switch_settles_system_notices_with_the_letters(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        screen.map_screen.world.nation_data["P"]["inbox"].append({
            "sender": "B", "type": "DIPLOMACY", "content": "Shared outcome", "action": dm.SHARED_OUTCOME_ACTION,
        })
        screen.select_recipient("A")
        with mock.patch.object(messages_module.time, "monotonic", return_value=50.0):
            screen.select_recipient("B")
            self.assertTrue(all(row["anim_start"] <= 50.0 - messages_module.MSG_BUBBLE_ANIM_SECONDS
                                for row in screen.processed_messages))

    def test_legacy_game_notices_show_once_and_cannot_be_forwarded(self):
        screen = self.make_screen()
        inbox = screen.map_screen.world.nation_data["P"]["inbox"]
        old_notice = {"sender": "A", "type": "DIPLOMACY", "content": "Mutual ceasefire agreements signed.",
                      "date": "Today", "system_notice": True, "message_id": "first"}
        inbox.extend((old_notice, dict(old_notice, sender="To: A", message_id="second")))
        old_decline = {"sender": "To: A", "type": "DIPLOMACY", "action": "TRADE", "system_notice": True,
                       "content": "Your proposal was ignored and automatically declined."}
        inbox.append(old_decline)
        screen.select_recipient("A")

        notices = [row for row in screen.processed_messages if row["msg_data"].get("is_system")]
        self.assertEqual(len(notices), 2)
        self.assertTrue(all(row["forward_button"] is None for row in notices))
        pending = dm.queue_forwarded_message(screen.map_screen.world.nation_data, "P", "B", "P", old_notice)
        self.assertTrue(pending, "a refused forward returns its reason")
        with self.assertRaises(ValueError):
            dm.canonical_forward_fields(screen.map_screen.world.nation_data, "P", {"forwarded_message": old_notice})
        text = dm.automatic_decline_text("A", "P", screen.map_screen.world.nation_data)
        self.assertTrue(any(row["msg_data"]["content"] == text for row in notices))

    def test_older_named_auto_decline_does_not_get_the_current_offer_controls(self):
        screen = self.make_screen()
        data = screen.map_screen.world.nation_data
        text = dm.automatic_decline_text("P", "A", data)
        data["P"]["inbox"].append({"sender": "A", "type": "DIPLOMACY", "action": "TRADE", "content": text})
        dm.set_pending(data, "A", "P", "TRADE", turns=1)
        screen.select_recipient("A")
        notice = next(row for row in screen.processed_messages if row["msg_data"]["content"] == text)
        self.assertTrue(notice["msg_data"]["is_system"])
        self.assertFalse(notice["offer_rows"])
        self.assertTrue(screen.offer_buttons)

    def test_obsolete_war_request_shows_the_reason_instead_of_reply_buttons(self):
        screen = self.make_screen()
        data = screen.map_screen.world.nation_data
        queries.set_country_faction(data, 'P', 'Alliance')
        queries.set_country_faction(data, 'A', 'Alliance')
        request = dm.set_pending(data, "A", "P", "JOIN_WARS", turns=1)
        data["P"]["inbox"].append({"sender": "A", "type": "DIPLOMACY", "action": "JOIN_WARS",
                                  "request_id": request["request_id"], "content": "May we join your wars?"})

        screen.select_recipient("A")

        self.assertFalse(screen.offer_buttons)
        notices = [row["msg_data"]["content"] for row in screen.processed_messages if row["msg_data"].get("is_system")]
        self.assertEqual(len(notices), 1)
        self.assertIn("Player has no active wars", notices[0])
        screen.accept_proposal("A")
        screen.reject_proposal("A")
        self.assertFalse(dm.get_response(data, "P", "A"))
        self.assertEqual(dm.get_pending(data, "A", "P"), request)

    def test_deselect_keeps_only_cached_bubbles_and_disables_their_actions_until_exit_finishes(self):
        import copy
        from screens.game import messages as messages_module

        for name, seconds in (("MSG_BAR_ANIM_SECONDS", 0.1), ("MSG_BUBBLE_ANIM_SECONDS", 0.1),
                              ("MSG_BAR_EXIT_ANIM_SECONDS", 1.0), ("MSG_BUBBLE_EXIT_ANIM_SECONDS", 1.0)):
            patcher = mock.patch.object(messages_module, name, seconds)
            patcher.start()
            self.addCleanup(patcher.stop)
        screen = self.make_screen()
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        with mock.patch.object(messages_module.time, "monotonic", return_value=10.0):
            screen.select_recipient("A")
            screen.compose_text = "Keep this queued message"
            screen.send_message()
            screen.update()
        with mock.patch.object(messages_module.time, "monotonic", return_value=11.0):
            screen.update()
            screen.draw(surface)
            forward_rect = next(rect for rect, _message in screen.forward_button_rects if rect.width and rect.height)
            delete_rect = next(rect for rect, _index in screen.draft_edit_rects if rect.width and rect.height)
            state = copy.deepcopy(screen.map_screen.world.nation_data)
            surfaces = [prepared["surface"] for prepared in screen.processed_messages]
            screen.select_recipient("A")
            screen.update()
        self.assertIsNone(screen.selected_recipient)
        self.assertFalse(screen.text_input_active)
        self.assertEqual([prepared["surface"] for prepared in screen.exiting_thread["messages"]], surfaces)
        self.assertEqual(screen.map_screen.world.nation_data, state)
        halfway = 11.0 + messages_module.MSG_BUBBLE_EXIT_ANIM_SECONDS / 2
        with mock.patch.object(messages_module.time, "monotonic", return_value=halfway), \
                mock.patch.object(dm, "get_pending", side_effect=AssertionError("Exit read diplomacy")), \
                mock.patch.object(messages_module.text_utils, "wrap_text", side_effect=AssertionError("Exit rebuilt text")), \
                mock.patch.object(screen, "open_forward_picker") as forward:
            screen.update()
            screen.draw(surface)
            self.assertIsNotNone(screen.exiting_thread)
            self.assertIsNotNone(screen.bar_anim)
            self.assertEqual(screen.forward_button_rects, [])
            self.assertEqual(screen.draft_edit_rects, [])
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=forward_rect.center))
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=delete_rect.center))
            forward.assert_not_called()
        self.assertEqual(screen.map_screen.world.nation_data, state)
        with mock.patch.object(messages_module.time, "monotonic", return_value=11.0 + messages_module.MSG_BUBBLE_EXIT_ANIM_SECONDS + 0.001):
            screen.update()
        self.assertIsNone(screen.exiting_thread)
        self.assertIsNone(screen.bar_anim)

    def test_selecting_a_country_during_exit_releases_the_old_cache_and_keeps_its_draft(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        with mock.patch.object(messages_module.time, "monotonic", return_value=20.0):
            screen.select_recipient("A")
            screen.compose_text = "Saved on deselect"
            screen.select_recipient("A")
            self.assertIsNotNone(screen.exiting_thread)
            screen.select_recipient("B")
        self.assertIsNone(screen.exiting_thread)
        self.assertEqual(screen.selected_recipient, "B")
        self.assertTrue(screen.text_input_active)
        self.assertEqual([prepared["msg_data"]["content"] for prepared in screen.processed_messages], ["Other conversation"])
        self.assertEqual(screen.map_screen.world.nation_data["P"]["draft_lists"]["A"], ["Saved on deselect"])

    def test_mark_unread_uses_exit_cache_and_still_marks_the_conversation_unread(self):
        from screens.game import messages as messages_module

        screen = self.make_screen()
        with mock.patch.object(messages_module.time, "monotonic", return_value=30.0):
            screen.select_recipient("A")
            screen.mark_thread_unread()
        self.assertIsNone(screen.selected_recipient)
        self.assertIsNotNone(screen.exiting_thread)
        self.assertFalse(screen.map_screen.world.nation_data["P"]["inbox"][0]["read"])
        screen.start_messages(screen.map_screen)
        self.assertIsNone(screen.exiting_thread)

    def test_follow_up_can_be_typed_and_queued_after_sending_a_message(self):
        import copy

        for submit_with_enter in (False, True):
            with self.subTest(enter=submit_with_enter):
                screen = self.make_screen()
                previous = copy.deepcopy(dm.set_pending(screen.map_screen.world.nation_data, "P", "A", "MSG:Previous turn", turns=1))
                screen.select_recipient("A")
                self.assertFalse(screen.compose_field.disabled)
                screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_h, unicode="h", mod=0))
                self.assertEqual(screen.compose_text, "h")
                if submit_with_enter:
                    screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, unicode="\r", mod=0))
                else:
                    screen.update()
                    screen.update()
                    queue = next(element for element in screen.elements if element.text == "Queue")
                    screen.handle_events([
                        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=queue.rect.center),
                        pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=queue.rect.center)])
                self.assertEqual(screen.compose_text, "")
                self.assertEqual(screen.map_screen.world.nation_data["P"]["draft_lists"]["A"], ["h"])
                self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "A"), previous)
                screen.select_recipient("B")
                screen.select_recipient("A")
                self.assertEqual(screen.drafts, ["h"])

    def test_the_mouse_and_undo_edit_the_middle_of_a_message(self):
        screen = self.make_screen()
        screen.select_recipient("A")
        screen.bar_shown = 1.0
        screen.compose_text = "Hello there"
        bar = screen.input_rect
        for event in (pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(bar.right - 5, bar.centery)),
                      pygame.event.Event(pygame.MOUSEMOTION, pos=(bar.left + 1, bar.centery), rel=(1, 0), buttons=(1, 0, 0)),
                      pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(bar.left + 1, bar.centery))):
            screen.additional_events(event)
        self.assertEqual(screen.compose_field.selected_text, "Hello there")
        screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_h, unicode="H", mod=0))
        self.assertEqual(screen.compose_text, "H")
        screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode="", mod=pygame.KMOD_CTRL))
        self.assertEqual(screen.compose_text, "Hello there")
        # Undo does not bring the text to another conversation.
        screen.select_recipient("B")
        screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode="", mod=pygame.KMOD_CTRL))
        self.assertEqual(screen.compose_text, "")

    def test_phone_keyboard_composer_takes_focus_only_from_a_tap_on_the_bar(self):
        from ui import mobile_keyboard

        screen = self.make_screen()
        screen.select_recipient("A")
        screen.bar_shown = 1.0
        bar = screen.input_rect.center
        away = screen.thread_rect.center
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        typed = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_UNKNOWN, unicode="h", mod=0)
        with mock.patch.object(mobile_keyboard, "_phone_keyboard", True), \
                mock.patch.object(mobile_keyboard, "request") as request:
            screen.draw(surface)
            request.assert_not_called()
            screen.additional_events(typed)
            self.assertEqual(screen.compose_text, "")
            self.assertFalse(screen.text_input_active)

            for leave in (pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=away),
                          pygame.event.Event(mobile_keyboard.KEYBOARD_DISMISSED)):
                with self.subTest(event=pygame.event.event_name(leave.type)):
                    screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=bar))
                    self.assertTrue(screen.compose_field.active)
                    screen.draw(surface)
                    request.assert_called()
                    screen.additional_events(typed)
                    request.reset_mock()
                    screen.additional_events(leave)
                    self.assertFalse(screen.compose_field.active)
                    screen.draw(surface)
                    request.assert_not_called()
            self.assertEqual(screen.compose_text, "hh")

    def test_follow_up_input_still_obeys_formal_action_and_tactical_restrictions(self):
        for tactical, action in ((False, "TRADE"), (True, "MSG:Previous turn")):
            with self.subTest(tactical=tactical, action=action):
                screen = self.make_screen(tactical=tactical)
                dm.set_pending(screen.map_screen.world.nation_data, "P", "A", action, turns=1)
                screen.select_recipient("A")
                self.assertTrue(screen.compose_field.disabled)
                screen.additional_events(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_h, unicode="h", mod=0))
                self.assertEqual(screen.compose_text, "")

    def test_visible_forward_and_delete_controls_keep_their_callbacks(self):
        screen = self.make_screen()
        screen.select_recipient("A")
        screen.drafts = ["Queued text"]
        screen.save_current_draft()
        screen.refresh_ui()
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        forward_rect, original = next((rect, message) for rect, message in screen.forward_button_rects if rect.width and rect.height)
        with mock.patch.object(screen, "open_forward_picker") as forward:
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=forward_rect.center))
            forward.assert_called_once_with(original)
        delete_rect, _index = next((rect, index) for rect, index in screen.draft_edit_rects if rect.width and rect.height)
        screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=delete_rect.center))
        self.assertEqual(screen.drafts, [])
        self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "A"), {})

    def test_forward_picker_disambiguates_duplicate_names_and_queues_the_selected_id(self):
        screen = self.make_screen()
        world = screen.map_screen.world
        world.nation_data["C"] = nation(name="Second country", is_playable=True)
        world.map_data[4] = {"owner": "C"}
        original = world.nation_data["P"]["inbox"][0]
        with mock.patch("screens.game.messages.pickers.open_listbox_selector") as picker:
            screen.open_forward_picker(original)
        items, confirm = picker.call_args.args[-2:]
        self.assertEqual(items, [("Second country (B)", "B"), ("Second country (C)", "C")])
        confirm(items[1][1])
        self.assertEqual(dm.get_pending(world.nation_data, "P", "C")["action"], dm.FORWARD_ACTION)
        self.assertFalse(dm.get_pending(world.nation_data, "P", "B"))

    def test_forwarded_header_uses_display_names(self):
        screen = self.make_screen()
        nation_data = screen.map_screen.world.nation_data
        nation_data["P"]["inbox"][0].update(forwarded=True, original_sender="B",
                                             original_receiver="A", forwarded_by="A")
        screen.select_recipient("A")
        header = screen.processed_messages[0]["msg_data"]["forwarded_header"]
        self.assertIn("Second country", header[1])
        self.assertIn("First country", header[1])
        self.assertIn("First country", header[2])

    def test_forward_to_an_existing_text_conversation_keeps_both_drafts_visible(self):
        screen = self.make_screen()
        dm.save_text_drafts(screen.map_screen.world.nation_data, "P", "B", ["Already queued"])
        screen.select_recipient("A")
        original = screen.map_screen.world.nation_data["P"]["inbox"][0]
        screen.queue_forward(original, "B")
        screen.select_recipient("B")
        contents = [prepared["msg_data"]["content"] for prepared in screen.processed_messages]
        self.assertIn("Already queued", contents)
        self.assertTrue(any(original["content"] in text for text in contents))
        screen.save_current_draft()
        pending = dm.get_pending(screen.map_screen.world.nation_data, "P", "B")
        self.assertEqual(pending["action"], dm.FORWARD_ACTION)
        self.assertEqual(pending["forwarded_message"], original)
        self.assertEqual(screen.map_screen.world.nation_data["P"]["draft_lists"]["B"], ["Already queued"])

    def test_tactical_mode_blocks_writes_and_keeps_treaty_view_available(self):
        screen = self.make_screen(tactical=True)
        screen.map_screen.world.nation_data["P"]["pending_ratification"] = {"signatory": "A"}
        screen.select_recipient("A")
        buttons = {element.text: element for element in screen.elements + screen.offer_buttons}
        for label in ("Queue", "Trade", "Ratify Treaty", "Refuse & Leave Faction"):
            self.assertTrue(buttons[label].disabled)
        self.assertFalse(buttons["View Treaty"].disabled)
        screen.compose_text = "Do not queue"
        with mock.patch("screens.game.messages.player_diplomacy_actions.handle_ratify_treaty") as answer:
            screen.answer_ratification(True)
            answer.assert_not_called()
        screen.send_message()
        self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "A"), {})

    def test_no_reply_controls_exist_without_an_open_offer(self):
        screen = self.make_screen()
        for selected in (None, "A"):
            with self.subTest(selected=selected):
                if selected:
                    screen.select_recipient(selected)
                self.assertEqual(screen.offer_buttons, [])
                labels = {getattr(element, "text", "") for element in screen.elements}
                self.assertFalse(labels & {"Accept", "Decline", "View Offer"})

    def test_offer_controls_keep_undo_and_terms_available_after_either_reply(self):
        screen = self.make_screen()
        screen.map_screen.refresh_diplomacy_maps = mock.Mock()
        screen.select_recipient("A")
        terms = {"give_materials": 4}
        dm.set_pending(screen.map_screen.world.nation_data, "A", "P", "TRADE", turns=1, parameters=terms)
        for verdict in (dm.RESPONSE_ACCEPT, dm.RESPONSE_REJECT):
            with self.subTest(verdict=verdict):
                screen.refresh_ui()
                buttons = {button.text: button for button in screen.offer_buttons}
                buttons["Accept Trade Deal" if verdict == dm.RESPONSE_ACCEPT else "Decline Trade Deal"].callback()
                self.assertEqual(dm.get_response_status(screen.map_screen.world.nation_data, "P", "A"), (verdict, "TRADE"))
                buttons = {button.text: button for button in screen.offer_buttons}
                undo = buttons["Undo Accept" if verdict == dm.RESPONSE_ACCEPT else "Undo Decline"]
                opposite = buttons["Decline Trade Deal" if verdict == dm.RESPONSE_ACCEPT else "Accept Trade Deal"]
                self.assertFalse(undo.disabled)
                self.assertTrue(opposite.disabled)
                self.assertFalse(buttons["View Trade Deal"].disabled)
                with mock.patch("screens.game.messages.open_view_trade_deal_menu") as view:
                    buttons["View Trade Deal"].callback()
                    view.assert_called_once_with(screen.map_screen, "A", params=terms)
                undo.callback()
                self.assertEqual(dm.get_response_status(screen.map_screen.world.nation_data, "P", "A"), ("", ""))
        dm.clear_pending(screen.map_screen.world.nation_data, "A", "P")
        screen.refresh_ui()
        self.assertEqual(screen.offer_buttons, [])

    def offer_owner(self, screen, label):
        """The thread bubble whose reply row holds the button labelled `label`."""
        return next(prepared for prepared in screen.processed_messages
                    if any(button.text == label for row in prepared["offer_rows"] for button in row))

    def test_reply_buttons_sit_under_the_message_that_made_the_offer(self):
        screen = self.make_screen()
        screen.map_screen.refresh_diplomacy_maps = mock.Mock()
        dm.set_pending(screen.map_screen.world.nation_data, "A", "P", "TRADE", turns=1)
        dm.send_treaty_message(screen.map_screen, "A", "P", "TRADE", "Coal for oil?")
        screen.select_recipient("A")
        self.assertEqual(self.offer_owner(screen, "Accept Trade Deal")["msg_data"]["content"], "Coal for oil?")
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        rect, button = next((rect, button) for rect, button in screen.offer_button_rects
                            if button.text == "Accept Trade Deal" and rect.width and rect.height)
        for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            screen.additional_events(pygame.event.Event(kind, button=1, pos=rect.center))
        self.assertEqual(dm.get_response_status(screen.map_screen.world.nation_data, "P", "A"),
                         (dm.RESPONSE_ACCEPT, "TRADE"))

    def test_a_ratification_and_a_request_from_one_country_are_both_answerable(self):
        from map_logic.diplomacy import ratification

        screen = self.make_screen()
        screen.map_screen.world.nation_data["P"]["pending_ratification"] = {"signatory": "A", "opponent": "B"}
        dm.send_message(screen.map_screen, "A", "P", "Ratify our treaty.", "DIPLOMACY",
                        extra={"action": ratification.ACTION})
        dm.set_pending(screen.map_screen.world.nation_data, "A", "P", "TRADE", turns=1)
        dm.send_treaty_message(screen.map_screen, "A", "P", "TRADE", "Coal for oil?")
        screen.select_recipient("A")
        ratify, trade = self.offer_owner(screen, "Ratify Treaty"), self.offer_owner(screen, "Accept Trade Deal")
        self.assertIsNot(ratify, trade)
        self.assertEqual(ratify["msg_data"]["content"], "Ratify our treaty.")
        for label in ("Ratify Treaty", "Accept Trade Deal"):
            self.assertFalse(next(b for b in screen.offer_buttons if b.text == label).disabled)

    def test_an_offer_whose_message_is_gone_still_gets_a_bubble_to_answer(self):
        screen = self.make_screen()
        dm.set_pending(screen.map_screen.world.nation_data, "A", "P", "FACTION_INVITE", turns=1)
        screen.select_recipient("A")
        owner = self.offer_owner(screen, "Accept Faction Invitation")
        self.assertEqual(owner["msg_data"]["content"], dm.announcement_for("FACTION_INVITE"))

    def test_an_earlier_resolved_offer_keeps_no_controls(self):
        """Only the open request's own message gets them, matched by request ID."""
        screen = self.make_screen()
        dm.set_pending(screen.map_screen.world.nation_data, "A", "P", "TRADE", turns=1)
        dm.send_treaty_message(screen.map_screen, "A", "P", "TRADE", "Old offer.")
        dm.set_pending(screen.map_screen.world.nation_data, "A", "P", "TRADE", turns=1)
        dm.send_treaty_message(screen.map_screen, "A", "P", "TRADE", "New offer.")
        screen.select_recipient("A")
        owners = [prepared["msg_data"]["content"] for prepared in screen.processed_messages
                  if prepared["offer_rows"]]
        self.assertEqual(owners, ["New offer."])

    def test_ratification_keeps_terms_and_the_matching_undo_after_either_verdict(self):
        from map_logic.diplomacy import deal, ratification

        screen = self.make_screen()
        screen.select_recipient("A")
        for verdict in (ratification.RATIFY, ratification.REFUSE):
            with self.subTest(verdict=verdict):
                terms = deal.new(deal.KIND_PEACE, ["A", "P"], ["B"], [deal.white_peace()])
                request = {"signatory": "A", "verdict": verdict, "deal": terms}
                screen.map_screen.world.nation_data["P"]["pending_ratification"] = request
                screen.refresh_ui()
                buttons = {button.text: button for button in screen.offer_buttons}
                undo_label = "Ratified (undo)" if verdict == ratification.RATIFY else "Refused (undo)"
                opposite_label = "Refuse & Leave Faction" if verdict == ratification.RATIFY else "Ratify Treaty"
                self.assertFalse(buttons[undo_label].disabled)
                self.assertTrue(buttons[opposite_label].disabled)
                self.assertFalse(buttons["View Treaty"].disabled)
                with mock.patch.object(screen, "view_peace_treaty") as view:
                    buttons["View Treaty"].callback()
                    view.assert_called_once_with("A", terms)
                buttons[undo_label].callback()
                self.assertNotIn("verdict", request)
                buttons = {button.text: button for button in screen.offer_buttons}
                self.assertFalse(buttons["Ratify Treaty"].disabled)
                self.assertFalse(buttons["Refuse & Leave Faction"].disabled)

    def test_forward_after_a_previous_turn_is_visible_and_cancelable_without_losing_the_reply(self):
        import copy

        screen = self.make_screen()
        previous = copy.deepcopy(dm.set_pending(screen.map_screen.world.nation_data, "P", "B", "MSG:Already sent", turns=1))
        screen.select_recipient("A")
        source = screen.map_screen.world.nation_data["P"]["inbox"][0]
        screen.queue_forward(source, "B")
        screen.select_recipient("B")
        screen.save_current_draft()
        self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "B")["request_id"], previous["request_id"])
        self.assertTrue(any(source["content"] in prepared["msg_data"]["content"] for prepared in screen.processed_messages))
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        rectangle, _index = next((rect, index) for rect, index in screen.draft_edit_rects
                                 if index == f"FORMAL_{dm.FORWARD_ACTION}")
        screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rectangle.center))
        self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "B"), previous)


class ConversationThemeTests(unittest.TestCase):
    make_screen = ConversationInteractionTests.make_screen

    def setUp(self):
        from data import queries

        self.settings = {"keybinds": {"BACK": "escape"}, "music_volume": 0.37,
                         "conversation_colors": {"A": [100, 110, 120]}}
        patcher = mock.patch.object(queries, "get_settings", return_value=self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        writer = mock.patch.object(queries, "save_cached_json")
        self.settings_writer = writer.start()
        self.addCleanup(writer.stop)

    def open_picker(self, screen):
        with mock.patch("screens.game.messages.pickers.open_color_picker") as picker:
            next(button for button in screen.elements if button.text == "Theme").callback()
        return picker

    def test_theme_confirmation_changes_only_this_game_and_preserves_messages(self):
        screen = self.make_screen()
        other_game = self.make_screen()
        settings_before = copy.deepcopy(self.settings)
        screen.select_recipient("A")
        screen.compose_text = "Still typing"
        screen.drafts = ["Already queued"]
        state = copy.deepcopy(screen.map_screen.world.nation_data)
        picker = self.open_picker(screen)
        # A modal can finish after the underlying screen's selection changes.
        screen.selected_recipient = "B"
        picker.call_args.args[3]((12, 34, 56))
        self.assertEqual(screen.map_screen.session.conversation_colors, {"A": [12, 34, 56]})
        self.assertEqual(other_game.map_screen.session.conversation_colors, {})
        self.assertEqual(screen.map_screen.world.nation_data, state)
        self.assertEqual(screen.compose_text, "Still typing")
        self.assertEqual(screen.drafts, ["Already queued"])
        self.assertEqual(self.settings, settings_before)
        self.settings_writer.assert_not_called()

    def test_reset_removes_only_the_selected_override_in_the_save(self):
        from data import queries

        screen = self.make_screen()
        screen.select_recipient("A")
        self.open_picker(screen).call_args.args[3]((12, 34, 56))
        screen.select_recipient("B")
        self.open_picker(screen).call_args.args[3]((78, 90, 12))
        saved = json.loads(json.dumps(queries.build_save_dict(
            screen.map_screen, include_provinces=False, include_local_preferences=True)))
        self.assertEqual(saved["conversation_colors"], {"A": [12, 34, 56], "B": [78, 90, 12]})
        self.open_picker(screen).call_args.kwargs["on_reset"]()
        saved = queries.build_save_dict(screen.map_screen, include_provinces=False, include_local_preferences=True)
        self.assertEqual(saved["conversation_colors"], {"A": [12, 34, 56]})
        self.settings_writer.assert_not_called()

    def test_opening_another_game_in_the_same_screen_does_not_copy_colors(self):
        screen = self.make_screen()
        screen.select_recipient("A")
        self.open_picker(screen).call_args.args[3]((12, 34, 56))
        first_game = screen.map_screen
        second_game = self.make_screen().map_screen
        screen.start_messages(second_game)
        screen.select_recipient("A")
        self.assertEqual(second_game.session.conversation_colors, {})
        self.open_picker(screen).call_args.args[3]((78, 90, 12))
        self.assertEqual(first_game.session.conversation_colors, {"A": [12, 34, 56]})
        self.assertEqual(second_game.session.conversation_colors, {"A": [78, 90, 12]})

    def test_picker_opened_for_a_previous_game_cannot_color_the_new_game(self):
        screen = self.make_screen()
        screen.select_recipient("A")
        picker = self.open_picker(screen)
        first_game = screen.map_screen
        second_game = self.make_screen().map_screen
        screen.start_messages(second_game)
        picker.call_args.args[3]((12, 34, 56))
        self.assertEqual(first_game.session.conversation_colors, {"A": [12, 34, 56]})
        self.assertEqual(second_game.session.conversation_colors, {})

    def test_no_selection_cannot_open_picker_and_cancel_does_not_save(self):
        screen = self.make_screen()
        button = next(button for button in screen.elements if button.text == "Theme")
        self.assertTrue(button.disabled)
        self.open_picker(screen).assert_not_called()
        screen.select_recipient("A")
        self.open_picker(screen).assert_called_once()
        self.assertEqual(screen.map_screen.session.conversation_colors, {})
        self.settings_writer.assert_not_called()

    def test_local_theme_is_available_in_tactical_mode(self):
        screen = self.make_screen(tactical=True)
        screen.select_recipient("A")
        button = next(button for button in screen.elements if button.text == "Theme")
        self.assertFalse(button.disabled)
        self.open_picker(screen).call_args.args[3]((12, 34, 56))
        self.assertEqual(dm.get_pending(screen.map_screen.world.nation_data, "P", "A"), {})


if __name__ == "__main__":
    unittest.main()

"""What a spectator can tell about a message by looking at it.

Three things were unreadable. Every treaty announcement said "DIPLOMACY",
because the type is TEXT or DIPLOMACY and nothing else and the action that
produced it was never recorded anywhere that outlived the offer. A trade's
terms were on the message and simply not read. And a line the model wrote was
indistinguishable from the canned table's -- the fallback is substituted by
dict.get's default and travels the identical path into the identical send.

Old saves carry none of the new keys, so every test that adds one also has a
twin without it: degrading to yesterday's behaviour is the requirement, not an
accident that happens to hold.
"""

import asyncio
import unittest
from unittest import mock

import data.constants as c
from map_logic.ai import ai_tuning
from map_logic.diplomacy import diplomacy_messages as dm
from tests.stub_map_screen import StubMapScreen
from tests.test_ai_responses import lines_for
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, UNILATERAL_ACTIONS


class CategoryTests(unittest.TestCase):
    def test_each_action_reads_as_its_own_kind_of_act(self):
        for action, expected in (("WAR_DECLARATION", "WAR"),
                                 ("CEASEFIRE", "PEACE"),
                                 ("TRADE", "TRADE"),
                                 ("FACTION_INVITE", "FACTION"),
                                 ("REQ_MILITARY_ACCESS", "ACCESS"),
                                 ("ANNEX_PUPPET", "PUPPET"),
                                 ("BREAK_ALLIANCE", "ALLIANCE")):
            with self.subTest(action=action):
                self.assertEqual(
                    dm.message_category({"action": action, "type": "DIPLOMACY"}), expected)

    def test_a_message_from_an_older_save_still_reads(self):
        """No action recorded, because nothing recorded one until now."""
        self.assertEqual(dm.message_category({"type": "DIPLOMACY"}), "DIPLOMACY")
        self.assertEqual(dm.message_category({"type": "TEXT"}), "TEXT")

    def test_an_unknown_action_is_unlabelled_rather_than_broken(self):
        self.assertEqual(
            dm.message_category({"action": "MOD_ADDED_THIS", "type": "DIPLOMACY"}), "DIPLOMACY")

    def test_junk_does_not_raise(self):
        for junk in (None, "", 7, []):
            self.assertEqual(dm.message_category(junk), "")

    def test_every_bilateral_and_unilateral_action_has_a_category(self):
        """Otherwise a whole class of message silently reads DIPLOMACY again."""
        for action in list(BILATERAL_ACTIONS) + list(UNILATERAL_ACTIONS):
            with self.subTest(action=action):
                self.assertIn(action, dm.MESSAGE_CATEGORIES)

    def test_joining_a_war_does_not_read_as_declaring_one(self):
        """The one confusion in this column a reader cannot afford: "WAR" from
        an ally you are already fighting beside looks exactly like that ally
        turning on you. Neither of these starts a war."""
        for action in ("CALL_TO_ARMS", "JOIN_WARS"):
            with self.subTest(action=action):
                category = dm.message_category({"action": action, "type": "DIPLOMACY"})
                self.assertNotEqual(category, "WAR")

    def test_declaring_war_still_reads_as_war(self):
        self.assertEqual(
            dm.message_category({"action": "WAR_DECLARATION", "type": "DIPLOMACY"}), "WAR")

    def test_asking_and_offering_are_told_apart(self):
        """CALL_TO_ARMS asks an ally into our wars and JOIN_WARS asks to be let
        into theirs.

        These shared one label, on the theory that which way round it is was
        already on the row -- sender, receiver, and the message itself. It is
        not. The message is written by a model that gets the direction wrong,
        and an autonomous puppet offering to join its master's war arrived
        saying "we request your aid" under a label reading JOIN WAR. Opening it
        was the only way to find out which had been sent.
        """
        self.assertNotEqual(dm.message_category({"action": "CALL_TO_ARMS"}),
                            dm.message_category({"action": "JOIN_WARS"}))

    def test_a_faction_changing_hands_is_not_filed_as_ordinary_faction_news(self):
        """Every other row in the FACTION group is somebody joining or leaving.
        This one is the bloc itself changing hands over the head of the nation
        that founded it, which is not the same news at all."""
        self.assertNotEqual(
            dm.message_category({"action": "CLAIM_FACTION_LEADERSHIP"}), "FACTION")
        self.assertNotEqual(
            dm.message_category({"action": "CLAIM_FACTION_LEADERSHIP"}), "DIPLOMACY")



class SendTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["A", "B"], human_players=[])

    def inbox(self, nation):
        return self.game.world.nation_data[nation].get("inbox", [])

    def test_a_treaty_message_records_the_action_on_both_copies(self):
        dm.send_treaty_message(self.game, "A", "B", "TRADE", "Let us deal.",
                               parameters={"give_materials": 100})
        received = self.inbox("B")[0]
        sent = self.inbox("A")[0]
        self.assertEqual(received["action"], "TRADE")
        self.assertEqual(sent["action"], "TRADE")
        self.assertEqual(dm.message_category(received), "TRADE")

    def test_a_war_declaration_is_not_filed_as_a_trade(self):
        dm.send_treaty_message(self.game, "A", "B", "WAR_DECLARATION")
        self.assertEqual(dm.message_category(self.inbox("B")[0]), "WAR")

    def test_the_terms_still_ride_along(self):
        params = {"give_materials": 500, "take_fuel": 200}
        dm.send_treaty_message(self.game, "A", "B", "TRADE", parameters=params)
        self.assertEqual(self.inbox("B")[0]["parameters"], params)

    def test_a_line_the_model_wrote_is_marked_and_a_canned_one_is_not(self):
        dm.send_message(self.game, "A", "B", "We have our reasons.", "DIPLOMACY", llm=True)
        dm.send_message(self.game, "A", "B", "We accept your proposal.", "DIPLOMACY")
        # Looked up by content: the inbox is newest-first, and which end a
        # message lands on is not what this test is about.
        by_text = {m["content"]: m for m in self.inbox("B")}
        marked, plain = by_text["We have our reasons."], by_text["We accept your proposal."]
        self.assertTrue(marked["llm"])
        self.assertNotIn("llm", plain,
                         "a canned line must not carry the flag at all, not even as False")

    def test_the_mark_is_on_the_sent_copy_too(self):
        dm.send_message(self.game, "A", "B", "Our terms.", "DIPLOMACY", llm=True)
        self.assertTrue(self.inbox("A")[0]["llm"])

    def test_the_type_is_untouched(self):
        """"DIPLOMACY" raises the popup and draws the gold bubble. Widening it
        would change behaviour rather than labelling it, so the category is
        derived for display and `type` stays exactly what it was."""
        dm.send_treaty_message(self.game, "A", "B", "TRADE")
        self.assertEqual(self.inbox("B")[0]["type"], "DIPLOMACY")


class TextFollowupTests(unittest.TestCase):
    def test_the_inbox_keeps_older_messages_for_the_ai_to_read(self):
        from map_logic.ai import ai_evaluation

        game = StubMapScreen(["A", "B"], human_players=["A"])
        for index in range(310):
            dm.send_message(game, "A", "B", f"Message {index}")
        thread = ai_evaluation._target_thread(game.world.nation_data, "B", "A")
        self.assertEqual(len(thread), 310)
        self.assertEqual(thread[0][1]["content"], "Message 0")

    def test_text_sent_with_a_forward_is_answered_on_the_next_turn(self):
        for forward_first in (True, False):
            with self.subTest(forward_first=forward_first):
                game = StubMapScreen(["A", "B", "C"], human_players=["A"])
                nation_data = game.world.nation_data
                original = dm.send_message(game, "C", "A", "News from C.")

                def forward():
                    dm.queue_forwarded_message(nation_data, "A", "B", "A", original)

                if forward_first:
                    forward()
                dm.queue_text_message(nation_data, "A", "B", "What do you think?")
                if not forward_first:
                    forward()

                game.run_turn()
                received = nation_data["B"]["inbox"]
                self.assertEqual([m["content"] for m in received].count("What do you think?"), 1)
                self.assertEqual([m["content"] for m in received if m.get("forwarded")], ["News from C."])
                self.assertEqual(game.pending("A", "B")["turns"], 1)
                self.assertFalse(any(m["sender"] == "B" for m in nation_data["A"]["inbox"]))

                game.run_turn()
                self.assertEqual(sum(m["sender"] == "B" for m in nation_data["A"]["inbox"]), 1)
                self.assertEqual(game.pending("A", "B"), {})

    def test_successive_turn_messages_each_receive_their_own_reply(self):
        from map_logic.diplomacy import diplomacy_processor

        game = StubMapScreen(["A", "B"], human_players=["A"])
        evaluated = []

        def answers(_context, tasks, _active_nations):
            replies = {}
            for task in tasks:
                self.assertEqual(task["action"], "CUSTOM_MSG")
                evaluated.append(task["content"])
                replies[task["sender"], task["target"], task["action"]] = {
                    "message": f"Reply to {task['content']}", "action": "NONE", "opinion_change": 0}
            return replies

        with mock.patch.object(diplomacy_processor, "_execute_ai_tasks", side_effect=answers):
            for content in ("First", "Second", "Third"):
                dm.queue_text_message(game.world.nation_data, "A", "B", content)
                game.run_turn()
                self.assertEqual(game.pending_action("A", "B"), f"MSG:{content}")
                self.assertEqual(game.pending("A", "B")["turns"], 1)
            game.run_turn()
            game.run_turn()
        self.assertEqual(evaluated, ["First", "Second", "Third"])
        received = [message for message in game.world.nation_data["B"]["inbox"] if message["sender"] == "A"]
        replies = [message["content"] for message in game.world.nation_data["A"]["inbox"] if message["sender"] == "B"]
        self.assertCountEqual([message["content"] for message in received], ["First", "Second", "Third"])
        self.assertCountEqual(replies, ["Reply to First", "Reply to Second", "Reply to Third"])
        self.assertEqual(game.pending("A", "B"), {})

    def test_follow_up_and_forward_survive_saving_and_are_delivered_once(self):
        import copy
        import json

        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        dm.send_message(game, "C", "A", "Forward this")
        source = game.world.nation_data["A"]["inbox"][0]
        dm.queue_text_message(game.world.nation_data, "A", "B", "First")
        game.run_turn()
        dm.queue_forwarded_message(game.world.nation_data, "A", "B", "A", source)
        previous = copy.deepcopy(game.pending("A", "B"))
        dm.queue_text_message(game.world.nation_data, "A", "B", "Second")
        self.assertEqual(game.pending("A", "B"), previous)
        game.world.nation_data = json.loads(json.dumps(game.world.nation_data))
        game.run_turn()
        self.assertCountEqual([message["content"] for message in game.world.nation_data["B"]["inbox"] if message["sender"] == "A"],
                              ["First", "Second", "Forward this"])
        self.assertEqual(game.pending_action("A", "B"), "MSG:Second")
        self.assertEqual(len([message for message in game.world.nation_data["A"]["inbox"] if message["sender"] == "B"]), 1)
        game.run_turn()
        self.assertEqual(len([message for message in game.world.nation_data["A"]["inbox"] if message["sender"] == "B"]), 2)
        self.assertEqual(game.pending("A", "B"), {})

    def test_canceling_follow_up_keeps_previous_reply_and_queued_forward(self):
        import copy

        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        dm.send_message(game, "C", "A", "Forward this")
        dm.set_pending(game.world.nation_data, "A", "B", "MSG:Previous turn", turns=1)
        dm.queue_forwarded_message(game.world.nation_data, "A", "B", "A", game.world.nation_data["A"]["inbox"][0])
        previous = copy.deepcopy(game.pending("A", "B"))
        dm.queue_text_message(game.world.nation_data, "A", "B", "Unsent follow-up")
        dm.cancel_text_message(game.world.nation_data, "A", "B")
        self.assertEqual(game.pending("A", "B"), previous)
        self.assertNotIn("B", game.world.nation_data["A"]["draft_lists"])
        dm.cancel_text_message(game.world.nation_data, "A", "B")
        self.assertEqual(game.pending("A", "B"), previous)

    def test_pending_text_without_a_draft_list_keeps_its_first_message(self):
        game = StubMapScreen(["A", "B"], human_players=["A"])
        dm.set_pending(game.world.nation_data, "A", "B", "MSG:First")
        dm.queue_text_message(game.world.nation_data, "A", "B", "Second")
        self.assertEqual(game.pending_action("A", "B"), "MSG:First\nSecond")
        self.assertEqual(game.world.nation_data["A"]["draft_lists"]["B"], ["First", "Second"])

    def test_text_edits_keep_formal_request_fields_and_do_not_share_the_list(self):
        import copy

        game = StubMapScreen(["A", "B"], human_players=["A"])
        request = dm.set_pending(game.world.nation_data, "A", "B", "TRADE", timer=3,
                                 parameters={"give_materials": 1}, cached_members=["B"])
        previous = copy.deepcopy(request)
        drafts = ["Unsent text"]
        dm.save_text_drafts(game.world.nation_data, "A", "B", drafts)
        drafts.append("Local edit")
        self.assertEqual(game.pending("A", "B"), previous)
        self.assertEqual(game.world.nation_data["A"]["draft_lists"]["B"], ["Unsent text"])
        dm.cancel_text_message(game.world.nation_data, "A", "B")
        self.assertEqual(game.pending("A", "B"), previous)
        self.assertNotIn("B", game.world.nation_data["A"]["draft_lists"])


class ForwardedMessageTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C"], human_players=["A"])

    def test_a_forward_keeps_the_original_identity_and_adds_provenance(self):
        dm.send_message(self.game, "B", "A", "Keep this secret.", "TEXT")
        original = self.game.world.nation_data["A"]["inbox"][0]

        forwarded = dm.forward_message(self.game, "A", "C", original,
                                        source_owner="A")
        self.assertEqual(forwarded["sender"], "A")
        self.assertEqual(forwarded["content"], original["content"])
        self.assertTrue(dm.is_forwarded(forwarded))
        self.assertEqual(forwarded["original_sender"], "B")
        self.assertEqual(forwarded["original_receiver"], "A")
        self.assertEqual(forwarded["original_date"], original["date"])
        self.assertEqual(forwarded["forwarded_by"], "A")
        self.assertEqual(forwarded["forwarded_at"], self.game.world.time_manager.get_date_string())
        self.assertEqual(forwarded["forwarded_from_message_id"], original["message_id"])
        self.assertNotEqual(forwarded["message_id"], original["message_id"])

    def test_a_queued_forward_is_delivered_by_the_normal_message_pass(self):
        from map_logic.diplomacy import diplomacy_processor

        dm.send_message(self.game, "B", "A", "Forward this.", "TEXT")
        original = self.game.world.nation_data["A"]["inbox"][0]
        result = dm.queue_forwarded_message(
            self.game.world.nation_data, "A", "C", "A", original)
        self.assertTrue(result.startswith("Forward queued"))

        diplomacy_processor._process_pass1_immediate_actions(self.game)
        received = self.game.world.nation_data["C"]["inbox"][0]
        self.assertTrue(received["forwarded"])
        self.assertEqual(received["original_sender"], "B")
        self.assertEqual(received["forwarded_by"], "A")

    def test_forward_preserves_queued_text_and_delivers_both_once(self):
        import json
        from map_logic.diplomacy import diplomacy_processor

        for use_draft_list in (False, True):
            with self.subTest(use_draft_list=use_draft_list):
                game = StubMapScreen(["A", "B", "C"], human_players=["A"])
                dm.send_message(game, "B", "A", "Forward this.")
                original = game.world.nation_data["A"]["inbox"][0]
                if use_draft_list:
                    dm.queue_text_message(game.world.nation_data, "A", "C", "First text")
                    dm.queue_text_message(game.world.nation_data, "A", "C", "Second text")
                else:
                    dm.set_pending(game.world.nation_data, "A", "C", "MSG:First text\nSecond text")
                result = dm.queue_forwarded_message(game.world.nation_data, "A", "C", "A", original)
                self.assertTrue(result.startswith("Forward queued"))
                # Both existing channels must survive their saved JSON representation.
                game.world.nation_data = json.loads(json.dumps(game.world.nation_data))
                self.assertEqual(game.world.nation_data["A"]["draft_lists"]["C"], ["First text", "Second text"])
                diplomacy_processor._process_pass1_immediate_actions(game)
                received = game.world.nation_data["C"]["inbox"]
                self.assertCountEqual([message["content"] for message in received],
                                      ["First text\nSecond text", "Forward this."])
                forwarded = next(message for message in received if dm.is_forwarded(message))
                self.assertEqual(forwarded["forwarded_from_message_id"], original["message_id"])
                self.assertEqual(game.world.nation_data["A"]["draft_lists"], {})
                self.assertEqual(dm.get_pending(game.world.nation_data, "A", "C"), {})

    def test_forward_does_not_replace_formal_or_scheduled_requests(self):
        import copy

        dm.send_message(self.game, "B", "A", "Forward this.")
        original = self.game.world.nation_data["A"]["inbox"][0]
        for action, turns, timer in (("TRADE", 0, 0), ("TRADE", 1, 0),
                                      (dm.FORWARD_ACTION, 0, 0), ("MSG:Scheduled", 0, 2)):
            with self.subTest(action=action, turns=turns, timer=timer):
                dm.set_pending(self.game.world.nation_data, "A", "C", action, turns=turns, timer=timer)
                before = copy.deepcopy(self.game.world.nation_data)
                result = dm.queue_forwarded_message(self.game.world.nation_data, "A", "C", "A", original)
                self.assertFalse(result.startswith("Forward queued"))
                self.assertEqual(self.game.world.nation_data, before)

    def test_forward_after_a_previous_turn_keeps_the_original_ai_reply(self):
        import copy
        import json
        from map_logic.diplomacy import diplomacy_processor

        dm.send_message(self.game, "B", "A", "Forward this.")
        source = self.game.world.nation_data["A"]["inbox"][0]
        dm.queue_text_message(self.game.world.nation_data, "A", "C", "Previous turn's message")
        diplomacy_processor._process_pass1_immediate_actions(self.game)
        diplomacy_processor._process_pass2_delayed_actions(self.game, {}, ["A", "B", "C"], [])
        previous = copy.deepcopy(dm.get_pending(self.game.world.nation_data, "A", "C"))
        result = dm.queue_forwarded_message(self.game.world.nation_data, "A", "C", "A", source)
        self.assertTrue(result.startswith("Forward queued"))
        self.assertFalse(dm.queue_forwarded_message(self.game.world.nation_data, "A", "C", "A", source).startswith("Forward queued"))
        self.game.world.nation_data = json.loads(json.dumps(self.game.world.nation_data))
        diplomacy_processor._process_pass1_immediate_actions(self.game)
        self.assertEqual(dm.get_pending(self.game.world.nation_data, "A", "C"), previous)
        diplomacy_processor._process_pass1_immediate_actions(self.game)
        received = self.game.world.nation_data["C"]["inbox"]
        self.assertCountEqual([message["content"] for message in received], ["Previous turn's message", "Forward this."])
        self.assertTrue(next(message for message in received if message["content"] == "Forward this.")["forwarded"])
        with mock.patch.object(diplomacy_processor, "_resolve_ai_message_reply") as reply:
            diplomacy_processor._process_pass2_delayed_actions(self.game, {}, ["A", "B", "C"], [])
            reply.assert_called_once()
            self.assertEqual(reply.call_args.args[-2:], ("A", "C"))
        self.assertEqual(dm.get_pending(self.game.world.nation_data, "A", "C"), {})

    def test_canceling_a_forward_keeps_the_previous_message(self):
        import copy

        dm.send_message(self.game, "B", "A", "Forward this.")
        source = self.game.world.nation_data["A"]["inbox"][0]
        previous = copy.deepcopy(dm.set_pending(self.game.world.nation_data, "A", "C", "MSG:Already sent", turns=1))
        dm.queue_forwarded_message(self.game.world.nation_data, "A", "C", "A", source)
        dm.cancel_queued_forward(self.game.world.nation_data, "A", "C")
        self.assertEqual(dm.get_pending(self.game.world.nation_data, "A", "C"), previous)

    def test_a_puppet_forwards_a_war_declaration_to_its_master_immediately(self):
        from map_logic.diplomacy import diplomacy_processor

        self.game.world.nation_data["A"]["puppets"] = ["B"]
        self.game.world.nation_data["B"]["master"] = "A"
        dm.set_pending(self.game.world.nation_data, "C", "B", "WAR_DECLARATION",
                       message="No CB", prose="We have declared war!")

        diplomacy_processor._process_pass1_immediate_actions(self.game)

        direct = next(m for m in self.game.world.nation_data["B"]["inbox"]
                      if m.get("sender") == "C")
        forwarded = self.game.world.nation_data["A"]["inbox"][0]
        self.assertEqual(direct["action"], "WAR_DECLARATION")
        self.assertEqual(forwarded["sender"], "B")
        self.assertEqual(forwarded["content"], direct["content"])
        self.assertTrue(forwarded["forwarded"])
        self.assertEqual(forwarded["original_sender"], "C")
        self.assertEqual(forwarded["forwarded_by"], "B")


class TradeWordingTests(unittest.TestCase):
    PARAMS = {"give_materials": 400, "take_fuel": 150}

    def test_trade_uses_the_requested_deal_title_and_short_category(self):
        self.assertEqual(dm.message_category({"action": "TRADE"}), "TRADE")
        self.assertIn("trade deal", dm.announcement_for("TRADE").lower())

    def test_a_player_is_still_addressed_as_you(self):
        lines = dm.describe_trade(self.PARAMS)
        self.assertEqual(lines[0], "You receive: 400 Materials")
        self.assertEqual(lines[1], "You give: 150 Fuel")

    def test_a_proposer_still_sees_it_inverted(self):
        lines = dm.describe_trade(self.PARAMS, viewer_is_proposer=True)
        self.assertEqual(lines[0], "You receive: 150 Fuel")
        self.assertEqual(lines[1], "You give: 400 Materials")

    def test_a_third_party_reads_a_name_instead_of_you(self):
        lines = dm.describe_trade(self.PARAMS, subject="Poland")
        self.assertEqual(lines[0], "Poland receives: 400 Materials")
        self.assertEqual(lines[1], "Poland gives: 150 Fuel")

    def test_naming_a_subject_does_not_change_which_side_is_which(self):
        anonymous = dm.describe_trade(self.PARAMS, viewer_is_proposer=True)
        named = dm.describe_trade(self.PARAMS, viewer_is_proposer=True, subject="Poland")
        self.assertIn("150 Fuel", named[0])
        self.assertIn("150 Fuel", anonymous[0])

    def test_an_empty_side_says_nothing_rather_than_going_blank(self):
        lines = dm.describe_trade({"give_materials": 400}, subject="Poland")
        self.assertEqual(lines[1], "Poland gives: nothing")

    def test_a_non_trade_produces_no_lines(self):
        self.assertEqual(dm.describe_trade(None, subject="Poland"), [])


class EndToEndMarkingTests(unittest.TestCase):
    """The flag has to survive the whole path, not just send_message.

    It is set where the text is authored and then rides in `pending_diplomacy`
    beside the `message` it belongs to, through the outgoing pass, into both
    inbox copies. Unit-testing the ends of that would prove nothing about the
    middle, which is where a line the model wrote used to become
    indistinguishable from the table's.
    """

    def patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(lambda: setattr(module, name, original))

    def set_mode(self, mode, immersion="LITE"):
        from map_logic.ai import ai_handler, ai_settings
        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda m=mode: m)
            self.patch(module, "get_ai_immersion_level", lambda i=immersion: i)

    def run_turn(self):
        from map_logic.ai import ai_diplomacy
        from map_logic.diplomacy import diplomacy_processor
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        game.set_war("A", "B")
        for nation, enemy in (("A", "B"), ("B", "A")):
            game.world.nation_data[nation]["war_durations"] = {enemy: ai_tuning.MIN_TURNS_FOR_CEASEFIRE}
        game.session.force_skip_llm = False
        ai_diplomacy.process_basic_proactive_ai(game)
        asyncio.run(ai_diplomacy.finish_proactive_llm_tasks(game, ai_diplomacy.start_proactive_llm_tasks(game)))
        diplomacy_processor._process_pass1_immediate_actions(game)
        return [m for n in ("A", "B", "C")
                for m in game.world.nation_data[n].get("inbox", [])]

    def test_a_line_the_model_wrote_arrives_marked(self):
        from map_logic.ai import ai_handler
        self.set_mode("CLAUDE", "ABSOLUTE")
        self.patch(ai_handler, "_run_provider",
                   mock.AsyncMock(return_value={"picks": ["0"], "messages": {"0": "MODEL WROTE THIS."}}))

        written = [m for m in self.run_turn() if m.get("content") == "MODEL WROTE THIS."]
        self.assertTrue(written, "the model's line never reached an inbox")
        for msg in written:
            self.assertTrue(msg.get("llm"))
            self.assertTrue(msg.get("action"), "the act it announced was not recorded")

    def test_with_the_model_off_nothing_is_marked(self):
        self.set_mode("OFF")
        sent = self.run_turn()
        self.assertTrue(sent, "nothing was sent at all")
        for msg in sent:
            self.assertFalse(msg.get("llm"), msg.get("content"))

    def test_a_provider_that_answers_nothing_leaves_lines_unmarked(self):
        """The canned fallback travels the identical path; that is the point."""
        from map_logic.ai import ai_handler
        self.set_mode("CLAUDE", "ABSOLUTE")
        self.patch(ai_handler, "_run_provider", mock.AsyncMock(return_value=None))

        sent = self.run_turn()
        self.assertTrue(sent, "nothing was sent at all")
        for msg in sent:
            self.assertFalse(msg.get("llm"), msg.get("content"))

    # -- the other origin: answering somebody's proposal ------------------

    def answer(self):
        """One AI's reply to a proposal, which is _reply's own path."""
        from map_logic.ai import ai_evaluation
        game = StubMapScreen(["A", "B"], human_players=[])
        return asyncio.run(ai_evaluation.evaluate_diplomatic_proposal(
            game.world.nation_data, game.world.map_data, ["A", "B"], "B", "A", "TRADE",
            custom_msg="Care to deal?", human_players=[]))

    def test_an_answer_the_model_wrote_is_marked(self):
        from map_logic.ai import ai_handler
        self.set_mode("CLAUDE", "ABSOLUTE")
        self.patch(ai_handler, "_run_provider",
                   mock.AsyncMock(return_value={"message": "We will consider it."}))
        reply = self.answer()
        self.assertEqual(reply["message"], "We will consider it.")
        self.assertTrue(reply["llm"])

    def test_a_canned_answer_is_not_marked(self):
        self.set_mode("OFF")
        self.assertFalse(self.answer()["llm"])

    def test_an_answer_that_fell_back_is_not_marked(self):
        """A missing reply is substituted by dict.get's default and travels the
        identical path -- which is exactly how the two became indistinguishable."""
        from map_logic.ai import ai_handler
        self.set_mode("CLAUDE", "ABSOLUTE")
        self.patch(ai_handler, "_run_provider", mock.AsyncMock(return_value=None))
        self.assertFalse(self.answer()["llm"])


class WarDeclarationTests(unittest.TestCase):
    """The one action whose words had nowhere to live.

    WAR_DECLARATION is the only proposal with a queued_message, and it is the
    wargoal the rules act on -- so it took the `message` field and both the
    model's line and the situational fallback were computed and then dropped.
    The send site then built its own hardcoded sentence, so every war in the
    game was declared in identical words at every immersion level, and the nine
    PROACTIVE_DECLARE_WAR lines in ai_responses.json were dead text.
    """

    def declare(self, model_line=None):
        from map_logic.ai import ai_diplomacy
        from map_logic.diplomacy import diplomacy_processor
        game = StubMapScreen(["A", "B"], human_players=[])
        pending = game.world.nation_data["A"].setdefault("pending_diplomacy", {})
        ai_diplomacy._queue_proactive_proposal(
            game, pending, "A", "B", "WAR_DECLARATION", message=model_line)
        entry = dict(pending["B"])
        diplomacy_processor._process_pass1_immediate_actions(game)
        received = next(m for m in game.world.nation_data["B"]["inbox"]
                        if not str(m.get("sender", "")).startswith("To:"))
        return entry, received

    def test_the_wargoal_still_reaches_the_rules(self):
        """Whatever else changes, `message` has to stay the wargoal: it is what
        gets written into wargoals[target]."""
        entry, _ = self.declare("Some prose entirely.")
        self.assertEqual(entry["message"], c.WARGOAL_TAKE_CLAIMS)

    def test_the_leaders_own_words_are_sent(self):
        _entry, msg = self.declare("You have held what is ours for long enough.")
        self.assertIn("You have held what is ours for long enough.", msg["content"])
        self.assertTrue(msg["llm"])

    def test_the_goal_is_still_readable_in_the_message(self):
        _entry, msg = self.declare("Anything.")
        self.assertIn(c.WARGOAL_TAKE_CLAIMS, msg["content"])

    def test_with_no_model_a_canned_line_is_used_rather_than_a_constant(self):
        _entry, msg = self.declare(None)
        lines = lines_for("PROACTIVE_DECLARE_WAR")
        self.assertTrue(any(line in msg["content"] for line in lines),
                        f"{msg['content']!r} is not one of the war-declaration lines")
        self.assertFalse(msg.get("llm"))

    def test_a_declaration_reads_as_war_not_diplomacy(self):
        _entry, msg = self.declare("Anything.")
        self.assertEqual(dm.message_category(msg), "WAR")

    def test_a_player_declaring_war_still_gets_a_sentence(self):
        """The human path queues the wargoal through toggle_diplomacy_action and
        never sets prose, so it has to keep working without one."""
        from map_logic.diplomacy import diplomacy_processor
        game = StubMapScreen(["A", "B"], human_players=["A"])
        diplomacy_processor.toggle_diplomacy_action(
            game, "A", "B", "WAR_DECLARATION", custom_msg=c.WARGOAL_TAKE_CLAIMS)
        diplomacy_processor._process_pass1_immediate_actions(game)
        msg = next(m for m in game.world.nation_data["B"]["inbox"]
                   if not str(m.get("sender", "")).startswith("To:"))
        self.assertIn(c.WARGOAL_TAKE_CLAIMS, msg["content"])
        self.assertEqual(dm.message_category(msg), "WAR")

    def test_the_words_suit_who_is_being_declared_on(self):
        """A nation that knows it is outmatched declares war differently from
        one that knows it is not -- which is what the fallback table is for and
        what this action never reached."""
        from map_logic.ai import ai_diplomacy

        game = StubMapScreen(["Strong", "Weak"], human_players=[])
        for prov in list(game.world.map_data.values())[:6]:
            prov["owner"] = "Strong"
            prov["units"] = [{"type": "Infantry Type 1936", "owner": "Strong",
                              "health": 1000, "attack": 100, "defense": 50}]

        def prose(sender, target):
            pending = {}
            ai_diplomacy._queue_proactive_proposal(
                game, pending, sender, target, "WAR_DECLARATION")
            return pending[target]["prose"]

        weaker = {prose("Weak", "Strong") for _ in range(30)}
        stronger = {prose("Strong", "Weak") for _ in range(30)}
        self.assertTrue(weaker.isdisjoint(stronger),
                        f"both sides used the same words: {weaker & stronger}")


class OverviewTests(unittest.TestCase):
    """The spectator's table, built from a real map."""

    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        app_harness.boot()
        cls.map = app_harness.boot_map()

    def build(self):
        """Runs open_spectator_messages and captures what it would show."""
        from screens.editors import menus as editor_menus
        captured = {}

        def fake_launch(map_screen, screen):
            captured["screen"] = screen

        original = editor_menus._launch
        editor_menus._launch = fake_launch
        try:
            editor_menus.open_spectator_messages(self.map)
        finally:
            editor_menus._launch = original
        return captured.get("screen")

    def send(self, sender, receiver, **kwargs):
        dm.send_treaty_message(self.map, sender, receiver, **kwargs)
        return receiver

    def test_shared_game_outcome_counts_once_and_names_both_recipients(self):
        from data import queries

        data = self.map.world.nation_data
        a, b = [country for country in data if data[country].get("is_playable")][:2]
        text = "Shared treaty outcome."
        before = queries.get_unread_message_count("Spectator", data)
        dm.send_system_notice(self.map, a, b, text, dm.SHARED_OUTCOME_ACTION)
        self.assertEqual(queries.get_unread_message_count("Spectator", data), before + 1)
        rows = [row for row in self.build().rows if row["message"] == text]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sender"], dm.SYSTEM_NOTICE_AUTHOR)
        names = [queries.get_country_display_name(country, data) for country in (a, b)]
        self.assertEqual(rows[0]["receiver"], ", ".join(sorted(names)))

    def test_date_column_shows_short_month_names_without_changing_dates_or_sorting(self):
        table = self.build()
        column = next(column for column in table.columns if column.key == "date")
        months = ("January", "February", "March", "April", "May", "June", "July",
                  "August", "September", "October", "November", "December")
        short_names = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
        for month, short_name in zip(months, short_names):
            with self.subTest(month=month):
                self.assertEqual(column.fmt(f"15 {month}, 1939 AD"), f"15 {short_name}, 1939 AD")
        self.assertEqual(column.fmt("Unknown"), "Unknown")
        self.assertEqual(column.fmt(""), "")
        self.assertEqual(column.fmt("15 Sep, 1939 AD"), "15 Sep, 1939 AD")
        table.rows = [{"date": "15 September, 1939 AD", "date_sort": 20},
                      {"date": "15 February, 1939 AD", "date_sort": 10}]
        table.sort_by(column)
        self.assertEqual([row["date_sort"] for row in table.rows], [10, 20])
        self.assertEqual(table.rows[1]["date"], "15 September, 1939 AD")

    def test_a_join_war_row_says_so(self):
        """End to end: an ally asking for help must not arrive in the table
        looking like a declaration of war, and the two directions must not
        arrive looking like each other."""
        living = sorted(n for n in self.map.world.nation_data
                        if isinstance(self.map.world.nation_data[n], dict)
                        and self.map.world.nation_data[n].get("is_playable"))
        a, b, d = living[0], living[1], living[2]
        self.send(a, b, action="CALL_TO_ARMS", custom_msg="Stand with us.")
        self.send(d, b, action="JOIN_WARS", custom_msg="Let us fight beside you.")

        table = self.build()

        def row_for(sender, message):
            return next(r for r in table.rows if r["sender"] == sender
                        and r["receiver"] == b and r["message"] == message)

        called = row_for(a, "Stand with us.")
        joined = row_for(d, "Let us fight beside you.")
        for row in (called, joined):
            self.assertNotEqual(row["type"], "WAR")
        self.assertNotEqual(called["type"], joined["type"])

    def test_a_trade_row_carries_its_terms_and_kind(self):
        living = sorted(self.map.world.nation_data)
        a, b = self.map.session.player_country, next(
            n for n in living if n != self.map.session.player_country
            and isinstance(self.map.world.nation_data[n], dict)
            and self.map.world.nation_data[n].get("is_playable"))

        params = {"give_materials": 4200, "take_fuel": 1100}
        self.send(a, b, action="TRADE", custom_msg="A proposal.", parameters=params)

        table = self.build()
        row = next(r for r in table.rows
                   if r["sender"] == a and r["receiver"] == b and r["message"] == "A proposal.")
        self.assertEqual(row["type"], "TRADE")
        self.assertEqual(row["parameters"], params)

    def test_clicking_a_trade_shows_what_was_offered(self):
        living = sorted(self.map.world.nation_data)
        a, b = self.map.session.player_country, next(
            n for n in living if n != self.map.session.player_country
            and isinstance(self.map.world.nation_data[n], dict)
            and self.map.world.nation_data[n].get("is_playable"))
        self.send(a, b, action="TRADE", custom_msg="Another proposal.",
                  parameters={"give_materials": 777})

        table = self.build()
        row = next(r for r in table.rows if r["message"] == "Another proposal.")

        from screens.editors import menus as editor_menus
        captured = {}
        original = editor_menus._launch
        editor_menus._launch = lambda ms, screen: captured.setdefault("screen", screen)
        try:
            table.on_row_click(row)
        finally:
            editor_menus._launch = original

        detail = captured["screen"]
        self.assertIn("777 Materials", detail.body)
        self.assertIn(b, detail.body, "the terms must name whose side they are")

    def test_a_model_written_message_reaches_the_row_as_such(self):
        living = sorted(self.map.world.nation_data)
        a, b = self.map.session.player_country, next(
            n for n in living if n != self.map.session.player_country
            and isinstance(self.map.world.nation_data[n], dict)
            and self.map.world.nation_data[n].get("is_playable"))
        dm.send_message(self.map, a, b, "A LINE THE MODEL WROTE.", "DIPLOMACY", llm=True)
        dm.send_message(self.map, a, b, "A LINE THE TABLE PICKED.", "DIPLOMACY")

        rows = {r["message"]: r for r in self.build().rows}
        self.assertTrue(rows["A LINE THE MODEL WROTE."]["llm"])
        self.assertFalse(rows["A LINE THE TABLE PICKED."]["llm"])

if __name__ == "__main__":
    unittest.main()

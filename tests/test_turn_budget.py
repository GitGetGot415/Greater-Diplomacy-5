"""Tests for model batches, manual cancellation, and turn coordination."""

import asyncio
import time
import unittest
from unittest import mock


import data.constants as c
from map_logic.ai import ai_handler, ai_letters, ai_llm_runner, ai_settings
from tests.stub_map_screen import state_owner, StubMapScreen


class Patcher(unittest.TestCase):
    def patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(lambda: setattr(module, name, original))

class FakeClock:
    """A clock the test advances by hand.

    Sleeping for real would make these depend on how loaded the machine is, and
    what they are about -- where in a five-request meeting the budget runs out
    -- is exactly the thing a flaky timer would blur.
    """

    def __init__(self, now):
        self.now = now

    def monotonic(self):
        return self.now


class NoLimitTests(Patcher):
    """Game batches wait for answers and can be stopped by Force Skip."""

    def test_nothing_is_declined_as_unaffordable(self):
        """The guard that hands a too-small share to the next phase has no
        share to measure when there is no ceiling."""
        self.patch(ai_handler, "_CALL_SECONDS", [600.0])
        self.assertTrue(ai_llm_runner.affordable(None, 99))

    def test_a_batch_runs_every_job_however_long_it_takes(self):
        served = []
        outcome = asyncio.run(ai_llm_runner.run_llm_batch(
            list(range(5)), lambda job: time.sleep(0.02) or job,
            lambda job, res: served.append(job), lambda job: None,
            sequential=True, deadline=None))
        self.assertEqual(served, list(range(5)))
        self.assertEqual(outcome.abandoned, 0)

    def test_force_skip_still_ends_it(self):
        """The whole argument for removing the ceiling."""
        fell_back = []
        outcome = asyncio.run(ai_llm_runner.run_llm_batch(
            list(range(5)), lambda job: job, lambda job, res: None,
            fell_back.append, sequential=True, deadline=None,
            should_abort=lambda: True))
        self.assertEqual(outcome.reason, "skipped")
        self.assertEqual(len(fell_back), 5)

    def test_a_turn_that_reaches_everyone_says_nothing(self):
        screen = StubMapScreen(["A"])
        screen.notes = []
        screen.show_feedback = screen.notes.append
        ai_llm_runner.report_unserved(
            screen, ai_llm_runner.BatchOutcome(12, 12, 0, ""), "Directing AI countries")
        self.assertEqual(screen.notes, [])


class SkipButtonReachableTests(Patcher):
    """Removing the ceiling only works if the button is on screen.

    Drawn for real onto a surface rather than asserted against the condition in
    the source: the button only exists as a rect the event handler can hit, and
    a test that restated the visibility rule would agree with a broken one.
    """

    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        app_harness.boot()          # fonts and a display, which drawing needs

    def counters(self, **overrides):
        screen = StubMapScreen(["A"])
        counters = {"proactive_tasks_total": 1, "proactive_tasks_completed": 0,
                    "proactive_llm_tasks_total": 0, "proactive_llm_tasks_completed": 0,
                    "responsive_tasks_total": 0, "responsive_tasks_completed": 0,
                    "refresh_tasks_total": 7, "refresh_tasks_completed": 0,
                    "letters_total": 0, "letters_completed": 0,
                    "multi_turns_total": 0, "multi_turn_abort_requested": False}
        counters.update(overrides)
        for name, value in counters.items():
            phase, _, part = name.rpartition("_")
            if part in ("total", "completed") and phase in screen.session.progress:
                setattr(screen.session.progress[phase], part, value)
            else:
                setattr(state_owner(screen, name), name, value)
        return screen

    def drawn(self, screen):
        """Whether the loading screen offers a way out, this frame."""
        import pygame
        from ui.panels import turn_progress 
        screen.force_skip_btn_rect = None
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        turn_progress.draw_turn_loading_screen(screen, surface)
        return getattr(screen, "force_skip_btn_rect", None) is not None

    def test_letters_can_be_skipped(self):
        """Letters are the first model work of a turn, before any other model
        counter is set, so the button has to key off their counter too."""
        self.assertTrue(self.drawn(self.counters(letters_total=3)))

    def test_directing_can_be_skipped(self):
        self.assertTrue(self.drawn(self.counters(proactive_llm_tasks_total=10)))

    def test_answering_can_be_skipped(self):
        self.assertTrue(self.drawn(self.counters(responsive_tasks_total=15)))

    def test_a_turn_with_no_model_work_offers_no_button(self):
        self.assertFalse(self.drawn(self.counters()))


class ThreadsPanelTests(Patcher):
    """Show Threads opens the model threads panel; its rows select a thread."""

    setUpClass = SkipButtonReachableTests.setUpClass
    counters = SkipButtonReachableTests.counters
    drawn = SkipButtonReachableTests.drawn

    def setUp(self):
        from map_logic.ai import ai_activity
        ai_activity.clear()
        self.addCleanup(ai_activity.clear)

    def click(self, screen, pos):
        """A click through the map's own input path for the loading screen."""
        import pygame
        from screens.game import map_input
        screen.show_player_ready_screen = False
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos)
        return map_input._handle_blocking_state(screen, event, *pos)

    def test_the_toggle_opens_and_closes_the_panel(self):
        from ui.panels import llm_threads_panel
        screen = self.counters(letters_total=3)
        self.assertTrue(self.click(screen, llm_threads_panel.TOGGLE_RECT.center))
        self.assertTrue(screen.llm_threads_open)
        self.drawn(screen)    # an open panel with no batch yet still draws
        self.click(screen, llm_threads_panel.TOGGLE_RECT.center)
        self.assertFalse(screen.llm_threads_open)

    def test_a_row_click_selects_that_thread(self):
        from map_logic.ai import ai_activity
        from ui.panels import llm_threads_panel
        batch = ai_activity.start_batch("Testing", 2, 2)
        for request in [batch.begin(label) for label in ("A", "B")]:
            self.addCleanup(batch.end, request, ai_activity.DONE)
        screen = self.counters(letters_total=3)
        screen.llm_threads_open = True
        self.drawn(screen)
        self.click(screen, llm_threads_panel._row_rect(1).center)
        self.assertEqual(screen.llm_threads_selected, 2)

    def test_there_is_no_toggle_without_model_work(self):
        from ui.panels import llm_threads_panel
        screen = self.counters()
        self.click(screen, llm_threads_panel.TOGGLE_RECT.center)
        self.assertFalse(screen.llm_threads_open)


class LetterSchedulingTests(Patcher):
    """Writers sit once per turn."""

    def setUp(self):
        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda: "CLAUDE")
            self.patch(module, "get_ai_immersion_level", lambda: "ABSOLUTE")

        self.game = StubMapScreen(["A", "B", "C"], human_players=[])
        self.game.session.force_skip_llm = False
        self.calls = []

    def stub_provider(self):
        """A writes to B and everyone else writes to A."""
        async def fake(mode, system, user, turn_id, canned, accepted=None, raw=False, schema=None):
            self.calls.append(user)
            to = "B" if "You are the leader of A." in user else "A"
            return {"letters": [{"to": to, "text": f"letter {len(self.calls)}"}],
                    "opinions": {}, "notebook": "notes"}
        self.patch(ai_handler, "_run_provider", fake)

    def test_each_writer_sits_once_a_turn(self):
        """Letters written this turn are not read this turn, so nobody sits twice."""
        self.stub_provider()
        asyncio.run(ai_letters.process_letters(self.game))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual((self.game.session.progress["letters"].completed, self.game.session.progress["letters"].total), (3, 3))

class HangUpTests(Patcher):
    """Giving up has to end the request, not just stop waiting for it."""

    def batch(self, jobs, call=lambda job: job, **kw):
        return asyncio.run(ai_llm_runner.run_llm_batch(
            jobs, call, lambda job, res: None, lambda job: None,
            sequential=False, max_workers=2, **kw))

    def record_hangups(self):
        seen = []
        self.patch(ai_handler, "abort_active_requests", lambda: seen.append(1))
        return seen

    def test_a_batch_that_runs_out_of_time_ends_the_request_still_out(self):
        seen = self.record_hangups()

        def slow(job):
            time.sleep(0.2)
            return job

        self.batch(list(range(4)), call=slow,
                   deadline=time.monotonic() + 0.05, poll=0.01)
        self.assertTrue(seen, "the abandoned request was left streaming")

    def test_force_skip_partway_ends_it_too(self):
        """Pressed before anything goes out there is nothing to sever, and the
        batch returns without spawning a thread at all -- so the flag has to
        turn over after the requests are away for this to mean anything."""
        seen = self.record_hangups()
        pressed = {"yet": False}

        def slow(job):
            pressed["yet"] = True
            time.sleep(0.2)
            return job

        self.batch(list(range(4)), call=slow,
                   should_abort=lambda: pressed["yet"], poll=0.01)
        self.assertTrue(seen)

    def test_a_batch_that_finishes_hangs_up_on_nobody(self):
        seen = self.record_hangups()
        self.batch([1, 2, 3])
        self.assertEqual(seen, [], "severed sockets that were not in use")

    def test_a_hang_up_that_itself_fails_does_not_end_the_turn(self):
        def boom():
            raise OSError("socket already gone")
        self.patch(ai_handler, "abort_active_requests", boom)

        def slow(job):
            time.sleep(0.2)
            return job

        outcome = self.batch(list(range(4)), call=slow,
                             deadline=time.monotonic() + 0.05, poll=0.01)
        self.assertEqual(outcome.reason, "budget")

    def test_hanging_up_does_not_unload_the_model(self):
        """The prefix cache is the only thing making a local model affordable
        here (see tests/test_prompt_sharing.py). Flushing VRAM to save a few
        seconds would make every following call re-read the whole world."""
        posted = []
        self.patch(ai_handler, "requests",
                   type("R", (), {"post": staticmethod(lambda *a, **k: posted.append(a))})())
        self.patch(ai_handler, "ACTIVE_OLLAMA_CONNECTIONS", [])
        ai_handler.abort_active_requests()
        self.assertEqual(posted, [])

    def test_force_skip_still_unloads_it(self):
        """The player pressing Skip wants the GPU back; a deadline does not."""
        posted = []
        self.patch(ai_handler, "requests",
                   type("R", (), {"post": staticmethod(lambda *a, **k: posted.append(a))})())
        self.patch(ai_handler, "ACTIVE_OLLAMA_CONNECTIONS", [])
        self.patch(ai_handler, "get_ai_mode", lambda: "OLLAMA")
        ai_handler.abort_ai_generation()
        self.assertTrue(posted, "Force Skip no longer frees the GPU")

    def test_a_severed_connection_is_forgotten(self):
        closed = []

        class Conn:
            sock = type("S", (), {"shutdown": staticmethod(lambda how: closed.append(how))})()

            def close(self):
                closed.append("close")

        live = [Conn()]
        self.patch(ai_handler, "ACTIVE_OLLAMA_CONNECTIONS", live)
        ai_handler.abort_active_requests()
        self.assertTrue(closed)
        self.assertEqual(live, [], "a dead connection was left on the list")


class AffordabilityTests(Patcher):
    """A share too small to finish anything should go to somebody who can."""

    def setUp(self):
        self.patch(ai_handler, "_CALL_SECONDS", [5.0])

    def test_a_share_that_cannot_cover_one_call_is_declined(self):
        self.assertFalse(ai_llm_runner.affordable(time.monotonic() + 3, 1))

    def test_a_share_that_can_is_taken(self):
        self.assertTrue(ai_llm_runner.affordable(time.monotonic() + 8, 1))

    def test_a_job_of_several_calls_needs_room_for_all_of_them(self):
        """Nine seconds against a five-second call covers one call, not two."""
        deadline = time.monotonic() + 9
        self.assertTrue(ai_llm_runner.affordable(deadline, 1))
        self.assertFalse(ai_llm_runner.affordable(deadline, 2))

    def test_nothing_measured_yet_is_not_a_reason_to_refuse(self):
        """The first batch of a session finds out what a call costs by making
        one; refusing on no evidence would mean never making the first one.

        Asserted against a deadline that has already passed, because with any
        time left an unmeasured call and a free one give the same answer --
        `remaining >= 0 * calls` is true either way -- and the difference
        between "we have no estimate" and "the estimate is zero" would go
        untested. Running out of time is give_up's job, not this one's.
        """
        self.patch(ai_handler, "_CALL_SECONDS", [0.0])
        self.assertTrue(ai_llm_runner.affordable(time.monotonic() - 5, 5))

    def test_no_deadline_means_no_refusal(self):
        self.assertTrue(ai_llm_runner.affordable(None, 100))

    def test_a_declined_batch_takes_none_of_the_budget(self):
        called = []
        outcome = asyncio.run(ai_llm_runner.run_llm_batch(
            [1, 2], lambda job: called.append(job), lambda job, res: None,
            lambda job: None, sequential=True,
            deadline=time.monotonic() + 1, min_calls=2))
        self.assertEqual(called, [], "spent the share it had just declined")
        self.assertEqual(outcome.reason, "unaffordable")

    def test_having_no_time_at_all_is_still_reported_as_the_budget(self):
        """Declining and running out are different things, and only one of
        them is worth telling the player about."""
        outcome = asyncio.run(ai_llm_runner.run_llm_batch(
            [1, 2], lambda job: job, lambda job, res: None, lambda job: None,
            sequential=True, deadline=time.monotonic() - 1))
        self.assertEqual(outcome.reason, "budget")

    def test_declining_does_not_nag_the_player(self):
        screen = StubMapScreen(["A"])
        screen.notes = []
        screen.show_feedback = screen.notes.append
        ai_llm_runner.report_unserved(
            screen, ai_llm_runner.BatchOutcome(2, 0, 2, "unaffordable"), "Writing letters")
        self.assertEqual(screen.notes, [],
                         "nagged every turn about time that was never spent")


class CallMeterTests(Patcher):
    """The estimate has to come from somewhere real."""

    def setUp(self):
        self.patch(ai_handler, "_CALL_SECONDS", [0.0])

    def test_a_request_is_timed(self):
        clock = FakeClock(100)
        self.patch(ai_handler, "time", clock)
        async def reply(*args):
            clock.now += 2
            return {"message": "hi"}
        self.patch(ai_handler, "_dispatch", reply)
        asyncio.run(ai_handler._call_provider("CLAUDE", "s", "u", None))
        self.assertEqual(ai_handler.typical_call_seconds(), 2)

    def test_a_request_that_fails_is_still_timed(self):
        """A provider that has gone slow and then errors is exactly the case
        the estimate exists for."""
        clock = FakeClock(100)
        self.patch(ai_handler, "time", clock)
        async def boom(*a):
            clock.now += 3
            raise RuntimeError("provider died")
        self.patch(ai_handler, "_dispatch", boom)
        with self.assertRaises(RuntimeError):
            asyncio.run(ai_handler._call_provider("CLAUDE", "s", "u", None))
        self.assertEqual(ai_handler.typical_call_seconds(), 3)

    def test_an_abandoned_request_is_not_timed(self):
        """Force Skip or a finished turn returns None at once; that says
        nothing about what a request costs."""
        clock = FakeClock(100)
        self.patch(ai_handler, "time", clock)

        async def abandoned(*args):
            clock.now += 0.01
            return None

        self.patch(ai_handler, "_dispatch", abandoned)
        asyncio.run(ai_handler._call_provider("CLAUDE", "s", "u", None))
        self.assertEqual(ai_handler.typical_call_seconds(), 0)

    def test_a_request_cut_off_by_the_game_is_not_timed(self):
        """A deadline closes the socket mid-reply. The error that follows is
        the game's doing, and its time is only how long the share lasted."""
        clock = FakeClock(100)
        self.patch(ai_handler, "time", clock)
        self.patch(ai_handler, "ACTIVE_OLLAMA_CONNECTIONS", [])

        async def severed(*args):
            clock.now += 1
            ai_handler.abort_active_requests()
            return ai_handler._provider_error("OLLAMA ERROR: connection aborted")

        self.patch(ai_handler, "_dispatch", severed)
        asyncio.run(ai_handler._call_provider("OLLAMA", "s", "u", None))
        self.assertEqual(ai_handler.typical_call_seconds(), 0)

    def test_one_slow_call_does_not_rewrite_the_estimate(self):
        """A cold start costs three times a warm call on the same machine;
        letting it set the number would have the game refuse to start work it
        can comfortably afford."""
        ai_handler._time_call(5.0)
        ai_handler._time_call(18.0)
        self.assertLess(ai_handler.typical_call_seconds(), 12.0)

    def test_the_estimate_does_follow_a_real_change(self):
        ai_handler._time_call(5.0)
        for _ in range(10):
            ai_handler._time_call(18.0)
        self.assertGreater(ai_handler.typical_call_seconds(), 15.0)


class PlayerFirstTests(Patcher):
    """192 proposals, one budget, and an arbitrary order deciding who is heard."""

    TASKS = [
        {"sender": "B", "target": "C", "action": "TRADE", "content": ""},
        {"sender": "C", "target": "B", "action": "TRADE", "content": ""},
        {"sender": "B", "target": "A", "action": "TRADE", "content": ""},
        {"sender": "A", "target": "C", "action": "TRADE", "content": ""},
    ]

    def run_tasks(self, game, immersion="ABSOLUTE"):
        """(what went to the model, in order) for one response pass."""
        from map_logic.ai import ai_handler, ai_settings
        from map_logic.diplomacy import diplomacy_processor

        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda: "CLAUDE")
            self.patch(module, "get_ai_immersion_level", lambda i=immersion: i)

        captured = {"jobs": []}

        async def fake_batch(jobs, call, on_result, on_fallback, **kw):
            captured["jobs"] = list(jobs)
            for job in captured["jobs"]:
                on_fallback(job)
            return ai_llm_runner.BatchOutcome(len(jobs), 0, len(jobs), "budget")

        self.patch(ai_llm_runner, "run_llm_batch", fake_batch)
        results = asyncio.run(diplomacy_processor._execute_ai_tasks(
            game, [dict(t) for t in self.TASKS], ["A", "B", "C"]))
        return [(t["sender"], t["target"]) for t in captured["jobs"]], results

    def test_the_players_own_correspondence_is_answered_first(self):
        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        order, _ = self.run_tasks(game)
        self.assertEqual(sorted(order[:2]), [("A", "C"), ("B", "A")],
                         f"the human waited behind AI chatter: {order}")

    def test_everyone_else_keeps_the_order_they_arrived_in(self):
        """A stable sort, so this changes who is starved and nothing else."""
        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        order, _ = self.run_tasks(game)
        self.assertEqual(order[2:], [("B", "C"), ("C", "B")])

    def test_a_spectator_game_is_left_alone(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        order, _ = self.run_tasks(game)
        self.assertEqual(order, [("B", "C"), ("C", "B"), ("B", "A"), ("A", "C")])


class DiplomaticReplyRepairTests(Patcher):
    copied_text = "Our ministers expect your delegation to confirm the arrangements we discussed."

    def execute_reply(self, response, repair_response=None, missed_reason=""):
        from map_logic.diplomacy import diplomacy_processor

        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda: "OLLAMA")
            self.patch(module, "get_ai_immersion_level", lambda: "ABSOLUTE")
        self.patch(ai_handler, "_aborted", lambda _turn=None: False)
        calls = []
        deadlines = []
        responses = iter((response, repair_response))

        async def provider(_mode, system, user, *args, **kwargs):
            calls.append((system, kwargs["schema"]))
            return next(responses)

        async def batch(jobs, call, on_result, on_fallback, **kwargs):
            deadlines.append(kwargs.get("deadline"))
            if len(deadlines) == 2 and missed_reason:
                for job in jobs:
                    on_fallback(job)
                return ai_llm_runner.BatchOutcome(len(jobs), 0, len(jobs), missed_reason)
            for job in jobs:
                on_result(job, await call(job))
            return ai_llm_runner.BatchOutcome(len(jobs), len(jobs), 0, "")

        self.patch(ai_handler, "_run_provider", provider)
        self.patch(ai_llm_runner, "run_llm_batch", batch)
        self.patch(ai_llm_runner, "report_unserved", lambda *args: None)
        game = StubMapScreen(["A", "B"], human_players=["A"])
        game.session.force_skip_llm = False
        task = {"sender": "A", "target": "B", "action": "CUSTOM_MSG", "content": self.copied_text}
        replies = asyncio.run(diplomacy_processor._execute_ai_tasks(game, [task], ["A", "B"]))
        reply = replies["A", "B", "CUSTOM_MSG"]
        self.assertTrue(all(value is None for value in deadlines))
        return game, replies, reply, calls

    def test_repair_replaces_only_text(self):
        first = {"message": " ", "opinion_change": 1}
        _, _, reply, calls = self.execute_reply(first, {"message": "We shall send an envoy.", "opinion_change": -1})
        self.assertEqual(len(calls), 2)
        self.assertIn("no usable message text", calls[1][0])
        self.assertEqual(set(calls[1][1]["properties"]), {"message"})
        self.assertEqual(reply["message"], "We shall send an envoy.")
        self.assertEqual(reply["opinion_change"], 1)
        self.assertTrue(reply["llm"])
        self.assertNotIn("llm_diagnostic", reply)

    def test_skipped_repair_keeps_reason_on_the_saved_message(self):
        from data import queries
        from map_logic.diplomacy import diplomacy_messages, diplomacy_processor
        from map_logic.system32.time_handler import TimeHandler

        game, replies, reply, calls = self.execute_reply({"message": " "}, missed_reason="skipped")
        self.assertEqual(len(calls), 1)
        self.assertIn("no usable message text", reply["llm_diagnostic"])
        self.assertIn("skipped", reply["llm_diagnostic"])
        game.world.time_manager = TimeHandler()
        diplomacy_processor._resolve_ai_message_reply(game, replies, ["A", "B"], [], "A", "B")
        saved = queries.build_save_dict(game, include_provinces=False)["nation_data"]["A"]
        incoming = saved["inbox"][0]
        self.assertEqual(incoming["content"], reply["message"])
        self.assertEqual(diplomacy_messages.llm_reply_diagnostic(saved, incoming), reply["llm_diagnostic"])
        self.assertNotIn(self.copied_text, str(saved[diplomacy_messages.LLM_REPLY_DIAGNOSTICS_FIELD]))

    def test_provider_timeout_uses_diagnostic_without_sending_error_text(self):
        _, _, reply, calls = self.execute_reply({"error": True, "timed_out": True, "message": "Private provider output"})
        self.assertEqual(len(calls), 1)
        self.assertIn("timed out", reply["llm_diagnostic"])
        self.assertNotIn("Private provider output", str(reply))

    def test_ohio_style_quotation_is_delivered_verbatim_without_rewrite(self):
        text = 'Only in Ohio! "' + self.copied_text + '" Only in Ohio!'
        _, _, reply, calls = self.execute_reply({"message": text})
        self.assertEqual(len(calls), 1)
        self.assertEqual(reply["message"], text)
        self.assertTrue(reply["llm"])
        self.assertNotIn("llm_diagnostic", reply)

    def test_second_empty_reply_uses_fallback_without_another_call(self):
        first = {"message": " "}
        _, _, reply, calls = self.execute_reply(first, first)
        self.assertEqual(len(calls), 2)
        self.assertFalse(reply["llm"])
        self.assertIn("Rewrite failed", reply["llm_diagnostic"])


class ModelBudgetOnlyBoundsModelWorkTests(Patcher):
    """A deadline for the model must not starve work the model never sees."""

    TASKS = PlayerFirstTests.TASKS

    def run_tasks(self, game, immersion):
        return PlayerFirstTests.run_tasks(self, game, immersion)

    def test_proposals_answered_from_the_rules_never_join_the_queue(self):
        """At LITE, AI-to-AI proposals are decided locally in microseconds.
        Putting them behind a slow model meant a hundred and eighty of them
        took a fallback verdict because twelve nations were being written for.
        """
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        order, _ = self.run_tasks(game, "LITE")
        self.assertEqual(order, [], f"queued work the model was never asked for: {order}")

    def test_they_are_answered_all_the_same(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        _, results = self.run_tasks(game, "LITE")
        self.assertEqual(len(results), len(self.TASKS),
                         "proposals the budget could not reach went unanswered")

    def test_the_ones_that_do_need_the_model_still_go_through_the_budget(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        order, _ = self.run_tasks(game, "ABSOLUTE")
        self.assertEqual(len(order), len(self.TASKS))

    def test_the_bar_does_not_count_work_that_finishes_instantly(self):
        """Sizing it from every gathered proposal instead of the queue would
        put a bar on screen that jumps most of the way in the first frame and
        then crawls -- the 192-against-15 gap, drawn."""
        from map_logic.ai import ai_handler, ai_settings
        from map_logic.diplomacy import diplomacy_processor

        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda: "CLAUDE")
            self.patch(module, "get_ai_immersion_level", lambda: "LITE")

        async def no_answers(jobs, *args, **kwargs):
            return ai_llm_runner.BatchOutcome(len(jobs), 0, 0, "")
        self.patch(ai_llm_runner, "run_llm_batch", no_answers)

        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        tasks = [
            {"sender": "A", "target": "B", "action": "TRADE", "content": "Coal for oil."},
            {"sender": "B", "target": "C", "action": "TRADE", "content": "Coal for oil."},
            {"sender": "C", "target": "B", "action": "TRADE", "content": "Coal for oil."},
        ]
        asyncio.run(diplomacy_processor._execute_ai_tasks(game, tasks, ["A", "B", "C"]))
        self.assertEqual(game.session.progress["responsive_tasks"].total, 1,
                         "the bar is counting proposals the model never sees")

    def test_words_a_human_wrote_are_always_worth_the_model(self):
        """LITE's whole rule is that a person's own message gets a written
        reply and AI-to-AI traffic does not, so which side of that line a task
        falls on has to be read the right way round."""
        from map_logic.ai import ai_handler, ai_settings
        from map_logic.diplomacy import diplomacy_processor

        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda: "CLAUDE")
            self.patch(module, "get_ai_immersion_level", lambda: "LITE")

        captured = {"jobs": []}

        async def fake_batch(jobs, call, on_result, on_fallback, **kw):
            captured["jobs"] = list(jobs)
            for job in captured["jobs"]:
                on_fallback(job)
            return ai_llm_runner.BatchOutcome(len(jobs), 0, len(jobs), "budget")

        self.patch(ai_llm_runner, "run_llm_batch", fake_batch)
        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        asyncio.run(diplomacy_processor._execute_ai_tasks(game, [
            {"sender": "A", "target": "B", "action": "TRADE",
             "content": "Take the Rhineland, we want the coal."},
            {"sender": "B", "target": "C", "action": "TRADE",
             "content": "Take the Rhineland, we want the coal."},
        ], ["A", "B", "C"]))
        self.assertEqual([(t["sender"], t["target"]) for t in captured["jobs"]],
                         [("A", "B")])

    def test_the_loading_bar_is_sized_from_the_queue_it_is_watching(self):
        """It used to be sized by a fourth copy of the immersion rules, which
        had no MAJOR branch at all -- so the phase ran with the bar reading 0/0
        at the level the game recommends, and a player waiting on a turn with
        no ceiling had nothing telling them how much was left."""
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        order, _ = self.run_tasks(game, "ABSOLUTE")
        self.assertEqual(game.session.progress["responsive_tasks"].total, len(order))
        self.assertGreater(game.session.progress["responsive_tasks"].total, 0)

    def test_the_bar_counts_up_as_the_queue_drains(self):
        game = StubMapScreen(["A", "B", "C"], human_players=[])
        # A batch skipped before it starts deliberately ticks nothing along --
        # the player asked not to wait for it -- so the flag has to be down for
        # this to be about the bar rather than about Force Skip.
        game.session.force_skip_llm = False

        from map_logic.ai import ai_handler, ai_settings
        from map_logic.diplomacy import diplomacy_processor

        for module in (ai_settings, ai_handler):
            self.patch(module, "get_ai_mode", lambda: "CLAUDE")
            self.patch(module, "get_ai_immersion_level", lambda: "ABSOLUTE")
        self.patch(ai_handler, "_run_provider", mock.AsyncMock(return_value=None))

        asyncio.run(diplomacy_processor._execute_ai_tasks(
            game, [dict(t) for t in self.TASKS], ["A", "B", "C"]))
        self.assertEqual(game.session.progress["responsive_tasks"].completed, game.session.progress["responsive_tasks"].total)

    def test_the_report_counts_only_what_was_asked_of_the_model(self):
        """"10 of 192 answered" was measuring the wrong thing: 177 of those
        were never going to be asked."""
        game = StubMapScreen(["A", "B", "C"], human_players=["A"])
        order, _ = self.run_tasks(game, "LITE")
        self.assertLess(len(order), len(self.TASKS))


if __name__ == "__main__":
    unittest.main()

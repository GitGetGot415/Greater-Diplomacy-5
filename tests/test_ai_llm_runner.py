"""Covers the shared LLM batch driver.

The two turn phases that fan prompts out to the model are hard to exercise
end-to-end -- they need a provider -- so this drives the runner directly with
fake work. The cases here are the ones the two hand-written copies used to
disagree about: a worker that raises, Force Skip pressed mid-batch, and a
request that lands in the same instant the user gives up on it.
"""

import asyncio
import threading
import time
import unittest


from map_logic.ai import ai_llm_runner


class Recorder:
    """Collects what the runner reported, in order."""

    def __init__(self):
        self.results = {}
        self.fallbacks = []
        self.progress = []

    def on_result(self, job, result):
        self.results[job] = result

    def on_fallback(self, job):
        self.fallbacks.append(job)

    def on_progress(self, job):
        self.progress.append(job)


class BatchTests(unittest.TestCase):
    def run_batch(self, jobs, call, **kwargs):
        rec = Recorder()
        asyncio.run(ai_llm_runner.run_llm_batch(jobs, call, rec.on_result, rec.on_fallback,
                                    on_progress=rec.on_progress, **kwargs))
        return rec

    def test_every_job_gets_an_answer(self):
        rec = self.run_batch(["a", "b", "c"], lambda j: j.upper(), max_workers=3)
        self.assertEqual(rec.results, {"a": "A", "b": "B", "c": "C"})
        self.assertEqual(rec.fallbacks, [])
        self.assertCountEqual(rec.progress, ["a", "b", "c"])

    def test_an_empty_batch_does_nothing(self):
        rec = self.run_batch([], lambda j: j)
        self.assertEqual((rec.results, rec.fallbacks, rec.progress), ({}, [], []))

    def test_a_worker_that_raises_falls_back(self):
        """The threaded copy used to record the exception text as the AI's own
        reply, so "THREAD ERROR: ..." reached the player as a diplomatic
        message. Both paths use the canned answer now."""
        def boom(job):
            raise RuntimeError("provider exploded")

        for sequential in (False, True):
            with self.subTest(sequential=sequential):
                rec = self.run_batch(["a", "b"], boom, sequential=sequential)
                self.assertEqual(rec.results, {})
                self.assertCountEqual(rec.fallbacks, ["a", "b"])
                self.assertCountEqual(rec.progress, ["a", "b"])

    def test_the_sequential_path_still_answers_everything(self):
        rec = self.run_batch(["a", "b"], lambda j: j * 2, sequential=True)
        self.assertEqual(rec.results, {"a": "aa", "b": "bb"})

    def test_skipping_before_the_batch_starts_costs_nothing(self):
        """Force Skip pressed before any request goes out: everything falls
        back and the loading bar is not touched, because the player asked not
        to wait for this batch at all."""
        called = []
        rec = self.run_batch(["a", "b"], lambda j: called.append(j),
                             should_abort=lambda: True)
        self.assertEqual(called, [])
        self.assertCountEqual(rec.fallbacks, ["a", "b"])
        self.assertEqual(rec.progress, [])

    def test_skipping_mid_batch_abandons_the_rest(self):
        started = threading.Event()
        release = threading.Event()
        abort = {"now": False}

        def call(job):
            if job == "slow":
                started.set()
                release.wait(5)
                return "late"
            return "quick"

        def should_abort():
            # Give the fast job a chance to land, then pull the plug.
            if started.is_set() and "quick" in rec.results:
                abort["now"] = True
            return abort["now"]

        rec = Recorder()
        try:
            asyncio.run(ai_llm_runner.run_llm_batch(
                ["quick", "slow"], call, rec.on_result, rec.on_fallback,
                on_progress=rec.on_progress, should_abort=should_abort, max_workers=2))
        finally:
            release.set()

        self.assertEqual(rec.results.get("quick"), "quick")
        self.assertIn("slow", rec.fallbacks)
        self.assertCountEqual(rec.progress, ["quick", "slow"])

    def test_cancelling_the_turn_interrupts_a_wait_for_model_jobs(self):
        rec = Recorder()
        started, release = threading.Event(), threading.Event()

        def call(job):
            started.set()
            release.wait(2)
            return job

        async def run():
            task = asyncio.create_task(ai_llm_runner.run_llm_batch(["slow"], call, rec.on_result, rec.on_fallback, poll=0.01))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()

        asyncio.run(run())
        self.assertEqual(rec.results, {})
        self.assertEqual(rec.fallbacks, [])

    def test_a_job_answered_just_before_the_skip_keeps_its_answer(self):
        """The proposal-response copy dropped these on the floor entirely --
        no result and no fallback -- leaving the caller with no entry at all."""
        seen = {"drained": False}

        def call(job):
            return f"answer-{job}"

        def should_abort():
            # Abort only once every future has already completed.
            return seen["drained"]

        rec = Recorder()

        def on_result(job, result):
            rec.on_result(job, result)
            seen["drained"] = True

        asyncio.run(ai_llm_runner.run_llm_batch(["a", "b"], call, on_result, rec.on_fallback,
                                    on_progress=rec.on_progress, should_abort=should_abort,
                                    max_workers=2))

        # Whichever way the race falls, every job ends up accounted for exactly once.
        self.assertEqual(len(rec.results) + len(rec.fallbacks), 2)
        self.assertCountEqual(rec.progress, ["a", "b"])

    def test_progress_is_optional(self):
        asyncio.run(ai_llm_runner.run_llm_batch(["a"], lambda j: j, lambda j, r: None, lambda j: None))


class StartedBatchTests(unittest.TestCase):
    """A batch started early, with other turn work before it is collected."""

    def test_answers_are_recorded_only_by_collect(self):
        """The turn thread changes game state while the requests are out, so a
        worker must never be the one to record an answer."""
        release = threading.Event()
        recorded_on = []
        rec = Recorder()

        def on_result(job, result):
            recorded_on.append(threading.current_thread())
            rec.on_result(job, result)

        def call(job):
            release.wait(5)
            return job.upper()

        batch = ai_llm_runner.start_llm_batch(["a", "b"], call, on_result, rec.on_fallback,
                                              on_progress=rec.on_progress, max_workers=2)
        try:
            self.assertEqual((rec.results, rec.progress), ({}, []))
        finally:
            release.set()
        outcome = asyncio.run(batch.collect())

        self.assertEqual(rec.results, {"a": "A", "b": "B"})
        self.assertEqual(set(recorded_on), {threading.current_thread()})
        self.assertEqual(outcome, ai_llm_runner.BatchOutcome(2, 2, 0, ""))

    def test_close_abandons_the_batch_without_recording(self):
        release = threading.Event()
        rec = Recorder()

        def call(job):
            release.wait(5)
            return job

        batch = ai_llm_runner.start_llm_batch(["a"], call, rec.on_result, rec.on_fallback,
                                              on_progress=rec.on_progress)
        try:
            batch.close()
        finally:
            release.set()

        self.assertEqual((rec.results, rec.fallbacks, rec.progress), ({}, [], []))
        self.assertEqual(asyncio.run(batch.collect()).abandoned, 1)


class ActivityTests(unittest.TestCase):
    """What the turn loading screen's model threads panel reads."""

    def setUp(self):
        from map_logic.ai import ai_activity
        self.activity = ai_activity
        ai_activity.clear()
        self.addCleanup(ai_activity.clear)

    def requests(self):
        return {request.label: request
                for _slot, request in self.activity.current_batch().rows() if request}

    def test_each_job_gets_a_labelled_thread_row(self):
        # Both jobs must run at once, or one thread could take both and its
        # row would show only the second.
        together = threading.Barrier(2, timeout=5)

        def call(job):
            self.activity.record_output(f"streamed {job}")
            together.wait()
            return job

        asyncio.run(ai_llm_runner.run_llm_batch(["a", "b"], call, lambda j, r: None, lambda j: None,
                                    max_workers=2, phase="Testing", describe=str.upper))
        batch = self.activity.current_batch()
        self.assertEqual(batch.phase, "Testing")
        self.assertEqual(batch.counts(), (0, 0, 2, 0))
        finished = self.requests()
        self.assertEqual(set(finished), {"A", "B"})
        for job, request in (("a", finished["A"]), ("b", finished["B"])):
            self.assertEqual(request.state, self.activity.DONE)
            self.assertEqual(request.output(), f"streamed {job}")

    def test_provider_outcomes_set_the_state(self):
        jobs = ["ok", "error", "stopped", "boom"]
        together = threading.Barrier(len(jobs), timeout=5)

        def call(job):
            together.wait()
            if job == "boom":
                raise RuntimeError("provider exploded")
            self.activity.record_reply(
                {"message": "HTTP ERROR 500", "error": True} if job == "error"
                else None if job == "stopped" else {"message": "hello"}, str)
            return job

        asyncio.run(ai_llm_runner.run_llm_batch(jobs, call, lambda j, r: None, lambda j: None,
                                    max_workers=len(jobs), describe=lambda job: job))
        requests = self.requests()
        self.assertEqual(requests["ok"].state, self.activity.DONE)
        self.assertIn("hello", requests["ok"].output())
        self.assertEqual(requests["error"].state, self.activity.FAILED)
        self.assertIn("HTTP ERROR 500", requests["error"].output())
        self.assertEqual(requests["stopped"].state, self.activity.STOPPED)
        self.assertEqual(requests["boom"].state, self.activity.FAILED)

    def test_the_sequential_path_records_its_jobs_too(self):
        """Web runs every job inline on one thread, so one row holds the last job."""
        asyncio.run(ai_llm_runner.run_llm_batch(["a", "b"], lambda j: j, lambda j, r: None,
                                    lambda j: None, sequential=True, describe=lambda job: job))
        self.assertEqual(self.activity.current_batch().counts(), (0, 0, 2, 0))
        self.assertEqual(set(self.requests()), {"b"})

    def test_a_batch_that_gives_up_stops_its_running_requests(self):
        release = threading.Event()
        abort = {"now": False}

        def call(job):
            abort["now"] = True
            release.wait(5)
            return job

        try:
            asyncio.run(ai_llm_runner.run_llm_batch(["a", "b"], call, lambda j, r: None, lambda j: None,
                                        should_abort=lambda: abort["now"], max_workers=1,
                                        describe=lambda job: job))
        finally:
            release.set()
        running, waiting, finished, skipped = self.activity.current_batch().counts()
        self.assertEqual((running, waiting), (0, 0))
        self.assertEqual(finished + skipped, 2)
        for request in self.requests().values():
            self.assertEqual(request.state, self.activity.STOPPED)

    def test_labels_are_made_before_any_request_goes_out(self):
        """describe may read game state, which the turn thread changes while
        the requests are out, so it must not run on a worker."""
        threads = []

        def describe(job):
            threads.append(threading.current_thread())
            return job

        asyncio.run(ai_llm_runner.run_llm_batch(["a", "b"], lambda j: j, lambda j, r: None,
                                    lambda j: None, max_workers=2, describe=describe))
        self.assertEqual(set(threads), {threading.current_thread()})


class DeadlineTests(unittest.TestCase):
    """The wall-clock budget, which shares its give-up path with Force Skip.

    A provider that has gone slow or unreachable must cost the budget, not the
    turn: whatever hasn't landed by the deadline takes its fallback and the
    batch returns.
    """

    def run_batch(self, jobs, call, **kwargs):
        rec = Recorder()
        asyncio.run(ai_llm_runner.run_llm_batch(jobs, call, rec.on_result, rec.on_fallback,
                                    on_progress=rec.on_progress, **kwargs))
        return rec

    def test_a_deadline_already_past_falls_everything_back(self):
        called = []
        for sequential in (False, True):
            with self.subTest(sequential=sequential):
                rec = self.run_batch(["a", "b"], lambda j: called.append(j),
                                     deadline=time.monotonic() - 1, sequential=sequential)
                self.assertEqual(called, [])
                self.assertCountEqual(rec.fallbacks, ["a", "b"])

    def test_no_deadline_means_no_limit(self):
        rec = self.run_batch(["a"], lambda j: "answered", deadline=None)
        self.assertEqual(rec.results, {"a": "answered"})

    def test_a_deadline_far_ahead_does_not_interfere(self):
        rec = self.run_batch(["a", "b"], lambda j: j.upper(),
                             deadline=time.monotonic() + 30, max_workers=2)
        self.assertEqual(rec.results, {"a": "A", "b": "B"})
        self.assertEqual(rec.fallbacks, [])

    def test_a_batch_that_overruns_gives_up_on_what_is_still_out(self):
        release = threading.Event()

        def call(job):
            if job == "slow":
                release.wait(5)
            return f"answer-{job}"

        rec = Recorder()
        try:
            asyncio.run(ai_llm_runner.run_llm_batch(
                ["quick", "slow"], call, rec.on_result, rec.on_fallback,
                on_progress=rec.on_progress, max_workers=2,
                deadline=time.monotonic() + 0.3, poll=0.05))
        finally:
            release.set()

        self.assertIn("slow", rec.fallbacks)
        self.assertEqual(rec.results.get("quick"), "answer-quick")
        self.assertCountEqual(rec.progress, ["quick", "slow"])

    def test_the_sequential_path_stops_calling_once_the_deadline_passes(self):
        """This path runs each job inline, so the budget has to be checked per
        job there too -- otherwise a slow first call means every later one still runs."""
        called = []

        def call(job):
            called.append(job)
            return "ok"

        rec = self.run_batch(["a", "b", "c"], call, sequential=True,
                             deadline=time.monotonic() + 0.15)
        # "a" gets through; whatever the timing, nothing is left unaccounted for.
        self.assertIn("a", called)
        self.assertEqual(len(rec.results) + len(rec.fallbacks), 3)
        self.assertCountEqual(rec.progress, ["a", "b", "c"])

    def test_force_skip_still_wins_when_a_deadline_is_also_set(self):
        called = []
        rec = self.run_batch(["a"], lambda j: called.append(j),
                             should_abort=lambda: True,
                             deadline=time.monotonic() + 30)
        self.assertEqual(called, [])
        self.assertEqual(rec.fallbacks, ["a"])


class WebBatchTests(unittest.TestCase):
    """The browser has no threads, so each job is a task on the game's event loop."""

    def setUp(self):
        original = ai_llm_runner.IS_WEB
        ai_llm_runner.IS_WEB = True
        self.addCleanup(setattr, ai_llm_runner, "IS_WEB", original)

    def run_batch(self, jobs, call, **kwargs):
        rec = Recorder()

        async def run():
            return await ai_llm_runner.run_llm_batch(jobs, call, rec.on_result, rec.on_fallback,
                                                     on_progress=rec.on_progress, poll=0.01,
                                                     **kwargs)
        rec.outcome = asyncio.run(run())
        return rec

    def test_no_more_than_max_workers_requests_are_out_at_once(self):
        out, most = [0], [0]

        async def call(job):
            out[0] += 1
            most[0] = max(most[0], out[0])
            await asyncio.sleep(0.01)
            out[0] -= 1
            return job.upper()

        rec = self.run_batch(["a", "b", "c", "d", "e"], call, max_workers=2)
        self.assertEqual(rec.results, {job: job.upper() for job in "abcde"})
        self.assertEqual(most[0], 2)
        self.assertCountEqual(rec.progress, list("abcde"))

    def test_a_batch_that_overruns_cancels_what_is_still_out(self):
        stopped = []

        async def call(job):
            if job == "slow":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    stopped.append(job)
                    raise
            return f"answer-{job}"

        rec = self.run_batch(["quick", "slow"], call, max_workers=2,
                             deadline=time.monotonic() + 0.2)
        self.assertEqual(rec.results, {"quick": "answer-quick"})
        self.assertEqual(rec.fallbacks, ["slow"])
        self.assertEqual(stopped, ["slow"])
        self.assertEqual(rec.outcome.reason, "budget")

    def test_cancelling_the_turn_closes_the_pending_model_jobs(self):
        rec = Recorder()

        async def run():
            started, stopped = asyncio.Event(), asyncio.Event()

            async def call(job):
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    stopped.set()

            task = asyncio.create_task(ai_llm_runner.run_llm_batch(["slow"], call, rec.on_result, rec.on_fallback))
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(stopped.wait(), timeout=2)

        asyncio.run(run())
        self.assertEqual(rec.results, {})
        self.assertEqual(rec.fallbacks, [])

    def test_a_job_that_raises_falls_back(self):
        async def call(job):
            raise RuntimeError("provider exploded")

        rec = self.run_batch(["a"], call)
        self.assertEqual((rec.results, rec.fallbacks), ({}, ["a"]))


if __name__ == "__main__":
    unittest.main()

"""Long exports report their result only after the loading bar finishes."""

import os
import tempfile
import unittest
from unittest import mock

from data.platform import LoadingSteps
from tests import app_harness


class ExportProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def test_a_long_export_reports_success_only_after_its_last_stage(self):
        from ui.dialogs import file_exchange

        def steps(error):
            yield "Working..."
            if error:
                raise error

        for error, shown in ((None, "show_success"), (RuntimeError("Disk full"), "show_error")):
            with self.subTest(shown=shown), \
                    mock.patch.object(file_exchange, "choose_save_destination") as choose, \
                    mock.patch.object(file_exchange.screen_runner, "run_loading") as loading, \
                    mock.patch.object(file_exchange, "dialogs") as dialogs:
                file_exchange.export_file("video.mp4", lambda _path: LoadingSteps(steps(error), 1))
                choose.call_args.args[1](os.path.join(tempfile.gettempdir(), "video.mp4"), False)
                dialogs.show_success.assert_not_called()
                callbacks = loading.call_args.kwargs
                callbacks["on_error"](error) if error else callbacks["on_done"](None)
                getattr(dialogs, shown).assert_called_once()

    def test_a_stage_can_wait_without_adding_progress(self):
        from ui.navigation import screen_runner

        def steps():
            yield "First"
            yield None
            yield None
            yield "Second"
            return "result"

        results = []
        modal = screen_runner._LoadingModal(LoadingSteps(steps(), 2), "Start", results.append, None)
        progress = []
        while not modal.finished.is_set():
            modal._advance()
            progress.append((modal.status, modal.completed))
        self.assertEqual(progress, [("First", 0), ("First", 0), ("First", 0), ("Second", 1), ("Second", 2)])
        self.assertEqual(modal.result, "result")


if __name__ == "__main__":
    unittest.main()

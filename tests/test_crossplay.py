"""Cross-play manager: the optional library, remembered choices, preparing and one session.

A stand-in for the mygrant binding is used, so no native library, network or display is needed.
"""

import os
import tempfile
import time
import unittest
from unittest import mock

from data.multiplayer.crossplay import manager


class FakeError(RuntimeError):
    pass


class FakeSession:
    def __init__(self, states):
        self.states = list(states)
        self.stopped = self.closed = False

    def status(self):
        return self.states[0] if len(self.states) == 1 else self.states.pop(0)

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeBinding:
    MygrantError = FakeError

    def __init__(self, states=(), prepare_error=""):
        self.states, self.prepare_error = states, prepare_error
        self.prepared, self.started = [], []

    def version(self):
        return "9.9.9"

    def prepare(self, od_dir, gd5_dir, data_dir, **kwargs):
        if self.prepare_error:
            raise FakeError(self.prepare_error)
        self.prepared.append((od_dir, data_dir))

    def start(self, **config):
        self.started.append(config)
        self.session = FakeSession(self.states)
        return self.session


def make_install(root):
    maps = os.path.join(root, "od", "data", "STDmaps")
    os.makedirs(maps)
    with open(os.path.join(maps, "map.odmap"), "wb") as stream:
        stream.write(b"x")
    return os.path.join(root, "od")


def wait_for(crossplay, phase):
    for _ in range(200):
        crossplay.update()
        if crossplay.phase == phase:
            return True
        time.sleep(0.01)
    return False


class CrossplayManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.od = make_install(self.tmp.name)
        self.saves = os.path.join(self.tmp.name, "saves")

    def make(self, binding):
        patcher = mock.patch.object(manager, "binding", return_value=binding)
        patcher.start()
        self.addCleanup(patcher.stop)
        return manager.Crossplay(saves_dir=self.saves)

    def test_without_the_library_nothing_is_offered(self):
        with mock.patch.object(manager, "_binding", None), mock.patch.object(manager, "_binding_error", "missing"):
            self.assertFalse(manager.available())
            crossplay = manager.Crossplay(saves_dir=self.saves)
            self.assertFalse(crossplay.is_prepared())
            self.assertIn("not installed", crossplay.start_session())

    def test_address_becomes_a_websocket_url(self):
        self.assertEqual(manager.websocket_url("host:27015"), "ws://host:27015")
        self.assertEqual(manager.websocket_url(" wss://host:1/ "), "wss://host:1/")
        self.assertEqual(manager.websocket_url("http://host:1/"), "ws://host:1")
        self.assertEqual(manager.websocket_url(""), "")
        self.assertEqual(manager.websocket_url("two words"), "")

    def test_folder_and_host_are_remembered_but_the_token_is_not(self):
        crossplay = self.make(FakeBinding())
        crossplay.od_dir, crossplay.host, crossplay.token = self.od, "h:1", "secret"
        crossplay.save_settings()
        again = manager.Crossplay(saves_dir=self.saves)
        self.assertEqual((again.od_dir, again.host, again.token), (self.od, "h:1", ""))
        with open(crossplay.settings_path(), encoding="utf-8") as stream:
            self.assertNotIn("secret", stream.read())

    def test_prepare_runs_once_and_is_remembered_by_a_marker(self):
        binding = FakeBinding()
        crossplay = self.make(binding)
        crossplay.od_dir = self.od
        self.assertFalse(crossplay.is_prepared())
        self.assertEqual(crossplay.start_prepare(), "")
        self.assertTrue(wait_for(crossplay, manager.IDLE))
        self.assertTrue(crossplay.is_prepared())
        self.assertEqual(len(binding.prepared), 1)
        crossplay.od_dir = os.path.join(self.tmp.name, "elsewhere")
        self.assertFalse(crossplay.is_prepared())

    def test_prepare_failure_is_reported_in_the_status(self):
        crossplay = self.make(FakeBinding(prepare_error="no map"))
        crossplay.od_dir = self.od
        crossplay.start_prepare()
        self.assertTrue(wait_for(crossplay, manager.FAILED))
        self.assertEqual(crossplay.message, "no map")
        self.assertFalse(crossplay.is_prepared())

    def test_prepare_needs_an_open_doctrines_folder(self):
        crossplay = self.make(FakeBinding())
        crossplay.od_dir = self.tmp.name
        self.assertIn("Open Doctrines folder", crossplay.start_prepare())

    def prepared(self, binding):
        crossplay = self.make(binding)
        crossplay.od_dir, crossplay.host = self.od, "host:27015"
        crossplay.start_prepare()
        self.assertTrue(wait_for(crossplay, manager.IDLE))
        return crossplay

    def test_session_hands_over_the_invite_once_and_stops(self):
        binding = FakeBinding([{"state": "connecting", "message": "Connecting"},
                               {"state": "waiting_for_game", "message": "Ready", "gd5_invite": "gd5rt:abc"}])
        crossplay = self.prepared(binding)
        crossplay.token = "tok"
        self.assertEqual(crossplay.start_session(), "")
        self.assertEqual(binding.started[0]["od_server"], "ws://host:27015")
        self.assertEqual(binding.started[0]["od_token"], "tok")
        self.assertEqual(crossplay.take_invite(), "")      # first poll: still connecting
        self.assertEqual(crossplay.take_invite(), "gd5rt:abc")
        self.assertEqual(crossplay.take_invite(), "")
        session = binding.session
        crossplay.stop()
        self.assertTrue(session.stopped and session.closed)
        self.assertFalse(crossplay.running())
        crossplay.stop()                                    # twice is safe

    def test_a_failed_bridge_shows_its_sentence(self):
        binding = FakeBinding([{"state": "failed", "message": "The host refused the connection."}])
        crossplay = self.prepared(binding)
        crossplay.start_session()
        crossplay.update()
        self.assertEqual((crossplay.phase, crossplay.message), (manager.FAILED, "The host refused the connection."))
        self.assertFalse(crossplay.running())

    def test_start_is_refused_without_data_or_host(self):
        crossplay = self.make(FakeBinding())
        crossplay.od_dir, crossplay.host = self.od, "h:1"
        self.assertIn("Prepare", crossplay.start_session())
        crossplay.host = ""
        self.assertIn("host", crossplay.start_session())


if __name__ == "__main__":
    unittest.main()

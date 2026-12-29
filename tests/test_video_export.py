"""Timelapse videos: the desktop encoder program, the browser encoder, and the MP4 file."""

import json
import os
import shutil
import struct
import tempfile
import unittest
from unittest import mock

import pygame

from data.io import browser_video, mp4_file, video_export

SIZE = (64, 32)


def draw(index):
    surface = pygame.Surface(SIZE)
    surface.fill((index * 40, 80, 120))
    return surface


def boxes(data):
    """Read one level of MP4 boxes as {kind: body}."""
    found, position = {}, 0
    while position < len(data):
        length, kind = struct.unpack_from(">I4s", data, position)
        assert length >= 8 and position + length <= len(data), kind
        found[kind.decode()] = data[position + 8:position + length]
        position += length
    return found


def sample_table(data):
    level = boxes(data)["moov"]
    for kind in ("trak", "mdia", "minf", "stbl"):
        level = boxes(level)[kind]
    return boxes(level)


class ExportTestCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.path = os.path.join(self.directory, "timelapse.mp4")


@unittest.skipUnless(video_export._encoder_path(), "No video encoder for this system")
class DesktopExportTests(ExportTestCase):
    def test_every_picture_reaches_the_finished_video(self):
        steps = video_export.export_steps(self.path, 3, SIZE, 10, draw)
        self.assertEqual(len(list(steps)), steps.total)
        with open(self.path, "rb") as file:
            table = sample_table(file.read())
        frames = struct.unpack(">I", table["stsz"][8:12])[0]
        self.assertEqual(frames, 3 * video_export.VIDEO_FPS // 10)
        self.assertEqual(os.listdir(self.directory), ["timelapse.mp4"])

    def test_a_failed_export_keeps_the_existing_video_and_no_partial_file(self):
        def broken_draw(index):
            raise OSError("Cannot draw")

        cases = (
            (broken_draw, SIZE, OSError),
            # H.264 cannot store an odd width, so the program itself stops.
            (lambda _index: pygame.Surface((63, 32)), (63, 32), RuntimeError),
        )
        for draw_picture, size, error in cases:
            with self.subTest(error=error.__name__):
                with open(self.path, "wb") as file:
                    file.write(b"earlier video")
                with self.assertRaises(error):
                    list(video_export.export_steps(self.path, 3, size, 10, draw_picture))
                with open(self.path, "rb") as file:
                    self.assertEqual(file.read(), b"earlier video")
                self.assertEqual(os.listdir(self.directory), ["timelapse.mp4"])


class UnsupportedSystemTests(unittest.TestCase):
    def test_a_missing_encoder_gives_a_reason(self):
        with mock.patch.object(video_export, "VIDEO_ENCODERS", {}), self.assertRaises(StopIteration) as answer:
            next(video_export.problem_steps(SIZE, 5))
        self.assertTrue(answer.exception.value)


class Mp4FileTests(ExportTestCase):
    def write(self, order):
        samples = [{"size": 10 + index, "key": number == 0, "index": index} for number, index in enumerate(order)]
        data = b"".join(bytes([index]) * (10 + index) for index in order)
        mp4_file.write_mp4(self.path, SIZE, 5, samples, b"decoder settings", data)
        with open(self.path, "rb") as file:
            return file.read(), data

    def test_the_file_points_at_its_pictures(self):
        file_bytes, data = self.write([0, 1, 2])
        table = sample_table(file_bytes)
        offset = struct.unpack(">I", table["stco"][8:12])[0]
        self.assertEqual(file_bytes[offset:], data)
        self.assertEqual(struct.unpack(">3I", table["stsz"][12:]), (10, 11, 12))
        self.assertIn(b"decoder settings", table["stsd"])
        count, sample_time = struct.unpack(">II", table["stts"][8:])
        self.assertEqual((count, sample_time * 5), (3, mp4_file.TIMESCALE))
        self.assertNotIn("ctts", table)

    def test_pictures_stored_out_of_order_keep_their_shown_order(self):
        table = sample_table(self.write([0, 2, 1])[0])
        sample_time = struct.unpack(">I", table["stts"][12:])[0]
        shifts = [row[1] // sample_time for row in struct.iter_unpack(">Ii", table["ctts"][8:])]
        self.assertEqual([number + shift for number, shift in enumerate(shifts)], [0, 2, 1])


class FakeBrowser:
    """Answer the calls that browser_video sends to its JavaScript bridge."""

    def __init__(self, folder, reports):
        self.folder = folder
        self.reports = iter(reports)
        self.calls = []

    def eval(self, source):
        name = source.removeprefix("void ").removeprefix("window.__gd5_video.").split("(")[0]
        if name == "report":
            return json.dumps(next(self.reports))
        self.calls.append(name)
        if name == "finish":
            with open(browser_video.DATA_FILE, "wb") as file:
                file.write(b"abc")


class BrowserExportTests(ExportTestCase):
    def run_export(self, reports):
        browser = FakeBrowser(self.directory, reports)
        with mock.patch.object(browser_video, "_browser", return_value=browser), \
                mock.patch.object(browser_video, "_codec", "avc1"), \
                mock.patch.object(browser_video, "DATA_FILE", os.path.join(self.directory, "data")), \
                mock.patch.object(browser_video, "PICTURE_FILE", os.path.join(self.directory, "picture")):
            try:
                return browser, list(browser_video.encode_steps(self.path, 2, SIZE, 5, draw, "Working"))
            finally:
                self.calls = browser.calls

    def test_the_export_waits_for_the_browser_without_adding_progress(self):
        ready, busy = {"waiting": 0}, {"waiting": browser_video.MAX_WAITING_PICTURES}
        done = {"finished": True, "config": [1, 2],
                "samples": [{"size": 2, "key": True, "index": 0}, {"size": 1, "key": False, "index": 1}]}
        browser, stages = self.run_export([ready, busy, ready, {"finished": False}, done])
        self.assertEqual(stages, ["Working", "Working", None, "Working", None])
        self.assertEqual(browser.calls, ["start", "add", "add", "finish", "stop"])
        self.assertEqual(os.listdir(self.directory), ["timelapse.mp4"])

    def test_a_browser_error_stops_the_export_and_removes_its_files(self):
        with self.assertRaisesRegex(RuntimeError, "Encoder lost"):
            self.run_export([{"waiting": 0}, {"error": "Encoder lost"}])
        self.assertEqual(self.calls, ["start", "add", "stop"])
        self.assertEqual(os.listdir(self.directory), [])


if __name__ == "__main__":
    unittest.main()

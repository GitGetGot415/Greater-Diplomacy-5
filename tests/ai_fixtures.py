"""A test case that replaces module functions, used by the tests of the language model features."""

import unittest
from unittest import mock

from map_logic.ai import ai_settings


class PatchTestCase(unittest.TestCase):
    def patch(self, module, name, value):
        self.enterContext(mock.patch.object(module, name, value))

    def set_mode(self, mode, immersion="LITE"):
        """Replace the saved settings, so the developer's own settings file does not affect the test."""
        self.patch(ai_settings, "get_ai_mode", lambda: mode)
        self.patch(ai_settings, "get_ai_immersion_level", lambda: immersion)

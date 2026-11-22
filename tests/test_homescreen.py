"""The homescreen's own decisions: the ones that are not GTK.

A phone that launches a terminal needs to know whether anyone can type into it, and
the notification centre's size depends on the display rather than on a constant, so
both are functions with no widget in them -- and therefore testable without a
display.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from dosh import homescreen, theme


class OskWithTerminalTests(unittest.TestCase):
    def test_it_is_off_unless_asked_for(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_OSK_WITH_TERMINAL": ""}):
            self.assertFalse(homescreen.osk_with_terminal())

    def test_the_phone_sets_it(self) -> None:
        for value in ("1", "true", "yes", "on"):
            with self.subTest(value=value):
                with mock.patch.dict(os.environ, {"DOSH_OSK_WITH_TERMINAL": value}):
                    self.assertTrue(homescreen.osk_with_terminal())

    def test_it_says_no_when_told_no(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_OSK_WITH_TERMINAL": "0"}):
            self.assertFalse(homescreen.osk_with_terminal())


class PhoneSizeTests(unittest.TestCase):
    def test_without_a_display_the_design_size_is_used(self) -> None:
        # A headless machine (no compositor) has no display to ask: the 412x800 the
        # design assumes is what every surface then gets.
        with mock.patch.object(theme.Gdk.Display, "get_default", return_value=None):
            self.assertEqual(theme.phone_size(), (theme.PHONE_WIDTH, theme.PHONE_HEIGHT))

    def test_a_real_display_wins(self) -> None:
        class Geometry:
            width, height = 540, 1200

        class Monitor:
            def get_geometry(self) -> Geometry:
                return Geometry()

        class Monitors:
            def get_n_items(self) -> int:
                return 1

            def get_item(self, _index: int) -> Monitor:
                return Monitor()

        class Display:
            def get_monitors(self) -> Monitors:
                return Monitors()

        with mock.patch.object(theme.Gdk.Display, "get_default", return_value=Display()):
            self.assertEqual(theme.phone_size(), (540, 1200))

    def test_the_centre_grows_with_the_phone(self) -> None:
        from dosh import panel

        self.assertGreater(panel.MAX_SHEET_FRACTION, 0.5)
        self.assertLessEqual(panel.MAX_SHEET_FRACTION, 1.0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

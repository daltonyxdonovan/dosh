"""The homescreen's own decisions: the ones that are not GTK.

A phone that launches a terminal needs to know whether anyone can type into it, a
tile's icon has to change with the state it is showing, and the Wi-Fi tile's name
comes from a backend the main loop must not wait on -- so all of them are
functions or methods with no widget in them, and testable without a display.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from dosh import backends, homescreen, theme


class TileIconTests(unittest.TestCase):
    """Which icon spelling a tile shows: the state-aware half of a tile's look."""

    def test_a_two_icon_tile_swaps_at_the_off_state(self) -> None:
        # ICONS resolves the names; with no display theme.icon_name returns the
        # first candidate of the list it was handed, so this pins the order.
        self.assertIn("wireless", homescreen.tile_icon(("wifi", "wifi_off"), False))
        self.assertIn("offline", homescreen.tile_icon(("wifi", "wifi_off"), True))

    def test_a_one_icon_tile_keeps_it(self) -> None:
        # "" is the answer for "leave the icon alone": the terminal, the drawer
        # and the traffic readout have one icon and no off state to show.
        self.assertEqual(homescreen.tile_icon(("terminal",), True), "")
        self.assertEqual(homescreen.tile_icon((), True), "")

    def test_the_off_icon_falls_back_to_the_on_one(self) -> None:
        # A theme without the off spelling must still show something: the
        # candidate list is the off name first, then the on name.
        names: list = []

        def icon_name(*candidates: str) -> str:
            names.append(candidates)
            return candidates[-1]

        with mock.patch.object(homescreen.theme, "icon_name", icon_name):
            chosen = homescreen.tile_icon(("wifi", "wifi_off"), True)
        self.assertEqual(chosen, "wifi")
        self.assertEqual(names, [("wifi_off", "wifi")])

    def test_a_bell_tile_has_an_off_spelling_too(self) -> None:
        self.assertIn("notifications", homescreen.tile_icon(("bell", "bell_off"), False))
        self.assertIn("disabled", homescreen.tile_icon(("bell", "bell_off"), True))


class SsidRefreshTests(unittest.TestCase):
    """The Wi-Fi tile's name: read on the worker, cached, and never fatal."""

    def home(self) -> homescreen.Homescreen:
        # A Homescreen with no GApplication in it: _read_ssid touches two fields
        # and one backend, and building the real thing needs a display.
        return homescreen.Homescreen.__new__(homescreen.Homescreen)

    def test_the_ssid_is_only_read_while_the_radio_is_on(self) -> None:
        home = self.home()
        home._current_ssid = "old network"
        home._ssid_at = 12345.0
        with mock.patch.object(homescreen.network, "current") as current:
            self.assertEqual(home._read_ssid(backends.State("Wi-Fi", True, False)), "")
        current.assert_not_called()
        self.assertEqual(home._current_ssid, "")
        self.assertEqual(home._ssid_at, 0.0)

    def test_a_read_name_is_cached_and_shown(self) -> None:
        home = self.home()
        home._current_ssid = ""
        home._ssid_at = 0.0
        on = backends.State("Wi-Fi", True, True)
        with mock.patch.object(
            homescreen.network, "current", return_value="JohnsonHouse"
        ) as current:
            self.assertEqual(home._read_ssid(on), "JohnsonHouse")
            self.assertEqual(home._read_ssid(on), "JohnsonHouse")
        self.assertEqual(current.call_count, 1)

    def test_the_cache_expires(self) -> None:
        home = self.home()
        home._current_ssid = ""
        home._ssid_at = 0.0
        on = backends.State("Wi-Fi", True, True)
        with mock.patch.object(homescreen.network, "current", return_value="one"):
            home._read_ssid(on)
        home._ssid_at -= homescreen.SSID_SECONDS + 1
        with mock.patch.object(homescreen.network, "current", return_value="two") as current:
            self.assertEqual(home._read_ssid(on), "two")
        self.assertEqual(current.call_count, 1)

    def test_a_failure_names_nothing_and_never_raises(self) -> None:
        home = self.home()
        home._current_ssid = "stale"
        home._ssid_at = 0.0
        with mock.patch.object(homescreen.network, "current", side_effect=OSError("boom")):
            self.assertEqual(home._read_ssid(backends.State("Wi-Fi", True, True)), "")
        self.assertEqual(home._current_ssid, "")

    def test_a_radio_that_cannot_say_names_nothing(self) -> None:
        home = self.home()
        home._current_ssid = "stale"
        home._ssid_at = 5.0
        with mock.patch.object(homescreen.network, "current") as current:
            self.assertEqual(home._read_ssid(backends.State("Wi-Fi", True, None)), "")
        current.assert_not_called()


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

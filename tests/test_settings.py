"""The settings panel's own decisions, and the seam under them.

The panel is built against ``dosh.network``, ``dosh.bluetooth`` and ``dosh.device``,
which are written separately from it.  Everything here is either a pure function the
panel uses to say what a network *is* (or what the main page's entry should say at a
glance, which is the same kind of string), or a check that the two halves still agree
on the shape of the data passing between them -- the field names are the contract, and
a rename on one side is a panel that raises on a tap.
"""

from __future__ import annotations

import unittest

from dosh import bluetooth, device, network, settings, traffic


class AppearanceEntryTests(unittest.TestCase):
    def test_appearance_is_on_the_settings_main_page(self) -> None:
        self.assertIn(("appearance", "Appearance"), settings.ENTRIES)

    def test_the_page_has_a_title(self) -> None:
        self.assertEqual(settings.PAGE_TITLES["appearance"], "Appearance")


class AccessPoint:
    """A stand-in for dosh.network.AccessPoint, with the same field names."""

    def __init__(self, ssid="Home", *, signal=72, security="WPA2", in_use=False, saved=False):
        self.ssid = ssid
        self.signal = signal
        self.security = security
        self.in_use = in_use
        self.saved = saved


class OpenTests(unittest.TestCase):
    def test_an_empty_security_field_is_open(self) -> None:
        self.assertTrue(settings.is_open(AccessPoint(security="")))

    def test_a_dash_is_open_too(self) -> None:
        # nmcli prints `--` for an open network on some versions.  Reading that as
        # "secured" is a password box in front of a network that has none.
        self.assertTrue(settings.is_open(AccessPoint(security="--")))

    def test_wpa_is_not(self) -> None:
        self.assertFalse(settings.is_open(AccessPoint(security="WPA2")))


class StrengthTests(unittest.TestCase):
    def test_it_is_a_percentage(self) -> None:
        self.assertEqual(settings.strength_word(72), "72%")

    def test_it_clamps_and_survives_rubbish(self) -> None:
        self.assertEqual(settings.strength_word(-5), "0%")
        self.assertEqual(settings.strength_word(500), "100%")
        self.assertEqual(settings.strength_word("not a number"), "?")


class LabelTests(unittest.TestCase):
    def test_an_open_network_says_so_and_not_a_password(self) -> None:
        label = settings.network_label(AccessPoint(security=""))
        self.assertIn("72%", label)
        self.assertIn(settings.OPEN_NETWORK, label)

    def test_the_connected_one_says_connected(self) -> None:
        self.assertIn("connected", settings.network_label(AccessPoint(in_use=True)))

    def test_a_secured_one_names_its_security(self) -> None:
        self.assertIn("WPA2", settings.network_label(AccessPoint(security="WPA2")))

    def test_a_device_label_is_its_state(self) -> None:
        self.assertEqual(settings.device_label(bluetooth.Device("AA:BB", "Buds", True, True)), "connected")
        self.assertEqual(settings.device_label(bluetooth.Device("AA:BB", "Buds", True, False)), "paired")
        self.assertEqual(settings.device_label(bluetooth.Device("AA:BB", "Buds")), "known")


class SummaryTests(unittest.TestCase):
    """The main page's subtitles: strings, because a display is not a test.

    Each one is what an entry says at a glance, and the whole point of moving the
    lists behind the entries is that this line carries the state.
    """

    def test_a_radio_on_counts_what_is_in_range(self) -> None:
        self.assertEqual(
            settings.network_summary(True, [AccessPoint(), AccessPoint()]),
            "Wi-Fi on \u00b7 2 networks",
        )

    def test_one_network_is_not_networks(self) -> None:
        self.assertEqual(
            settings.network_summary(True, [AccessPoint()]), "Wi-Fi on \u00b7 1 network"
        )

    def test_an_off_radio_says_off_and_not_a_count(self) -> None:
        self.assertEqual(settings.network_summary(False, [AccessPoint()]), "Wi-Fi off")

    def test_a_radio_on_with_nothing_in_range_is_not_connected(self) -> None:
        # Not "Wi-Fi on, 0 networks": that reads like a bug in the summary rather
        # than a fact about the phone.
        self.assertEqual(settings.network_summary(True, []), "not connected")
        self.assertEqual(settings.network_summary(None, None), "not connected")

    def test_bluetooth_counts_devices(self) -> None:
        self.assertEqual(settings.bluetooth_summary(True, [1, 2]), "on \u00b7 2 devices")
        self.assertEqual(settings.bluetooth_summary(True, [1]), "on \u00b7 1 device")
        self.assertEqual(settings.bluetooth_summary(False, [1]), "off")

    def test_an_unreadable_bluetooth_radio_says_nothing_rather_than_off(self) -> None:
        self.assertEqual(settings.bluetooth_summary(None, []), "")

    def test_sound_is_the_number_or_the_word(self) -> None:
        self.assertEqual(settings.volume_summary(42, False), "42%")
        self.assertEqual(settings.volume_summary(42, True), "muted")
        self.assertEqual(settings.volume_summary(None, False), "")

    def test_a_mute_with_no_reading_still_says_muted(self) -> None:
        self.assertEqual(settings.volume_summary(None, True), "muted")

    def test_display_is_a_percentage(self) -> None:
        self.assertEqual(settings.brightness_summary(33), "33%")
        self.assertEqual(settings.brightness_summary(None), "")

    def test_about_reads_the_device_row_by_name(self) -> None:
        facts = [("System", "Ubuntu 24.04"), ("Device", "Pixel 8"), ("Kernel", "6.6")]
        self.assertEqual(settings.about_model(facts), "Pixel 8")

    def test_about_that_does_not_mention_the_device_is_empty(self) -> None:
        self.assertEqual(settings.about_model([("Kernel", "6.6")]), "")
        self.assertEqual(settings.about_model([]), "")

    def test_about_model_accepts_what_device_about_really_returns(self) -> None:
        self.assertIsInstance(settings.about_model(device.about()), str)

    def test_a_slider_settles_within_a_quarter_of_a_second(self) -> None:
        # The debounce is the difference between one backend call per drag and one
        # per pixel of it; this is the window in which a drag becomes two calls.
        self.assertTrue(100 <= settings.SLIDER_SETTLE_MS <= 250)


class SliderEchoTests(unittest.TestCase):
    """The rule that stops a refresher undoing a finger's choice.

    It is a class of its own, and it is tested without a display at all, because
    this is where the "the slider does not work" defect lives: a refresh reads the
    whole phone (an `nmcli` scan, then a `bluetoothctl` listing), so the brightness
    it carries is seconds old when it lands -- and if it lands over a finger that
    has chosen its own value since, the knob springs back and the panel is one
    value while the slider says another.
    """

    def test_an_idle_read_may_paint(self) -> None:
        echo = settings.SliderEcho()
        self.assertTrue(echo.may_paint(echo.reading()))

    def test_nothing_paints_while_the_finger_is_dragging(self) -> None:
        echo = settings.SliderEcho()
        echo.changed()
        self.assertFalse(echo.may_paint(echo.reading()))

    def test_a_read_from_before_the_finger_moved_is_refused(self) -> None:
        echo = settings.SliderEcho()
        stale = echo.reading()        # a refresh starts; the scan takes seconds
        echo.changed()                # the finger takes the slider somewhere
        echo.applied()                # the finger lets go; the backend is asked
        self.assertFalse(echo.may_paint(stale))
        self.assertFalse(echo.may_paint(stale), "a refused read must stay refused")

    def test_the_read_back_after_an_apply_may_paint(self) -> None:
        echo = settings.SliderEcho()
        echo.changed()
        echo.applied()
        # This is the slider's own confirmation of what it just wrote: it began
        # after the apply, so it is the one read allowed to move the knob.
        self.assertTrue(echo.may_paint(echo.reading()))

    def test_each_apply_moves_the_stamp_on(self) -> None:
        echo = settings.SliderEcho()
        first = echo.reading()
        echo.changed()
        echo.applied()
        self.assertNotEqual(first, echo.reading())

    def test_a_gesture_that_never_settles_still_stops_a_paint(self) -> None:
        # A finger held still is a drag with no value-changed for a while; without
        # the dragging flag a refresh landing in that pause would move the knob out
        # from under it and the next movement would jump.
        echo = settings.SliderEcho()
        echo.changed()
        self.assertFalse(echo.may_paint(echo.reading()))


class PageTests(unittest.TestCase):
    """The main page's table: five entries, in the order they are drawn."""

    def test_the_main_page_lists_the_six_things_in_order(self) -> None:
        self.assertEqual(
            [page for page, _title in settings.ENTRIES],
            ["network", "bluetooth", "sound", "display", "appearance", "about"],
        )

    def test_every_entry_has_a_heading_and_the_main_page_says_settings(self) -> None:
        for page, title in settings.ENTRIES:
            self.assertEqual(settings.PAGE_TITLES[page], title)
        self.assertEqual(settings.PAGE_TITLES[settings.PAGE_MAIN], "Settings")

    def test_no_entry_opens_the_page_you_are_already_on(self) -> None:
        for page, _title in settings.ENTRIES:
            self.assertNotEqual(page, settings.PAGE_MAIN)


class ContractTests(unittest.TestCase):
    """The panel's half of the deal with the two plumbing modules."""

    def test_access_point_has_the_fields_the_panel_reads(self) -> None:
        point = network.AccessPoint(ssid="Home", signal=50, security="WPA2", in_use=True)
        self.assertEqual(point.ssid, "Home")
        self.assertEqual(point.signal, 50)
        self.assertEqual(point.security, "WPA2")
        self.assertTrue(point.in_use)
        # The panel's label helper must accept the real thing, not only its stand-in.
        self.assertIn("50%", settings.network_label(point))

    def test_device_has_the_fields_the_panel_reads(self) -> None:
        device = bluetooth.Device(address="AA:BB", name="Buds", paired=True, connected=False)
        self.assertEqual(device.address, "AA:BB")
        self.assertEqual(device.name, "Buds")
        self.assertTrue(device.paired)
        self.assertFalse(device.connected)
        self.assertEqual(settings.device_label(device), "paired")

    def test_result_is_what_the_panel_reports(self) -> None:
        ok = network.Result(ok=True, detail="")
        bad = bluetooth.Result(ok=False, detail="no such device")
        self.assertTrue(ok.ok)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.detail, "no such device")

    def test_the_traffic_summary_is_one_ascii_line(self) -> None:
        # The tile shows this verbatim, and the phone's fonts have no glyphs beyond
        # ASCII, so a missing glyph would be a tofu box on the homescreen.
        line = traffic.summary()
        self.assertIsInstance(line, str)
        self.assertIn("TX", line)
        self.assertIn("RX", line)
        self.assertTrue(line.isascii(), "traffic.summary() must stay ASCII: {0!r}".format(line))

    def test_the_panel_is_a_real_subcommand(self) -> None:
        from dosh import cli

        args = cli.build_parser().parse_args(["settings", "open"])
        self.assertEqual(args.command, "settings")
        self.assertEqual(args.action, "open")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

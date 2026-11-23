"""The settings panel's own decisions, and the seam under them.

The panel is built against ``dosh.network`` and ``dosh.bluetooth``, which are written
separately from it.  Everything here is either a pure function the panel uses to say
what a network *is*, or a check that the two halves still agree on the shape of the
data passing between them -- the field names are the contract, and a rename on one
side is a panel that raises on a tap.
"""

from __future__ import annotations

import unittest

from dosh import bluetooth, network, settings, traffic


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

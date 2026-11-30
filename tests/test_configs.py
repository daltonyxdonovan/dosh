"""The shipped data: the bar's config, the units and the compositor snippets.

These are the parts a user is most likely to edit, so they get shape checks
rather than eyeballing: the tests fail if a unit loses its absolute command, if
the bar stops defining a module it lists, or if a compositor snippet forgets the
keybind for something dosh can do.
"""

from __future__ import annotations

import json
import re
import unittest

from dosh import bar, paths

UNITS = ("dosh-notifyd.service", "dosh-bar.service", "dosh-homescreen.service")


class WaybarConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = json.loads(bar.strip_jsonc(bar.config_text()))

    def test_bar_is_top_anchored_and_thumb_sized(self) -> None:
        self.assertEqual(self.document["layer"], "top")
        self.assertEqual(self.document["position"], "top")
        self.assertGreaterEqual(self.document["height"], 40)

    def test_the_pill_streams_and_is_clickable(self) -> None:
        module = self.document["custom/dosh-notify"]
        self.assertEqual(module["return-type"], "json")
        self.assertIn("notify watch", module["exec"])
        self.assertIn("notify toggle", module["on-click"])
        self.assertIn("notify clear", module["on-click-right"])
        # exec-on-event would spawn a second watcher on every tap.
        self.assertFalse(module["exec-on-event"])

    def test_the_battery_streams_and_opens_settings(self) -> None:
        module = self.document["custom/dosh-battery"]
        self.assertEqual(module["return-type"], "json")
        self.assertIn("battery watch", module["exec"])
        self.assertIn("settings", module["on-click"])
        # exec-on-event would spawn a second watcher on every tap.
        self.assertFalse(module["exec-on-event"])
        # A self-looping script streams line by line; an `interval` would make waybar
        # re-exec it instead, and the animation would restart every interval.
        self.assertNotIn("interval", module)

    def test_there_is_a_way_back_to_the_homescreen(self) -> None:
        self.assertIn("dosh home", self.document["custom/dosh-home"]["on-click"])

    def test_modules_are_declared_and_listed(self) -> None:
        listed = (
            self.document["modules-left"]
            + self.document["modules-center"]
            + self.document["modules-right"]
        )
        self.assertTrue(listed)
        for name in listed:
            with self.subTest(module=name):
                self.assertIn(name, self.document)

    def test_no_module_runs_a_bare_dosh_from_path(self) -> None:
        text = bar.config_text()
        for match in re.findall(r'"exec": "([^"]+)"', text):
            with self.subTest(exec=match):
                self.assertFalse(match.startswith("dosh "))


class UnitFileTests(unittest.TestCase):
    def read(self, name: str) -> str:
        return paths.data_file("systemd", name).read_text(encoding="utf-8")

    def test_all_units_exist(self) -> None:
        for unit in UNITS:
            with self.subTest(unit=unit):
                self.assertIn("ExecStart=@DOSH@", self.read(unit))

    def test_units_are_part_of_the_graphical_session(self) -> None:
        for unit in UNITS:
            text = self.read(unit)
            with self.subTest(unit=unit):
                self.assertIn("[Service]", text)
                self.assertIn("PartOf=graphical-session.target", text)
                self.assertIn("WantedBy=graphical-session.target", text)
                self.assertIn("Restart=", text)

    def test_units_run_the_expected_subcommands(self) -> None:
        self.assertIn("@DOSH@ notifyd", self.read("dosh-notifyd.service"))
        self.assertIn("@DOSH@ bar", self.read("dosh-bar.service"))
        self.assertIn("@DOSH@ home", self.read("dosh-homescreen.service"))

    def test_dbus_activation_file_names_the_service_and_the_command(self) -> None:
        text = paths.data_file("dbus", "org.freedesktop.Notifications.service").read_text()
        self.assertIn("Name=org.freedesktop.Notifications", text)
        self.assertIn("Exec=@DOSH@ notifyd", text)


class CompositorTests(unittest.TestCase):
    def read(self, name: str) -> str:
        return paths.data_file("compositor", name).read_text(encoding="utf-8")

    def test_both_compositors_are_covered(self) -> None:
        for name in ("hyprland.conf", "sway.conf"):
            with self.subTest(file=name):
                text = self.read(name)
                # Hyprland's class matchers escape the dots.
                normalised = text.replace("\\", "")
                self.assertIn("dosh session", text)
                self.assertIn("io.dosh.Homescreen", normalised)
                self.assertIn("io.dosh.Panel", normalised)

    def test_every_command_dosh_offers_has_a_keybind(self) -> None:
        for name in ("hyprland.conf", "sway.conf"):
            text = self.read(name)
            for command in (
                "dosh terminal",
                "dosh lock",
                "dosh osk toggle",
                "dosh notify toggle",
                "dosh home",
                "dosh switch",
                "dosh back",
            ):
                with self.subTest(file=name, command=command):
                    self.assertIn(command, text)

    def test_layer_shell_is_described_as_optional(self) -> None:
        for name in ("hyprland.conf", "sway.conf"):
            with self.subTest(file=name):
                self.assertIn("layer", self.read(name).lower())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

"""The waybar side: the pill's payload, and the config it runs from."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import bar, palette, util
from dosh.store import Note, Store


class PayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="dosh-bar-"))
        self.store = Store(self.directory / "notifications.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_empty_pill_is_quiet(self) -> None:
        payload = bar.payload(self.store)
        self.assertEqual(payload["class"], [bar.CLASS_EMPTY])
        self.assertEqual(payload["text"], bar.GLYPHS["bell"])
        self.assertEqual(payload["tooltip"], "No notifications")

    def test_full_pill_carries_the_count_in_orange(self) -> None:
        self.store.add(Note(summary="a"))
        self.store.add(Note(summary="b"))
        payload = bar.payload(self.store)
        self.assertIn(bar.CLASS_FULL, payload["class"])
        self.assertIn(">2<", payload["text"])
        self.assertIn(palette.color("orange"), payload["text"])
        self.assertIn(bar.GLYPHS["bell"], payload["text"])

    def test_urgent_notifications_are_flagged(self) -> None:
        self.store.add(Note(summary="a", urgency=2))
        self.assertIn(bar.CLASS_URGENT, bar.payload(self.store)["class"])

    def test_pinned_notifications_survive_clear_and_stay_in_the_tooltip(self) -> None:
        pinned = self.store.add(Note(summary="keep me", app="ptyxis"))
        self.store.set_pinned(pinned.id, True)
        self.store.add(Note(summary="transient"))
        self.store.clear()
        payload = bar.payload(self.store)
        self.assertIn(">1<", payload["text"])
        self.assertIn("ptyxis: keep me [pinned]", payload["tooltip"])

    def test_ascii_mode_avoids_nerd_font_glyphs(self) -> None:
        self.store.add(Note(summary="a"))
        with mock.patch.dict(os.environ, {"DOSH_BAR_ASCII": "1"}):
            self.assertTrue(bar.ascii_mode())
            text = bar.payload(self.store)["text"]
            self.assertIn(bar.ASCII_GLYPHS["bell"], text)
            self.assertNotIn(bar.GLYPHS["bell"], text)
        with mock.patch.dict(os.environ, {"DOSH_BAR_ASCII": "0"}):
            self.assertFalse(bar.ascii_mode())
            self.assertIn(bar.GLYPHS["bell"], bar.payload(self.store)["text"])

    def test_render_is_one_line_of_json(self) -> None:
        self.store.add(Note(summary="a"))
        line = bar.render(self.store)
        self.assertNotIn("\n", line)
        self.assertEqual(json.loads(line)["percentage"], 0)

    def test_tooltip_is_capped(self) -> None:
        for index in range(20):
            self.store.add(Note(summary="n{0}".format(index)))
        lines = bar.tooltip(self.store.all()).splitlines()
        self.assertEqual(len(lines), 13)
        self.assertIn("and 8 more", lines[-1])


class JsoncTests(unittest.TestCase):
    def test_the_home_glyph_follows_ascii_mode(self) -> None:
        """The home button's glyph lives in the config file, so it is swapped there.

        Without this, ASCII mode produced "notify" next to a tofu box on a machine
        with no Nerd Font: the pill was dosh's, the home button was the file's.
        """
        with mock.patch.dict(os.environ, {"DOSH_BAR_ASCII": "1"}):
            text = bar.config_text()
        for form in bar.HOME_GLYPH_FORMS:
            self.assertNotIn(form, text)
        self.assertIn('"format": "home"', text)
        self.assertIn('"format": "keyboard"', text)  # same two-spellings problem
        with mock.patch.dict(os.environ, {"DOSH_BAR_ASCII": "0"}):
            self.assertIn(bar.HOME_GLYPH_FORMS[1], bar.config_text())
            # The keyboard button keeps its glyph -- spelled as JSON does, i.e. as an
            # escape in the file text.
            self.assertIn(
                "\\u{0:04x}".format(ord(bar.GLYPHS["keyboard"])), bar.config_text()
            )

    def test_the_homescreen_reserves_exactly_the_bar_height(self) -> None:
        """The two files that have to agree about the top edge, made to agree.

        The homescreen is a TOP-layer surface anchored to the top edge, and Hyprland
        does not push it out of the bar's exclusive zone -- so it reserves the space
        itself, from a constant in dosh/homescreen.py.  If the bar grows, the
        homescreen has to grow its margin with it.
        """
        from dosh import homescreen

        config = json.loads(bar.strip_jsonc(bar.config_text()))
        self.assertEqual(homescreen.BAR_HEIGHT, config["height"])

    def test_the_waybar_style_follows_the_scheme(self) -> None:
        # waybar cannot use @define-color, so its stylesheet holds literals and dosh
        # rewrites them by key when it renders the config.
        dark = bar.style_text("dark")
        light = bar.style_text("light")
        self.assertNotEqual(dark, light)
        self.assertIn("#f6f1f4", light)  # the light ground
        self.assertNotIn("#f6eef3", light)  # the dark ink is gone
        self.assertIn("#e95420", light)  # the accent is the same in both

    def test_strip_jsonc_removes_comments_and_trailing_commas(self) -> None:
        source = """{
  // a comment
  "a": [1, 2, ], /* inline */
  "b": "text with // inside",
  "c": {"nested": true,},
}"""
        parsed = json.loads(bar.strip_jsonc(source))
        self.assertEqual(parsed["a"], [1, 2])
        self.assertEqual(parsed["b"], "text with // inside")
        self.assertTrue(parsed["c"]["nested"])

    def test_strip_jsonc_keeps_escaped_quotes(self) -> None:
        parsed = json.loads(bar.strip_jsonc('{"a": "he said \\"x//y\\""}'))
        self.assertEqual(parsed["a"], 'he said "x//y"')


class CommandTests(unittest.TestCase):
    def test_dosh_command_quotes_each_argument(self) -> None:
        # $DOSH_COMMAND is a command line, parsed like a shell word (the same
        # convention as $EDITOR), so a path with a space is quoted by the user.
        with mock.patch.dict(os.environ, {"DOSH_COMMAND": "/opt/dosh bin/dosh"}):
            self.assertEqual(bar.dosh_command(), "/opt/dosh bin/dosh")
        with mock.patch.dict(os.environ, {"DOSH_COMMAND": "/usr/bin/dosh --mobile"}):
            self.assertEqual(bar.dosh_command(), "/usr/bin/dosh --mobile")
        with mock.patch.dict(os.environ, {"DOSH_COMMAND": "'/opt/my dosh/dosh'"}):
            self.assertEqual(bar.dosh_command(), "'/opt/my dosh/dosh'")

    def test_dosh_command_survives_a_path_with_a_space(self) -> None:
        # The bug this guards: shlex.quote over the whole string produced
        # "'/usr/bin/python3 -m dosh' notify watch", and the shell then looked
        # for a program literally called "/usr/bin/python3 -m dosh".
        directory = Path(tempfile.mkdtemp(prefix="dosh space-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        script = directory / "dosh"
        script.write_text('#!/bin/sh\necho ran "$@"\n', encoding="utf-8")
        script.chmod(0o755)
        with mock.patch.dict(os.environ, {"DOSH_COMMAND": "'{0}'".format(script)}):
            self.assertEqual(bar.dosh_command(), "'{0}'".format(script))
            result = util.run(["sh", "-c", bar.dosh_command() + " notify count"])
        self.assertEqual(result.stdout.strip(), "ran notify count")

    def test_dosh_command_runs_through_a_shell(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_COMMAND": "/bin/echo"}):
            result = util.run(["sh", "-c", bar.dosh_command() + " ok"])
            self.assertEqual(result.stdout.strip(), "ok")

    def test_argv_prefix_falls_back_to_the_interpreter(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_COMMAND": ""}):
            with mock.patch.object(util.shutil, "which", return_value=None):
                prefix = util.dosh_argv_prefix()
        self.assertEqual(prefix[1:], ["-m", "dosh"])


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="dosh-config-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_shipped_config_has_no_placeholders_left(self) -> None:
        text = bar.config_text()
        self.assertNotIn(bar.PLACEHOLDER, text)
        self.assertIsNone(bar.validate_config(text))

    def test_shipped_config_really_parses(self) -> None:
        document = json.loads(bar.strip_jsonc(bar.config_text()))
        self.assertIn("custom/dosh-notify", document)
        self.assertIn("custom/dosh-home", document)
        self.assertTrue(document["custom/dosh-notify"]["exec"].endswith("notify watch"))
        self.assertFalse(document["custom/dosh-notify"]["exec-on-event"])

    def test_the_bar_can_raise_the_keyboard(self) -> None:
        """The bar is the only thing on this phone that can: there is no other tap.

        A wayland client cannot ask for a keyboard, Hyprland cannot bind a touch (its
        mouse binds never fire on one), and squeekboard only shows when told -- in
        Phosh that was phosh's job, so here it is a button one row above the terminal.
        """
        document = json.loads(bar.strip_jsonc(bar.config_text()))
        self.assertIn("custom/dosh-keyboard", document["modules-right"])
        self.assertTrue(
            document["custom/dosh-keyboard"]["on-click"].endswith("osk toggle")
        )

    def test_validate_config_reports_a_module_that_is_not_defined(self) -> None:
        broken = '{"modules-right": ["custom/nope"], "custom/other": {}}'
        self.assertIn("custom/nope", bar.validate_config(broken))

    def test_validate_config_reports_bad_json(self) -> None:
        self.assertIsNotNone(bar.validate_config("{ not json"))

    def test_validate_config_reports_an_unsubstituted_command(self) -> None:
        self.assertIsNotNone(bar.validate_config('{"modules-right": [], "x": "@DOSH@"}'))

    def test_render_config_writes_both_files(self) -> None:
        rendered = bar.render_config(self.directory)
        self.assertTrue(rendered["config"].is_file())
        self.assertTrue(rendered["style"].is_file())
        self.assertIsNone(bar.validate_config(rendered["config"].read_text()))

    def test_render_config_keeps_a_style_the_user_edited(self) -> None:
        style = self.directory / "style.css"
        style.write_text("/* mine */", encoding="utf-8")
        bar.render_config(self.directory)
        self.assertEqual(style.read_text(), "/* mine */")


class WatchProcessTests(unittest.TestCase):
    """`dosh notify watch` as waybar runs it: a subprocess whose pipe goes away."""

    def test_watch_exits_when_its_reader_goes_away(self) -> None:
        # The bug this guards: an orphaned watcher outlived a waybar restart,
        # because a closed pipe is only noticed on the next write.  The poll
        # heartbeat is what makes that next write happen.
        directory = Path(tempfile.mkdtemp(prefix="dosh-watch-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        environment = dict(os.environ)
        environment["DOSH_STATE_DIR"] = str(directory)
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        process = subprocess.Popen(
            [sys.executable, "-m", "dosh", "notify", "watch"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        first = process.stdout.readline()
        self.assertIn(b"text", first)
        # waybar went away: close the read end and wait for us to give up.
        process.stdout.close()
        self.assertEqual(process.wait(timeout=15), 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

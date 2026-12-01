"""The CLI, driven in-process with an isolated config and state directory.

Everything here goes through ``dosh.cli.main`` exactly as the ``dosh`` script
does, so argument wiring is covered too.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from dosh import cli, paths
from dosh.store import Store


class CliTestCase(unittest.TestCase):
    """Gives each test its own XDG-ish world."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dosh-cli-"))
        self.config = self.root / "config"
        self.state = self.root / "state"
        self.home = self.root / "home"
        self.home.mkdir()
        self.environment = {
            "DOSH_CONFIG_DIR": str(self.config),
            "DOSH_STATE_DIR": str(self.state),
            "DOSH_DATA_DIR": str(paths.source_data_dir()),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local" / "share"),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            # Make sure no test accidentally reaches a real notification server.
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent-bus",
        }
        self.patcher = mock.patch.dict(os.environ, self.environment)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def dosh(self, *arguments: str) -> int:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return cli.main(list(arguments))

    def dosh_output(self, *arguments: str):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def store(self) -> Store:
        return Store(paths.store_file())


class NotifyCommandTests(CliTestCase):
    def test_add_then_count(self) -> None:
        code, out, _err = self.dosh_output("notify", "add", "hello", "there", "--app", "ptyxis")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "1")
        self.assertEqual(self.store().badge(), 1)
        self.assertEqual(self.store().all()[0].app, "ptyxis")

    def test_list_shows_a_pinned_marker(self) -> None:
        self.dosh("notify", "add", "one")
        self.dosh("notify", "add", "two")
        self.dosh("notify", "pin", "2")
        _code, out, _err = self.dosh_output("notify", "list")
        self.assertIn("*", out)
        self.assertIn("two", out)

    def test_list_json_is_parseable_and_carries_an_age(self) -> None:
        self.dosh("notify", "add", "one")
        _code, out, _err = self.dosh_output("notify", "list", "--json")
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["age"], "now")

    def test_pin_unpin_dismiss_clear(self) -> None:
        self.dosh("notify", "add", "one")
        self.dosh("notify", "add", "two")
        self.assertEqual(self.dosh("notify", "pin", "1"), 0)
        self.assertEqual(self.dosh("notify", "unpin", "1"), 0)
        self.assertEqual(self.dosh("notify", "dismiss", "1"), 0)
        self.assertEqual(self.dosh("notify", "dismiss", "1"), 1)  # already gone
        self.assertEqual(self.dosh("notify", "clear"), 0)
        self.assertEqual(self.store().badge(), 0)

    def test_count_with_no_store_yet_is_zero(self) -> None:
        _code, out, _err = self.dosh_output("notify", "count")
        self.assertEqual(out.strip(), "0")

    def test_notify_with_no_action_lists(self) -> None:
        self.dosh("notify", "add", "one")
        _code, out, _err = self.dosh_output("notify")
        self.assertIn("one", out)

    def test_urgency_and_timeout_are_honoured(self) -> None:
        self.dosh("notify", "add", "loud", "--urgency", "2", "--timeout", "0")
        note = self.store().all()[0]
        self.assertEqual(note.urgency, 2)
        self.assertIsNone(note.expires_at)

    def test_the_state_flag_redirects_the_store(self) -> None:
        elsewhere = self.root / "elsewhere.json"
        self.dosh("notify", "add", "x", "--state", str(elsewhere))
        self.assertTrue(elsewhere.exists())
        self.assertEqual(self.store().badge(), 0)


class SwitchCommandTests(CliTestCase):
    def test_switches_report_a_state_without_crashing(self) -> None:
        for noun in ("wifi", "bluetooth", "osk"):
            with self.subTest(noun=noun):
                _code, out, _err = self.dosh_output(noun, "status")
                self.assertIn(":", out)

    def test_the_default_action_is_status(self) -> None:
        _code, out, _err = self.dosh_output("wifi")
        self.assertIn("wifi", out.lower())

    def test_a_bad_action_is_a_usage_error(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            with redirect_stderr(StringIO()):
                cli.main(["wifi", "sideways"])
        self.assertEqual(caught.exception.code, 2)


class StatusAndDoctorTests(CliTestCase):
    def test_status_json_has_the_expected_shape(self) -> None:
        self.dosh("notify", "add", "one")
        _code, out, _err = self.dosh_output("status", "--json")
        payload = json.loads(out)
        self.assertEqual(payload["notifications"]["count"], 1)
        self.assertEqual(
            set(payload["session"]), {"daemon", "notifications_owner", "layer_shell"}
        )
        self.assertEqual(payload["paths"]["config"], str(self.config))
        for key in ("wifi", "bluetooth", "keyboard"):
            self.assertIn("label", payload[key])

    def test_status_text_mentions_the_store(self) -> None:
        _code, out, _err = self.dosh_output("status")
        self.assertIn("store:", out)

    def test_doctor_json_lists_checks(self) -> None:
        _code, out, _err = self.dosh_output("doctor", "--json")
        checks = json.loads(out)["checks"]
        names = {check["name"] for check in checks}
        self.assertIn("waybar", names)
        self.assertIn("gtk4 + pygobject", names)
        self.assertIn("waybar config", names)
        for check in checks:
            self.assertIn(check["status"], {"ok", "warn", "fail"})

    def test_doctor_renders_the_waybar_config_cleanly(self) -> None:
        _code, out, _err = self.dosh_output("doctor")
        self.assertIn("waybar config", out)

    def test_doctor_says_which_battery_glyphs_this_machine_gets(self) -> None:
        # The tiers are probed, so "why is my battery plain?" should be answerable from
        # `dosh doctor` on the phone rather than by reading the source there.
        _code, out, _err = self.dosh_output("doctor")
        self.assertIn("battery glyphs", out)


class FontsCommandTests(CliTestCase):
    """`dosh fonts`: the status, and an install that is never reached over the wire here."""

    def test_it_reports_what_is_there(self) -> None:
        code, out, _err = self.dosh_output("fonts")
        self.assertEqual(code, 0)
        self.assertTrue(out.strip())

    def test_install_reports_a_refusal_rather_than_a_traceback(self) -> None:
        from dosh import fonts

        with mock.patch.object(fonts, "install", return_value=fonts.Result(False, "offline")):
            code, _out, err = self.dosh_output("fonts", "install")
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("offline", err)

    def test_install_says_what_it_did(self) -> None:
        from dosh import fonts

        with mock.patch.object(fonts, "install", return_value=fonts.Result(True, "installed")):
            code, out, _err = self.dosh_output("fonts", "install")
        self.assertEqual(code, 0)
        self.assertIn("installed", out)


class PathsAndVersionTests(CliTestCase):
    def test_paths_prints_the_overrides(self) -> None:
        _code, out, _err = self.dosh_output("paths")
        self.assertIn(str(self.config), out)
        self.assertIn(str(self.state), out)

    def test_version(self) -> None:
        _code, out, _err = self.dosh_output("version")
        self.assertTrue(out.startswith("dosh "))

    def test_no_command_prints_help(self) -> None:
        code, out, _err = self.dosh_output()
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("notify", out)


class InstallTests(CliTestCase):
    def test_install_copies_the_data_tree(self) -> None:
        code, _out, _err = self.dosh_output("install")
        self.assertEqual(code, 0)
        for relative in (
            "waybar/config.jsonc",
            "waybar/style.css",
            "gtk/dosh.css",
            "systemd/dosh-notifyd.service",
            "dbus/org.freedesktop.Notifications.service",
            "compositor/hyprland.conf",
        ):
            with self.subTest(file=relative):
                self.assertTrue((self.config / relative).is_file())

    def test_installed_units_have_an_absolute_command(self) -> None:
        self.dosh("install")
        unit = (self.config / "systemd" / "dosh-notifyd.service").read_text()
        self.assertNotIn("@DOSH@", unit)
        exec_line = [line for line in unit.splitlines() if line.startswith("ExecStart=")][0]
        command = exec_line.split("=", 1)[1].split()[0].strip('"')
        self.assertTrue(command.startswith("/"), command)

    def test_install_is_idempotent_and_respects_local_edits(self) -> None:
        self.dosh("install")
        style = self.config / "gtk" / "dosh.css"
        style.write_text("/* mine */")
        _code, out, _err = self.dosh_output("install")
        self.assertIn("kept yours", out)
        self.assertEqual(style.read_text(), "/* mine */")
        self.dosh("install", "--force")
        self.assertNotEqual(style.read_text(), "/* mine */")

    def test_an_installed_tree_is_enough_for_runtime(self) -> None:
        self.dosh("install")
        environment = dict(self.environment)
        # Empty means unset for dosh's path resolution, so runtime must fall back
        # to the installed tree rather than the checkout.
        environment["DOSH_DATA_DIR"] = ""
        with mock.patch.dict(os.environ, environment):
            from dosh import bar

            self.assertEqual(paths.data_dir(), self.config)
            self.assertIsNone(bar.validate_config(bar.config_text()))

    def test_install_from_the_installed_tree_is_refused(self) -> None:
        self.dosh("install")
        environment = {
            "DOSH_DATA_DIR": str(self.config),
            "DOSH_CONFIG_DIR": str(self.config),
        }
        with mock.patch.dict(os.environ, environment):
            code, _out, err = self.dosh_output("install")
        self.assertEqual(code, 1)
        self.assertIn("already the installed tree", err)


class SessionTests(CliTestCase):
    def test_session_with_nothing_to_run_is_an_error(self) -> None:
        code, _out, err = self.dosh_output(
            "session", "--no-bar", "--no-homescreen", "--no-handle", "--no-daemon"
        )
        self.assertEqual(code, 1)
        self.assertIn("nothing to run", err)

    def test_plan_covers_every_surface_by_default(self) -> None:
        plan = cli.session_children()
        self.assertEqual(
            [arguments[0] for arguments in plan], ["notifyd", "home", "bar", "handle"]
        )

    def test_the_bar_is_started_after_the_homescreen(self) -> None:
        """Within a layer the last surface mapped is on top, and both are TOP."""
        plan = [arguments[0] for arguments in cli.session_children(daemon=False)]
        self.assertLess(plan.index("home"), plan.index("bar"))

    def test_every_planned_command_is_a_real_subcommand(self) -> None:
        parser = cli.build_parser()
        choices = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001
        self.assertTrue(choices)
        for arguments in cli.session_children(replace=True):
            with self.subTest(command=arguments[0]):
                self.assertIn(arguments[0], choices)

    def test_replace_is_only_added_for_the_daemon(self) -> None:
        plan = cli.session_children(replace=True)
        self.assertEqual(plan[0], ["notifyd", "--replace"])
        self.assertEqual(plan[1:], [["home"], ["bar"], ["handle"]])

    def test_surfaces_can_be_left_out(self) -> None:
        self.assertEqual(
            cli.session_children(bar=False, homescreen=False), [["notifyd"], ["handle"]]
        )
        self.assertEqual(cli.session_children(daemon=False), [["home"], ["bar"], ["handle"]])
        self.assertEqual(
            cli.session_children(daemon=False, bar=False, homescreen=False),
            [["handle"]],
        )
        self.assertEqual(
            cli.session_children(daemon=False, bar=False, homescreen=False, handle=False),
            [],
        )


class CloseParsingTests(unittest.TestCase):
    """`dosh apps close` and `dosh settings close` reach the close handlers."""

    def test_apps_close_parses(self) -> None:
        from dosh import cli

        args = cli.build_parser().parse_args(["apps", "close"])
        self.assertIs(args.handler, cli._cmd_apps_close)

    def test_settings_close_parses(self) -> None:
        from dosh import cli

        args = cli.build_parser().parse_args(["settings", "close"])
        self.assertIs(args.handler, cli._cmd_settings_close)


class HomeClosesPanelsTests(unittest.TestCase):
    """`dosh home` gets the panels out of the way, without starting any of them."""

    def test_every_panel_is_asked_to_close(self) -> None:
        from dosh import cli, homescreen

        with mock.patch.object(cli, "_close_panel", return_value=True) as close:
            with mock.patch.object(homescreen, "main", return_value=0):
                self.assertEqual(cli._cmd_home(mock.Mock()), 0)
        self.assertEqual(
            [call.args for call in close.call_args_list],
            [
                ("io.dosh.Apps", "/io/dosh/Apps"),
                ("io.dosh.Settings", "/io/dosh/Settings"),
                ("io.dosh.Switch", "/io/dosh/Switch"),
            ],
        )

    def test_the_close_action_is_activated_on_the_panels_own_path(self) -> None:
        # The mechanism, pinned: an *action* on the primary instance.  A flag on
        # the panel class, or `dosh apps open` again, both toggled the panel open.
        from dosh import cli

        connection = object()
        with mock.patch.object(cli.backends, "bus", return_value=connection):
            with mock.patch.object(cli.backends, "call", return_value=(True, None)) as call:
                self.assertTrue(cli._close_panel("io.dosh.Apps", "/io/dosh/Apps"))
        args = call.call_args.args
        self.assertEqual(args[0], connection)
        self.assertEqual(args[1:5], ("io.dosh.Apps", "/io/dosh/Apps", "org.gtk.Actions", "Activate"))
        self.assertEqual(args[5].unpack(), ("close", [], {}))

    def test_no_session_bus_is_not_an_error(self) -> None:
        from dosh import cli

        with mock.patch.object(cli.backends, "bus", return_value=None):
            self.assertFalse(cli._close_panel("io.dosh.Apps", "/io/dosh/Apps"))

    def test_a_panel_that_is_not_running_is_not_an_error(self) -> None:
        from dosh import cli

        with mock.patch.object(cli.backends, "bus", return_value=object()):
            with mock.patch.object(cli.backends, "call", return_value=(False, "no owner")):
                self.assertFalse(cli._close_panel("io.dosh.Settings", "/io/dosh/Settings"))


class BackCommandTests(CliTestCase):
    """`dosh back`: leave the top surface, and only then tell the window."""

    def test_it_closes_a_surface_and_does_not_touch_the_window(self) -> None:
        from dosh import cli as module
        from dosh import focus

        with mock.patch.object(module, "_close_panel", return_value=True):
            with mock.patch.object(focus, "send_key") as key:
                code, _out, _err = self.dosh_output("back")
        self.assertEqual(code, 0)
        key.assert_not_called()

    def test_it_sends_escape_when_no_surface_is_open(self) -> None:
        from dosh import cli as module
        from dosh import focus

        with mock.patch.object(module, "_close_panel", return_value=False):
            with mock.patch.object(focus, "send_key", return_value=True) as key:
                code, _out, _err = self.dosh_output("back")
        self.assertEqual(code, 0)
        key.assert_called_once_with("Escape")

    def test_nothing_to_go_back_from_is_a_failure_not_a_traceback(self) -> None:
        from dosh import cli as module
        from dosh import focus

        with mock.patch.object(module, "_close_panel", return_value=False):
            with mock.patch.object(focus, "send_key", return_value=False):
                code, _out, err = self.dosh_output("back")
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("nothing to go back from", err)


class SwitchLastTests(CliTestCase):
    """`dosh switch last`: the quick-switch flick's verb."""

    def test_last_jumps_to_the_previous_window(self) -> None:
        from dosh import focus

        with mock.patch.object(focus, "previous", return_value=True) as previous:
            code, _out, _err = self.dosh_output("switch", "last")
        self.assertEqual(code, 0)
        previous.assert_called_once()

    def test_last_without_a_compositor_is_a_failure(self) -> None:
        from dosh import focus

        with mock.patch.object(focus, "previous", return_value=False):
            code, _out, err = self.dosh_output("switch", "last")
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("compositor", err)


class WindowsCommandTests(CliTestCase):
    """`dosh windows`: the switcher's data, readable from a terminal."""

    def window(self):
        from dosh import focus

        return focus.Window("0xaaaacc225a10", "org.gnome.Ptyxis", "daltonyx@shiba: ~", 1)

    def test_it_lists_the_open_windows(self) -> None:
        from dosh import focus

        with mock.patch.object(focus, "clients", return_value=[self.window()]):
            code, out, _err = self.dosh_output("windows")
        self.assertEqual(code, 0)
        self.assertIn("org.gnome.Ptyxis", out)
        self.assertIn("0xaaaacc225a10", out)

    def test_json_carries_the_address_a_switcher_needs(self) -> None:
        from dosh import focus

        with mock.patch.object(focus, "clients", return_value=[self.window()]):
            code, out, _err = self.dosh_output("windows", "--json")
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["address"], "0xaaaacc225a10")
        self.assertEqual(rows[0]["workspace"], 1)

    def test_no_windows_is_a_success_with_a_line(self) -> None:
        from dosh import focus

        with mock.patch.object(focus, "clients", return_value=[]):
            code, out, _err = self.dosh_output("windows")
        self.assertEqual(code, 0)
        self.assertIn("no windows", out)

    def test_no_compositor_is_a_failure_not_a_traceback(self) -> None:
        from dosh import focus

        with mock.patch.object(focus, "clients", return_value=None):
            code, _out, err = self.dosh_output("windows")
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("compositor", err)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
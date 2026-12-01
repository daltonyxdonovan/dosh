"""Focusing an open window: the pure parts, and the hyprctl calls behind them.

Everything here runs with no compositor and no display: ``hyprctl`` is replaced by
a fake runner, which is the seam :func:`dosh.focus.focus` takes for exactly this
reason.  The document the parsers are fed is a real ``hyprctl -j clients`` reply
from the phone, trimmed to the fields dosh reads.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import focus

PHONE_CLIENT = {
    "address": "0xaaaacc225a10",
    "mapped": True,
    "hidden": False,
    "at": [6, 6],
    "size": [528, 1188],
    "workspace": {"id": 1, "name": "1"},
    "floating": False,
    "monitor": 0,
    "class": "org.gnome.Ptyxis",
    "title": "daltonyx@shiba: ~",
    "pid": 10109,
    "xwayland": False,
}


def reply(payload) -> subprocess.CompletedProcess:
    """A ``hyprctl`` that answered with ``payload`` as JSON."""
    return subprocess.CompletedProcess(["hyprctl"], 0, json.dumps(payload), "")


class ClassForTests(unittest.TestCase):
    def test_the_terminal_is_matched_on_its_class_not_its_command(self) -> None:
        # Measured on the phone: `ptyxis` sets class org.gnome.Ptyxis. A tile that
        # looked for a window called "ptyxis" would never find the one it launched.
        self.assertEqual(focus.class_for("ptyxis"), "org.gnome.Ptyxis")

    def test_a_path_is_reduced_to_the_command(self) -> None:
        self.assertEqual(focus.class_for("/usr/bin/ptyxis"), "org.gnome.Ptyxis")
        self.assertEqual(focus.class_for("  foot  "), "foot")

    def test_an_unknown_program_is_its_own_class(self) -> None:
        self.assertEqual(focus.class_for("firefox"), "firefox")
        self.assertEqual(focus.class_for(""), "")


class ParseClientsTests(unittest.TestCase):
    def test_the_phone_document_is_read(self) -> None:
        found = focus.parse_clients(json.dumps([PHONE_CLIENT]))
        self.assertEqual(len(found), 1)
        window = found[0]
        self.assertEqual(window.address, "0xaaaacc225a10")
        self.assertEqual(window.cls, "org.gnome.Ptyxis")
        self.assertEqual(window.title, "daltonyx@shiba: ~")
        self.assertEqual(window.workspace, 1)
        self.assertFalse(window.hidden)
        self.assertTrue(window.mapped)

    def test_malformed_json_is_no_windows(self) -> None:
        for text in ("", "not json", "{}", "[1, 2]", "null"):
            with self.subTest(text=text):
                self.assertEqual(focus.parse_clients(text), [])

    def test_an_entry_without_an_address_is_not_actionable(self) -> None:
        self.assertEqual(focus.parse_clients(json.dumps([{"class": "Foot"}])), [])

    def test_missing_fields_do_not_raise(self) -> None:
        found = focus.parse_clients(json.dumps([{"address": "0x1"}]))
        self.assertEqual(found[0].cls, "")
        self.assertIsNone(found[0].workspace)

    def test_a_negative_workspace_id_survives(self) -> None:
        # A special (scratchpad) workspace; focus() leaves those alone.
        entry = dict(PHONE_CLIENT, workspace={"id": -99, "name": "special:scratch"})
        self.assertEqual(focus.parse_clients(json.dumps([entry]))[0].workspace, -99)

    def test_the_rectangle_is_read_because_a_preview_needs_it(self) -> None:
        window = focus.parse_clients(json.dumps([PHONE_CLIENT]))[0]
        self.assertEqual(window.at, (6, 6))
        self.assertEqual(window.size, (528, 1188))

    def test_a_malformed_rectangle_is_none_rather_than_a_crash(self) -> None:
        # A preview cannot be asked for without a rectangle, so ``None`` is the useful
        # answer -- and it has to survive whatever a compositor mid-upgrade reports.
        self.assertIsNone(
            focus.parse_clients(json.dumps([dict(PHONE_CLIENT, at=None)]))[0].at
        )
        self.assertIsNone(
            focus.parse_clients(json.dumps([dict(PHONE_CLIENT, at=["x", "y"])]))[0].at
        )
        self.assertIsNone(
            focus.parse_clients(json.dumps([dict(PHONE_CLIENT, size=[1])]))[0].size
        )

    def test_an_unmapped_window_is_noted(self) -> None:
        entry = dict(PHONE_CLIENT, mapped=False)
        self.assertFalse(focus.parse_clients(json.dumps([entry]))[0].mapped)


class ChooseTests(unittest.TestCase):
    def window(self, address: str, cls: str = "org.gnome.Ptyxis", **kwargs) -> focus.Window:
        return focus.Window(address=address, cls=cls, **kwargs)

    def test_the_class_match_ignores_case(self) -> None:
        found = [self.window("0x1", cls="Foot")]
        self.assertEqual(focus.choose(found, "foot").address, "0x1")

    def test_no_match_is_none(self) -> None:
        self.assertIsNone(focus.choose([self.window("0x1")], "org.gnome.Calculator"))
        self.assertIsNone(focus.choose([self.window("0x1")], ""))

    def test_a_visible_window_beats_a_hidden_one(self) -> None:
        found = [
            self.window("0x1", hidden=True, workspace=-99),
            self.window("0x2"),
        ]
        self.assertEqual(focus.choose(found, "org.gnome.Ptyxis").address, "0x2")

    def test_the_oldest_window_wins(self) -> None:
        found = [self.window("0x2"), self.window("0x1")]
        self.assertEqual(focus.choose(found, "org.gnome.Ptyxis").address, "0x2")


class SignatureTests(unittest.TestCase):
    def test_the_last_instance_directory_is_the_current_one(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "aaa_100_100").mkdir()
            (root / "aaa_200_200").mkdir()
            (root / "not-a-dir").write_text("", encoding="ascii")
            self.assertEqual(focus.signature(root), "aaa_200_200")

    def test_no_directory_at_all_is_empty_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            self.assertEqual(focus.signature(Path(scratch) / "nope"), "")
            self.assertEqual(focus.signature(Path(scratch)), "")


class CommandEnvTests(unittest.TestCase):
    def test_a_session_that_has_everything_needs_nothing(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"XDG_RUNTIME_DIR": "/run/user/1000", "HYPRLAND_INSTANCE_SIGNATURE": "abc"},
        ):
            self.assertEqual(focus.command_env(), {})

    def test_a_bare_shell_is_given_the_runtime_dir(self) -> None:
        with mock.patch.dict(
            os.environ, {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""}
        ):
            with mock.patch.object(focus.os, "getuid", return_value=1000):
                env = focus.command_env()
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")

    def test_the_signature_is_found_when_the_runtime_dir_is_not_set(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / "hypr" / "sig_1_2").mkdir(parents=True)
            with mock.patch.dict(
                os.environ,
                {"XDG_RUNTIME_DIR": scratch, "HYPRLAND_INSTANCE_SIGNATURE": ""},
            ):
                env = focus.command_env()
        self.assertEqual(env, {"HYPRLAND_INSTANCE_SIGNATURE": "sig_1_2"})


class FocusTests(unittest.TestCase):
    """`focus()` against a fake hyprctl: which calls it makes, and what it says."""

    def setUp(self) -> None:
        patcher = mock.patch.object(focus, "available", return_value=True)
        self.available = patcher.start()
        self.addCleanup(patcher.stop)

    def runner(self, windows=None, *, dispatch_ok=True):
        """A runner that answers `clients` with ``windows`` and dispatch with a status."""
        calls = []

        def run(argv, **_kwargs):
            calls.append(list(argv))
            if argv[1:2] == ["-j"]:
                if windows is None:
                    return subprocess.CompletedProcess(argv, 1, "", "no compositor")
                return reply(windows)
            return subprocess.CompletedProcess(argv, 0 if dispatch_ok else 1, "ok", "")

        run.calls = calls
        return run

    def test_an_open_terminal_is_focused_and_its_workspace_shown(self) -> None:
        run = self.runner([PHONE_CLIENT])
        result = focus.focus("ptyxis", run=run)
        self.assertTrue(result.ok)
        self.assertEqual(result.window.address, "0xaaaacc225a10")
        self.assertEqual(
            run.calls,
            [
                ["hyprctl", "-j", "clients"],
                ["hyprctl", "dispatch", "focuswindow", "address:0xaaaacc225a10"],
                ["hyprctl", "dispatch", "workspace", "1"],
            ],
        )

    def test_a_scratchpad_window_is_not_moved_to_a_workspace_by_id(self) -> None:
        entry = dict(PHONE_CLIENT, workspace={"id": -99, "name": "special:scratch"})
        run = self.runner([entry])
        self.assertTrue(focus.focus("ptyxis", run=run).ok)
        self.assertEqual(
            run.calls[1], ["hyprctl", "dispatch", "focuswindow", "address:0xaaaacc225a10"]
        )
        self.assertEqual(len(run.calls), 2)

    def test_no_window_means_launch_it(self) -> None:
        result = focus.focus("ptyxis", run=self.runner([]))
        self.assertFalse(result.ok)
        self.assertIn("org.gnome.Ptyxis", result.detail)

    def test_no_hyprctl_means_launch_it(self) -> None:
        self.available.return_value = False
        run = self.runner([PHONE_CLIENT])
        result = focus.focus("ptyxis", run=run)
        self.assertFalse(result.ok)
        self.assertIn("hyprctl", result.detail)
        self.assertEqual(run.calls, [])

    def test_a_compositor_that_does_not_answer_means_launch_it(self) -> None:
        result = focus.focus("ptyxis", run=self.runner(None))
        self.assertFalse(result.ok)
        self.assertIn("could not list", result.detail)

    def test_a_refused_dispatch_means_launch_it(self) -> None:
        result = focus.focus("ptyxis", run=self.runner([PHONE_CLIENT], dispatch_ok=False))
        self.assertFalse(result.ok)
        self.assertIn("refused", result.detail)

    def test_a_missing_hyprctl_binary_is_an_exit_status_not_an_exception(self) -> None:
        def run(_argv, **_kwargs):
            raise FileNotFoundError("hyprctl")

        self.assertFalse(focus.focus("ptyxis", run=run).ok)


PHONE_WORKSPACE = {
    "id": 1,
    "name": "1",
    "monitor": "eDP-1",
    "monitorID": 0,
    "windows": 2,
    "hasfullscreen": False,
    "lastwindow": "0xaaaacc225a10",
    "lastwindowtitle": "daltonyx@shiba: ~",
    "ispersistent": False,
}


class ParseWorkspacesTests(unittest.TestCase):
    def test_the_phone_document_is_read(self) -> None:
        found = focus.parse_workspaces(json.dumps([PHONE_WORKSPACE]), active_id=1)
        self.assertEqual(len(found), 1)
        workspace = found[0]
        self.assertEqual((workspace.id, workspace.name), (1, "1"))
        self.assertEqual(workspace.windows, 2)
        self.assertEqual(workspace.monitor, "eDP-1")
        self.assertEqual(workspace.last_title, "daltonyx@shiba: ~")
        self.assertTrue(workspace.active)

    def test_only_the_asked_for_workspace_is_active(self) -> None:
        document = [PHONE_WORKSPACE, dict(PHONE_WORKSPACE, id=2, name="2")]
        found = focus.parse_workspaces(json.dumps(document), active_id=2)
        self.assertEqual([workspace.active for workspace in found], [False, True])

    def test_they_are_sorted_by_id(self) -> None:
        document = [dict(PHONE_WORKSPACE, id=3), dict(PHONE_WORKSPACE, id=1)]
        found = focus.parse_workspaces(json.dumps(document))
        self.assertEqual([workspace.id for workspace in found], [1, 3])

    def test_malformed_documents_are_no_workspaces(self) -> None:
        for text in ("", "not json", "{}", "[1, 2]", "null"):
            with self.subTest(text=text):
                self.assertEqual(focus.parse_workspaces(text), [])

    def test_a_workspace_without_an_integer_id_is_not_addressable(self) -> None:
        self.assertEqual(focus.parse_workspaces(json.dumps([{"name": "one"}])), [])

    def test_missing_fields_do_not_raise(self) -> None:
        found = focus.parse_workspaces(json.dumps([{"id": -99}]))
        self.assertEqual(found[0].name, "-99")  # falls back to the id
        self.assertEqual(found[0].windows, 0)


class WorkspacesTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(focus, "available", return_value=True)
        self.available = patcher.start()
        self.addCleanup(patcher.stop)

    def runner(self, listing=None, active=None):
        calls = []

        def run(argv, **_kwargs):
            calls.append(list(argv))
            if argv[1:3] == ["-j", "workspaces"]:
                if listing is None:
                    return subprocess.CompletedProcess(argv, 1, "", "no compositor")
                return reply(listing)
            if argv[1:3] == ["-j", "activeworkspace"]:
                if active is None:
                    return subprocess.CompletedProcess(argv, 1, "", "")
                return reply(active)
            return subprocess.CompletedProcess(argv, 0, "ok", "")

        run.calls = calls
        return run

    def test_it_marks_the_active_workspace(self) -> None:
        document = [PHONE_WORKSPACE, dict(PHONE_WORKSPACE, id=2, name="2")]
        run = self.runner(document, active=dict(PHONE_WORKSPACE, id=2, name="2"))
        found = focus.workspaces(run=run)
        self.assertEqual([workspace.active for workspace in found], [False, True])
        self.assertEqual(
            run.calls,
            [["hyprctl", "-j", "workspaces"], ["hyprctl", "-j", "activeworkspace"]],
        )

    def test_a_compositor_that_cannot_name_the_active_one_still_lists(self) -> None:
        found = focus.workspaces(run=self.runner([PHONE_WORKSPACE]))
        self.assertEqual([workspace.active for workspace in found], [False])

    def test_no_compositor_is_none_not_empty(self) -> None:
        self.assertIsNone(focus.workspaces(run=self.runner(None)))

    def test_no_hyprctl_is_none(self) -> None:
        self.available.return_value = False
        self.assertIsNone(focus.workspaces(run=self.runner([PHONE_WORKSPACE])))


class DispatchTests(unittest.TestCase):
    def test_dispatch_is_hyprctl_dispatch(self) -> None:
        calls = []

        def run(argv, **_kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")

        self.assertTrue(focus.dispatch("workspace", "3", run=run))
        self.assertEqual(calls, [["hyprctl", "dispatch", "workspace", "3"]])

    def test_a_refusal_is_false_not_an_exception(self) -> None:
        def run(argv, **_kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "nope")

        self.assertFalse(focus.dispatch("killwindow", "address:0x1", run=run))


class RaiseWindowTests(unittest.TestCase):
    def calls(self, *, dispatch_ok=True):
        recorded = []

        def run(argv, **_kwargs):
            recorded.append(list(argv))
            return subprocess.CompletedProcess(argv, 0 if dispatch_ok else 1, "ok", "")

        return run, recorded

    def test_it_focuses_then_shows_the_workspace(self) -> None:
        run, recorded = self.calls()
        window = focus.Window("0xaaaacc225a10", "org.gnome.Ptyxis", "term", 1)
        result = focus.raise_window(window, run=run)
        self.assertTrue(result.ok)
        self.assertEqual(
            recorded,
            [
                ["hyprctl", "dispatch", "focuswindow", "address:0xaaaacc225a10"],
                ["hyprctl", "dispatch", "workspace", "1"],
            ],
        )

    def test_a_scratchpad_window_is_not_moved_by_id(self) -> None:
        run, recorded = self.calls()
        focus.raise_window(focus.Window("0x1", "Foot", "f", -99), run=run)
        self.assertEqual(len(recorded), 1)

    def test_a_refused_focus_is_not_ok(self) -> None:
        run, _recorded = self.calls(dispatch_ok=False)
        result = focus.raise_window(focus.Window("0x1", "Foot", "f", 1), run=run)
        self.assertFalse(result.ok)
        self.assertIn("refused", result.detail)


class WindowActionTests(unittest.TestCase):
    """`previous` and `send_key`: the two verbs the gesture edges run."""

    def calls(self):
        recorded = []

        def run(argv, **_kwargs):
            recorded.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")

        return run, recorded

    def test_previous_asks_the_compositor_for_the_last_window(self) -> None:
        run, recorded = self.calls()
        self.assertTrue(focus.previous(run=run))
        self.assertEqual(recorded, [["hyprctl", "dispatch", "focuscurrentorlast"]])

    def test_send_key_reaches_the_active_window_with_no_modifiers(self) -> None:
        # Hyprland's sendshortcut takes one comma-joined argument; empty modifiers is a
        # bare keypress, which is all "back" can mean to a window with no back protocol.
        run, recorded = self.calls()
        self.assertTrue(focus.send_key("Escape", run=run))
        self.assertEqual(
            recorded,
            [["hyprctl", "dispatch", "sendshortcut", ",Escape,activewindow"]],
        )

    def test_a_refused_key_is_false_not_an_exception(self) -> None:
        def run(argv, **_kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "unknown dispatcher")

        self.assertFalse(focus.send_key("Escape", run=run))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

"""The switches: Wi-Fi, Bluetooth, the on-screen keyboard, locking, the terminal.

The D-Bus plumbing is stubbed, so these pin down dosh's *decisions* (what a
missing adapter means, that a toggle flips the right way, which fallback runs
when squeekboard is absent) without needing NetworkManager or BlueZ.
"""

from __future__ import annotations

import contextlib
import os
import unittest
from unittest import mock

from dosh import backends, focus, util

ADAPTER = "/org/bluez/hci0"
NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"


@contextlib.contextmanager
def wired(*, properties=None, bus_ok: bool = True, calls=None):
    """Stand in for the D-Bus plumbing and hand back the property store."""
    seen = dict(properties or {})
    extra_calls = calls or {}

    def fake_get_property(_connection, service, path, interface, name, **_kwargs):
        key = (service, path, interface, name)
        if key in seen:
            return True, seen[key]
        return False, "no such property"

    def fake_set_property(_connection, service, path, interface, name, value, **_kwargs):
        seen[(service, path, interface, name)] = value.unpack()
        return True, ""

    def fake_call(_connection, service, path, interface, method, *_args, **_kwargs):
        if method in extra_calls:
            return extra_calls[method]
        return False, "no such method"

    with mock.patch.object(backends, "bus", return_value=(object() if bus_ok else None)), \
        mock.patch.object(backends, "get_property", side_effect=fake_get_property), \
        mock.patch.object(backends, "set_property", side_effect=fake_set_property), \
        mock.patch.object(backends, "call", side_effect=fake_call):
        yield seen


class StateTests(unittest.TestCase):
    def test_labels(self) -> None:
        self.assertEqual(backends.State("x", False, None, "no adapter").label, "Unavailable")
        self.assertEqual(backends.State("x", True, None).label, "Unknown")
        self.assertEqual(backends.State("x", True, True).label, "On")
        self.assertEqual(backends.State("x", True, False).label, "Off")

    def test_known_requires_a_backend_and_an_answer(self) -> None:
        self.assertFalse(backends.State("x", False, True).known)
        self.assertFalse(backends.State("x", True, None).known)
        self.assertTrue(backends.State("x", True, False).known)

    def test_as_dict_is_json_ready(self) -> None:
        payload = backends.State("Wi-Fi", True, True, "").as_dict()
        self.assertEqual(payload["label"], "On")
        self.assertTrue(payload["enabled"])


class WifiTests(unittest.TestCase):
    def test_status_reads_networkmanager(self) -> None:
        with wired(properties={(NM, NM_PATH, NM, "WirelessEnabled"): False}):
            state = backends.Wifi.status()
        self.assertTrue(state.present)
        self.assertFalse(state.enabled)
        self.assertEqual(state.label, "Off")

    def test_status_reports_a_missing_networkmanager(self) -> None:
        with wired():
            state = backends.Wifi.status()
        self.assertFalse(state.present)
        self.assertIn("NetworkManager", state.detail)

    def test_status_notes_a_hardware_switch(self) -> None:
        with wired(
            properties={
                (NM, NM_PATH, NM, "WirelessEnabled"): True,
                (NM, NM_PATH, NM, "WirelessHardwareEnabled"): False,
            }
        ):
            self.assertIn("hardware", backends.Wifi.status().detail)

    def test_toggle_flips_the_switch(self) -> None:
        with wired(properties={(NM, NM_PATH, NM, "WirelessEnabled"): False}) as seen:
            state = backends.Wifi.toggle()
        self.assertTrue(state.enabled)
        self.assertIs(seen[(NM, NM_PATH, NM, "WirelessEnabled")], True)

    def test_toggle_on_an_absent_backend_changes_nothing(self) -> None:
        with wired():
            self.assertFalse(backends.Wifi.toggle().present)

    def test_no_system_bus_is_reported_not_raised(self) -> None:
        with wired(bus_ok=False):
            state = backends.Wifi.status()
        self.assertFalse(state.present)
        self.assertIn("system bus", state.detail)


class BluetoothTests(unittest.TestCase):
    @staticmethod
    def managed(powered: bool):
        return True, ({ADAPTER: {"org.bluez.Adapter1": {"Powered": powered}}},)

    def test_adapters_are_found(self) -> None:
        with wired(calls={"GetManagedObjects": self.managed(True)}):
            self.assertEqual(backends.Bluetooth.adapters(), [(ADAPTER, True)])

    def test_status_without_an_adapter_says_so(self) -> None:
        with wired(calls={"GetManagedObjects": (True, ({},))}):
            state = backends.Bluetooth.status()
        self.assertFalse(state.present)
        self.assertIn("adapter", state.detail)

    def test_status_follows_the_adapter(self) -> None:
        with wired(calls={"GetManagedObjects": self.managed(False)}):
            state = backends.Bluetooth.status()
        self.assertTrue(state.present)
        self.assertFalse(state.enabled)

    def test_toggle_powers_the_adapter(self) -> None:
        with wired(calls={"GetManagedObjects": self.managed(False)}) as seen:
            state = backends.Bluetooth.toggle()
        self.assertIs(seen[("org.bluez", ADAPTER, "org.bluez.Adapter1", "Powered")], True)
        self.assertTrue(state.present)

    def test_a_refusal_from_bluez_is_reported(self) -> None:
        with wired(calls={"GetManagedObjects": self.managed(False)}):
            with mock.patch.object(
                backends, "set_property", return_value=(False, "Blocked: rfkill")
            ):
                state = backends.Bluetooth.set_enabled(True)
        self.assertIn("rfkill", state.detail)


class OskTests(unittest.TestCase):
    KEY = ("sm.puri.OSK0", "/sm/puri/OSK0", "sm.puri.OSK0", "Visible")

    def test_status_reads_squeekboard(self) -> None:
        with wired(properties={self.KEY: True}):
            state = backends.Osk.status()
        self.assertTrue(state.present)
        self.assertTrue(state.enabled)

    def test_status_without_squeekboard_explains(self) -> None:
        with wired(), mock.patch.dict(os.environ, {"DOSH_OSK_COMMAND": ""}):
            state = backends.Osk.status()
        self.assertFalse(state.present)
        self.assertIn("squeekboard", state.detail)

    def test_toggle_calls_set_visible(self) -> None:
        with wired(properties={self.KEY: False}, calls={"SetVisible": (True, None)}):
            with mock.patch.object(backends, "call", wraps=backends.call) as spy:
                backends.Osk.toggle()
        self.assertIn("SetVisible", [item.args[4] for item in spy.call_args_list])

    def test_toggle_falls_back_to_the_property_write(self) -> None:
        with wired(properties={self.KEY: False}, calls={"SetVisible": (False, "unknown")}) as seen:
            backends.Osk.toggle()
        self.assertIs(seen[self.KEY], True)

    def test_toggle_uses_the_override_when_squeekboard_is_absent(self) -> None:
        with wired(), mock.patch.dict(os.environ, {"DOSH_OSK_COMMAND": "echo wobbly"}):
            with mock.patch.object(util, "spawn") as spawn:
                state = backends.Osk.toggle()
        spawn.assert_called_once_with(["echo", "wobbly"])
        self.assertTrue(state.present)

    def test_the_hook_runs_after_the_keyboard_changes(self) -> None:
        """dosh says *when* the keyboard changed; the session says what to do about it."""
        with wired(properties={self.KEY: False}), mock.patch.dict(
            os.environ, {"DOSH_OSK_HOOK": "pu-osk-corners --quiet"}
        ):
            with mock.patch.object(util, "spawn") as spawn:
                backends.Osk.set_visible(True)
        spawn.assert_called_once_with(["pu-osk-corners", "--quiet"])

    def test_no_hook_is_not_a_hook(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_OSK_HOOK": "", "DOSH_OSK_COMMAND": ""}):
            with mock.patch.object(util, "spawn") as spawn:
                backends.Osk.hook()
        spawn.assert_not_called()


class LockTests(unittest.TestCase):
    def test_override_wins(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_LOCK_COMMAND": "swaylock -f"}):
            with mock.patch.object(util, "spawn") as spawn:
                state = backends.lock()
        spawn.assert_called_once_with(["swaylock", "-f"])
        self.assertTrue(state.present)

    def test_loginctl_is_preferred(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_LOCK_COMMAND": ""}):
            with mock.patch.object(backends.shutil, "which", return_value="/usr/bin/loginctl"):
                with mock.patch.object(util, "run") as run:
                    run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
                    state = backends.lock()
        self.assertEqual(run.call_args.args[0], ["loginctl", "lock-session"])
        self.assertEqual(state.detail, "loginctl")

    def test_no_locker_at_all_is_reported(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_LOCK_COMMAND": ""}):
            with mock.patch.object(backends.shutil, "which", return_value=None):
                with mock.patch.object(backends, "bus", return_value=None):
                    state = backends.lock()
        self.assertFalse(state.present)
        self.assertIn("DOSH_LOCK_COMMAND", state.detail)


class TerminalTests(unittest.TestCase):
    def test_default_is_ptyxis(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": ""}):
            self.assertEqual(backends.terminal_argv(), ["ptyxis"])

    def test_a_command_keeps_ptyxis_shape(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": ""}):
            self.assertEqual(backends.terminal_argv(["htop"]), ["ptyxis", "--", "htop"])

    def test_the_override_can_carry_arguments(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": "foot --fullscreen"}):
            self.assertEqual(backends.terminal_argv(), ["foot", "--fullscreen"])

    def test_a_missing_terminal_is_reported_not_run(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": "definitely-not-installed"}):
            with mock.patch.object(util, "spawn") as spawn:
                state = backends.launch_terminal()
        spawn.assert_not_called()
        self.assertFalse(state.present)

    def test_a_present_terminal_is_detached(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": ""}):
            with mock.patch.object(backends.shutil, "which", return_value="/usr/bin/ptyxis"):
                with mock.patch.object(util, "spawn") as spawn:
                    state = backends.launch_terminal()
        spawn.assert_called_once_with(["ptyxis"])
        self.assertTrue(state.present)


class ShowTerminalTests(unittest.TestCase):
    """Focus an open terminal, launch one only when there is nothing to focus."""

    def test_an_open_terminal_is_focused_and_nothing_is_spawned(self) -> None:
        found = focus.Focus(window=None, focused=True, detail="focused ptyxis")
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": ""}):
            with mock.patch.object(backends.focus, "focus", return_value=found) as ask:
                with mock.patch.object(util, "spawn") as spawn:
                    state = backends.show_terminal()
        ask.assert_called_once_with("ptyxis")
        spawn.assert_not_called()
        self.assertTrue(state.present)
        self.assertIn("already open", state.detail)

    def test_no_window_launches_as_before(self) -> None:
        # The whole fallback in one assertion: a compositor that cannot answer --
        # or is not there at all -- must not stop the terminal from starting.
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": ""}):
            with mock.patch.object(backends.focus, "focus", return_value=focus.Focus()) as ask:
                with mock.patch.object(backends.shutil, "which", return_value="/usr/bin/ptyxis"):
                    with mock.patch.object(util, "spawn") as spawn:
                        state = backends.show_terminal()
        ask.assert_called_once_with("ptyxis")
        spawn.assert_called_once_with(["ptyxis"])
        self.assertTrue(state.present)

    def test_a_command_argument_skips_the_search(self) -> None:
        # `dosh terminal -- htop` asked for htop: focusing the open terminal
        # instead would silently ignore the argument.
        with mock.patch.dict(os.environ, {"DOSH_TERMINAL": ""}):
            with mock.patch.object(backends.focus, "focus") as ask:
                with mock.patch.object(backends.shutil, "which", return_value="/usr/bin/ptyxis"):
                    with mock.patch.object(util, "spawn"):
                        backends.show_terminal(["htop"])
        ask.assert_not_called()


class AllStatesTests(unittest.TestCase):
    def test_all_states_covers_the_three_switches(self) -> None:
        with wired():
            states = backends.all_states()
        self.assertEqual(set(states), {"wifi", "bluetooth", "keyboard"})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

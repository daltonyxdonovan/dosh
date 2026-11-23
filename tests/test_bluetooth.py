"""Pairing and connecting Bluetooth devices: parsing, order, and failure honesty.

There is no Bluetooth on the machine this is developed on, and none is needed:
``bluetoothctl`` is faked through the ``run=`` seam, so these tests pin dosh's
reading of its output -- device lines whose names contain spaces, the
``Paired``/``Connected`` filters, ``Powered: yes`` -- and the order ``pair`` runs
its three verbs in, first failure first.
"""

from __future__ import annotations

import dataclasses
import subprocess
import unittest
from typing import Any, Dict, List, Tuple

from dosh import bluetooth
from dosh.bluetooth import Device
from dosh.network import Result

KEYBOARD = "AA:AA:AA:AA:AA:AA"
HEADSET = "BB:BB:BB:BB:BB:BB"

DEVICES_OUT = "Device {0} Keyboard\nDevice {1} Head Phones\n".format(KEYBOARD, HEADSET)
PAIRED_OUT = "Device {0} Keyboard\n".format(KEYBOARD)
CONNECTED_OUT = "Device {0} Head Phones\n".format(HEADSET)
SHOW_OUT = (
    "Controller 50:FE:0C:77:6D:6B (public)\n"
    "\tName: shiba\n"
    "\tPowered: yes\n"
    "\tDiscoverable: no\n"
)

# The exact commands, spelled out rather than imported, as in test_network.
DEVICES_ARGV = ["bluetoothctl", "devices"]
PAIRED_ARGV = ["bluetoothctl", "devices", "Paired"]
CONNECTED_ARGV = ["bluetoothctl", "devices", "Connected"]
SHOW_ARGV = ["bluetoothctl", "show"]


def completed(argv, returncode=0, stdout="", stderr=""):
    """A :class:`subprocess.CompletedProcess`, the shape ``util.run`` returns."""
    return subprocess.CompletedProcess(list(argv), returncode, stdout, stderr)


class FakeRun:
    """A stand-in for :func:`dosh.util.run`: records argv, answers from a table.

    Answers are keyed by the whole argv, so a test reads like the bluetoothctl
    line it is pinning, and a call nobody planned for fails loudly rather than
    returning something a later assertion would misread.  An answer may be an
    exception, to model a runner that raises instead of reporting an exit status.
    """

    def __init__(self, answers=None, default=None) -> None:
        self.answers: Dict[Tuple[str, ...], Any] = {
            tuple(key): value for key, value in (answers or {}).items()
        }
        self.default = default if default is not None else completed([], 0, "", "")
        self.calls: List[List[str]] = []

    def __call__(self, argv, *, timeout=10.0, env=None):
        argv = list(argv)
        self.calls.append(argv)
        answer = self.answers.get(tuple(argv), self.default)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class KnownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.run = FakeRun(
            {
                tuple(DEVICES_ARGV): completed(DEVICES_ARGV, 0, DEVICES_OUT, ""),
                tuple(PAIRED_ARGV): completed(PAIRED_ARGV, 0, PAIRED_OUT, ""),
                tuple(CONNECTED_ARGV): completed(CONNECTED_ARGV, 0, CONNECTED_OUT, ""),
            }
        )
        self.devices = bluetooth.known(run=self.run)
        self.by_address = {device.address: device for device in self.devices}

    def test_all_three_filters_are_asked(self) -> None:
        self.assertEqual(self.run.calls, [DEVICES_ARGV, PAIRED_ARGV, CONNECTED_ARGV])

    def test_names_with_spaces_survive(self) -> None:
        self.assertEqual(self.by_address[HEADSET].name, "Head Phones")

    def test_the_paired_flag_is_real(self) -> None:
        self.assertTrue(self.by_address[KEYBOARD].paired)
        self.assertFalse(self.by_address[HEADSET].paired)

    def test_the_connected_flag_is_real(self) -> None:
        self.assertTrue(self.by_address[HEADSET].connected)
        self.assertFalse(self.by_address[KEYBOARD].connected)

    def test_devices_are_sorted_by_name_case_insensitively(self) -> None:
        self.assertEqual([device.name for device in self.devices], ["Head Phones", "Keyboard"])

    def test_a_device_only_a_filter_knows_still_appears(self) -> None:
        run = FakeRun(
            {
                tuple(DEVICES_ARGV): completed(DEVICES_ARGV, 0, "", ""),
                tuple(PAIRED_ARGV): completed(
                    PAIRED_ARGV, 0, "Device {0} Keyboard\n".format(KEYBOARD), ""
                ),
            }
        )
        found = bluetooth.known(run=run)
        self.assertEqual([device.address for device in found], [KEYBOARD])
        self.assertTrue(found[0].paired)

    def test_a_nameless_device_falls_back_to_its_address(self) -> None:
        run = FakeRun(
            {tuple(DEVICES_ARGV): completed(DEVICES_ARGV, 0, "Device {0}\n".format(HEADSET), "")}
        )
        self.assertEqual(bluetooth.known(run=run)[0].name, HEADSET)

    def test_a_missing_tool_is_an_empty_list(self) -> None:
        self.assertEqual(bluetooth.known(run=FakeRun(default=FileNotFoundError("bluetoothctl"))), [])

    def test_a_failed_filter_does_not_hide_the_others(self) -> None:
        run = FakeRun(
            {
                tuple(DEVICES_ARGV): completed(DEVICES_ARGV, 0, DEVICES_OUT, ""),
                tuple(PAIRED_ARGV): completed(PAIRED_ARGV, 1, "", "Error: nope"),
            }
        )
        self.assertEqual(
            sorted(device.address for device in bluetooth.known(run=run)),
            sorted([KEYBOARD, HEADSET]),
        )


class PairTests(unittest.TestCase):
    def test_pair_then_trust_then_connect(self) -> None:
        run = FakeRun(default=completed([], 0, "Pairing successful\n", ""))
        self.assertTrue(bluetooth.pair(KEYBOARD, run=run).ok)
        self.assertEqual(
            run.calls,
            [
                ["bluetoothctl", "pair", KEYBOARD],
                ["bluetoothctl", "trust", KEYBOARD],
                ["bluetoothctl", "connect", KEYBOARD],
            ],
        )

    def test_the_first_failure_stops_the_rest(self) -> None:
        run = FakeRun(
            {
                ("bluetoothctl", "pair", KEYBOARD): completed(
                    [], 1, "", "Failed to pair: org.bluez.Error.AlreadyExists\n"
                )
            }
        )
        result = bluetooth.pair(KEYBOARD, run=run)
        self.assertFalse(result.ok)
        self.assertEqual(len(run.calls), 1)
        self.assertIn("pair", result.detail)
        self.assertIn("AlreadyExists", result.detail)

    def test_a_trust_failure_is_reported_after_pairing(self) -> None:
        run = FakeRun(
            {
                ("bluetoothctl", "pair", KEYBOARD): completed([], 0, "Pairing successful\n", ""),
                ("bluetoothctl", "trust", KEYBOARD): completed([], 1, "", "Failed to trust\n"),
            }
        )
        result = bluetooth.pair(KEYBOARD, run=run)
        self.assertFalse(result.ok)
        self.assertEqual(len(run.calls), 2)
        self.assertIn("trust failed", result.detail)

    def test_a_connect_failure_is_reported_after_pairing_and_trusting(self) -> None:
        run = FakeRun(
            {
                ("bluetoothctl", "pair", KEYBOARD): completed([], 0, "", ""),
                ("bluetoothctl", "trust", KEYBOARD): completed([], 0, "", ""),
                ("bluetoothctl", "connect", KEYBOARD): completed(
                    [], 1, "", "Failed to connect\n"
                ),
            }
        )
        result = bluetooth.pair(KEYBOARD, run=run)
        self.assertFalse(result.ok)
        self.assertEqual(len(run.calls), 3)
        self.assertIn("connect failed", result.detail)

    def test_a_missing_tool_is_reported(self) -> None:
        result = bluetooth.pair(KEYBOARD, run=FakeRun(default=FileNotFoundError("bt")))
        self.assertFalse(result.ok)
        self.assertIn("not installed", result.detail)


class ConnectDisconnectTests(unittest.TestCase):
    def test_connect_argv(self) -> None:
        run = FakeRun(default=completed([], 0, "Connection successful\n", ""))
        self.assertTrue(bluetooth.connect(KEYBOARD, run=run).ok)
        self.assertEqual(run.calls, [["bluetoothctl", "connect", KEYBOARD]])

    def test_disconnect_argv(self) -> None:
        run = FakeRun(default=completed([], 0, "Successful disconnected\n", ""))
        self.assertTrue(bluetooth.disconnect(KEYBOARD, run=run).ok)
        self.assertEqual(run.calls, [["bluetoothctl", "disconnect", KEYBOARD]])

    def test_an_exit_zero_failure_is_still_a_failure(self) -> None:
        # bluetoothctl prints ``Failed to ...`` and exits 0 for some errors, so
        # the exit status alone must not be trusted.
        run = FakeRun(default=completed([], 0, "Failed to connect: org.bluez.Error.Failed\n", ""))
        result = bluetooth.connect(KEYBOARD, run=run)
        self.assertFalse(result.ok)
        self.assertIn("Failed to connect", result.detail)

    def test_a_real_failure_message_is_surfaced(self) -> None:
        run = FakeRun(default=completed([], 1, "Device {0} not available\n".format(KEYBOARD), ""))
        result = bluetooth.connect(KEYBOARD, run=run)
        self.assertFalse(result.ok)
        self.assertIn("not available", result.detail)

    def test_a_success_line_is_not_mistaken_for_a_failure(self) -> None:
        run = FakeRun(default=completed([], 0, "Connection successful\n", ""))
        self.assertTrue(bluetooth.connect(KEYBOARD, run=run).ok)


class PoweredTests(unittest.TestCase):
    def test_yes_is_true(self) -> None:
        run = FakeRun(default=completed([], 0, SHOW_OUT, ""))
        self.assertIs(bluetooth.powered(run=run), True)
        self.assertEqual(run.calls[0], SHOW_ARGV)

    def test_no_is_false(self) -> None:
        run = FakeRun(default=completed([], 0, SHOW_OUT.replace("Powered: yes", "Powered: no"), ""))
        self.assertIs(bluetooth.powered(run=run), False)

    def test_no_controller_is_unknown(self) -> None:
        run = FakeRun(default=completed([], 0, "No default controller available\n", ""))
        self.assertIsNone(bluetooth.powered(run=run))

    def test_a_failure_is_unknown(self) -> None:
        run = FakeRun(default=completed([], 1, "", "Error: nope"))
        self.assertIsNone(bluetooth.powered(run=run))

    def test_a_missing_tool_is_unknown(self) -> None:
        self.assertIsNone(bluetooth.powered(run=FakeRun(default=FileNotFoundError("bt"))))


class SetPoweredTests(unittest.TestCase):
    def test_on_and_off(self) -> None:
        run = FakeRun(default=completed([], 0, "Changing power on succeeded\n", ""))
        bluetooth.set_powered(True, run=run)
        bluetooth.set_powered(False, run=run)
        self.assertEqual(
            run.calls,
            [["bluetoothctl", "power", "on"], ["bluetoothctl", "power", "off"]],
        )

    def test_a_refusal_is_reported(self) -> None:
        run = FakeRun(default=completed([], 1, "", "Failed to set power on: Not authorized\n"))
        result = bluetooth.set_powered(True, run=run)
        self.assertFalse(result.ok)
        self.assertIn("Not authorized", result.detail)


class DeviceShapeTests(unittest.TestCase):
    def test_the_dataclass_is_frozen_and_defaulted(self) -> None:
        device = Device(address=KEYBOARD, name="Keyboard")
        self.assertFalse(device.paired)
        self.assertFalse(device.connected)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            device.name = "X"  # type: ignore[misc]


class ResultTests(unittest.TestCase):
    def test_both_modules_share_one_result_type(self) -> None:
        # A panel driving both radios should have a single way to read a failure.
        self.assertIs(bluetooth.Result, Result)

    def test_a_result_defaults_to_success(self) -> None:
        self.assertTrue(Result(True).ok)
        self.assertEqual(Result(True).detail, "")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

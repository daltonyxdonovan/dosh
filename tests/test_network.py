"""Choosing a Wi-Fi network: the parsing, and the exact argv each action sends.

No NetworkManager is needed.  Every function takes the ``run=`` seam, so a fake
runner returns precisely the bytes a real ``nmcli`` would -- escaped colons, a
hidden row, the ``*`` in-use marker -- and these tests pin dosh's reading of
them.  nmcli's terse escaping is the part most likely to be wrong, so it gets the
most attention here.
"""

from __future__ import annotations

import dataclasses
import subprocess
import unittest
from typing import Any, Dict, List, Tuple

from dosh import network
from dosh.network import AccessPoint, split_terse

# The exact commands the module is expected to run, spelled out rather than
# imported, so a change to the module shows up as a failing assertion.
WIFI_LIST = ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"]
WIFI_ACTIVE = ["nmcli", "-t", "-f", "IN-USE,SSID", "device", "wifi", "list"]
CONNECTIONS = ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"]

# nmcli writes a literal colon as ``\:`` and a literal backslash as ``\\``.
ESCAPED_SSID = "my:net\\work"  # the network's real name
ESCAPED_WIRE = "my\\:net\\\\work"  # how it arrives in a terse row

# A scan: a strong network, the escaped one, a hidden row, and the network in
# use -- weakest of all, so the sort is visibly doing something.
WIFI_OUT = "\n".join(
    [
        " :JohnsonHouse:100:WPA2",
        " :{0}:74:WPA3".format(ESCAPED_WIRE),
        " ::80:WPA2",
        "*:Cafe:60:",
    ]
) + "\n"

# The in-use marker, asked for on its own, as :func:`current` does.
ACTIVE_OUT = " :JohnsonHouse\n*:Cafe\n"


def completed(argv, returncode=0, stdout="", stderr=""):
    """A :class:`subprocess.CompletedProcess`, the shape ``util.run`` returns."""
    return subprocess.CompletedProcess(list(argv), returncode, stdout, stderr)


class FakeRun:
    """A stand-in for :func:`dosh.util.run`: records argv, answers from a table.

    Answers are keyed by the whole argv, so a test reads like the nmcli line it is
    pinning, and a call nobody planned for fails loudly rather than returning
    something a later assertion would misread.  An answer may be an exception, to
    model a runner that raises instead of reporting an exit status.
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


# The two commands a network that is *already saved* needs, spelled out here for the same
# reason as the three above: a change to the module shows up as a failing assertion.  A
# profile that exists is re-joined by writing its secret and then activating it, because
# `device wifi connect SSID password PW` cannot update an existing profile (the module's
# `connect` docstring has the measured error).
SAVED_PROFILES = completed(
    CONNECTIONS, 0, "JohnsonHouse:802-11-wireless\nusb0:802-3-ethernet\n", ""
)
SAVED_MODIFY = [
    "nmcli",
    "connection",
    "modify",
    "id",
    "JohnsonHouse",
    "wifi-sec.key-mgmt",
    "wpa-psk",
    "wifi-sec.psk",
    "s3cret",
]
SAVED_UP = ["nmcli", "connection", "up", "id", "JohnsonHouse"]


class SplitTerseTests(unittest.TestCase):
    """The one parser everything else leans on; nmcli's escaping is the trap."""

    def test_a_plain_row_splits_on_colons(self) -> None:
        self.assertEqual(split_terse("Home:74:WPA2"), ["Home", "74", "WPA2"])

    def test_a_colon_inside_a_value_is_unescaped(self) -> None:
        self.assertEqual(split_terse("my\\:net:74:WPA2"), ["my:net", "74", "WPA2"])

    def test_a_backslash_inside_a_value_is_unescaped(self) -> None:
        self.assertEqual(split_terse("my\\\\net:74:WPA2"), ["my\\net", "74", "WPA2"])

    def test_a_colon_and_a_backslash_together(self) -> None:
        # The case the spec calls out by name: ``my:net\work``.
        self.assertEqual(split_terse(ESCAPED_WIRE + ":74:WPA2"), [ESCAPED_SSID, "74", "WPA2"])

    def test_empty_and_whitespace_fields_are_preserved(self) -> None:
        # IN-USE is a space when the network is not in use, and an open network
        # has an empty SECURITY: neither may be collapsed away.
        self.assertEqual(split_terse(" :Cafe:60:"), [" ", "Cafe", "60", ""])

    def test_a_trailing_lone_backslash_is_kept(self) -> None:
        self.assertEqual(split_terse("weird\\"), ["weird\\"])


class AvailableTests(unittest.TestCase):
    def scan(self, output: str = WIFI_OUT):
        run = FakeRun({tuple(WIFI_LIST): completed(WIFI_LIST, 0, output, "")})
        return run, network.available(run=run)

    def test_the_command_is_the_documented_one(self) -> None:
        run, _points = self.scan()
        self.assertEqual(run.calls[0], WIFI_LIST)
        # ``saved`` needs a second, small question and nothing else does.
        self.assertEqual(run.calls[1], CONNECTIONS)

    def test_escaped_ssids_survive_the_trip(self) -> None:
        _run, points = self.scan()
        self.assertIn(ESCAPED_SSID, [point.ssid for point in points])

    def test_hidden_networks_are_dropped(self) -> None:
        _run, points = self.scan()
        self.assertNotIn("", [point.ssid for point in points])

    def test_networks_are_sorted_by_signal(self) -> None:
        _run, points = self.scan()
        self.assertEqual([point.signal for point in points], [100, 74, 60])

    def test_the_in_use_network_is_flagged(self) -> None:
        _run, points = self.scan()
        self.assertEqual([point.ssid for point in points if point.in_use], ["Cafe"])

    def test_open_networks_have_no_security(self) -> None:
        _run, points = self.scan()
        self.assertEqual(next(p.security for p in points if p.ssid == "Cafe"), "")

    def test_a_saved_profile_is_flagged(self) -> None:
        # ``device wifi list`` cannot say whether a profile exists, so this is a
        # second question -- but the caller's label reads the flag, so it matters.
        run = FakeRun(
            {
                tuple(WIFI_LIST): completed(WIFI_LIST, 0, WIFI_OUT, ""),
                tuple(CONNECTIONS): completed(
                    CONNECTIONS, 0, "JohnsonHouse:802-11-wireless\neno1:802-3-ethernet\n", ""
                ),
            }
        )
        by_ssid = {point.ssid: point for point in network.available(run=run)}
        self.assertTrue(by_ssid["JohnsonHouse"].saved)
        self.assertFalse(by_ssid[ESCAPED_SSID].saved)

    def test_a_failed_profile_lookup_does_not_lose_the_scan(self) -> None:
        run = FakeRun(
            {
                tuple(WIFI_LIST): completed(WIFI_LIST, 0, WIFI_OUT, ""),
                tuple(CONNECTIONS): completed(CONNECTIONS, 1, "", "Error: nope"),
            }
        )
        points = network.available(run=run)
        self.assertEqual(len(points), 3)
        self.assertTrue(all(point.saved is False for point in points))

    def test_a_missing_nmcli_is_an_empty_list(self) -> None:
        run = FakeRun(default=FileNotFoundError("nmcli"))
        self.assertEqual(network.available(run=run), [])

    def test_a_failed_command_is_an_empty_list(self) -> None:
        run = FakeRun(default=completed([], 2, "", "Error: Device 'wlan0' not found."))
        self.assertEqual(network.available(run=run), [])

    def test_a_malformed_row_is_skipped_not_fatal(self) -> None:
        _run, points = self.scan(output="only:two:fields\n :Good:50:WPA2\n")
        self.assertEqual([point.ssid for point in points], ["Good"])

    def test_a_non_numeric_signal_sorts_last(self) -> None:
        _run, points = self.scan(output=" :Broken:??:WPA2\n :Good:10:WPA2\n")
        self.assertEqual([point.signal for point in points], [10, 0])


class CurrentTests(unittest.TestCase):
    def test_the_in_use_ssid_is_returned(self) -> None:
        run = FakeRun({tuple(WIFI_ACTIVE): completed(WIFI_ACTIVE, 0, ACTIVE_OUT, "")})
        self.assertEqual(network.current(run=run), "Cafe")
        self.assertEqual(run.calls[0], WIFI_ACTIVE)

    def test_nothing_in_use_is_an_empty_string(self) -> None:
        run = FakeRun({tuple(WIFI_ACTIVE): completed(WIFI_ACTIVE, 0, " :Home\n", "")})
        self.assertEqual(network.current(run=run), "")

    def test_a_failure_is_an_empty_string(self) -> None:
        run = FakeRun(default=completed([], 1, "", "Error: nmcli is grumpy."))
        self.assertEqual(network.current(run=run), "")

    def test_a_missing_nmcli_is_an_empty_string(self) -> None:
        self.assertEqual(network.current(run=FakeRun(default=FileNotFoundError("nmcli"))), "")


class ConnectTests(unittest.TestCase):
    def test_without_a_password(self) -> None:
        run = FakeRun(default=completed([], 0, "Device 'Home' successfully activated.\n", ""))
        self.assertTrue(network.connect("Home", run=run).ok)
        self.assertEqual(run.calls, [["nmcli", "device", "wifi", "connect", "Home"]])

    def test_with_a_password(self) -> None:
        # A password means one question has to be answered first: is there already a
        # profile for this SSID?  Its answer decides which of the two connect paths this
        # command takes, and `connection show` is the only thing that can answer it
        # (see SavedProfileTests).  Nothing here is saved, so it is one command.
        run = FakeRun(default=completed([], 0, "", ""))
        network.connect("Home", "s3cret", run=run)
        self.assertEqual(
            run.calls,
            [
                CONNECTIONS,
                ["nmcli", "device", "wifi", "connect", "Home", "password", "s3cret"],
            ],
        )

    def test_an_ssid_starting_with_a_dash_is_still_an_ssid(self) -> None:
        # nmcli has no ``--`` terminator: position after ``connect`` is what
        # protects this, so the module must not insert one.
        run = FakeRun(default=completed([], 0, "", ""))
        network.connect("-weird", run=run)
        self.assertEqual(run.calls, [["nmcli", "device", "wifi", "connect", "-weird"]])

    def test_a_failure_carries_the_tools_own_words(self) -> None:
        run = FakeRun(
            default=completed([], 4, "", "Error: Secrets were required, but not provided.\n")
        )
        result = network.connect("Home", run=run)
        self.assertFalse(result.ok)
        self.assertIn("Secrets were required", result.detail)

    def test_success_has_an_empty_detail(self) -> None:
        run = FakeRun(default=completed([], 0, "activated\n", ""))
        self.assertEqual(network.connect("Home", run=run).detail, "")

    def test_a_missing_nmcli_is_reported_not_raised(self) -> None:
        result = network.connect("Home", run=FakeRun(default=FileNotFoundError("nmcli")))
        self.assertFalse(result.ok)
        self.assertIn("not installed", result.detail)


class SavedProfileTests(unittest.TestCase):
    """Re-joining a network that already has a profile: two commands, not one.

    ``nmcli device wifi connect SSID password PW`` fails on an existing profile with
    ``802-11-wireless-security.key-mgmt: property is missing`` (measured on the phone,
    2026-11-23): the password that was just typed is discarded and the stored one is
    used, so the panel could never repair a saved network -- the one case it exists for.
    These tests pin the argv that works, and the fallbacks around it.
    """

    def test_a_saved_secured_network_writes_the_secret_then_activates(self) -> None:
        run = FakeRun({tuple(CONNECTIONS): SAVED_PROFILES})
        self.assertTrue(network.connect("JohnsonHouse", "s3cret", run=run).ok)
        self.assertEqual(run.calls, [CONNECTIONS, SAVED_MODIFY, SAVED_UP])

    def test_a_refused_secret_write_stops_before_activating(self) -> None:
        # Nothing has happened yet, so a failure here must not go on to `up` and
        # activate the profile with whatever secret it already had.
        run = FakeRun(
            {
                tuple(CONNECTIONS): SAVED_PROFILES,
                tuple(SAVED_MODIFY): completed(
                    SAVED_MODIFY, 1, "", "Error: unknown connection 'JohnsonHouse'.\n"
                ),
            }
        )
        result = network.connect("JohnsonHouse", "s3cret", run=run)
        self.assertFalse(result.ok)
        self.assertIn("unknown connection", result.detail)
        self.assertNotIn(SAVED_UP, run.calls)

    def test_a_refused_activation_carries_the_tools_words(self) -> None:
        run = FakeRun(
            {
                tuple(CONNECTIONS): SAVED_PROFILES,
                tuple(SAVED_UP): completed(
                    SAVED_UP, 4, "", "Error: Connection activation failed: Secrets were required\n"
                ),
            }
        )
        result = network.connect("JohnsonHouse", "s3cret", run=run)
        self.assertFalse(result.ok)
        self.assertIn("Secrets were required", result.detail)

    def test_an_unsaved_network_keeps_the_one_command(self) -> None:
        # The common case: a network with no profile is created and activated by nmcli
        # itself, and there is nothing to update.
        run = FakeRun(
            {tuple(CONNECTIONS): completed(CONNECTIONS, 0, "usb0:802-3-ethernet\n", "")}
        )
        self.assertTrue(network.connect("NewNet", "s3cret", run=run).ok)
        self.assertEqual(
            run.calls,
            [
                CONNECTIONS,
                ["nmcli", "device", "wifi", "connect", "NewNet", "password", "s3cret"],
            ],
        )

    def test_a_saved_open_network_keeps_the_one_command(self) -> None:
        # No password means no secret to write, so a lookup could not change anything
        # and none is made: `device wifi connect` activates the profile it finds.
        run = FakeRun({tuple(CONNECTIONS): SAVED_PROFILES})
        network.connect("JohnsonHouse", None, run=run)
        self.assertEqual(run.calls, [["nmcli", "device", "wifi", "connect", "JohnsonHouse"]])

    def test_a_profile_lookup_that_fails_falls_back_to_one_command(self) -> None:
        # A phone whose `connection show` will not answer must still try to join: the
        # one-command path is the only one that can work there.
        run = FakeRun({tuple(CONNECTIONS): completed(CONNECTIONS, 1, "", "Error: nope")})
        network.connect("Home", "s3cret", run=run)
        self.assertEqual(
            run.calls[1], ["nmcli", "device", "wifi", "connect", "Home", "password", "s3cret"]
        )


class ForgetTests(unittest.TestCase):
    def test_the_delete_uses_the_id_keyword(self) -> None:
        run = FakeRun(default=completed([], 0, "", ""))
        self.assertTrue(network.forget("Home", run=run).ok)
        self.assertEqual(run.calls, [["nmcli", "connection", "delete", "id", "Home"]])

    def test_a_dash_prefixed_profile_deletes_cleanly(self) -> None:
        run = FakeRun(default=completed([], 0, "", ""))
        network.forget("-weird", run=run)
        self.assertEqual(run.calls, [["nmcli", "connection", "delete", "id", "-weird"]])

    def test_an_unknown_profile_is_reported(self) -> None:
        run = FakeRun(default=completed([], 10, "", "Error: unknown connection 'Home'."))
        result = network.forget("Home", run=run)
        self.assertFalse(result.ok)
        self.assertIn("unknown connection", result.detail)


class RadioTests(unittest.TestCase):
    def test_enabled_is_true(self) -> None:
        run = FakeRun(default=completed([], 0, "enabled\n", ""))
        self.assertIs(network.wireless_enabled(run=run), True)
        self.assertEqual(run.calls[0], ["nmcli", "radio", "wifi"])

    def test_disabled_is_false(self) -> None:
        run = FakeRun(default=completed([], 0, "disabled\n", ""))
        self.assertIs(network.wireless_enabled(run=run), False)

    def test_a_failure_is_unknown(self) -> None:
        run = FakeRun(default=completed([], 1, "", "Error: nmcli is grumpy."))
        self.assertIsNone(network.wireless_enabled(run=run))

    def test_a_missing_nmcli_is_unknown(self) -> None:
        self.assertIsNone(network.wireless_enabled(run=FakeRun(default=FileNotFoundError("x"))))

    def test_turning_the_radio_on_and_off(self) -> None:
        run = FakeRun(default=completed([], 0, "", ""))
        network.set_wireless(True, run=run)
        network.set_wireless(False, run=run)
        self.assertEqual(
            run.calls,
            [["nmcli", "radio", "wifi", "on"], ["nmcli", "radio", "wifi", "off"]],
        )

    def test_a_polkit_refusal_is_reported(self) -> None:
        run = FakeRun(
            default=completed(
                [], 1, "", "Error: Could not set Wi-Fi radio state: Not authorized."
            )
        )
        result = network.set_wireless(True, run=run)
        self.assertFalse(result.ok)
        self.assertIn("Not authorized", result.detail)


class AccessPointShapeTests(unittest.TestCase):
    def test_the_dataclass_is_frozen_and_defaulted(self) -> None:
        point = AccessPoint(ssid="x", signal=1, security="")
        self.assertFalse(point.in_use)
        self.assertFalse(point.saved)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            point.ssid = "y"  # type: ignore[misc]


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

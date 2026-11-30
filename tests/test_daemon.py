"""The notification server, against a real session bus.

This is the only test that needs a bus, and it starts its own with
``dbus-run-session`` so it can never disturb the developer's session (and so the
assertions are about dosh, not about whatever else owns
``org.freedesktop.Notifications`` on the machine).

It skips itself when the tools for a private bus are missing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dosh.store import Store

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def have(name: str) -> bool:
    return shutil.which(name) is not None


SCRIPT = r"""
set -u
cd "$DOSH_REPO"
export PYTHONPATH="$DOSH_REPO"

# A function, not a variable: "$D" as a whole would be one word, and bash would
# look for a program whose name contains spaces.
dosh_run() { "$DOSH_PYTHON" -m dosh "$@"; }

name_owner() {
  "$DOSH_PYTHON" -c '
import sys, gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
for name in sys.argv[1:]:
    reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
        "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", (name,)),
        GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 4000, None)
    print(name, reply.unpack()[0])
' "$@"
}

dosh_run notifyd --verbose >"$DOSH_LOG/daemon1.log" 2>&1 &
DAEMON1=$!
trap 'kill $DAEMON1 2>/dev/null' EXIT

# Wait for the name instead of guessing: on a fresh private bus a D-Bus
# activation file for org.freedesktop.Notifications may exist, and whoever asks
# first wins.
for _attempt in 1 2 3 4 5 6 7 8 9 10; do
  if grep -q "serving org.freedesktop.Notifications" "$DOSH_LOG/daemon1.log"; then break; fi
  sleep 0.4
done
echo "MARK owners: $(name_owner org.freedesktop.Notifications io.dosh.Shell | tr '\n' ' ')"

echo "MARK capabilities: $("$DOSH_PYTHON" -c '
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
reply = bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
    "org.freedesktop.Notifications", "GetCapabilities", None,
    GLib.VariantType.new("(as)"), Gio.DBusCallFlags.NONE, 4000, None)
print(",".join(reply.unpack()[0]))
')"

echo "MARK info: $("$DOSH_PYTHON" -c '
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
reply = bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
    "org.freedesktop.Notifications", "GetServerInformation", None,
    GLib.VariantType.new("(ssss)"), Gio.DBusCallFlags.NONE, 4000, None)
print("/".join(reply.unpack()))
')"

# A real client: markup, urgency, and a notification that expires.
notify-send -a ptyxis -u critical "build finished" "ninja: <b>ok</b> &amp; done"
sleep 0.4
FIRST=$(dosh_run notify count)
notify-send -a ptyxis "second" "goes away"
sleep 0.3
notify-send -a ptyxis -t 600 "brief" "expires"
echo "MARK after-three: $FIRST $(dosh_run notify count)"

# Pin and dismiss through io.dosh.Shell, which is the centre's own path.
echo "MARK pin: $(dosh_run notify pin 1 >/dev/null 2>&1 && echo ok)"
echo "MARK dismiss: $(dosh_run notify dismiss 2 >/dev/null 2>&1 && echo ok)"

# A second daemon must refuse, naming what holds the name.
dosh_run notifyd >"$DOSH_LOG/daemon2.log" 2>&1
echo "MARK second-exit: $?"

# ... and --replace must take over from dosh itself.  (No `dosh_run` here:
# `timeout` is an external command and cannot call a shell function.)
timeout 6 "$DOSH_PYTHON" -m dosh notifyd --replace --verbose >"$DOSH_LOG/daemon3.log" 2>&1 &
DAEMON3=$!
sleep 1.5

# A short-lived notification, while a daemon is definitely still up: reaping is
# the daemon's job (reads only hide expired notes).
notify-send -a ptyxis -t 300 "ephemeral" "gone in a moment"
sleep 1.5
echo "MARK after-ephemeral: $(dosh_run notify count)"
wait $DAEMON3 2>/dev/null
echo "MARK replace-exit: $?"

# The displaced daemon should notice and stop; bound the wait so a bug here
# fails the test instead of hanging it.
DISPLACED=still-running
for _attempt in 1 2 3 4 5 6 7 8 9 10; do
  if ! kill -0 $DAEMON1 2>/dev/null; then
    wait $DAEMON1 2>/dev/null
    DISPLACED=$?
    break
  fi
  sleep 0.3
done
echo "MARK first-exit: $DISPLACED"

echo "MARK after-expiry: $(dosh_run notify count)"
echo "MARK done"
"""


@unittest.skipUnless(
    have("dbus-run-session") and have("notify-send"),
    "needs dbus-run-session and notify-send",
)
class DaemonIntegrationTests(unittest.TestCase):
    """Everything here happens on a private bus, started for each test class."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(tempfile.mkdtemp(prefix="dosh-daemon-"))
        cls.state = cls.root / "state"
        cls.log = cls.root / "logs"
        cls.log.mkdir()
        environment = {
            "DOSH_REPO": str(ROOT),
            "DOSH_PYTHON": PYTHON,
            "DOSH_STATE_DIR": str(cls.state),
            "DOSH_LOG": str(cls.log),
            "PYTHONPATH": str(ROOT),
        }
        cls.result = subprocess.run(
            ["dbus-run-session", "--", "bash", "-c", SCRIPT],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, **environment},
        )
        cls.marks = {}
        for line in cls.result.stdout.splitlines():
            if line.startswith("MARK "):
                key, _, value = line[len("MARK ") :].partition(": ")
                cls.marks[key] = value
        cls.stored = Store(cls.state / "notifications.json")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.root, ignore_errors=True)

    def transcript(self) -> str:
        return self.result.stdout + self.result.stderr + self.logs()

    def logs(self) -> str:
        return "\n".join(
            (self.log / name).read_text()
            for name in ("daemon1.log", "daemon2.log", "daemon3.log")
            if (self.log / name).exists()
        )

    def test_the_daemon_serves_the_name_and_the_capabilities(self) -> None:
        self.assertIn("done", self.marks, self.transcript())
        self.assertIn("org.freedesktop.Notifications True", self.marks["owners"])
        self.assertIn("io.dosh.Shell True", self.marks["owners"])
        self.assertIn("body", self.marks["capabilities"])
        self.assertIn("persistence", self.marks["capabilities"])
        # `body` is advertised, `body-markup` is not: the store strips markup from
        # everything a client sends, so a server that claimed to render it would be
        # lying to every application that reads the capabilities.
        self.assertNotIn("body-markup", self.marks["capabilities"])
        self.assertTrue(self.marks["info"].startswith("dosh/dosh/"), self.marks["info"])

    def test_notifications_pin_dismiss_and_expire_through_the_daemon(self) -> None:
        self.assertEqual(int(self.marks["after-three"].split()[0]), 1)
        self.assertEqual(int(self.marks["after-three"].split()[1]), 3)
        self.assertEqual(self.marks["pin"], "ok")
        self.assertEqual(self.marks["dismiss"], "ok")
        # Only the pinned one is left visible: "second" was dismissed and the
        # 600ms one is past its time.
        self.assertEqual(int(self.marks["after-ephemeral"]), 1)
        self.assertEqual(int(self.marks["after-expiry"]), 1)
        titles = [(note.summary, note.pinned) for note in self.stored.all()]
        self.assertEqual(titles, [("build finished", True)])

    def test_a_short_lived_notification_is_reaped_by_the_daemon(self) -> None:
        # Reading hides expired notes, so this is what proves the expiry timer
        # actually ran and emitted NotificationClosed.
        self.assertIn("expired 'ephemeral'", (self.log / "daemon3.log").read_text())
        self.assertLess(
            int(self.marks["after-ephemeral"]), int(self.marks["after-three"].split()[1])
        )

    def test_markup_is_stripped_and_urgency_is_kept(self) -> None:
        note = [item for item in self.stored.all() if item.summary == "build finished"][0]
        self.assertEqual(note.body, "ninja: ok & done")
        self.assertEqual(note.urgency, 2)
        self.assertEqual(note.app, "ptyxis")

    def test_a_second_daemon_refuses_and_replace_takes_over(self) -> None:
        self.assertEqual(self.marks["second-exit"], "3")
        self.assertEqual(self.marks["replace-exit"], "124")  # 124 = still running
        self.assertEqual(self.marks["first-exit"], "3")  # displaced, so it stopped
        self.assertIn("already owned by", (self.log / "daemon2.log").read_text())
        self.assertIn(
            "serving org.freedesktop.Notifications", (self.log / "daemon3.log").read_text()
        )

    def test_the_daemon_logs_what_it_accepted(self) -> None:
        first = (self.log / "daemon1.log").read_text()
        self.assertIn("serving org.freedesktop.Notifications", first)
        self.assertIn("build finished", first)
        self.assertIn("went to", first)  # displaced by the --replace daemon

    def test_nothing_traces_back_or_shouts(self) -> None:
        for name in ("daemon1.log", "daemon2.log", "daemon3.log"):
            text = (self.log / name).read_text()
            with self.subTest(log=name):
                self.assertNotIn("Traceback", text)
                self.assertNotIn("GLib-GIO-WARNING", text)
                self.assertNotIn("Gtk-CRITICAL", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


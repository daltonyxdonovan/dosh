"""The lock screen: the swipe arithmetic, and who `dosh lock` calls.

No display here, deliberately.  The surface itself needs a compositor, but the
two things that decide whether the phone opens -- how far a drag travelled and
whether letting go should count -- are pure functions, and `dosh lock`'s choice
between the curtain and ``$DOSH_LOCK_COMMAND`` is one branch in the CLI.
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

from dosh import cli, lockscreen, paths


class SwipeArithmeticTests(unittest.TestCase):
    """`travel` and `should_unlock`: negative is up, and up is what opens."""

    def test_height_zero_is_not_a_division(self) -> None:
        self.assertEqual(lockscreen.travel(-40.0, 0), 0.0)

    def test_dragging_down_travels_nowhere(self) -> None:
        self.assertEqual(lockscreen.travel(300.0, 1000), 0.0)

    def test_travel_is_the_fraction_of_the_surface(self) -> None:
        self.assertAlmostEqual(lockscreen.travel(-250.0, 1000), 0.25)
        self.assertEqual(lockscreen.travel(-5000.0, 1000), 1.0)

    def test_a_short_slow_drag_springs_back(self) -> None:
        self.assertFalse(lockscreen.should_unlock(-40.0, 2400))

    def test_a_long_drag_opens(self) -> None:
        # A fifth of a 2400px panel, and then some.
        self.assertTrue(lockscreen.should_unlock(-520.0, 2400))

    def test_a_short_but_fast_flick_opens(self) -> None:
        self.assertTrue(lockscreen.should_unlock(-60.0, 2400, velocity=-1500.0))

    def test_a_fast_downward_drag_does_not_open(self) -> None:
        self.assertFalse(lockscreen.should_unlock(300.0, 2400, velocity=1500.0))

    def test_exactly_at_the_threshold_opens(self) -> None:
        height = 1000
        offset = -lockscreen.UNLOCK_FRACTION * height
        self.assertTrue(lockscreen.should_unlock(offset, height))

    def test_easing_runs_from_zero_to_one(self) -> None:
        self.assertEqual(lockscreen.ease_out(0.0), 0.0)
        self.assertEqual(lockscreen.ease_out(1.0), 1.0)
        # Clamped outside the range, and fast at the start of it.
        self.assertEqual(lockscreen.ease_out(-1.0), 0.0)
        self.assertEqual(lockscreen.ease_out(2.0), 1.0)
        self.assertGreater(lockscreen.ease_out(0.25), 0.25)


class LockCommandTests(unittest.TestCase):
    """`dosh lock` is dosh's curtain unless the environment says otherwise."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dosh-lock-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.environment = {
            "DOSH_CONFIG_DIR": str(self.root / "config"),
            "DOSH_STATE_DIR": str(self.root / "state"),
            "DOSH_DATA_DIR": str(paths.source_data_dir()),
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent-bus",
            "DOSH_LOCK_COMMAND": "",
        }
        patcher = mock.patch.dict(os.environ, self.environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dosh(self, *arguments: str) -> int:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return cli.main(list(arguments))

    def test_the_curtain_is_the_default(self) -> None:
        with mock.patch.object(lockscreen, "main", return_value=0) as curtain:
            code = self.dosh("lock")
        self.assertEqual(code, 0)
        curtain.assert_called_once()

    def test_the_curtains_result_is_the_exit_status(self) -> None:
        with mock.patch.object(lockscreen, "main", return_value=cli.EXIT_FAIL):
            code = self.dosh("lock")
        self.assertEqual(code, cli.EXIT_FAIL)

    def test_a_session_locker_replaces_the_curtain_entirely(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_LOCK_COMMAND": "swaylock -f"}):
            with mock.patch.object(lockscreen, "main") as curtain:
                with mock.patch.object(cli.backends, "lock") as locker:
                    locker.return_value = cli.backends.State("lock", True, True, "override")
                    code = self.dosh("lock")
        self.assertEqual(code, 0)
        curtain.assert_not_called()
        locker.assert_called_once()

    def test_quiet_is_accepted_for_both_paths(self) -> None:
        with mock.patch.object(lockscreen, "main", return_value=0):
            self.assertEqual(self.dosh("lock", "--quiet"), 0)
        with mock.patch.dict(os.environ, {"DOSH_LOCK_COMMAND": "true"}):
            with mock.patch.object(cli.backends, "lock") as locker:
                locker.return_value = cli.backends.State("lock", True, True, "override")
                self.assertEqual(self.dosh("lock", "--quiet"), 0)

    def test_lock_is_still_a_subcommand_of_the_cli(self) -> None:
        parser = cli.build_parser()
        choices = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001
        self.assertIn("lock", choices)

    def test_status_json_is_unaffected(self) -> None:
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            cli.main(["status", "--json"])
        payload = json.loads(out.getvalue())
        self.assertIn("session", payload)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

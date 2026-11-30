"""The bottom handle: the gesture arithmetic, and that it exists as a command.

No display: `should_go_home` is pure, and the rest is argument wiring.
"""

from __future__ import annotations

import unittest

from dosh import cli, handle


class HandleGestureTests(unittest.TestCase):
    def test_a_tap_does_not_open_the_homescreen(self) -> None:
        self.assertFalse(handle.should_go_home(0.0))

    def test_a_short_slow_drag_stays_put(self) -> None:
        self.assertFalse(handle.should_go_home(-10.0, velocity=-50.0))

    def test_swiping_up_past_the_threshold_goes_home(self) -> None:
        self.assertTrue(handle.should_go_home(-handle.SWIPE_UP))
        self.assertTrue(handle.should_go_home(-120.0))

    def test_a_short_flick_goes_home(self) -> None:
        self.assertTrue(handle.should_go_home(-8.0, velocity=-2000.0))

    def test_dragging_down_does_not_go_home(self) -> None:
        self.assertFalse(handle.should_go_home(40.0, velocity=1200.0))

    def test_the_switcher_needs_a_longer_pull_than_home(self) -> None:
        # One gesture, two distances: past SWIPE_UP is home, past SWITCH_UP is the
        # switcher, and the switcher's threshold is the longer one.
        self.assertGreater(handle.SWITCH_UP, handle.SWIPE_UP)
        self.assertTrue(handle.should_go_home(-handle.SWITCH_UP))
        self.assertFalse(handle.should_open_switcher(-handle.SWIPE_UP))
        self.assertTrue(handle.should_open_switcher(-handle.SWITCH_UP))
        self.assertTrue(handle.should_open_switcher(-400.0))

    def test_the_switcher_needs_upward_travel_only(self) -> None:
        self.assertFalse(handle.should_open_switcher(0.0))
        self.assertFalse(handle.should_open_switcher(400.0))


class SwitcherCommandTests(unittest.TestCase):
    def test_both_new_surfaces_are_real_subcommands(self) -> None:
        parser = cli.build_parser()
        choices = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001
        self.assertIn("switch", choices)
        self.assertIn("windows", choices)

    def test_the_handle_raises_the_switcher_of_the_same_session(self) -> None:
        # The strip spawns `dosh switch`; if the verb is ever renamed, this is the
        # test that noticed -- a gesture that runs a command that does not exist is a
        # dead edge on the screen.
        from unittest import mock

        with mock.patch.object(handle.util, "spawn_dosh") as spawn:
            handle.Handle().open_switcher()
        spawn.assert_called_once_with("switch")

    def test_home_closes_the_switcher_too(self) -> None:
        names = [name for name, _path in cli.PANELS]
        self.assertIn("io.dosh.Switch", names)


class HandleCommandTests(unittest.TestCase):
    def test_the_handle_is_a_real_subcommand(self) -> None:
        parser = cli.build_parser()
        choices = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001
        self.assertIn("handle", choices)

    def test_the_session_starts_it(self) -> None:
        plan = [arguments[0] for arguments in cli.session_children()]
        self.assertIn("handle", plan)

    def test_the_application_id_is_namespaced(self) -> None:
        self.assertEqual(handle.APPLICATION_ID, "io.dosh.Handle")
        self.assertEqual(handle.LAYER_NAMESPACE, "dosh-handle")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

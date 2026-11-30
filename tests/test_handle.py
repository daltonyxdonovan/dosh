"""The gesture edges: that each gesture runs the right verb, and the edges exist.

The arithmetic moved to ``tests/test_gestures.py`` -- it is a *system* of thresholds, not
something one strip owns -- so this file is the surface: which verb a gesture ends in, and
that both back edges are wired.
"""

from __future__ import annotations

import unittest
from unittest import mock

from dosh import cli, gestures, handle


class GestureWiringTests(unittest.TestCase):
    """A gesture that runs a command that does not exist is a dead edge on the screen."""

    def spawn(self, method: str):
        with mock.patch.object(handle.util, "spawn_dosh") as spawned:
            getattr(handle.Handle(), method)()
        return spawned.call_args

    def test_home(self) -> None:
        self.assertEqual(self.spawn("go_home"), mock.call("home"))

    def test_recents(self) -> None:
        self.assertEqual(self.spawn("open_switcher"), mock.call("switch"))

    def test_quick_switch_asks_the_switcher_for_the_last_window(self) -> None:
        # The sideways flick: the switcher's verb, asking for the window you were just in
        # rather than for the grid.
        self.assertEqual(self.spawn("quick_switch"), mock.call("switch", "last"))

    def test_back(self) -> None:
        self.assertEqual(self.spawn("go_back"), mock.call("back"))

    def test_every_verb_the_gestures_run_is_a_real_subcommand(self) -> None:
        parser = cli.build_parser()
        choices = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001
        for verb in ("home", "switch", "back"):
            with self.subTest(verb=verb):
                self.assertIn(verb, choices)


class EdgeTests(unittest.TestCase):
    def test_there_are_two_sides(self) -> None:
        self.assertEqual(tuple(gestures.EDGES), ("left", "right"))

    def test_the_bar_and_the_edges_have_their_own_layer_namespaces(self) -> None:
        # A compositor rule aimed at the bar must not catch the back edges, and vice versa.
        self.assertNotEqual(handle.LAYER_NAMESPACE, handle.EDGE_NAMESPACE)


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


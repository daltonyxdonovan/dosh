"""The drawer's own decisions: the ones that are not GTK.

Two of them are worth testing and both are arithmetic-or-lookup rather than widget
work: how many columns a surface gets, and whether an entry's ``Icon=`` names a file
or a theme icon.  The second is the one that quietly breaks -- ``new_from_icon_name``
on a path draws a missing-image icon and looks like a theme problem.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from dosh import appdrawer, apps


def _app(**overrides) -> apps.App:
    fields = {
        "id": "thing",
        "name": "Thing",
        "exec_line": "thing",
        "icon": "",
        "comment": "",
        "terminal": False,
        "categories": (),
    }
    fields.update(overrides)
    return apps.App(**fields)


class ColumnsTests(unittest.TestCase):
    def test_a_phone_gets_four(self) -> None:
        self.assertEqual(appdrawer.columns_for(412), 4)

    def test_a_wide_surface_gets_more_but_not_unlimited(self) -> None:
        self.assertEqual(appdrawer.columns_for(2000), appdrawer.MAX_COLUMNS)

    def test_a_narrow_surface_keeps_a_usable_minimum(self) -> None:
        self.assertEqual(appdrawer.columns_for(200), appdrawer.MIN_COLUMNS)

    def test_no_width_yet_is_not_zero_columns(self) -> None:
        # get_width() is 0 before the compositor has sized the surface, and a
        # zero-column grid is an invisible drawer.
        self.assertEqual(appdrawer.columns_for(0), appdrawer.MIN_COLUMNS)

    def test_the_bounds_never_break(self) -> None:
        for width in range(0, 3000, 37):
            with self.subTest(width=width):
                columns = appdrawer.columns_for(width)
                self.assertGreaterEqual(columns, appdrawer.MIN_COLUMNS)
                self.assertLessEqual(columns, appdrawer.MAX_COLUMNS)


class IconSpecTests(unittest.TestCase):
    def test_a_theme_name_stays_a_name(self) -> None:
        self.assertEqual(appdrawer.icon_spec(_app(icon="firefox")), ("name", "firefox"))

    def test_an_absolute_path_is_a_file(self) -> None:
        self.assertEqual(
            appdrawer.icon_spec(_app(icon="/usr/share/pixmaps/x.png")),
            ("file", "/usr/share/pixmaps/x.png"),
        )

    def test_no_icon_falls_back_to_a_generic(self) -> None:
        self.assertEqual(appdrawer.icon_spec(_app(icon="")), ("name", appdrawer.FALLBACK_ICON))

    def test_whitespace_is_not_an_icon(self) -> None:
        self.assertEqual(appdrawer.icon_spec(_app(icon="   ")), ("name", appdrawer.FALLBACK_ICON))


class EmptyHintTests(unittest.TestCase):
    def test_it_names_the_directories_it_looked_in(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            with mock.patch.dict(os.environ, {"DOSH_APPS_DIRS": scratch}):
                hint = appdrawer.empty_hint()
                self.assertIn(scratch, hint)
                self.assertIn("applications", hint)


class DrawerIntentsTests(unittest.TestCase):
    """The drawer must be reachable from the CLI the bar and the homescreen call."""

    def test_the_tile_spawns_the_apps_command(self) -> None:
        # The homescreen reaches the drawer through dosh's own command line, so the
        # two names have to agree; this is the seam that would silently rot.
        from dosh import cli

        parser = cli.build_parser()
        args = parser.parse_args(["apps", "open"])
        self.assertEqual(args.command, "apps")
        self.assertEqual(args.action, "open")

    def test_the_bare_command_lists(self) -> None:
        from dosh import cli

        args = cli.build_parser().parse_args(["apps"])
        self.assertTrue(callable(getattr(args, "handler", None)))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

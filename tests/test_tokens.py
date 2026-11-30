"""tokens.py: the shape and motion vocabulary, and the stylesheet staying in it.

The same guard ``test_palette`` puts on colours, put on radii, font sizes and
transition durations.  ``data/gtk/dosh.css`` holds those as literals -- GTK cannot
read a Python dict -- so a test is the only thing that keeps them honest, and it is
what stops a shell accumulating one-off values.
"""

from __future__ import annotations

import re
import unittest
from unittest import mock

from dosh import appearance, paths, tokens

RADIUS = re.compile(r"border-radius:\s*(\d+)px")
FONT_SIZE = re.compile(r"font-size:\s*(\d+)px")
DURATION = re.compile(r"transition:[^;]*?(\d+)ms")
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


def stylesheet() -> str:
    """``data/gtk/dosh.css`` with its comments removed, so only effect is judged."""
    text = paths.data_file("gtk", "dosh.css").read_text(encoding="utf-8")
    return COMMENT.sub("", text)


class ScaleTests(unittest.TestCase):
    def test_every_table_is_filled_with_positive_ints(self) -> None:
        for table in (tokens.RADIUS, tokens.TYPE, tokens.DURATION):
            for name, value in table.items():
                with self.subTest(name=name):
                    self.assertIsInstance(value, int)
                    self.assertGreater(value, 0)

    def test_the_lookups_say_what_they_know(self) -> None:
        self.assertEqual(tokens.radius("card"), tokens.RADIUS["card"])
        self.assertEqual(tokens.duration("normal"), tokens.DURATION["normal"])
        with self.assertRaises(KeyError) as caught:
            tokens.radius("square")
        self.assertIn("capsule", str(caught.exception))

    def test_the_default_easing_is_one_of_the_names(self) -> None:
        self.assertIn(tokens.DEFAULT_EASING, tokens.EASING)

    def test_reduce_motion_turns_every_duration_into_none(self) -> None:
        # "No animation" means a zero-length tween, not a missing tween: the surface
        # still arrives, it just does not travel.
        with mock.patch.object(appearance, "reduce_motion", return_value=False):
            self.assertEqual(tokens.duration("normal"), tokens.DURATION["normal"])
        with mock.patch.object(appearance, "reduce_motion", return_value=True):
            for name in tokens.DURATION:
                with self.subTest(duration=name):
                    self.assertEqual(tokens.duration(name), 0)


class StylesheetDriftTests(unittest.TestCase):
    def test_every_radius_is_in_the_scale(self) -> None:
        found = {int(match) for match in RADIUS.findall(stylesheet())}
        self.assertTrue(found)
        for value in found:
            with self.subTest(radius=value):
                self.assertIn(value, tokens.radii)

    def test_every_font_size_is_on_the_type_scale(self) -> None:
        found = {int(match) for match in FONT_SIZE.findall(stylesheet())}
        self.assertTrue(found)
        for value in found:
            with self.subTest(size=value):
                self.assertIn(value, tokens.type_sizes)

    def test_every_transition_duration_is_a_token(self) -> None:
        found = {int(match) for match in DURATION.findall(stylesheet())}
        self.assertTrue(found, "the stylesheet has no transitions at all?")
        for value in found:
            with self.subTest(duration=value):
                self.assertIn(value, tokens.durations_ms)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

"""panel.py: the pure parts -- the metadata line, and the dismiss arithmetic.

The centre needs a compositor; the two things it decides without one are a function
(the small grey line under a card) and a gesture threshold, and those are here.
"""

from __future__ import annotations

import unittest

from dosh import panel
from dosh.store import Note


class MetaLineTests(unittest.TestCase):
    def test_it_names_the_app_and_the_age(self) -> None:
        note = Note(id=1, app="ptyxis", summary="done", created=1000.0)
        line = panel.meta_line(note, now=1120.0)  # two minutes later
        self.assertIn("ptyxis", line)
        self.assertIn("2m", line)

    def test_a_pinned_note_says_so(self) -> None:
        note = Note(id=1, app="a", summary="s", pinned=True)
        self.assertIn("pinned", panel.meta_line(note))

    def test_an_urgent_note_says_so(self) -> None:
        note = Note(id=1, app="a", summary="s", urgency=2)
        self.assertIn("urgent", panel.meta_line(note))

    def test_a_note_with_no_app_and_no_age_is_an_empty_line(self) -> None:
        # `created=0` is the "no timestamp" sentinel `relative_time` renders as "".
        self.assertEqual(panel.meta_line(Note(id=1, created=0.0)), "")


class DismissTests(unittest.TestCase):
    def test_a_short_drag_springs_back(self) -> None:
        self.assertFalse(panel.should_dismiss(20.0))
        self.assertFalse(panel.should_dismiss(0.0))

    def test_a_long_drag_dismisses(self) -> None:
        self.assertTrue(panel.should_dismiss(float(panel.DISMISS_TRAVEL)))
        self.assertTrue(panel.should_dismiss(400.0))

    def test_a_quick_flick_dismisses(self) -> None:
        self.assertTrue(panel.should_dismiss(10.0, velocity=1500.0))

    def test_an_upward_drag_never_dismisses(self) -> None:
        self.assertFalse(panel.should_dismiss(-1.0))
        self.assertFalse(panel.should_dismiss(-200.0, velocity=-1500.0))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

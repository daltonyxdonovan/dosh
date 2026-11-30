"""switcher.py: the pure parts -- what a card says, and how many fit.

The surface needs a compositor; the two decisions it makes without one -- how a window
is named on a card, and how many cards a width holds -- are plain functions, and these
are their tests.  Importing the module needs GTK; the arithmetic needs nothing.
"""

from __future__ import annotations

import unittest

from dosh import focus, switcher


class WindowLabelTests(unittest.TestCase):
    def test_the_title_leads_and_the_app_follows(self) -> None:
        window = focus.Window("0x1", "org.gnome.Ptyxis", "daltonyx@shiba: ~", 1)
        self.assertEqual(
            switcher.window_label(window), ("daltonyx@shiba: ~", "org.gnome.Ptyxis")
        )

    def test_an_untitled_window_falls_back_to_its_class(self) -> None:
        # Two terminals are the same class and different titles; one terminal with no
        # title yet must still be pickable, so the name falls back rather than blanking.
        self.assertEqual(switcher.window_label(focus.Window("0x1", "Foot")), ("Foot", "Foot"))

    def test_a_window_with_nothing_at_all_is_still_named(self) -> None:
        self.assertEqual(switcher.window_label(focus.Window("0x1", "")), ("Window", ""))

    def test_whitespace_is_not_a_title(self) -> None:
        window = focus.Window("0x1", "Foot", "   ")
        self.assertEqual(switcher.window_label(window)[0], "Foot")


class ColumnsTests(unittest.TestCase):
    def test_a_phone_width_gets_two_cards(self) -> None:
        # ~412 logical px over a 168px card: two fit, and the third has no room.
        self.assertEqual(switcher.columns_for(412), 2)

    def test_it_never_goes_below_one(self) -> None:
        self.assertEqual(switcher.columns_for(0), switcher.MIN_COLUMNS)
        self.assertEqual(switcher.columns_for(-100), switcher.MIN_COLUMNS)

    def test_it_never_exceeds_the_cap(self) -> None:
        self.assertLessEqual(switcher.columns_for(4000), switcher.MAX_COLUMNS)

    def test_wider_surfaces_get_more_cards(self) -> None:
        self.assertGreater(switcher.columns_for(1200), switcher.columns_for(412))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

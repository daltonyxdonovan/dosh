"""switcher.py: the pure parts -- what a card says, and how many fit.

The surface needs a compositor; the two decisions it makes without one -- how a window
is named on a card, and how many cards a width holds -- are plain functions, and these
are their tests.  Importing the module needs GTK; the arithmetic needs nothing.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from dosh import focus, switcher  # noqa: E402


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


class PreviewFrameTests(unittest.TestCase):
    def test_a_missing_file_is_no_frame(self) -> None:
        # `Gtk.Picture` reads its path when it draws, so a preview cleared underneath it
        # would be an empty rectangle in the grid; checking first means a card without a
        # picture is the card without a picture.
        with tempfile.TemporaryDirectory() as scratch:
            self.assertIsNone(switcher.preview_frame(str(Path(scratch) / "gone.png")))

    def test_an_existing_file_is_a_picture_of_the_card_s_size(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "shot.png"
            path.write_bytes(b"not decoded until it is drawn")
            frame = switcher.preview_frame(str(path))
        self.assertIsNotNone(frame)
        self.assertEqual(frame.get_size_request(), switcher.PREVIEW_SIZE)
        self.assertTrue(frame.has_css_class("switch-card-preview"))


class CardTests(unittest.TestCase):
    def window(self) -> focus.Window:
        return focus.Window("0xaaa", "org.gnome.Ptyxis", "daltonyx@shiba: ~", 1)

    def build(self, **kwargs) -> object:
        return switcher.card(
            self.window(),
            on_pick=lambda _window: None,
            on_kill=lambda _window: None,
            **kwargs,
        )

    def test_a_card_with_a_preview_leads_with_the_picture(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "shot.png"
            path.write_bytes(b"x")
            box = self.build(preview=str(path))
        self.assertIsInstance(box.get_first_child(), Gtk.Picture)

    def test_a_card_with_a_dead_preview_is_the_card_it_always_was(self) -> None:
        box = self.build(preview="/nonexistent/preview.png")
        self.assertNotIsInstance(box.get_first_child(), Gtk.Picture)
        self.assertTrue(box.has_css_class("switch-card"))

    def test_a_card_with_no_preview_at_all_is_the_same(self) -> None:
        box = self.build()
        self.assertNotIsInstance(box.get_first_child(), Gtk.Picture)
        self.assertTrue(box.has_css_class("switch-card"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


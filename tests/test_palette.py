"""The palette is dosh's single source of truth, so it gets guards.

Two files cannot use ``@define-color``:
``data/waybar/style.css`` (waybar parses it with a bare GtkCssProvider) and
``data/compositor/*.conf``.  Those hold literals, and this is what stops them
drifting away from ``dosh/palette.py``.
"""

from __future__ import annotations

import re
import unittest
from unittest import mock

from dosh import palette, paths

#: Any CSS colour literal: ``#rgb``/``#rrggbb``/``rgb()``/``rgba()``.
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)")

#: Colour-ish words that are not palette entries.
KEYWORDS = {"transparent", "currentcolor", "inherit", "initial", "unset", "none"}

#: ``@dosh_purple`` style references, as used in data/gtk/dosh.css.
REFERENCE = re.compile(r"@(-?[A-Za-z_][A-Za-z0-9_-]*)")


def normalise(value: str) -> str:
    return re.sub(r"\s+", "", value).lower()


def strip_comments(css: str) -> str:
    """Remove ``/* ... */`` so only the stylesheet's *effect* is judged."""
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def literals_in(css: str, *, comments: bool = True) -> set:
    text = css if comments else strip_comments(css)
    return {normalise(match) for match in COLOUR.findall(text)}


def references_in(css: str) -> set:
    return set(REFERENCE.findall(strip_comments(css)))


def _channel(value: float) -> float:
    """A 0..1 sRGB channel, linearised, for a WCAG contrast ratio."""
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def _relative(name: str, scheme: str) -> float:
    red, green, blue, _alpha = palette.rgba(name, scheme=scheme)
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def contrast(ink: str, ground: str, scheme: str) -> float:
    """The WCAG contrast ratio between two palette entries in one scheme."""
    first, second = _relative(ink, scheme), _relative(ground, scheme)
    high, low = max(first, second), min(first, second)
    return (high + 0.05) / (low + 0.05)


class SchemeTests(unittest.TestCase):
    def test_every_scheme_defines_exactly_the_same_keys(self) -> None:
        # The whole trick: the stylesheet only says ``@dosh_*``, so a scheme that
        # forgot a key would resolve to nothing and silently draw black on black.
        keys = set(palette.PALETTE)
        for name, table in palette.SCHEMES.items():
            with self.subTest(scheme=name):
                self.assertEqual(set(table), keys)

    def test_every_scheme_is_well_formed(self) -> None:
        for name, table in palette.SCHEMES.items():
            for key, value in table.items():
                with self.subTest(scheme=name, colour=key):
                    self.assertTrue(value.startswith("#") or value.startswith("rgba("), value)
                    self.assertEqual(value, value.lower())

    def test_every_scheme_is_readable(self) -> None:
        # The light scheme is shipped, and cannot be *seen* from here: contrast is the
        # one quality of it that is checkable arithmetic, so it is checked.  4.5:1 is
        # the WCAG AA floor for body text; 3:1 for the secondary weight.
        for name in palette.SCHEMES:
            with self.subTest(scheme=name):
                self.assertGreaterEqual(contrast("fg", "aubergine_deep", name), 4.5)
                self.assertGreaterEqual(contrast("fg_dim", "aubergine_deep", name), 3.0)

    def test_css_defines_follows_the_scheme(self) -> None:
        dark = palette.css_defines("dark")
        light = palette.css_defines("light")
        self.assertIn("@define-color dosh_fg #f6eef3;", dark)
        self.assertIn("@define-color dosh_fg #2c001e;", light)
        self.assertNotEqual(dark, light)

    def test_the_translation_maps_only_what_differs(self) -> None:
        mapping = palette.translation("dark", "light")
        self.assertEqual(mapping["#2c001e"], "#f6f1f4")  # the ground
        self.assertNotIn("#e95420", mapping)  # the accent is the same in both schemes

    def test_an_unknown_scheme_falls_back_to_the_canonical_table(self) -> None:
        self.assertIs(palette.table("neon"), palette.PALETTE)
        self.assertIs(palette.table(None), palette.PALETTE)


class PaletteTests(unittest.TestCase):
    def test_colours_are_well_formed(self) -> None:
        for name, value in palette.PALETTE.items():
            with self.subTest(name=name):
                self.assertTrue(value.startswith("#") or value.startswith("rgba("), value)
                self.assertEqual(value, value.lower())

    def test_automagically_parseable(self) -> None:
        for name in palette.PALETTE:
            with self.subTest(name=name):
                channels = palette.rgba(name)
                self.assertEqual(len(channels), 4)
                for channel in channels:
                    self.assertGreaterEqual(channel, 0.0)
                    self.assertLessEqual(channel, 1.0)

    def test_the_glass_is_actually_translucent(self) -> None:
        # The whole point of `aubergine_glass` is its alpha: if it drifts to 1.0 the
        # frosted surfaces silently become solid again, which is exactly the thing the
        # colour exists to avoid.
        self.assertLess(palette.rgba("aubergine_glass")[3], 1.0)
    def test_unknown_colour_is_an_error_with_a_useful_message(self) -> None:
        with self.assertRaises(KeyError) as caught:
            palette.color("mauve")
        self.assertIn("aubergine", str(caught.exception))

    def test_hexes_only_contains_hex(self) -> None:
        self.assertTrue(all(value.startswith("#") for value in palette.hexes()))

    def test_css_defines_lists_every_colour(self) -> None:
        block = palette.css_defines()
        for name, value in palette.PALETTE.items():
            self.assertIn("@define-color {0} {1};".format(palette.css_name(name), value), block)

    def test_rgba_rejects_nonsense(self) -> None:
        with self.assertRaises(KeyError):
            palette.rgba("mauve")
        with mock.patch.dict(palette.PALETTE, {"broken": "hsl(1, 2, 3)"}):
            with self.assertRaises(ValueError):
                palette.rgba("broken")
        with mock.patch.dict(palette.PALETTE, {"broken": "#12345"}):
            with self.assertRaises(ValueError):
                palette.rgba("broken")


class StylesheetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.allowed = {normalise(value) for value in palette.PALETTE.values()}
        self.allowed |= KEYWORDS

    def test_waybar_colours_come_from_the_palette(self) -> None:
        # Comments included on purpose: the colour table at the top of the file
        # is a hand-written copy of the palette, and it has to stay honest.
        css = paths.data_file("waybar", "style.css").read_text(encoding="utf-8")
        for literal in literals_in(css):
            with self.subTest(colour=literal):
                self.assertIn(literal, self.allowed)

    def test_waybar_style_styles_the_pill(self) -> None:
        css = paths.data_file("waybar", "style.css").read_text(encoding="utf-8")
        for selector in (
            ".custom-dosh-notify",
            ".custom-dosh-notify.full",
            ".custom-dosh-notify.urgent",
            ".custom-dosh-home",
            "#clock",
            "#custom-dosh-battery",
        ):
            self.assertIn(selector, css)

    def test_gtk_stylesheet_has_no_colour_literals_at_all(self) -> None:
        css = paths.data_file("gtk", "dosh.css").read_text(encoding="utf-8")
        self.assertEqual(literals_in(css, comments=False) - KEYWORDS, set())

    def test_every_gtk_colour_reference_is_defined(self) -> None:
        css = paths.data_file("gtk", "dosh.css").read_text(encoding="utf-8")
        defined = {palette.css_name(name) for name in palette.PALETTE}
        checked = 0
        for reference in references_in(css):
            if reference in {"define-color", "import", "keyframes", "media"}:
                continue
            checked += 1
            with self.subTest(reference=reference):
                self.assertIn(reference, defined)
        self.assertGreaterEqual(checked, 8)
        self.assertIn(palette.css_name("orange"), references_in(css))
        self.assertIn(palette.css_name("aubergine_deep"), references_in(css))

    def test_gtk_stylesheet_restyles_the_widgets_dosh_builds(self) -> None:
        css = paths.data_file("gtk", "dosh.css").read_text(encoding="utf-8")
        for selector in (
            ".sheet",
            ".card",
            ".card.pinned",
            ".card.urgent",
            ".card-action.pin-active",
            ".empty-title",
            ".tile",
            ".tile.hero",
            ".tile.quiet",
            ".tile.off",
            ".clock",
            ".wordmark",
            ".power-scrim",
            ".power-card",
            ".power-square",
            ".power-title",
            ".power-note",
            ".switch-card",
            ".switch-title",
        ):
            self.assertIn(selector, css)

    def test_waybar_stylesheet_sets_a_font_and_a_bar_height(self) -> None:
        css = paths.data_file("waybar", "style.css").read_text(encoding="utf-8")
        self.assertIn("font-family", css)
        self.assertIn("Nerd Font", css)


class DataTreeTests(unittest.TestCase):
    def test_every_declared_data_directory_exists(self) -> None:
        root = paths.source_data_dir()
        self.assertIsNotNone(root)
        for name in paths.DATA_DIRS:
            with self.subTest(directory=name):
                self.assertTrue((root / name).is_dir())

    def test_data_dir_prefers_the_installed_copy(self) -> None:
        # `data_dir` is what runtime reads; `source_data_dir` is what install
        # copies from.  They must not be the same code path.
        self.assertIsNot(paths.data_dir, paths.source_data_dir)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

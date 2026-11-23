"""theme.py's own decisions: the two things that are not GTK calls.

Both exist because of the same bug.  Layer shell spells its third keyboard mode
`on-demand` in its documentation and `ON_DEMAND` in the GObject enum, so upper-casing
the documented spelling produced `ON-DEMAND`, `getattr` raised AttributeError, and the
exception landed inside `GApplication.do_activate` -- where the only symptom was a
settings panel that never appeared.  A pure function can be tested; a traceback inside
an activate handler cannot.
"""

from __future__ import annotations

import unittest

from dosh import theme


class FakeEnum:
    """Stand-in for a layer-shell enum: only the members the real one has."""

    NONE = "none"
    EXCLUSIVE = "exclusive"
    ON_DEMAND = "on-demand"
    TOP = "top"
    OVERLAY = "overlay"


class LayerEnumTests(unittest.TestCase):
    def test_a_plain_name_maps(self) -> None:
        self.assertEqual(theme.layer_enum(FakeEnum, "none"), "none")
        self.assertEqual(theme.layer_enum(FakeEnum, "overlay"), "overlay")

    def test_a_hyphenated_name_maps(self) -> None:
        # The documented spelling of the keyboard mode, and the one that broke.
        self.assertEqual(theme.layer_enum(FakeEnum, "on-demand"), "on-demand")

    def test_it_tolerates_case_and_padding(self) -> None:
        self.assertEqual(theme.layer_enum(FakeEnum, "  On-Demand "), "on-demand")

    def test_it_still_raises_for_a_name_that_does_not_exist(self) -> None:
        # Normalising must not turn a typo into a silently wrong mode.
        with self.assertRaises(AttributeError):
            theme.layer_enum(FakeEnum, "not-a-mode")

    def test_the_surfaces_dosh_actually_asks_for_all_exist(self) -> None:
        # Every spelling configure_layer is called with in this codebase.
        for name in ("none", "exclusive", "on-demand"):
            with self.subTest(name=name):
                self.assertIsInstance(theme.layer_enum(FakeEnum, name), str)
        for name in ("top", "overlay"):
            with self.subTest(name=name):
                self.assertIsInstance(theme.layer_enum(FakeEnum, name), str)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

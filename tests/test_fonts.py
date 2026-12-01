"""fonts.py: the fontconfig questions, and the two answers that are not the same.

No fontconfig needed: the probe is a runner, so "is a nerd font installed" and "can anything
draw U+25AE" are pinned against exact ``fc-list`` invocations with no fonts on the machine at
all.
"""

from __future__ import annotations

import subprocess
import unittest

from dosh import fonts


def answered(stdout: str, *, returncode: int = 0):
    """A runner that always answers the same way, recording what it was asked."""

    class Runner:
        def __init__(self) -> None:
            self.calls = []

        def __call__(self, argv, timeout=None, **_kwargs):
            self.calls.append(list(argv))
            return subprocess.CompletedProcess(list(argv), returncode, stdout, "")

    return Runner()


class NerdFontTests(unittest.TestCase):
    def test_a_patched_family_is_found_by_name(self) -> None:
        runner = answered("FiraCode Nerd Font,DejaVu Sans\n")
        self.assertTrue(fonts.has_nerd_font(run=runner))
        self.assertEqual(runner.calls, [["fc-list", ":family"]])

    def test_a_plain_machine_is_not(self) -> None:
        self.assertFalse(fonts.has_nerd_font(run=answered("Ubuntu,DejaVu Sans\n")))

    def test_it_is_case_insensitive(self) -> None:
        # fontconfig prints whatever the font's author typed.
        self.assertTrue(fonts.has_nerd_font(run=answered("JetBrainsMono NERD FONT\n")))

    def test_fontconfig_missing_is_not_a_crash(self) -> None:
        self.assertFalse(fonts.has_nerd_font(run=answered("", returncode=127)))


class GlyphTests(unittest.TestCase):
    def test_a_codepoint_is_asked_for_in_hex(self) -> None:
        runner = answered("DejaVu Sans\n")
        self.assertTrue(fonts.has_glyph(0x25AE, run=runner))
        self.assertEqual(runner.calls, [["fc-list", ":charset=25ae", "family"]])

    def test_no_font_has_it_is_false(self) -> None:
        self.assertFalse(fonts.has_glyph(0x25AE, run=answered("")))

    def test_a_query_that_fails_is_false(self) -> None:
        self.assertFalse(fonts.has_glyph(0x2588, run=answered("x", returncode=1)))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

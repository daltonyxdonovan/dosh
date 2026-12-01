"""What a font can actually draw, asked of fontconfig rather than assumed.

dosh draws with codepoints a phone may not have -- the pill's bell, the bar's keyboard
button, the battery's icon ladder -- and a missing glyph is a tofu box, which is the one
thing a shell must never put in front of its owner.  So the questions are *asked*:
fontconfig knows which installed font carries which codepoint, and ``fc-list`` is how to
ask it.

Two questions, and they are genuinely different:

* :func:`has_nerd_font` -- is a patched font installed at all?  That is a fact about a
  *family name*, and it is what decides whether the battery may use its icon ladder.
* :func:`has_glyph` -- can *some* font draw this one codepoint?  That is a fact about a
  *charset*, and it is what decides between solid cells, block elements, and plain ASCII.

Nothing here imports gi: a font is a system fact, not a display one, and this stays
testable with a fake runner.
"""

from __future__ import annotations

from typing import Any, List, Optional

from dosh import util

#: What a patched font calls itself.  Lower-cased once, because fontconfig's output is
#: whatever the font's author typed.
NERD = "nerd font"

#: fontconfig is local and answers in milliseconds; bounded anyway, so a wedged font cache
#: cannot hold up a bar that is starting.
TIMEOUT = 8.0


def _ask(arguments: List[str], *, run: Any = None) -> str:
    """One ``fc-list`` query, or ``""`` when fontconfig is not there to answer."""
    result = (run or util.run)(["fc-list"] + list(arguments), timeout=TIMEOUT)
    if getattr(result, "returncode", 1) != 0:
        return ""
    return result.stdout or ""


def has_nerd_font(*, run: Any = None) -> bool:
    """Whether a patched (Nerd) font is installed, by family name."""
    return NERD in _ask([":family"], run=run).lower()


def has_glyph(codepoint: int, *, run: Any = None) -> bool:
    """Whether any installed font carries ``codepoint``, e.g. ``has_glyph(0x25AE)``."""
    query = ":charset={0:x}".format(int(codepoint))
    return bool(_ask([query, "family"], run=run).strip())

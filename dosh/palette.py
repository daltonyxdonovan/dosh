"""The dosh palette.

dosh is purple because Ubuntu is purple.  This module is the only place a colour
literal may live:

* GTK is handed :func:`css_defines` at runtime and the stylesheet only ever
  refers to ``@dosh_*`` names,
* ``data/waybar/style.css`` cannot use ``@define-color`` (waybar parses it with
  a bare GtkCssProvider and no dosh preamble), so it holds literals — and
  ``tests/test_palette.py`` fails the build if it grows a hex colour that is not
  in here, or if the two ever disagree.

Keep the set small.  A phone shell that is "so very ugly" got that way by
accumulating colours.
"""

from __future__ import annotations

from typing import Dict, FrozenSet

#: Canonical Ubuntu aubergine and the handful of neighbours dosh uses.
PALETTE: Dict[str, str] = {
    # Surfaces, darkest first.
    "aubergine_deep": "#2c001e",  # Ubuntu's deep purple: sheet and bar ground
    "aubergine_mid": "#4a1136",  # raised surface: cards, tiles
    "aubergine": "#772953",  # Ubuntu purple proper: the pill, hero accents
    "aubergine_soft": "#5e2750",  # quiet purple, secondary fills
    "plum": "#8d4c78",  # hairline borders, focus
    # The single accent.
    "orange": "#e95420",  # Ubuntu orange: badge, live/on state, warnings
    "orange_soft": "#f0876a",  # accent on hover/press
    # Text.
    "fg": "#f6eef3",
    "fg_dim": "#c2a3b6",
    "fg_faint": "#8d7183",
    # The one shadow dosh uses, for the centre's sheet.
    "shadow": "rgba(0, 0, 0, 0.55)",
    # Frosted glass, for the surfaces that sit *over* something: the notification
    # centre and the power card.  High alpha on purpose -- a phone in daylight is where
    # translucency usually loses -- so it is mostly there to give the compositor's blur
    # something to work with.  That blur exists only if the session opted into
    # data/compositor/hyprland-look.conf; without it this is a very slightly soft
    # ground, and it still reads.
    "aubergine_glass": "rgba(44, 0, 30, 0.92)",
}

#: Prefix used for the GTK ``@define-color`` names.
CSS_PREFIX = "dosh_"


def color(name: str) -> str:
    """The value of a palette entry, e.g. ``color("orange")``."""
    try:
        return PALETTE[name]
    except KeyError:
        raise KeyError(
            "unknown palette colour {0!r}; known: {1}".format(
                name, ", ".join(sorted(PALETTE))
            )
        ) from None


def css_name(name: str) -> str:
    """The ``@define-color`` name for a palette entry."""
    return CSS_PREFIX + name


def hexes(*, opaque_only: bool = True) -> FrozenSet[str]:
    """Every hex literal in the palette (lowercase).

    ``opaque_only`` drops ``rgba()`` entries, which cannot appear in a place that
    wants a bare colour (Pango markup, for instance).
    """
    values = (value for value in PALETTE.values() if value.startswith("#"))
    return frozenset(value.lower() for value in values)


def rgba(name: str) -> str:
    """A palette entry as an ``(r, g, b, a)`` tuple, for Cairo/Pango.

    Accepts ``#rrggbb`` and ``rgba(r, g, b, a)`` because both shapes live in the
    palette above.
    """
    value = color(name).strip()
    if value.startswith("#"):
        raw = value[1:]
        if len(raw) == 3:
            raw = "".join(char * 2 for char in raw)
        if len(raw) != 6:
            raise ValueError("not a hex colour: {0!r}".format(value))
        red, green, blue = (int(raw[index : index + 2], 16) / 255.0 for index in (0, 2, 4))
        return (red, green, blue, 1.0)
    if value.startswith("rgba(") and value.endswith(")"):
        parts = [part.strip() for part in value[5:-1].split(",")]
        if len(parts) != 4:
            raise ValueError("not an rgba colour: {0!r}".format(value))
        return (
            int(parts[0]) / 255.0,
            int(parts[1]) / 255.0,
            int(parts[2]) / 255.0,
            float(parts[3]),
        )
    raise ValueError("unsupported colour shape: {0!r}".format(value))


def css_defines() -> str:
    """The ``@define-color`` preamble injected ahead of every GTK stylesheet."""
    lines = ["/* generated from dosh/palette.py - edit there, not here */"]
    for name in sorted(PALETTE):
        lines.append("@define-color {0} {1};".format(css_name(name), PALETTE[name]))
    return "\n".join(lines) + "\n"

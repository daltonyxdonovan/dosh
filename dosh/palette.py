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

#: The light scheme.  The *same keys*, which is the whole point: every ``@dosh_*``
#: reference in ``data/gtk/dosh.css`` resolves to whatever this table says, so a scheme
#: change is a table change and not a stylesheet change.  The names read oddly on white
#: (``aubergine_deep`` is the pale ground) and they are kept anyway -- the keys are the
#: API, and renaming them per scheme would be two vocabularies to keep in step.
#:
#: The accent does not change: Ubuntu orange is Ubuntu orange in either mode.  What
#: changes is the ink, the ground, and the hairlines -- and `orange_soft`, which has to
#: be *darker* here because it is used for text on a light ground rather than on a dark
#: one.
LIGHT: Dict[str, str] = {
    "aubergine_deep": "#f6f1f4",  # the ground: near-white, with a mauve cast
    "aubergine_mid": "#ffffff",  # raised surface: cards, tiles
    "aubergine": "#772953",  # Ubuntu purple proper -- white text sits on it, so it stays
    "aubergine_soft": "#eadfe6",  # quiet fill, hover
    "plum": "#d5c2cf",  # hairlines, focus
    "orange": "#e95420",  # the accent, unchanged: it belongs to Ubuntu, not to a mode
    "orange_soft": "#c9430f",  # the accent where it must be read *on white*
    "fg": "#2c001e",  # deep aubergine as the ink
    "fg_dim": "#6a3b57",
    "fg_faint": "#8d7183",
    "shadow": "rgba(44, 0, 30, 0.18)",
    "aubergine_glass": "rgba(246, 241, 244, 0.92)",
}

#: The schemes, by the names :mod:`dosh.appearance` stores.
SCHEMES: Dict[str, Dict[str, str]] = {"dark": PALETTE, "light": LIGHT}

#: Prefix used for the GTK ``@define-color`` names.
CSS_PREFIX = "dosh_"


def table(scheme: Optional[str] = None) -> Dict[str, str]:
    """The colour table for a scheme, or the canonical one when not told otherwise."""
    return SCHEMES.get(str(scheme or "").strip().lower(), PALETTE)


def color(name: str, *, scheme: Optional[str] = None) -> str:
    """The value of a palette entry, e.g. ``color("orange")``."""
    chosen = table(scheme)
    try:
        return chosen[name]
    except KeyError:
        raise KeyError(
            "unknown palette colour {0!r}; known: {1}".format(
                name, ", ".join(sorted(chosen))
            )
        ) from None


def css_name(name: str) -> str:
    """The ``@define-color`` name for a palette entry."""
    return CSS_PREFIX + name


def hexes(*, scheme: Optional[str] = None) -> FrozenSet[str]:
    """Every hex literal in a scheme (lowercase).

    ``rgba()`` entries are dropped, which cannot appear in a place that wants a bare
    colour (Pango markup, for instance).
    """
    values = (value for value in table(scheme).values() if value.startswith("#"))
    return frozenset(value.lower() for value in values)


def rgba(name: str, *, scheme: Optional[str] = None) -> str:
    """A palette entry as an ``(r, g, b, a)`` tuple, for Cairo/Pango.

    Accepts ``#rrggbb`` and ``rgba(r, g, b, a)`` because both shapes live in the tables
    above -- and the tuple's alpha is what the one translucent entry is *for*.
    """
    value = color(name, scheme=scheme).strip()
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


def css_defines(scheme: Optional[str] = None) -> str:
    """The ``@define-color`` preamble injected ahead of every GTK stylesheet.

    Handed the scheme in force, this is the whole of the theming: the stylesheet only
    ever says ``@dosh_fg``, so a different table is a different look with no CSS change
    at all.
    """
    chosen = table(scheme)
    lines = ["/* generated from dosh/palette.py - edit there, not here */"]
    for name in sorted(chosen):
        lines.append("@define-color {0} {1};".format(css_name(name), chosen[name]))
    return "\n".join(lines) + "\n"


def translation(from_scheme: str = "dark", to_scheme: Optional[str] = None) -> Dict[str, str]:
    """A literal-for-literal map between two schemes.

    For the one stylesheet that cannot use ``@define-color``: ``data/waybar/style.css``
    is parsed by waybar with a bare ``GtkCssProvider`` and holds the colours literally,
    so :func:`dosh.bar.style_text` rewrites it.  Built by *key*, so a colour that is the
    same in both schemes simply is not in the map -- and a scheme that forgot a key
    leaves the other one's value alone rather than blanking it.
    """
    source = table(from_scheme)
    target = table(to_scheme)
    return {
        source[name]: target[name]
        for name in source
        if name in target and source[name] != target[name]
    }

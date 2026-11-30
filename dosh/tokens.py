"""The numbers that make dosh look like one thing.

``palette.py`` holds every *colour*; this holds every *shape* and *motion* value, for
the same reason: a shell that accumulates one-off radii, one-off font sizes and
one-off durations is a shell that reads as several apps stapled together.  The values
here are not invented -- they are the ones ``data/gtk/dosh.css`` already uses, gathered
up and named, and ``tests/test_tokens.py`` fails the build if the stylesheet grows a
radius, a font size or a transition duration that is not in these tables.

Three tables, and one rule for each:

* :data:`RADIUS` -- corners, by role.  ``capsule`` (999) is every round-ended thing;
  ``tile`` is bigger than ``card`` on purpose (a tile is a thing you press); ``sheet``
  is the notification centre's bottom corners and nothing else.
* :data:`TYPE` -- the type scale.  Eleven steps, and every one is a size already on
  screen.  A phone has no room for a size that exists once.
* :data:`DURATION` / :data:`EASING` -- motion.  Durations in milliseconds, easing names
  resolved by :func:`dosh.anim.easing`.  A UI where one thing moves in 90ms and the
  next in 400ms feels broken; this is where that is fixed.

Nothing here imports gi: these are plain dictionaries, so they are importable from the
CSS-drift test, from :mod:`dosh.anim`, and from anywhere else, with or without GTK.
"""

from __future__ import annotations

from typing import Dict, Tuple

from dosh import appearance

#: Corner radii, in logical pixels, by the thing they belong to.  ``capsule`` is not a
#: real radius -- it is "round the ends", and 999 is the idiom for it.
RADIUS: Dict[str, int] = {
    "hairline": 3,  # the bottom handle's pill: a sliver, not a shape
    "control": 10,  # a text field, a sheet button
    "row": 12,  # a settings row
    "card": 18,  # a notification card, an app tile, a settings section
    "tile": 20,  # a homescreen tile, a power square -- pressed more than read
    "panel": 28,  # the power card: the one dialog-shaped surface
    "sheet": 48,  # the notification centre's bottom corners
    "capsule": 999,  # anything round-ended
}

#: The type scale, in logical pixels.  Named by size, not by role, because the same
#: size serves several roles and a role name would lie half the time.
TYPE: Dict[str, int] = {
    "micro": 10,
    "caption": 11,
    "small": 12,
    "body": 13,
    "medium": 14,
    "large": 15,
    "heading": 16,
    "subtitle": 18,
    "title": 22,
    "gauge": 66,
    "clock": 84,
}

#: How long things take, in milliseconds.  The gaps are small on purpose: on a phone,
#: anything past ~300ms is a wait, and anything under ~90ms is not seen as motion.
DURATION: Dict[str, int] = {
    "instant": 90,  # a press acknowledgement
    "fast": 140,  # a small thing appearing
    "quick": 180,  # a page sliding (the settings stack)
    "normal": 220,  # the default: a surface arriving or leaving
    "slow": 320,  # a full-surface move (the curtain, the drawer)
}

#: The easing names :func:`dosh.anim.easing` knows.  A tuple, not a dict: the curves
#: themselves live in :mod:`dosh.anim`, and this is only the list of names that are
#: allowed -- so a caller cannot quietly invent a fifth.
EASING: Tuple[str, ...] = ("linear", "out_cubic", "out_quint", "in_out_cubic", "out_back")

#: The easing dosh reaches for when it is not told otherwise.
DEFAULT_EASING = "out_cubic"


def radius(name: str) -> int:
    """A radius by role, e.g. ``radius("card")``."""
    return _lookup(RADIUS, name, "radius")


def duration(name: str) -> int:
    """A duration in milliseconds, e.g. ``duration("normal")``.

    Zero when the owner has asked for less motion (``dosh.appearance``).  That is the
    honest meaning of "no animation": a zero-length tween lands on its first frame, so
    the surface still *arrives* -- it just does not travel, which is what someone who
    asked for less motion wants to stop seeing.
    """
    value = _lookup(DURATION, name, "duration")
    return 0 if appearance.reduce_motion() else value


def _lookup(table: Dict[str, int], name: str, kind: str) -> int:
    try:
        return table[name]
    except KeyError:
        raise KeyError(
            "unknown {0} {1!r}; known: {2}".format(kind, name, ", ".join(sorted(table)))
        ) from None


#: Every value in :data:`RADIUS`, for the stylesheet drift test.
radii = frozenset(RADIUS.values())

#: Every value in :data:`TYPE`, for the stylesheet drift test.
type_sizes = frozenset(TYPE.values())

#: Every value in :data:`DURATION`, for the stylesheet drift test.
durations_ms = frozenset(DURATION.values())

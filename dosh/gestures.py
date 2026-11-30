"""The phone's gestures, as arithmetic.

Android's gesture navigation is four movements, and this is all four of them -- as plain
functions, so that every threshold is testable without a compositor, a finger or a frame:

* **home** -- swipe up from the bottom edge (:func:`should_go_home`);
* **recents** -- swipe up and *hold* (:func:`held_after_swipe`, with :data:`HOLD_MS` for
  the pause) or just keep going (:func:`should_open_switcher`);
* **back** -- swipe in from the left or right edge (:func:`should_go_back`);
* **quick switch** -- flick sideways along the bottom bar
  (:func:`should_quick_switch`).

The numbers live in one place because they are a *system*: a back edge that needs 40px on
one side of the phone and 90 on the other is a phone that feels broken, and a swipe that
is "home" on the bar and "recents" on the glass is a phone nobody can learn.

Lengths are logical pixels and velocities are logical pixels per second -- exactly what a
``GtkGestureDrag`` hands you -- and nothing here imports gi, so the whole vocabulary is
tested with no display at all.
"""

from __future__ import annotations

from typing import Tuple

# ---------------------------------------------------------------------------
# The bottom bar
# ---------------------------------------------------------------------------

#: How far up a swipe from the bottom edge has to travel to count as "home".
SWIPE_UP = 36

#: ...or how fast, in logical pixels per second, for a flick to count.
FLICK_VELOCITY = 600.0

#: How much further up a *held* swipe has to travel to mean the switcher instead: swipe
#: up, and keep going.  One gesture, two distances, and it reads the way a thumb expects.
SWITCH_UP = 120

#: How long a swipe up has to *pause* to mean the switcher as well, in milliseconds.
#: This is Android's recents -- "swipe up and hold" -- where the finger travels up and
#: then stops.  Short enough to feel like the same gesture, long enough not to fire on
#: the way through.
HOLD_MS = 180

#: How far a sideways flick along the bottom bar has to travel to be a quick switch.
QUICK_SWITCH_TRAVEL = 72

#: ...or how fast, for a sideways flick.
QUICK_SWITCH_VELOCITY = 700.0

# ---------------------------------------------------------------------------
# The back edges
# ---------------------------------------------------------------------------

#: The two edges a back swipe starts from.
EDGES: Tuple[str, ...] = ("left", "right")

#: How far a drag *into* the screen from a side edge has to travel to be "back".
BACK_TRAVEL = 60

#: ...or how fast, for a flick.
BACK_VELOCITY = 700.0

#: How wide the back edges are, in logical pixels.  Android's inset is about this, and it
#: is the price of the gesture: a strip this wide over every window's edge, because a
#: client that is not the compositor has no other way to hear an edge swipe.
EDGE_WIDTH = 20


def should_go_home(offset: float, *, velocity: float = 0.0) -> bool:
    """Whether letting go of a bottom-bar drag opens the homescreen.

    ``offset`` is the gesture's own y offset, so negative is up.
    """
    return -float(offset) >= SWIPE_UP or velocity <= -FLICK_VELOCITY


def should_open_switcher(offset: float) -> bool:
    """Whether a drag has gone far enough *up* to want the switcher, before it is let go.

    Checked while the finger is still down, so the sheet can come up under the thumb that
    asked for it rather than after it lifts.
    """
    return -float(offset) >= SWITCH_UP


def held_after_swipe(offset: float) -> bool:
    """Whether a *pause* means the switcher: the finger swiped up, then stopped.

    Only the position is decided here -- that the pause happened is the caller's timer.
    A hold with no travel at all is not this gesture: Android's recents begins with a
    swipe up, and a long press on the glass means something else entirely.
    """
    return -float(offset) >= SWIPE_UP


def should_quick_switch(travel: float, *, velocity: float = 0.0) -> bool:
    """Whether a sideways flick along the bottom bar is a quick switch.

    Sign-blind on purpose: Android's flick swaps to the last app whichever way it goes,
    so the bar does not have to remember which direction the owner prefers.
    """
    return abs(float(travel)) >= QUICK_SWITCH_TRAVEL or abs(velocity) >= QUICK_SWITCH_VELOCITY


def inward(edge: str, dx: float) -> float:
    """How far *into* the screen a drag from ``edge`` has come, given its x offset.

    A drag leftward from the right edge has a negative ``dx`` and is every bit as much
    "inward" as a rightward drag from the left edge.  This is the one place that sign is
    settled, so both edges share one threshold and :func:`should_go_back` stays simple.
    """
    return -float(dx) if str(edge).strip().lower() == "right" else float(dx)


def should_go_back(travel: float, *, velocity: float = 0.0) -> bool:
    """Whether a drag *into* the screen from a side edge means "back".

    ``travel`` is :func:`inward`'s answer -- positive for a finger coming into the
    screen -- so neither edge needs its own arithmetic.
    """
    return float(travel) >= BACK_TRAVEL or velocity >= BACK_VELOCITY

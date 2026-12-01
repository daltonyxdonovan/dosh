"""Smooth motion, in one place.

Before this module dosh had exactly one animated thing -- the lock screen's swipe,
which hand-rolled a ``GLib.timeout_add`` frame loop and its own cubic curve -- and
everything else appeared and vanished instantly.  Two problems with that, and this is
the fix for both:

* **One primitive, not one per surface.**  A tween is a value moving from A to B over
  a duration, eased.  Whether it drives an opacity, a margin or a scale is entirely
  the caller's business, so every surface animates the same way.
* **Frames on the clock, not on a timer.**  ``GLib.timeout_add`` fires on a wall-clock
  interval that has nothing to do with the display, so its frames judder against the
  compositor's.  :meth:`Gtk.Widget.add_tick_callback` hands you the frame clock's own
  time and calls you once per frame, on vsync.  That is the whole difference between
  motion and stutter, and it is why this is worth having.

The arithmetic -- :func:`progress`, :func:`interpolate`, and the curves -- is pure and
touches no GTK, so it is tested with no display.  :class:`Tween` is the thin part that
talks to the frame clock, and it drives anything with an ``add_tick_callback``, so a
fake widget tests that too.

The durations and the allowed curve names live in :mod:`dosh.tokens`, with the rest of
the design vocabulary.
"""

from __future__ import annotations

from typing import Callable, Dict, Optional

from dosh import tokens

#: A curve: ``0..1`` in, ``0..1`` out, monotonic-ish.
RATIO = Callable[[float], float]


def _clamp(value: float) -> float:
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else value)


def linear(t: float) -> float:
    """Constant speed.  For a thing that is not arriving from anywhere."""
    return _clamp(t)


def out_cubic(t: float) -> float:
    """Fast to start, gentle at the end.  The default: a thing *arriving*."""
    t = _clamp(t)
    return 1.0 - (1.0 - t) ** 3


def in_out_cubic(t: float) -> float:
    """Slow, quick, slow.  For a thing moving *between* two places that both matter."""
    t = _clamp(t)
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - (-2.0 * t + 2.0) ** 3 / 2.0


def out_quint(t: float) -> float:
    """Like :func:`out_cubic` but firmer -- the Hyprland/Apple house curve."""
    t = _clamp(t)
    return 1.0 - (1.0 - t) ** 5


def out_back(t: float, overshoot: float = 1.70158) -> float:
    """Overshoots a little, then settles: a springy "arrived".

    The brief pass beyond 1.0 is the point.  It is what makes a card feel like it has
    weight, instead of stopping dead at its destination.

    The two endpoints are returned exactly, not computed: the cubic evaluates to
    ~2e-16 at zero, and a caller setting an opacity from a curve wants *zero*.
    """
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    c3 = overshoot + 1.0
    return 1.0 + c3 * (t - 1.0) ** 3 + overshoot * (t - 1.0) ** 2


#: The curves, by the names :data:`dosh.tokens.EASING` allows.
EASINGS: Dict[str, RATIO] = {
    "linear": linear,
    "out_cubic": out_cubic,
    "out_quint": out_quint,
    "in_out_cubic": in_out_cubic,
    "out_back": out_back,
}


def easing(name: Optional[str]) -> RATIO:
    """The curve called ``name``, or the default when it is not one dosh knows."""
    return EASINGS.get(name or "", EASINGS[tokens.DEFAULT_EASING])


def progress(elapsed_us: float, duration_ms: float) -> float:
    """How far a ``duration_ms`` animation is (0..1) after ``elapsed_us`` microseconds.

    A zero or negative duration is *done* rather than a division by zero: a caller
    asking for an instant animation wants the end state, not an exception.
    """
    if duration_ms <= 0:
        return 1.0
    return _clamp(elapsed_us / (duration_ms * 1000.0))


def interpolate(start: float, end: float, ratio: float) -> float:
    """The value ``ratio`` of the way from ``start`` to ``end``."""
    return start + (end - start) * ratio


#: How long a tween will wait for a frame before finishing without one, in milliseconds.
#:
#: This is a *lock-up* guard, not a nicety.  A tween is driven by the widget's frame
#: clock, and a frame clock stops: turning the output off mid-animation (`dpms off`, which
#: is what the screen timeout does) leaves the compositor with nothing to draw and no
#: frames come back.  A tween that waits for a frame that never arrives strands whatever it
#: was animating -- a lock curtain stuck part-fallen that will not finish opening, or a
#: sheet left at zero opacity on top of everything and still eating taps.  So a wall-clock
#: net is armed for ``duration + GRACE_MS`` as well, and whichever finishes first wins: the
#: animation lands a little late, or it lands *now*, but it always lands.
GRACE_MS = 750


class Guard:
    """The wall-clock half of :class:`Tween`: a one-shot timer, not GLib's.

    A seam, because this module must stay importable -- and its arithmetic testable -- on a
    machine with no GTK at all: GLib is imported lazily, and when it is not there the tween
    simply has no net (which is correct: without a frame clock there is nothing to be
    stranded either).
    """

    def schedule(self, delay_ms: int, callback: Callable[[], bool]) -> int:
        try:
            from gi.repository import GLib
        except Exception:  # pragma: no cover - no gi, so no frames at all
            return 0
        return GLib.timeout_add(delay_ms, callback)

    def cancel(self, handle: int) -> None:
        if not handle:
            return
        try:
            from gi.repository import GLib
        except Exception:  # pragma: no cover - nothing was scheduled
            return
        GLib.source_remove(handle)


class Tween:
    """A value moving from ``start`` to ``end`` on a widget's frame clock.

    ``on_frame`` is handed the eased value on every frame; ``on_done`` fires once, after
    the last one.  A tween removes its own tick callback when it finishes, so a completed
    one costs nothing -- but :meth:`cancel` exists for the case that made the old
    hand-rolled loop awkward: a new gesture arriving while the last one is still settling.

    It also cannot get stuck: if the frame clock stops, the net in :data:`GRACE_MS` lands
    the tween anyway.  See that constant -- it is the difference between an animation that
    is late and a phone that is frozen.
    """

    def __init__(
        self,
        widget,
        *,
        start: float,
        end: float,
        duration_ms: int,
        on_frame: Callable[[float], None],
        on_done: Optional[Callable[[], None]] = None,
        easing_name: Optional[str] = None,
        guard: Optional[Guard] = None,
    ) -> None:
        self.widget = widget
        self.start = float(start)
        self.end = float(end)
        self.duration_ms = int(duration_ms)
        self._on_frame = on_frame
        self._on_done = on_done
        self._ease = easing(easing_name)
        self._guard = guard if guard is not None else Guard()
        self._began: Optional[float] = None
        self._handler = 0
        self._net = 0
        self.running = True
        #: The frame clock starts when the first frame arrives, not when the tween is made:
        #: a tween created just before a frame would otherwise be born part-way through its
        #: own duration.
        self._handler = widget.add_tick_callback(self.tick, None)
        self._net = self._guard.schedule(self.duration_ms + GRACE_MS, self.give_up)

    def tick(self, _widget, clock, _data) -> bool:
        """One frame.  Public because that is how a fake widget drives it in a test."""
        now = clock.get_frame_time()
        if self._began is None:
            self._began = now
        ratio = progress(now - self._began, self.duration_ms)
        if ratio >= 1.0:
            self._land()
            return False
        self._on_frame(interpolate(self.start, self.end, self._ease(ratio)))
        return True

    def give_up(self) -> bool:
        """The frame clock never came: land the tween anyway, where it meant to end.

        Public, and a plain call, because that is how a test fires the net.
        """
        self._net = 0
        self._land()
        return False

    def _land(self) -> None:
        """Finish *now*: the far value, the callback, and no timers left behind."""
        if not self.running:
            return
        self.running = False
        self._disarm()
        if self._handler:
            self.widget.remove_tick_callback(self._handler)
            self._handler = 0
        self._on_frame(self.end)
        if self._on_done is not None:
            self._on_done()

    def _disarm(self) -> None:
        if self._net:
            self._guard.cancel(self._net)
            self._net = 0

    def cancel(self) -> None:
        """Stop where it is.  Safe to call twice, and safe once it has finished.

        The net is cancelled too: a tween that has been called off must not land later,
        on top of whatever asked it to stop.
        """
        if not self.running:
            return
        self.running = False
        self._disarm()
        if self._handler:
            self.widget.remove_tick_callback(self._handler)
            self._handler = 0


#: How far a surface lifts as it fades in, in logical pixels.  Small: this is a surface
#: arriving, not a card being thrown.
APPEAR_RISE = 24


class Appear:
    """The one "a surface arrived" motion: a fade, and a small lift.

    Every dosh surface that appears over something -- the notification centre, the app
    drawer, the switcher -- moves this way, so they read as one shell rather than three
    apps.  It takes anything with ``set_opacity`` and ``set_margin_top``, which is how
    a fake widget tests it and how it needs no GTK to import.
    """

    def __init__(
        self,
        widget,
        *,
        rise: int = APPEAR_RISE,
        duration_ms: Optional[int] = None,
        easing_name: Optional[str] = None,
    ) -> None:
        self.widget = widget
        self.rise = rise
        self.duration_ms = (
            tokens.duration("normal") if duration_ms is None else int(duration_ms)
        )
        self.easing_name = easing_name or tokens.DEFAULT_EASING
        self._tween: Optional[Tween] = None

    def play(self) -> None:
        """Fade and lift the widget in, on the frame clock."""
        self.cancel()
        self.widget.set_opacity(0.0)
        self.widget.set_margin_top(self.rise)
        self._tween = Tween(
            self.widget,
            start=0.0,
            end=1.0,
            duration_ms=self.duration_ms,
            easing_name=self.easing_name,
            on_frame=self._frame,
        )

    def _frame(self, value: float) -> None:
        self.widget.set_opacity(max(0.0, min(1.0, value)))
        # Clamped at zero: GTK margins cannot be negative, and `out_back` (or any
        # curve that overshoots) would ask for exactly that on the last frame.
        self.widget.set_margin_top(int(max(0.0, (1.0 - value) * self.rise)))

    def settle(self) -> None:
        """Put it back fully shown and square, ready for the next time."""
        self.cancel()
        self.widget.set_opacity(1.0)
        self.widget.set_margin_top(0)

    def cancel(self) -> None:
        if self._tween is not None:
            self._tween.cancel()
            self._tween = None

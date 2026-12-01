"""anim.py: the curves, the arithmetic, and the tween's frame bookkeeping.

No display: the curves and the progress maths are pure, and :class:`dosh.anim.Tween`
drives anything with an ``add_tick_callback``, so a fake widget and a fake clock step
it by hand -- which is also how the origin-at-first-frame and the self-unhooking get
tested without a compositor.
"""

from __future__ import annotations

import unittest

from dosh import anim, tokens


class CurveTests(unittest.TestCase):
    CURVES = (anim.linear, anim.out_cubic, anim.in_out_cubic, anim.out_quint, anim.out_back)

    def test_every_curve_starts_at_zero_and_ends_at_one(self) -> None:
        for curve in self.CURVES:
            with self.subTest(curve=curve.__name__):
                self.assertEqual(curve(0.0), 0.0)
                self.assertEqual(curve(1.0), 1.0)

    def test_every_curve_clamps_outside_the_range(self) -> None:
        for curve in self.CURVES:
            with self.subTest(curve=curve.__name__):
                self.assertEqual(curve(-1.0), 0.0)
                self.assertEqual(curve(2.0), 1.0)

    def test_the_arrival_curves_are_ahead_of_linear(self) -> None:
        # "Fast to start" is the whole point of the default.
        self.assertGreater(anim.out_cubic(0.25), 0.25)
        self.assertGreater(anim.out_quint(0.25), anim.out_cubic(0.25))

    def test_in_out_is_symmetric_about_the_middle(self) -> None:
        self.assertAlmostEqual(anim.in_out_cubic(0.5), 0.5)
        self.assertAlmostEqual(anim.in_out_cubic(0.3), 1.0 - anim.in_out_cubic(0.7))

    def test_out_back_overshoots_then_settles(self) -> None:
        # The overshoot past 1.0 mid-flight is the spring; the end is still exactly 1.
        self.assertGreater(max(anim.out_back(t / 1000.0) for t in range(1001)), 1.0)
        self.assertEqual(anim.out_back(1.0), 1.0)

    def test_every_token_name_resolves_to_a_curve(self) -> None:
        for name in tokens.EASING:
            with self.subTest(name=name):
                self.assertIs(anim.easing(name), anim.EASINGS[name])

    def test_an_unknown_name_is_the_default_not_a_crash(self) -> None:
        self.assertIs(anim.easing("nope"), anim.EASINGS[tokens.DEFAULT_EASING])
        self.assertIs(anim.easing(None), anim.EASINGS[tokens.DEFAULT_EASING])


class MathsTests(unittest.TestCase):
    def test_progress_is_a_fraction_of_the_duration(self) -> None:
        # 250ms of a 1000ms animation, in microseconds.
        self.assertAlmostEqual(anim.progress(250_000, 1000), 0.25)

    def test_progress_clamps(self) -> None:
        self.assertEqual(anim.progress(-5, 1000), 0.0)
        self.assertEqual(anim.progress(5_000_000, 1000), 1.0)

    def test_a_zero_duration_is_already_done(self) -> None:
        self.assertEqual(anim.progress(0, 0), 1.0)
        self.assertEqual(anim.progress(0, -10), 1.0)

    def test_interpolate_walks_between_two_values(self) -> None:
        self.assertEqual(anim.interpolate(10, 20, 0.0), 10)
        self.assertEqual(anim.interpolate(10, 20, 0.5), 15)
        self.assertEqual(anim.interpolate(10, 20, 1.0), 20)
        self.assertEqual(anim.interpolate(10, 20, 0.25), 12.5)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0

    def get_frame_time(self) -> int:
        return self.now


class FakeWidget:
    """Just enough Gtk.Widget for a Tween: add/remove a tick callback, and run them."""

    def __init__(self) -> None:
        self.callbacks = {}
        self._next = 1

    def add_tick_callback(self, callback, _data):
        handler = self._next
        self._next += 1
        self.callbacks[handler] = callback
        return handler

    def remove_tick_callback(self, handler) -> None:
        self.callbacks.pop(handler, None)

    def frame(self, clock) -> None:
        """Deliver one frame to every live callback, as GTK would."""
        for handler, callback in list(self.callbacks.items()):
            if callback(self, clock, None) is False:
                self.callbacks.pop(handler, None)


class TweenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.widget = FakeWidget()
        self.clock = FakeClock()
        self.seen = []
        self.done = []

    def make(self, **kwargs) -> anim.Tween:
        kwargs.setdefault("start", 0.0)
        kwargs.setdefault("end", 100.0)
        kwargs.setdefault("duration_ms", 200)
        kwargs.setdefault("on_frame", self.seen.append)
        kwargs.setdefault("on_done", lambda: self.done.append(True))
        return anim.Tween(self.widget, **kwargs)

    def test_it_moves_then_finishes_and_unhooks_itself(self) -> None:
        tween = self.make()
        self.widget.frame(self.clock)  # first frame: the origin
        self.assertEqual(self.seen[-1], 0.0)
        self.clock.now = 100_000  # half way
        self.widget.frame(self.clock)
        self.assertGreater(self.seen[-1], 0.0)
        self.assertLess(self.seen[-1], 100.0)
        self.clock.now = 250_000  # past the end
        self.widget.frame(self.clock)
        self.assertEqual(self.seen[-1], 100.0)
        self.assertEqual(len(self.done), 1)
        self.assertFalse(tween.running)
        self.assertEqual(self.widget.callbacks, {})

    def test_the_origin_is_the_first_frame_not_the_construction(self) -> None:
        # A tween made just before a frame must not be born part-way through itself.
        self.make()
        self.clock.now = 5_000_000
        self.widget.frame(self.clock)
        self.assertEqual(self.seen[-1], 0.0)

    def test_a_zero_duration_lands_on_the_first_frame(self) -> None:
        self.make(duration_ms=0)
        self.widget.frame(self.clock)
        self.assertEqual(self.seen[-1], 100.0)
        self.assertEqual(len(self.done), 1)

    def test_cancel_stops_it_and_unhooks_it(self) -> None:
        tween = self.make()
        self.widget.frame(self.clock)
        frames = len(self.seen)
        tween.cancel()
        self.assertFalse(tween.running)
        self.assertEqual(self.widget.callbacks, {})
        self.clock.now = 999_000
        self.widget.frame(self.clock)
        self.assertEqual(len(self.seen), frames)  # no more frames
        self.assertEqual(self.done, [])

    def test_cancel_is_safe_twice_and_after_it_has_finished(self) -> None:
        tween = self.make(duration_ms=0)
        self.widget.frame(self.clock)
        tween.cancel()
        tween.cancel()
        self.assertEqual(len(self.done), 1)


class FakeActor(FakeWidget):
    """A widget with the two methods :class:`dosh.anim.Appear` actually calls."""

    def __init__(self) -> None:
        super().__init__()
        self.opacity = 1.0
        self.margin_top = 0

    def set_opacity(self, value: float) -> None:
        self.opacity = value

    def set_margin_top(self, value: int) -> None:
        self.margin_top = value


class AppearTests(unittest.TestCase):
    def setUp(self) -> None:
        self.actor = FakeActor()
        self.clock = FakeClock()

    def test_it_starts_invisible_and_lifted(self) -> None:
        appear = anim.Appear(self.actor, rise=24, duration_ms=200)
        appear.play()
        self.assertEqual(self.actor.opacity, 0.0)
        self.assertEqual(self.actor.margin_top, 24)
        self.assertEqual(len(self.actor.callbacks), 1)  # a tween is running

    def test_it_ends_opaque_and_square(self) -> None:
        appear = anim.Appear(self.actor, rise=24, duration_ms=200)
        appear.play()
        self.actor.frame(self.clock)  # the first frame is the origin
        self.clock.now = 250_000  # past the duration
        self.actor.frame(self.clock)
        self.assertEqual(self.actor.opacity, 1.0)
        self.assertEqual(self.actor.margin_top, 0)

    def test_settle_resets_it_without_animating(self) -> None:
        appear = anim.Appear(self.actor)
        appear.play()
        appear.settle()
        self.assertEqual((self.actor.opacity, self.actor.margin_top), (1.0, 0))
        self.assertEqual(self.actor.callbacks, {})

    def test_the_default_duration_is_a_token(self) -> None:
        self.assertEqual(anim.Appear(self.actor).duration_ms, tokens.duration("normal"))

    def test_the_lift_never_asks_for_a_negative_margin(self) -> None:
        # `out_back` overshoots past 1.0, and GTK margins cannot be negative; the
        # clamp is what stops the last frame raising from inside the frame callback.
        appear = anim.Appear(self.actor, rise=24, duration_ms=100, easing_name="out_back")
        appear.play()
        for step in range(1, 12):
            self.clock.now = step * 20_000
            self.actor.frame(self.clock)
            self.assertGreaterEqual(self.actor.margin_top, 0)


class FakeGuard:
    """Records what a tween armed, and fires it by hand."""

    def __init__(self) -> None:
        self.scheduled = []
        self.cancelled = []

    def schedule(self, delay_ms: int, callback) -> int:
        self.scheduled.append((delay_ms, callback))
        return len(self.scheduled)

    def cancel(self, handle: int) -> None:
        self.cancelled.append(handle)


class NetTests(unittest.TestCase):
    """The wall-clock net: an animation that never gets a frame must still land.

    This is the freeze.  A frame clock stops when the output does -- turning the screen off
    mid-animation leaves the compositor with nothing to draw -- and a tween that waits for a
    frame that never comes leaves a lock curtain half-fallen and unwilling to open, or a
    sheet at zero opacity on top of everything.  The net is what makes that impossible.
    """

    def setUp(self) -> None:
        self.widget = FakeWidget()
        self.clock = FakeClock()
        self.guard = FakeGuard()
        self.seen = []
        self.done = []

    def make(self, **kwargs) -> anim.Tween:
        kwargs.setdefault("start", 0.0)
        kwargs.setdefault("end", 100.0)
        kwargs.setdefault("duration_ms", 200)
        kwargs.setdefault("on_frame", self.seen.append)
        kwargs.setdefault("on_done", lambda: self.done.append(True))
        kwargs.setdefault("guard", self.guard)
        return anim.Tween(self.widget, **kwargs)

    def fire_the_net(self) -> None:
        self.guard.scheduled[0][1]()

    def test_it_is_armed_for_the_duration_plus_a_grace(self) -> None:
        self.make(duration_ms=200)
        self.assertEqual(self.guard.scheduled[0][0], 200 + anim.GRACE_MS)

    def test_a_clock_that_never_ticks_still_lands_on_the_far_value(self) -> None:
        tween = self.make()
        self.fire_the_net()
        self.assertEqual(self.seen[-1], 100.0)
        self.assertEqual(len(self.done), 1)
        self.assertFalse(tween.running)
        self.assertEqual(self.widget.callbacks, {})  # and it unhooked the tick

    def test_a_frame_that_finishes_disarms_the_net(self) -> None:
        self.make(duration_ms=0)
        self.widget.frame(self.clock)
        self.assertEqual(self.guard.cancelled, [1])

    def test_a_cancelled_tween_cannot_be_landed_by_the_net(self) -> None:
        # A gesture that takes over cancels the last tween; a net that fired afterwards
        # would drag the curtain back to where the *old* gesture was going.
        tween = self.make()
        tween.cancel()
        self.assertEqual(self.guard.cancelled, [1])
        self.fire_the_net()  # the timer had already been queued in the real world
        self.assertEqual(self.seen, [])
        self.assertEqual(self.done, [])

    def test_it_cannot_land_twice(self) -> None:
        self.make()
        self.fire_the_net()
        self.fire_the_net()
        self.assertEqual(len(self.done), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()




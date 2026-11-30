"""The lock screen: a curtain you swipe up, not a password box.

``dosh lock`` used to run your session's locker (``loginctl lock-session``), and
on the phone dosh was written for that ends somewhere unreachable: a Pixel 8 has
no keyboard, an on-screen keyboard cannot type into a surface that has grabbed
the keyboard for itself, and a phone that asks for a password it cannot receive
is a brick with a clock drawn on it.  So the default is dosh's own curtain -- the
time, the date, and a hint -- and it opens when you swipe up.  It is a curtain,
not a security boundary, and this docstring is the place that says so out loud.

``$DOSH_LOCK_COMMAND`` still wins.  Set it and ``dosh lock`` runs that program
instead (``swaylock -f``, ``gtklock``, ...), with none of this involved, which is
how a real session lock stays one environment variable away.

Three details that are load-bearing:

* It is a ``Gtk.Application`` (``io.dosh.Lockscreen``) for the same reason the
  centre and the homescreen are: ``dosh lock`` reaches the *running* instance
  over D-Bus and toggles it, instead of stacking a second curtain on the first.
* The surface is layer ``OVERLAY``, anchored to every edge, with
  ``keyboard_mode="exclusive"``: it has to cover the bar as well as the desktop,
  and nothing underneath it should be typeable while it is up.
* The gesture is one :class:`Gtk.GestureDrag` and its own arithmetic, not a drag
  *and* a swipe tracker: two trackers on one widget fight over the sequence and
  one of them loses the release.  Velocity is measured from the drag's own
  offset over wall-clock time, so a quick flick opens the phone without having
  dragged a fifth of the screen.
"""

from __future__ import annotations

import time
from typing import List, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from dosh import anim, theme, tokens, util, widgets  # noqa: E402

APPLICATION_ID = "io.dosh.Lockscreen"
LAYER_NAMESPACE = "dosh-lock"

#: How far up a drag has to travel, as a fraction of the surface height, before
#: letting go opens the phone.  A fifth of a 2400px panel is a comfortable thumb
#: drag; anything more and the phone feels stuck.
UNLOCK_FRACTION = 0.2

#: ...or how fast it has to be moving upwards, in pixels per second, for a short
#: flick to count.  Same idea as a launcher's fling.
FLICK_VELOCITY = 700.0

#: How far the curtain follows the finger while dragging (0..1).  Following at
#: all is what makes it feel like a curtain; following all the way would drag the
#: clock off the screen.
FOLLOW = 0.45

#: How often the clock is re-read while the curtain is up.
TICK_SECONDS = 20

#: The swipe's release animation, in milliseconds.  ``quick`` is 180: long enough to
#: read as motion, short enough that a flick which missed the threshold springs back
#: before the finger has finished letting go.
ANIMATION_MS = tokens.duration("quick")

#: How much opacity the curtain gives up as it is dragged off (0..1).
FADE = 0.75

CLOCK_FORMAT = "%H:%M"
DATE_FORMAT = "%A %-d %B"


def travel(offset: float, height: int) -> float:
    """How far a drag of ``offset`` pixels has pulled, as a 0..1 fraction.

    ``offset`` is the gesture's own y offset, so it is negative upwards.  Kept as
    a function -- and tested -- because this arithmetic is the whole gesture.
    """
    if height <= 0:
        return 0.0
    return max(0.0, min(1.0, -float(offset) / float(height)))


def should_unlock(offset: float, height: int, *, velocity: float = 0.0) -> bool:
    """Whether letting go *here*, at *this* speed, opens the phone."""
    if travel(offset, height) >= UNLOCK_FRACTION:
        return True
    return velocity <= -FLICK_VELOCITY


class Lockscreen(Gtk.Application):
    """The curtain, as a GApplication so ``dosh lock`` toggles it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self.content: Optional[Gtk.Widget] = None
        self.clock_label: Optional[Gtk.Label] = None
        self.date_label: Optional[Gtk.Label] = None
        self._tick_source = 0
        self._offset = 0.0
        self._offset_at = 0.0
        self._tween: Optional[anim.Tween] = None

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

    def do_activate(self) -> None:
        """Raise the curtain -- or drop it again, if it is already up."""
        window = self._build()
        if window.get_visible():
            self.hide()
            return
        self._update_clock()
        self._reset()
        window.set_visible(True)
        window.present()

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="lock-window",
            title="dosh lock",
            size=(theme.PHONE_WIDTH, theme.PHONE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="overlay",
            anchors=("top", "bottom", "left", "right"),
            exclusive_zone=-1,
            keyboard_mode="exclusive",
        )
        if layered:
            # Sized by the compositor, so let it be.  (The homescreen's note has
            # the measurement: a non-resizable GtkWindow keeps its default and
            # ends up a column in the corner of a wider panel.)
            window.set_resizable(True)

        # Two boxes, and the split matters: the curtain has to *fill* the surface
        # (it is a curtain, not a card) while the clock and the hint sit in the
        # middle of it.  One box doing both is what made the first version paint a
        # single band across the centre of the panel and leave the desktop visible
        # above and below it.
        curtain = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        curtain.add_css_class("lock")
        curtain.set_hexpand(True)
        curtain.set_vexpand(True)

        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        group.set_valign(Gtk.Align.CENTER)
        group.set_vexpand(True)
        self.clock_label = widgets.label("", "lock-clock", xalign=0.5)
        self.date_label = widgets.label("", "lock-date", xalign=0.5)
        group.append(self.clock_label)
        group.append(self.date_label)
        group.append(self._hint())
        self.content = group

        curtain.append(group)
        window.set_child(curtain)

        drag = Gtk.GestureDrag()
        drag.set_button(0)  # any button, and touch
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        window.add_controller(drag)

        if not self._tick_source:
            self._tick_source = GLib.timeout_add_seconds(TICK_SECONDS, self._on_tick)
        self.window = window
        return window

    def _hint(self) -> Gtk.Box:
        """The chevron and the words: the only instruction the curtain gives."""
        hint = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hint.add_css_class("lock-hint")
        hint.set_halign(Gtk.Align.CENTER)
        hint.append(theme.image("pan-up-symbolic", "go-up-symbolic", size=28))
        hint.append(widgets.label("swipe up to open", "lock-words", xalign=0.5))
        return hint

    # -- the gesture -----------------------------------------------------

    def _on_drag_begin(self, _gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
        # A new gesture takes over from any tween still settling, rather than fighting
        # it for the curtain's margin.
        if self._tween is not None:
            self._tween.cancel()
            self._tween = None
        self._offset_at = time.monotonic()

    def _on_drag_update(self, _gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        self._offset = y
        self._apply(y)

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        elapsed = max(time.monotonic() - self._offset_at, 0.001)
        velocity = y / elapsed
        if should_unlock(y, self._height(), velocity=velocity):
            self._animate(-float(self._height()), unlock=True)
        else:
            self._animate(0.0, unlock=False)

    def _height(self) -> int:
        if self.window is None:
            return 0
        return self.window.get_height()

    def _apply(self, offset: float) -> None:
        """Show ``offset``: the content follows the finger, the whole curtain fades.

        The follow is a *positive* bottom margin -- ``offset`` is negative upwards
        -- because GTK margins cannot be negative.  The first version of this used
        the offset itself, which is invalid, and the surface it produced flickered
        as the layout went out from under it.
        """
        if self.content is not None:
            self.content.set_margin_bottom(int(max(0.0, -offset) * FOLLOW))
        if self.window is not None:
            self.window.set_opacity(1.0 - FADE * travel(offset, self._height()))

    def _animate(self, target: float, *, unlock: bool) -> None:
        """Move the curtain from where it is to ``target``, then finish.

        Driven by :mod:`dosh.anim`, i.e. by the frame clock rather than a wall-clock
        timer: the release animation lands its frames with the compositor's instead of
        against them.  This replaced a hand-rolled ``GLib.timeout_add`` loop with its
        own 16ms budget, and the difference is exactly the judder.
        """
        if self._tween is not None:
            self._tween.cancel()
        self._tween = anim.Tween(
            self.window,
            start=self._offset,
            end=target,
            duration_ms=ANIMATION_MS,
            easing_name="out_cubic",
            on_frame=self._move,
            on_done=lambda: self._finish(unlock),
        )

    def _move(self, value: float) -> None:
        self._offset = value
        self._apply(value)

    def _finish(self, unlock: bool) -> None:
        if unlock:
            self.hide()
        else:
            self._reset()

    # -- state -----------------------------------------------------------

    def hide(self) -> None:
        """Drop the curtain.  Hidden, not destroyed: reopening is instant."""
        if self.window is not None:
            self.window.set_visible(False)
        self._reset()

    def _reset(self) -> None:
        if self._tween is not None:
            self._tween.cancel()
            self._tween = None
        self._offset = 0.0
        if self.content is not None:
            self.content.set_margin_bottom(0)
        if self.window is not None:
            self.window.set_opacity(1.0)

    def _update_clock(self) -> None:
        now = time.localtime()
        if self.clock_label is not None:
            self.clock_label.set_label(time.strftime(CLOCK_FORMAT, now))
        if self.date_label is not None:
            self.date_label.set_label(time.strftime(DATE_FORMAT, now))

    def _on_tick(self) -> bool:
        if self.window is not None and self.window.get_visible():
            self._update_clock()
        return GLib.SOURCE_CONTINUE


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh lock``.

    Only the program name is forwarded: everything after it is dosh's own CLI
    syntax, and GApplication would try to parse it as options.
    """
    import sys

    if theme.display_missing():
        util.log("dosh lock needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    application = Lockscreen()
    return theme.run_application(application, [sys.argv[0]])

"""The bottom handle: swipe up to go home.

A phone with no decorations, no launcher and no window switcher still needs one
way back to its homescreen, and the bottom edge is where a thumb looks for it. So
this is the whole of it: a thin strip in the top layer, anchored to the bottom
edge, with a pill you can see, a swipe up, and a tap. Both run ``dosh home``.

Deliberately *not* a dock, a drawer or a task switcher. dosh has no launcher, and
this is the single gesture that keeps a full-screen terminal from being a one-way
door -- which is what the phone was before it existed: a grey screen with no way
out that a thumb could find.

Two details that are load-bearing:

* It sits in the layer ``TOP``, not ``BOTTOM``: app windows live under the layer
  surfaces, so a handle in the bottom layer would be permanently covered.
* ``exclusive_zone = 0``: the strip floats over the bottom of whatever is
  underneath rather than reserving space, so a terminal keeps its last line.
"""

from __future__ import annotations

import time
from typing import List, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from dosh import theme, util  # noqa: E402

APPLICATION_ID = "io.dosh.Handle"
LAYER_NAMESPACE = "dosh-handle"

#: The strip's height, in logical pixels.  Small: it is an edge to swipe from, not
#: a bar to read.
HANDLE_HEIGHT = 16

#: How far up a drag has to travel, in logical pixels, to count as "go home".
SWIPE_UP = 36

#: ...or how fast, in logical pixels per second, for a flick.
FLICK_VELOCITY = 600.0


def should_go_home(offset: float, *, velocity: float = 0.0) -> bool:
    """Whether letting go opens the homescreen.

    ``offset`` is the gesture's own y offset (negative upwards).  Pure, so the
    gesture is testable without a compositor.
    """
    return -float(offset) >= SWIPE_UP or velocity <= -FLICK_VELOCITY


class Handle(Gtk.Application):
    """The strip, as a GApplication -- one instance, no matter who starts it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self._started_at = 0.0

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

    def do_activate(self) -> None:
        window = self._build()
        window.set_visible(True)
        window.present()

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="handle-window",
            title="dosh handle",
            size=(theme.PHONE_WIDTH, HANDLE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="top",
            anchors=("bottom", "left", "right"),
            exclusive_zone=0,
            keyboard_mode="none",
        )
        if layered:
            # Let the compositor size it: the anchors pin it to the bottom edge and
            # the full width, and a non-resizable window would keep its 412px default.
            window.set_resizable(True)

        strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        strip.add_css_class("handle")
        strip.set_hexpand(True)
        strip.set_vexpand(True)
        pill = Gtk.Box()
        pill.add_css_class("handle-pill")
        pill.set_halign(Gtk.Align.CENTER)
        pill.set_valign(Gtk.Align.CENTER)
        pill.set_hexpand(True)
        strip.append(pill)
        window.set_child(strip)

        drag = Gtk.GestureDrag()
        drag.set_button(0)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-end", self._on_drag_end)
        window.add_controller(drag)

        click = Gtk.GestureClick()
        click.set_button(0)
        click.connect("released", self._on_click)
        window.add_controller(click)

        self.window = window
        return window

    # -- the gesture -----------------------------------------------------

    def _on_drag_begin(self, _gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
        self._started_at = time.monotonic()

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        elapsed = max(time.monotonic() - self._started_at, 0.001)
        if should_go_home(y, velocity=y / elapsed):
            self.go_home()

    def _on_click(self, _gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        self.go_home()

    def go_home(self) -> None:
        util.spawn_dosh("home")


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh handle``."""
    import sys

    if theme.display_missing():
        util.log("dosh handle needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    application = Handle()
    return theme.run_application(application, [sys.argv[0]])

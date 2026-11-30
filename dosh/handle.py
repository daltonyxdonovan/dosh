"""The gesture edges: home and recents from the bottom, back in from the sides.

Android's gesture navigation, and the whole of it.  This module owns three thin strips in
the layer ``TOP`` -- one along the bottom edge, one down each side -- and turns drags on
them into the four movements (all the arithmetic is in :mod:`dosh.gestures`):

* swipe up (**or tap**) on the bottom bar -- ``dosh home``;
* swipe up and *keep going*, or swipe up and *hold* -- ``dosh switch`` (recents);
* flick sideways along the bar -- back to the window you were just in (quick switch);
* swipe in from either side -- ``dosh back``.

It exists because a phone with no decorations and no launcher has no other way out: a
full-screen terminal with no keyboard is a one-way door, and before this the handle on it
was a key the phone does not have.

The side strips are the price of being a *client* and not the compositor: an edge swipe can
only be heard by a surface that covers the edge, so a 20px column on each side belongs to
dosh and not to the window under it.  Android charges the same inset, for the same reason.

Three details that are load-bearing:

* ``Layer.TOP``, not ``BOTTOM``: app windows live *under* layer surfaces, so a strip in
  the bottom layer would be permanently covered.
* ``exclusive_zone = 0``: the strips float over whatever is underneath rather than
  reserving space, so a terminal keeps its last line and its last column.
* The side strips have *no* visible chrome -- Android shows nothing either -- so they are
  invisible input regions with a transparent background, not a bar with a border.
"""

from __future__ import annotations

import time
from typing import List, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from dosh import gestures, theme, util  # noqa: E402

APPLICATION_ID = "io.dosh.Handle"
LAYER_NAMESPACE = "dosh-handle"

#: The bottom strip's height, in logical pixels.  Small: it is an edge to swipe from, not
#: a bar to read.
HANDLE_HEIGHT = 16

#: The layer-shell namespace for the two back edges.  A name of its own so the compositor
#: can treat them differently from the bar, and so nothing is tempted to give them chrome.
EDGE_NAMESPACE = "dosh-edge"


class Handle(Gtk.Application):
    """The strips, as a GApplication -- one instance, no matter who starts it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.windows: List[Gtk.Window] = []
        self._started_at = 0.0
        self._opened = False  # the switcher has been asked for during this drag
        self._last_y = 0.0  # for the hold, which fires long after the drag began
        self._hold_source = 0
        self._edge_started = 0.0

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

    def do_activate(self) -> None:
        for window in self._build_all():
            window.set_visible(True)
            window.present()

    # -- building --------------------------------------------------------

    def _build_all(self) -> List[Gtk.Window]:
        """The three strips, built once.  Re-activating raises what is already there."""
        if not self.windows:
            self.windows.append(self._bottom())
            self.windows.extend(self._side(edge) for edge in gestures.EDGES)
        return self.windows

    def _bottom(self) -> Gtk.Window:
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
            # Let the compositor size it: the anchors pin it to the bottom edge and the
            # full width, and a non-resizable window would keep its 412px default.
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
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        window.add_controller(drag)

        click = Gtk.GestureClick()
        click.set_button(0)
        click.connect("released", self._on_click)
        window.add_controller(click)
        return window

    def _side(self, edge: str) -> Gtk.Window:
        """One back edge: an invisible strip, and a drag inward that means back."""
        window = theme.make_window(
            self,
            css_class="edge-window",
            title="dosh {0} edge".format(edge),
            size=(gestures.EDGE_WIDTH, theme.PHONE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=EDGE_NAMESPACE,
            layer="top",
            anchors=("top", "bottom", edge),
            exclusive_zone=0,
            keyboard_mode="none",
        )
        if layered:
            window.set_resizable(True)

        strip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        strip.add_css_class("edge")
        strip.set_hexpand(True)
        strip.set_vexpand(True)
        window.set_child(strip)

        drag = Gtk.GestureDrag()
        drag.set_button(0)
        # The edge is remembered *on the controller*, so one pair of handlers serves both
        # sides and neither has to be told its sign a second time.
        drag.edge = edge
        drag.connect("drag-begin", self._on_edge_begin)
        drag.connect("drag-end", self._on_edge_end)
        window.add_controller(drag)
        return window

    # -- the bottom bar --------------------------------------------------

    def _on_drag_begin(self, _gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
        self._started_at = time.monotonic()
        self._opened = False
        self._last_y = 0.0
        self._cancel_hold()
        # Android's recents is "swipe up and *hold*": arm the pause now, and let it fire
        # only if the finger is still down and still up when it does.
        self._hold_source = GLib.timeout_add(gestures.HOLD_MS, self._on_hold)

    def _on_drag_update(self, _gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        """Mid-drag: a long enough pull asks for the switcher, once.

        Once per drag on purpose: a drag that crosses the threshold and keeps going must
        not ask on every update, or the switcher would be re-raised (and re-animated)
        dozens of times on the way up.
        """
        self._last_y = float(y)
        if not self._opened and gestures.should_open_switcher(y):
            self._opened = True
            self.open_switcher()

    def _on_hold(self) -> bool:
        """The pause after a swipe up: recents, the way Android does it."""
        self._hold_source = 0
        if not self._opened and gestures.held_after_swipe(self._last_y):
            self._opened = True
            self.open_switcher()
        return GLib.SOURCE_REMOVE

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, x: float, y: float) -> None:
        self._cancel_hold()
        elapsed = max(time.monotonic() - self._started_at, 0.001)
        if self._opened:
            # That drag was the switcher's; letting go of it is not also "go home".
            self._opened = False
            return
        # Sideways first: it is the more specific gesture, and a flick along the bar that
        # also drifts upward must not read as "home".
        if gestures.should_quick_switch(x, velocity=x / elapsed):
            self.quick_switch()
            return
        if gestures.should_go_home(y, velocity=y / elapsed):
            self.go_home()

    def _on_click(self, _gesture: Gtk.GestureClick, _n: int, _x: float, _y: float) -> None:
        self.go_home()

    def _cancel_hold(self) -> None:
        if self._hold_source:
            GLib.source_remove(self._hold_source)
            self._hold_source = 0

    # -- the back edges --------------------------------------------------

    def _on_edge_begin(self, _gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
        self._edge_started = time.monotonic()

    def _on_edge_end(self, gesture: Gtk.GestureDrag, x: float, _y: float) -> None:
        edge = getattr(gesture, "edge", gestures.EDGES[0])
        elapsed = max(time.monotonic() - self._edge_started, 0.001)
        travel = gestures.inward(edge, x)
        if gestures.should_go_back(travel, velocity=travel / elapsed):
            self.go_back()

    # -- what the gestures run -------------------------------------------

    def go_home(self) -> None:
        util.spawn_dosh("home")

    def open_switcher(self) -> None:
        util.spawn_dosh("switch")

    def quick_switch(self) -> None:
        """A sideways flick along the bar: back to the window you were just in."""
        util.spawn_dosh("switch", "last")

    def go_back(self) -> None:
        util.spawn_dosh("back")


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh handle``."""
    import sys

    if theme.display_missing():
        util.log("dosh handle needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    application = Handle()
    return theme.run_application(application, [sys.argv[0]])

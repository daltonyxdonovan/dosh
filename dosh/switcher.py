"""The switcher: every open window, one tap away.

dosh's homescreen *launches*; moving between what is already running was left to the
compositor, and on a phone with no keyboard there was no way to do it at all -- which
is the one thing the README has always admitted is missing.  This is that surface: a
grid of live windows (the app, and what it is showing), a tap to raise one, and a small
cross to close it.

It is the app drawer's shape on purpose -- a `Gtk.Application` (``io.dosh.Switch``) on
the ``overlay`` layer with a scrim, so a second `dosh switch` raises the running one
rather than stacking a second, and `dosh home` closes it by activating its ``close``
action (the same mechanism as the drawer and Settings).

Nothing here talks to the compositor; :mod:`dosh.focus` does, and this is only the
surface.  A grid of *titles* is the honest v1: a grid of live window pictures needs
screencopy, which is a portal or a compositor API and a surface's worth of work on its
own.  What is here already makes a phone with no keyboard navigable.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gio, Gtk, Pango  # noqa: E402

from dosh import anim, focus, theme, tokens, util, widgets  # noqa: E402

APPLICATION_ID = "io.dosh.Switch"
LAYER_NAMESPACE = "dosh-switch"

#: How wide one card is, and how many fit across.  Wider than the drawer's cells,
#: because a card carries a window title and a card says less than an icon does.
CARD_WIDTH = 168
MIN_COLUMNS = 1
MAX_COLUMNS = 3

#: Shown when there is nothing to switch to.  The hint names the way out rather than
#: apologising: an empty switcher on a fresh phone is normal.
EMPTY_TITLE = "Nothing running"
EMPTY_HINT = "the terminal is the first thing to launch"


def window_label(window: focus.Window) -> Tuple[str, str]:
    """A card's two lines from a window: what it is showing, and what it is.

    The title first because that is what tells two terminals apart; the class second
    because it is what tells a terminal from a browser.  Both fall back rather than
    render empty -- a window with no title is a window you still have to be able to
    pick out of a list.
    """
    title = window.title.strip() or window.cls.strip() or "Window"
    return title, window.cls.strip()


def columns_for(width: int) -> int:
    """How many cards to draw per row on a surface ``width`` logical px wide.

    Kept as a function and tested, for the drawer's reason: a fixed count is right on a
    phone and wrong on the desktop dosh is previewed on.
    """
    if width <= 0:
        return MIN_COLUMNS
    return max(MIN_COLUMNS, min(MAX_COLUMNS, int(width) // CARD_WIDTH))


def card(
    window: focus.Window,
    *,
    on_pick: Callable[[focus.Window], None],
    on_kill: Callable[[focus.Window], None],
) -> Gtk.Widget:
    """One window: its title, its app, and a tap to raise it (plus a way to close it)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.add_css_class("switch-card")
    title, subtitle = window_label(window)

    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    heading = widgets.label(title, "switch-card-title")
    heading.set_ellipsize(Pango.EllipsizeMode.END)
    heading.set_hexpand(True)
    heading.set_tooltip_text(title)
    head.append(heading)
    head.append(
        widgets.icon_button(
            "close",
            size=16,
            tooltip="Close this window",
            css_class="switch-close",
            on_click=lambda _button: on_kill(window),
        )
    )
    box.append(head)

    if subtitle:
        line = widgets.label(subtitle, "switch-card-app")
        line.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(line)

    # The card itself is not a button -- it contains one -- so the tap is a gesture,
    # exactly as the notification card does it.
    click = Gtk.GestureClick()
    click.connect("released", lambda *_args: on_pick(window))
    box.add_controller(click)
    return box


#: How far the sheet lifts as it fades in, in logical pixels.  Small: this is a
#: surface arriving, not a card being thrown.
RISE = 24


class Switcher(Gtk.Application):
    """The switcher, as a GApplication so ``dosh switch`` toggles it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self.content: Optional[Gtk.Widget] = None
        self.scroller: Optional[Gtk.ScrolledWindow] = None
        self._tween: Optional[anim.Tween] = None

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()
        # `dosh home` gets the switcher out of the way by activating this action, and
        # it has to be an *action*: activation is a D-Bus message, so a flag set in the
        # client never reaches the instance that owns the window.
        action = Gio.SimpleAction.new("close", None)
        action.connect("activate", lambda *_: self.hide())
        self.add_action(action)

    def do_activate(self) -> None:
        """Raise the sheet -- or drop it again, if it is already up."""
        window = self._build()
        if window.get_visible():
            self.hide()
            return
        self._fill()
        window.set_visible(True)
        window.present()
        self._appear()

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="switch-window",
            title="dosh switch",
            size=(theme.PHONE_WIDTH, theme.PHONE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="overlay",
            anchors=("top", "bottom", "left", "right"),
            exclusive_zone=-1,
            keyboard_mode="none",
        )
        if layered:
            # Sized by the compositor (the homescreen's note: a window that refuses to
            # be resized keeps its default and ends up a column on a wider panel).
            window.set_resizable(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.add_css_class("switch")
        root.append(self._header())

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.add_css_class("switch-body")
        root.append(scroller)

        window.set_child(root)
        self.content = root
        self.scroller = scroller
        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("switch-header")
        header.append(widgets.label("Switch", "switch-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        header.append(
            widgets.icon_button(
                "close",
                tooltip="back to the homescreen",
                on_click=lambda _button: self._on_close(),
            )
        )
        return header

    # -- filling ---------------------------------------------------------

    def _fill(self) -> None:
        """Rebuild the grid from the windows that are open *now*."""
        if self.scroller is None:
            return
        found = focus.clients()
        if not found:
            self.scroller.set_child(
                widgets.empty_state(
                    "view-app-grid-symbolic",
                    "application-x-executable-symbolic",
                    title=EMPTY_TITLE,
                    subtitle=EMPTY_HINT,
                )
            )
            return
        width = self.window.get_width() if self.window is not None else 0
        columns = columns_for(width or theme.phone_size()[0])

        grid = Gtk.FlowBox()
        grid.add_css_class("switch-grid")
        grid.set_homogeneous(True)
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        grid.set_valign(Gtk.Align.START)
        grid.set_min_children_per_line(columns)
        grid.set_max_children_per_line(columns)
        for window in found:
            grid.append(card(window, on_pick=self._on_pick, on_kill=self._on_kill))
        self.scroller.set_child(grid)

    # -- actions ---------------------------------------------------------

    def _on_pick(self, window: focus.Window) -> None:
        """Raise the window -- and get out of its way."""
        result = focus.raise_window(window)
        if not result.ok:
            util.warn(result.detail)
        self.hide()

    def _on_kill(self, window: focus.Window) -> None:
        """Close it, and stay open: the next one you wanted is probably on this list."""
        focus.dispatch("killwindow", "address:{0}".format(window.address))
        self._fill()

    def _on_close(self) -> None:
        self.hide()
        util.spawn_dosh("home")

    # -- motion ----------------------------------------------------------

    def _appear(self) -> None:
        """Fade and lift the sheet in, on the frame clock (see :mod:`dosh.anim`)."""
        if self.content is None:
            return
        self._cancel()
        self.content.set_opacity(0.0)
        self.content.set_margin_top(RISE)
        self._tween = anim.Tween(
            self.content,
            start=0.0,
            end=1.0,
            duration_ms=tokens.duration("normal"),
            easing_name="out_cubic",
            on_frame=self._rise,
        )

    def _rise(self, value: float) -> None:
        """One frame: the opacity, and the lift, from the same eased value."""
        if self.content is None:
            return
        self.content.set_opacity(max(0.0, min(1.0, value)))
        self.content.set_margin_top(int(max(0.0, (1.0 - value) * RISE)))

    def _cancel(self) -> None:
        if self._tween is not None:
            self._tween.cancel()
            self._tween = None

    def hide(self) -> None:
        """Hide, not destroy: reopening is instant and the grid keeps its shape."""
        self._cancel()
        if self.window is not None:
            self.window.set_visible(False)
        if self.content is not None:
            self.content.set_opacity(1.0)
            self.content.set_margin_top(0)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh switch``.

    Only the program name is forwarded: anything after it is dosh's own CLI syntax, and
    GApplication would try to parse it as options.
    """
    import sys

    if theme.display_missing():
        util.log("dosh switch needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    return theme.run_application(Switcher(), [sys.argv[0]])


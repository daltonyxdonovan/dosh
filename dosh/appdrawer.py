"""The app drawer: everything installed, one tap away.

dosh's homescreen has always been deliberately small -- a terminal, the keyboard,
the radios -- and that works right up to the moment you want something dosh did not
think of.  On a phone whose whole homescreen is six tiles, an installed program with
no tile is an invisible program: it is on the disk, it is in no menu, and the only
way to reach it is to know its name and type it into a terminal.  This is the way
out of that, and it is the one thing the README's "no launcher" rule was always
going to lose to.

Three things are load-bearing:

* It is a ``Gtk.Application`` (``io.dosh.Apps``), like every other surface dosh
  owns, so ``dosh apps open`` raises the *running* drawer instead of stacking a
  second one, and so the close button can hand the screen back to the homescreen.
* It sits on the ``top`` layer with the bar's height as its top margin, exactly
  like the homescreen.  The bar therefore stays visible and tappable while the
  drawer is open -- which is the difference between a drawer and a modal: you can
  still reach the keyboard, the notifications, or home from it.
* The list is rebuilt every time it is raised.  A phone you install software on
  should not need its shell restarted to show what is installed, and the cost of
  rescanning a directory of ``.desktop`` files is nothing next to a tap.

Discovery and launching live in :mod:`dosh.apps`; this module is only the surface.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gio, Gtk, Pango  # noqa: E402

from dosh import anim, apps, theme, util, widgets  # noqa: E402
from dosh.homescreen import BAR_HEIGHT  # noqa: E402  (the drawer starts below the bar)

APPLICATION_ID = "io.dosh.Apps"
LAYER_NAMESPACE = "dosh-apps"

#: How wide one cell is, in logical pixels.  A Pixel 8 is ~412dp across, so four
#: columns is a thumb-sized grid of icons -- the shape every phone launcher has
#: settled on.
CELL_WIDTH = 96

#: The fewest and most columns worth drawing: three fits the longest names this
#: side of a tablet, six is as many as anyone can aim at with a thumb.
MIN_COLUMNS = 3
MAX_COLUMNS = 6

#: Shown when nothing was found.  The directories are named because the usual
#: reason for an empty drawer is that the shell is not looking where the packages
#: put their desktop files.
EMPTY_TITLE = "No applications found"
EMPTY_HINT = "looked in {0}"

#: The icon an entry gets when it does not name one.
FALLBACK_ICON = "application-x-executable-symbolic"


def columns_for(width: int) -> int:
    """How many cells to draw per row on a surface ``width`` logical px wide.

    Kept as a function, and tested, because it is the one piece of arithmetic in
    here: a fixed four columns is right on a phone and wrong on the desktop dosh
    is previewed on.
    """
    if width <= 0:
        return MIN_COLUMNS
    columns = int(width) // CELL_WIDTH
    return max(MIN_COLUMNS, min(MAX_COLUMNS, columns))


def icon_spec(app: apps.App) -> Tuple[str, str]:
    """How to draw one app's icon: ``("file", path)`` or ``("name", theme name)``.

    A desktop entry's ``Icon=`` is either a themed icon name or an absolute path,
    and GTK needs to be told which -- ``new_from_icon_name`` on a path quietly
    draws a missing-image icon, which is how a launcher ends up looking broken
    while doing exactly what it was asked.
    """
    icon = (app.icon or "").strip()
    if not icon:
        return ("name", FALLBACK_ICON)
    if icon.startswith("/"):
        return ("file", icon)
    return ("name", icon)


def empty_hint() -> str:
    """What to say when the drawer found nothing, naming where it looked."""
    return EMPTY_HINT.format(", ".join(str(path) for path in apps.desktop_dirs()))



def app_cell(app: apps.App, on_click) -> Gtk.Button:
    """One app: its icon over its name, in a cell a thumb can hit."""
    button = Gtk.Button()
    button.set_has_frame(False)
    button.add_css_class("app-cell")
    button.set_tooltip_text(app.comment or app.name)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    kind, value = icon_spec(app)
    if kind == "file":
        image = Gtk.Image.new_from_file(value)
    else:
        image = Gtk.Image.new_from_icon_name(theme.icon_name(value, FALLBACK_ICON))
    image.set_pixel_size(44)
    image.add_css_class("app-icon")
    box.append(image)

    name = widgets.label(app.name, "app-name", xalign=0.5)
    name.set_ellipsize(Pango.EllipsizeMode.END)
    name.set_justify(Gtk.Justification.CENTER)
    # A long name must not widen the cell: the grid is homogeneous, so one
    # "GNU Image Manipulation Program" would otherwise push every other cell off
    # the screen.
    name.set_max_width_chars(12)
    box.append(name)

    button.set_child(box)
    button.connect("clicked", lambda _button: on_click(app))
    return button


class AppDrawer(Gtk.Application):
    """The drawer, as a GApplication so ``dosh apps open`` toggles it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self.scroller: Optional[Gtk.ScrolledWindow] = None
        self._columns = MIN_COLUMNS
        self._appear: Optional[anim.Appear] = None

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()
        # `dosh home` gets the drawer out of the way by activating this action.
        #
        # An action and not a flag on this class, and not `Quit` over D-Bus (which
        # GApplication does not export): activation arrives as a D-Bus message, so
        # a flag set by the *client* never reaches the primary instance that owns
        # the window.  The first version of this ran `dosh apps close` as an
        # ordinary activation, and the running drawer toggled itself back *open* --
        # a "home" button that opened a panel.  An action is the one piece of code
        # that runs on the instance that has the window.
        action = Gio.SimpleAction.new("close", None)
        action.connect("activate", lambda *_: self.hide())
        self.add_action(action)

    def do_activate(self) -> None:
        """Raise the drawer -- or drop it again, if it is already up."""
        window = self._build()
        if window.get_visible():
            self.hide()
            return
        self._fill()
        window.set_visible(True)
        window.present()
        if self._appear is not None:
            self._appear.play()

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="apps-window",
            title="dosh apps",
            size=(theme.PHONE_WIDTH, theme.PHONE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="top",
            anchors=("top", "bottom", "left", "right"),
            margins={"top": BAR_HEIGHT},
            exclusive_zone=-1,
            keyboard_mode="none",
        )
        if layered:
            # Sized by the compositor (see the homescreen's note: a window that
            # refuses to be resized keeps its default and ends up a column in the
            # corner of a wider panel).
            window.set_resizable(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.add_css_class("apps")
        root.append(self._header())

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.add_css_class("apps-body")
        root.append(scroller)

        window.set_child(root)
        self.scroller = scroller
        self._appear = anim.Appear(root)
        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("apps-header")
        header.append(widgets.label("Apps", "apps-title"))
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


    def _fill(self) -> None:
        """Rebuild the grid from what is installed *now*."""
        if self.scroller is None:
            return
        width = 0
        if self.window is not None:
            width = self.window.get_width()
        self._columns = columns_for(width or theme.phone_size()[0])

        found = apps.discover()
        if not found:
            self.scroller.set_child(
                widgets.empty_state(
                    "view-app-grid-symbolic",
                    FALLBACK_ICON,
                    title=EMPTY_TITLE,
                    subtitle=empty_hint(),
                )
            )
            return

        grid = Gtk.FlowBox()
        grid.add_css_class("apps-grid")
        grid.set_homogeneous(True)
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        grid.set_valign(Gtk.Align.START)
        grid.set_min_children_per_line(self._columns)
        grid.set_max_children_per_line(self._columns)
        for app in found:
            grid.append(app_cell(app, self._on_launch))
        self.scroller.set_child(grid)

    # -- actions ---------------------------------------------------------

    def _on_launch(self, app: apps.App) -> None:
        """Start it and get out of its way."""
        try:
            apps.launch(app)
        except OSError as error:
            # A desktop entry can name a program that is not installed; that is a
            # broken package, not a broken drawer, and it should say which.
            util.warn("{0} could not be started: {1}".format(app.name, error))
            return
        self.hide()

    def _on_close(self) -> None:
        """Give the screen back: the drawer has no "underneath" of its own.

        Spawned rather than shown directly, because the homescreen is a separate
        GApplication and this one has no business reaching into it.
        """
        self.hide()
        util.spawn_dosh("home")

    def hide(self) -> None:
        """Hide, not destroy: reopening is instant and the window keeps its size."""
        if self._appear is not None:
            self._appear.settle()
        if self.window is not None:
            self.window.set_visible(False)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh apps open``.

    Only the program name is forwarded: anything after it is dosh's own CLI
    syntax, and GApplication would try to parse it as options.
    """
    import sys

    if theme.display_missing():
        util.log("dosh apps needs a display: WAYLAND_DISPLAY and DISPLAY are both unset")
        return 1
    return theme.run_application(AppDrawer(), [sys.argv[0]])

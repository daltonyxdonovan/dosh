"""The settings panel: a main page of entries, and a page behind each one.

dosh's homescreen can turn Wi-Fi and Bluetooth *on and off*, and that was enough
while phosh was there, because phosh's quick settings had the pickers behind them.
On a phone running dosh alone there is now no way anywhere on the device to choose a
network or pair a pair of headphones: the radios are on, the lists are not, and a
toggle is not a connection.  This is that missing half.

The first version of this panel drew both lists on one scroll, and that was wrong
for a reason only the real phone showed: 14 networks is taller than a phone, so the
panel *was* a Wi-Fi list with a Bluetooth list under it, and anything else -- sound,
the screen, anything added later -- would have landed below the fold, where nobody
scrolls.  So the lists moved behind entries.  A ``Gtk.Stack``, not a window per
section: one surface, one layer-shell setup, one keyboard mode, and the transition
is what tells you that you went somewhere.

Decisions worth stating, because each one is a thing that would otherwise be
re-litigated in a bug report:

* **An entry's subtitle is live state** (``Wi-Fi on · 14 networks``, ``42%``).  A
  list of entries with static subtitles is a table of contents; this one answers the
  question you opened the panel to ask, without a tap.  The subtitle strings are
  plain functions (:func:`network_summary` and friends) so they can be tested with
  no display at all -- the strings are the whole feature.
* **A slider is debounced.**  ``Gtk.Scale`` emits ``value-changed`` on every pixel of
  a drag, and the far end of that signal is a ``wpctl`` process or a sysfs write: a
  drag would be a hundred of them.  A change only *schedules* the apply and the next
  change cancels it, so the backend hears the one value you let go on.
* **It is a layer surface with ``keyboard_mode="on-demand"``**, unlike every other
  dosh surface (which take no keyboard at all).  A WPA password is the one thing in
  dosh that has to be typed, and a surface that cannot take text input is a surface
  where a secured network is unreachable -- which is precisely the bug being fixed.
  The panel also raises the on-screen keyboard itself when a password sheet opens,
  rather than trusting the compositor to notice.
* **Every backend call happens on a worker thread** and lands on the main loop,
  exactly as the homescreen does it.  `nmcli` can block for seconds on a scan and
  `bluetoothctl` for ten during a discovery; a panel that freezes mid-tap is
  indistinguishable from a panel that crashed.
* **The Display page also carries the screen timeout** (:mod:`dosh.screen`).  That
  value is not dosh's to keep: the port's idle daemon reads the file this page
  writes, so the one-tap row and the row marked ``current`` are the whole of the
  feature, and ``screen.json`` stays the contract between the two processes.

The plumbing lives in :mod:`dosh.network`, :mod:`dosh.bluetooth`,
:mod:`dosh.device` and :mod:`dosh.screen`; this module is only the surface.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

from dosh import appearance, bluetooth, device, network, screen, theme, util, widgets  # noqa: E402
from dosh.homescreen import BAR_HEIGHT  # noqa: E402  (the panel starts below the bar)

APPLICATION_ID = "io.dosh.Settings"
LAYER_NAMESPACE = "dosh-settings"

#: A row's secondary line, as plain ASCII.  No lock glyphs and no signal bars: the
#: phone's fonts have no Nerd Font glyphs (its session runs DOSH_BAR_ASCII=1 for
#: exactly that reason) and a missing glyph is a tofu box.
OPEN_NETWORK = "open"

#: The word under the screen timeout that is in force.  The orange border is the
#: affordance; the word is what makes it readable on a phone in sunlight.
CURRENT = "current"

#: The separator inside a summary (``Wi-Fi on · 14 networks``).  One character: a
#: subtitle is a single line, and a phone ellipsizes the end of it.
DOT = "\u00b7"

#: The main page: the stack page each entry opens, and the title of that page.  A
#: tuple, so the order on screen is the order in this file.
ENTRIES = (
    ("network", "Network"),
    ("bluetooth", "Bluetooth"),
    ("sound", "Sound"),
    ("display", "Display"),
    ("appearance", "Appearance"),
    ("about", "About"),
)

#: The main page's own stack name.
PAGE_MAIN = "main"

#: What the header says per page.  The main page is the panel, so it says Settings.
PAGE_TITLES = dict(ENTRIES)
PAGE_TITLES[PAGE_MAIN] = "Settings"


def is_open(access_point) -> bool:
    """Whether a network can be joined without a password.

    `nmcli` reports an open network as an empty security field, or as `--` on some
    versions; both mean the same thing here, and treating `--` as "secured" would
    put a password box in front of an open network.
    """
    security = (access_point.security or "").strip()
    return security in ("", "--")


def strength_word(signal: int) -> str:
    """A number a phone can show: the percentage, clamped.

    Deliberately a raw percentage rather than bars.  Bars are a glyph, the glyphs
    are missing on this device, and the number is also the thing you can compare.
    """
    try:
        value = int(signal)
    except (TypeError, ValueError):
        return "?"
    return "{0}%".format(max(0, min(100, value)))


def network_label(access_point) -> str:
    """One line describing a Wi-Fi network: what it is, how strong, how secured.

    An open network says ``open`` rather than saying nothing: the security field is
    empty for it, and an empty field is indistinguishable from one nmcli did not
    report -- which is the difference between a network you can join with one tap and
    one that will ask for a password you do not have.
    """
    parts = [strength_word(access_point.signal)]
    if access_point.in_use:
        parts.append("connected")
    elif access_point.saved:
        parts.append("saved")
    parts.append(OPEN_NETWORK if is_open(access_point) else access_point.security.strip())
    return "  ".join(part for part in parts if part) or OPEN_NETWORK


def device_label(device) -> str:
    """One line describing a Bluetooth device: state first, because it is the point."""
    if device.connected:
        return "connected"
    if device.paired:
        return "paired"
    return "known"


# -- the main page's subtitles ------------------------------------------------
#
# Each of these is live state said in one line, and each is a plain function so the
# subtitle can be tested without a display.  They take ``None`` to mean "could not be
# read", which is not the same as off or zero: a panel that says "off" when it means
# "I do not know" sends you to check a switch that was never the problem.


def _count(number: int, noun: str) -> str:
    """``14 networks`` / ``1 network``.  A phone reads a wrong plural as a typo."""
    return "{0} {1}".format(number, noun if number == 1 else noun + "s")


def network_summary(radio_on: Optional[bool], networks) -> str:
    """The Network entry's second line: the radio, and what is in range.

    Three answers, because there are three states -- off, on with a scan, and on
    with nothing to show (a radio just up, or a scan that failed).  The third is
    "not connected" rather than "Wi-Fi on · 0 networks", which reads like a bug in
    this function rather than a fact about the phone.
    """
    if radio_on is False:
        return "Wi-Fi off"
    found = list(networks or [])
    if radio_on and found:
        return "Wi-Fi on {0} {1}".format(DOT, _count(len(found), "network"))
    return "not connected"


def bluetooth_summary(radio_on: Optional[bool], devices) -> str:
    """The Bluetooth entry's second line.  Empty when the radio's state is unknown."""
    if radio_on is False:
        return "off"
    if not radio_on:
        return ""
    return "on {0} {1}".format(DOT, _count(len(list(devices or [])), "device"))


def volume_summary(level: Optional[int], muted: Optional[bool]) -> str:
    """The Sound entry's second line: the number, or the word that overrides it."""
    if muted:
        return "muted"
    if level is None:
        return ""
    return "{0}%".format(int(level))


def brightness_summary(level: Optional[int]) -> str:
    """The Display entry's second line."""
    if level is None:
        return ""
    return "{0}%".format(int(level))


def about_model(facts) -> str:
    """The device model out of :func:`dosh.device.about`'s ordered pairs, or ``""``.

    Looked up by the ``Device`` label rather than by index: an About list that grows
    a fact in front of it would otherwise quietly put the wrong thing on the main
    page.
    """
    for label, value in facts or ():
        if label == "Device":
            return value
    return ""


def rows_of(container: Gtk.Widget) -> List[Gtk.Widget]:
    """The children of a GTK4 container, in order.

    GTK4 removed `get_children()`, so this walks `get_first_child`/`get_next_sibling`
    -- and it exists as a function because the walk is needed in two places (clearing
    a list and reading it back in a test) and getting it wrong silently empties a panel.
    """
    found: List[Gtk.Widget] = []
    child = container.get_first_child()
    while child is not None:
        following = child.get_next_sibling()  # read before any caller removes it
        found.append(child)
        child = following
    return found


def clear(container: Gtk.Widget) -> None:
    """Remove every child of ``container``."""
    for child in rows_of(container):
        container.remove(child)


class Section(Gtk.Box):
    """A heading, a switch, and a list of rows.  Both sections are this shape."""

    def __init__(self, title: str, *, icons, on_switch: Callable[[bool], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("settings-section")

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        head.add_css_class("settings-section-head")
        head.append(theme.image(*icons, size=22))
        head.append(widgets.label(title, "settings-section-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        self.switch = Gtk.Switch()
        self.switch.set_valign(Gtk.Align.CENTER)
        self.switch.connect("state-set", self._on_state_set)
        head.append(self.switch)
        self.append(head)
        self._on_switch = on_switch

        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.rows.add_css_class("settings-rows")
        # The note is a line of its own, above the rows, rather than a replacement for
        # them: "wrong password" is only useful next to the network you were joining,
        # and a list that vanishes to say so is a list you have to re-scan to read.
        self.note = widgets.label("", "settings-note")
        self.append(self.note)
        self.append(self.rows)
        self.message("…")

    def _on_state_set(self, _switch: Gtk.Switch, wanted: bool) -> bool:
        """Let the backend move the switch, not the finger.

        Returning ``True`` tells GTK *not* to apply the new state, so the switch only
        moves when a read of the real radio agrees -- the same rule the homescreen's
        tiles follow: show what the backend says, never what the tap hoped.
        """
        self._on_switch(bool(wanted))
        return True

    def set_switch(self, on: Optional[bool]) -> None:
        """Show the radio's state without re-triggering the handler."""
        if on is None:
            return
        self.switch.handler_block_by_func(self._on_state_set)
        self.switch.set_active(bool(on))
        self.switch.handler_unblock_by_func(self._on_state_set)
        self.switch.set_sensitive(True)

    def message(self, text: str) -> None:
        """One line about the list: scanning, empty, or what went wrong."""
        self.note.set_label(text)
        self.note.set_visible(bool(text))

    def show(self, rows: List[Gtk.Widget]) -> None:
        clear(self.rows)
        if not rows:
            self.message("nothing found")
            return
        self.message("")
        for row in rows:
            self.rows.append(row)


def row(title: str, subtitle: str, *, on_click=None, css: str = "") -> Gtk.Button:
    """A list row: a title, a secondary line, and optionally a tap."""
    button = Gtk.Button()
    button.set_has_frame(False)
    button.add_css_class("settings-row")
    if css:
        button.add_css_class(css)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.set_hexpand(True)
    name = widgets.label(title, "settings-row-title")
    name.set_ellipsize(Pango.EllipsizeMode.END)
    box.append(name)
    # Built even when empty: the main page's subtitles are live state that arrives a
    # second after the row does, and a row that cannot grow one has nowhere to put it.
    detail = widgets.label(subtitle, "settings-row-detail")
    detail.set_ellipsize(Pango.EllipsizeMode.END)
    detail.set_visible(bool(subtitle))
    box.append(detail)
    button.set_child(box)

    if on_click is None:
        button.set_sensitive(False)
    else:
        button.connect("clicked", lambda _button: on_click())
    return button


def detail_label(button: Gtk.Widget) -> Optional[Gtk.Label]:
    """The secondary line inside a :func:`row`, or ``None`` when the row has none."""
    box = button.get_child()
    if box is None:
        return None
    for child in rows_of(box):
        if child.has_css_class("settings-row-detail"):
            return child
    return None


def set_subtitle(button: Gtk.Widget, text: str) -> None:
    """Rewrite a row's second line in place.

    The main page's subtitles are rewritten on every refresh, so they cannot be baked
    into the row: rebuilding the row instead would throw away the very button the
    finger is aiming at.
    """
    label = detail_label(button)
    if label is None:
        return
    label.set_label(text)
    label.set_visible(bool(text))


#: How long a slider waits after the last movement before it asks the backend.
#: Short enough to feel immediate when you let go, long enough that a drag is one
#: backend call rather than a hundred.
SLIDER_SETTLE_MS = 180


class SliderEcho:
    """Whether a number the backend reported may be painted onto a slider.

    The trap, and it is the one that looks like "the slider does not work": a
    refresh reads the whole phone in one go, and `nmcli`'s scan and
    `bluetoothctl`'s listing are seconds of that -- so the brightness it carries
    can be seconds old by the time it lands, straight over a finger that has since
    chosen its own value and had it written.  The knob springs back to where it
    was, and the next drag starts from the wrong number.

    So a value is painted only when both of these hold:

    * no drag is in flight -- the number the finger will settle on has not been
      sent yet, so anything arriving now is history; and
    * the read that produced it began *after* the last apply (``reading`` hands out
      a stamp; ``applied`` moves it on) -- a stamp that no longer matches means the
      finger changed the value while that read was in flight.

    Clock-free on purpose: it counts applies rather than measuring sleeps, so the
    rule is exact, the tests are exact, and the behaviour does not depend on how
    fast the phone happens to be.
    """

    def __init__(self) -> None:
        self._stamp = 0
        self._dragging = False

    def changed(self) -> None:
        """The scale moved: a settle is scheduled, so nothing may be painted yet."""
        self._dragging = True

    def applied(self) -> None:
        """The finger let go and the backend has been asked: a new generation."""
        self._dragging = False
        self._stamp += 1

    def reading(self) -> int:
        """The stamp a read starting now belongs to, to hand back to the slider."""
        return self._stamp

    def may_paint(self, stamp: int) -> bool:
        """Whether a value from a read stamped ``stamp`` may be shown."""
        return not self._dragging and stamp == self._stamp


class Slider(Gtk.Box):
    """A 0..100 slider that asks the backend once, when the finger stops.

    A ``Gtk.Scale`` emits ``value-changed`` for every pixel of a drag.  Wired straight
    to ``wpctl`` that is a process per pixel, and wired straight to sysfs it is a
    backlight write per pixel, which is a flicker you can see.  So a change only
    *schedules* the apply, and the next change cancels the schedule: the backend
    hears the value you let go on.

    What may be *shown* is the slider's own decision, not its caller's:
    :class:`SliderEcho` owns that rule, because one control with a refresher and a
    gesture has one failure mode, and both sliders here have it.  A caller that
    reads the backend calls :meth:`reading` *before* starting the read and hands
    the stamp back with the value; a read whose stamp has moved on is refused.
    """

    def __init__(self, title: str, *, on_set: Callable[[int], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("settings-slider")
        self.append(widgets.label(title, "settings-slider-title"))
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.set_draw_value(True)
        self.scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale.set_hexpand(True)
        self.scale.add_css_class("settings-scale")
        self.append(self.scale)
        self._on_set = on_set
        self._wanted = 0
        self._pending = 0
        self._echo = SliderEcho()
        self.scale.connect("value-changed", self._on_value_changed)

    def reading(self) -> int:
        """The stamp to hand back to :meth:`set_value` for a read starting now."""
        return self._echo.reading()

    def _on_value_changed(self, _scale: Gtk.Range) -> None:
        self._wanted = int(round(self.scale.get_value()))
        self._echo.changed()
        if self._pending:
            GLib.source_remove(self._pending)
        self._pending = GLib.timeout_add(SLIDER_SETTLE_MS, self._settle)

    def _settle(self) -> bool:
        self._pending = 0
        self._echo.applied()
        self._on_set(self._wanted)
        return GLib.SOURCE_REMOVE

    def set_value(self, value: Optional[int], *, stamp: int) -> bool:
        """Show the backend's number without re-triggering the handler.

        Returns whether it was shown, because the caller must not say what was
        refused: a summary reading ``12%`` next to a panel at ``40%`` is the same
        lie in a smaller font, and a stale ``None`` must not disable a slider that
        is working perfectly well.
        """
        if not self._echo.may_paint(stamp):
            return False
        if value is None:
            self.scale.set_sensitive(False)
            return True
        self.scale.set_sensitive(True)
        self.scale.handler_block_by_func(self._on_value_changed)
        self.scale.set_value(float(int(value)))
        self.scale.handler_unblock_by_func(self._on_value_changed)
        return True


class Toggle(Gtk.Switch):
    """A switch that lets the backend move it, exactly as :meth:`Section.set_switch` does.

    The mute switch is not a radio, but it has the same trap: the tap must not move
    the switch, only the read-back may, or the panel shows what you hoped rather than
    what happened.
    """

    def __init__(self, *, on_set: Callable[[bool], None]) -> None:
        super().__init__()
        self.set_valign(Gtk.Align.CENTER)
        self._on_set = on_set
        self.connect("state-set", self._on_state_set)

    def _on_state_set(self, _switch: Gtk.Switch, wanted: bool) -> bool:
        self._on_set(bool(wanted))
        return True

    def set_state(self, on: Optional[bool]) -> None:
        """Show the backend's state without re-triggering the handler."""
        if on is None:
            self.set_sensitive(False)
            return
        self.set_sensitive(True)
        self.handler_block_by_func(self._on_state_set)
        self.set_active(bool(on))
        self.handler_unblock_by_func(self._on_state_set)


class Settings(Gtk.Application):
    """The panel, as a GApplication so ``dosh settings open`` toggles it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self.stack: Optional[Gtk.Stack] = None
        self.back_button: Optional[Gtk.Button] = None
        self.title_label: Optional[Gtk.Label] = None
        self.wifi_section: Optional[Section] = None
        self.bt_section: Optional[Section] = None
        self.volume_slider: Optional[Slider] = None
        self.mute_switch: Optional[Toggle] = None
        self.brightness_slider: Optional[Slider] = None
        self.sound_note: Optional[Gtk.Label] = None
        self.display_note: Optional[Gtk.Label] = None
        self.screen_note: Optional[Gtk.Label] = None
        self.screen_rows: Optional[Gtk.Box] = None
        self.scheme_rows: Optional[Gtk.Box] = None
        self.motion_switch: Optional[Toggle] = None
        self.appearance_note: Optional[Gtk.Label] = None
        self.about_rows: Optional[Gtk.Box] = None
        self.sheet: Optional[Gtk.Box] = None
        #: The main page's entry rows by stack page: their subtitles are live state.
        self.entries: Dict[str, Gtk.Widget] = {}
        self._busy = False
        self._pending_ssid = ""

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()
        # `dosh home` gets the panel out of the way by activating this action; it
        # must be an *action*, because activation is a D-Bus message and a flag on
        # the client never reaches the instance that owns the window (see the same
        # note in dosh/appdrawer.py).
        action = Gio.SimpleAction.new("close", None)
        action.connect("activate", lambda *_: self.hide())
        self.add_action(action)

    def do_activate(self) -> None:
        """Raise the panel -- or drop it again, if it is already up."""
        window = self._build()
        if window.get_visible():
            self.hide()
            return
        window.set_visible(True)
        window.present()
        self.refresh()

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="settings-window",
            title="dosh settings",
            size=(theme.PHONE_WIDTH, theme.PHONE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="top",
            anchors=("top", "bottom", "left", "right"),
            margins={"top": BAR_HEIGHT},
            exclusive_zone=-1,
            # The one dosh surface that takes text: a WPA password has to be typed,
            # and a surface that refuses the keyboard makes a secured network
            # unreachable -- which is the whole reason this panel exists.
            keyboard_mode="on-demand",
        )
        if layered:
            window.set_resizable(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.add_css_class("settings")
        root.append(self._header())
        # Above the stack, not inside it: a password is typed *for* a network you are
        # looking at, so the sheet has to stay put while the pages move under it.
        self.sheet = self._password_sheet()
        root.append(self.sheet)
        root.append(self._stack())
        window.set_child(root)
        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        """The title bar: where you are, the way back, and the way out.

        One header for every page rather than one per page.  The sheet sits between
        this and the stack, and a header *inside* the stack would put the sheet below
        the title on the main page and above it on every other one.
        """
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("settings-header")
        self.back_button = Gtk.Button(label="‹ Back")
        self.back_button.add_css_class("settings-back")
        self.back_button.set_visible(False)
        self.back_button.connect("clicked", lambda _button: self.show_page(PAGE_MAIN))
        header.append(self.back_button)
        self.title_label = widgets.label("Settings", "settings-title")
        header.append(self.title_label)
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

    def _stack(self) -> Gtk.Stack:
        """The main page, and one page behind each of its entries."""
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_transition_duration(180)
        self.stack.set_vexpand(True)
        self.stack.add_named(self._page(self._entries()), PAGE_MAIN)
        self.wifi_section = Section("Wi-Fi", icons=("wifi", "wifi_off"), on_switch=self._set_wifi)
        self.bt_section = Section(
            "Bluetooth", icons=("bluetooth", "bluetooth_off"), on_switch=self._set_bluetooth
        )
        self.stack.add_named(self._page(self.wifi_section), "network")
        self.stack.add_named(self._page(self.bt_section), "bluetooth")
        self.stack.add_named(self._sound_page(), "sound")
        self.stack.add_named(self._display_page(), "display")
        self.stack.add_named(self._appearance_page(), "appearance")
        self.stack.add_named(self._about_page(), "about")
        return self.stack

    def _page(self, *children: Gtk.Widget) -> Gtk.ScrolledWindow:
        """One stack page: the scroller the panel always had, around some content."""
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.add_css_class("settings-body")
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for child in children:
            body.append(child)
        scroller.set_child(body)
        return scroller

    def _entries(self) -> Gtk.Box:
        """The main page: one row per thing, each carrying its own live state."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("settings-entries")
        for page, title in ENTRIES:
            button = row(
                title,
                "",
                on_click=lambda page=page: self.show_page(page),
                css="settings-entry",
            )
            self.entries[page] = button
            box.append(button)
        return box

    def _card(self) -> Gtk.Box:
        """The card the sections use, so a new page does not look like a new app."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("settings-section")
        return card

    def _note(self) -> Gtk.Label:
        """A line for a control page to report a refusal on.  Hidden until it has one."""
        note = widgets.label("", "settings-note")
        note.set_visible(False)
        return note

    def _sound_page(self) -> Gtk.ScrolledWindow:
        """Volume and mute, in the same card shape the sections use."""
        card = self._card()
        self.volume_slider = Slider("Volume", on_set=self._set_volume)
        card.append(self.volume_slider)
        mute = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        mute.append(widgets.label("Mute", "settings-slider-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        mute.append(spacer)
        self.mute_switch = Toggle(on_set=self._set_muted)
        mute.append(self.mute_switch)
        card.append(mute)
        self.sound_note = self._note()
        card.append(self.sound_note)
        return self._page(card)

    def _display_page(self) -> Gtk.ScrolledWindow:
        card = self._card()
        self.brightness_slider = Slider("Brightness", on_set=self._set_brightness)
        card.append(self.brightness_slider)
        self.display_note = self._note()
        card.append(self.display_note)
        card.append(self._screen_timeout())
        return self._page(card)

    def _screen_timeout(self) -> Gtk.Box:
        """The screen timeout: one row per value, the one in force marked.

        Not a switch -- a timeout is a *choice*, and a phone picks one by tapping the
        number it wants.  The current value wears the orange border the connected
        network wears, and says ``current``: this is the same statement, "the one in
        force".  The rows are rebuilt on every read rather than toggled in place, so a
        value written by hand into ``screen.json`` still shows as the one in force.
        """
        block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        block.append(widgets.label("Screen timeout", "settings-slider-title"))
        self.screen_note = self._note()
        block.append(self.screen_note)
        self.screen_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        block.append(self.screen_rows)
        return block

    def _show_screen(self, seconds: Optional[int]) -> None:
        """Mark the timeout in force, or the default when nothing could be read."""
        if self.screen_rows is None:
            return
        current = screen.DEFAULT if seconds is None else int(seconds)
        clear(self.screen_rows)
        for value, text in screen.choices():
            chosen = value == current
            self.screen_rows.append(
                row(
                    text,
                    CURRENT if chosen else "",
                    on_click=lambda value=value: self._set_screen(value),
                    css="connected" if chosen else "",
                )
            )

    def _set_screen(self, seconds: int) -> None:
        """A value the finger chose: write it, then show what the file now says."""
        self._run_async(lambda: screen.write(seconds), self._after_screen)

    def _after_screen(self, result: Any) -> bool:
        ok = bool(getattr(result, "ok", False))
        if self.screen_note is not None:
            detail = "" if ok else (getattr(result, "detail", "") or "that did not work")
            self.screen_note.set_label(detail)
            self.screen_note.set_visible(bool(detail))
        self._show_screen(screen.read())
        return GLib.SOURCE_REMOVE

    def _appearance_page(self) -> Gtk.ScrolledWindow:
        """The two things that change how the shell *looks*: the scheme, and motion.

        Not radios and checkboxes -- the same rows the screen timeout uses, and the same
        switch mute uses -- because it is the same panel, and because the scheme that is
        in force gets the orange border the connected network has: one convention for
        "this is the one selected" across every page.
        """
        card = self._card()
        card.append(widgets.label("Scheme", "settings-slider-title"))
        self.scheme_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.append(self.scheme_rows)
        card.append(
            widgets.label(
                "other surfaces pick this up when they next open",
                "settings-row-detail",
            )
        )

        motion = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        motion.append(widgets.label("Reduce motion", "settings-slider-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        motion.append(spacer)
        self.motion_switch = Toggle(on_set=self._set_reduce_motion)
        motion.append(self.motion_switch)
        card.append(motion)
        card.append(
            widgets.label(
                "turns off dosh's own animations, and GTK's",
                "settings-row-detail",
            )
        )

        self.appearance_note = self._note()
        card.append(self.appearance_note)
        return self._page(card)

    def _show_appearance(self, settings: appearance.Settings) -> None:
        """Mark the scheme in force, and set the motion switch, from the file."""
        if self.scheme_rows is not None:
            clear(self.scheme_rows)
            for name in appearance.SCHEMES:
                chosen = name == settings.scheme
                self.scheme_rows.append(
                    row(
                        name.capitalize(),
                        CURRENT if chosen else "",
                        on_click=lambda name=name: self._set_scheme(name),
                        css="connected" if chosen else "",
                    )
                )
        if self.motion_switch is not None:
            self.motion_switch.set_state(settings.reduce_motion)

    def _set_scheme(self, name: str) -> None:
        self._after_appearance(appearance.write(scheme=name))

    def _set_reduce_motion(self, wanted: bool) -> None:
        self._after_appearance(appearance.write(reduce_motion=wanted))

    def _after_appearance(self, result: Any) -> None:
        """Report a refusal, and otherwise re-theme *this* panel on the spot.

        Only this panel: every other surface is its own process, and reads the scheme
        when it builds its stylesheet.  That is why the page says so out loud instead of
        pretending the change is instant everywhere.
        """
        ok = bool(getattr(result, "ok", False))
        if self.appearance_note is not None:
            detail = "" if ok else (getattr(result, "detail", "") or "that did not work")
            self.appearance_note.set_label(detail)
            self.appearance_note.set_visible(bool(detail))
        if ok:
            theme.install_css()
        self._show_appearance(appearance.read())

    def _about_page(self) -> Gtk.ScrolledWindow:
        card = self._card()
        self.about_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.append(self.about_rows)
        return self._page(card)

    def show_page(self, page: str) -> None:
        """Move the stack, and make the header say where you are and how to leave."""
        if self.stack is not None:
            self.stack.set_visible_child_name(page)
        if self.title_label is not None:
            self.title_label.set_label(PAGE_TITLES.get(page, "Settings"))
        if self.back_button is not None:
            # Only on a page you had to leave: on the main page the close button is
            # the only exit, and a Back that goes nowhere is a lie.
            self.back_button.set_visible(page != PAGE_MAIN)

    def _password_sheet(self) -> Gtk.Box:
        """The inline prompt for a secured network.

        Inline, not a dialog: a dialog is a second surface with its own window rules
        and its own idea of where the keyboard goes, and this panel is already a
        surface that can take text.  Hidden until a network needs it.
        """
        sheet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sheet.add_css_class("password-sheet")
        self.sheet_title = widgets.label("", "password-title")
        sheet.append(self.sheet_title)
        self.password = Gtk.PasswordEntry()
        self.password.set_show_peek_icon(True)
        self.password.set_property("placeholder-text", "password")
        self.password.add_css_class("password-entry")
        self.password.connect("activate", lambda _entry: self._connect_with_password())
        sheet.append(self.password)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        connect = Gtk.Button(label="Connect")
        connect.add_css_class("password-go")
        connect.connect("clicked", lambda _button: self._connect_with_password())
        cancel = Gtk.Button(label="Cancel")
        cancel.add_css_class("password-cancel")
        cancel.connect("clicked", lambda _button: self.hide_sheet())
        actions.append(connect)
        actions.append(cancel)
        sheet.append(actions)
        sheet.set_visible(False)
        return sheet

    # -- reading ----------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the radios, both lists, the sound and the screen, off the loop."""
        if self._busy:
            return
        self._busy = True
        for section in (self.wifi_section, self.bt_section):
            if section is not None:
                section.message("scanning…")

        def work() -> dict:
            return {
                "wifi_on": network.wireless_enabled(),
                "wifi": network.available(),
                "bt_on": bluetooth.powered(),
                "devices": bluetooth.known(),
                "volume": device.volume(),
                "muted": device.muted(),
                "brightness": device.brightness(),
                "screen": screen.read(),
                "about": device.about(),
            }

        # Stamped *now*, before the first backend call: this read is seconds long (an
        # `nmcli` scan, then a `bluetoothctl` listing), and a value read at the start
        # of it is old by the time it lands.  A stamp that no longer matches means the
        # finger chose a value in between, and this answer is history -- see
        # SliderEcho, and the note in tests/test_settings.py that keeps it honest.
        stamps = (
            self.volume_slider.reading() if self.volume_slider else 0,
            self.brightness_slider.reading() if self.brightness_slider else 0,
        )
        self._run_async(work, lambda result: self._apply(result, *stamps))

    def _apply(self, result: Any, sound_stamp: int, display_stamp: int) -> bool:
        self._busy = False
        if not isinstance(result, dict):
            for section in (self.wifi_section, self.bt_section):
                if section is not None:
                    section.message("unavailable")
            return GLib.SOURCE_REMOVE
        if self.wifi_section is not None:
            self.wifi_section.set_switch(result["wifi_on"])
            self.wifi_section.show([self._network_row(ap) for ap in result["wifi"]])
            if result["wifi_on"] is False:
                self.wifi_section.message("Wi-Fi is off")
        if self.bt_section is not None:
            self.bt_section.set_switch(result["bt_on"])
            # `known`, not `device`: the module of that name is what reads the volume
            # and the screen, and a loop variable would shadow it in this scope.
            self.bt_section.show([self._device_row(known) for known in result["devices"]])
            if result["bt_on"] is False:
                self.bt_section.message("Bluetooth is off")
        self._show_summaries(result)
        self._show_sound(result.get("volume"), result.get("muted"), sound_stamp)
        self._show_display(result.get("brightness"), display_stamp)
        self._show_screen(result.get("screen"))
        self._show_appearance(appearance.read())
        self._show_about(result.get("about") or [])
        return GLib.SOURCE_REMOVE

    def _show_summaries(self, data: dict) -> None:
        """Say what the main page's entries are now, from one read of the phone.

        Only the entries this one read is the whole answer for.  Sound and Display
        are *not* here: their subtitles belong to their sliders, which refuse a
        stale number outright, and setting them here as well is how the main page
        would end up saying ``85%`` about a panel the finger has taken to ``20%``.
        """
        self.set_summary("network", network_summary(data.get("wifi_on"), data.get("wifi")))
        self.set_summary("bluetooth", bluetooth_summary(data.get("bt_on"), data.get("devices")))
        self.set_summary("about", about_model(data.get("about")))

    def set_summary(self, page: str, text: str) -> None:
        """Rewrite one main-page entry's subtitle."""
        button = self.entries.get(page)
        if button is not None:
            set_subtitle(button, text)

    def _show_sound(self, level: Optional[int], muted: Optional[bool], stamp: int) -> None:
        painted = True
        if self.volume_slider is not None:
            painted = self.volume_slider.set_value(level, stamp=stamp)
        if painted:
            if self.mute_switch is not None:
                self.mute_switch.set_state(muted)
            self.set_summary("sound", volume_summary(level, muted))

    def _show_display(self, level: Optional[int], stamp: int) -> None:
        if self.brightness_slider is not None:
            if not self.brightness_slider.set_value(level, stamp=stamp):
                return
        self.set_summary("display", brightness_summary(level))

    def _show_about(self, facts) -> None:
        if self.about_rows is None:
            return
        clear(self.about_rows)
        for label, value in facts:
            self.about_rows.append(row(label, value, on_click=None))

    def _network_row(self, access_point) -> Gtk.Button:
        return row(
            access_point.ssid,
            network_label(access_point),
            on_click=lambda: self._choose(access_point),
            css="connected" if access_point.in_use else "",
        )

    def _device_row(self, device) -> Gtk.Button:
        return row(
            device.name or device.address,
            "{0}  {1}".format(device_label(device), device.address),
            on_click=lambda: self._act(device),
            css="connected" if device.connected else "",
        )

    # -- actions ----------------------------------------------------------

    def _choose(self, access_point) -> None:
        """Join it, or ask for the password first."""
        if is_open(access_point):
            self._join(access_point.ssid, None)
            return
        self.show_sheet(access_point.ssid)

    def show_sheet(self, ssid: str) -> None:
        """Ask for a password, and raise the keyboard to type it.

        Raising the keyboard here rather than hoping the compositor notices: dosh's
        keyboard button is on the bar, and a phone whose keyboard is a separate
        application should not need two taps to enter one password.
        """
        self._pending_ssid = ssid
        if self.sheet is not None:
            self.sheet_title.set_label("Password for {0}".format(ssid))
            self.password.set_text("")
            self.sheet.set_visible(True)
            self.password.grab_focus()
        util.spawn_dosh("osk", "on")

    def hide_sheet(self) -> None:
        self._pending_ssid = ""
        if self.sheet is not None:
            self.sheet.set_visible(False)

    def _connect_with_password(self) -> None:
        ssid = self._pending_ssid
        password = self.password.get_text()
        self.hide_sheet()
        if ssid:
            self._join(ssid, password)


    def _join(self, ssid: str, password: Optional[str]) -> None:
        section = self.wifi_section
        if section is not None:
            section.message("joining {0}…".format(ssid))

        def work():
            return network.connect(ssid, password)

        self._run_async(work, lambda result: self._after(section, result, refresh=True))

    def _set_wifi(self, wanted: bool) -> None:
        section = self.wifi_section
        if section is not None:
            section.message("turning Wi-Fi {0}…".format("on" if wanted else "off"))

        def work():
            return network.set_wireless(wanted)

        self._run_async(work, lambda result: self._after(section, result, refresh=True))

    def _set_bluetooth(self, wanted: bool) -> None:
        section = self.bt_section
        if section is not None:
            section.message("turning Bluetooth {0}…".format("on" if wanted else "off"))

        def work():
            return bluetooth.set_powered(wanted)

        self._run_async(work, lambda result: self._after(section, result, refresh=True))

    def _act(self, device) -> None:
        """What a tap on a device means, given what it already is."""
        section = self.bt_section
        if device.connected:
            verb, call = "disconnecting from", lambda: bluetooth.disconnect(device.address)
        elif device.paired:
            verb, call = "connecting to", lambda: bluetooth.connect(device.address)
        else:
            verb, call = "pairing with", lambda: bluetooth.pair(device.address)
        if section is not None:
            section.message("{0} {1}…".format(verb, device.name or device.address))

        self._run_async(call, lambda result: self._after(section, result, refresh=True))

    def _set_volume(self, percent: int) -> None:
        """A slider that has settled: one ``wpctl`` call, then read the sink back."""

        def work():
            return device.set_volume(percent)

        self._run_async(work, lambda result: self._after_control("sound", result))

    def _set_muted(self, want_muted: bool) -> None:
        def work():
            return device.set_muted(want_muted)

        self._run_async(work, lambda result: self._after_control("sound", result))

    def _set_brightness(self, percent: int) -> None:
        def work():
            return device.set_brightness(percent)

        self._run_async(work, lambda result: self._after_control("display", result))

    def _after_control(self, page: str, result: Any) -> bool:
        """Say what a control did, then re-read just that one thing.

        Not a full :meth:`refresh`: a slider's value is not worth a Wi-Fi scan, and a
        full refresh would rebuild the network list under a finger still on it.
        """
        note = self.sound_note if page == "sound" else self.display_note
        ok = bool(getattr(result, "ok", False))
        if note is not None:
            detail = "" if ok else (getattr(result, "detail", "") or "that did not work")
            note.set_label(detail)
            note.set_visible(bool(detail))
        if page == "sound":
            self._read_sound()
        else:
            self._read_brightness()
        return GLib.SOURCE_REMOVE

    def _read_sound(self) -> None:
        stamp = self.volume_slider.reading() if self.volume_slider else 0

        def work() -> dict:
            return {"volume": device.volume(), "muted": device.muted()}

        self._run_async(work, lambda result: self._after_sound(result, stamp))

    def _after_sound(self, result: Any, stamp: int) -> bool:
        if isinstance(result, dict):
            self._show_sound(result.get("volume"), result.get("muted"), stamp)
        return GLib.SOURCE_REMOVE

    def _read_brightness(self) -> None:
        stamp = self.brightness_slider.reading() if self.brightness_slider else 0
        self._run_async(device.brightness, lambda result: self._after_brightness(result, stamp))

    def _after_brightness(self, result: Any, stamp: int) -> bool:
        self._show_display(result if isinstance(result, int) else None, stamp)
        return GLib.SOURCE_REMOVE

    def _after(self, section: Optional[Section], result: Any, *, refresh: bool = False) -> bool:
        """Show what the backend said, then re-read if a state may have changed."""
        ok = bool(getattr(result, "ok", False))
        if section is not None:
            section.message("" if ok else (getattr(result, "detail", "") or "that did not work"))
        if refresh:
            self.refresh()
        return GLib.SOURCE_REMOVE


    # -- plumbing ---------------------------------------------------------

    def _run_async(self, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
        """Run a blocking backend call off the main loop, apply it on the loop."""
        import threading

        def runner() -> None:
            try:
                result: Any = work()
            except Exception as error:  # a backend must never kill the panel
                result = error
            GLib.idle_add(done, result)

        threading.Thread(target=runner, daemon=True, name="dosh-settings").start()

    def _on_close(self) -> None:
        self.hide()
        util.spawn_dosh("home")

    def hide(self) -> None:
        self.hide_sheet()
        # Back to the main page, always: the panel is a thing you open to look at the
        # five entries, and reopening it onto the page you left is a panel that looks
        # like it never closed.
        self.show_page(PAGE_MAIN)
        if self.window is not None:
            self.window.set_visible(False)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh settings open`` (and ``dosh settings close``)."""
    import sys

    if theme.display_missing():
        util.log("dosh settings needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    return theme.run_application(Settings(), [sys.argv[0]])


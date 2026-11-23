"""The settings panel: the things a homescreen of toggles cannot do.

dosh's homescreen can turn Wi-Fi and Bluetooth *on and off*, and that was enough
while phosh was there, because phosh's quick settings had the pickers behind them.
On a phone running dosh alone there is now no way anywhere on the device to choose a
network or pair a pair of headphones: the radios are on, the lists are not, and a
toggle is not a connection.  This is that missing half.

Three decisions worth stating, because each one is a thing that would otherwise be
re-litigated in a bug report:

* **One scroll, two sections, no tabs.**  Wi-Fi and Bluetooth are each a heading, a
  switch and a list.  A phone has room for that at a glance, and a tab bar is a
  navigation cost paid every time for a screen you visit rarely.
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

The plumbing lives in :mod:`dosh.network` and :mod:`dosh.bluetooth`; this module is
only the surface.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from dosh import bluetooth, network, theme, util, widgets  # noqa: E402
from dosh.homescreen import BAR_HEIGHT  # noqa: E402  (the panel starts below the bar)

APPLICATION_ID = "io.dosh.Settings"
LAYER_NAMESPACE = "dosh-settings"

#: A row's secondary line, as plain ASCII.  No lock glyphs and no signal bars: the
#: phone's fonts have no Nerd Font glyphs (its session runs DOSH_BAR_ASCII=1 for
#: exactly that reason) and a missing glyph is a tofu box.
OPEN_NETWORK = "open"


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
    if subtitle:
        detail = widgets.label(subtitle, "settings-row-detail")
        detail.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(detail)
    button.set_child(box)

    if on_click is None:
        button.set_sensitive(False)
    else:
        button.connect("clicked", lambda _button: on_click())
    return button


class Settings(Gtk.Application):
    """The panel, as a GApplication so ``dosh settings open`` toggles it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self.wifi_section: Optional[Section] = None
        self.bt_section: Optional[Section] = None
        self.sheet: Optional[Gtk.Box] = None
        self._busy = False
        self._pending_ssid = ""

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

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
        self.sheet = self._password_sheet()
        root.append(self.sheet)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.add_css_class("settings-body")
        self.wifi_section = Section("Wi-Fi", icons=("wifi", "wifi_off"), on_switch=self._set_wifi)
        self.bt_section = Section(
            "Bluetooth", icons=("bluetooth", "bluetooth_off"), on_switch=self._set_bluetooth
        )
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.append(self.wifi_section)
        body.append(self.bt_section)
        scroller.set_child(body)
        root.append(scroller)
        window.set_child(root)
        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("settings-header")
        header.append(widgets.label("Settings", "settings-title"))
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
        """Re-read both radios and both lists, off the main loop."""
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
            }

        self._run_async(work, self._apply)

    def _apply(self, result: Any) -> bool:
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
            self.bt_section.show([self._device_row(device) for device in result["devices"]])
            if result["bt_on"] is False:
                self.bt_section.message("Bluetooth is off")
        return GLib.SOURCE_REMOVE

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
        if self.window is not None:
            self.window.set_visible(False)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh settings open``."""
    import sys

    if theme.display_missing():
        util.log("dosh settings needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    return theme.run_application(Settings(), [sys.argv[0]])


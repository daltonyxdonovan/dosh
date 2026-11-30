"""The homescreen: a clock, a terminal, the switches, and the app drawer.

Bare on purpose.  dosh exists to get you into ptyxis, to raise the keyboard, to kill
the radios, and to reach everything else through one drawer -- not through a menu
hierarchy.  Everything here is one tap, thumb-sized, and reads its state from the
real backend rather than from a saved preference.

Two things that used to be here and are deliberately not:

* **A Lock tile.**  The power button locks the session (the port's
  ``tools/screen-idle.py`` watches the input device for ``KEY_POWER`` and calls
  ``loginctl lock-sessions``, which is what logind's own ``HandlePowerKey=lock``
  cannot do while a session inhibits the key), so a tile for it was a second way to
  do what the hardware already does.
* **A second way to launch things.**  The drawer is one tile, not a grid of
  favourites; a favourite is a thing you maintain, and the point of the drawer is
  that it needs no maintenance at all.

Backend reads and toggles run on worker threads and apply their result on the
main loop: a D-Bus call that stalls should never make a tap feel dead.

Two rules about *leaving* this screen, because getting them wrong is what a
flicker is made of:

* the homescreen is hidden for an ordinary **window** (the terminal) and only
  then: a window cannot be stacked above a layer surface, so nothing else would
  uncover it;
* it is *not* hidden for another dosh surface (Settings, the app drawer).  Those
  are ``top``-layer surfaces too and the one mapped last is the one on top, so the
  new surface covers the homescreen by itself.  Hiding first used to leave one
  frame with nothing on the screen at all -- whatever was underneath showed
  through -- which read as the shell breaking for a blink.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, List, Optional, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

from dosh import backends, network, theme, traffic, util, widgets  # noqa: E402
from dosh.backends import State  # noqa: E402
from dosh.store import Store  # noqa: E402

APPLICATION_ID = "io.dosh.Homescreen"
LAYER_NAMESPACE = "dosh-homescreen"

#: How much of the top edge the bar owns, in logical pixels: the homescreen is a
#: TOP-layer surface anchored to the top edge, exactly like the bar, and Hyprland
#: does not push one out of the other's exclusive zone -- so the homescreen simply
#: starts below the bar (measured: with no margin the bar was there and invisible).
#: Keep this equal to ``height`` in ``data/waybar/config.jsonc``.
BAR_HEIGHT = 62


def osk_with_terminal() -> bool:
    """Whether launching the terminal should raise the on-screen keyboard too.

    A phone with no physical keyboard needs it; a phone with one docked does not.  So
    it is a setting (``DOSH_OSK_WITH_TERMINAL=1``) rather than a behaviour, and the
    phone sets it and says why.
    """
    return util.parse_bool(os.environ.get("DOSH_OSK_WITH_TERMINAL")) is True

#: How often the clock and the switch states are re-read while visible.
TICK_SECONDS = 5

#: How long the connected network's name is trusted before asking ``nmcli`` again.
#: Measured on the phone: ``nmcli -t ... device wifi list`` is an *active scan* and
#: took 3.5 s, so asking on every tick would have the radio scanning continuously
#: and the Wi-Fi tile lagging everything else on the screen by three seconds.
SSID_SECONDS = 30

CLOCK_FORMAT = "%H:%M"
DATE_FORMAT = "%A %-d %B"


def tile_icon(icons: Sequence[str], off: bool) -> str:
    """Which icon a tile shows in this state, or ``""`` for "leave it alone".

    A tile is handed its icons as ``(on, off)`` -- ``("wifi", "wifi_off")`` --
    because a square that looks identical with the radio off is a square that
    lies: the icon is the first thing the eye checks and it was the last thing
    that changed.  The first candidate is the on-state icon and the second the
    off-state one, and each falls back to the other when the theme has neither, so
    this can never leave a tile without an icon.  A tile with one icon (the
    terminal, the drawer, the traffic readout) keeps it.
    """
    if len(icons) < 2:
        return ""
    first, second = icons[0], icons[1]
    wanted, fallback = (second, first) if off else (first, second)
    return theme.icon_name(wanted, fallback)


class Tile(Gtk.Button):
    """A thumb-sized button with an icon, a title, and a state line."""

    def __init__(
        self,
        icons: Sequence[str],
        title: str,
        *,
        subtitle: str = "",
        hero: bool = False,
        css_classes: Sequence[str] = (),
        on_click: Optional[Callable[[Gtk.Button], None]] = None,
    ) -> None:
        super().__init__()
        self.set_has_frame(False)
        self.add_css_class("tile")
        if hero:
            self.add_css_class("hero")
        for name in css_classes:
            self.add_css_class(name)

        layout = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        layout.set_valign(Gtk.Align.CENTER)
        self._icons = tuple(icons)
        self._icon_name = ""
        self._icon = theme.image(*icons, size=34 if hero else 24, css_class="tile-icon")
        layout.append(self._icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_valign(Gtk.Align.CENTER)
        # Ellipsised labels keep the tile's *minimum* width small, which is what
        # lets the whole screen fit a 412dp phone instead of overflowing it.
        text.set_hexpand(True)
        self._title = widgets.label(title, "tile-title")
        self._title.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(self._title)
        self._subtitle = widgets.label(subtitle, "tile-subtitle")
        self._subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(self._subtitle)
        layout.append(text)
        self.set_child(layout)

        if on_click is not None:
            self.connect("clicked", on_click)

    def set_subtitle(self, text: str) -> None:
        self._subtitle.set_label(text)

    def set_off(self, off: bool) -> None:
        """Dim the tile, and show the off spelling of its icon if it has one."""
        if off:
            self.add_css_class("off")
        else:
            self.remove_css_class("off")
        name = tile_icon(self._icons, off)
        # Compared before setting: this runs on every five-second refresh, and an
        # icon that is already right does not need to be re-resolved.
        if name and name != self._icon_name:
            self._icon_name = name
            self._icon.set_from_icon_name(name)

    def apply_state(self, state: State) -> None:
        """Show what a backend actually reports."""
        detail = state.detail if not state.known else ""
        subtitle = state.label
        if detail:
            subtitle = "{0} \u00b7 {1}".format(state.label, detail)
        self.set_subtitle(subtitle)
        self.set_off(state.present and state.enabled is False)


class Homescreen(Gtk.Application):
    """The homescreen, as a GApplication so ``dosh home`` toggles it."""

    def __init__(self, store: Optional[Store] = None) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.store = store if store is not None else Store()
        self.window: Optional[Gtk.Window] = None
        self.clock_label: Optional[Gtk.Label] = None
        self.date_label: Optional[Gtk.Label] = None
        self.tiles: dict = {}
        self._tick_source = 0
        self._busy = False
        # The connected network's name, and when it was last read: see _read_ssid.
        self._current_ssid = ""
        self._ssid_at = 0.0

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

    def do_activate(self) -> None:
        """Show the homescreen.

        Idempotent on purpose.  It used to toggle, and on a phone that is a trap:
        the bar's home button and the bottom handle both mean *go home*, so a
        second tap on either used to hide the homescreen and leave a grey screen
        with nothing left to press.  What leaves the homescreen is launching (or
        switching to) the terminal from it, and the lock the power button raises;
        the app drawer and Settings cover it and leave it where it is.
        """
        window = self._build()
        self._update_clock()
        window.set_visible(True)
        window.present()
        self._refresh()

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="homescreen-window",
            title="dosh",
            size=(theme.PHONE_WIDTH, theme.PHONE_HEIGHT),
        )
        # Layer TOP with no exclusive zone: it floats over the desktop when
        # shown, and does not reserve space from anybody when hidden.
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
            # A layer surface is sized by the compositor, but a GtkWindow only
            # accepts a size it has not vetoed itself: `make_window` builds these
            # non-resizable, which keeps the 412x800 default and leaves the
            # homescreen as a column in the corner on any panel wider than a
            # 412dp phone (measured on a Pixel 8: an 824x1600px sheet in the
            # top-left of a 1080x2400 panel).  The size *request* is still 412px,
            # so the sheet cannot be squeezed narrower than a phone; letting the
            # compositor grow it is what makes the anchors mean anything.
            window.set_resizable(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.add_css_class("homescreen")
        root.append(self._header())
        root.append(self._tile_grid())
        root.append(self._footer())
        window.set_child(root)

        if not self._tick_source:
            self._tick_source = GLib.timeout_add_seconds(TICK_SECONDS, self._on_tick)
        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        """The clock, and the way into Settings.

        Settings is deliberately *not* a tile.  The tiles are the things you reach
        for constantly -- a terminal, the radios, the drawer -- and a settings panel
        is the one you visit when something is wrong, which is exactly the button
        that belongs in a corner.  Top right of the homescreen, above everything
        else that lives here, so it is findable without being in the way.
        """
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("home-header")
        clock = self._clock_block()
        clock.set_hexpand(True)
        header.append(clock)
        header.append(
            widgets.icon_button(
                "settings",
                size=26,
                tooltip="Settings: Wi-Fi, Bluetooth",
                on_click=self._on_settings,
            )
        )
        return header

    def _clock_block(self) -> Gtk.Box:
        block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        block.add_css_class("clock-block")
        self.clock_label = widgets.label("", "clock")
        self.date_label = widgets.label("", "date")
        block.append(self.clock_label)
        block.append(self.date_label)
        return block

    def _tile_grid(self) -> Gtk.Grid:
        grid = Gtk.Grid()
        grid.add_css_class("tiles")
        grid.set_row_spacing(10)
        grid.set_column_spacing(10)
        grid.set_column_homogeneous(True)
        grid.set_valign(Gtk.Align.CENTER)
        grid.set_vexpand(True)

        terminal = Tile(
            ("terminal",),
            "Terminal",
            # The resolved terminal, not the literal "ptyxis": DOSH_TERMINAL is a
            # supported override, and a tile that names the wrong program is worse
            # than one that names none.
            subtitle=backends.terminal_argv()[0],
            hero=True,
            css_classes=("terminal",),
            on_click=self._on_terminal,
        )
        self.tiles["terminal"] = terminal
        grid.attach(terminal, 0, 0, 2, 1)

        notifications = Tile(
            ("bell", "bell_off"),
            "Notifications",
            subtitle="",
            on_click=self._on_notifications,
        )
        wifi = Tile(("wifi", "wifi_off"), "Wi-Fi", subtitle="", on_click=self._on_wifi)
        bluetooth = Tile(
            ("bluetooth", "bluetooth_off"),
            "Bluetooth",
            subtitle="",
            on_click=self._on_bluetooth,
        )
        apps_tile = Tile(
            ("apps",),
            "Apps",
            subtitle="",
            on_click=self._on_apps,
        )
        # The Keyboard tile used to live here, and it was a button for a gesture
        # the bar already owns: the bar carries a keyboard toggle that works with a
        # terminal in front, which is where you actually want one, so the tile was
        # a second way to do the one thing on the screen that had two.  In its place:
        # the traffic counters, which nothing else shows.
        traffic_tile = Tile(
            ("traffic",),
            "Traffic",
            subtitle="",
            css_classes=("quiet", "traffic"),
            on_click=self._on_settings,
        )
        self.tiles.update(
            {
                "notifications": notifications,
                "wifi": wifi,
                "bluetooth": bluetooth,
                "apps": apps_tile,
                "traffic": traffic_tile,
            }
        )
        grid.attach(notifications, 0, 1, 1, 1)
        # The readout and the drawer swap rows: the counter takes the half tile
        # beside Notifications, the drawer entry takes the full-width row the
        # counter used to have.  The numbers still have to be readable, which is
        # why traffic.summary() now renders "TX 3.7MB RX 12.4KB" -- eighteen
        # columns or fewer -- instead of the twenty-two a full-width tile could
        # afford.
        grid.attach(traffic_tile, 1, 1, 1, 1)
        grid.attach(wifi, 0, 2, 1, 1)
        grid.attach(bluetooth, 1, 2, 1, 1)
        grid.attach(apps_tile, 0, 3, 2, 1)
        return grid

    def _footer(self) -> Gtk.Box:
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        footer.add_css_class("footer")
        footer.append(widgets.label("dosh", "wordmark"))
        return footer

    # -- actions ---------------------------------------------------------

    def _on_terminal(self, _button: Gtk.Button) -> None:
        """Give me the terminal -- the open one if there is one, else a new one.

        ``backends.show_terminal`` does the looking (and says why it cannot when
        there is no compositor to ask).  It runs off the main loop like every other
        backend call: two ``hyprctl`` round trips are about 70 ms here and a tap
        should not wait even for that, let alone for a compositor that has stopped
        answering.
        """
        self._run_async(backends.show_terminal, self._terminal_ready)

    def _terminal_ready(self, result: Any) -> bool:
        if not isinstance(result, backends.State) or not result.present:
            detail = result.detail if isinstance(result, backends.State) else str(result)
            self.tiles["terminal"].set_subtitle(detail)
            util.warn(detail)
            return GLib.SOURCE_REMOVE
        if osk_with_terminal():
            # A terminal on a phone with no keyboard: raising the keyboard with it is
            # the difference between a terminal and a screenshot of one.
            util.spawn_dosh("osk", "on")
        self._hide_for_window()
        return GLib.SOURCE_REMOVE

    def _on_notifications(self, _button: Gtk.Button) -> None:
        """Ask the running panel to toggle itself (a sheet over this screen)."""
        util.spawn_dosh("notify", "toggle")

    def _on_settings(self, _button: Gtk.Button) -> None:
        """Open the settings panel.

        Spawned rather than called, like every other surface dosh owns: the panel
        is its own application (so a second `dosh settings` raises the running one
        instead of stacking another), and the homescreen must not block behind it.

        Deliberately *not* followed by hiding the homescreen.  Settings is a
        ``top``-layer surface like this one and the one mapped last is the one on
        top, so it covers the homescreen on its own; hiding first would leave one
        frame with nothing on screen and whatever window was underneath showing
        through -- the flicker the owner saw.  (It also means the panel no longer
        has to raise the homescreen again when it closes: it was never hidden.)
        """
        util.spawn_dosh("settings", "open")

    def _on_wifi(self, _button: Gtk.Button) -> None:
        self._set_subtitle("wifi", "..")
        self._run_async(backends.Wifi.toggle, lambda result: self._apply("wifi", result))

    def _on_bluetooth(self, _button: Gtk.Button) -> None:
        self._set_subtitle("bluetooth", "..")
        self._run_async(
            backends.Bluetooth.toggle, lambda result: self._apply("bluetooth", result)
        )

    def _on_apps(self, _button: Gtk.Button) -> None:
        """Show the app drawer.

        The drawer is a full-screen ``top``-layer surface anchored just below the
        bar: it covers this screen by itself, and hiding the homescreen first was
        only ever visible as the one frame between the two.  The drawer's close
        button raises the homescreen anyway, so "back to the homescreen" still
        means what it says.
        """
        util.spawn_dosh("apps", "open")

    def _hide_for_window(self) -> None:
        """Get out of the way of an ordinary window, and only of a window.

        A window is not a layer surface: it cannot be stacked above one, so a
        terminal would come up *behind* the homescreen.  That is the reason this
        exists -- not "the screen is changing".
        """
        if self.window is not None:
            self.window.set_visible(False)

    # -- live state ------------------------------------------------------

    def _run_async(self, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
        """Run a blocking backend call off the main loop, apply it on the loop."""

        def runner() -> None:
            try:
                result: Any = work()
            except Exception as error:  # a backend must never kill the shell
                result = error
            GLib.idle_add(done, result)

        threading.Thread(target=runner, daemon=True, name="dosh-backend").start()

    def _apply(self, name: str, result: Any) -> bool:
        tile = self.tiles.get(name)
        if tile is not None:
            if isinstance(result, State):
                self._show_state(name, result)
            else:
                tile.set_subtitle("unavailable")
                util.warn("{0} toggle failed: {1}".format(name, result))
        if name in {"wifi", "bluetooth"}:
            self._update_badge()
        return GLib.SOURCE_REMOVE

    def _show_state(self, name: str, state: State) -> None:
        """Put one backend's state on its tile, with the one tile-specific twist."""
        tile = self.tiles.get(name)
        if tile is None:
            return
        tile.apply_state(state)
        if name == "wifi" and state.known and state.enabled and self._current_ssid:
            # A connected phone's Wi-Fi tile names the network.  "On" is already
            # visible from the icon and the dimming; the name is the thing nobody
            # can work out by looking.  With no name -- radio off, not associated,
            # or nmcli not answering -- apply_state's On/Off stands, so a failed
            # lookup can never leave the tile blank.
            tile.set_subtitle(self._current_ssid)

    def _set_subtitle(self, name: str, text: str) -> None:
        tile = self.tiles.get(name)
        if tile is not None:
            tile.set_subtitle(text)

    def _read_ssid(self, wifi: Optional[State]) -> str:
        """The connected network's name, asked at most once per ``SSID_SECONDS``.

        Runs on the refresh worker thread, never on the main loop.  ``nmcli``'s
        scan is the expensive part of that call (3.5 s measured on this phone), so
        the answer is cached and a radio that is off is not asked at all -- there
        is no network to name, and the cache is dropped so that turning Wi-Fi back
        on reads the name again instead of showing yesterday's.
        """
        if wifi is None or not wifi.known or not wifi.enabled:
            self._ssid_at = 0.0
            self._current_ssid = ""
            return ""
        now = time.monotonic()
        if self._ssid_at and now - self._ssid_at < SSID_SECONDS:
            return self._current_ssid
        try:
            ssid = network.current()
        except Exception as error:  # a name is never worth taking the shell down
            util.warn("wifi: {0}".format(error))
            ssid = ""
        self._current_ssid = ssid
        self._ssid_at = time.monotonic()
        return ssid

    def _refresh(self) -> None:
        """Re-read the switches, the counters and the badge, off the main loop."""
        if self._busy:
            return
        self._busy = True

        def work() -> dict:
            # The counters are read here rather than on the main loop for the same
            # reason the D-Bus calls are: this runs every TICK_SECONDS, and a
            # sysfs read that stalls must not stall a tap.  The SSID rides along
            # for the same reason, and costs nothing but a cache lookup most ticks.
            try:
                counters = traffic.summary()
            except Exception as error:  # a stat is never worth taking the shell down
                counters = traffic.NO_COUNTERS
                util.warn("traffic: {0} ({1})".format(error, traffic.unavailable_reason()))
            states = backends.all_states()
            return {
                "states": states,
                "badge": self.store.badge(),
                "counters": counters,
                "ssid": self._read_ssid(states.get("wifi")),
            }

        def done(result: Any) -> bool:
            self._busy = False
            if isinstance(result, dict):
                # The name is stored before the states are applied: _show_state
                # reads it, and a fresh name with a stale tile is a lie for a tick.
                self._current_ssid = result["ssid"]
                for name, state in result["states"].items():
                    self._show_state(name, state)
                self._set_badge(result["badge"])
                self._set_traffic(result["counters"])
            return GLib.SOURCE_REMOVE

        def runner() -> None:
            try:
                result: Any = work()
            except Exception as error:
                result = error
            GLib.idle_add(done, result)

        threading.Thread(target=runner, daemon=True, name="dosh-status").start()

    def _update_badge(self) -> None:
        self._set_badge(self.store.badge())

    def _set_badge(self, count: int) -> None:
        tile = self.tiles.get("notifications")
        if tile is not None:
            tile.set_subtitle("none" if not count else "{0} waiting".format(count))
            tile.set_off(not count)

    def _set_traffic(self, text: str) -> None:
        """Show the counters.

        Never dimmed, unlike a radio that is off: traffic is a reading rather than a
        switch, and greying out a number says something it does not mean.
        """
        tile = self.tiles.get("traffic")
        if tile is not None:
            tile.set_subtitle(text)

    def _update_clock(self) -> None:
        now = time.localtime()
        if self.clock_label is not None:
            self.clock_label.set_label(time.strftime(CLOCK_FORMAT, now))
        if self.date_label is not None:
            self.date_label.set_label(time.strftime(DATE_FORMAT, now))

    def _on_tick(self) -> bool:
        if self.window is not None and self.window.get_visible():
            self._update_clock()
            self._refresh()
        return GLib.SOURCE_CONTINUE


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh home`` (and the homescreen service)."""
    import sys

    from dosh import util

    if theme.display_missing():
        util.log("dosh home needs a display: WAYLAND_DISPLAY and DISPLAY are both unset")
        return 1
    application = Homescreen()
    return theme.run_application(application, [sys.argv[0]])

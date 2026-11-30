"""The notification centre: the sheet you get when you tap the pill.

Design notes worth keeping:

* It is a *view*.  Every mutation goes through :func:`dosh.ipc.authority`, which
  means the daemon applies it when it is running and the store file when it is
  not.  The panel never keeps authoritative state of its own -- it re-reads on
  every change and rebuilds.
* It is the same code in a phone and on a desktop: if gtk4-layer-shell is
  installed it is an anchored overlay sheet, otherwise it is a plain phone-shaped
  window that ``data/compositor`` tells the WM how to place.
* Pinned notifications sort to the top, survive clear-all, and never expire.
"""

from __future__ import annotations

import time
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from dosh import anim, ipc, theme, tokens, widgets  # noqa: E402
from dosh.store import Note, Store, relative_time  # noqa: E402

APPLICATION_ID = "io.dosh.Panel"
LAYER_NAMESPACE = "dosh-panel"

#: Rebuild interval so "4m" ages stay honest while the sheet is open.
AGE_REFRESH_SECONDS = 30

#: How much of the phone's height the centre may grow to before it scrolls.  A
#: fraction rather than a pixel count: the sheet is sized from the display (see
#: ``theme.phone_size``), and a sheet is the one surface that is *sized* rather than
#: anchored to every edge.
MAX_SHEET_FRACTION = 0.85

#: The gaps between the sheet and the screen edges.  Zero on purpose: the centre is
#: the phone's *own* surface when it is up, not a card floating over one -- anything
#: left around the edges shows the desktop through it, which is what a notification
#: centre must never do.
SHEET_MARGIN_SIDE = 0
SHEET_MARGIN_TOP = 0

#: How far down the sheet has to be dragged before letting go dismisses it, in logical
#: pixels: about a thumb's travel, and well short of the sheet's own height, so a
#: mis-drag is felt rather than committed.
DISMISS_TRAVEL = 90

#: ...or how fast downwards, in logical pixels per second, for a short flick to count.
DISMISS_VELOCITY = 700.0


def should_dismiss(offset: float, *, velocity: float = 0.0) -> bool:
    """Whether letting go *here*, at *this* speed, closes the centre.

    ``offset`` is the gesture's own y offset, so *down* is positive.  Pure, for the
    same reason the lock screen's ``should_unlock`` is: the gesture is then testable
    without a compositor.
    """
    return float(offset) >= DISMISS_TRAVEL or velocity >= DISMISS_VELOCITY


def meta_line(note: Note, *, now: Optional[float] = None) -> str:
    """The small grey line under a notification: who, when, and whether pinned."""
    parts: List[str] = []
    if note.app:
        parts.append(note.app)
    age = relative_time(note.created, now)
    if age:
        parts.append(age)
    if note.pinned:
        parts.append("pinned")
    if note.urgency >= 2:
        parts.append("urgent")
    return " \u00b7 ".join(parts)


class Card(Gtk.Box):
    """One notification: icon, text, and the two buttons that matter."""

    def __init__(
        self,
        note: Note,
        *,
        on_dismiss: Callable[[Note], None],
        on_pin: Callable[[Note], None],
        on_activate: Callable[[Note], None],
        now: Optional[float] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.note = note
        self.add_css_class("card")
        if note.pinned:
            self.add_css_class("pinned")
        if note.urgency >= 2:
            self.add_css_class("urgent")

        self.append(theme.image(note.icon, "bell", size=26, css_class="card-icon"))

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        headline = Gtk.Label(label=note.title)
        headline.set_xalign(0.0)
        headline.set_wrap(True)
        headline.set_lines(2)
        headline.set_ellipsize(Pango.EllipsizeMode.END)
        headline.add_css_class("card-summary")
        text.append(headline)
        if note.body and note.body != note.title:
            body = Gtk.Label(label=note.body)
            body.set_xalign(0.0)
            body.set_wrap(True)
            body.set_lines(4)
            body.set_ellipsize(Pango.EllipsizeMode.END)
            body.add_css_class("card-body")
            text.append(body)
        meta = widgets.label(meta_line(note, now=now), "card-meta")
        meta.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(meta)
        self.append(text)

        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        actions.set_valign(Gtk.Align.START)
        pin = widgets.icon_button(
            "pin",
            size=18,
            tooltip="Unpin" if note.pinned else "Pin",
            css_class="card-action pin-active" if note.pinned else "card-action",
            on_click=lambda _button: on_pin(note),
        )
        actions.append(pin)
        actions.append(
            widgets.icon_button(
                "close",
                size=18,
                tooltip="Dismiss",
                css_class="card-action",
                on_click=lambda _button: on_dismiss(note),
            )
        )
        self.append(actions)

        if note.default_action():
            click = Gtk.GestureClick()
            click.connect("released", lambda *_args: on_activate(note))
            self.add_controller(click)
            self.set_tooltip_text("Activate")


class Panel(Gtk.Application):
    """The centre, as a GApplication so a second ``dosh notify toggle`` toggles it."""

    def __init__(self, store: Optional[Store] = None) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.store = store if store is not None else Store()
        self.window: Optional[Gtk.Window] = None
        self.list_box: Optional[Gtk.Box] = None
        self.scroller: Optional[Gtk.ScrolledWindow] = None
        self.empty_box: Optional[Gtk.Box] = None
        self.count_label: Optional[Gtk.Label] = None
        self.clear_button: Optional[Gtk.Button] = None
        self._watcher: Optional[ipc.StoreWatcher] = None
        self._age_source = 0
        self._last_digest = ""
        self.sheet: Optional[Gtk.Box] = None
        self._appear: Optional[anim.Appear] = None
        self._spring: Optional[anim.Tween] = None
        self._drag_started = 0.0

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

    def do_activate(self) -> None:
        """Toggle: tapping the pill opens the sheet, tapping it again closes it."""
        window = self._build()
        if window.get_visible():
            self._on_close()
            return
        self.refresh(force=True)
        window.set_visible(True)
        window.present()
        self._start_watcher()
        if self._appear is not None:
            self._appear.play()

    def _stop_watcher(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        width, height = theme.phone_size()
        window = theme.make_window(
            self,
            css_class="panel-window",
            title="dosh notifications",
            size=(width - 2 * SHEET_MARGIN_SIDE, height),
        )
        # No gtk4-layer-shell means a normal window, placed by data/compositor.
        theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="overlay",
            anchors=("top", "left", "right"),
            margins={
                "top": SHEET_MARGIN_TOP,
                "left": SHEET_MARGIN_SIDE,
                "right": SHEET_MARGIN_SIDE,
            },
            exclusive_zone=-1,
            keyboard_mode="none",
        )

        sheet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        sheet.add_css_class("sheet")
        sheet.append(self._header())

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_propagate_natural_height(True)
        self.scroller.set_max_content_height(
            int(theme.phone_size()[1] * MAX_SHEET_FRACTION)
        )
        self.scroller.set_vexpand(True)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.list_box.add_css_class("list")
        self.scroller.set_child(self.list_box)
        sheet.append(self.scroller)
        window.set_child(sheet)
        self.sheet = sheet
        self._appear = anim.Appear(sheet)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        window.add_controller(keys)

        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.add_css_class("sheet-header")
        header.append(theme.image("bell", size=20, css_class="sheet-icon"))
        title = Gtk.Label(label="Notifications")
        title.set_xalign(0.0)
        title.add_css_class("sheet-title")
        header.append(title)
        self.count_label = widgets.label("", "sheet-count")
        header.append(self.count_label)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        self.clear_button = widgets.icon_button(
            "clear", tooltip="Clear all", on_click=self._on_clear
        )
        header.append(self.clear_button)
        header.append(
            widgets.icon_button("close", tooltip="Close", on_click=self._on_close)
        )
        # Drag the sheet down to dismiss it, from the header: the one part of the sheet
        # that is not a scroller, so a drag here can never be a scroll.
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        header.add_controller(drag)
        return header

    # -- the dismiss gesture ---------------------------------------------

    def _on_drag_begin(self, _gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
        self._drag_started = time.monotonic()

    def _on_drag_update(self, _gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        """Follow the finger *down*; a drag up does nothing, the sheet is already up."""
        if self._spring is not None:
            self._spring.cancel()
            self._spring = None
        if self.sheet is not None:
            self.sheet.set_margin_top(int(max(0.0, y)))

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        elapsed = max(time.monotonic() - self._drag_started, 0.001)
        if should_dismiss(y, velocity=y / elapsed):
            self._on_close()
            return
        self._spring_back()

    def _spring_back(self) -> None:
        """Ease the sheet back to the top when a drag did not dismiss it."""
        if self.sheet is None:
            return
        if self._spring is not None:
            self._spring.cancel()
        self._spring = anim.Tween(
            self.sheet,
            start=float(self.sheet.get_margin_top()),
            end=0.0,
            duration_ms=tokens.duration("fast"),
            easing_name="out_cubic",
            on_frame=self._slide,
        )

    def _slide(self, value: float) -> None:
        if self.sheet is not None:
            self.sheet.set_margin_top(int(max(0.0, value)))

    def _on_key(
        self, _controller: Gtk.EventControllerKey, keyval: int, _code: int, _state: int
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            self._on_close()
            return True
        return False

    # -- rendering -------------------------------------------------------

    def refresh(self, *, force: bool = False) -> None:
        """Rebuild the list when the store moved (or when asked)."""
        if self.list_box is None:
            return
        changed = self.store.reload_if_changed()
        digest = self.store.digest()
        if not force and not changed and digest == self._last_digest:
            return
        self._last_digest = digest
        self._render_notes()

    def _render_notes(self) -> None:
        assert self.list_box is not None
        adjustment = self.scroller.get_vadjustment() if self.scroller is not None else None
        offset = adjustment.get_value() if adjustment is not None else 0.0
        _clear_children(self.list_box)

        notes = self.store.all()
        if not notes:
            self.list_box.append(
                widgets.empty_state("bell", title="Nothing here.", subtitle="Bare. As intended.")
            )
        else:
            pinned = [note for note in notes if note.pinned]
            rest = [note for note in notes if not note.pinned]
            if pinned:
                self.list_box.append(widgets.section_label("Pinned"))
                for note in pinned:
                    self.list_box.append(self._card(note))
            if rest:
                if pinned:
                    self.list_box.append(widgets.section_label("Recent"))
                for note in rest:
                    self.list_box.append(self._card(note))

        if self.count_label is not None:
            self.count_label.set_label("" if not notes else str(len(notes)))
        if self.clear_button is not None:
            # Nothing to clear is a state, not an action: don't offer a live
            # button that would do nothing.
            self.clear_button.set_sensitive(bool(notes))
        if adjustment is not None:
            adjustment.set_value(offset)

    def _card(self, note: Note) -> Card:
        return Card(
            note,
            on_dismiss=self._on_dismiss,
            on_pin=self._on_pin,
            on_activate=self._on_activate,
        )

    # -- mutations -------------------------------------------------------

    def _authority(self):
        """Whatever currently owns notification state: the daemon, else the store."""
        return ipc.authority(self.store)

    def _on_dismiss(self, note: Note) -> None:
        self._authority().dismiss(note.id)
        self.refresh(force=True)

    def _on_pin(self, note: Note) -> None:
        self._authority().set_pinned(note.id, not note.pinned)
        self.refresh(force=True)

    def _on_activate(self, note: Note) -> None:
        """Tap the body: run the notification's default action, if it has one."""
        key = note.default_action()
        proxy = ipc.ShellProxy.open()
        if key and proxy is not None:
            proxy.invoke_action(note.id, key)
        else:
            # Nothing to run (or no daemon): reading it is enough, it goes away.
            self._authority().dismiss(note.id)
        self.refresh(force=True)

    def _on_clear(self, _button: Optional[Gtk.Button] = None) -> None:
        self._authority().clear()
        self.refresh(force=True)

    def _on_close(self, _button: Optional[Gtk.Button] = None) -> None:
        """Close -- and put the sheet back square, whatever a drag left it at."""
        if self._spring is not None:
            self._spring.cancel()
            self._spring = None
        if self._appear is not None:
            self._appear.settle()
        if self.window is not None:
            self.window.set_visible(False)
        self._stop_watcher()

    # -- live updates ----------------------------------------------------

    def _start_watcher(self) -> None:
        if self._watcher is None:
            self._watcher = ipc.watch_store(self.refresh, path=self.store.path)
        if not self._age_source:
            self._age_source = GLib.timeout_add_seconds(AGE_REFRESH_SECONDS, self._on_age_tick)

    def _on_age_tick(self) -> bool:
        if self.window is not None and self.window.get_visible():
            self.refresh(force=True)
        return GLib.SOURCE_CONTINUE


def _clear_children(box: Gtk.Box) -> None:
    child = box.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        box.remove(child)
        child = following


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh notify toggle``.

    Only the program name is forwarded: everything after it is dosh's own CLI
    syntax, and GApplication would try to parse it as options.
    """
    import sys

    from dosh import util

    if theme.display_missing():
        util.log("dosh notify toggle needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    application = Panel()
    return theme.run_application(application, [sys.argv[0]])

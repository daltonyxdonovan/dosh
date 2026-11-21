"""Small GTK widgets shared by the centre and the homescreen.

Anything used in exactly one place lives with that place; this module is only for
the pieces both need, so their look cannot drift apart.
"""

from __future__ import annotations

from typing import Callable, Optional

from gi.repository import Gtk

from dosh import theme

#: Buttons that are just a glyph: flat, round, and big enough for a thumb.
GHOST = "ghost"


def icon_button(
    *icon_candidates: str,
    size: int = 20,
    tooltip: str = "",
    css_class: str = GHOST,
    on_click: Optional[Callable[[Gtk.Button], None]] = None,
) -> Gtk.Button:
    """A flat, round, touch-sized button containing a symbolic icon."""
    button = Gtk.Button()
    button.add_css_class(css_class)
    button.set_has_frame(False)
    button.set_child(theme.image(*icon_candidates, size=size))
    if tooltip:
        button.set_tooltip_text(tooltip)
    if on_click is not None:
        button.connect("clicked", on_click)
    return button


def label(text: str, *css_classes: str, xalign: float = 0.0, **kwargs) -> Gtk.Label:
    """A label with dosh's classes attached (and no surprises about markup)."""
    widget = Gtk.Label(label=text, xalign=xalign, **kwargs)
    for name in css_classes:
        widget.add_css_class(name)
    return widget


def section_label(text: str) -> Gtk.Label:
    """A quiet all-caps divider: "Pinned", "Recent"."""
    widget = Gtk.Label(label=text.upper())
    widget.set_xalign(0.0)
    widget.add_css_class("section")
    return widget


def empty_state(*icon_candidates: str, title: str, subtitle: str = "") -> Gtk.Box:
    """The thing you see when there is nothing to see."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.add_css_class("empty")
    box.set_valign(Gtk.Align.CENTER)
    box.set_vexpand(True)
    box.append(theme.image(*icon_candidates, size=52, css_class="empty-icon"))
    headline = Gtk.Label(label=title)
    headline.add_css_class("empty-title")
    box.append(headline)
    if subtitle:
        note = Gtk.Label(label=subtitle)
        note.add_css_class("empty-subtitle")
        box.append(note)
    return box


def separator() -> Gtk.Separator:
    widget = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
    widget.add_css_class("hairline")
    return widget

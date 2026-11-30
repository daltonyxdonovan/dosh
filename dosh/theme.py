"""GTK4 glue: the stylesheet, icons, windows, and layer shell (when present).

Two rules keep the phone and the development box on the same code path:

* the stylesheet is the shipped CSS with :func:`dosh.palette.css_defines`
  prepended, so no GTK file ever holds a colour literal;
* every layer-shell call goes through :func:`configure_layer`, which returns
  ``False`` when gtk4-layer-shell is not installed.  Callers then fall back to a
  plain window plus the compositor rules in ``data/compositor``.
"""

from __future__ import annotations

import functools
from typing import Any, Dict, Optional, Sequence, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402  (after require_version)

from dosh import appearance, palette, paths  # noqa: E402

#: Phone-shaped defaults: a Pixel 8 is 1080x2400 at ~2.6x, so ~412 logical px
#: wide.  Used for the non-layer-shell fallback and for previewing on a desktop.
PHONE_WIDTH = 412
PHONE_HEIGHT = 800

#: Symbolic icon names, with the fallbacks dosh has actually needed.  Keys are
#: what the rest of the code asks for; values are tried in order.
ICONS: Dict[str, Tuple[str, ...]] = {
    "terminal": ("utilities-terminal-symbolic", "terminal-symbolic"),
    "bell": (
        "preferences-system-notifications-symbolic",
        "notifications-symbolic",
        "alarm-symbolic",
    ),
    "bell_off": ("notifications-disabled-symbolic", "alarm-symbolic"),
    "keyboard": ("input-keyboard-symbolic", "keyboard-symbolic"),
    "lock": ("system-lock-screen-symbolic", "changes-prevent-symbolic"),
    "wifi": ("network-wireless-symbolic",),
    "wifi_off": ("network-wireless-offline-symbolic", "network-wireless-symbolic"),
    "bluetooth": ("bluetooth-active-symbolic", "bluetooth-symbolic"),
    "bluetooth_off": ("bluetooth-disabled-symbolic", "bluetooth-symbolic"),
    "pin": ("view-pin-symbolic", "starred-symbolic"),
    "close": ("window-close-symbolic", "window-close"),
    "clear": ("user-trash-symbolic", "edit-clear-all-symbolic"),
    "home": ("user-home-symbolic", "go-home-symbolic"),
    "apps": ("view-app-grid-symbolic", "application-x-executable-symbolic"),
    "settings": ("preferences-system-symbolic", "emblem-system-symbolic"),
    "traffic": ("network-transmit-receive-symbolic", "network-wired-symbolic"),
    "power": ("system-shutdown-symbolic", "system-log-out-symbolic"),
}


# ---------------------------------------------------------------------------
# Stylesheet
# ---------------------------------------------------------------------------


def stylesheet_text(scheme: Optional[str] = None) -> str:
    """The dosh stylesheet: the palette's defines, then ``data/gtk/dosh.css``.

    The scheme is the whole of the theming: the stylesheet only ever refers to
    ``@dosh_*``, so a different table is a different look and the CSS does not change.
    """
    css = paths.data_file("gtk", "dosh.css").read_text(encoding="utf-8")
    chosen = appearance.scheme() if scheme is None else scheme
    return palette.css_defines(chosen) + "\n" + css


#: The provider dosh installed, so a re-theme replaces it rather than stacking a second.
_PROVIDER: Optional[Gtk.CssProvider] = None


def install_css() -> Gtk.CssProvider:
    """Attach the stylesheet to the default display, once per scheme.

    Safe to call again -- the settings panel does, the moment the scheme or the motion
    setting changes -- because it *replaces* the provider it installed last time, which
    is what makes a live re-theme possible at all.
    """
    global _PROVIDER
    display = Gdk.Display.get_default()
    if display is None:
        raise RuntimeError("dosh needs a display (a Wayland session) to draw")
    provider = Gtk.CssProvider()
    text = stylesheet_text()
    try:
        provider.load_from_string(text)
    except AttributeError:  # pragma: no cover - GTK < 4.12
        provider.load_from_data(text.encode("utf-8"))
    if _PROVIDER is not None:
        Gtk.StyleContext.remove_provider_for_display(display, _PROVIDER)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _PROVIDER = provider
    apply_gtk_preferences()
    return provider


def apply_gtk_preferences() -> None:
    """Tell GTK what ``appearance.json`` says: dark or light, motion or none.

    GTK has its own idea of both -- ``gtk-application-prefer-dark-theme`` and
    ``gtk-enable-animations`` -- and it is the *same* choice the owner just made in
    Settings, so it is set here rather than left to disagree with dosh's own
    stylesheet and dosh's own tweens.
    """
    settings = Gtk.Settings.get_default()
    if settings is None:  # pragma: no cover - no display; nothing to configure
        return
    settings.set_property(
        "gtk-application-prefer-dark-theme", appearance.scheme() != appearance.LIGHT
    )
    settings.set_property("gtk-enable-animations", not appearance.reduce_motion())


# ---------------------------------------------------------------------------
# Icons
# ---------------------------------------------------------------------------


def icon_theme() -> Optional[Gtk.IconTheme]:
    """The icon theme of the default display, or ``None`` without a display."""
    display = Gdk.Display.get_default()
    if display is None:
        return None
    return Gtk.IconTheme.get_for_display(display)


def icon_name(*candidates: str) -> str:
    """Resolve the first icon the theme actually has.

    Accepts keys from :data:`ICONS` or raw theme names, so a caller can write
    ``icon_name("wifi_off", "network-wireless-symbolic")`` and get something
    sensible on any theme.
    """
    names = []
    for candidate in candidates:
        names.extend(ICONS.get(candidate, (candidate,)))
    theme = icon_theme()
    if theme is None:
        return names[0] if names else "image-missing"
    for name in names:
        if theme.has_icon(name):
            return name
    return names[0] if names else "image-missing"


def image(*candidates: str, size: int = 24, css_class: Optional[str] = None) -> Gtk.Image:
    """A symbolic :class:`Gtk.Image`, tinted by CSS through the parent's colour."""
    widget = Gtk.Image.new_from_icon_name(icon_name(*candidates))
    widget.set_pixel_size(size)
    if css_class:
        widget.add_css_class(css_class)
    return widget


def has_icon(name: str) -> bool:
    theme = icon_theme()
    return bool(theme is not None and theme.has_icon(name))


# ---------------------------------------------------------------------------
# Windows and layer shell
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def layer_shell_module() -> Optional[Any]:
    """The ``Gtk4LayerShell`` namespace, or ``None`` when unavailable.

    Both the 1.0 and the legacy 0.1 typelib versions are tried, because distros
    shipped the older number for a while.
    """
    for version in ("1.0", "0.1"):
        try:
            gi.require_version("Gtk4LayerShell", version)
        except ValueError:
            continue
        try:
            from gi.repository import Gtk4LayerShell  # noqa: WPS433
        except (ImportError, ValueError):  # pragma: no cover - broken install
            continue
        return Gtk4LayerShell
    return None


def phone_size() -> Tuple[int, int]:
    """How big a phone-shaped surface should be: *this* display, or the default.

    dosh's surfaces are drawn for a 412dp phone, and for the homescreen and the
    curtain that is enough -- they are anchored to every edge and the compositor
    sizes them.  A sheet is not: the notification centre is a *sized* surface, and
    one pinned to 412 logical px on a wider panel leaves a strip of desktop down
    the side of it (measured on the phone: 540 logical px at scale 2).  So ask the
    display, and fall back to the 412x800 that the design assumes.
    """
    display = Gdk.Display.get_default()
    if display is not None:
        monitors = display.get_monitors()
        if monitors is not None and monitors.get_n_items() > 0:
            geometry = monitors.get_item(0).get_geometry()
            if geometry.width > 0 and geometry.height > 0:
                return (int(geometry.width), int(geometry.height))
    return (PHONE_WIDTH, PHONE_HEIGHT)


def layer_shell_available() -> bool:
    return layer_shell_module() is not None


def layer_enum(enum: Any, name: str) -> Any:
    """A layer-shell enum member from a name a human would write.

    Layer shell spells its third keyboard mode ``on-demand`` in every document it
    ships, but the GObject enum member is ``ON_DEMAND``: upper-casing the first gives
    ``ON-DEMAND``, ``getattr`` cannot find it, and the resulting ``AttributeError``
    lands inside ``GApplication.do_activate`` -- where the symptom is not a traceback
    on screen but a window that never appears.  That is a blank settings panel and
    half an hour of looking at the wrong file, so the hyphen is normalised here, once,
    for every layer-shell enum dosh passes.
    """
    compact = str(name).strip().upper().replace("-", "_")
    return getattr(enum, compact)


def configure_layer(
    window: Gtk.Window,
    *,
    namespace: str,
    layer: str = "overlay",
    anchors: Sequence[str] = ("top",),
    margins: Optional[Dict[str, int]] = None,
    exclusive_zone: Any = -1,
    keyboard_mode: str = "none",
) -> bool:
    """Make ``window`` a layer surface.  ``False`` means: use a plain window.

    ``exclusive_zone`` may be ``"auto"`` (reserve the natural size, which is what
    a bar wants) or an int (``-1`` floats over everything, which is what dosh's
    sheet and homescreen want).
    """
    module = layer_shell_module()
    if module is None:
        return False
    module.init_for_window(window)
    module.set_namespace(window, namespace)
    module.set_layer(window, layer_enum(module.Layer, layer))
    module.set_keyboard_mode(window, layer_enum(module.KeyboardMode, keyboard_mode))
    wanted = set(anchors)
    for edge in ("top", "bottom", "left", "right"):
        module.set_anchor(window, getattr(module.Edge, edge.upper()), edge in wanted)
    for edge, value in (margins or {}).items():
        module.set_margin(window, getattr(module.Edge, edge.upper()), int(value))
    if exclusive_zone == "auto":
        module.auto_exclusive_zone_enable(window)
    else:
        module.set_exclusive_zone(window, int(exclusive_zone))
    return True


def display_missing() -> bool:
    """Whether there is no display to draw on.

    Checked *before* GApplication.run, because GTK's own failure mode is a
    RuntimeError from inside a callback: a traceback and — worse — a zero exit
    status, which would have a supervisor think the homescreen came up fine.
    """
    return Gdk.Display.get_default() is None


def make_window(
    application: Gtk.Application,
    *,
    css_class: str,
    title: str,
    size: Tuple[int, int] = (PHONE_WIDTH, PHONE_HEIGHT),
    resizable: bool = False,
) -> Gtk.Window:
    """A window shaped like a phone, decorated like nothing at all."""
    window = Gtk.ApplicationWindow(application=application)
    window.set_title(title)
    window.set_decorated(False)
    window.set_resizable(resizable)
    window.set_size_request(size[0], -1)
    window.set_default_size(*size)
    window.add_css_class(css_class)
    return window


def run_application(application: Gtk.Application, argv: Optional[Sequence[str]] = None) -> int:
    """``application.run`` with argv defaulted and the exit status normalised."""
    status = application.run(list(argv) if argv is not None else None)
    return int(status or 0)


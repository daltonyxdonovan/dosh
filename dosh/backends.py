"""The five things dosh actually does: Wi-Fi, Bluetooth, the on-screen keyboard,
locking, and the terminal.

Everything talks D-Bus through Gio, so dosh does not need ``nmcli``,
``bluetoothctl`` or ``busctl`` to be installed (postmarketOS runs OpenRC, where
``busctl`` may not even exist).  Two deliberate exceptions: locking prefers
``loginctl``, which is the one thing every session manager agrees on, and falls
back to the ``org.freedesktop.login1`` session object; and :func:`show_terminal`
asks the compositor -- through :mod:`dosh.focus`, which knows how -- whether the
terminal is already open, because a second window is not a second terminal on a
phone, it is a lost one.  That search is allowed to fail: when it does, the
terminal is launched exactly as it always was.

Every entry point returns a :class:`State`, so the UI can say "Unavailable"
instead of lying, and ``dosh doctor`` can explain itself.
"""

from __future__ import annotations

import os
import shlex
import shutil
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from dosh import focus, util  # noqa: E402

SYSTEM = Gio.BusType.SYSTEM
SESSION = Gio.BusType.SESSION

#: Long enough for a slow modem, short enough not to hang a tap.
CALL_TIMEOUT_MS = 4000

PROPERTIES = "org.freedesktop.DBus.Properties"
NO_FLAGS = Gio.DBusCallFlags.NONE
NO_AUTO_START = Gio.DBusCallFlags.NO_AUTO_START

NM_SERVICE = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
NM_IFACE = "org.freedesktop.NetworkManager"

BLUEZ_SERVICE = "org.bluez"
BLUEZ_ROOT = "/"
BLUEZ_ADAPTER = "org.bluez.Adapter1"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"

#: squeekboard (and anything else that implements the Phosh OSK interface).
OSK_SERVICE = "sm.puri.OSK0"
OSK_PATH = "/sm/puri/OSK0"
OSK_IFACE = "sm.puri.OSK0"

LOGIN1_SERVICE = "org.freedesktop.login1"
LOGIN1_PATH = "/org/freedesktop/login1"
LOGIN1_MANAGER = "org.freedesktop.login1.Manager"

#: ptyxis is the point of the whole shell; override with $DOSH_TERMINAL.
DEFAULT_TERMINAL = "ptyxis"


@dataclass(frozen=True)
class State:
    """What a toggle is actually doing."""

    name: str
    present: bool  # a backend exists on this machine
    enabled: Optional[bool]  # None when it exists but tells us nothing
    detail: str = ""

    @property
    def label(self) -> str:
        """Text for a tile subtitle or ``dosh status``."""
        if not self.present:
            return "Unavailable"
        if self.enabled is None:
            return "Unknown"
        return "On" if self.enabled else "Off"

    @property
    def known(self) -> bool:
        return self.present and self.enabled is not None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "present": self.present,
            "enabled": self.enabled,
            "label": self.label,
            "detail": self.detail,
        }


# ---------------------------------------------------------------------------
# D-Bus plumbing
# ---------------------------------------------------------------------------


def bus(bus_type: Gio.BusType) -> Optional[Gio.DBusConnection]:
    """Connect to a bus, or ``None`` when it is not reachable."""
    try:
        return Gio.bus_get_sync(bus_type, None)
    except GLib.Error as error:
        util.log("cannot reach {0} bus: {1}".format(
            "system" if bus_type == SYSTEM else "session", error.message))
        return None


def call(
    connection: Gio.DBusConnection,
    service: str,
    path: str,
    interface: str,
    method: str,
    parameters: Optional[GLib.Variant] = None,
    reply_type: Optional[str] = None,
    *,
    flags: Gio.DBusCallFlags = NO_FLAGS,
) -> Tuple[bool, Any]:
    """One blocking D-Bus call.  ``(True, unpacked)`` or ``(False, message)``."""
    wanted = GLib.VariantType.new(reply_type) if reply_type else None
    try:
        result = connection.call_sync(
            service, path, interface, method, parameters, wanted, flags, CALL_TIMEOUT_MS, None
        )
    except GLib.Error as error:
        return False, error.message
    if result is None:
        return True, None
    return True, result.unpack()


def first(payload: Any) -> Any:
    """Unwrap a one-element struct reply.

    GDBus matches reply signatures exactly, so a method with one out-argument is
    requested as ``(type)`` and unpacks to a 1-tuple.  This keeps the call sites
    from all open-coding ``payload[0]``.
    """
    if isinstance(payload, tuple) and len(payload) == 1:
        return payload[0]
    return payload


def get_property(
    connection: Gio.DBusConnection,
    service: str,
    path: str,
    interface: str,
    name: str,
    *,
    flags: Gio.DBusCallFlags = NO_AUTO_START,
) -> Tuple[bool, Any]:
    """Read one D-Bus property without waking the service up."""
    ok, payload = call(
        connection,
        service,
        path,
        PROPERTIES,
        "Get",
        GLib.Variant("(ss)", (interface, name)),
        "(v)",
        flags=flags,
    )
    if not ok:
        return False, payload
    value = first(payload)
    while isinstance(value, GLib.Variant):
        value = value.unpack()
    return True, value


def set_property(
    connection: Gio.DBusConnection,
    service: str,
    path: str,
    interface: str,
    name: str,
    value: GLib.Variant,
    *,
    flags: Gio.DBusCallFlags = NO_FLAGS,
) -> Tuple[bool, str]:
    """Write one D-Bus property.  ``(True, "")`` or ``(False, message)``."""
    ok, payload = call(
        connection,
        service,
        path,
        PROPERTIES,
        "Set",
        GLib.Variant("(ssv)", (interface, name, value)),
        None,
        flags=flags,
    )
    return (True, "") if ok else (False, str(payload))


# ---------------------------------------------------------------------------
# Wi-Fi (NetworkManager)
# ---------------------------------------------------------------------------


class Wifi:
    """The radio switch, via NetworkManager's global ``WirelessEnabled``."""

    name = "Wi-Fi"

    @staticmethod
    def status() -> State:
        connection = bus(SYSTEM)
        if connection is None:
            return State(Wifi.name, False, None, "no system bus")
        ok, value = get_property(connection, NM_SERVICE, NM_PATH, NM_IFACE, "WirelessEnabled")
        if not ok:
            return State(Wifi.name, False, None, "NetworkManager is not running")
        detail = ""
        hardware_ok, hardware = get_property(
            connection, NM_SERVICE, NM_PATH, NM_IFACE, "WirelessHardwareEnabled"
        )
        if hardware_ok and hardware is False:
            detail = "hardware switch is off"
        return State(Wifi.name, True, bool(value), detail)

    @staticmethod
    def set_enabled(enabled: bool) -> State:
        connection = bus(SYSTEM)
        if connection is None:
            return State(Wifi.name, False, None, "no system bus")
        ok, message = set_property(
            connection,
            NM_SERVICE,
            NM_PATH,
            NM_IFACE,
            "WirelessEnabled",
            GLib.Variant("b", bool(enabled)),
        )
        if not ok:
            return State(Wifi.name, True, None, message)
        return Wifi.status()

    @staticmethod
    def toggle() -> State:
        current = Wifi.status()
        if not current.present:
            return current
        return Wifi.set_enabled(not bool(current.enabled))


# ---------------------------------------------------------------------------
# Bluetooth (BlueZ)
# ---------------------------------------------------------------------------


class Bluetooth:
    """BlueZ adapters, powered on or off as a group (a phone has one or two)."""

    name = "Bluetooth"

    @staticmethod
    def adapters(*, flags: Gio.DBusCallFlags = NO_AUTO_START) -> List[Tuple[str, bool]]:
        """``(object path, powered)`` for every adapter BlueZ is showing."""
        connection = bus(SYSTEM)
        if connection is None:
            return []
        ok, payload = call(
            connection,
            BLUEZ_SERVICE,
            BLUEZ_ROOT,
            OBJECT_MANAGER,
            "GetManagedObjects",
            None,
            "(a{oa{sa{sv}}})",
            flags=flags,
        )
        if not ok:
            return []
        found: List[Tuple[str, bool]] = []
        for path, interfaces in (first(payload) or {}).items():
            adapter = interfaces.get(BLUEZ_ADAPTER)
            if adapter is None:
                continue
            found.append((path, bool(adapter.get("Powered"))))
        return sorted(found)

    @staticmethod
    def status() -> State:
        adapters = Bluetooth.adapters()
        if not adapters:
            detail = "no adapter" if bus(SYSTEM) is not None else "no system bus"
            return State(Bluetooth.name, False, None, detail)
        powered = [state for _path, state in adapters]
        return State(Bluetooth.name, True, any(powered), "")

    @staticmethod
    def set_enabled(enabled: bool) -> State:
        connection = bus(SYSTEM)
        if connection is None:
            return State(Bluetooth.name, False, None, "no system bus")
        adapters = Bluetooth.adapters(flags=NO_FLAGS)
        if not adapters:
            return State(Bluetooth.name, False, None, "no adapter")
        failures: List[str] = []
        for path, _powered in adapters:
            ok, message = set_property(
                connection,
                BLUEZ_SERVICE,
                path,
                BLUEZ_ADAPTER,
                "Powered",
                GLib.Variant("b", bool(enabled)),
            )
            if not ok:
                failures.append(message)
        if failures:
            return State(Bluetooth.name, True, None, failures[0])
        return Bluetooth.status()

    @staticmethod
    def toggle() -> State:
        current = Bluetooth.status()
        if not current.present:
            return current
        return Bluetooth.set_enabled(not bool(current.enabled))


# ---------------------------------------------------------------------------
# The on-screen keyboard (squeekboard / sm.puri.OSK0)
# ---------------------------------------------------------------------------


class Osk:
    """squeekboard's ``Visible`` state, per the Phosh OSK D-Bus interface."""

    name = "Keyboard"

    @staticmethod
    def override() -> Optional[List[str]]:
        """``$DOSH_OSK_COMMAND``, split, when squeekboard is not on the bus."""
        raw = os.environ.get("DOSH_OSK_COMMAND", "").strip()
        return shlex.split(raw) if raw else None

    @staticmethod
    def hook() -> None:
        """Run ``$DOSH_OSK_HOOK`` after the keyboard is shown or hidden.

        What should happen *around* a keyboard is the session's business, not
        dosh's. On a phone with rounded windows the terminal's bottom corners want to
        be square while the keyboard covers them and round when it does not, and that
        is one ``hyprctl setprop`` in a script the session owns; dosh's job is to say
        *when* the keyboard changed, which is what this is.
        """
        raw = os.environ.get("DOSH_OSK_HOOK", "").strip()
        if raw:
            util.spawn(shlex.split(raw))

    @staticmethod
    def status() -> State:
        connection = bus(SESSION)
        if connection is None:
            return State(Osk.name, False, None, "no session bus")
        ok, value = get_property(connection, OSK_SERVICE, OSK_PATH, OSK_IFACE, "Visible")
        if not ok:
            detail = "squeekboard is not running"
            if Osk.override():
                detail += "; DOSH_OSK_COMMAND will be used instead"
            return State(Osk.name, False, None, detail)
        return State(Osk.name, True, bool(value), "")

    @staticmethod
    def set_visible(visible: bool) -> State:
        connection = bus(SESSION)
        if connection is None:
            return State(Osk.name, False, None, "no session bus")
        # SetVisible is the documented method; the property write is the
        # fallback for older squeekboard builds.
        ok, message = call(
            connection,
            OSK_SERVICE,
            OSK_PATH,
            OSK_IFACE,
            "SetVisible",
            GLib.Variant("(b)", (bool(visible),)),
            None,
            flags=NO_AUTO_START,
        )
        if not ok:
            ok, message = set_property(
                connection,
                OSK_SERVICE,
                OSK_PATH,
                OSK_IFACE,
                "Visible",
                GLib.Variant("b", bool(visible)),
                flags=NO_AUTO_START,
            )
        if not ok:
            return State(Osk.name, True, None, str(message))
        Osk.hook()
        return Osk.status()

    @staticmethod
    def toggle() -> State:
        current = Osk.status()
        if current.present:
            return Osk.set_visible(not bool(current.enabled))
        command = Osk.override()
        if command:
            util.spawn(command)
            Osk.hook()
            return State(Osk.name, True, None, "ran DOSH_OSK_COMMAND")
        return current


# ---------------------------------------------------------------------------
# Locking
# ---------------------------------------------------------------------------


def lock() -> State:
    """Lock the session: ``$DOSH_LOCK_COMMAND``, loginctl, then logind."""
    override = os.environ.get("DOSH_LOCK_COMMAND", "").strip()
    if override:
        util.spawn(shlex.split(override))
        return State("Lock", True, True, "DOSH_LOCK_COMMAND")

    last_error = ""
    if shutil.which("loginctl"):
        result = util.run(["loginctl", "lock-session"], timeout=10)
        if result.returncode == 0:
            return State("Lock", True, True, "loginctl")
        last_error = (result.stderr or result.stdout or "").strip()

    connection = bus(SYSTEM)
    if connection is not None:
        ok, payload = call(
            connection,
            LOGIN1_SERVICE,
            LOGIN1_PATH,
            LOGIN1_MANAGER,
            "GetSession",
            GLib.Variant("(s)", ("auto",)),
            "(o)",
        )
        if ok:
            session_path = first(payload)
            ok, message = call(
                connection,
                LOGIN1_SERVICE,
                session_path,
                "org.freedesktop.login1.Session",
                "Lock",
                None,
                None,
            )
            if ok:
                return State("Lock", True, True, "logind")
            last_error = str(message)

    return State(
        "Lock",
        False,
        False,
        last_error or "no session locker; set DOSH_LOCK_COMMAND",
    )


# ---------------------------------------------------------------------------
# The terminal
# ---------------------------------------------------------------------------


def terminal_argv(args: Sequence[str] = ()) -> List[str]:
    """The command line ``dosh terminal`` will run."""
    configured = os.environ.get("DOSH_TERMINAL", "").strip()
    argv = shlex.split(configured) if configured else [DEFAULT_TERMINAL]
    if args:
        # ptyxis takes the command after ``--``; keep that shape so
        # `dosh terminal -- htop` does the obvious thing.
        argv = argv + ["--"] + [str(item) for item in args]
    return argv


def launch_terminal(args: Sequence[str] = ()) -> State:
    """Start ptyxis (or whatever ``$DOSH_TERMINAL`` says) in its own session."""
    argv = terminal_argv(args)
    if shutil.which(argv[0]) is None:
        return State("Terminal", False, None, "{0} is not installed".format(argv[0]))
    util.spawn(argv)
    return State("Terminal", True, True, " ".join(argv))


def show_terminal(args: Sequence[str] = ()) -> State:
    """Bring the terminal up: focus the open one, or launch one if there is none.

    A phone has one screen, so a second terminal is a terminal that costs the first
    one -- and on this port the windows are laid out for that screen, not stacked
    over each other.  Looking for the running window is compositor-specific and
    lives in :mod:`dosh.focus`, which falls back to "not found" when there is no
    compositor to ask; *that* is why this always ends in :func:`launch_terminal`
    when the search comes up empty.  Launching stays the one path that must never
    break.

    With a command to run the search is skipped: ``dosh terminal -- htop`` asks for
    htop, and focusing the terminal the owner already has would silently ignore it.
    """
    argv = terminal_argv(args)
    if not args:
        found = focus.focus(argv[0])
        if found.ok:
            return State("Terminal", True, True, "already open: {0}".format(found.detail))
    return launch_terminal(args)


def all_states() -> Dict[str, State]:
    """Everything the shell can report, for ``dosh status``."""
    return {
        "wifi": Wifi.status(),
        "bluetooth": Bluetooth.status(),
        "keyboard": Osk.status(),
    }

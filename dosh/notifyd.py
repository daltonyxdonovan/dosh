"""The notification server.

dosh owns ``org.freedesktop.Notifications`` and does the parts that matter for a
phone shell, properly:

* ``Notify`` with ``replaces_id``, urgency, ``transient``/``resident`` hints and
  a sane expiry policy,
* ``CloseNotification``, ``GetCapabilities``, ``GetServerInformation``,
* ``NotificationClosed`` and ``ActionInvoked`` signals, because clients such as
  ptyxis wait for them,
* ``io.dosh.Shell``, so the centre and the CLI can pin, dismiss and invoke
  through one authoritative writer.

What it deliberately does not do: pop up a toast.  The always-visible bar pill
*is* the notification indicator; see ``docs/ARCHITECTURE.md``.
"""

from __future__ import annotations

import signal
import time
from typing import Any, Dict, List, Optional, Tuple

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from dosh import __version__, fonts, ipc, store as store_module, util  # noqa: E402
from dosh.store import DEFAULT_TIMEOUT_MS, Note, Store  # noqa: E402

BUS_NAME = "org.freedesktop.Notifications"
OBJECT_PATH = "/org/freedesktop/Notifications"
SERVER_IFACE = "org.freedesktop.Notifications"

#: ``NotificationClosed`` reason codes from the spec.
CLOSED_EXPIRED = 1
CLOSED_DISMISSED = 2
CLOSED_BY_CALL = 3
CLOSED_UNDEFINED = 4

#: What dosh can honestly claim.  No ``body-markup``: the store strips markup from
#: everything a client sends (``store.strip_markup``), so advertising it would have
#: clients send ``<b>bold</b>`` and dosh render ``bold``.  A capability the
#: implementation does not honour is the one thing this file must not carry.
CAPABILITIES = ["actions", "body", "icon-static", "persistence"]

INTROSPECTION_XML = """
<node>
  <interface name="org.freedesktop.Notifications">
    <method name="GetCapabilities">
      <arg type="as" name="capabilities" direction="out"/>
    </method>
    <method name="Notify">
      <arg type="s" name="app_name" direction="in"/>
      <arg type="u" name="replaces_id" direction="in"/>
      <arg type="s" name="app_icon" direction="in"/>
      <arg type="s" name="summary" direction="in"/>
      <arg type="s" name="body" direction="in"/>
      <arg type="as" name="actions" direction="in"/>
      <arg type="a{sv}" name="hints" direction="in"/>
      <arg type="i" name="expire_timeout" direction="in"/>
      <arg type="u" name="id" direction="out"/>
    </method>
    <method name="CloseNotification">
      <arg type="u" name="id" direction="in"/>
    </method>
    <method name="GetServerInformation">
      <arg type="s" name="name" direction="out"/>
      <arg type="s" name="vendor" direction="out"/>
      <arg type="s" name="version" direction="out"/>
      <arg type="s" name="spec_version" direction="out"/>
    </method>
    <signal name="NotificationClosed">
      <arg type="u" name="id"/>
      <arg type="u" name="reason"/>
    </signal>
    <signal name="ActionInvoked">
      <arg type="u" name="id"/>
      <arg type="s" name="action_key"/>
    </signal>
  </interface>
</node>
"""


def _hint(hints: Dict[str, Any], name: str, default: Any = None) -> Any:
    """Read one hint out of the ``a{sv}`` soup, unwrapping variants."""
    if not hints:
        return default
    value = hints.get(name, default)
    if isinstance(value, GLib.Variant):
        return value.unpack()
    return value


def expiry_for(expire_timeout: int, hints: Dict[str, Any], *, default_ms: int) -> Optional[float]:
    """Turn the protocol's timeout rules into an absolute timestamp.

    ``-1`` means "server default", ``0`` means "never", and a resident
    notification is expected to outlive its own dismissal.
    """
    if _hint(hints, "resident", False):
        return None
    if expire_timeout == 0:
        return None
    milliseconds = default_ms if expire_timeout < 0 else expire_timeout
    if milliseconds <= 0:
        return None
    return time.time() + milliseconds / 1000.0


def icon_for(app_icon: str, hints: Dict[str, Any]) -> str:
    """Best available icon name for a notification, in the spec's priority order."""
    candidates: List[Any] = [
        app_icon,
        _hint(hints, "image-path"),
        _hint(hints, "image_path"),
        _hint(hints, "desktop-entry"),
        _hint(hints, "desktop_entry"),
    ]
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def name_owner(connection: Gio.DBusConnection, name: str) -> Optional[str]:
    """The unique name currently owning ``name``, if any."""
    try:
        result = connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetNameOwner",
            GLib.Variant("(s)", (name,)),
            GLib.VariantType.new("(s)"),
            Gio.DBusCallFlags.NO_AUTO_START,
            2000,
            None,
        )
    except GLib.Error:
        return None
    return result.unpack()[0]


def describe_owner(connection: Gio.DBusConnection, name: str) -> str:
    """``mako (pid 4135)``, so the error message can name the thing in the way."""
    owner = name_owner(connection, name)
    if not owner:
        return "another process"
    try:
        result = connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetConnectionUnixProcessID",
            GLib.Variant("(s)", (owner,)),
            GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NO_AUTO_START,
            2000,
            None,
        )
        pid = int(result.unpack()[0])
    except GLib.Error:
        return owner
    program = ""
    try:
        with open("/proc/{0}/comm".format(pid), "r", encoding="utf-8") as handle:
            program = handle.read().strip()
    except OSError:
        program = ""
    if program:
        return "{0} (pid {1})".format(program, pid)
    return "pid {0} ({1})".format(pid, owner)


def note_from_notify(
    app_name: str,
    app_icon: str,
    summary: str,
    body: str,
    actions: List[str],
    hints: Dict[str, Any],
    expire_timeout: int,
    *,
    default_timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> Note:
    """Build a :class:`Note` from a raw ``Notify`` call."""
    return Note(
        app=app_name,
        icon=icon_for(app_icon, hints),
        summary=summary,
        body=body,
        actions=store_module.actions_to_pairs(actions or []),
        urgency=int(_hint(hints, "urgency", store_module.URGENCY_NORMAL) or 0),
        created=time.time(),
        expires_at=expiry_for(expire_timeout, hints, default_ms=default_timeout_ms),
        transient=bool(_hint(hints, "transient", False)),
        progress=int(_hint(hints, "value", -1) or -1),
    )


class NotifyDaemon:
    """Owns the two bus names and the store; runs until interrupted."""

    def __init__(
        self,
        *,
        store: Optional[Store] = None,
        replace: bool = False,
        default_timeout_ms: int = DEFAULT_TIMEOUT_MS,
        verbose: bool = False,
    ) -> None:
        self.store = store if store is not None else Store()
        self.replace = replace
        self.default_timeout_ms = default_timeout_ms
        self.verbose = verbose
        self.loop = GLib.MainLoop()
        self.exit_code = 0
        self._connection: Optional[Gio.DBusConnection] = None
        self._registered: List[int] = []
        #: owner id per bus name, and the subset we actually hold right now
        self._owners: Dict[str, int] = {}
        self._owned: set = set()
        self._timer = 0
        self._shutting_down = False

    # -- lifecycle -------------------------------------------------------

    def run(self) -> int:
        """Ask for both names, then run until the loop is stopped.

        ``ALLOW_REPLACEMENT`` is always requested so a second dosh daemon (a
        restart, a `dosh install`) can take over cleanly.  Without ``--replace``
        we also refuse to queue: owning nothing while thinking we are the
        notification server is worse than failing loudly.
        """
        flags = Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT
        flags |= (
            Gio.BusNameOwnerFlags.REPLACE
            if self.replace
            else Gio.BusNameOwnerFlags.DO_NOT_QUEUE
        )
        self._owners[BUS_NAME] = Gio.bus_own_name(
            Gio.BusType.SESSION, BUS_NAME, flags, None, self._on_acquired, self._on_lost
        )
        self._owners[ipc.SHELL_BUS_NAME] = Gio.bus_own_name(
            Gio.BusType.SESSION,
            ipc.SHELL_BUS_NAME,
            flags,
            None,
            self._on_shell_acquired,
            self._on_lost,
        )
        for number in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, number, self._on_signal)
        self._reschedule()
        try:
            self.loop.run()
        finally:
            self._release()
        return self.exit_code

    def stop(self, code: int = 0) -> None:
        self.exit_code = code
        self._shutting_down = True
        self.loop.quit()

    def _release(self) -> None:
        for registration in self._registered:
            if self._connection is not None:
                self._connection.unregister_object(registration)
        self._registered.clear()
        # Release only the names we still hold.  Unowning a name we were already
        # displaced from (or that another process has since claimed) makes GDBus
        # log an "unexpected reply" warning at shutdown.
        for name, owner in self._owners.items():
            if self._still_ours(name):
                Gio.bus_unown_name(owner)
        self._owners.clear()
        self._owned.clear()

    def _still_ours(self, name: str) -> bool:
        """Whether ``name`` is currently owned by this connection."""
        if name not in self._owned or self._connection is None:
            return False
        unique = self._connection.get_unique_name()
        if not unique:
            return False
        return name_owner(self._connection, name) == unique

    def _on_signal(self) -> bool:
        util.log("shutting down")
        self.stop(0)
        return GLib.SOURCE_REMOVE

    def _on_acquired(self, connection: Gio.DBusConnection, name: str) -> None:
        self._owned.add(name)
        self._connection = connection
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
        self._registered.append(
            connection.register_object(
                OBJECT_PATH, node.interfaces[0], self._on_server_call, None, None
            )
        )
        util.log("serving {0} at {1}".format(BUS_NAME, OBJECT_PATH))

    def _on_shell_acquired(self, connection: Gio.DBusConnection, name: str) -> None:
        self._owned.add(name)
        node = ipc.shell_node_info()
        self._registered.append(
            connection.register_object(
                ipc.SHELL_PATH, node.interfaces[0], self._on_shell_call, None, None
            )
        )

    def _on_lost(self, connection: Optional[Gio.DBusConnection], name: str) -> None:
        was_ours = name in self._owned
        self._owned.discard(name)
        if self._shutting_down:
            return
        if name == BUS_NAME:
            owner = (
                describe_owner(connection, name)
                if connection is not None
                else "another process"
            )
            if was_ours:
                util.log("{0} went to {1}; shutting down".format(name, owner))
            elif self.replace:
                util.log(
                    "{0} is owned by {1}, and it is not willing to be replaced; "
                    "stop it first".format(name, owner)
                )
            else:
                util.log(
                    "{0} is already owned by {1}; use `dosh notifyd --replace` to "
                    "take over".format(name, owner)
                )
            self.stop(3)
            return
        # Losing io.dosh.Shell on its own means the bus is unhappy; stop too.
        self.stop(3)

    # -- server interface ------------------------------------------------

    def _on_server_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        interface: str,
        method: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if interface != SERVER_IFACE:
                self._unknown(invocation, interface, method)
            elif method == "Notify":
                self._notify(parameters, invocation)
            elif method == "CloseNotification":
                note_id = int(parameters.unpack()[0])
                existed = self.store.dismiss(note_id)
                if existed:
                    self._emit_closed(note_id, CLOSED_BY_CALL)
                self._reschedule()
                invocation.return_value(None)
            elif method == "GetCapabilities":
                invocation.return_value(GLib.Variant("(as)", (CAPABILITIES,)))
            elif method == "GetServerInformation":
                invocation.return_value(
                    GLib.Variant("(ssss)", ("dosh", "dosh", __version__, "1.2"))
                )
            else:
                self._unknown(invocation, interface, method)
        except Exception as error:  # a malformed call must not take the shell down
            util.log("{0}.{1} failed: {2}".format(interface, method, error))
            invocation.return_error_literal(
                Gio.DBusError.quark(), Gio.DBusError.FAILED, str(error)
            )

    def _notify(self, parameters: GLib.Variant, invocation: Gio.DBusMethodInvocation) -> None:
        (
            app_name,
            replaces_id,
            app_icon,
            summary,
            body,
            actions,
            hints,
            expire_timeout,
        ) = parameters.unpack()
        note = note_from_notify(
            app_name,
            app_icon,
            summary,
            body,
            list(actions or []),
            dict(hints or {}),
            int(expire_timeout),
            default_timeout_ms=self.default_timeout_ms,
        )
        saved = self.store.add(note, replaces_id=int(replaces_id or 0))
        self._verbose(
            "notify: {0!r} from {1} -> id {2}".format(saved.title, saved.app or "?", saved.id)
        )
        self._reschedule()
        invocation.return_value(GLib.Variant("(u)", (int(saved.id),)))

    # -- io.dosh.Shell ---------------------------------------------------

    def _on_shell_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        interface: str,
        method: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if interface != ipc.SHELL_IFACE:
                self._unknown(invocation, interface, method)
            elif method == "Ping":
                invocation.return_value(GLib.Variant("(s)", (__version__,)))
            elif method == "Count":
                invocation.return_value(GLib.Variant("(u)", (int(self.store.count()),)))
            elif method == "Dismiss":
                note_id = int(parameters.unpack()[0])
                existed = self.store.dismiss(note_id)
                if existed:
                    self._emit_closed(note_id, CLOSED_DISMISSED)
                self._reschedule()
                invocation.return_value(GLib.Variant("(b)", (bool(existed),)))
            elif method == "SetPinned":
                note_id, pinned = parameters.unpack()
                ok = self.store.set_pinned(int(note_id), bool(pinned))
                self._reschedule()
                invocation.return_value(GLib.Variant("(b)", (bool(ok),)))
            elif method == "InvokeAction":
                note_id, key = parameters.unpack()
                invocation.return_value(
                    GLib.Variant("(b)", (self._invoke(int(note_id), str(key)),))
                )
            elif method == "Clear":
                include_pinned = bool(parameters.unpack()[0])
                removed = self.store.clear(include_pinned=include_pinned)
                for note in removed:
                    self._emit_closed(note.id, CLOSED_DISMISSED)
                self._reschedule()
                invocation.return_value(GLib.Variant("(u)", (len(removed),)))
            else:
                self._unknown(invocation, interface, method)
        except Exception as error:
            util.log("{0}.{1} failed: {2}".format(interface, method, error))
            invocation.return_error_literal(
                Gio.DBusError.quark(), Gio.DBusError.FAILED, str(error)
            )

    def _invoke(self, note_id: int, key: str) -> bool:
        """Fire a notification's action, then close it the way the spec wants."""
        note = self.store.get(note_id)
        if note is None:
            return False
        self._emit("ActionInvoked", GLib.Variant("(us)", (note_id, key)))
        self.store.dismiss(note_id)
        self._emit_closed(note_id, CLOSED_DISMISSED)
        self._reschedule()
        return True

    # -- signals and housekeeping ----------------------------------------

    def _emit(self, name: str, payload: GLib.Variant) -> None:
        if self._connection is None:
            return
        try:
            self._connection.emit_signal(None, OBJECT_PATH, SERVER_IFACE, name, payload)
        except GLib.Error as error:  # pragma: no cover - bus went away
            util.log("cannot emit {0}: {1}".format(name, error.message))

    def _emit_closed(self, note_id: int, reason: int) -> None:
        self._emit("NotificationClosed", GLib.Variant("(uu)", (int(note_id), int(reason))))

    def _unknown(
        self, invocation: Gio.DBusMethodInvocation, interface: str, method: str
    ) -> None:
        invocation.return_error_literal(
            Gio.DBusError.quark(),
            Gio.DBusError.UNKNOWN_METHOD,
            "no {0}.{1} here".format(interface, method),
        )

    def _verbose(self, message: str) -> None:
        if self.verbose:
            util.log(message)

    def _reschedule(self) -> None:
        """Arm one timer for the next expiry instead of waking up on a poll."""
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if self._shutting_down:
            return
        deadline = self.store.next_expiry()
        if deadline is None:
            return
        delay_ms = max(250, int((deadline - time.time()) * 1000))
        self._timer = GLib.timeout_add(delay_ms, self._on_expire)

    def _on_expire(self) -> bool:
        self._timer = 0
        for note in self.store.expire():
            self._verbose("expired {0!r} (id {1})".format(note.title, note.id))
            self._emit_closed(note.id, CLOSED_EXPIRED)
        self._reschedule()
        return GLib.SOURCE_REMOVE


def run(
    *,
    replace: bool = False,
    default_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    verbose: bool = False,
    state_path: Optional[str] = None,
) -> int:
    """Entry point used by ``dosh notifyd``."""
    # Doshing *opening* is the moment to make sure it can draw its own glyphs: the daemon is
    # the one always-on process in both ways of starting the shell (the units and `dosh
    # session`), and the check is a no-op when a patched font is already installed.  In the
    # background, so nothing waits for a download it may not even need.
    fonts.ensure_in_background()
    store = Store(state_path) if state_path else Store()
    daemon = NotifyDaemon(
        store=store,
        replace=replace,
        default_timeout_ms=default_timeout_ms,
        verbose=verbose,
    )
    return daemon.run()

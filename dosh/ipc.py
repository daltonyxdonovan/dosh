"""The private interface between dosh's processes, and the store watcher.

Two separate concerns live here because they answer the same question -- "how do
the bar, the centre and the CLI find out what changed?":

* ``io.dosh.Shell`` is hosted by the notification daemon, which is the only
  process allowed to emit ``org.freedesktop.Notifications`` signals.  The centre
  and the CLI mutate through it when it is running, and mutate the store
  directly when it is not.  Either way the JSON file is the source of truth, so
  there is no state to lose.
* :class:`StoreWatcher` is deliberately dumb: a Gio directory monitor (atomic
  saves replace the file, so watching the file itself would miss events) plus a
  slow poll as a safety net.  Watchers must treat a callback as "maybe changed".
"""

from __future__ import annotations

import functools
import os
from typing import Any, Callable, Optional

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from dosh import paths, util  # noqa: E402

SHELL_BUS_NAME = "io.dosh.Shell"
SHELL_PATH = "/io/dosh/Shell"
SHELL_IFACE = "io.dosh.Shell"

#: Seconds between the fallback polls (the monitor does the real work).
POLL_SECONDS = 3.0

SHELL_XML = """
<node>
  <interface name="io.dosh.Shell">
    <method name="Ping">
      <arg type="s" name="version" direction="out"/>
    </method>
    <method name="Count">
      <arg type="u" name="count" direction="out"/>
    </method>
    <method name="Dismiss">
      <arg type="u" name="id" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <method name="SetPinned">
      <arg type="u" name="id" direction="in"/>
      <arg type="b" name="pinned" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <method name="InvokeAction">
      <arg type="u" name="id" direction="in"/>
      <arg type="s" name="key" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <method name="Clear">
      <arg type="b" name="include_pinned" direction="in"/>
      <arg type="u" name="removed" direction="out"/>
    </method>
  </interface>
</node>
"""


@functools.lru_cache(maxsize=1)
def shell_node_info() -> Gio.DBusNodeInfo:
    """The parsed ``io.dosh.Shell`` introspection data."""
    return Gio.DBusNodeInfo.new_for_xml(SHELL_XML)


def session_bus() -> Optional[Gio.DBusConnection]:
    """The session bus, or ``None`` (which is a normal, reportable condition)."""
    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error as error:
        util.log("no session bus: {0}".format(error.message))
        return None


def name_has_owner(connection: Gio.DBusConnection, name: str) -> bool:
    """Whether ``name`` is currently owned on this bus."""
    try:
        result = connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (name,)),
            GLib.VariantType.new("(b)"),
            Gio.DBusCallFlags.NO_AUTO_START,
            2000,
            None,
        )
    except GLib.Error:
        return False
    return bool(result.unpack()[0])


class ShellProxy:
    """Client side of ``io.dosh.Shell``."""

    def __init__(self, connection: Gio.DBusConnection) -> None:
        self._connection = connection

    @classmethod
    def open(cls) -> Optional["ShellProxy"]:
        """Connect to the running daemon, or return ``None``."""
        connection = session_bus()
        if connection is None:
            return None
        if not name_has_owner(connection, SHELL_BUS_NAME):
            return None
        return cls(connection)

    def _call(self, method: str, parameters: Optional[GLib.Variant], reply: str) -> Any:
        try:
            result = self._connection.call_sync(
                SHELL_BUS_NAME,
                SHELL_PATH,
                SHELL_IFACE,
                method,
                parameters,
                GLib.VariantType.new(reply),
                Gio.DBusCallFlags.NO_AUTO_START,
                4000,
                None,
            )
        except GLib.Error as error:
            util.log("{0} failed: {1}".format(method, error.message))
            return None
        return result.unpack()[0]

    def ping(self) -> Optional[str]:
        return self._call("Ping", None, "(s)")

    def count(self) -> Optional[int]:
        value = self._call("Count", None, "(u)")
        return None if value is None else int(value)

    def dismiss(self, note_id: int) -> bool:
        return bool(self._call("Dismiss", GLib.Variant("(u)", (int(note_id),)), "(b)"))

    def set_pinned(self, note_id: int, pinned: bool) -> bool:
        return bool(
            self._call("SetPinned", GLib.Variant("(ub)", (int(note_id), bool(pinned))), "(b)")
        )

    def invoke_action(self, note_id: int, key: str) -> bool:
        return bool(
            self._call("InvokeAction", GLib.Variant("(us)", (int(note_id), str(key))), "(b)")
        )

    def clear(self, include_pinned: bool = False) -> int:
        value = self._call("Clear", GLib.Variant("(b)", (bool(include_pinned),)), "(u)")
        return 0 if value is None else int(value)


def authority(store: Any) -> Any:
    """Something that owns notification state: the daemon, else the store.

    Both sides expose ``count``, ``dismiss``, ``clear`` and ``set_pinned``, which
    is all the CLI and the centre need.
    """
    proxy = ShellProxy.open()
    return proxy if proxy is not None else store


class StoreWatcher:
    """Reports "the store may have changed" to a callback.

    ``callback`` must be cheap and idempotent: it is called once per debounced
    filesystem event and once per poll, and it is up to the caller to compare
    state (``Store.reload_if_changed`` returns ``False`` when nothing moved).
    """

    def __init__(
        self,
        callback: Callable[[], None],
        *,
        path: Optional[os.PathLike] = None,
        poll_seconds: float = POLL_SECONDS,
        debounce_ms: int = 60,
    ) -> None:
        self.path = path if path is not None else paths.store_file()
        self.callback = callback
        self.poll_seconds = poll_seconds
        self.debounce_ms = debounce_ms
        self._monitor: Optional[Gio.FileMonitor] = None
        self._debounce_source = 0
        self._poll_source = 0
        self._stopped = False

    def start(self) -> "StoreWatcher":
        """Begin watching.  Safe to call once; returns self for chaining."""
        directory = self.path.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:  # pragma: no cover - permissions trouble
            util.warn("cannot watch {0}: {1}".format(directory, error))
        try:
            handle = Gio.File.new_for_path(str(directory))
            self._monitor = handle.monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self._monitor.connect("changed", self._on_monitor_event)
        except GLib.Error as error:  # pragma: no cover - filesystem without inotify
            util.warn(
                "directory monitoring unavailable ({0}); polling instead".format(error.message)
            )
            self._monitor = None
        if self.poll_seconds:
            self._poll_source = GLib.timeout_add(int(self.poll_seconds * 1000), self._on_poll)
        return self

    def stop(self) -> None:
        self._stopped = True
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        for attribute in ("_debounce_source", "_poll_source"):
            source = getattr(self, attribute)
            if source:
                GLib.source_remove(source)
                setattr(self, attribute, 0)

    # -- internals -------------------------------------------------------

    def _on_monitor_event(
        self,
        _monitor: Gio.FileMonitor,
        changed: Optional[Gio.File],
        _other: Optional[Gio.File],
        _event: Gio.FileMonitorEvent,
    ) -> None:
        if self._stopped:
            return
        # Only the store file (and its atomic-save temp) matters; the lock file
        # would otherwise fire on every read.
        if changed is not None:
            name = changed.get_basename() or ""
            if not name.startswith(self.path.name):
                return
        self._schedule()

    def _schedule(self) -> None:
        """Collapse a burst of filesystem events into one callback."""
        if self._debounce_source:
            GLib.source_remove(self._debounce_source)
        self._debounce_source = GLib.timeout_add(self.debounce_ms, self._fire)

    def _fire(self) -> bool:
        self._debounce_source = 0
        if not self._stopped:
            self.callback()
        return GLib.SOURCE_REMOVE

    def _on_poll(self) -> bool:
        if self._stopped:
            return GLib.SOURCE_REMOVE
        self.callback()
        return GLib.SOURCE_CONTINUE


def watch_store(
    callback: Callable[[], None],
    *,
    path: Optional[os.PathLike] = None,
    poll_seconds: float = POLL_SECONDS,
) -> StoreWatcher:
    """Start a watcher and return it (call ``.stop()`` when you are done)."""
    return StoreWatcher(callback, path=path, poll_seconds=poll_seconds).start()

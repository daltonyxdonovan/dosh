"""The dosh command line: one entry point for the whole shell.

``dosh <noun> <verb>`` only.  The nouns are the things dosh owns -- the
notification server, the centre, the bar, the homescreen, the battery module, the
power modal -- plus the four switches, so a compositor keybind is always one short
command:

    Super+Return  dosh terminal
    Super+L       dosh lock
    Super+K       dosh osk toggle
    Super+N       dosh notify toggle
    Super+Space   dosh home

``dosh power`` has no keybind: the port opens the power modal on a *hold* of the
power button (the port's tools/screen-idle.py), and the subcommand exists so that
path can be run, and demonstrated, by hand.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dosh import __version__, backends, fonts, ipc, paths, util
from dosh.store import DEFAULT_TIMEOUT_MS, Note, Store, relative_time

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2

INSTALL_ROOT = paths.install_root


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _store(args: argparse.Namespace) -> Store:
    explicit = getattr(args, "state", None)
    return Store(explicit) if explicit else Store()


def _authority(store: Store):
    """The daemon when it is running, the store file when it is not."""
    return ipc.authority(store)


def _render_template(text: str) -> str:
    """Resolve ``@DOSH@`` to an absolute command (units and service files).

    ``ExecStart=`` needs its own quoting rules, so an argument containing a space
    is wrapped in double quotes the way systemd expects.
    """
    parts = []
    for part in util.dosh_argv_prefix():
        parts.append('"{0}"'.format(part) if " " in part else part)
    return text.replace("@DOSH@", " ".join(parts))


def _print_notes(notes: Sequence[Note], *, as_json: bool) -> None:
    now = time.time()
    if as_json:
        print(json.dumps([note.to_dict() | {"age": relative_time(note.created, now)} for note in notes], indent=1))
        return
    if not notes:
        print("nothing waiting")
        return
    for note in notes:
        marker = "*" if note.pinned else " "
        print(
            "{marker} {id:>3}  {age:>5}  {app:<12.12}  {summary}".format(
                marker=marker,
                id=note.id,
                age=relative_time(note.created, now),
                app=note.app or "-",
                summary=note.title,
            )
        )


def _toggle_result(name: str, state: backends.State, *, quiet: bool = False) -> int:
    if not quiet:
        detail = " ({0})".format(state.detail) if state.detail else ""
        print("{0}: {1}{2}".format(name, state.label, detail))
    return EXIT_OK if state.present else EXIT_FAIL


# ---------------------------------------------------------------------------
# notifications
# ---------------------------------------------------------------------------


def _send_notification(
    summary: str,
    body: str = "",
    *,
    app: str = "dosh",
    urgency: int = 1,
    timeout_ms: int = -1,
) -> Optional[int]:
    """Post a notification through the running server.

    Goes through ``org.freedesktop.Notifications`` rather than the store: it is
    the path an application uses, so ``dosh notify add`` is a real test of the
    daemon.  Returns the id, or ``None`` when nothing is serving the name.
    """
    from gi.repository import Gio, GLib

    connection = ipc.session_bus()
    if connection is None:
        return None
    parameters = GLib.Variant(
        "(susssasa{sv}i)",
        (
            app,
            0,
            "",
            summary,
            body,
            [],
            {"urgency": GLib.Variant("y", int(urgency))},
            int(timeout_ms),
        ),
    )
    try:
        result = connection.call_sync(
            "org.freedesktop.Notifications",
            "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications",
            "Notify",
            parameters,
            GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NO_AUTO_START,
            4000,
            None,
        )
    except GLib.Error:
        return None
    return int(result.unpack()[0])


def _expiry_for(timeout_ms: int) -> Optional[float]:
    """``-1`` default, ``0`` never, otherwise a deadline (milliseconds)."""
    if timeout_ms == 0:
        return None
    if timeout_ms > 0:
        return time.time() + timeout_ms / 1000.0
    return time.time() + DEFAULT_TIMEOUT_MS / 1000.0


def _notifications_owner() -> str:
    """Who is serving ``org.freedesktop.Notifications``: ``"dosh"``, other, or ``""``."""
    connection = ipc.session_bus()
    if connection is None:
        return ""
    if ipc.name_has_owner(connection, ipc.SHELL_BUS_NAME):
        return "dosh"
    if ipc.name_has_owner(connection, "org.freedesktop.Notifications"):
        return "other"
    return ""


def _cmd_notify_add(args: argparse.Namespace) -> int:
    """Prefer dosh's own daemon; otherwise write straight into dosh's centre."""
    owner = _notifications_owner()
    if owner == "dosh":
        note_id = _send_notification(
            args.summary,
            args.body or "",
            app=args.app,
            urgency=args.urgency,
            timeout_ms=args.timeout,
        )
        if note_id is not None:
            print(note_id)
            return EXIT_OK
        util.warn("the daemon did not accept the notification; writing to the store instead")
    elif owner == "other":
        util.warn(
            "something else owns org.freedesktop.Notifications, so that server "
            "gets your applications' notifications, not dosh's centre"
        )
    store = _store(args)
    note = store.add(
        Note(
            app=args.app,
            summary=args.summary,
            body=args.body or "",
            urgency=args.urgency,
            expires_at=_expiry_for(args.timeout),
        )
    )
    print(note.id)
    return EXIT_OK


def _cmd_notify_count(args: argparse.Namespace) -> int:
    print(_store(args).count())
    return EXIT_OK


def _cmd_notify_list(args: argparse.Namespace) -> int:
    _print_notes(_store(args).all(), as_json=getattr(args, "json", False))
    return EXIT_OK


def _cmd_notify_toggle(args: argparse.Namespace) -> int:
    """Open or close the centre (a GApplication, so this finds the open one)."""
    from dosh import panel

    return panel.main()


def _cmd_notify_clear(args: argparse.Namespace) -> int:
    removed = _authority(_store(args)).clear(include_pinned=getattr(args, "pinned", False))
    if not getattr(args, "quiet", False):
        print("{0} cleared".format(len(removed)))
    return EXIT_OK


def _cmd_notify_dismiss(args: argparse.Namespace) -> int:
    ok = bool(_authority(_store(args)).dismiss(args.id))
    if not args.quiet:
        print("dismissed" if ok else "no notification {0}".format(args.id))
    return EXIT_OK if ok else EXIT_FAIL


def _cmd_notify_pin(args: argparse.Namespace) -> int:
    ok = bool(_authority(_store(args)).set_pinned(args.id, not args.unpin))
    if not args.quiet and not ok:
        print("no notification {0}".format(args.id))
    return EXIT_OK if ok else EXIT_FAIL


def _cmd_notify_watch(args: argparse.Namespace) -> int:
    from dosh import bar

    return bar.watch(state_path=args.state)


def _cmd_notifyd(args: argparse.Namespace) -> int:
    from dosh import notifyd

    return notifyd.run(
        replace=args.replace,
        default_timeout_ms=args.timeout,
        verbose=args.verbose,
        state_path=args.state,
    )


# ---------------------------------------------------------------------------
# surfaces
# ---------------------------------------------------------------------------


def _cmd_bar(args: argparse.Namespace) -> int:
    from dosh import bar

    return bar.run(argv=args.passthrough)


#: dosh's full-screen panels: the D-Bus name each answers on, and the object path
#: GApplication exports its actions at.  ``dosh home`` closes these before it shows
#: the homescreen; see :func:`_cmd_home` for why that is one operation and not two.
PANELS = (
    ("io.dosh.Apps", "/io/dosh/Apps"),
    ("io.dosh.Settings", "/io/dosh/Settings"),
    ("io.dosh.Switch", "/io/dosh/Switch"),
)


def _close_panel(name: str, path: str) -> bool:
    """Ask a running panel to close.  ``False`` when there was nothing to ask.

    ``org.gtk.Actions.Activate`` on the application's own object path, which is how
    a GApplication hands an action to its *primary* instance -- the one that owns
    the window.  The action is ``close``, and it lives in dosh/appdrawer.py and
    dosh/settings.py.

    What this is *not*: a flag on the panel's class, or ``dosh apps open`` again.
    Both were tried and both are wrong, and the reason is the same one: activation
    is a D-Bus message, so state set in the client process stays in the client
    process, and the running panel -- which toggles on activation -- opened itself
    instead of closing.  That was a "home" button that opened a panel, found on the
    phone after the tests had passed.

    A name that is not owned fails here with ServiceUnknown and nothing is started
    to be told to stop.
    """
    from gi.repository import GLib  # only the home path needs it

    connection = backends.bus(backends.SESSION)
    if connection is None:
        return False
    ok, _reply = backends.call(
        connection,
        name,
        path,
        "org.gtk.Actions",
        "Activate",
        GLib.Variant("(sava{sv})", ("close", [], {})),
        None,
    )
    return bool(ok)


def _cmd_home(args: argparse.Namespace) -> int:
    """Show the homescreen -- and close any dosh panel that is in front of it.

    The two are one operation because of how the flicker was fixed (see the rules
    at the top of :mod:`dosh.homescreen`): the homescreen is *not* hidden for
    Settings or the app drawer, so those are separate ``top``-layer surfaces
    mapped above it, and presenting a window the compositor already has mapped
    does not put it back on top.  Without this, the bar's home button -- and the
    bottom handle -- would be a dead button whenever a panel was up.  Asking the
    panel to close is that button working again, and it needs no new mechanism:
    the panel is a GApplication and this is one of its own verbs.
    """
    from dosh import homescreen

    for name, path in PANELS:
        _close_panel(name, path)
    return homescreen.main()


def _cmd_apps_close(args: argparse.Namespace) -> int:
    """Ask the app drawer to get out of the way (``dosh home`` does this for you)."""
    name, path = PANELS[0]
    _close_panel(name, path)
    return EXIT_OK


def _cmd_handle(args: argparse.Namespace) -> int:
    from dosh import handle

    return handle.main()


def _cmd_settings_close(args: argparse.Namespace) -> int:
    """Ask the settings panel to get out of the way (``dosh home`` does this for you)."""
    name, path = PANELS[1]
    _close_panel(name, path)
    return EXIT_OK


def _cmd_settings(args: argparse.Namespace) -> int:
    """Open the settings panel (Wi-Fi networks, Bluetooth devices)."""
    from dosh import settings

    return settings.main()


def _cmd_switch(args: argparse.Namespace) -> int:
    """Open the switcher -- or, for ``last``, jump straight back to the previous window.

    The quick-switch flick goes through the same verb because it is the same idea
    (moving between the windows you already have) and a second noun for one gesture would
    be a second thing to document.
    """
    from dosh import focus

    if getattr(args, "action", "open") == "last":
        if focus.previous():
            return EXIT_OK
        util.warn("no compositor to ask: cannot switch to the last window")
        return EXIT_FAIL

    from dosh import switcher

    return switcher.main()


def _cmd_fonts(args: argparse.Namespace) -> int:
    """The Nerd Font dosh uses: say whether it is there, or install it."""
    from dosh import fonts

    if getattr(args, "action", "status") == "install":
        result = fonts.install()
        if not result.ok:
            util.warn(result.detail or "could not install the font")
            return EXIT_FAIL
        print(result.detail or "installed")
        return EXIT_OK
    print(fonts.summary())
    return EXIT_OK


def _cmd_back(args: argparse.Namespace) -> int:
    """The back gesture: leave what is in front, then ask the window to go back.

    Two things, in that order, because on a phone "back" mostly means *leave this
    surface* -- the centre, the drawer, the settings panel, the switcher -- and only
    sometimes means the window underneath.  With nothing to leave it asks the compositor
    to press Escape in the focused window, which is what a program with no back protocol
    understands.  With neither, back is honestly a no-op: dosh is a shell, not a window
    manager, and inventing a fifth meaning for it would be worse than doing nothing.
    """
    from dosh import focus

    for name, path in PANELS:
        if _close_panel(name, path):
            return EXIT_OK
    if focus.send_key("Escape"):
        return EXIT_OK
    util.log("nothing to go back from: no dosh surface is open and no window answered")
    return EXIT_FAIL


def _cmd_windows(args: argparse.Namespace) -> int:
    """List the windows the compositor is showing -- the data the switcher draws.

    Worth its own verb: on a phone the fastest way to find out what is *open* should
    not be to open a surface and squint at it, and it is also how the switcher's data
    is looked at while it is being built.
    """
    from dataclasses import asdict

    from dosh import focus

    found = focus.clients()
    if found is None:
        util.warn("no compositor to ask: hyprctl is not installed, or not answering")
        return EXIT_FAIL
    if getattr(args, "json", False):
        print(json.dumps([asdict(window) for window in found], indent=1))
        return EXIT_OK
    if not found:
        print("no windows open")
        return EXIT_OK
    for window in found:
        print(
            "{0:<22.22}  {1:<24.24}  {2}".format(window.cls, window.title, window.address)
        )
    return EXIT_OK


def _cmd_apps_list(args: argparse.Namespace) -> int:
    """Everything installed, as the drawer would show it.

    The same discovery the drawer runs, on the command line, because on a phone
    the fastest way to find out whether an app is *there* should not be to open a
    GUI and squint at it.
    """
    from dataclasses import asdict

    from dosh import apps

    found = apps.discover()
    if getattr(args, "json", False):
        print(json.dumps([asdict(app) for app in found], indent=1))
        return EXIT_OK
    if not found:
        print("nothing found in {0}".format(", ".join(str(path) for path in apps.desktop_dirs())))
        return EXIT_OK
    for app in found:
        print("{0:<30.30}  {1}".format(app.name, app.id))
    return EXIT_OK


def _cmd_apps_open(args: argparse.Namespace) -> int:
    from dosh import appdrawer

    return appdrawer.main()


def _cmd_apps_launch(args: argparse.Namespace) -> int:
    from dosh import apps

    app = apps.find(args.id)
    if app is None:
        util.die("no application matching {0!r} (try `dosh apps list`)".format(args.id))
    try:
        apps.launch(app)
    except OSError as error:
        util.die("{0} could not be started: {1}".format(app.name, error))
    if not args.quiet:
        print("started {0}".format(app.name))
    return EXIT_OK


def session_children(
    *,
    daemon: bool = True,
    bar: bool = True,
    homescreen: bool = True,
    handle: bool = True,
    replace: bool = False,
) -> List[List[str]]:
    """The dosh subcommands ``dosh session`` runs, in order.

    Factored out so a test can check they are all real subcommands: the first
    version of this spawned ``homescreen``, which does not exist (it is ``home``),
    and the only symptom was a homescreen that never appeared.

    The homescreen comes *before* the bar, and that order is load-bearing on a
    wlroots compositor: within a layer, the surface mapped last is the one on top,
    and both of these are ``Layer.TOP``. Started the other way round, the
    homescreen covers the bar -- measured on the phone (the bar was there, and
    invisible, until it was restarted).
    """
    plan: List[List[str]] = []
    if daemon:
        plan.append(["notifyd", "--replace"] if replace else ["notifyd"])
    if homescreen:
        plan.append(["home"])
    if bar:
        plan.append(["bar"])
    if handle:
        plan.append(["handle"])
    return plan


#: How many times one child of ``dosh session`` is restarted before the session gives
#: up on it.  A child that keeps dying is a bug in that child, and restarting it for
#: ever hides the bug while filling the journal; a child that dies *once* is what an
#: evening on a phone looks like.
RESTART_LIMIT = 5


def restart_child(count: int) -> bool:
    """Whether a child that has exited ``count`` times is worth starting again."""
    return count <= RESTART_LIMIT


def _cmd_session(args: argparse.Namespace) -> int:
    """Run the session's surfaces, and keep them running.

    A child that exits is restarted; the session is torn down only when one child
    keeps exiting (see :data:`RESTART_LIMIT`) or when the session is asked to stop.
    That is the difference between a shell and a vanishing act: a phone whose whole
    UI disappears and comes back because one of its five processes hiccupped is
    indistinguishable from a crash, and the wrapper above this -- a compositor exec
    line, a systemd unit -- can only see the session, not which child died.
    """
    running: List[List[Any]] = []  # [arguments, name, Popen]

    # The other always-on process: this parent is what keeps the surfaces alive, so it is
    # where a font can be fetched with nothing waiting for it.  A no-op when one is installed.
    fonts.ensure_in_background()

    def start(arguments: Sequence[str]) -> None:
        name = arguments[0]
        # Own session per child, so stopping a child takes its own children too.
        child = subprocess.Popen(util.dosh_argv_prefix() + list(arguments), start_new_session=True)
        running.append([list(arguments), name, child])
        util.log("started {0} (pid {1})".format(name, child.pid))

    plan = session_children(
        daemon=not args.no_daemon,
        bar=not args.no_bar,
        homescreen=not args.no_homescreen,
        handle=not args.no_handle,
        replace=args.replace,
    )
    for arguments in plan:
        start(arguments)

    if not running:
        util.die("nothing to run: --no-bar, --no-homescreen, --no-handle and --no-daemon is nothing")

    def stop() -> int:
        util.log("stopping {0} child process(es)".format(len(running)))
        for _arguments, _name, child in running:
            if child.poll() is None:
                _signal_group(child, signal.SIGTERM)
        deadline = time.time() + 5
        for _arguments, _name, child in running:
            while child.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            if child.poll() is None:
                _signal_group(child, signal.SIGKILL)
        # Mirror a child's failure, so a wrapper (a compositor's exec line, a
        # service) can tell that dosh did not come up.
        return EXIT_FAIL if failure else EXIT_OK

    failure = 0
    restarts: dict = {}

    def handler(_number: int, _frame: Any) -> None:
        stop()
        raise SystemExit(EXIT_OK)

    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, handler)
    try:
        while True:
            for entry in running:
                arguments, name, child = entry
                status = child.poll()
                if status is None:
                    continue
                count = restarts.get(name, 0) + 1
                if not restart_child(count):
                    util.log(
                        "{0} exited ({1}) {2} times; stopping the rest".format(name, status, count - 1)
                    )
                    failure = status
                    return stop()
                restarts[name] = count
                util.log(
                    "{0} exited ({1}); restarting it ({2}/{3})".format(
                        name, status, count, RESTART_LIMIT
                    )
                )
                fresh = subprocess.Popen(
                    util.dosh_argv_prefix() + arguments, start_new_session=True
                )
                entry[2] = fresh
                util.log("started {0} (pid {1})".format(name, fresh.pid))
            time.sleep(0.5)
    except KeyboardInterrupt:
        return stop()


def _signal_group(child: subprocess.Popen, number: int) -> None:
    """Signal a child and everything it started."""
    try:
        os.killpg(child.pid, number)
    except ProcessLookupError:
        pass
    except PermissionError:  # pragma: no cover - unusual process ownership
        import contextlib

        with contextlib.suppress(ProcessLookupError):
            child.send_signal(number)


def _cmd_terminal(args: argparse.Namespace) -> int:
    state = backends.launch_terminal(args.command)
    if not state.present:
        util.die(state.detail)
    return EXIT_OK


def _cmd_lock(args: argparse.Namespace) -> int:
    """Lock the phone: dosh's own curtain, or ``$DOSH_LOCK_COMMAND``.

    The environment variable is checked here rather than inside
    :mod:`dosh.lockscreen` so that setting it removes the curtain from the
    picture entirely -- a session locker is a different program with a different
    idea of what "locked" means, and both at once would be two curtains.
    """
    if os.environ.get("DOSH_LOCK_COMMAND", "").strip():
        return _toggle_result("lock", backends.lock(), quiet=args.quiet)
    from dosh import lockscreen

    return lockscreen.main()


def _cmd_battery(args: argparse.Namespace) -> int:
    """The battery: a plain readout, or the waybar module the bar streams.

    ``watch`` never exits -- it is the ``exec`` of ``custom/dosh-battery``, and its
    lines are what animate the readout.  It lives here rather than in
    :mod:`dosh.bar` because it needs no store and no bus; see ``dosh/battery.py``.
    """
    from dosh import battery

    if getattr(args, "action", None) == "watch":
        return battery.watch()
    print(battery.summary(battery.read()))
    return EXIT_OK


def _cmd_power(args: argparse.Namespace) -> int:
    """Open the power modal (reboot / power off / bootloader).

    A GApplication, so a second invocation raises the running modal rather than
    stacking a second one -- the same shape as ``dosh lock`` and ``dosh apps open``.
    The port opens it on a *hold* of the power button (the port's
    tools/screen-idle.py), and running it by hand is how that path is exercised.
    """
    from dosh import power

    return power.main()


def _cmd_wifi(args: argparse.Namespace) -> int:
    return _switch("wifi", backends.Wifi, args)


def _cmd_bluetooth(args: argparse.Namespace) -> int:
    return _switch("bluetooth", backends.Bluetooth, args)


def _cmd_osk(args: argparse.Namespace) -> int:
    return _switch("keyboard", backends.Osk, args)


def _switch(name: str, backend: Any, args: argparse.Namespace) -> int:
    """``dosh wifi``, ``dosh wifi on``, ``dosh wifi off``, ``dosh wifi status``."""
    action = args.action
    if action == "status":
        state = backend.status()
    elif action == "toggle":
        state = backend.toggle()
    else:
        wanted = action == "on"
        if hasattr(backend, "set_enabled"):
            state = backend.set_enabled(wanted)
        else:
            state = backend.set_visible(wanted)
    return _toggle_result(name, state, quiet=args.quiet)


def _cmd_status(args: argparse.Namespace) -> int:
    store = _store(args)
    states = backends.all_states()
    connection = ipc.session_bus()
    payload = {
        "version": __version__,
        "notifications": {
            "count": store.count(),
            "pinned": len([note for note in store.all() if note.pinned]),
            "store": str(store.path),
        },
        "wifi": states["wifi"].as_dict(),
        "bluetooth": states["bluetooth"].as_dict(),
        "keyboard": states["keyboard"].as_dict(),
        "session": {
            "daemon": bool(connection) and ipc.name_has_owner(connection, ipc.SHELL_BUS_NAME),
            "notifications_owner": ipc.name_has_owner(connection, "org.freedesktop.Notifications")
            if connection
            else False,
            "layer_shell": _layershell_typelib(),
        },
        "paths": {
            "config": str(paths.config_dir()),
            "state": str(paths.state_dir()),
            "data": str(paths.data_dir() or ""),
        },
    }
    if args.json:
        print(json.dumps(payload, indent=1))
        return EXIT_OK
    print("dosh {0}".format(payload["version"]))
    for key in ("wifi", "bluetooth", "keyboard"):
        state = payload[key]
        print("  {0:<12} {1:<12} {2}".format(key, state["label"], state["detail"]))
    print(
        "  {0:<12} {1:<12} {2} pinned".format(
            "notify", payload["notifications"]["count"], payload["notifications"]["pinned"]
        )
    )
    print(
        "  {0:<12} {1:<12}".format(
            "daemon", "running" if payload["session"]["daemon"] else "not running"
        )
    )
    print(
        "  {0:<12} {1:<12}".format(
            "layer-shell", "yes" if payload["session"]["layer_shell"] else "no (window rules)"
        )
    )
    print("  store: {0}".format(payload["notifications"]["store"]))
    return EXIT_OK


def _cmd_paths(args: argparse.Namespace) -> int:
    for name, value in (
        ("config", paths.config_dir()),
        ("state", paths.state_dir()),
        ("store", paths.store_file()),
        ("data", paths.data_dir() or "(none found)"),
        ("runtime", paths.waybar_dir()),
    ):
        print("{0:<8} {1}".format(name, value))
    return EXIT_OK


def _cmd_version(args: argparse.Namespace) -> int:
    print("dosh {0}".format(__version__))
    return EXIT_OK


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------

OK, WARN, FAIL = "ok", "warn", "fail"


def _has_nerd_font() -> bool:
    """Whether a patched font is installed, for the pill's glyphs."""
    return fonts.has_nerd_font()


def _gtk_typelib_version() -> Optional[str]:
    """The GTK4 typelib version, without initialising GTK.

    ``doctor`` should not drag a toolkit (and its portal chatter) into a
    diagnostic run just to answer "is GTK 4 here".
    """
    try:
        import gi

        gi.require_version("GIRepository", "3.0")
        from gi.repository import GIRepository

        repo = GIRepository.Repository.dup_default()
        repo.require("Gtk", "4.0", 0)
        return "{0}.x".format(repo.get_version("Gtk"))
    except Exception:
        return None


def _layershell_typelib() -> bool:
    """Whether the gtk4-layer-shell typelib is present (no GTK import)."""
    try:
        import gi
    except Exception:  # pragma: no cover - no gi at all
        return False
    for version in ("1.0", "0.1"):
        try:
            gi.require_version("Gtk4LayerShell", version)
        except ValueError:
            continue
        return True
    return False


def _command_exists(name: str) -> bool:
    return util.run(["sh", "-c", "command -v {0}".format(shlex.quote(name))], timeout=5).returncode == 0


def _doctor_checks() -> List[Tuple[str, str, str]]:
    """``(name, status, note)`` for everything dosh leans on."""
    checks: List[Tuple[str, str, str]] = []

    def add(name: str, good: bool, note: str = "", *, soft: bool = False) -> None:
        checks.append((name, OK if good else (WARN if soft else FAIL), note))

    connection = ipc.session_bus()
    add(
        "session bus",
        connection is not None,
        "" if connection else "no DBUS_SESSION_BUS_ADDRESS: the daemon, centre and bar cannot talk",
    )
    display = os.environ.get("WAYLAND_DISPLAY", "")
    add(
        "wayland session",
        bool(display),
        display or "dosh draws GTK4 surfaces; a Wayland session is required",
    )

    gtk = _gtk_typelib_version()
    add(
        "gtk4 + pygobject",
        gtk is not None,
        "GTK {0} typelib".format(gtk) if gtk else "install python3-gi and gtk4",
    )
    add(
        "gtk4-layer-shell",
        _layershell_typelib(),
        "optional: without it dosh uses data/compositor window rules",
        soft=True,
    )

    from dosh import bar as bar_module

    waybar = bar_module.resolve_waybar()
    add("waybar", waybar is not None, waybar or "install waybar: `dosh bar` runs it")
    nerd = _has_nerd_font()
    add("nerd font", nerd, fonts.summary(), soft=True)

    # Which battery glyphs this machine will actually get: the tiers are *probed* (see
    # dosh/fonts.py), so "why is my battery plain?" is answered here rather than by reading
    # the source.  Soft, because plenty of good phones have no Nerd Font.
    from dosh import battery as battery_module

    tier = battery_module.font_tier()
    if tier is battery_module.ASCII_TIER:
        glyphs_note = "nothing drawn is available (or DOSH_BAR_PLAIN=1): the plain bar"
    elif tier.ladder:
        glyphs_note = "a Nerd Font icon ladder ({0})".format(tier.ladder[0])
    else:
        glyphs_note = "a drawn cell gauge ({0})".format(tier.filled + tier.empty)
    add(
        "battery glyphs",
        tier is not battery_module.ASCII_TIER,
        "{0} tier: {1}".format(tier.name, glyphs_note),
        soft=True,
    )

    terminal = backends.terminal_argv()[0]
    add(
        "terminal ({0})".format(terminal),
        _command_exists(terminal),
        "the terminal dosh launches (DOSH_TERMINAL)",
    )

    states = backends.all_states()
    add("networkmanager", states["wifi"].present, states["wifi"].detail or "wireless toggle")
    add("bluez", states["bluetooth"].present, states["bluetooth"].detail or "bluetooth toggle")
    add(
        "squeekboard",
        states["keyboard"].present,
        states["keyboard"].detail or "on-screen keyboard toggle",
        soft=True,
    )
    add(
        "loginctl",
        _command_exists("loginctl"),
        "dosh draws its own lock screen; loginctl is used only when "
        "DOSH_LOCK_COMMAND asks for a session locker",
        soft=True,
    )

    if connection is not None:
        ours = ipc.name_has_owner(connection, ipc.SHELL_BUS_NAME)
        add(
            "dosh daemon",
            ours,
            "running" if ours else "not running: `dosh notifyd` (or `dosh session`)",
            soft=True,
        )
        owner = ipc.name_has_owner(connection, "org.freedesktop.Notifications")
        add(
            "notification server",
            owner,
            "" if owner else "the name is unowned: notify-send would fail",
            soft=True,
        )

    data = paths.source_data_dir()
    add("data tree", data is not None, str(data) if data else "run dosh from a checkout or set DOSH_DATA_DIR")

    problem = bar_module.validate_config()
    add("waybar config", problem is None, problem or "renders cleanly")
    return checks


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks = _doctor_checks()
    if args.json:
        print(
            json.dumps(
                {
                    "checks": [
                        dict(zip(("name", "status", "note"), row)) for row in checks
                    ]
                },
                indent=1,
            )
        )
    else:
        for name, status, note in checks:
            print("[{0:>4}] {1:<22} {2}".format(status, name, note))
        failures = [row for row in checks if row[1] == FAIL]
        warnings = [row for row in checks if row[1] == WARN]
        print(
            "\n{0} ok, {1} warning(s), {2} failure(s)".format(
                len(checks) - len(failures) - len(warnings), len(warnings), len(failures)
            )
        )
    return EXIT_FAIL if any(row[1] == FAIL for row in checks) else EXIT_OK


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------


def _copy_file(source: Path, target: Path, *, force: bool) -> str:
    """Copy one file, reporting ``same``/``skip``/``written``.

    Templates (anything containing ``@DOSH@``) are rendered on the way: unit
    ``ExecStart=`` and D-Bus ``Exec=`` have to be absolute commands.
    """
    try:
        text = source.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        payload = source.read_bytes()
    else:
        payload = _render_template(text).encode("utf-8")
    if target.exists():
        try:
            if target.read_bytes() == payload:
                return "same"
        except OSError:
            pass
        if not force:
            return "skip"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return "written"


def _install_tree(source: Path, target: Path, *, force: bool) -> List[Tuple[str, str]]:
    """Copy ``data/``'s known subdirectories, reporting what happened."""
    actions: List[Tuple[str, str]] = []
    for name in paths.DATA_DIRS:
        directory = source / name
        if not directory.is_dir():
            continue
        for item in sorted(directory.rglob("*")):
            if not item.is_file():
                continue
            relative = item.relative_to(source)
            result = _copy_file(item, target / relative, force=force)
            actions.append((result, str(relative)))
    return actions


def _systemctl(*arguments: str) -> Tuple[int, str]:
    if not _command_exists("systemctl"):
        return 127, "systemctl is not installed"
    result = util.run(["systemctl", "--user"] + list(arguments), timeout=20)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


UNITS = ("dosh-notifyd.service", "dosh-bar.service", "dosh-homescreen.service")


def _cmd_install(args: argparse.Namespace) -> int:
    source = paths.source_data_dir()
    if source is None:
        util.die("no data tree to install from (run from a checkout, or set DOSH_DATA_DIR)")
    target = INSTALL_ROOT()
    if source.resolve() == target.resolve():
        util.die(
            "{0} is already the installed tree; run install from the checkout or "
            "set DOSH_DATA_DIR".format(target)
        )

    actions = _install_tree(source, target, force=args.force)
    written = [path for action, path in actions if action == "written"]
    skipped = [path for action, path in actions if action == "skip"]
    print("installed {0} file(s) into {1}".format(len(written), target))
    for path in written:
        print("  + {0}".format(path))
    for path in skipped:
        print("  = {0} (kept yours; --force overwrites)".format(path))

    if args.systemd or args.enable:
        unit_dir = paths.user_systemd_dir()
        for unit in UNITS:
            origin = target / "systemd" / unit
            if not origin.exists():
                continue
            result = _copy_file(origin, unit_dir / unit, force=args.force)
            print("  {0} {1}".format(result, unit_dir / unit))
        code, output = _systemctl("daemon-reload")
        if code != 0:
            util.warn("systemctl --user daemon-reload: {0}".format(output.strip()))
        if args.enable:
            code, output = _systemctl("enable", "--now", *UNITS)
            print("systemctl --user enable --now: {0}".format("ok" if code == 0 else output.strip()))
        else:
            print("enable with: systemctl --user enable --now {0}".format(" ".join(UNITS)))

    if args.dbus_service:
        service_dir = paths.user_dbus_service_dir()
        origin = target / "dbus" / "org.freedesktop.Notifications.service"
        if origin.exists():
            result = _copy_file(origin, service_dir / origin.name, force=args.force)
            print("  {0} {1}".format(result, service_dir / origin.name))
            print(
                "note: this makes dosh the notification server on demand; stop any "
                "other one (mako, dunst, swaync) or it will keep the name"
            )

    if not args.systemd and not args.dbus_service:
        print(
            "\nnext: `dosh bar`, `dosh notifyd` and `dosh home` (or `dosh session`), "
            "then `dosh doctor`"
        )
    return EXIT_OK


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------

EPILOG = """\
examples:
  dosh install --systemd           put the config, stylesheet and units in place
  dosh session                     daemon + bar + homescreen, stopped together
  dosh notify add "hello" "world"  post a test notification
  dosh notify toggle               open or close the centre
  dosh wifi toggle                 radios, keyboard and lock work the same way

keybinds that pair with this (see data/compositor):
  Super+Return  dosh terminal      Super+L       dosh lock
  Super+K       dosh osk toggle    Super+N       dosh notify toggle
  Super+Space   dosh home
"""

SWITCH_ACTIONS = ("on", "off", "toggle", "status")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dosh",
        description="a bare mobile shell for a phone that is really a terminal.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    parser.add_argument("--version", action="version", version="dosh {0}".format(__version__))
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # -- the notification server -----------------------------------------
    notifyd = sub.add_parser("notifyd", help="run the notification server")
    notifyd.add_argument(
        "--replace", action="store_true", help="take the name from whatever holds it"
    )
    notifyd.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_MS,
        metavar="MS",
        help="default expiry for notifications that do not set one (default %(default)s)",
    )
    notifyd.add_argument("--verbose", "-v", action="store_true", help="log every notification")
    notifyd.add_argument("--state", metavar="FILE", help="use a different store file")
    notifyd.set_defaults(handler=_cmd_notifyd)

    # -- notifications ----------------------------------------------------
    notify = sub.add_parser("notify", help="notifications: the centre, and the store")
    notify_sub = notify.add_subparsers(dest="action", metavar="<action>")
    # The bare `dosh notify` lists, so the parent parser needs the same flags its
    # default handler reads.
    notify.add_argument("--state", metavar="FILE", help="use a different store file")
    notify.add_argument("--json", action="store_true", help="machine-readable output")
    notify.add_argument("--quiet", "-q", action="store_true", help="say nothing")
    notify.set_defaults(handler=_cmd_notify_list)

    for name, handler, help_text in (
        ("list", _cmd_notify_list, "list everything waiting (default)"),
        ("count", _cmd_notify_count, "print the badge number"),
        ("watch", _cmd_notify_watch, "stream waybar module JSON (used by the bar)"),
        ("toggle", _cmd_notify_toggle, "open or close the notification centre"),
        ("clear", _cmd_notify_clear, "remove every notification"),
    ):
        entry = notify_sub.add_parser(name, help=help_text)
        entry.set_defaults(handler=handler)
        if name in {"list", "count", "clear", "watch"}:
            entry.add_argument("--state", metavar="FILE", help="use a different store file")
        if name in {"list", "clear"}:
            entry.add_argument("--quiet", "-q", action="store_true", help="say nothing")
        if name == "list":
            entry.add_argument("--json", action="store_true", help="machine-readable output")
        if name == "clear":
            entry.add_argument("--pinned", action="store_true", help="clear pinned ones too")

    add = notify_sub.add_parser("add", help="post a notification (a real test of the daemon)")
    add.add_argument("summary")
    add.add_argument("body", nargs="?", default="")
    add.add_argument("--app", default="dosh", help="app name shown in the centre")
    add.add_argument("--urgency", type=int, default=1, choices=[0, 1, 2])
    add.add_argument("--timeout", type=int, default=-1, metavar="MS", help="-1 default, 0 never")
    add.add_argument("--state", metavar="FILE")
    add.set_defaults(handler=_cmd_notify_add)

    for name, unpin in (("dismiss", False), ("pin", False), ("unpin", True)):
        entry = notify_sub.add_parser(name, help="{0} a notification by id".format(name))
        entry.add_argument("id", type=int)
        entry.add_argument("--quiet", "-q", action="store_true")
        entry.add_argument("--state", metavar="FILE")
        entry.set_defaults(handler=_cmd_notify_pin if name != "dismiss" else _cmd_notify_dismiss, unpin=unpin)

    # -- surfaces ---------------------------------------------------------
    bar = sub.add_parser("bar", help="run waybar with the dosh config")
    bar.add_argument("passthrough", nargs=argparse.REMAINDER, help="extra arguments for waybar")
    bar.set_defaults(handler=_cmd_bar)

    home = sub.add_parser("home", help="show the homescreen")
    home.set_defaults(handler=_cmd_home)

    handle = sub.add_parser(
        "handle",
        help="the gesture edges: swipe up for home, up and hold for recents, in for back",
    )
    handle.set_defaults(handler=_cmd_handle)

    apps_parser = sub.add_parser("apps", help="the app drawer: everything installed")
    apps_parser.add_argument("--json", action="store_true", help="machine-readable output")
    apps_sub = apps_parser.add_subparsers(dest="action", metavar="<action>")
    # The bare `dosh apps` lists, so the parent parser carries the flags its
    # default handler reads -- the same shape `dosh notify` uses.
    apps_parser.set_defaults(handler=_cmd_apps_list)
    apps_open = apps_sub.add_parser("open", help="show the app drawer")
    apps_open.set_defaults(handler=_cmd_apps_open)
    apps_list = apps_sub.add_parser("list", help="list installed applications (default)")
    apps_list.add_argument("--json", action="store_true", help="machine-readable output")
    apps_list.set_defaults(handler=_cmd_apps_list)
    apps_launch = apps_sub.add_parser("launch", help="start one, by id or by name")
    apps_launch.add_argument("id")
    apps_launch.add_argument("--quiet", "-q", action="store_true", help="say nothing")
    apps_launch.set_defaults(handler=_cmd_apps_launch)
    apps_close = apps_sub.add_parser("close", help="close the drawer (what `dosh home` runs)")
    apps_close.set_defaults(handler=_cmd_apps_close)

    settings_parser = sub.add_parser("settings", help="settings: Wi-Fi, Bluetooth")
    settings_parser.set_defaults(handler=_cmd_settings)
    settings_sub = settings_parser.add_subparsers(dest="action", metavar="<action>")
    settings_open = settings_sub.add_parser("open", help="show the settings panel")
    settings_open.set_defaults(handler=_cmd_settings)
    settings_close = settings_sub.add_parser(
        "close", help="close the panel (what `dosh home` runs)"
    )
    settings_close.set_defaults(handler=_cmd_settings_close)

    switch = sub.add_parser(
        "switch", help="the switcher: every open window, one tap away"
    )
    switch.add_argument(
        "action",
        nargs="?",
        default="open",
        choices=("open", "last"),
        help="open the switcher, or jump straight back to the previous window",
    )
    switch.set_defaults(handler=_cmd_switch)

    back = sub.add_parser(
        "back", help="the back gesture: leave the top surface, else tell the window"
    )
    back.set_defaults(handler=_cmd_back)

    fonts_parser = sub.add_parser("fonts", help="the Nerd Font dosh uses, and installing it")
    fonts_parser.set_defaults(handler=_cmd_fonts)
    fonts_sub = fonts_parser.add_subparsers(dest="action", metavar="<action>")
    for name, help_text in (
        ("status", "say whether a Nerd Font is installed (the default)"),
        ("install", "download one into your user fonts, verified against a pinned digest"),
    ):
        fonts_sub.add_parser(name, help=help_text).set_defaults(handler=_cmd_fonts)

    windows = sub.add_parser("windows", help="list the open windows (what `dosh switch` draws)")
    windows.add_argument("--json", action="store_true", help="machine-readable output")
    windows.set_defaults(handler=_cmd_windows)

    session = sub.add_parser("session", help="run daemon + bar + homescreen together")
    session.add_argument("--no-bar", action="store_true")
    session.add_argument("--no-homescreen", action="store_true")
    session.add_argument("--no-handle", action="store_true")
    session.add_argument("--no-daemon", action="store_true")
    session.add_argument("--replace", action="store_true", help="daemon: take the name over")
    session.set_defaults(handler=_cmd_session)

    terminal = sub.add_parser("terminal", help="launch the terminal (ptyxis)")
    terminal.add_argument(
        "command", nargs=argparse.REMAINDER, help="command to run: dosh terminal -- htop"
    )
    terminal.set_defaults(handler=_cmd_terminal)

    # -- switches ---------------------------------------------------------
    for name, handler, help_text in (
        ("wifi", _cmd_wifi, "wireless radio (on|off|toggle|status)"),
        ("bluetooth", _cmd_bluetooth, "bluetooth radio (on|off|toggle|status)"),
        ("osk", _cmd_osk, "on-screen keyboard (on|off|toggle|status)"),
        ("lock", _cmd_lock, "lock the phone (swipe up to open)"),
    ):
        entry = sub.add_parser(name, help=help_text)
        entry.add_argument("--quiet", "-q", action="store_true")
        if name != "lock":
            entry.add_argument("action", nargs="?", default="status", choices=SWITCH_ACTIONS)
        entry.set_defaults(handler=handler)

    # -- the battery ------------------------------------------------------
    # dosh draws its own battery module (dosh/battery.py) because waybar's cannot
    # animate; `dosh battery` is the readout by hand, `dosh battery watch` is what
    # the bar actually runs.
    battery_parser = sub.add_parser(
        "battery", help="the battery: a readout, and the bar's charging animation"
    )
    battery_parser.set_defaults(handler=_cmd_battery)
    battery_sub = battery_parser.add_subparsers(dest="action", metavar="<action>")
    for name, help_text in (
        ("status", "print the battery's state (the default)"),
        ("watch", "stream waybar module JSON (used by the bar)"),
    ):
        battery_sub.add_parser(name, help=help_text).set_defaults(handler=_cmd_battery)

    # -- the power modal --------------------------------------------------
    # Its own noun, not a switch: it takes no on/off, and the port opens it on a
    # *hold* of the power button.  No keybind either -- a hold is not a chord, and
    # `dosh power` by hand is how the modal is developed and demonstrated.
    power_parser = sub.add_parser(
        "power", help="open the power modal: reboot, power off, bootloader"
    )
    power_parser.set_defaults(handler=_cmd_power)

    # -- introspection ----------------------------------------------------
    status = sub.add_parser("status", help="what everything is doing")
    status.add_argument("--json", action="store_true")
    status.add_argument("--state", metavar="FILE")
    status.set_defaults(handler=_cmd_status)

    doctor = sub.add_parser("doctor", help="check the dependencies dosh needs")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(handler=_cmd_doctor)

    install = sub.add_parser("install", help="copy the config and units into place")
    install.add_argument("--force", action="store_true", help="overwrite files you have edited")
    install.add_argument("--systemd", action="store_true", help="also install the user units")
    install.add_argument("--enable", action="store_true", help="install and enable the user units")
    install.add_argument(
        "--dbus-service",
        action="store_true",
        help="also install the D-Bus activation file (offers dosh the notification name)",
    )
    install.set_defaults(handler=_cmd_install)

    sub.add_parser("paths", help="print the directories dosh uses").set_defaults(
        handler=_cmd_paths
    )
    sub.add_parser("version", help="print the version").set_defaults(handler=_cmd_version)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Parse, dispatch, and turn failures into one honest line and a status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return EXIT_USAGE
    _strip_remainder(args)
    try:
        return int(handler(args) or 0)
    except SystemExit as requested:
        # util.die() and friends mean "stop with this status": honour it, but
        # keep main's promise of returning an int (dosh/__main__.py exits on it).
        code = requested.code
        if code is None:
            return EXIT_OK
        return code if isinstance(code, int) else EXIT_FAIL
    except KeyboardInterrupt:
        util.log("interrupted")
        return 130
    except Exception as error:
        if os.environ.get("DOSH_DEBUG"):
            raise
        util.log(str(error))
        return EXIT_FAIL


def _strip_remainder(args: argparse.Namespace) -> None:
    """Drop a leading ``--`` from REMAINDER-style arguments."""
    for attribute in ("passthrough", "command"):
        values = getattr(args, attribute, None)
        if isinstance(values, list) and values and values[0] == "--":
            setattr(args, attribute, values[1:])


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())

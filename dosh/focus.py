"""Focusing a running program's window -- what a home tile does before it launches.

A phone has one screen, so a tile that launches a *second* terminal is a tile that
takes the first one away.  The tile's job is therefore: is this program already
open?  If it is, switch to it; if it is not, launch it.  That half of the job has
no portable answer -- every compositor spells "the windows, and which one is
focused" its own way -- so this module is deliberately narrow and deliberately
honest about it:

* the only implementation is Hyprland's ``hyprctl``, because that is the
  compositor this phone runs.  Measured on the phone: the terminal's window
  ``class`` is ``org.gnome.Ptyxis`` while the command is ``ptyxis``, which is why
  :data:`WINDOW_CLASSES` exists -- a tile matching on the command name would never
  have found the window it launched.
* when ``hyprctl`` is not installed, or is installed with no compositor to answer
  it, :func:`focus` says so and the caller launches the program exactly as it did
  before.  Focusing is an optimisation; launching is still the fallback.

``hyprctl`` needs two things a session-scoped program has and a root shell does
not: ``XDG_RUNTIME_DIR`` and ``HYPRLAND_INSTANCE_SIGNATURE``.  The signature is not
a fixed name -- it carries the compositor's pid and start time -- so it cannot be
hard-coded; :func:`command_env` finds it, which is what lets the focus path be
exercised by hand over ssh as well as from inside the session.

Nothing here imports gi, so the parsing and the choice of window are testable with
no display, exactly like :mod:`dosh.traffic` and :mod:`dosh.network`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from dosh import util

#: The compositor client this module drives, by name (``$PATH`` decides where).
HYPRCTL = "hyprctl"

#: hyprctl is an IPC round trip to a process on this machine: milliseconds.  A
#: bound this short means a wedged compositor cannot make a tap feel dead.
QUERY_TIMEOUT = 3.0

#: The shape of :func:`dosh.util.run`, so the ``run=`` seam has a name to point at.
Runner = Callable[..., subprocess.CompletedProcess]

#: Which window belongs to which program, when the two names differ.  Measured on
#: the phone (Hyprland 0.53.3): ptyxis sets its class to ``org.gnome.Ptyxis``.  The
#: keys are command names; a program not listed here is matched on its own name,
#: case-insensitively, which is what most toolkits give it anyway (``foot`` ->
#: ``Foot``, ``firefox`` -> ``firefox``).
WINDOW_CLASSES: Dict[str, str] = {
    "ptyxis": "org.gnome.Ptyxis",
    "gnome-terminal": "org.gnome.Terminal",
    "kgx": "org.gnome.Console",
}


@dataclass(frozen=True)
class Window:
    """One compositor window, and only what "switch to it" needs."""

    address: str  # the compositor's handle, e.g. "0xaaaacc225a10"
    cls: str  # the window class, e.g. "org.gnome.Ptyxis"
    title: str = ""
    workspace: Optional[int] = None  # the workspace id it lives on, or None
    hidden: bool = False  # on a workspace that is not showing
    mapped: bool = True
    #: Top-left and size, in *layout* coordinates -- the same space ``grim -g`` wants, and
    #: the reason a preview needs no scale arithmetic.  ``None`` when the compositor did
    #: not report them, which is also the answer for a window that cannot be photographed.
    at: Optional[Tuple[int, int]] = None
    size: Optional[Tuple[int, int]] = None


@dataclass(frozen=True)
class Workspace:
    """One compositor workspace, and only what a switcher shows about it."""

    id: int
    name: str = ""
    windows: int = 0
    active: bool = False
    last_title: str = ""  # the title of the workspace's most recent window
    monitor: str = ""


@dataclass(frozen=True)
class Focus:
    """What focusing found, and what it did about it.

    ``ok`` is the only thing a caller has to look at: it is ``False`` for every
    reason -- no hyprctl, no window, a refused dispatch -- and every one of those
    means the same thing to the caller, which is "launch it then".
    """

    window: Optional[Window] = None
    focused: bool = False
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.focused


def available() -> bool:
    """Whether there is a ``hyprctl`` to ask at all."""
    return shutil.which(HYPRCTL) is not None


def signature(hypr_dir: Optional[Path] = None) -> str:
    """The name of Hyprland's instance directory, or ``""``.

    The signature is a directory under ``$XDG_RUNTIME_DIR/hypr`` and it is *not* a
    constant: it carries the compositor's pid and start time, so it changes every
    time the session starts.  Taking the last name sorts by that start time when
    old sessions have left more than one behind.
    """
    root = hypr_dir
    if root is None:
        runtime = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/{0}".format(os.getuid())
        root = Path(runtime) / "hypr"
    try:
        names = sorted(entry.name for entry in root.iterdir() if entry.is_dir())
    except OSError:
        # No runtime directory to look in: not a Hyprland session, which is fine.
        return ""
    return names[-1] if names else ""


def command_env() -> Dict[str, str]:
    """The environment ``hyprctl`` needs, for the callers that lack it.

    Inside the dosh session both variables are already inherited from the
    compositor, so this returns an empty dict and the call is unchanged.  It only
    matters for a hand-run ``dosh`` over ssh, where ``XDG_RUNTIME_DIR`` and the
    instance signature are both missing -- and without them hyprctl answers
    "HYPRLAND_INSTANCE_SIGNATURE not set!  (is hyprland running?)" no matter how
    healthy the session is.
    """
    env: Dict[str, str] = {}
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not runtime:
        runtime = "/run/user/{0}".format(os.getuid())
        env["XDG_RUNTIME_DIR"] = runtime
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip():
        found = signature(Path(runtime) / "hypr")
        if found:
            env["HYPRLAND_INSTANCE_SIGNATURE"] = found
    return env


def class_for(program: str) -> str:
    """The window class a program's window probably carries.

    ``/usr/bin/ptyxis`` and ``ptyxis`` are the same program, and either may be what
    ``$DOSH_TERMINAL`` says, so the path is stripped before the lookup.
    """
    name = os.path.basename(program.strip())
    return WINDOW_CLASSES.get(name, name)


def _pair(value: Any) -> Optional[Tuple[int, int]]:
    """A ``[x, y]`` or ``[w, h]`` out of hyprctl, or ``None`` when it is not one."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        return (int(value[0]), int(value[1]))
    except (TypeError, ValueError):
        return None


def parse_clients(text: str) -> List[Window]:
    """Every window in a ``hyprctl -j clients`` document.

    Anything malformed is skipped rather than raised: this runs from a tile, and a
    compositor mid-upgrade is not a good enough reason to lose a terminal.  An
    entry without an ``address`` is not actionable anyway -- the address is what
    the focus dispatch takes.
    """
    try:
        raw = json.loads(text or "[]")
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    windows: List[Window] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        address = str(item.get("address") or "").strip()
        if not address:
            continue
        workspace = item.get("workspace")
        if not isinstance(workspace, dict):
            workspace = {}
        ident = workspace.get("id")
        windows.append(
            Window(
                address=address,
                cls=str(item.get("class") or ""),
                title=str(item.get("title") or ""),
                workspace=ident if isinstance(ident, int) else None,
                hidden=bool(item.get("hidden")),
                # `mapped` is the one field that says a window is not a window
                # yet: Hyprland reports it false for an X11 window before its
                # first frame, and focusing one of those goes nowhere.
                mapped=item.get("mapped") is not False,
                at=_pair(item.get("at")),
                size=_pair(item.get("size")),
            )
        )
    return windows


def choose(windows: List[Window], cls: str) -> Optional[Window]:
    """The window of class ``cls`` to switch to, or ``None``.

    The class comparison is case-insensitive because a command name is lower case
    and a toolkit's class is not ("foot" vs "Foot").  When a program has several
    windows the visible one wins, and among those the first the compositor listed
    -- which is creation order, so the oldest, which is the one the owner was using
    before the newest got in the way.
    """
    wanted = cls.strip().lower()
    if not wanted:
        return None
    matches = [window for window in windows if window.cls.strip().lower() == wanted]
    if not matches:
        return None
    return sorted(matches, key=lambda window: (window.hidden, not window.mapped))[0]


def _call(runner: Runner, argv: List[str]) -> subprocess.CompletedProcess:
    """Run one hyprctl command, with the environment it may be missing."""
    try:
        return runner(argv, timeout=QUERY_TIMEOUT, env=command_env() or None)
    except OSError as error:
        # A test's runner may raise instead of exiting 127; callers here only ever
        # want an exit status.
        return subprocess.CompletedProcess(argv, 127, "", str(error))


def dispatch(*args: str, run: Optional[Runner] = None) -> bool:
    """``hyprctl dispatch <args>``; ``True`` when the compositor took it.

    Public because anything that moves windows -- the switcher, a future task
    killer -- has to say ``focuswindow``/``workspace``/``killwindow`` by hand, and
    re-deriving how to call ``hyprctl`` a second time is how the command environment
    and the timeout drift apart.
    """
    return _call(run or util.run, [HYPRCTL, "dispatch", *args]).returncode == 0


def clients(*, run: Optional[Runner] = None) -> Optional[List[Window]]:
    """The windows the compositor is showing, or ``None`` when it cannot say.

    ``None`` and ``[]`` are different answers: ``[]`` is "no windows", ``None`` is
    "no compositor to ask".  A caller does the same thing either way; only one of
    the two is worth a log line.
    """
    result = _call(run or util.run, [HYPRCTL, "-j", "clients"])
    if result.returncode != 0:
        return None
    return parse_clients(result.stdout or "")


def focus(name: str, *, run: Optional[Runner] = None) -> Focus:
    """Switch to the window of program ``name``, or report that there is none.

    ``name`` may be a command (``ptyxis``) or a window class
    (``org.gnome.Ptyxis``); :func:`class_for` bridges the two.  Focusing and
    *showing the right workspace* are one operation here: Hyprland's focuswindow
    changes which window is focused without changing which workspace is on screen,
    so a terminal two workspaces away would take the keyboard while the owner kept
    looking at the homescreen.
    """
    wanted = class_for(name)
    if not available():
        # The documented fallback, and the reason this module is safe to call from
        # a tile on any compositor: no hyprctl, no focusing, launch as before.
        return Focus(detail="hyprctl is not installed")

    found = clients(run=run)
    if found is None:
        return Focus(detail="hyprctl could not list windows")
    window = choose(found, wanted)
    if window is None:
        return Focus(detail="no {0} window is open".format(wanted))
    return raise_window(window, run=run)


def raise_window(window: Window, *, run: Optional[Runner] = None) -> Focus:
    """Bring one window to the front, on its own workspace.

    Focusing and *showing the right workspace* are one operation here: Hyprland's
    focuswindow changes which window is focused without changing which workspace is on
    screen, so a window two workspaces away would take the keyboard while the owner kept
    looking at the homescreen.

    Split out of :func:`focus` because a switcher picks a window by *address*, having
    drawn it, and does not want to go looking for it by class again.
    """
    runner = run or util.run
    if not dispatch("focuswindow", "address:{0}".format(window.address), run=runner):
        return Focus(
            window,
            detail="the compositor refused to focus {0}".format(window.title or window.cls),
        )
    detail = "focused {0}".format(window.title or window.cls)
    if window.workspace is not None and window.workspace > 0:
        # A special (scratchpad) workspace has a negative id and is shown by name,
        # not by id, so it is left alone: guessing would move the owner to an
        # empty workspace and hide the window they asked for.
        dispatch("workspace", str(window.workspace), run=runner)
        detail += " on workspace {0}".format(window.workspace)
    return Focus(window, focused=True, detail=detail)


# ---------------------------------------------------------------------------
# Workspaces (the other half of a switcher)
# ---------------------------------------------------------------------------


def parse_workspaces(text: str, *, active_id: Optional[int] = None) -> List[Workspace]:
    """Every workspace in a ``hyprctl -j workspaces`` document.

    Malformed entries are skipped rather than raised, for :func:`parse_clients`'s
    reason: this runs from a switcher, and a compositor mid-upgrade is not a good
    enough reason to lose it.  An entry with no integer ``id`` is not addressable --
    the id is what ``workspace`` takes -- so it is not a workspace dosh can use.
    """
    try:
        raw = json.loads(text or "[]")
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    found: List[Workspace] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        ident = item.get("id")
        if not isinstance(ident, int):
            continue
        found.append(
            Workspace(
                id=ident,
                name=str(item.get("name") or ident),
                windows=int(item.get("windows") or 0),
                active=(active_id is not None and ident == active_id),
                last_title=str(item.get("lastwindowtitle") or ""),
                monitor=str(item.get("monitor") or ""),
            )
        )
    return sorted(found, key=lambda workspace: workspace.id)


def active_workspace(*, run: Optional[Runner] = None) -> Optional[int]:
    """The id of the workspace on screen, or ``None`` when there is nothing to ask."""
    if not available():
        return None
    result = _call(run or util.run, [HYPRCTL, "-j", "activeworkspace"])
    if result.returncode != 0:
        return None
    try:
        document = json.loads(result.stdout or "{}")
    except ValueError:
        return None
    ident = document.get("id") if isinstance(document, dict) else None
    return ident if isinstance(ident, int) else None


def previous(*, run: Optional[Runner] = None) -> bool:
    """Switch back to whichever window was focused before this one.

    Android's quick switch: a flick along the gesture bar swaps to the last app, and
    Hyprland has the verb for it (``focuscurrentorlast``) -- so dosh does not have to
    remember a stack of its own and get it out of step with the compositor's.
    """
    return dispatch("focuscurrentorlast", run=run)


def send_key(key: str, *, run: Optional[Runner] = None) -> bool:
    """Ask the compositor to press ``key`` in the focused window.

    This is how "back" reaches a window that has no back protocol: Hyprland's
    ``sendshortcut`` takes one comma-joined argument (modifiers, key, window), and with
    no modifier it is a bare keypress.  Best-effort by nature -- a compositor too old to
    know the dispatcher says so by refusing, and the caller carries on.
    """
    return dispatch("sendshortcut", ",{0},activewindow".format(key), run=run)


def workspaces(*, run: Optional[Runner] = None) -> Optional[List[Workspace]]:
    """Every workspace, with the active one marked.

    ``None`` and ``[]`` are different answers, as in :func:`clients`: ``[]`` is "no
    workspaces" and ``None`` is "no compositor to ask".  A caller does the same thing
    either way; only one of the two is worth a log line.
    """
    if not available():
        return None
    result = _call(run or util.run, [HYPRCTL, "-j", "workspaces"])
    if result.returncode != 0:
        return None
    return parse_workspaces(result.stdout or "", active_id=active_workspace(run=run))

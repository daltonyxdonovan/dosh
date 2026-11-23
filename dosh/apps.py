"""Which applications are installed, and how to start one.

dosh's homescreen has exactly one way out: ptyxis.  That is deliberate -- the
phone *is* a terminal -- but a terminal that can start nothing else is a
terminal you can only fix by typing, which on a phone with no keyboard is not a
way out at all.  So this module answers the two questions a launcher asks and
nothing more:

* what is installed (:func:`discover`), and
* how do I start it (:func:`launch`).

The catalogue is the desktop-entry database every freedesktop machine already
has.  Keeping a list of dosh's own would go stale the first time a package was
installed, so instead dosh reads the same ``.desktop`` files a GNOME or phosh
session reads, in the same order, and honours the same shadowing: a file in
``$XDG_DATA_HOME`` beats one of the same name in ``$XDG_DATA_DIRS``, which is
the only reason "drop a file in ``~/.local/share/applications`` to change a
launcher" is true.

Nothing here imports gi, so the whole catalogue is testable with no display and
no session bus -- the same rule the notification store follows.  ``$DOSH_APPS_DIRS``
pins the search path outright, so the tests read a scratch tree and never the
machine they run on.
"""

from __future__ import annotations

import configparser
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

#: The subdirectory of every XDG data directory that holds desktop entries.
APPLICATIONS = "applications"

#: The XDG defaults, used when the environment names nothing.
DEFAULT_DATA_HOME = ".local/share"
DEFAULT_DATA_DIRS = ("/usr/local/share", "/usr/share")

#: The one section a desktop entry must have.
SECTION = "Desktop Entry"

#: Field codes that stand for an argument dosh has none of, so they are removed:
#: ``%U``/``%u`` (URLs) and ``%F``/``%f`` (files).  ``%i`` (an icon argument),
#: ``%c`` (the application's name) and ``%k`` (the entry's own path) are removed
#: too -- dosh has nothing to put in their place, and a half-substituted argument
#: is worse than none.
REPLACED_CODES = frozenset("UuFfick")

#: What counts as "true" in a desktop entry.  The spec says ``true``/``false``;
#: the extra spellings are the ones that turn up in hand-written files.
TRUTHY = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class App:
    """One launchable desktop entry, and only the parts dosh uses."""

    id: str  # the file's basename without ``.desktop``
    name: str  # ``Name=``, or the id when the entry has none
    exec_line: str = ""  # ``Exec=``, field codes and all (``launch`` cleans it)
    icon: str = ""
    comment: str = ""
    terminal: bool = False
    categories: Tuple[str, ...] = ()


def strip_field_codes(exec_line: str) -> str:
    """Remove desktop-entry ``%`` field codes, decoding ``%%`` to a bare ``%``.

    The order matters and is the whole reason this is a scanner rather than a
    handful of ``str.replace`` calls.  ``-set=100%%f`` means a literal ``%``
    followed by ``f``; removing ``%f`` first -- which is what a naive
    ``replace("%f", "")`` does -- leaves a bare ``%`` and changes the argument.
    Walking left to right and consuming either two characters or one never
    re-reads a character that a ``%%`` already accounted for.
    """
    out: List[str] = []
    index = 0
    length = len(exec_line)
    while index < length:
        char = exec_line[index]
        if char != "%" or index + 1 >= length:
            out.append(char)
            index += 1
            continue
        code = exec_line[index + 1]
        if code == "%":
            out.append("%")
        elif code in REPLACED_CODES:
            pass  # a field code with no argument behind it
        else:
            # An unknown code (`%z`) or a lone `%`: keep what was typed rather
            # than eat characters the entry meant to pass through.
            out.append(char)
            out.append(code)
        index += 2
    return "".join(out)


def exec_argv(exec_line: str) -> List[str]:
    """The argv to run for a desktop entry's ``Exec`` line.

    Strip first, split second: ``shlex`` has to see the quotes the entry actually
    wrote, and ``Popen`` has to see an argv that has no field codes left in it.
    """
    return shlex.split(strip_field_codes(exec_line))


def _flag(section: configparser.SectionProxy, name: str) -> bool:
    """Read a desktop-entry boolean, forgivingly."""
    return section.get(name, "").strip().lower() in TRUTHY


def _categories(section: configparser.SectionProxy) -> Tuple[str, ...]:
    """``Categories=Utility;Calculator;`` as a tuple, empty fields dropped."""
    raw = section.get("categories", "")
    return tuple(part for part in (field.strip() for field in raw.split(";")) if part)


def _parse(path: Path) -> Optional[App]:
    """One ``.desktop`` file, or ``None`` when it is not a launchable application.

    Interpolation is off because a desktop file is full of ``%`` -- leaving it on
    makes ``configparser`` throw the moment it reads an ``Exec`` line.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text, source=str(path))
    except configparser.Error:
        return None
    if not parser.has_section(SECTION):
        return None
    entry = parser[SECTION]
    if entry.get("type", "").strip().lower() != "application":
        return None
    if _flag(entry, "nodisplay") or _flag(entry, "hidden"):
        return None
    identifier = path.name[: -len(".desktop")]
    return App(
        id=identifier,
        name=entry.get("name", "").strip() or identifier,
        exec_line=entry.get("exec", "").strip(),
        icon=entry.get("icon", "").strip(),
        comment=entry.get("comment", "").strip(),
        terminal=_flag(entry, "terminal"),
        categories=_categories(entry),
    )


def desktop_dirs() -> List[Path]:
    """Every ``applications`` directory to search, in shadowing order.

    ``$DOSH_APPS_DIRS`` replaces the XDG lookup outright.  It is a colon-separated
    list of *data* directories, exactly like ``$XDG_DATA_DIRS`` -- the
    ``applications/`` subdirectory is appended to each -- which is what lets the
    test suite run against a scratch tree instead of the machine.
    """
    override = os.environ.get("DOSH_APPS_DIRS", "").strip()
    if override:
        roots = [Path(part).expanduser() for part in override.split(os.pathsep) if part.strip()]
    else:
        home = os.environ.get("XDG_DATA_HOME", "").strip()
        data_home = Path(home).expanduser() if home else Path.home() / DEFAULT_DATA_HOME
        system = os.environ.get("XDG_DATA_DIRS", "").strip()
        parts = system.split(os.pathsep) if system else list(DEFAULT_DATA_DIRS)
        roots = [data_home] + [Path(part).expanduser() for part in parts if part.strip()]
    return [root / APPLICATIONS for root in roots]


def discover() -> List[App]:
    """Every installed application, deduplicated and sorted by name.

    Earlier directories shadow later ones by ``id``, so the user's copy in
    ``$XDG_DATA_HOME`` wins over the package's in ``/usr/share``.  The result is
    sorted by name and *not* by id because that is the order a person reads a
    list in; the id is only the tie-break, so the sort is stable for two entries
    that share a name.
    """
    found: Dict[str, App] = {}
    for directory in desktop_dirs():
        for path in sorted(directory.rglob("*.desktop")):
            app = _parse(path)
            if app is not None:
                found.setdefault(app.id, app)
    return sorted(found.values(), key=lambda app: (app.name.casefold(), app.id))


def find(id_or_name: str) -> Optional[App]:
    """Look an application up by its id or its name; ``None`` if neither matches.

    Exact matches win over case-insensitive ones, so ``find("Calculator")``
    cannot be captured by something that merely spells it differently, and a
    trailing ``.desktop`` is accepted because that is how the file is named.
    """
    wanted = id_or_name.strip()
    if not wanted:
        return None
    if wanted.endswith(".desktop"):
        wanted = wanted[: -len(".desktop")]
    apps = discover()
    probes = (
        lambda app: app.id == wanted,
        lambda app: app.name == wanted,
        lambda app: app.id.casefold() == wanted.casefold(),
        lambda app: app.name.casefold() == wanted.casefold(),
    )
    for probe in probes:
        for app in apps:
            if probe(app):
                return app
    return None


def launch(app: App) -> None:
    """Start an application in its own session, and do not wait for it.

    ``start_new_session=True`` is the point: dosh runs under a supervisor, so a
    program started as its child would be killed with the shell -- and the one
    thing a phone must survive is the shell restarting.  The child gets no
    terminal of its own, because on this phone there is nowhere for one to be
    drawn.
    """
    argv = exec_argv(app.exec_line)
    if not argv:
        raise ValueError("application {0!r} has no Exec line to run".format(app.id))
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )

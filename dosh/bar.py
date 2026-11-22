"""The waybar side of dosh: the pill's data, and the config it runs from.

The pill is a ``custom`` module.  Waybar's docs are explicit that a script which
does not exit is streamed: each line it prints replaces the module's data.  So
``dosh notify watch`` prints one line immediately and another on every store
change, and the badge updates the instant a notification arrives -- no polling.

``data/waybar/config.jsonc`` carries ``@DOSH@`` where the command goes, because
waybar execs through a shell and ``dosh`` is not guaranteed to be on ``$PATH``
(it usually is not, in a systemd user unit).  :func:`render_config` writes the
resolved copy into ``$XDG_RUNTIME_DIR/dosh``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from dosh import palette, paths, util  # noqa: E402
from dosh.ipc import POLL_SECONDS, watch_store  # noqa: E402
from dosh.store import Note, Store, relative_time  # noqa: E402

#: Nerd Font glyphs (nf-fa-bell, nf-fa-home, nf-fa-keyboard).
#: ``DOSH_BAR_ASCII=1`` exists for machines without a patched font -- ``dosh doctor``
#: says which you have.
GLYPHS = {"bell": "\uf0f3", "home": "\uf015", "keyboard": "\uf11c"}
ASCII_GLYPHS = {"bell": "notify", "home": "home", "keyboard": "keyboard"}

#: The home button's glyph is the one glyph that lives in ``waybar/config.jsonc``,
#: and that file is JSON: it carries the glyph as a ``\uXXXX`` escape.  Both
#: spellings have to be swapped for ASCII mode to work on a machine with no Nerd
#: Font (the first attempt missed the escape and drew a tofu box next to "notify").
HOME_GLYPH_FORMS = (GLYPHS["home"], "\\u{0:04x}".format(ord(GLYPHS["home"])))

#: Every glyph the *config file* carries, as opposed to the ones dosh renders into
#: the pill's markup itself: the home button and the keyboard button.  They share
#: the home button's two-spellings problem.
CONFIG_GLYPHS = {"home": GLYPHS["home"], "keyboard": GLYPHS["keyboard"]}

#: The battery's icons are Nerd Font glyphs in the same file, and they get the same
#: treatment: in ASCII mode the bar says "92%" rather than a box and "92%".
BATTERY_GLYPHS = ("\uf244", "\uf243", "\uf242", "\uf241", "\uf240")

PLACEHOLDER = "@DOSH@"

#: Emitted for the pill's ``class`` so style.css can react (urgent = orange).
CLASS_EMPTY = "empty"
CLASS_FULL = "full"
CLASS_URGENT = "urgent"


def ascii_mode() -> bool:
    """Whether to use plain words instead of Nerd Font glyphs."""
    return util.parse_bool(os.environ.get("DOSH_BAR_ASCII")) is True


def glyph(name: str) -> str:
    """A glyph for ``bell``/``home``, honouring ``DOSH_BAR_ASCII``."""
    table = ASCII_GLYPHS if ascii_mode() else GLYPHS
    return table.get(name, "")


def badge_markup(count: int, *, ascii_only: Optional[bool] = None) -> str:
    """Pill text: the bell, plus the count in Ubuntu orange.

    Waybar passes custom-module text through as Pango markup (``escape`` is off
    by default), which is what lets one module hold two colours.
    """
    plain = ascii_mode() if ascii_only is None else ascii_only
    bell = ASCII_GLYPHS["bell"] if plain else GLYPHS["bell"]
    if count <= 0:
        return bell
    accent = palette.color("orange")
    return "{0} <span foreground='{1}' weight='bold'>{2}</span>".format(bell, accent, count)


def tooltip(notes: Sequence[Note], *, now: Optional[float] = None) -> str:
    """One line per notification: app, then what it said, then how long ago."""
    if not notes:
        return "No notifications"
    lines: List[str] = []
    for note in notes[:12]:
        label = note.app or "notification"
        stamp = relative_time(note.created, now)
        suffix = " [pinned]" if note.pinned else ""
        lines.append("{0}: {1}{2} \u2014 {3}".format(label, note.title, suffix, stamp))
    if len(notes) > 12:
        lines.append("\u2026 and {0} more".format(len(notes) - 12))
    return "\n".join(lines)


def payload(store: Store, *, now: Optional[float] = None) -> Dict[str, Any]:
    """The dict waybar's ``return-type: json`` module expects."""
    notes = store.all()
    count = len(notes)
    classes = [CLASS_FULL if count else CLASS_EMPTY]
    if any(note.urgency >= 2 for note in notes):
        classes.append(CLASS_URGENT)
    return {
        "text": badge_markup(count),
        "tooltip": tooltip(notes, now=now),
        "class": classes,
        "percentage": 0,
    }


def render(store: Store, *, now: Optional[float] = None) -> str:
    """One JSON line for the pill."""
    return json.dumps(payload(store, now=now), ensure_ascii=False)


def _silence_stdout() -> None:
    """Point stdout at ``/dev/null`` after a broken pipe.

    Without this, CPython's exit-time flush of the broken pipe fails and the
    process exits with status 120 — so every waybar restart would look like a
    watcher crash to whatever is supervising dosh.
    """
    try:
        descriptor = os.open(os.devnull, os.O_WRONLY)
        os.dup2(descriptor, sys.stdout.fileno())
        os.close(descriptor)
    except OSError:  # pragma: no cover - nothing sensible left to do here
        pass


def watch(*, state_path: Optional[str] = None, poll_seconds: float = POLL_SECONDS) -> int:
    """Stream pill updates to waybar until waybar (or the user) goes away.

    Waybar reads this as a never-ending script, so the process has to die when
    waybar does.  A closed pipe is only detectable by writing, so the fallback
    poll re-emits the current line as a heartbeat: that is what stops a watcher
    from outliving a waybar restart and piling up.
    """
    store = Store(state_path) if state_path else Store()
    loop = GLib.MainLoop()
    state = {"line": None}

    def write(line: str) -> bool:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, OSError):
            # waybar is gone: nothing left to update, and nobody to be updated.
            _silence_stdout()
            loop.quit()
            return False
        return True

    def emit(*, heartbeat: bool = False) -> None:
        store.reload_if_changed()
        line = render(store)
        if line == state["line"] and not heartbeat:
            return
        if write(line):
            state["line"] = line

    def heartbeat() -> bool:
        # Re-send what waybar already has; the point is to notice the pipe.
        if state["line"] is not None:
            emit(heartbeat=True)
        # Must be explicit: a callback returning None removes its own source,
        # which would make this fire once and then stop.
        return GLib.SOURCE_CONTINUE

    emit()
    watcher = watch_store(lambda: emit(), path=store.path, poll_seconds=poll_seconds)
    heartbeat_source = (
        GLib.timeout_add(int(poll_seconds * 1000), heartbeat) if poll_seconds else 0
    )

    def stop() -> bool:
        loop.quit()
        return GLib.SOURCE_REMOVE

    import signal

    for number in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, number, stop)
    try:
        loop.run()
    finally:
        watcher.stop()
        if heartbeat_source:
            GLib.source_remove(heartbeat_source)
    return 0


# ---------------------------------------------------------------------------
# Config rendering and running the bar
# ---------------------------------------------------------------------------


def dosh_command() -> str:
    """The absolute command waybar should exec, quoted per argument.

    Quoting the whole string (``'/usr/bin/python3 -m dosh'``) would make the
    shell look for a program with spaces in its name: each element is quoted on
    its own so a ``$DOSH_COMMAND`` in a directory with spaces still works.
    """
    return " ".join(shlex.quote(part) for part in util.dosh_argv_prefix())


def strip_jsonc(text: str) -> str:
    """Remove ``//`` comments and trailing commas so the config can be validated.

    Waybar accepts JSONC; :mod:`json` does not.  Only used by ``dosh doctor`` and
    the test suite -- the file waybar reads is left exactly as authored.
    """
    without_block = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    lines = []
    for line in without_block.splitlines():
        stripped = _strip_line_comment(line)
        lines.append(stripped)
    return re.sub(r",(\s*[}\]])", r"\1", "\n".join(lines))


def _strip_line_comment(line: str) -> str:
    """Drop a ``//`` comment that is not inside a string."""
    in_string = False
    escaped = False
    for index, char in enumerate(line):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "/" and line[index : index + 2] == "//":
            return line[:index]
    return line


def config_text() -> str:
    """The shipped waybar config with ``@DOSH@`` resolved.

    ASCII mode swaps the glyphs that live in the config file (the home and keyboard
    buttons) for their words here, in the *rendered* copy: the shipped file is data a
    user may edit, and it stays exactly as authored.  The bell is dosh's own and is
    handled by :func:`badge_markup`.
    """
    raw = paths.data_file("waybar", "config.jsonc").read_text(encoding="utf-8")
    text = raw.replace(PLACEHOLDER, dosh_command())
    if ascii_mode():
        for name, glyph_text in CONFIG_GLYPHS.items():
            for form in (glyph_text, "\\u{0:04x}".format(ord(glyph_text))):
                text = text.replace(form, ASCII_GLYPHS[name])
        for glyph_text in BATTERY_GLYPHS:
            for form in (glyph_text, "\\u{0:04x}".format(ord(glyph_text))):
                text = text.replace('"{0}"'.format(form), '""')
    return text


def render_config(directory: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """Write the resolved config and stylesheet where waybar can read them.

    Returns ``{"config": Path, "style": Path}``.
    """
    target = Path(directory) if directory is not None else paths.waybar_dir()
    target.mkdir(parents=True, exist_ok=True)
    config_path = target / "config.jsonc"
    style_path = target / "style.css"
    config_path.write_text(config_text(), encoding="utf-8")
    if not style_path.exists():
        style_path.write_text(
            paths.data_file("waybar", "style.css").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    return {"config": config_path, "style": style_path}


def validate_config(text: Optional[str] = None) -> Optional[str]:
    """Return an error message when the rendered config is not valid JSON."""
    try:
        document = json.loads(strip_jsonc(text if text is not None else config_text()))
    except ValueError as error:
        return str(error)
    if PLACEHOLDER in json.dumps(document):
        return "{0} was not substituted".format(PLACEHOLDER)
    for key in ("modules-left", "modules-right", "modules-center"):
        for name in document.get(key, []):
            if name not in document:
                return "{0} lists {1}, which has no definition".format(key, name)
    return None


def resolve_waybar() -> Optional[str]:
    """The waybar binary, or ``None``."""
    return shutil.which("waybar")


def run(directory: Optional[os.PathLike] = None, argv: Sequence[str] = ()) -> int:
    """Run waybar against the rendered dosh config (replacing this process)."""
    binary = resolve_waybar()
    if binary is None:
        util.die("waybar is not installed (install it, or see docs/ARCHITECTURE.md)")
    rendered = render_config(directory)
    problem = validate_config(rendered["config"].read_text(encoding="utf-8"))
    if problem:
        util.die("rendered waybar config is invalid: {0}".format(problem))
    command = [
        binary,
        "-c",
        str(rendered["config"]),
        "-s",
        str(rendered["style"]),
    ] + [str(item) for item in argv]
    util.log("waybar {0}".format(" ".join(command[1:])))
    try:
        os.execvp(binary, command)
    except OSError as error:  # pragma: no cover - exec failure
        util.die("cannot run waybar: {0}".format(error))
    return 127


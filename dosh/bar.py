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
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from dosh import appearance, palette, paths, stream, util  # noqa: E402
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


def badge_markup(
    count: int, *, ascii_only: Optional[bool] = None, scheme: Optional[str] = None
) -> str:
    """Pill text: the bell, plus the count in Ubuntu orange.

    Waybar passes custom-module text through as Pango markup (``escape`` is off
    by default), which is what lets one module hold two colours.
    """
    plain = ascii_mode() if ascii_only is None else ascii_only
    bell = ASCII_GLYPHS["bell"] if plain else GLYPHS["bell"]
    if count <= 0:
        return bell
    accent = palette.color("orange", scheme=scheme)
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


def payload(
    store: Store, *, now: Optional[float] = None, scheme: Optional[str] = None
) -> Dict[str, Any]:
    """The dict waybar's ``return-type: json`` module expects."""
    notes = store.all()
    count = len(notes)
    classes = [CLASS_FULL if count else CLASS_EMPTY]
    if any(note.urgency >= 2 for note in notes):
        classes.append(CLASS_URGENT)
    return {
        "text": badge_markup(count, scheme=scheme),
        "tooltip": tooltip(notes, now=now),
        "class": classes,
        "percentage": 0,
    }


def render(
    store: Store, *, now: Optional[float] = None, scheme: Optional[str] = None
) -> str:
    """One JSON line for the pill."""
    return json.dumps(payload(store, now=now, scheme=scheme), ensure_ascii=False)


def watch(*, state_path: Optional[str] = None, poll_seconds: float = POLL_SECONDS) -> int:
    """Stream pill updates to waybar until waybar (or the user) goes away.

    Waybar reads this as a never-ending script, so it has to die when waybar does: a
    closed pipe is the only signal, and writing is the only way to find it -- which is
    :class:`dosh.stream.Emitter`'s job now.  The store watcher already polls
    (``poll_seconds``), and that poll drives the emitter's heartbeat too: an unchanged
    line is re-sent on the same cadence, so a waybar that went away is noticed without
    a second timer.
    """
    store = Store(state_path) if state_path else Store()
    loop = GLib.MainLoop()
    emitter = stream.Emitter(heartbeat=poll_seconds or None)
    # Read once: a scheme change is a restart of the bar (see dosh/appearance.py), and
    # re-reading the file on every poll would be a stat per store change for nothing.
    scheme = appearance.scheme()
    alive = {"yes": True}

    def pump() -> None:
        store.reload_if_changed()
        if not emitter.send(render(store, scheme=scheme)):
            alive["yes"] = False
            loop.quit()

    pump()
    watcher = watch_store(pump, path=store.path, poll_seconds=poll_seconds)

    def stop() -> bool:
        loop.quit()
        return GLib.SOURCE_REMOVE

    import signal

    for number in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, number, stop)
    try:
        # If the very first write found no waybar, there is nothing to loop for.
        if alive["yes"]:
            loop.run()
    finally:
        watcher.stop()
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
    return text


def style_text(scheme: Optional[str] = None) -> str:
    """The waybar stylesheet for the scheme in force, with its literals rewritten.

    waybar parses this with a bare ``GtkCssProvider`` and cannot use ``@define-color``,
    so the shipped file holds the canonical (dark) values and the differences between
    schemes are substituted in by *key*.  The file a user may edit stays the dark
    reference, and ``tests/test_palette.py`` is what keeps it honest.
    """
    chosen = appearance.scheme() if scheme is None else scheme
    raw = paths.data_file("waybar", "style.css").read_text(encoding="utf-8")
    for canonical, themed in palette.translation("dark", chosen).items():
        raw = raw.replace(canonical, themed)
    return raw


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
        style_path.write_text(style_text(), encoding="utf-8")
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


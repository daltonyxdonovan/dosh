"""The screen timeout: the one dosh setting that a *different* process reads.

dosh does not darken this screen.  ``pu-screen`` does -- a root system unit in the
port (the port's ``tools/screen-idle.py``) that watches ``/dev/input`` and turns the output off
with ``hyprctl dispatch dpms off`` after a stretch with no input.  The number it used
was fixed at 60 s in its unit file, and a unit file is root's: a Settings tap cannot
write one, and a panel that cannot change the thing it names is a switch that does
nothing.

So the two halves meet at a file.  This module owns it, the panel writes it, and the
daemon re-reads it on every pass of its loop -- which is the point of a file rather
than a restart: a timeout that only took effect after ``systemctl restart pu-screen``
is one the owner cannot set from the phone, which is where they are when they want it.

The path and the shape are a contract with that daemon, which names the same relative
path from the session user's home.  One integer, in seconds::

    {"version": 1, "timeout": 60}          # 0 means never

Decisions worth stating, because each would otherwise be re-litigated in a bug report:

* **The file is the contract, not the panel.**  Any non-negative integer in it is
  honoured (``{"timeout": 45}`` darkens after 45 s), because a hand-written value is
  how a timeout the panel does not offer can still be used.  The panel's job is to
  make the common values one tap; it is not the file's schema.
* **0 means never**, spelled that way because the same daemon already reads
  ``PU_DOZE_IDLE=0`` as off.  One file, one convention for "disabled".
* **A missing or unreadable file is not 0.**  It means "no opinion", and the daemon
  falls back to its own documented 60 s.  A typo here must never produce a screen that
  never sleeps -- on an OLED that is burn-in, not a preference.
* **A negative is not "never" either.**  It is nonsense, and the safe reading of
  nonsense is the documented default rather than a phone that never darkens.
* **The write is atomic** (temp, then ``os.replace``), for the store's reason: the
  daemon may read at any moment, and a reader that catches a half-written file is a
  panel that darkens at the wrong time.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from dosh import paths

#: Bumped when the on-disk shape changes incompatibly.  This module and the daemon both
#: read the one integer and ignore this, so it is not a version gate: it is there so a
#: future shape can be told apart from this one.
SCHEMA_VERSION = 1

#: The file, under :func:`dosh.paths.config_dir`.  The port's daemon keeps its own copy
#: of the same relative path (the port's ``tools/screen-idle.py``, ``SCREEN_SETTING_RELPATH``):
#: two names for one file, and neither may drift without the other.
SETTING_FILE = "screen.json"

#: Seconds with no input before the screen goes dark.  ``0`` is *never*, and it is not
#: the default, because an OLED that never sleeps burns in.
NEVER = 0

#: The shipped default, and it is 60 for a measured reason rather than being a round
#: number: the port's ``scripts/60-rootfs.sh`` writes the same 60 into dconf's
#: ``idle-delay`` for the phosh fallback, and the port's ``tools/screen-idle.py``
#: carries it as ``DEFAULT_IDLE``.
#: Three places, one number; ``tests/test_screen.py`` fails if this one drifts.
DEFAULT = 60

#: What the panel offers, shortest first.  15 s exists because an OLED in a pocket is
#: worth darkening quickly; 10 minutes because a phone you are reading is not idle.  The
#: list is short on purpose: every value in it is one someone would actually choose.
CHOICES: Tuple[int, ...] = (NEVER, 15, 30, 60, 120, 300, 600)


@dataclass(frozen=True)
class Result:
    """What writing the setting did.  The same shape ``dosh.device`` uses."""

    ok: bool
    detail: str = ""


def _count(number: int, noun: str) -> str:
    """``1 minute`` / ``2 minutes``.  A phone reads a wrong plural as a typo."""
    return "{0} {1}".format(number, noun if number == 1 else noun + "s")


def label(seconds: int) -> str:
    """One value as a phone-sized phrase: ``Never``, ``30 seconds``, ``1 minute``.

    Built from parts rather than looked up in a table, so a hand-written 90 s has an
    honest name (``1 minute 30 seconds``) instead of falling through to a blank row or,
    worse, to whichever table entry happened to be nearest.
    """
    if seconds == NEVER:
        return "Never"
    minutes, rest = divmod(int(seconds), 60)
    parts = []
    if minutes:
        parts.append(_count(minutes, "minute"))
    if rest or not parts:
        parts.append(_count(rest, "second"))
    return " ".join(parts)


def choices() -> List[Tuple[int, str]]:
    """Every value the panel offers, as ``(seconds, label)``, shortest first."""
    return [(value, label(value)) for value in CHOICES]


def normalise(value) -> Optional[int]:
    """An integer number of seconds, or ``None`` when the value is not one.

    ``None`` is the only "I cannot use this" this module has, and it is deliberately
    distinct from ``NEVER``: the caller that *reads* a file falls back to
    :data:`DEFAULT`, and the caller that writes one refuses.  Reading rubbish as ``0``
    would be the worst of the two -- it would turn a typo into a phone that never
    darkens.
    """
    if isinstance(value, bool):
        # `True` is an `int` in Python, and JSON's `true` is not a timeout.
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def setting_path() -> Path:
    """Where the setting lives: ``~/.config/dosh/screen.json``."""
    return paths.config_dir() / SETTING_FILE


def read(path: Optional[os.PathLike] = None) -> int:
    """The timeout in force, in seconds.  Never raises, and never returns rubbish.

    A missing file, an unreadable one, a JSON syntax error, a document that is not an
    object, a value that is not a number of seconds -- every one of those answers
    :data:`DEFAULT`, because the daemon this file is for has a default of its own and
    the panel has to show the same number the daemon would use.  "I do not know" is not
    something this caller can act on; the file is either usable or it is not there.
    """
    target = Path(path) if path is not None else setting_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return DEFAULT
    try:
        document = json.loads(raw)
    except ValueError:
        return DEFAULT
    if not isinstance(document, dict):
        return DEFAULT
    value = normalise(document.get("timeout", DEFAULT))
    return DEFAULT if value is None else value


def write(seconds, path: Optional[os.PathLike] = None) -> Result:
    """Save the timeout.  Returns what happened rather than raising.

    Atomic, and it has to be: the daemon polls this file's mtime and reads it whenever
    it moves, so a write that truncated in place would let it read an empty file -- and
    an empty file is a syntax error, which means "no opinion", which means the daemon
    carries on with its old number while the panel shows the new one.  Temp file,
    ``fsync``, ``rename``.
    """
    value = normalise(seconds)
    if value is None:
        return Result(False, "not a number of seconds: {0!r}".format(seconds))
    target = Path(path) if path is not None else setting_path()
    payload = json.dumps({"version": SCHEMA_VERSION, "timeout": value}, indent=1) + "\n"
    tmp_path = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except OSError as error:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        return Result(False, "could not write {0}: {1}".format(target, error))
    return Result(True, "")

"""How the shell looks, in one small file: the colour scheme, and motion.

dosh's palette is a Python table -- the only place a colour may live -- and a surface
reads it when it *builds its stylesheet*, so "which scheme" has to be stored somewhere
the next surface can read.  That somewhere is a file, for exactly the reason
:mod:`dosh.screen` is a file: the settings panel writes it, other processes read it, and
a preference that only took effect after restarting the whole session is one the owner
cannot change from the phone in their hand.

Two settings, and only two:

* **scheme** -- ``dark`` (the shipped Ubuntu-aubergine look) or ``light``.  A surface
  picks it up when it opens: the stylesheet is *built* from the palette at load time, so
  there is nothing to re-render and nothing to keep in step.  (Switching it while a
  surface is already on screen is the one thing this cannot do -- see the note in
  ``docs/ARCHITECTURE.md``.)
* **reduce motion** -- the accessibility switch, under its honest name.  With it on,
  :func:`dosh.tokens.duration` returns zero, so every :mod:`dosh.anim` tween lands on
  its first frame, and dosh also turns GTK's own animations off.

The contract is ``screen.json``'s: one JSON object, written atomically, and a missing or
unreadable file means "the defaults" rather than an error.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dosh import paths

#: Bumped when the on-disk shape changes incompatibly.
SCHEMA_VERSION = 1

#: The file, under :func:`dosh.paths.config_dir`.
SETTING_FILE = "appearance.json"

#: The two schemes, and which one a phone gets until told otherwise.  Dark is the
#: shipped look: aubergine is a dark colour and a phone at night is where a shell is
#: read most.
DARK = "dark"
LIGHT = "light"
SCHEMES = (DARK, LIGHT)
DEFAULT_SCHEME = DARK


@dataclass(frozen=True)
class Settings:
    """What the file says, with the defaults filled in."""

    scheme: str = DEFAULT_SCHEME
    reduce_motion: bool = False

    def as_dict(self) -> dict:
        return {"scheme": self.scheme, "reduce_motion": self.reduce_motion}


@dataclass(frozen=True)
class Result:
    """What writing did.  The same shape ``dosh.screen`` and ``dosh.device`` use."""

    ok: bool
    detail: str = ""


def setting_path() -> Path:
    """Where the setting lives: ``~/.config/dosh/appearance.json``."""
    return paths.config_dir() / SETTING_FILE


def normalise_scheme(value: object) -> Optional[str]:
    """A scheme name dosh knows, or ``None`` when the value is not one."""
    text = str(value or "").strip().lower()
    return text if text in SCHEMES else None


def read(path: Optional[os.PathLike] = None) -> Settings:
    """The settings in force.  Never raises: rubbish reads as the defaults."""
    target = Path(path) if path is not None else setting_path()
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return Settings()
    if not isinstance(document, dict):
        return Settings()
    scheme = normalise_scheme(document.get("scheme")) or DEFAULT_SCHEME
    return Settings(scheme=scheme, reduce_motion=bool(document.get("reduce_motion", False)))


def scheme(path: Optional[os.PathLike] = None) -> str:
    """The scheme in force: ``"dark"`` or ``"light"``."""
    return read(path).scheme


def reduce_motion(path: Optional[os.PathLike] = None) -> bool:
    """Whether the owner has asked for as little motion as possible."""
    return read(path).reduce_motion


def write(
    *,
    scheme: Optional[str] = None,
    reduce_motion: Optional[bool] = None,
    path: Optional[os.PathLike] = None,
) -> Result:
    """Save the settings, changing only the ones given.  Atomic, for ``screen.json``'s reason.

    One field at a time on purpose: the panel has two controls, and a tap on one must
    not silently reset the other to whatever the caller happened to believe.
    """
    target = Path(path) if path is not None else setting_path()
    current = read(target)
    wanted_scheme = current.scheme if scheme is None else normalise_scheme(scheme)
    if wanted_scheme is None:
        return Result(False, "not a scheme dosh knows: {0!r}".format(scheme))
    document = {
        "version": SCHEMA_VERSION,
        "scheme": wanted_scheme,
        "reduce_motion": current.reduce_motion if reduce_motion is None else bool(reduce_motion),
    }
    payload = json.dumps(document, indent=1) + "\n"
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

"""The two things nothing on this phone could change: its volume, and its screen.

dosh's settings panel could join a Wi-Fi network and pair headphones and then stopped,
because those were the problems in front of it.  But this phone has had a volume rocker
wired to `wpctl` since the first Hyprland session and *no* way at all to change its
brightness: there is no `brightnessctl` in the image, no key bound to one, and no
slider anywhere.  So "what can we control so far" is honestly: the radios, the sound,
and now the backlight.

They share a module because they are the same shape of problem (read a number, write a
number) and share the one trap that matters: neither call always succeeds.  `wpctl`
needs a running PipeWire, and the backlight is a root-owned sysfs file that a session
user can only write when the image grants it -- so both return :class:`Result` rather
than raising, and the panel says what went wrong instead of going quiet.

Every command carries a timeout: this runs on a GTK worker thread, and a `wpctl`
waiting on a dead daemon must not become a panel that never redraws.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dosh import util

#: Where the panel backlight lives.  Overridable so tests use a scratch tree.
DEFAULT_BACKLIGHT_ROOT = "/sys/class/backlight"


@dataclass(frozen=True)
class Result:
    """What a control did.  The same shape ``dosh.network`` and ``dosh.bluetooth`` use."""

    ok: bool
    detail: str = ""


def _backlight_root(root: Optional[str] = None) -> Path:
    override = root or os.environ.get("DOSH_BACKLIGHT_DIR", "").strip()
    return Path(override) if override else Path(DEFAULT_BACKLIGHT_ROOT)


def backlight_dir(root: Optional[str] = None) -> Optional[Path]:
    """The first backlight device, by sorted name.

    Sorted rather than "the only one": a phone that grows a second panel should not
    make this function's answer depend on directory order in sysfs.
    """
    base = _backlight_root(root)
    try:
        candidates = sorted(entry for entry in base.iterdir() if entry.is_dir())
    except OSError:
        return None
    return candidates[0] if candidates else None


def _read_int(path: Path) -> Optional[int]:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _wpctl(*arguments: str, run=None):
    """Run one wpctl command with a timeout, returning its CompletedProcess."""
    runner = run or util.run
    return runner(["wpctl", *arguments], timeout=5)


def _volume_of(text: str) -> Optional[int]:
    """Pull the percentage out of ``wpctl get-volume``'s line.

    It prints ``Volume: 0.42`` or ``Volume: 0.42 [MUTED]``, so the bracket is stripped
    before the number is read -- and 0.42 is a *fraction*, which is the part that is
    easy to get wrong in the other direction (a 0..100 value multiplied by 100 again is
    a volume of 4200% and a slider pinned at one end).
    """
    for token in text.replace("[", " ").replace("]", " ").split():
        try:
            return max(0, min(100, round(float(token) * 100)))
        except ValueError:
            continue
    return None


def muted(*, run=None) -> Optional[bool]:
    """Whether the default sink is muted, or ``None`` when it cannot be read."""
    result = _wpctl("get-volume", "@DEFAULT_AUDIO_SINK@", run=run)
    if result.returncode != 0:
        return None
    return "[MUTED]" in (result.stdout or "")


def volume(*, run=None) -> Optional[int]:
    """The default sink's volume as 0..100, or ``None``."""
    result = _wpctl("get-volume", "@DEFAULT_AUDIO_SINK@", run=run)
    if result.returncode != 0:
        return None
    return _volume_of(result.stdout or "")


def set_volume(percent: int, *, run=None) -> Result:
    """Set the default sink's volume.  Clamped: a slider cannot ask for 130%."""
    value = max(0, min(100, int(percent)))
    result = _wpctl("set-volume", "@DEFAULT_AUDIO_SINK@", "{0}%".format(value), run=run)
    if result.returncode != 0:
        return Result(False, (result.stderr or "").strip() or "wpctl refused the volume")
    return Result(True)


def set_muted(want_muted: bool, *, run=None) -> Result:
    result = _wpctl("set-mute", "@DEFAULT_AUDIO_SINK@", "1" if want_muted else "0", run=run)
    if result.returncode != 0:
        return Result(False, (result.stderr or "").strip() or "wpctl refused the mute")
    return Result(True)


def brightness(root: Optional[str] = None) -> Optional[int]:
    """The panel's brightness as 0..100, or ``None`` when it cannot be read."""
    directory = backlight_dir(root)
    if directory is None:
        return None
    maximum = _read_int(directory / "max_brightness")
    current = _read_int(directory / "brightness")
    if not maximum or current is None:
        return None
    return max(0, min(100, round(current * 100 / maximum)))


def set_brightness(percent: int, root: Optional[str] = None) -> Result:
    """Set the panel's brightness, as a percentage of ``max_brightness``.

    A failure here is the *usual* case on an image that does not grant the session user
    write access to sysfs, so it is reported rather than raised -- the panel shows the
    reason instead of offering a slider that silently springs back to where it was.
    """
    directory = backlight_dir(root)
    if directory is None:
        return Result(False, "no backlight device found")
    maximum = _read_int(directory / "max_brightness")
    if not maximum:
        return Result(False, "the backlight has no max_brightness")
    value = max(0, min(100, int(percent)))
    # Never 0: sysfs treats 0 as "off", and a phone whose screen is off has no slider
    # left to turn it back on.
    raw = max(1, round(value * maximum / 100))
    try:
        (directory / "brightness").write_text(str(raw))
    except PermissionError:
        return Result(False, "this image does not let your user change the backlight")
    except OSError as error:
        return Result(False, str(error))
    return Result(True)


def about(*, device_root: Optional[str] = None) -> list:
    """Ordered ``(label, value)`` facts about the phone, for an About section.

    Read-only and best-effort: any file that is missing or unreadable contributes
    nothing rather than an exception, because an About section that can crash a panel
    is worse than one that says less.
    """
    from dosh import __version__

    facts = []

    def add(label: str, value: str) -> None:
        if value:
            facts.append((label, value))

    model = ""
    for candidate in (
        Path(device_root or "/sys/firmware/devicetree/base") / "model",
        Path("/etc/hostname"),
    ):
        try:
            model = candidate.read_text().strip("\x00 \n")
        except OSError:
            continue
        if model:
            break
    add("Device", model.replace("\x00", ""))

    pretty = ""
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                pretty = line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    add("System", pretty)

    uname = os.uname()
    add("Kernel", uname.release)
    add("Architecture", uname.machine)
    add("dosh", "v{0}".format(__version__))
    return facts


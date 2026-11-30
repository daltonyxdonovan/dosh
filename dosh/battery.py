"""The battery, drawn by dosh so it can *animate*.

waybar ships a battery module and dosh used it -- until the owner asked for the one
thing that module cannot do.  Its ``rotate`` option turns the *text* in 90-degree
steps; it has no way to cycle an icon, so a charging phone cannot look like it is
charging, and a nearly-empty one cannot blink.  This is that missing half: dosh
reads ``/sys/class/power_supply``, decides what the battery is doing, and streams a
waybar custom module -- exactly as :func:`dosh.bar.watch` streams the pill -- whose
text fills while the cable is in and whose colour blinks when the battery is nearly
gone.  A tap opens Settings, which is where the screen timeout and the rest live.

The readout is font-safe on purpose.  This phone has no Nerd Font -- the bar runs
``DOSH_BAR_ASCII=1`` for exactly that reason -- so nothing here is a glyph only a
patched font has: the bar is five block elements, and ASCII mode swaps them for
``#``/``-``.  That is the difference between an animation and a row of tofu.

The polish is in the *transitions*, because that is what the owner asked for:

* **charging** -- the bar fills and empties on a loop (``CHARGE_FRAMES``), orange;
* **plugging / unplugging** -- detected by comparing the status between ticks; the
  tick it changes adds a ``plug``/``unplug`` class for one frame, and the colour
  class changes at once;
* **almost dead** -- at or below ``CRITICAL_AT`` the whole module blinks between two
  colours (two ``blink`` classes), and stays bold;
* **low** -- at or below ``WARNING_AT`` it turns the soft orange, quietly;
* **full** -- a full bar in Ubuntu orange, still (the charge is done);
* **plugged but not charging** -- a full-ish bar in the quiet secondary colour.

Nothing here imports gi, so the reading and the rendering are exercised with no
display, no bus and no battery -- a scratch directory stands in for
``/sys/class/power_supply`` (``DOSH_POWER_SUPPLY_DIR``).
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from dosh import util

#: Where the kernel exports every power supply.  Overridable so tests (and a phone
#: that names it otherwise) can point elsewhere: ``DOSH_POWER_SUPPLY_DIR``.
DEFAULT_SUPPLY_DIR = "/sys/class/power_supply"
SUPPLY_ENV = "DOSH_POWER_SUPPLY_DIR"

#: The bar is five cells wide, and only ever those: the module shares a bar with the
#: pill, and a readout that changes width every tick would shove everything left of it.
CELLS = 5
FULL_CELL = "\u2588"  # █  full block -- a plain Unicode block, not a Nerd Font glyph
EMPTY_CELL = "\u2591"  # ░  light shade
ASCII_FULL = "#"
ASCII_EMPTY = "-"

#: What the battery is doing.  The first four are what ``state_of`` returns for a
#: battery that is present; ``UNKNOWN`` is the one answer for "there is no battery".
CHARGING = "charging"
DISCHARGING = "discharging"
FULL = "full"
PLUGGED = "plugged"
UNKNOWN = "unknown"

#: The one-frame classes that mark a cable going in or coming out.
FLASH_PLUG = "plug"
FLASH_UNPLUG = "unplug"

#: The states that mean "a cable is in".  Used only to decide *when* the plug/unplug
#: flash fires: a change between any two of these (charging -> full) is not an event
#: the user performed, so it must not flash.
PLUGGED_STATES = frozenset({CHARGING, FULL, PLUGGED})

#: Low and almost dead, per cent.  Only consulted while discharging: a phone on a
#: cable at 4% is charging, not dying, and should say so.
WARNING_AT = 20
CRITICAL_AT = 10

#: The animation tick, in milliseconds.  Half a second: the charging loop is eight
#: frames (below), so it turns over every four seconds -- alive, not a strobe.
TICK_MS = 500

#: The charging bar, cell by cell: it fills and empties.  Eight frames, and it starts
#: and ends empty on purpose, so the loop has no seam.
CHARGE_FRAMES = (1, 2, 3, 4, 5, 4, 3, 2)

#: How many colours the critical blink alternates between (`.blink0`, `.blink1`).
BLINK_FRAMES = 2

#: How often (in ticks) an unchanged line is re-sent anyway, so a dead waybar is
#: noticed: the write fails, the pipe is broken, and the loop stops rather than
#: outliving the bar that drew it.  ~10 s at the tick above.
HEARTBEAT_TICKS = 20

#: ``type`` values that mean "this is the wall adapter, not the battery".
ADAPTER_TYPES = frozenset({"mains", "usb", "usb_c", "usb-c", "usb_type_c"})


@dataclass(frozen=True)
class Reading:
    """One look at the battery: what it holds, and what it is doing."""

    present: bool = False
    capacity: Optional[int] = None  # 0..100, or None when the kernel will not say
    status: str = ""  # the sysfs ``status``, lowercased ("charging", "discharging", ...)
    on_ac: bool = False  # an adapter is online

    def as_dict(self) -> Dict[str, Any]:
        return {
            "present": self.present,
            "capacity": self.capacity,
            "status": self.status,
            "on_ac": self.on_ac,
        }


# ---------------------------------------------------------------------------
# Reading the kernel
# ---------------------------------------------------------------------------


def _supply_dir(root: Optional[str] = None) -> Path:
    """Where to look: the argument, then ``$DOSH_POWER_SUPPLY_DIR``, then sysfs."""
    if root:
        return Path(root)
    override = os.environ.get(SUPPLY_ENV, "").strip()
    if override:
        return Path(override)
    return Path(DEFAULT_SUPPLY_DIR)


def _read_text(path: Path) -> str:
    """One small sysfs file, stripped, or ``""`` when it cannot be read."""
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def _read_int(path: Path) -> Optional[int]:
    try:
        return int(_read_text(path))
    except (TypeError, ValueError):
        return None


def _type_of(entry: Path) -> str:
    """The lowercased ``type`` of one power supply directory."""
    return _read_text(entry / "type").strip().lower()


def _entries(root: Path) -> List[Path]:
    """Every power supply directory, sorted so the choice never depends on readdir."""
    try:
        return sorted(entry for entry in root.iterdir() if entry.is_dir())
    except OSError:
        # No sysfs tree at all -- a container, a desktop, a kernel without it.  There
        # is nothing to report and an exception here would be a crash on a timer.
        return []


def _find_battery(root: Path) -> Optional[Path]:
    """The first directory whose ``type`` is ``battery``, or ``None``."""
    for entry in _entries(root):
        if _type_of(entry) == "battery":
            return entry
    return None


def _adapter_online(root: Path) -> bool:
    """Whether any wall/USB adapter is online."""
    for entry in _entries(root):
        if _type_of(entry) in ADAPTER_TYPES and _read_int(entry / "online") == 1:
            return True
    return False


def read(root: Optional[str] = None) -> Reading:
    """Look at the battery once.  Never raises; a missing kernel just reads absent."""
    base = _supply_dir(root)
    battery = _find_battery(base)
    if battery is None:
        return Reading(present=False, on_ac=_adapter_online(base))
    capacity = _read_int(battery / "capacity")
    if capacity is not None:
        capacity = max(0, min(100, capacity))
    return Reading(
        present=True,
        capacity=capacity,
        status=_read_text(battery / "status").strip().lower(),
        on_ac=_adapter_online(base),
    )


def state_of(reading: Reading) -> str:
    """What the battery is doing, in the module's own five words.

    The sysfs ``status`` is authoritative where it is specific ("Charging",
    "Discharging", "Full").  "Not charging" is the interesting one -- a plugged-in
    battery that is deliberately holding (a charge cap, a hot cell) -- and it becomes
    ``PLUGGED`` when a cable is in and ``DISCHARGING`` when none is, which is the only
    reading that matches what a person sees.  An unknown or empty status falls back to
    the adapter, because a cable is the loudest fact available.
    """
    if not reading.present:
        return UNKNOWN
    status = reading.status
    if status == "charging":
        return CHARGING
    if status == "full":
        return FULL
    if status == "discharging":
        return DISCHARGING
    if status == "not charging":
        return PLUGGED if reading.on_ac else DISCHARGING
    return CHARGING if reading.on_ac else DISCHARGING


def ascii_mode() -> bool:
    """Whether to draw with ``#``/``-`` instead of block elements.

    The same ``DOSH_BAR_ASCII`` the pill and the bar honour.  Spelled here rather than
    imported from :mod:`dosh.bar`, which imports gi: this module has to stay usable
    (and testable) on a machine with no GTK at all.
    """
    return util.parse_bool(os.environ.get("DOSH_BAR_ASCII")) is True


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


def _cells(filled: int, *, cells: int = CELLS, ascii_only: bool = False) -> str:
    """A bar of ``cells`` cells with ``filled`` of them full, in brackets."""
    full = ASCII_FULL if ascii_only else FULL_CELL
    empty = ASCII_EMPTY if ascii_only else EMPTY_CELL
    count = max(0, min(cells, int(filled)))
    return "[{0}{1}]".format(full * count, empty * (cells - count))


def _filled(reading: Reading, *, frame: int, cells: int = CELLS) -> int:
    """How many cells to fill right now.

    While charging the number comes from the animation, not from capacity: the whole
    point of a charging animation is that it moves, and the capacity is right there
    beside it as digits.  Everything else is the honest fraction of the bar.
    """
    if state_of(reading) == CHARGING:
        return CHARGE_FRAMES[frame % len(CHARGE_FRAMES)]
    if reading.capacity is None or reading.capacity <= 0 or cells <= 0:
        return 0
    # At least one cell whenever there is any charge: a 6% battery that draws an
    # empty bar reads as dead, and a dead battery has no bar to draw.
    return max(1, round(reading.capacity / 100.0 * cells))


def text(
    reading: Reading,
    *,
    frame: int = 0,
    cells: int = CELLS,
    ascii_only: Optional[bool] = None,
) -> str:
    """The module's text: ``[████░] 76%``, or ``""`` when there is no battery.

    Bytes and digits only, so it is legible in any font -- see the module docstring.
    """
    if not reading.present:
        return ""
    plain = ascii_mode() if ascii_only is None else ascii_only
    bar = _cells(_filled(reading, frame=frame, cells=cells), cells=cells, ascii_only=plain)
    if reading.capacity is None:
        return bar
    return "{0} {1}%".format(bar, reading.capacity)


def classes(
    reading: Reading,
    *,
    frame: int = 0,
    flash: str = "",
) -> List[str]:
    """The CSS classes for this frame: the state, any warning, and the blink phase.

    ``warning`` and ``critical`` are only ever added while *discharging*: a phone on a
    cable at 4% is being charged, and painting it orange-and-blinked would be crying
    wolf at the one moment the user already fixed.  ``blink0``/``blink1`` alternate so
    ``style.css`` can give the two halves of the blink two colours.
    """
    state = state_of(reading)
    found = [state]
    if state == DISCHARGING and reading.capacity is not None:
        if reading.capacity <= CRITICAL_AT:
            found += ["critical", "blink{0}".format(frame % BLINK_FRAMES)]
        elif reading.capacity <= WARNING_AT:
            found.append("warning")
    if flash:
        found.append(flash)
    return found


def tooltip(reading: Reading) -> str:
    """The hover text: the percentage and the word for what it is doing."""
    if not reading.present:
        return "No battery"
    capacity = "?" if reading.capacity is None else "{0}%".format(reading.capacity)
    return "{0}  {1}".format(capacity, state_of(reading))


def payload(
    reading: Reading,
    *,
    frame: int = 0,
    ascii_only: Optional[bool] = None,
    flash: str = "",
) -> Dict[str, Any]:
    """The dict waybar's ``return-type: json`` module expects."""
    capacity = reading.capacity if reading.capacity is not None else 0
    return {
        "text": text(reading, frame=frame, ascii_only=ascii_only),
        "class": classes(reading, frame=frame, flash=flash),
        "tooltip": tooltip(reading),
        "percentage": max(0, min(100, int(capacity))),
    }


def render(
    reading: Reading,
    *,
    frame: int = 0,
    ascii_only: Optional[bool] = None,
    flash: str = "",
) -> str:
    """One JSON line for the module."""
    return json.dumps(
        payload(reading, frame=frame, ascii_only=ascii_only, flash=flash),
        ensure_ascii=False,
    )


def summary(reading: Reading) -> str:
    """One human line, for ``dosh battery`` from a terminal."""
    if not reading.present:
        return "no battery"
    capacity = "?" if reading.capacity is None else "{0}%".format(reading.capacity)
    return "{0}  {1}".format(capacity, state_of(reading))



# ---------------------------------------------------------------------------
# The animation, and the stream waybar reads
# ---------------------------------------------------------------------------


class Animator:
    """Turns a series of readings into the lines to send, and only the ones worth it.

    Kept separate from the loop so the behaviour that matters -- the frame advancing
    only while something is animating, the plug/unplug flash lasting exactly one
    frame, and a line being re-sent only when it changed (or on a slow heartbeat, so
    a dead waybar is noticed) -- is testable without a clock or a bar.
    """

    def __init__(
        self,
        *,
        ascii_only: Optional[bool] = None,
        poll_ticks: int = HEARTBEAT_TICKS,
    ) -> None:
        self.ascii_only = ascii_only
        self.poll_ticks = max(1, int(poll_ticks))
        self._frame = 0
        self._plugged: Optional[bool] = None
        self._last: Optional[str] = None
        self._since = 0

    def _animating(self, state: str, reading: Reading) -> bool:
        if state == CHARGING:
            return True
        return state == DISCHARGING and (reading.capacity or 0) <= CRITICAL_AT

    def _flash(self, state: str) -> str:
        """``plug``/``unplug`` for the tick a cable went in or came out, else ``""``.

        Keyed on *plugged-ness*, not on the state: charging -> full is a change of
        state but not an event, and flashing for it would be a lie about what the
        owner did.
        """
        plugged = state in PLUGGED_STATES
        flash = ""
        if self._plugged is not None and plugged != self._plugged:
            flash = FLASH_PLUG if plugged else FLASH_UNPLUG
        self._plugged = plugged
        return flash

    def step(self, reading: Reading) -> Optional[str]:
        """One tick: ``None`` to send nothing, else the JSON line to print."""
        state = state_of(reading)
        flash = self._flash(state)
        if self._animating(state, reading):
            self._frame += 1
        else:
            self._frame = 0

        line = render(reading, frame=self._frame, ascii_only=self.ascii_only, flash=flash)
        changed = line != self._last
        self._since = 0 if changed else self._since + 1
        if changed or self._since >= self.poll_ticks:
            self._last = line
            self._since = 0
            return line
        return None


def _silence_stdout() -> None:
    """Point stdout at ``/dev/null`` after a broken pipe.

    Without this, CPython's exit-time flush of the broken pipe fails and the process
    exits 120 -- so a waybar restart would look like a crash to whatever supervises
    dosh.  (The pill, in :mod:`dosh.bar`, has the same guard for the same reason.)
    """
    try:
        descriptor = os.open(os.devnull, os.O_WRONLY)
        os.dup2(descriptor, sys.stdout.fileno())
        os.close(descriptor)
    except OSError:  # pragma: no cover - nothing sensible left to do here
        pass


def watch(
    *,
    root: Optional[str] = None,
    poll_ms: int = TICK_MS,
    ascii_only: Optional[bool] = None,
    stream: Any = None,
) -> int:
    """Stream module updates until waybar (or the user) goes away.

    A plain ``sleep`` loop rather than a ``GLib`` one, and that is deliberate: it keeps
    this module free of gi, so the whole of it stays testable on a machine with no GTK
    (the store-backed pill, in comparison, needs a bus and a file monitor, and pays for
    it).  The pipe is the only thing that can end the loop early, and writing is the
    only way to find out -- hence the heartbeat tick in :class:`Animator`.
    """
    out = stream if stream is not None else sys.stdout

    def stop(_number: int, _frame: Any) -> None:
        raise SystemExit(0)

    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, stop)
    except ValueError:  # not the main thread; nothing to install, nothing to fail
        pass

    animator = Animator(ascii_only=ascii_only)
    try:
        while True:
            line = animator.step(read(root))
            if line is not None:
                try:
                    out.write(line + "\n")
                    out.flush()
                except (BrokenPipeError, OSError):
                    # waybar is gone: nothing left to update, nobody to update.
                    _silence_stdout()
                    return 0
            time.sleep(max(0.05, poll_ms / 1000.0))
    except KeyboardInterrupt:  # pragma: no cover - a thumb, not a test
        return 0

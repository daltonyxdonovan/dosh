"""The battery, drawn by dosh so it can *animate*.

waybar ships a battery module and dosh used it -- until the owner asked for the one
thing that module cannot do.  Its ``rotate`` option turns the *text* in 90-degree
steps; it has no way to cycle an icon, so a charging phone cannot look like it is
charging, and a nearly-empty one cannot blink.  This is that missing half: dosh
reads ``/sys/class/power_supply``, decides what the battery is doing, and streams a
waybar custom module -- exactly as :func:`dosh.bar.watch` streams the pill -- whose
text fills while the cable is in and whose colour blinks when the battery is nearly
gone.  A tap opens Settings, which is where the screen timeout and the rest live.

The glyphs are *probed*, not assumed.  This phone has no Nerd Font -- the bar runs
``DOSH_BAR_ASCII=1`` for exactly that reason -- but that is a reason to avoid *patched*
glyphs, not a reason to print a debug string.  A missing glyph is a tofu box and must never
be shown, so :mod:`dosh.fonts` is asked what this machine can really draw and the battery
uses the best of four tiers it can render: a Nerd Font icon ladder, solid-and-outlined cells
(``▮▮▮▯▯``), block elements, or ASCII.  And the colour is *markup*, not CSS, because a gauge
has two halves -- filled and empty -- and a stylesheet can only colour a module as a whole,
which is exactly what made this read as a string instead of an instrument.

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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from dosh import appearance, fonts, palette, stream, util

#: Where the kernel exports every power supply.  Overridable so tests (and a phone
#: that names it otherwise) can point elsewhere: ``DOSH_POWER_SUPPLY_DIR``.
DEFAULT_SUPPLY_DIR = "/sys/class/power_supply"
SUPPLY_ENV = "DOSH_POWER_SUPPLY_DIR"

#: ``DOSH_BAR_PLAIN=1`` demands the ASCII floor outright -- bracket bar, whatever the fonts
#: are.  It is a second variable because it is a different ask from ``DOSH_BAR_ASCII``; see
#: :func:`plain_mode`.
PLAIN_ENV = "DOSH_BAR_PLAIN"

#: The gauge is five cells wide, and only ever those: the module shares a bar with the
#: pill, and a readout that changes width every tick would shove everything left of it.
CELLS = 5


@dataclass(frozen=True)
class Tier:
    """One way of drawing a battery, and what it takes to be able to draw it that way.

    A missing glyph is a tofu box -- the one thing a shell must never show -- so the tiers
    are *probed* (:func:`probe_tier`) rather than assumed, and the next-best is used when
    the best cannot be drawn.  There are two shapes here because the best one really is a
    different shape: an icon ladder, where one glyph carries the whole charge, versus cells,
    where the picture is built out of a full glyph repeated.
    """

    name: str
    filled: str = ""
    empty: str = ""
    #: A glyph that means "charging" on its own, for tiers whose family has one.
    bolt: str = ""
    #: The rungs of an icon ladder, empty first, when the tier is an icon and not a bar.
    ladder: Tuple[str, ...] = ()
    #: The codepoint to ask fontconfig about, or ``None`` for the always-drawable floor.
    probe: Optional[int] = None
    #: Whether the tier needs a *patched* font, which is a family-name question and not a
    #: codepoint one.
    patched: bool = False
    #: Brackets, kept only for the ASCII tier -- where cells cannot say "battery" on their
    #: own and the outline does it.
    wrap: Tuple[str, str] = ("", "")


#: The tiers, best first.  The Nerd Font ladder is Font Awesome's battery family (the icons
#: dosh's bar config carried before the battery became dosh's own, so they are known to be
#: in the patched fonts people actually install); the cells are U+25AE/U+25AF, which most
#: phone fonts have and which look like a gauge because the empty ones are *outlined*; the
#: blocks are the widest-supported drawn glyphs there are; and the floor is ASCII.
TIERS: Tuple[Tier, ...] = (
    Tier(
        "nerd",
        ladder=("\uf244", "\uf243", "\uf242", "\uf241", "\uf240"),
        bolt="\uf0e7",
        patched=True,
    ),
    Tier("cells", filled="\u25ae", empty="\u25af", probe=0x25AE),
    Tier("blocks", filled="\u2588", empty="\u2591", probe=0x2588),
    Tier("ascii", filled="#", empty="-", wrap=("[", "]")),
)

#: The tiers by name, for callers (and tests) that want one in particular.
BY_NAME = {tier.name: tier for tier in TIERS}

#: The always-drawable floor.
ASCII_TIER = TIERS[-1]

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

#: How often (in seconds) an unchanged line is re-sent anyway, so a dead waybar is
#: noticed: the write fails, the pipe is broken, and the loop stops rather than
#: outliving the bar that drew it.
HEARTBEAT_SECONDS = 10.0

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
    """Whether to avoid *Nerd Font* glyphs.

    The same ``DOSH_BAR_ASCII`` the pill and the bar honour.  Spelled here rather than
    imported from :mod:`dosh.bar`, which imports gi: this module has to stay usable
    (and testable) on a machine with no GTK at all.

    What it means *here* is "no patched glyphs" rather than "no glyphs": see
    :func:`font_tier`.
    """
    return util.parse_bool(os.environ.get("DOSH_BAR_ASCII")) is True


def plain_mode() -> bool:
    """Whether the owner demanded the ASCII floor outright.

    ``DOSH_BAR_ASCII=1`` is the common, weaker request -- this phone's fonts have no Nerd
    Font glyphs -- and dosh answers it by dropping the icon ladder and using whatever drawn
    glyphs the fonts *do* have.  This is the flag for someone who wants the bracket bar
    whatever the fonts are, and it is a separate variable because the two are genuinely
    different asks.
    """
    return util.parse_bool(os.environ.get(PLAIN_ENV)) is True


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


def probe_tier(*, run: Any = None, patched: bool = True) -> Tier:
    """Ask fontconfig which tier this machine can actually draw.

    ``patched=False`` skips the Nerd Font ladder -- see :func:`font_tier` for why that is not
    the same as demanding ASCII -- and everything else here is a codepoint question: the two
    kinds of question :mod:`dosh.fonts` exists to answer.  The ASCII floor is always
    drawable, so there is always an answer.
    """
    if patched and fonts.has_nerd_font(run=run):
        return TIERS[0]
    for tier in TIERS[1:-1]:
        if tier.probe is not None and fonts.has_glyph(tier.probe, run=run):
            return tier
    return ASCII_TIER


#: The probed tiers, remembered by whether patched glyphs were allowed: probing shells out to
#: fontconfig, and the font set does not change under a running session.
_TIERS: Dict[bool, Tier] = {}


def font_tier(
    *,
    ascii_only: Optional[bool] = None,
    run: Any = None,
    refresh: bool = False,
) -> Tier:
    """The tier in force, probed once and remembered.

    ``ascii_only`` -- which is ``DOSH_BAR_ASCII=1`` -- drops the **patched** tier and nothing
    else.  That is a deliberate reading of the flag rather than a literal one: the flag exists
    because this phone's fonts have no Nerd Font glyphs, and the cells (``▮▯``) and the block
    elements are not Nerd Font glyphs.  Honouring the *reason* means the battery stops being
    punished for a font problem it does not have, while the config's own Nerd Font glyphs
    (the bell, the home button) still become words.  :data:`PLAIN_ENV` is how to demand ASCII
    outright.

    Passing ``run`` goes straight to the probe without caching, which is how tests reach it.
    """
    if plain_mode():
        return ASCII_TIER
    no_patched = ascii_mode() if ascii_only is None else ascii_only
    if run is None and not refresh and no_patched in _TIERS:
        return _TIERS[no_patched]
    chosen = probe_tier(run=run, patched=not no_patched)
    if run is None:
        _TIERS[no_patched] = chosen
    return chosen


def _filled(reading: Reading, *, frame: int, cells: int = CELLS) -> int:
    """How many cells to fill right now.

    While charging the number comes from the animation, not from capacity: the whole point
    of a charging animation is that it moves, and the capacity is right there beside it as
    digits.  Everything else is the honest fraction of the gauge.
    """
    if state_of(reading) == CHARGING:
        return CHARGE_FRAMES[frame % len(CHARGE_FRAMES)]
    if reading.capacity is None or reading.capacity <= 0 or cells <= 0:
        return 0
    # At least one cell whenever there is any charge: a 6% battery that draws an empty
    # gauge reads as dead, and a dead battery has no gauge to draw.
    return max(1, round(reading.capacity / 100.0 * cells))


def gauge(tier: Tier, *, filled: int, cells: int = CELLS) -> str:
    """The picture of the charge, in one tier's glyphs.

    Either a rung of an icon ladder -- five icons for five steps, which is how a phone draws
    a battery everywhere -- or ``cells`` cells with the filled ones repeated.
    """
    count = max(0, min(cells, int(filled)))
    if tier.ladder:
        if cells <= 1 or len(tier.ladder) == 1:
            return tier.ladder[-1] if count else tier.ladder[0]
        rung = int(round(count * (len(tier.ladder) - 1) / float(cells - 1)))
        return tier.ladder[max(0, min(len(tier.ladder) - 1, rung))]
    head, tail = tier.wrap
    return "{0}{1}{2}{3}".format(
        head, tier.filled * count, tier.empty * (cells - count), tail
    )


#: Which palette colour each state's gauge is drawn in -- by *name*, so the palette stays the
#: only place a colour lives.  The stylesheet used to say this and can no longer: the filled
#: and the empty halves of one gauge are two different colours, so it has to be markup.
STATE_COLOURS = {
    CHARGING: "orange",
    FULL: "orange",
    PLUGGED: "fg_dim",
    DISCHARGING: "fg",
}


def fill_colour(reading: Reading, *, frame: int = 0) -> str:
    """The palette *name* for the filled part: the state's colour, blink and all.

    The blink is the same alternation the CSS classes carry (``blink0``/``blink1``), done
    here too because a two-colour gauge cannot be coloured by a stylesheet.
    """
    state = state_of(reading)
    if state == DISCHARGING and reading.capacity is not None:
        if reading.capacity <= CRITICAL_AT:
            return "orange" if frame % BLINK_FRAMES == 0 else "fg_faint"
        if reading.capacity <= WARNING_AT:
            return "orange_soft"
    return STATE_COLOURS.get(state, "fg")


def _number(reading: Reading) -> str:
    return "" if reading.capacity is None else "{0}%".format(reading.capacity)


def text(
    reading: Reading,
    *,
    frame: int = 0,
    cells: int = CELLS,
    ascii_only: Optional[bool] = None,
    tier: Optional[Tier] = None,
) -> str:
    """The module's text, plain: a gauge and the number, or ``""`` when there is no battery.

    The tier decides the glyphs, and a bolt -- where the tier's family has one -- says
    "charging" without the animation having to be watched for a whole cycle.
    """
    if not reading.present:
        return ""
    chosen = tier if tier is not None else font_tier(ascii_only=ascii_only)
    picture = gauge(chosen, filled=_filled(reading, frame=frame, cells=cells), cells=cells)
    if chosen.bolt and state_of(reading) == CHARGING:
        picture = chosen.bolt + picture
    number = _number(reading)
    return "{0} {1}".format(picture, number) if number else picture


def markup(
    reading: Reading,
    *,
    frame: int = 0,
    cells: int = CELLS,
    ascii_only: Optional[bool] = None,
    scheme: Optional[str] = None,
    tier: Optional[Tier] = None,
) -> str:
    """The module's text, coloured -- which is the whole reason it is markup and not CSS.

    A gauge has two colours in it: the filled part in the state's colour, and the empty part
    receding behind it.  A stylesheet can only colour the module as a whole, so a bar
    coloured by CSS is a bar of one colour -- which is exactly what made this read as a
    *string* instead of an instrument.  The number is a third colour, dimmer than both, so
    the gauge is the figure and the digits are the annotation.
    """
    if not reading.present:
        return ""
    chosen = tier if tier is not None else font_tier(ascii_only=ascii_only)
    count = max(0, min(cells, _filled(reading, frame=frame, cells=cells)))
    on = palette.color(fill_colour(reading, frame=frame), scheme=scheme)
    off = palette.color("fg_faint", scheme=scheme)
    dim = palette.color("fg_dim", scheme=scheme)

    if chosen.ladder:
        # One glyph carries the whole charge, so there is no empty half to colour.
        picture = "<span foreground='{0}'>{1}</span>".format(
            on, gauge(chosen, filled=count, cells=cells)
        )
    else:
        head, tail = chosen.wrap
        full = chosen.filled * count
        rest = chosen.empty * max(0, cells - count)
        picture = (
            "{0}<span foreground='{1}'>{2}</span>"
            "<span foreground='{3}'>{4}</span>{5}"
        ).format(head, on, full, off, rest, tail)

    if chosen.bolt and state_of(reading) == CHARGING:
        picture = "<span foreground='{0}'>{1}</span>{2}".format(on, chosen.bolt, picture)

    number = _number(reading)
    if not number:
        return picture
    return "{0} <span foreground='{1}'>{2}</span>".format(picture, dim, number)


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
    scheme: Optional[str] = None,
) -> Dict[str, Any]:
    """The dict waybar's ``return-type: json`` module expects.

    The text is *markup*: a gauge is two colours and a stylesheet can only ever give it one.
    """
    capacity = reading.capacity if reading.capacity is not None else 0
    return {
        "text": markup(reading, frame=frame, ascii_only=ascii_only, scheme=scheme),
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
    scheme: Optional[str] = None,
) -> str:
    """One JSON line for the module."""
    return json.dumps(
        payload(reading, frame=frame, ascii_only=ascii_only, flash=flash, scheme=scheme),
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
    """Works out what the module should *say*: the frame, and the transition flash.

    It stopped deciding *whether to say it* when :mod:`dosh.stream` arrived: that rule
    (send on change, re-send on a heartbeat, stop when the pipe is broken) is the same
    for every streaming module, and it lives there now.  What is left is the battery's
    own small state machine -- which frame the fill is on, and whether a cable just
    moved -- which is why this is worth a class rather than a function.

    Kept separate from the loop, too, so it can be stepped by hand in a test.
    """

    def __init__(
        self, *, ascii_only: Optional[bool] = None, scheme: Optional[str] = None
    ) -> None:
        self.ascii_only = ascii_only
        self.scheme = scheme
        self._frame = 0
        self._plugged: Optional[bool] = None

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

    def step(self, reading: Reading) -> str:
        """The line for this reading.  Whether to *send* it is :mod:`dosh.stream`'s job."""
        state = state_of(reading)
        flash = self._flash(state)
        if self._animating(state, reading):
            self._frame += 1
        else:
            self._frame = 0
        return render(
            reading,
            frame=self._frame,
            ascii_only=self.ascii_only,
            flash=flash,
            scheme=self.scheme,
        )


def watch(
    *,
    root: Optional[str] = None,
    poll_ms: int = TICK_MS,
    ascii_only: Optional[bool] = None,
    stdout: Any = None,
) -> int:
    """Stream module updates until waybar (or the user) goes away.

    A plain ``sleep`` loop rather than a ``GLib`` one, and that is deliberate: it keeps
    this module free of gi, so the whole of it stays testable on a machine with no GTK
    (the store-backed pill, in comparison, needs a bus and a file monitor, and pays for
    it).  The pipe is the only thing that can end the loop early, and writing is the
    only way to find out -- which is :class:`dosh.stream.Emitter`'s whole job now.
    """
    emitter = stream.Emitter(stream=stdout, heartbeat=HEARTBEAT_SECONDS)

    def stop(_number: int, _frame: Any) -> None:
        raise SystemExit(0)

    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, stop)
    except ValueError:  # not the main thread; nothing to install, nothing to fail
        pass

    animator = Animator(ascii_only=ascii_only, scheme=appearance.scheme())
    try:
        while True:
            if not emitter.send(animator.step(read(root))):
                return 0
            time.sleep(max(0.05, poll_ms / 1000.0))
    except KeyboardInterrupt:  # pragma: no cover - a thumb, not a test
        return 0

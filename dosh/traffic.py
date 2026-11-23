"""Live network traffic, read straight from sysfs.

The homescreen's Keyboard tile earned its way out: the power button already
raises the keyboard, and a tile whose whole life is "On" is not worth a thumb's
reach.  What a phone cannot otherwise show is how much is actually moving -- tx
and rx since boot -- and ``/sys/class/net`` already counts it.  This is the data
behind that tile: two integers per interface, no subprocess, no NetworkManager
call, no daemon.

Two traps are load-bearing, because the homescreen calls this every few seconds
from a GTK timeout:

* **An interface can vanish between listing it and reading it.**  Pull the USB
  cable and ``usb0`` is gone from the directory before its ``statistics/`` file
  is opened.  A missing or half-written file is skipped, not raised, so one
  unlucky refresh neither blanks the tile nor kills the timeout.
* **Counters are unsigned 64-bit and can be huge.**  They are kept as ``int``
  end to end and rendered with integer arithmetic; a ``float`` would quietly
  round a 64-bit counter to the nearest value it can hold.

Nothing here imports gi, so it is exercised with no session bus and no display,
exactly like :mod:`dosh.store`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

#: Where the kernel exports every interface and its counters.
DEFAULT_NET_DIR = "/sys/class/net"

#: Loopback is the phone talking to itself, so counting it would double every
#: localhost connection.  It is the one interface dosh ignores.
LOOPBACK = "lo"

#: The kernel writes one plain decimal (and a newline) to each of these.
RX_FILE = "statistics/rx_bytes"
TX_FILE = "statistics/tx_bytes"

#: 1000.0 or more in a unit is four integer digits and a point on a label that
#: has about 150 logical pixels: that is the moment to move up a unit.
_WIDE_TENTHS = 1000 * 10

#: Where :func:`human_compact` stops carrying a tenth: ten of a unit.  "12.4 KB"
#: is five columns and "108.7 MB" is eight, and eight is what pushed the traffic
#: line out of a half-width tile; at ten and above the integer part is already two
#: or three digits, so the tenth is the first thing to go.
_TENTHS_AT_TEN = 10 * 10

#: Binary steps (1024) carrying the words the owner asked for -- KB, MB, GB, not
#: KiB, MiB, GiB.  GB is the ceiling: a phone's since-boot counters do not reach
#: the next decade, so the label never outgrows the tile.
_UNITS = (("KB", 1024), ("MB", 1024 ** 2), ("GB", 1024 ** 3))

#: How many columns :func:`summary` may use.
#:
#: Measured on the phone: the readout renders at 12px, where the average glyph is
#: about 6.7 logical pixels ("TX 7.0 MB  RX 108.7 MB" came out 147px wide), and a
#: half-width tile on the 412dp design leaves about 103px for text after the icon
#: and the padding -- so roughly fifteen columns, and eighteen is the optimistic
#: end of that.  The old full-width spelling needed twenty-two and the line is
#: ellipsised if it is longer, which is the one thing a readout must not be.
LINE_COLUMNS = 18

#: What the tile says when there are counters to read but the read failed.  The
#: explanation (:func:`unavailable_reason`, which names DOSH_NET_DIR) goes to the
#: log: a half-width tile truncates a sentence, and half a sentence is worse than
#: two words.
NO_COUNTERS = "no counters"


@dataclass(frozen=True)
class Counters:
    """Traffic since boot, in bytes, added up over the live interfaces."""

    rx_bytes: int
    tx_bytes: int


def _net_dir(net_dir: Optional[str] = None) -> Path:
    """The sysfs net directory: the argument, then ``$DOSH_NET_DIR``, then sysfs.

    Resolved in one place so every entry point can be pointed at a fake tree --
    the tests do it with the keyword, an installed dosh with the environment
    variable.
    """
    if net_dir:
        return Path(net_dir)
    override = os.environ.get("DOSH_NET_DIR", "").strip()
    if override:
        return Path(override)
    return Path(DEFAULT_NET_DIR)


def interfaces(*, net_dir: Optional[str] = None) -> List[str]:
    """Every interface name under the net directory, loopback excluded.

    One ``listdir`` and no stat per entry: this runs on the homescreen's tick.
    """
    try:
        names = os.listdir(_net_dir(net_dir))
    except OSError:
        # No sysfs net tree at all -- a container, or a kernel without the net
        # class.  There is nothing to report, and an exception here would be a
        # crash on a timer.
        return []
    return sorted(name for name in names if name != LOOPBACK)


def _counter(path: Path) -> int:
    """One counter file, or 0 when it is missing or not a number.

    ``0`` is the honest answer for a file that could not be read: it keeps the
    totals additive instead of dropping an interface's whole contribution
    because one of its two numbers was mid-write.
    """
    try:
        text = path.read_text(encoding="ascii").strip()
    except OSError:
        # FileNotFoundError is the interesting one: the link went away between
        # `interfaces()` and here, which is exactly what pulling the cable does.
        return 0
    try:
        value = int(text)
    except ValueError:
        # A driver that answers "n/a", or a file caught half-written.
        return 0
    return max(value, 0)


def counters(*, net_dir: Optional[str] = None) -> Counters:
    """Totals over every interface :func:`interfaces` reports, in bytes.

    Deliberately the sum of the *active* links rather than one chosen link: on
    this phone the only wire that works is USB, so the traffic to show is on
    ``usb0`` even while Wi-Fi is also up.
    """
    root = _net_dir(net_dir)
    rx_bytes = 0
    tx_bytes = 0
    for name in interfaces(net_dir=str(root)):
        rx_bytes += _counter(root / name / RX_FILE)
        tx_bytes += _counter(root / name / TX_FILE)
    return Counters(rx_bytes=rx_bytes, tx_bytes=tx_bytes)


def _tenths(size: int, scale: int) -> int:
    """``size / scale`` to a tenth, rounded, as an integer.

    Integer arithmetic on purpose: ``size`` may be an unsigned 64-bit counter,
    and plain ``size / scale`` would hand it to a float.
    """
    return (size * 10 + scale // 2) // scale


def _scaled(size: int) -> Tuple[int, str]:
    """``(tenths, unit)``: the largest unit that leaves the number short.

    Integer arithmetic on purpose: ``size`` may be an unsigned 64-bit counter,
    and plain ``size / scale`` would hand it to a float.
    """
    for suffix, scale in _UNITS:
        tenths = _tenths(size, scale)
        if tenths < _WIDE_TENTHS or scale == _UNITS[-1][1]:
            return tenths, suffix
    return _tenths(size, _UNITS[-1][1]), _UNITS[-1][1][0]  # pragma: no cover - the loop returns


def human(size: int) -> str:
    """A byte count for a phone-width label: ``812 B``, ``12.4 KB``, ``1.2 GB``.

    The unit is the largest that leaves the number short, so the label never
    grows a fourth digit: 1023.9 MB is ``1.0 GB``.  Below a kilobyte there is no
    decimal -- bytes are whole, and ``0.0 KB`` would only hide small traffic.
    """
    if size < 0:
        size = 0
    if size < 1024:
        return "{0} B".format(size)
    tenths, suffix = _scaled(size)
    return "{0}.{1} {2}".format(tenths // 10, tenths % 10, suffix)


def human_compact(size: int) -> str:
    """The same figure in a half tile's worth of columns: ``812B``, ``12KB``, ``1.2GB``.

    Two differences from :func:`human`, and both are about columns: the space
    before the unit goes, and the tenth goes once the figure reaches ten of its
    unit (``108.7 MB`` is eight columns, ``109MB`` is five).  A figure that has
    been rounded is still a figure; an ellipsised one is not, and a readout that
    says "TX 108.7 MB  RX..." says nothing at all.
    """
    if size < 0:
        size = 0
    if size < 1024:
        return "{0}B".format(size)
    tenths, suffix = _scaled(size)
    if tenths >= _TENTHS_AT_TEN:
        return "{0}{1}".format((tenths + 5) // 10, suffix)
    return "{0}.{1}{2}".format(tenths // 10, tenths % 10, suffix)


def summary(*, net_dir: Optional[str] = None) -> str:
    """The tile's one-line subtitle: ``TX 3.7MB RX 12KB``.

    Plain ASCII on purpose.  The bar runs with ``DOSH_BAR_ASCII=1`` on this
    phone because its fonts have no Nerd Font glyphs, and a missing glyph in a
    label is a box -- so there are no arrows, and no middle dot either.  The two
    directions are separated by one space, and the whole line stays inside
    :data:`LINE_COLUMNS`: this tile shares a row with another one now, and the
    full-width spelling was four columns too long for that.
    """
    totals = counters(net_dir=net_dir)
    return "TX {0} RX {1}".format(
        human_compact(totals.tx_bytes), human_compact(totals.rx_bytes)
    )


def unavailable_reason() -> str:
    """Why there is no traffic to show, in dosh's voice.

    The tile shows this when :func:`interfaces` comes back empty: a container
    with no sysfs net tree, or ``DOSH_NET_DIR`` pointed at somewhere empty.
    """
    return "no counters under {0}; set DOSH_NET_DIR if sysfs lives elsewhere".format(
        _net_dir()
    )

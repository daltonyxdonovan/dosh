"""Pairing and connecting Bluetooth devices -- the pairing UI this phone lacks.

``dosh.backends.Bluetooth`` can power an adapter on and off, which is all the
homescreen tile needed.  But a phone with no phosh has no pairing UI at all, so a
keyboard, a headset or a speaker could be switched on and permanently out of
reach.  This module is the other half: the devices BlueZ already knows about and
the verbs a chooser needs to make one usable.

It drives ``bluetoothctl`` rather than talking to BlueZ over D-Bus for the same
reason :mod:`dosh.network` drives ``nmcli``: ``bluetoothctl`` owns the pairing
agent, and re-implementing an agent is far more code than this module will ever
be.  Every command is bounded by an explicit ``timeout`` -- ``bluetoothctl
connect`` waits for the far end and would otherwise outlive the tap that started
it -- and every function takes an optional ``run=``, so the tests run on machines
with no Bluetooth at all.

Nothing here raises.  A missing ``bluetoothctl``, a polkit refusal, or a device
that never answers all come back as a failed :class:`Result` carrying the tool's
own words, and the read-only helpers return nothing rather than guessing.

``Result`` is the one :mod:`dosh.network` defines, imported rather than copied, so
a panel that drives both radios has a single way to read a failure.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from dosh import util
from dosh.network import Result

#: The BlueZ client this module drives, by name (``$PATH`` decides where).
BLUETOOTHCTL = "bluetoothctl"

#: ``bluetoothctl devices`` reads BlueZ's cache and should answer at once.
LIST_TIMEOUT = 10.0
#: connect/disconnect/trust/power answer, or they hang.
COMMAND_TIMEOUT = 20.0
#: Pairing waits on the far end, and sometimes on a person pressing a button.
PAIR_TIMEOUT = 30.0

#: The shape of :func:`dosh.util.run`, so the ``run=`` seam has a name to point at.
Runner = Callable[..., subprocess.CompletedProcess]

#: The verbs :func:`pair` runs, in order, each with the time it deserves.
_PAIR_STEPS: Tuple[Tuple[str, float], ...] = (
    ("pair", PAIR_TIMEOUT),
    ("trust", COMMAND_TIMEOUT),
    ("connect", COMMAND_TIMEOUT),
)


@dataclass(frozen=True)
class Device:
    """One device BlueZ knows about, and the two flags a chooser cares about."""

    address: str  # the MAC, "AA:BB:CC:DD:EE:FF" -- the only stable identifier
    name: str  # BlueZ's alias, or the address when it has none
    paired: bool = False
    connected: bool = False


def _ran(runner: Runner, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess:
    """One command, with a missing tool turned into an exit status, not a raise."""
    try:
        return runner(list(argv), timeout=timeout)
    except OSError as error:
        return subprocess.CompletedProcess(list(argv), 127, "", str(error))


def _failed(result: subprocess.CompletedProcess) -> Optional[str]:
    """Why a bluetoothctl action failed, or ``None`` when it worked.

    The exit status is the main signal, but not the only one: bluetoothctl has
    always printed ``Failed to ...`` for some errors while still exiting 0, so the
    first output line is checked too.  It is the *first* line and a ``Failed``
    prefix, deliberately -- a device's name may contain the word, but no success
    line ("Connection successful", "Pairing successful") starts with it.
    """
    if result.returncode == 127:
        return "{0} is not installed".format(BLUETOOTHCTL)
    if result.returncode != 0:
        text = (result.stderr or result.stdout or "").strip()
        return text or "{0} failed (exit status {1})".format(BLUETOOTHCTL, result.returncode)
    first = next((line.strip() for line in (result.stdout or "").splitlines() if line.strip()), "")
    if first.startswith("Failed"):
        return first
    return None


def _action(argv: Sequence[str], runner: Runner, timeout: float) -> Result:
    """Run one verb and report it, with the tool's own words on failure."""
    reason = _failed(_ran(runner, argv, timeout))
    return Result(True) if reason is None else Result(False, reason)


def _device_rows(runner: Runner, filters: Sequence[str]) -> Optional[List[Tuple[str, str]]]:
    """``(address, name)`` from one ``bluetoothctl devices`` call, or ``None``."""
    result = _ran(runner, [BLUETOOTHCTL, "devices"] + list(filters), LIST_TIMEOUT)
    if result.returncode != 0:
        return None
    rows: List[Tuple[str, str]] = []
    for line in (result.stdout or "").splitlines():
        # "Device AA:BB:CC:DD:EE:FF Some Name": the name is the rest of the line,
        # spaces and all, so split at most twice.
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0] == "Device":
            rows.append((parts[1], parts[2].strip() if len(parts) > 2 else ""))
    return rows


def known(*, run: Optional[Runner] = None) -> List[Device]:
    """Every device BlueZ knows, with real ``paired``/``connected`` flags.

    ``bluetoothctl devices`` lists them all but says nothing about state, so the
    ``Paired`` and ``Connected`` filters are merged in.  A device that only those
    lists mention still appears, because BlueZ remembering it is the point.
    """
    runner = run or util.run
    names: Dict[str, str] = {}
    paired: Set[str] = set()
    connected: Set[str] = set()
    for filters, kind in (([], ""), (["Paired"], "paired"), (["Connected"], "connected")):
        rows = _device_rows(runner, filters)
        if rows is None:
            continue
        for address, name in rows:
            names.setdefault(address, "")
            if name:
                names[address] = name
            if kind == "paired":
                paired.add(address)
            elif kind == "connected":
                connected.add(address)
    devices = [
        Device(
            address=address,
            name=name or address,
            paired=address in paired,
            connected=address in connected,
        )
        for address, name in names.items()
    ]
    devices.sort(key=lambda device: (device.name.casefold(), device.address))
    return devices


def pair(address: str, *, run: Optional[Runner] = None) -> Result:
    """Pair, then trust, then connect -- stopping at the first failure.

    All three are needed for a device to be *usable*: trust is what lets a device
    reconnect unattended, and pairing without connecting leaves a keyboard that is
    known but silent.  The first step that fails is the one reported, named, with
    bluetoothctl's own words; a later step's error would only be noise.
    """
    runner = run or util.run
    for step, timeout in _PAIR_STEPS:
        reason = _failed(_ran(runner, [BLUETOOTHCTL, step, address], timeout))
        if reason is not None:
            return Result(False, "{0} failed: {1}".format(step, reason))
    return Result(True)


def connect(address: str, *, run: Optional[Runner] = None) -> Result:
    """Connect to a device BlueZ already knows; :func:`pair` first if it does not."""
    runner = run or util.run
    return _action([BLUETOOTHCTL, "connect", address], runner, COMMAND_TIMEOUT)


def disconnect(address: str, *, run: Optional[Runner] = None) -> Result:
    """Disconnect from a device, leaving it paired and trusted."""
    runner = run or util.run
    return _action([BLUETOOTHCTL, "disconnect", address], runner, COMMAND_TIMEOUT)


def powered(*, run: Optional[Runner] = None) -> Optional[bool]:
    """Whether the adapter is powered, or ``None`` when bluetoothctl cannot say.

    ``bluetoothctl show`` prints ``Powered: yes`` (or ``no``) among a controller's
    properties.  The line is what is parsed, not the exit status, because showing
    an unpowered controller still succeeds -- and showing no controller at all
    prints no ``Powered`` line, which is why this can answer ``None``.
    """
    runner = run or util.run
    result = _ran(runner, [BLUETOOTHCTL, "show"], LIST_TIMEOUT)
    if result.returncode != 0:
        return None
    for line in (result.stdout or "").splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Powered":
            return util.parse_bool(value.strip())
    return None


def set_powered(enabled: bool, *, run: Optional[Runner] = None) -> Result:
    """Power the adapter on or off (``bluetoothctl power on|off``)."""
    runner = run or util.run
    argv = [BLUETOOTHCTL, "power", "on" if enabled else "off"]
    return _action(argv, runner, COMMAND_TIMEOUT)

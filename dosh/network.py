"""Joining and forgetting Wi-Fi networks -- the settings app this phone has none of.

The homescreen can flip the Wi-Fi radio, and that is all ``dosh.backends.Wifi``
ever had to do.  But a phone with no phosh has no settings app either, so once
the radio is on there is nowhere to *choose* a network: the switch leads
nowhere.  This module is the missing half -- what is in range, which of those the
phone is on, and the verbs a chooser needs to change that.

It drives ``nmcli`` where :mod:`dosh.backends` talks D-Bus, and deliberately:
``nmcli`` is the one NetworkManager client always installed wherever
NetworkManager is, and it already owns the argument grammar and the terse-output
escaping that a second, hand-rolled client would have to re-derive and get
subtly wrong.  That escaping is the trap this module spends most of its care on;
see :func:`split_terse`.

Every command is bounded by an explicit ``timeout`` and goes through
:func:`dosh.util.run`, so a radio that has dozed off cannot wedge the panel
driving this.  Every function also takes an optional ``run=``, which is what lets
the tests exercise the parsing with no NetworkManager running at all.

Nothing here raises.  A missing ``nmcli``, a polkit refusal, or output this
module cannot make sense of all come back as an empty list or a failed
:class:`Result` carrying the tool's own words -- the caller wants a sentence to
put on screen, not a traceback.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Set

from dosh import util

#: The NetworkManager client this module drives, by name (``$PATH`` decides where).
NMCLI = "nmcli"

#: A scan wakes the radio and waits for beacons: generous, but still bounded.
SCAN_TIMEOUT = 15.0
#: Joining can include a DHCP round trip on a busy network.
CONNECT_TIMEOUT = 30.0
#: ``delete`` and ``radio`` are local policy transactions; they answer or hang.
COMMAND_TIMEOUT = 15.0

#: The shape of :func:`dosh.util.run`, so the ``run=`` seam has a name to point at.
Runner = Callable[..., subprocess.CompletedProcess]

#: The fields :func:`available` asks for, in this order; the parser relies on it.
_WIFI_LIST = [NMCLI, "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"]
#: The two fields :func:`current` needs -- the same question, asked smaller.
_ACTIVE_WIFI = [NMCLI, "-t", "-f", "IN-USE,SSID", "device", "wifi", "list"]
#: The saved profiles, for the one question ``device wifi list`` cannot answer.
_CONNECTIONS = [NMCLI, "-t", "-f", "NAME,TYPE", "connection", "show"]


@dataclass(frozen=True)
class AccessPoint:
    """One network ``nmcli`` can see, and only what a chooser shows about it."""

    ssid: str
    signal: int  # 0-100, as nmcli reports it
    security: str  # "" for an open network, else "WPA2"/"WPA3"/"WEP"
    in_use: bool = False  # the network the device is joined to right now
    saved: bool = False  # a connection profile exists for this SSID


@dataclass(frozen=True)
class Result:
    """The outcome of an action: success, or the reason the tool gave for failing."""

    ok: bool
    detail: str = ""


def split_terse(line: str) -> List[str]:
    r"""Split one ``nmcli -t`` row into fields, undoing nmcli's own escaping.

    Terse output is colon-separated, but a colon *inside* a value arrives as
    ``\:`` and a literal backslash as ``\\`` (``nmcli --escape``, on by
    default).  An SSID may contain both -- ``my:net\work`` is a real name -- so
    the obvious ``line.split(":")`` silently corrupts exactly the networks a
    person is most likely to have set up by hand.  That is the whole reason this
    is a function rather than a one-liner at each call site.
    """
    fields: List[str] = []
    current: List[str] = []
    escaped = False
    for char in line:
        if escaped:
            # Whatever follows a backslash is data, even a second backslash:
            # ``\\`` is one literal ``\``.
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    if escaped:
        # A trailing lone backslash: nmcli would have doubled it, so keep the
        # stray as data rather than dropping a character the SSID may rely on.
        current.append("\\")
    fields.append("".join(current))
    return fields


def _call(runner: Runner, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess:
    """Run one command, turning "the tool is not installed" into an exit status.

    :func:`dosh.util.run` already does that mapping; the ``run=`` seam means a
    test's runner might instead *raise* ``FileNotFoundError``, so it is caught
    here too and every caller only ever sees a :class:`CompletedProcess`.
    """
    try:
        return runner(list(argv), timeout=timeout)
    except OSError as error:
        return subprocess.CompletedProcess(list(argv), 127, "", str(error))


def _message(tool: str, result: subprocess.CompletedProcess) -> str:
    """The tool's own explanation, or a readable stand-in when it gave none."""
    if result.returncode == 127:
        return "{0} is not installed".format(tool)
    text = (result.stderr or result.stdout or "").strip()
    return text or "{0} failed (exit status {1})".format(tool, result.returncode)


def _result(tool: str, result: subprocess.CompletedProcess) -> Result:
    """A :class:`Result` distilled from one command's exit status and words."""
    if result.returncode == 0:
        return Result(True)
    return Result(False, _message(tool, result))


def _rows(runner: Runner, argv: Sequence[str], timeout: float) -> Optional[List[List[str]]]:
    """Run a terse query and split its rows; ``None`` when the command failed."""
    result = _call(runner, argv, timeout)
    if result.returncode != 0:
        return None
    return [split_terse(line) for line in (result.stdout or "").splitlines() if line.strip()]


def _signal(value: str) -> int:
    """nmcli's signal column as an int; anything unparseable sorts last."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _saved_ssids(runner: Runner) -> Set[str]:
    """SSIDs that already have a Wi-Fi connection profile.

    ``device wifi list`` cannot answer this: its ``NAME`` column is the access
    point's object name (``AP[1]``), not the profile's.  So it is a second, small
    question, matched by profile name -- which nmcli sets to the SSID when it
    creates the profile, though a user may have renamed it since.

    The match is by name because there is nothing better to match on: nmcli 1.54
    rejects ``802-11-wireless.ssid`` as a field here (measured on the phone,
    ``allowed fields: NAME,UUID,TYPE,…``), so the SSID is only reachable one
    profile at a time.  A miss is therefore possible, and it means two different
    things to the two callers: :func:`available` loses one ``saved`` label (a
    cosmetic miss), and :func:`connect` takes the one-command path, where a profile
    that does exist cannot have its secret replaced -- see the note there.  Neither
    caller can be *right* about a renamed profile; both say so rather than guessing.
    """
    rows = _rows(runner, _CONNECTIONS, COMMAND_TIMEOUT)
    if rows is None:
        return set()
    return {row[0] for row in rows if len(row) >= 2 and row[1] == "802-11-wireless"}


def available(*, run: Optional[Runner] = None) -> List[AccessPoint]:
    """Every network in range, strongest signal first.

    Hidden networks are dropped rather than shown as a blank row: the SSID is the
    only thing a chooser can act on, and an empty one gives it nothing to join.
    A missing ``nmcli``, an error, or an unexpected column count all yield a
    shorter list, never an exception.

    ``saved`` is a second, smaller question, because ``device wifi list`` cannot
    answer it; see :func:`_saved_ssids`.  A failed scan and a failed profile
    lookup both degrade to ``[]``/``saved=False``, never to an exception.
    """
    runner = run or util.run
    rows = _rows(runner, _WIFI_LIST, SCAN_TIMEOUT)
    if rows is None:
        return []
    saved = _saved_ssids(runner)
    points: List[AccessPoint] = []
    for row in rows:
        if len(row) < 4:
            continue  # fewer columns than asked for: malformed, not a network
        in_use, ssid, signal, security = row[0], row[1], row[2], row[3]
        if not ssid:
            continue  # hidden network: nmcli prints an empty SSID
        points.append(
            AccessPoint(
                ssid=ssid,
                signal=_signal(signal),
                security=security,
                in_use=in_use.strip() == "*",
                saved=ssid in saved,
            )
        )
    # ``reverse`` keeps the sort stable, so equal signals stay in scan order.
    points.sort(key=lambda point: point.signal, reverse=True)
    return points


def current(*, run: Optional[Runner] = None) -> str:
    """The SSID the Wi-Fi device is joined to right now, or ``""``.

    The in-use marker comes from the same source :func:`available` reads, so the
    two can never disagree about which network is active.
    """
    runner = run or util.run
    rows = _rows(runner, _ACTIVE_WIFI, SCAN_TIMEOUT)
    if rows is None:
        return ""
    for row in rows:
        if len(row) >= 2 and row[0].strip() == "*":
            return row[1]
    return ""


def connect(ssid: str, password: Optional[str] = None, *, run: Optional[Runner] = None) -> Result:
    """Join ``ssid``, with or without a ``password``; a profile is created or reused.

    Two commands rather than one when the network is *already saved*, and that is not
    belt-and-braces: ``nmcli device wifi connect SSID password PW`` cannot put a new
    secret into a profile that already exists.  It asks NetworkManager to update the
    stored connection with the secret it was just handed, NetworkManager refuses the
    partial update, and the secret is dropped:

        $ nmcli device wifi connect <a saved SSID> password <the right password>
        Error: 802-11-wireless-security.key-mgmt: property is missing.

    Measured on the phone (nmcli 1.54.3, 2026-11-23).  What is activated next is the
    stored -- wrong -- password, so a saved network could have its password typed at it
    forever and never be joined: the one case a Settings panel exists for.  A network
    that has never been saved is unaffected, because there is nothing to update, and
    that path stays one command.

    So a saved profile goes the long way round: write the secret, then activate it.  The
    two verbs are the ones nmcli itself would run, both are bounded, and the caller gets
    the same :class:`Result` either way.  A :func:`_saved_ssids` lookup decides which
    path is taken, and a lookup that fails means "not saved" -- the one-command path,
    which is what a phone with no NetworkManager at all should try.  The lookup matches
    on the profile's *name*, so a profile renamed from a shell would still meet the bug
    above; that is unreachable from dosh's panel, which offers no rename, and
    :func:`_saved_ssids` says why nmcli leaves nothing better to match on.

    Note what is *not* here: ``--``.  nmcli has no option terminator -- it reads
    ``--`` as a literal word and then rejects whatever follows it as "invalid
    extra argument" -- so an SSID beginning with ``-`` is protected by position
    instead: the token right after ``connect`` is the SSID, whatever it starts
    with, and nmcli parses it as such.  The two ``connection`` verbs spell the same
    protection ``id``, exactly as :func:`forget` does.
    """
    runner = run or util.run
    if password and ssid in _saved_ssids(runner):
        return _rejoin(ssid, password, runner)
    argv = [NMCLI, "device", "wifi", "connect", ssid]
    if password:
        argv += ["password", password]
    return _result(NMCLI, _call(runner, argv, CONNECT_TIMEOUT))


def _rejoin(ssid: str, password: str, runner: Runner) -> Result:
    """Put a new secret into an existing profile, then activate it.

    ``wifi-sec.key-mgmt wpa-psk`` is written with the secret rather than left alone: it
    is what ``device wifi connect ... password`` sets on a profile it creates, and a WPA
    passphrase is the only kind of secret this panel has a box for.  Two results, in
    order, so a refusal that arrives before anything happened reads as one.
    """
    modify = [
        NMCLI,
        "connection",
        "modify",
        "id",
        ssid,
        "wifi-sec.key-mgmt",
        "wpa-psk",
        "wifi-sec.psk",
        password,
    ]
    result = _call(runner, modify, COMMAND_TIMEOUT)
    if result.returncode != 0:
        return _result(NMCLI, result)
    return _result(
        NMCLI, _call(runner, [NMCLI, "connection", "up", "id", ssid], CONNECT_TIMEOUT)
    )


def forget(ssid: str, *, run: Optional[Runner] = None) -> Result:
    """Delete the saved profile for ``ssid``.

    ``id`` makes the next word an identifier rather than an option, so a profile
    whose name begins with ``-`` is deleted cleanly.
    """
    runner = run or util.run
    argv = [NMCLI, "connection", "delete", "id", ssid]
    return _result(NMCLI, _call(runner, argv, COMMAND_TIMEOUT))


def wireless_enabled(*, run: Optional[Runner] = None) -> Optional[bool]:
    """Whether the Wi-Fi radio is on, or ``None`` when nmcli cannot say.

    This is the same global switch :class:`dosh.backends.Wifi` reads over D-Bus
    as NetworkManager's ``WirelessEnabled``, asked the way a shell would.
    """
    runner = run or util.run
    result = _call(runner, [NMCLI, "radio", "wifi"], COMMAND_TIMEOUT)
    if result.returncode != 0:
        return None
    return util.parse_bool((result.stdout or "").strip())


def set_wireless(enabled: bool, *, run: Optional[Runner] = None) -> Result:
    """Turn the Wi-Fi radio on or off."""
    runner = run or util.run
    argv = [NMCLI, "radio", "wifi", "on" if enabled else "off"]
    return _result(NMCLI, _call(runner, argv, COMMAND_TIMEOUT))

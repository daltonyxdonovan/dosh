"""Small shared helpers: diagnostics, process spawning, value parsing.

Nothing here imports gi, so it is usable from the CLI, the daemon and the tests
without a session bus.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from typing import List, Mapping, Optional, Sequence

PREFIX = "dosh"


def log(message: str) -> None:
    """One-line diagnostic on stderr, prefixed like every other unix tool."""
    print("{0}: {1}".format(PREFIX, message), file=sys.stderr, flush=True)


def warn(message: str) -> None:
    log("warning: {0}".format(message))


def die(message: str, code: int = 1) -> "None":
    """Report a problem and stop, the way a CLI should."""
    log(message)
    raise SystemExit(code)


def parse_bool(value: object) -> Optional[bool]:
    """``True``/``False`` for anything a user or a script might type."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on", "enable", "enabled"}:
        return True
    if text in {"0", "false", "no", "n", "off", "disable", "disabled"}:
        return False
    return None


def dosh_argv_prefix() -> List[str]:
    """How to re-enter dosh from a child process.

    ``dosh`` is normally a console script on ``$PATH``; when dosh is being run
    from a checkout (or ``python3 -m dosh``) fall back to the interpreter so the
    homescreen and the bar never depend on ``$PATH`` being set up.
    """
    override = os.environ.get("DOSH_COMMAND", "").strip()
    if override:
        return shlex.split(override)
    found = shutil.which(PREFIX)
    if found:
        return [found]
    return [sys.executable, "-m", "dosh"]


def spawn(
    argv: Sequence[str],
    *,
    env: Optional[Mapping[str, str]] = None,
    detached: bool = True,
) -> subprocess.Popen:
    """Start a process nobody is going to wait for.

    ``detached`` puts it in its own session so it survives the shell that
    launched it (and so a supervisor can restart dosh without killing ptyxis).
    """
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    return subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=full_env,
        start_new_session=detached,
        close_fds=True,
    )


def spawn_dosh(*args: str) -> subprocess.Popen:
    """Fire off another dosh subcommand (``dosh notify toggle``, say)."""
    return spawn(dosh_argv_prefix() + [str(arg) for arg in args])


def run(
    argv: Sequence[str],
    *,
    timeout: float = 10.0,
    env: Optional[Mapping[str, str]] = None,
) -> subprocess.CompletedProcess:
    """Run a command and capture it, never raising on a non-zero exit."""
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=full_env,
        )
    except FileNotFoundError as error:
        return subprocess.CompletedProcess(list(argv), 127, "", str(error))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(argv), 124, "", "timed out")


def inverse(value: bool) -> bool:
    """Read ``not value`` out loud, for toggle code paths."""
    return not value

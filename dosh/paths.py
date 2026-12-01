"""Every filesystem location dosh uses, in one place.

Nothing in dosh hardcodes ``~/.config``.  Each location has an environment
override so the whole shell can be exercised hermetically (that is how the test
suite runs) and so a development checkout can be pointed at directly.

Resolution order for bundled data (waybar config, GTK stylesheet, units):

1. ``$DOSH_DATA_DIR``
2. the installed tree, ``$DOSH_CONFIG_DIR`` (default ``~/.config/dosh``)
3. the checkout this module lives in (``<repo>/data``)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

APP = "dosh"

#: Directories of the bundled data tree, used for ``dosh install`` and ``dosh doctor``.
DATA_DIRS = ("waybar", "gtk", "systemd", "dbus", "compositor")

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _env(name: str) -> Optional[str]:
    value = os.environ.get(name, "").strip()
    return value or None


def config_dir() -> Path:
    """``~/.config/dosh``: installed data and user overrides."""
    override = _env("DOSH_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    base = _env("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP


def state_dir() -> Path:
    """``~/.local/state/dosh``: things dosh writes."""
    override = _env("DOSH_STATE_DIR")
    if override:
        return Path(override).expanduser()
    base = _env("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / APP


def store_file() -> Path:
    """The notification store: the single source of truth for the centre."""
    return state_dir() / "notifications.json"


def runtime_dir() -> Optional[Path]:
    """``$XDG_RUNTIME_DIR``, or ``None`` when it is not set/exists."""
    candidate = _env("XDG_RUNTIME_DIR")
    if not candidate:
        return None
    path = Path(candidate)
    return path if path.is_dir() else None


def waybar_dir() -> Path:
    """Where :func:`dosh.bar.render` drops the rendered waybar config."""
    runtime = runtime_dir()
    if runtime is not None:
        return runtime / APP
    return state_dir() / "run"


def preview_dir() -> Path:
    """Where the switcher's window previews are written, and deleted from.

    Under the *state* directory, not the runtime one, because a preview is a file a
    ``Gtk.Picture`` reads by path and the runtime directory is for sockets -- but they
    are transient: dosh deletes them the moment the switcher closes, so no picture of
    the owner's screen is left lying about.
    """
    return state_dir() / "previews"


def user_config_home() -> Path:
    """``$XDG_CONFIG_HOME`` (the *parent* of :func:`config_dir`)."""
    return Path(_env("XDG_CONFIG_HOME") or str(Path.home() / ".config"))


def user_systemd_dir() -> Path:
    """``~/.config/systemd/user``."""
    return user_config_home() / "systemd" / "user"


def user_data_home() -> Path:
    """``$XDG_DATA_HOME`` (default ``~/.local/share``)."""
    return Path(_env("XDG_DATA_HOME") or str(Path.home() / ".local" / "share"))


def user_dbus_service_dir() -> Path:
    """``~/.local/share/dbus-1/services``: where a dosh activation file goes."""
    return user_data_home() / "dbus-1" / "services"


def data_dir() -> Optional[Path]:
    """The directory the bundled data tree is read from, if one exists.

    An installed copy wins over the checkout: that is the one a user has edited.
    Set ``$DOSH_DATA_DIR`` to point at a checkout while developing.
    """
    override = _env("DOSH_DATA_DIR")
    if override:
        return Path(override).expanduser()
    installed = config_dir()
    if installed.is_dir():
        return installed
    if (_REPO_ROOT / "data").is_dir():
        return _REPO_ROOT / "data"
    return None


def source_data_dir() -> Optional[Path]:
    """The data tree to *install from*: the checkout, never the installed copy.

    ``dosh install`` must not copy an installed tree onto itself, so this
    deliberately ignores :func:`config_dir`.
    """
    override = _env("DOSH_DATA_DIR")
    if override:
        return Path(override).expanduser()
    checkout = _REPO_ROOT / "data"
    if checkout.is_dir():
        return checkout
    installed = config_dir()
    if installed.is_dir():
        return installed
    return None


def data_file(*parts: str) -> Path:
    """Resolve a file in the bundled data tree.

    Raises ``FileNotFoundError`` with an actionable message rather than letting
    a bare ``open()`` fail somewhere down the stack.
    """
    root = data_dir()
    if root is not None:
        candidate = root.joinpath(*parts)
        if candidate.exists():
            return candidate
    raise FileNotFoundError(
        "dosh data file not found: {0} (searched {1}, $DOSH_DATA_DIR, and the "
        "checkout under {2}).  Run `dosh install`.".format(
            "/".join(parts), config_dir(), _REPO_ROOT
        )
    )


def install_root() -> Path:
    """Where ``dosh install`` writes.

    Data always lands in :func:`config_dir`; this exists so ``dosh install`` and
    its tests agree on one name.
    """
    return config_dir()

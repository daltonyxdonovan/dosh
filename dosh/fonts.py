"""What a font can actually draw, asked of fontconfig rather than assumed.

dosh draws with codepoints a phone may not have -- the pill's bell, the bar's keyboard
button, the battery's icon ladder -- and a missing glyph is a tofu box, which is the one
thing a shell must never put in front of its owner.  So the questions are *asked*:
fontconfig knows which installed font carries which codepoint, and ``fc-list`` is how to
ask it.

Two questions, and they are genuinely different:

* :func:`has_nerd_font` -- is a patched font installed at all?  That is a fact about a
  *family name*, and it is what decides whether the battery may use its icon ladder.
* :func:`has_glyph` -- can *some* font draw this one codepoint?  That is a fact about a
  *charset*, and it is what decides between solid cells, block elements, and plain ASCII.

Nothing here imports gi: a font is a system fact, not a display one, and this stays
testable with a fake runner.
"""

from __future__ import annotations

import hashlib
import io
import os
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from dosh import paths, util

#: What a patched font calls itself.  Lower-cased once, because fontconfig's output is
#: whatever the font's author typed.
NERD = "nerd font"

#: fontconfig is local and answers in milliseconds; bounded anyway, so a wedged font cache
#: cannot hold up a bar that is starting.
TIMEOUT = 8.0


def _ask(arguments: Sequence[str], *, run: Any = None) -> str:
    """One ``fc-list`` query, or ``""`` when fontconfig is not there to answer."""
    result = (run or util.run)(["fc-list"] + list(arguments), timeout=TIMEOUT)
    if getattr(result, "returncode", 1) != 0:
        return ""
    return result.stdout or ""


def has_nerd_font(*, run: Any = None) -> bool:
    """Whether a patched (Nerd) font is installed, by family name."""
    return NERD in _ask([":family"], run=run).lower()


def has_glyph(codepoint: int, *, run: Any = None) -> bool:
    """Whether any installed font carries ``codepoint``, e.g. ``has_glyph(0x25AE)``."""
    query = ":charset={0:x}".format(int(codepoint))
    return bool(_ask([query, "family"], run=run).strip())


# ---------------------------------------------------------------------------
# Installing one, when there is not one
# ---------------------------------------------------------------------------

#: The pinned Nerd Fonts release.  Pinned to a *version* and a *digest* rather than "latest",
#: because this downloads and installs software on the owner's machine without asking a
#: second time: what it installs has to be a fact, not a moving target.
RELEASE = "3.5.1"
ASSET = "NerdFontsSymbolsOnly.zip"
URL = "https://github.com/ryanoasis/nerd-fonts/releases/download/v{0}/{1}".format(
    RELEASE, ASSET
)
SHA256 = "fdca3682534f6f65e1ccb2345b0362ccf67d9b8eca7c8025330946e93e2473bc"

#: The Symbols-only asset is the right one to install: it is the *glyphs alone*, meant to be
#: used as a fontconfig fallback, so it augments whatever text font is already there instead
#: of replacing it -- the difference between "dosh adds the icons it needs" and "dosh changed
#: how your phone's text looks".  It is also 3 MB rather than the 20 MB of a patched family.
FONTS: Sequence[str] = (
    "SymbolsNerdFontMono-Regular.ttf",
    "SymbolsNerdFont-Regular.ttf",
    "LICENSE",
)

#: The fontconfig snippet the archive ships: aliases that make Symbols Nerd Font the
#: *preferred* fallback for the families a shell uses.  Without it the glyphs still render
#: (fontconfig falls back to any font that has them); with it the fallback is deliberate.
CONF_ASSET = "10-nerd-font-symbols.conf"

#: ``DOSH_FONTS=0`` stops dosh installing anything, by itself or otherwise.
ENV = "DOSH_FONTS"

#: The file that remembers when the last attempt was made, so a phone that is offline when the
#: shell starts does not re-fetch three megabytes on every bar restart.
STAMP = "fonts.stamp"

#: How long before another attempt, in seconds.  A day: long enough that a phone off the
#: network is not hammering it, short enough that plugging the network in later just works.
RETRY_SECONDS = 24 * 60 * 60.0

DOWNLOAD_TIMEOUT = 60.0
CACHE_TIMEOUT = 30.0


@dataclass(frozen=True)
class Result:
    """What an install did.  The same shape ``dosh.screen`` and ``dosh.appearance`` use."""

    ok: bool
    detail: str = ""


def font_dir() -> Path:
    """Where the fonts go: ``$XDG_DATA_HOME/fonts``, which fontconfig reads by default."""
    return paths.user_data_home() / "fonts"


def conf_dir() -> Path:
    """Where the fontconfig snippet goes: ``$XDG_CONFIG_HOME/fontconfig/conf.d``."""
    return paths.user_config_home() / "fontconfig" / "conf.d"


def stamp_path() -> Path:
    """The file that remembers when the last attempt was made."""
    return paths.state_dir() / STAMP


def installed(*, directory: Optional[os.PathLike] = None) -> bool:
    """Whether this machine already has the symbols font, wherever it came from."""
    target = Path(directory) if directory is not None else font_dir()
    return any(
        name.endswith(".ttf") and (target / name).exists() for name in FONTS
    )


def enabled() -> bool:
    """Whether dosh may install a font of its own accord (``DOSH_FONTS=0`` says no)."""
    return util.parse_bool(os.environ.get(ENV)) is not False


def download(url: str = URL, *, timeout: float = DOWNLOAD_TIMEOUT) -> bytes:
    """Fetch the archive.  Raises ``OSError`` when there is no network, on purpose."""
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
        return response.read()


def verify(payload: bytes, *, digest: Optional[str] = None) -> Result:
    """Whether these bytes are the release dosh pinned."""
    wanted = (SHA256 if digest is None else digest).lower()
    if not wanted:
        return Result(True, "unverified at the owner's request")
    found = hashlib.sha256(payload).hexdigest()
    if found != wanted:
        return Result(
            False,
            "refusing to install: sha256 {0}, expected {1}".format(found[:12], wanted[:12]),
        )
    return Result(True, "sha256 verified")


def unpack(
    payload: bytes,
    *,
    directory: Optional[os.PathLike] = None,
    conf_directory: Optional[os.PathLike] = None,
) -> Result:
    """Write the archive's pieces where fontconfig looks, by *name*.

    By name, and not by walking the archive: a zip may carry any path it likes, and the one
    thing an installer must never do is let the archive decide where its files land.  A name
    that is not in the archive is a refusal, so a release that changed shape fails loudly
    instead of installing half of itself.
    """
    fonts = Path(directory) if directory is not None else font_dir()
    configs = Path(conf_directory) if conf_directory is not None else conf_dir()
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
        names = set(archive.namelist())
        missing = [name for name in list(FONTS) + [CONF_ASSET] if name not in names]
        if missing:
            return Result(False, "the archive is missing {0}".format(", ".join(missing)))
        fonts.mkdir(parents=True, exist_ok=True)
        configs.mkdir(parents=True, exist_ok=True)
        for name in FONTS:
            (fonts / name).write_bytes(archive.read(name))
        (configs / CONF_ASSET).write_bytes(archive.read(CONF_ASSET))
    except (zipfile.BadZipFile, OSError) as error:
        return Result(False, "could not unpack: {0}".format(error))
    return Result(True, "unpacked into {0}".format(fonts))


def install(
    *,
    fetch: Optional[Callable[[str], bytes]] = None,
    run: Any = None,
    directory: Optional[os.PathLike] = None,
    conf_directory: Optional[os.PathLike] = None,
    digest: Optional[str] = None,
) -> Result:
    """Download, verify, unpack, and tell fontconfig.  Never raises.

    ``fetch`` and ``digest`` are the seams: a test hands it a zip it built and that zip's
    digest, and the whole path -- checksum, extraction, the font directory, the fontconfig
    snippet -- is exercised with no network and no fonts.
    """
    try:
        payload = (fetch or download)(URL)
    except Exception as error:  # a phone with no network is the normal case here
        return Result(False, "could not download {0}: {1}".format(ASSET, error))
    checked = verify(payload, digest=digest)
    if not checked.ok:
        return checked
    unpacked = unpack(payload, directory=directory, conf_directory=conf_directory)
    if not unpacked.ok:
        return unpacked
    target = Path(directory) if directory is not None else font_dir()
    _refresh(run, target)
    return Result(True, "{0}; {1}".format(checked.detail, unpacked.detail))


def _refresh(run: Any, directory: Path) -> None:
    """Ask fontconfig to look again.

    ``fc-cache`` on one directory, not the whole system: the whole system is slow on a phone
    and none of it changed.  A failure is logged and not fatal -- fontconfig notices new files
    on its own the next time it builds a cache.
    """
    result = (run or util.run)(["fc-cache", "-f", str(directory)], timeout=CACHE_TIMEOUT)
    if getattr(result, "returncode", 1) != 0:
        util.warn("fc-cache did not like {0}; the font is installed anyway".format(directory))


def too_soon(stamp: Optional[os.PathLike] = None, *, now: Optional[float] = None) -> bool:
    """Whether an attempt was made recently enough that dosh should not try again yet."""
    path = Path(stamp) if stamp is not None else stamp_path()
    try:
        attempted = float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    moment = time.time() if now is None else now
    return (moment - attempted) < RETRY_SECONDS


def _stamp(path: Path) -> None:
    """Remember that an attempt was made -- successfully or not."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{0}\n".format(time.time()), encoding="utf-8")
    except OSError:  # pragma: no cover - nothing to do about it, and nothing to fail
        pass


def ensure(
    *,
    fetch: Optional[Callable[[str], bytes]] = None,
    run: Any = None,
    directory: Optional[os.PathLike] = None,
    conf_directory: Optional[os.PathLike] = None,
    stamp: Optional[os.PathLike] = None,
    digest: Optional[str] = None,
    now: Optional[float] = None,
) -> Result:
    """Install a Nerd Font if there is not one -- what runs when dosh opens.

    Deliberately doing *nothing* in three of its four cases: when a patched font is already
    installed (the usual one), when the owner has said no, and when an attempt was made within
    the last :data:`RETRY_SECONDS`.  A shell that started while the phone was offline must not
    fetch three megabytes every time the bar restarts.
    """
    if has_nerd_font():
        return Result(True, "a Nerd Font is already installed")
    if installed(directory=directory):
        return Result(True, "already installed; the bar will use it when it restarts")
    if not enabled():
        return Result(True, "not installing: {0}=0".format(ENV))
    path = Path(stamp) if stamp is not None else stamp_path()
    if too_soon(path, now=now):
        return Result(True, "not retrying yet")
    result = install(
        fetch=fetch,
        run=run,
        directory=directory,
        conf_directory=conf_directory,
        digest=digest,
    )
    _stamp(path)
    return result


def ensure_in_background() -> None:
    """Try :func:`ensure` off the caller's thread, and never raise at them.

    A bar must not wait for a download, and a shell must not fail to start because the phone
    was offline -- so this is a daemon thread whose only job is to try, and to say what
    happened in the log.  Called by the daemon and by ``dosh session``: the two processes that
    are always there when dosh opens.
    """

    def work() -> None:
        try:
            result = ensure()
            util.log("fonts: {0}".format(result.detail or ("ok" if result.ok else "failed")))
        except Exception as error:  # a font is never worth taking the shell down
            util.warn("fonts: {0}".format(error))

    threading.Thread(target=work, daemon=True, name="dosh-fonts").start()


def summary() -> str:
    """One line for ``dosh fonts`` and for ``dosh doctor``."""
    if has_nerd_font():
        return "a Nerd Font is installed"
    if installed():
        return "installed in {0}; the bar will use it when it restarts".format(font_dir())
    return "not installed: `dosh fonts install` (or {0}=0 to stop dosh trying)".format(ENV)

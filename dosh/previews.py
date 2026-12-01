"""Window previews, and the honest limits of taking them.

The switcher drew titles because a client cannot ask a wlroots compositor for a picture of
*another window*: the screencopy protocol copies an output, or a region of one, and has no
per-toplevel request in it.  ``grim``'s own documentation says as much, and answers "grab
this window" by handing the compositor's rectangle to ``grim -g``.  dosh does the same,
which has one consequence worth stating plainly:

**A preview is a photograph of the screen at the window's address.**  It is right for a
window you can see and wrong for one you cannot -- a window on another workspace would be
photographed as whatever happens to be at those coordinates.  So every candidate is checked
first and anything that cannot be photographed falls back to the title card, which is why
the switcher still says what a window *is* and not only what it looked like.

Three things the code has to get right, and each one is a way screenshots go wrong:

* **Capture before showing.**  dosh's own surfaces are layer surfaces on top, so a grab
  taken *after* the switcher is mapped photographs the switcher.  The caller captures
  first; :mod:`dosh.switcher` is where that ordering is enforced.
* **A crop, not a squeeze.**  A phone window is taller than a card is wide, so the region
  taken is the window's *top*, cut to the card's shape -- the title, the tab, the prompt,
  the part that says which window this is.  Nothing in GTK has to scale or clip it, because
  the picture is already the shape of the hole it goes in.
* **Nothing left behind.**  Previews are written under the state directory and deleted the
  moment the switcher closes (:func:`clear`).  A screenshot of somebody's terminal left in
  ``~/.local/state`` is not a cache, it is a leak.

Nothing here imports gi: the geometry, the decisions and the command line are plain data,
and the tool itself is a seam (``run=``), so the whole module is tested with no compositor
and no screen to photograph.
"""

from __future__ import annotations

import os
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dosh import paths, util

#: The capture tools dosh will use, in order.  Only ``grim``: it is *the* wlroots
#: screenshot utility, it takes a region in exactly the coordinates ``hyprctl`` reports,
#: and the alternatives either wrap it in an interactive prompt (``hyprshot`` and
#: ``grimblast`` want ``slurp``) or want a different compositor.
TOOLS: Tuple[str, ...] = ("grim",)

#: ``DOSH_PREVIEWS=0`` turns previews off entirely -- for an owner who would rather the
#: shell did not photograph the screen at all, tool or no tool.
ENV = "DOSH_PREVIEWS"

#: ``DOSH_PREVIEW_COMMAND`` replaces the built-in command, for a compositor or a tool dosh
#: does not know.  It is split like a shell word, so ``{geometry}`` -- which contains a
#: space -- has to be quoted in the template.
ENV_COMMAND = "DOSH_PREVIEW_COMMAND"

#: One image pixel per *logical* pixel.  A phone at 2x would otherwise write four times the
#: pixels for a card 168 wide, and a preview is read at a glance.
SCALE = 1

#: How long one capture may take before it is called a failure.  A region grab is
#: milliseconds; a compositor that has stopped answering must not hold the switcher open.
CAPTURE_TIMEOUT = 4.0

#: The most previews one round will take.  Each one is a process and the switcher waits for
#: them before it appears, so this is what keeps that wait bounded when a dozen windows are
#: open.
MAX_PREVIEWS = 6


@dataclass(frozen=True)
class Geometry:
    """A rectangle in layout coordinates: the thing that goes after ``-g``."""

    x: int
    y: int
    width: int
    height: int

    def label(self) -> str:
        """The ``"x,y wxh"`` spelling every wlroots tool understands."""
        return "{0},{1} {2}x{3}".format(self.x, self.y, self.width, self.height)

    def crop_to(self, width: int, height: int) -> "Geometry":
        """The top of this rectangle, cut to ``width:height`` -- the card's shape.

        The width is kept whole and the height is whatever makes the crop's *aspect* the
        card's: ``crop_h / crop_w == height / width``.  So a tall window gives a wide slice
        of its top rather than a squashed whole, and a window already short keeps all of
        itself.
        """
        if width <= 0 or height <= 0 or self.width <= 0 or self.height <= 0:
            return self
        wanted = int(round(self.width * height / width))
        return Geometry(self.x, self.y, self.width, max(1, min(self.height, wanted)))


def geometry_of(window: Any) -> Optional[Geometry]:
    """A window's rectangle, or ``None`` when the compositor did not report one."""
    if not getattr(window, "at", None) or not getattr(window, "size", None):
        return None
    width, height = window.size
    if width <= 0 or height <= 0:
        return None
    return Geometry(int(window.at[0]), int(window.at[1]), int(width), int(height))


def capturable(window: Any, *, active_workspace: Optional[int]) -> bool:
    """Whether this window can honestly be photographed at all.

    Four questions, and each has bitten a screenshot tool somewhere:

    * is it **mapped** -- Hyprland reports an X11 window ``false`` before its first frame,
      and there is nothing to photograph yet;
    * is it **not hidden** -- a hidden window is not on screen;
    * does it have **geometry** -- without a rectangle there is no region to ask for;
    * is it on the **workspace that is showing** -- because the capture is a photograph of
      the *screen*, anything else would be a picture of the wrong thing.

    An unknown active workspace (a compositor that will not say) falls back to the
    compositor's own ``hidden`` flag rather than refusing every preview on the machine.
    """
    if not getattr(window, "mapped", True) or getattr(window, "hidden", False):
        return False
    if geometry_of(window) is None:
        return False
    if active_workspace is None:
        return True
    return getattr(window, "workspace", None) == active_workspace


def tool() -> Optional[str]:
    """The first capture tool that is installed, or ``None``."""
    for name in TOOLS:
        found = shutil.which(name)
        if found:
            return found
    return None


def enabled() -> bool:
    """Whether previews are wanted *and* possible on this machine.

    Both halves matter, and they are different questions: the owner may have said no
    (``DOSH_PREVIEWS=0``) where a tool exists, and a tool may be missing where they said
    yes.
    """
    if util.parse_bool(os.environ.get(ENV)) is False:
        return False
    if os.environ.get(ENV_COMMAND, "").strip():
        return True
    return tool() is not None


def command(geometry: Geometry, target: Path) -> List[str]:
    """The argv that captures ``geometry`` into ``target``."""
    override = os.environ.get(ENV_COMMAND, "").strip()
    if override:
        filled = override.replace("{geometry}", geometry.label()).replace(
            "{target}", str(target)
        )
        return shlex.split(filled)
    return [
        tool() or TOOLS[0],
        "-g",
        geometry.label(),
        "-s",
        str(SCALE),
        "-t",
        "png",
        str(target),
    ]


def capture(
    windows: Sequence[Any],
    *,
    active_workspace: Optional[int] = None,
    size: Tuple[int, int] = (168, 120),
    directory: Optional[os.PathLike] = None,
    run: Any = None,
) -> Dict[str, str]:
    """Photograph every window that can be, and answer ``address -> path``.

    A window that cannot be captured -- or whose capture fails -- is simply absent from the
    result, and the caller draws the card it drew before previews existed.  One failure
    never stops the others: a switcher with four previews and one title beats a switcher
    with none.

    Synchronous on purpose, and the caller is expected to run it *before* mapping the
    switcher (see the module docstring).  :data:`MAX_PREVIEWS` is what keeps that wait
    bounded.
    """
    runner = run or util.run
    target_dir = Path(directory) if directory is not None else paths.preview_dir()
    clear(directory=target_dir)
    _prepare(target_dir)
    found: Dict[str, str] = {}
    for window in windows:
        if len(found) >= MAX_PREVIEWS:
            break
        if not capturable(window, active_workspace=active_workspace):
            continue
        rect = geometry_of(window)
        if rect is None:  # pragma: no cover - capturable() has already said no
            continue
        address = str(getattr(window, "address", ""))
        target = target_dir / "{0}.png".format(address or "window")
        result = runner(command(rect.crop_to(*size), target), timeout=CAPTURE_TIMEOUT)
        if getattr(result, "returncode", 1) == 0:
            found[address] = str(target)
    return found


def clear(*, directory: Optional[os.PathLike] = None) -> None:
    """Delete every preview.  Called when the switcher closes, and before each round."""
    target = Path(directory) if directory is not None else paths.preview_dir()
    try:
        entries = list(target.glob("*.png"))
    except OSError:  # pragma: no cover - a directory that cannot be listed
        return
    for entry in entries:
        try:
            entry.unlink()
        except OSError:  # pragma: no cover - raced with something else
            pass


def _prepare(directory: Path) -> None:
    """Make the preview directory, private.

    ``0700`` because these are pictures of the owner's screen: nothing else on the machine
    has any business reading them, even for the few seconds they exist.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
    except OSError:  # pragma: no cover - permissions trouble
        pass



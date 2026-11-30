"""dosh - a bare mobile shell for a phone that is really a terminal.

dosh is deliberately small, and it refuses to grow into a desktop.  It keeps one
store of notifications and draws a handful of surfaces -- a top bar with a
notification pill, a notification daemon and centre, a homescreen, an app drawer,
a settings panel, a lock curtain and a bottom handle.  Each surface is one module,
and the decision worth keeping is in that module's docstring rather than counted
here, where a number would only go stale.

See ``README.md`` for the phone-side install and ``docs/ARCHITECTURE.md`` for
how the processes fit together.
"""

from __future__ import annotations

from dosh import _layershell_preload

__version__ = "0.1.0"
__all__ = ["__version__"]

# gtk4-layer-shell has to be linked *before* libwayland-client, and package
# import is the earliest point we control.  Doing it here means every entry
# point (``dosh``, ``python3 -m dosh``, the systemd units) gets it for free.
_layershell_preload.preload()
del _layershell_preload

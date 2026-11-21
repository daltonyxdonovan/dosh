"""Link libgtk4-layer-shell before anything loads libwayland-client.

gtk4-layer-shell's ctypes bindings rely on its symbols being resolvable ahead of
libwayland-client's, which is why upstream's example does::

    from ctypes import CDLL
    CDLL('libgtk4-layer-shell.so')
    import gi

dosh cannot promise that ordering at the call site (the CLI imports half the
world), so ``dosh/__init__.py`` calls :func:`preload` first thing.

The library is optional.  Without it dosh falls back to ordinary GTK windows
plus a compositor rule, which is what you get on a box that has no
gtk4-layer-shell packaged (``dosh doctor`` says which mode you are in).
"""

from __future__ import annotations

import ctypes
from typing import Optional

CANDIDATES = (
    "libgtk4-layer-shell.so",
    "libgtk4-layer-shell.so.0",
)

_loaded: Optional[str] = None
_attempted = False


def preload() -> Optional[str]:
    """Load the layer-shell library if it is installed.

    Returns the soname that loaded, or ``None`` when the library is absent.
    Repeated calls are cheap and return the cached result.
    """
    global _loaded, _attempted
    if _attempted:
        return _loaded
    _attempted = True
    for name in CANDIDATES:
        try:
            # RTLD_GLOBAL so later-loaded objects (the GObject introspection
            # bindings) can resolve the layer-shell symbols.
            ctypes.CDLL(name, mode=ctypes.RTLD_GLOBAL)
        except OSError:
            continue
        _loaded = name
        break
    return _loaded


def loaded() -> Optional[str]:
    """The soname :func:`preload` managed to load, or ``None``."""
    return _loaded

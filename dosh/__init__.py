"""dosh - a bare mobile shell for a phone that is really a terminal.

dosh is deliberately small.  It owns four things and nothing else:

* a top bar (waybar) with one pill that opens the notification centre,
* a notification daemon that keeps notifications until you pin or dismiss them,
* a notification centre,
* a homescreen whose whole job is to launch ptyxis, lock the phone, toggle the
  on-screen keyboard, and show Wi-Fi / Bluetooth.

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

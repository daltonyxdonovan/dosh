"""The part of a waybar module that is not the module: the stream.

waybar reads a *custom module* as a script.  Exit and its output is the data; keep
running and each line it prints becomes the data.  Both of dosh's streaming modules --
the pill (:mod:`dosh.bar`) and the battery (:mod:`dosh.battery`) -- are the second
kind, and both had grown the same two pieces by hand, in slightly different shapes:

* **the broken-pipe guard**, because the module outlives neither a waybar restart nor
  the SIGPIPE that follows it, and CPython's flush of a closed pipe at exit is a
  non-zero status that reads as a crash to whatever supervises dosh;
* **the changed-line rule**, which is the whole point of streaming: send a line when it
  moves, and re-send it now and then when it does not, because *writing* is the only
  way to discover that nobody is listening any more.

This is those two in one place, so the next animated bar module is a payload function
and a loop.  Nothing here imports gi: the pill drives it from a GLib main loop and the
battery from a plain ``sleep`` loop, and this part should not care which.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any, Callable, Optional

#: How often, in seconds, an unchanged line is sent again just to hear the pipe.
DEFAULT_HEARTBEAT = 5.0


def silence_stdout() -> None:
    """Point stdout at ``/dev/null`` after a broken pipe.

    Without this, CPython's flush at exit fails on the closed pipe and the process
    exits 120, so a waybar restart looks like a module crash.
    """
    try:
        descriptor = os.open(os.devnull, os.O_WRONLY)
        os.dup2(descriptor, sys.stdout.fileno())
        os.close(descriptor)
    except OSError:  # pragma: no cover - nothing sensible left to do here
        pass


class Emitter:
    """Sends waybar the lines worth sending, and notices when it stops listening.

    ``send`` returns ``False`` when the reader is gone, and that is the whole of a
    caller's loop condition: it is easier to ask forgiveness than to notice that a
    pipe was closed at the other end.

    ``stream`` and ``clock`` exist so the rule can be tested without a waybar and
    without waiting: a ``StringIO`` records what was sent, and a fake clock makes the
    heartbeat instant.
    """

    def __init__(
        self,
        *,
        stream: Any = None,
        heartbeat: Optional[float] = DEFAULT_HEARTBEAT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stream = stream if stream is not None else sys.stdout
        self.heartbeat = heartbeat
        # Only the real stdout is worth silencing: an injected stream belongs to
        # whoever injected it, and pointing fd 1 at /dev/null under a test is rude.
        self._real = stream is None or stream is sys.stdout
        self._clock = clock
        self._last: Optional[str] = None
        self._sent_at = 0.0

    def changed(self, line: str) -> bool:
        """Whether this line is worth sending right now (moved, or heartbeat due)."""
        if line != self._last:
            return True
        if not self.heartbeat:
            return False
        return (self._clock() - self._sent_at) >= self.heartbeat

    def send(self, line: str) -> bool:
        """Write ``line`` if it is due.  ``False`` means: stop, the reader is gone."""
        if not self.changed(line):
            return True
        try:
            self.stream.write(line + "\n")
            self.stream.flush()
        except (BrokenPipeError, OSError):
            if self._real:
                silence_stdout()
            return False
        self._last = line
        self._sent_at = self._clock()
        return True

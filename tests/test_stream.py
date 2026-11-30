"""stream.py: the rules every streaming bar module follows.

No waybar and no waiting: the stream is a ``StringIO`` and the clock is a counter, so
"send on change, re-send on a heartbeat, stop when the pipe is broken" is a handful of
instant tests rather than a handful of seconds.
"""

from __future__ import annotations

import io
import unittest
from unittest import mock

from dosh import stream


class Clock:
    """A clock the test moves by hand, so the heartbeat is instant."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Angry:
    """A stream that is closed at the other end."""

    def write(self, _text):
        raise BrokenPipeError()

    def flush(self):  # pragma: no cover - not reached
        pass


class EmitterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.out = io.StringIO()
        self.clock = Clock()
        self.emitter = stream.Emitter(stream=self.out, heartbeat=5.0, clock=self.clock)

    def lines(self):
        return self.out.getvalue().splitlines()

    def test_a_new_line_is_sent(self) -> None:
        self.assertTrue(self.emitter.send("one"))
        self.assertEqual(self.lines(), ["one"])

    def test_the_same_line_is_not_sent_again(self) -> None:
        self.emitter.send("one")
        self.assertTrue(self.emitter.send("one"))
        self.assertEqual(self.lines(), ["one"])

    def test_a_changed_line_is_sent_at_once(self) -> None:
        self.emitter.send("one")
        self.emitter.send("two")
        self.assertEqual(self.lines(), ["one", "two"])

    def test_a_still_line_is_re_sent_on_the_heartbeat(self) -> None:
        self.emitter.send("one")
        self.clock.now = 4.0
        self.emitter.send("one")  # too soon
        self.assertEqual(self.lines(), ["one"])
        self.clock.now = 5.0
        self.emitter.send("one")  # due
        self.assertEqual(self.lines(), ["one", "one"])

    def test_no_heartbeat_means_a_still_line_is_never_re_sent(self) -> None:
        emitter = stream.Emitter(stream=self.out, heartbeat=None, clock=self.clock)
        emitter.send("one")
        self.clock.now = 10_000.0
        emitter.send("one")
        self.assertEqual(self.lines(), ["one"])

    def test_changed_says_whether_a_send_would_do_anything(self) -> None:
        self.assertTrue(self.emitter.changed("one"))
        self.emitter.send("one")
        self.assertFalse(self.emitter.changed("one"))
        self.assertTrue(self.emitter.changed("two"))

    def test_a_broken_pipe_ends_the_loop(self) -> None:
        emitter = stream.Emitter(stream=Angry(), heartbeat=None)
        with mock.patch.object(stream, "silence_stdout") as silence:
            self.assertFalse(emitter.send("one"))
        # An injected stream belongs to whoever injected it; pointing fd 1 at
        # /dev/null under a caller is not this module's business.
        silence.assert_not_called()

    def test_the_real_stdout_is_silenced_when_the_pipe_breaks(self) -> None:
        with mock.patch("sys.stdout", Angry()):
            emitter = stream.Emitter(heartbeat=None)  # binds the patched stdout
            self.assertTrue(emitter._real)
            with mock.patch.object(stream, "silence_stdout") as silence:
                self.assertFalse(emitter.send("one"))
        silence.assert_called_once()


class SilenceTests(unittest.TestCase):
    def test_it_swallows_a_failure_rather_than_raising_at_exit(self) -> None:
        with mock.patch("os.open", side_effect=OSError("no /dev/null, apparently")):
            stream.silence_stdout()  # must not raise


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

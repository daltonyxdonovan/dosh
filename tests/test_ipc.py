"""The private interface and the store watcher.

The watcher test drives a real GLib main loop: it is the one piece of dosh whose
whole job is to react to another process writing a file, so a fake would test
nothing.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from dosh import ipc
from dosh.store import Note, Store


class NodeInfoTests(unittest.TestCase):
    def test_shell_interface_parses(self) -> None:
        info = ipc.shell_node_info()
        names = {method.name for method in info.interfaces[0].methods}
        self.assertEqual(
            names, {"Ping", "Count", "Dismiss", "SetPinned", "InvokeAction", "Clear"}
        )

    def test_calling_shell_node_info_twice_reuses_the_parse(self) -> None:
        self.assertIs(ipc.shell_node_info(), ipc.shell_node_info())


class AuthorityTests(unittest.TestCase):
    def test_without_a_daemon_the_store_is_the_authority(self) -> None:
        directory = Path(tempfile.mkdtemp(prefix="dosh-ipc-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        store = Store(directory / "notifications.json")
        # No dosh daemon is running in the test environment, so this must fall
        # back to the store object itself rather than pretending.
        self.assertIs(ipc.authority(store), store)

    def test_proxy_open_is_none_without_the_bus_name(self) -> None:
        self.assertIsNone(ipc.ShellProxy.open())


class WatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="dosh-watch-"))
        self.path = self.directory / "notifications.json"
        self.store = Store(self.path)

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def run_loop(self, seconds: float) -> None:
        loop = GLib.MainLoop()
        GLib.timeout_add(int(seconds * 1000), lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])
        loop.run()

    def test_a_write_from_another_process_wakes_the_watcher(self) -> None:
        calls = []
        watcher = ipc.watch_store(
            lambda: calls.append(time.time()), path=self.path, poll_seconds=0.05
        )
        self.addCleanup(watcher.stop)

        def writer() -> None:
            time.sleep(0.15)
            Store(self.path).add(Note(summary="written elsewhere"))

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        self.run_loop(0.6)
        thread.join(timeout=1)
        self.assertGreaterEqual(len(calls), 1)
        self.assertEqual(self.store.badge(), 1)

    def test_the_poll_is_a_safety_net(self) -> None:
        calls = []
        watcher = ipc.watch_store(
            lambda: calls.append(time.time()), path=self.path, poll_seconds=0.05
        )
        self.addCleanup(watcher.stop)
        self.run_loop(0.3)
        self.assertGreaterEqual(len(calls), 2, "the fallback poll never ran")

    def test_stop_ends_the_watcher(self) -> None:
        calls = []
        watcher = ipc.watch_store(
            lambda: calls.append(time.time()), path=self.path, poll_seconds=0.05
        )
        self.run_loop(0.15)
        watcher.stop()
        seen = len(calls)
        self.run_loop(0.2)
        self.assertEqual(len(calls), seen)

    def test_a_missing_store_directory_is_created_so_watching_works(self) -> None:
        nested = self.directory / "not-yet" / "notifications.json"
        watcher = ipc.watch_store(lambda: None, path=nested, poll_seconds=0)
        self.addCleanup(watcher.stop)
        self.assertTrue(nested.parent.is_dir())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

"""previews.py: the geometry, the decisions, and the command line -- no compositor.

Everything here runs with no display and no screen: the capture tool is a fake runner, and
the windows are `dosh.focus.Window`s built by hand.  The one thing this cannot test is
whether a photograph of a screen looks like the window -- which is exactly the thing that
is honest about not being possible for a hidden window anyway.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import focus, previews


def window(address="0x1", *, at=(6, 6), size=(412, 900), workspace=1, **kwargs):
    return focus.Window(
        address=address, cls="org.gnome.Ptyxis", title="term",
        workspace=workspace, at=at, size=size, **kwargs
    )


class RecordingRunner:
    """Records argv, and answers with a status the test chooses."""

    def __init__(self, returncode=0):
        self.returncode = returncode
        self.calls = []

    def __call__(self, argv, timeout=None, **_kwargs):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), self.returncode, "", "")


class GeometryTests(unittest.TestCase):
    def test_the_label_is_what_wlroots_tools_want(self) -> None:
        self.assertEqual(previews.Geometry(6, 6, 412, 900).label(), "6,6 412x900")

    def test_a_tall_window_is_cropped_to_the_card_aspect(self) -> None:
        # 412 wide into a 168x120 card: the scale is 168/412, so 120 card pixels are
        # 294 window pixels.  The *top* 294 rows, not the whole 900.
        crop = previews.Geometry(6, 100, 412, 900).crop_to(168, 120)
        self.assertEqual(crop, previews.Geometry(6, 100, 412, 294))

    def test_a_short_window_keeps_all_of_itself(self) -> None:
        crop = previews.Geometry(0, 0, 412, 100).crop_to(168, 120)
        self.assertEqual(crop.height, 100)

    def test_the_crop_keeps_the_corner_it_was_given(self) -> None:
        # The top of the window, not the middle: the title bar is the recognisable part.
        crop = previews.Geometry(50, 70, 400, 800).crop_to(200, 100)
        self.assertEqual((crop.x, crop.y), (50, 70))

    def test_a_nonsense_card_size_leaves_it_alone(self) -> None:
        rect = previews.Geometry(0, 0, 412, 900)
        self.assertEqual(rect.crop_to(0, 120), rect)
        self.assertEqual(rect.crop_to(168, 0), rect)


class GeometryOfTests(unittest.TestCase):
    def test_a_window_with_a_rectangle(self) -> None:
        self.assertEqual(
            previews.geometry_of(window()), previews.Geometry(6, 6, 412, 900)
        )

    def test_a_window_without_one(self) -> None:
        self.assertIsNone(previews.geometry_of(window(at=None)))
        self.assertIsNone(previews.geometry_of(window(size=None)))
        self.assertIsNone(previews.geometry_of(window(size=(412, 0))))


class CapturableTests(unittest.TestCase):
    def test_a_visible_window_on_the_shown_workspace(self) -> None:
        self.assertTrue(previews.capturable(window(), active_workspace=1))

    def test_a_window_on_another_workspace_is_not(self) -> None:
        # The capture is a photograph of the *screen*: this would photograph whatever is at
        # those coordinates instead.
        self.assertFalse(previews.capturable(window(workspace=2), active_workspace=1))

    def test_an_unmapped_window_is_not(self) -> None:
        self.assertFalse(previews.capturable(window(mapped=False), active_workspace=1))

    def test_a_hidden_window_is_not(self) -> None:
        self.assertFalse(previews.capturable(window(hidden=True), active_workspace=1))

    def test_a_window_with_no_rectangle_is_not(self) -> None:
        self.assertFalse(previews.capturable(window(at=None), active_workspace=1))

    def test_an_unknown_active_workspace_falls_back_to_hidden(self) -> None:
        # A compositor that will not say which workspace is showing should not cost every
        # preview on the machine.
        self.assertTrue(previews.capturable(window(), active_workspace=None))
        self.assertFalse(previews.capturable(window(hidden=True), active_workspace=None))


class ToolTests(unittest.TestCase):
    def test_the_first_installed_tool_wins(self) -> None:
        with mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/" + name):
            self.assertEqual(previews.tool(), "/usr/bin/grim")

    def test_no_tool_is_none(self) -> None:
        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(previews.tool())

    def test_the_owner_can_say_no_even_with_a_tool(self) -> None:
        with mock.patch("shutil.which", return_value="/usr/bin/grim"):
            with mock.patch.dict("os.environ", {previews.ENV: "0"}):
                self.assertFalse(previews.enabled())

    def test_a_missing_tool_is_off(self) -> None:
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.dict("os.environ", {previews.ENV: "1"}):
                self.assertFalse(previews.enabled())

    def test_a_tool_and_no_objection_is_on(self) -> None:
        with mock.patch("shutil.which", return_value="/usr/bin/grim"):
            with mock.patch.dict("os.environ", {previews.ENV: "1"}):
                self.assertTrue(previews.enabled())

    def test_an_override_command_needs_no_known_tool(self) -> None:
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.dict(
                "os.environ", {previews.ENV_COMMAND: "shot -g {geometry} {target}"}
            ):
                self.assertTrue(previews.enabled())


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(previews, "tool", return_value="/usr/bin/grim")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_default_command_asks_for_layout_coordinates_at_scale_one(self) -> None:
        # `grim -g` takes layout coordinates, which is what hyprctl reports, so there is no
        # scale to multiply by -- and `-s 1` keeps a 2x phone from writing 4x the pixels.
        argv = previews.command(previews.Geometry(6, 6, 412, 294), Path("/tmp/p.png"))
        self.assertEqual(
            argv,
            ["/usr/bin/grim", "-g", "6,6 412x294", "-s", "1", "-t", "png", "/tmp/p.png"],
        )

    def test_an_override_template_is_split_like_a_shell_word(self) -> None:
        # `{geometry}` contains a space, so the template has to quote it -- which is the
        # whole reason this is shlex-split rather than split on whitespace.
        with mock.patch.dict(
            "os.environ",
            {previews.ENV_COMMAND: 'wayshot -r "{geometry}" -o {target}'},
        ):
            argv = previews.command(previews.Geometry(0, 0, 100, 50), Path("/tmp/q.png"))
        self.assertEqual(argv, ["wayshot", "-r", "0,0 100x50", "-o", "/tmp/q.png"])

    def test_an_unquoted_geometry_is_the_template_s_own_fault(self) -> None:
        # Pinned because it is the mistake a caller will make: without quotes the region's
        # space splits it in two, and the tool gets "0,0" and "100x50" as separate words.
        with mock.patch.dict(
            "os.environ", {previews.ENV_COMMAND: "wayshot -r {geometry} -o {target}"}
        ):
            argv = previews.command(previews.Geometry(0, 0, 100, 50), Path("/tmp/q.png"))
        self.assertEqual(argv, ["wayshot", "-r", "0,0", "100x50", "-o", "/tmp/q.png"])


class CaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self._tmp.name) / "previews"
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(previews, "tool", return_value="/usr/bin/grim")
        patcher.start()
        self.addCleanup(patcher.stop)

    def capture(self, windows, runner, **kwargs):
        return previews.capture(windows, directory=self.directory, run=runner, **kwargs)

    def test_it_captures_the_visible_windows_and_names_them_by_address(self) -> None:
        runner = RecordingRunner()
        found = self.capture([window("0xaaa"), window("0xbbb")], runner, active_workspace=1)
        self.assertEqual(set(found), {"0xaaa", "0xbbb"})
        self.assertEqual(found["0xaaa"], str(self.directory / "0xaaa.png"))
        self.assertEqual(len(runner.calls), 2)

    def test_the_region_it_asks_for_is_the_cropped_top(self) -> None:
        runner = RecordingRunner()
        self.capture([window()], runner, active_workspace=1, size=(168, 120))
        self.assertIn("6,6 412x294", runner.calls[0])

    def test_the_crop_follows_the_caller_s_card_size(self) -> None:
        runner = RecordingRunner()
        self.capture([window()], runner, active_workspace=1, size=(100, 200))
        # 412 wide into a 100x200 card: 412 * 200 / 100 = 824, inside the window's 900.
        self.assertIn("6,6 412x824", runner.calls[0])

    def test_a_window_that_cannot_be_photographed_is_not_asked_for(self) -> None:
        runner = RecordingRunner()
        found = self.capture(
            [window("0xaaa"), window("0xbbb", workspace=2)], runner, active_workspace=1
        )
        self.assertEqual(set(found), {"0xaaa"})
        self.assertEqual(len(runner.calls), 1)

    def test_one_failure_does_not_stop_the_others(self) -> None:
        # A switcher with one preview and one title beats a switcher with neither.
        calls = []

        def runner(argv, timeout=None, **_kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(list(argv), 1 if len(calls) == 1 else 0, "", "")

        found = self.capture([window("0xaaa"), window("0xbbb")], runner, active_workspace=1)
        self.assertEqual(set(found), {"0xbbb"})
        self.assertEqual(len(calls), 2)

    def test_it_stops_at_the_cap(self) -> None:
        runner = RecordingRunner()
        many = [window("0x{0}".format(index)) for index in range(previews.MAX_PREVIEWS + 3)]
        found = self.capture(many, runner, active_workspace=1)
        self.assertEqual(len(found), previews.MAX_PREVIEWS)
        self.assertEqual(len(runner.calls), previews.MAX_PREVIEWS)

    def test_it_clears_the_last_round_first(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        stale = self.directory / "0xSTALE.png"
        stale.write_bytes(b"old")
        self.capture([window()], RecordingRunner(), active_workspace=1)
        self.assertFalse(stale.exists())

    def test_no_windows_leaves_nothing_behind(self) -> None:
        self.assertEqual(self.capture([], RecordingRunner(), active_workspace=1), {})
        self.assertEqual(list(self.directory.glob("*.png")), [])


class ClearTests(unittest.TestCase):
    def test_it_removes_pngs_and_leaves_everything_else(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            (directory / "a.png").write_bytes(b"x")
            (directory / "b.png").write_bytes(b"x")
            keep = directory / "notes.txt"
            keep.write_bytes(b"x")
            previews.clear(directory=directory)
            self.assertEqual(list(directory.glob("*.png")), [])
            self.assertTrue(keep.exists())

    def test_a_directory_that_is_not_there_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            previews.clear(directory=Path(scratch) / "nope")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()



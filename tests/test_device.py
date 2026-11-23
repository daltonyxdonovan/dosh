"""device.py: the sound and the screen, and the ways each one fails.

Nothing here needs wpctl or a backlight -- the runner and the sysfs root are the seams,
which is the only reason a brightness control can be tested on a machine that has no
backlight at all.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest import mock

from dosh import device


class FakeRun:
    """Stands in for dosh.util.run, recording what it was asked to do."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls = []

    def __call__(self, argv, timeout=None):
        self.calls.append(list(argv))
        return self


class VolumeTests(unittest.TestCase):
    def test_it_reads_a_fraction_as_a_percentage(self) -> None:
        self.assertEqual(device.volume(run=FakeRun("Volume: 0.42\n")), 42)

    def test_the_muted_bracket_does_not_confuse_it(self) -> None:
        self.assertEqual(device.volume(run=FakeRun("Volume: 0.07 [MUTED]\n")), 7)
        self.assertTrue(device.muted(run=FakeRun("Volume: 0.07 [MUTED]\n")))
        self.assertFalse(device.muted(run=FakeRun("Volume: 0.07\n")))

    def test_full_scale_is_a_hundred(self) -> None:
        self.assertEqual(device.volume(run=FakeRun("Volume: 1.00\n")), 100)

    def test_a_dead_daemon_is_none_not_an_exception(self) -> None:
        self.assertIsNone(device.volume(run=FakeRun("", returncode=1)))

    def test_setting_a_volume_clamps_and_passes_a_percentage(self) -> None:
        runner = FakeRun()
        self.assertTrue(device.set_volume(130, run=runner).ok)
        self.assertEqual(runner.calls[0][-1], "100%")
        runner = FakeRun()
        device.set_volume(-4, run=runner)
        self.assertEqual(runner.calls[0][-1], "0%")

    def test_a_refusal_becomes_a_detail(self) -> None:
        result = device.set_volume(50, run=FakeRun("", returncode=1, stderr="no daemon"))
        self.assertFalse(result.ok)
        self.assertEqual(result.detail, "no daemon")


class BacklightTree:
    """A fake /sys/class/backlight with one device in it."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self._tmp.name)
        self.device = root / "19440000.dsi.2"
        self.device.mkdir()
        (self.device / "max_brightness").write_text("4095\n")
        (self.device / "brightness").write_text("1353\n")
        return root

    def __exit__(self, *args):
        self._tmp.cleanup()


class BrightnessTests(unittest.TestCase):
    def test_it_reads_a_percentage_of_max(self) -> None:
        with BacklightTree() as root:
            self.assertEqual(device.brightness(str(root)), 33)

    def test_it_writes_a_raw_value_and_not_a_percentage(self) -> None:
        with BacklightTree() as root:
            self.assertTrue(device.set_brightness(50, str(root)).ok)
            written = int((root / "19440000.dsi.2" / "brightness").read_text())
            self.assertEqual(written, 2048)

    def test_it_never_writes_zero(self) -> None:
        with BacklightTree() as root:
            device.set_brightness(0, str(root))
            self.assertEqual(int((root / "19440000.dsi.2" / "brightness").read_text()), 1)

    def test_a_read_only_sysfs_is_a_detail_not_a_crash(self) -> None:
        with BacklightTree() as root:
            with mock.patch.object(pathlib.Path, "write_text", side_effect=PermissionError()):
                result = device.set_brightness(50, str(root))
        self.assertFalse(result.ok)
        self.assertIn("backlight", result.detail)

    def test_no_backlight_at_all(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            self.assertIsNone(device.brightness(empty))
            self.assertFalse(device.set_brightness(50, empty).ok)

    def test_the_environment_can_point_elsewhere(self) -> None:
        with BacklightTree() as root:
            with mock.patch.dict("os.environ", {"DOSH_BACKLIGHT_DIR": str(root)}):
                self.assertEqual(device.brightness(), 33)


class AboutTests(unittest.TestCase):
    def test_it_returns_label_value_pairs(self) -> None:
        facts = device.about()
        labels = [label for label, _value in facts]
        self.assertIn("Kernel", labels)
        self.assertIn("dosh", labels)
        for label, value in facts:
            self.assertIsInstance(label, str)
            self.assertIsInstance(value, str)
            self.assertTrue(value)

    def test_a_missing_root_contributes_nothing_rather_than_raising(self) -> None:
        self.assertIsInstance(device.about(device_root="/nonexistent-dosh-test"), list)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

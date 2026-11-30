"""screen.py: the timeout the panel writes and the port's daemon reads.

Stdlib only, like the module: no display, no bus, no daemon.  The *file* is the
contract between dosh and the port's idle daemon, so most of these tests are about
the file -- a missing one, a broken one, and the rule that rubbish is never read
as "never" (on an OLED, "never" is burn-in, not a preference).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import screen


class LabelTests(unittest.TestCase):
    def test_never_is_a_word(self) -> None:
        self.assertEqual(screen.label(screen.NEVER), "Never")

    def test_seconds_and_minutes(self) -> None:
        self.assertEqual(screen.label(30), "30 seconds")
        self.assertEqual(screen.label(60), "1 minute")
        self.assertEqual(screen.label(600), "10 minutes")

    def test_a_hand_written_value_has_an_honest_name(self) -> None:
        # 90 s is not one of the panel's choices, but a hand-edited file may hold it,
        # and a value with no name would be a blank row.
        self.assertEqual(screen.label(90), "1 minute 30 seconds")

    def test_choices_start_at_never_and_run_shortest_first(self) -> None:
        choices = screen.choices()
        self.assertEqual(choices[0][0], screen.NEVER)
        values = [seconds for seconds, _text in choices]
        self.assertEqual(values, sorted(values))
        for seconds, text in choices:
            self.assertEqual(text, screen.label(seconds))


class NormaliseTests(unittest.TestCase):
    def test_plain_integers(self) -> None:
        self.assertEqual(screen.normalise(60), 60)
        self.assertEqual(screen.normalise("45"), 45)
        self.assertEqual(screen.normalise(0), screen.NEVER)

    def test_a_negative_is_not_a_timeout(self) -> None:
        self.assertIsNone(screen.normalise(-1))

    def test_a_boolean_is_not_an_int(self) -> None:
        # JSON's `true` arrives as Python's `True`, which *is* an int; it is not a
        # number of seconds.
        self.assertIsNone(screen.normalise(True))

    def test_rubbish_is_none(self) -> None:
        self.assertIsNone(screen.normalise("soon"))
        self.assertIsNone(screen.normalise(None))


class ReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "screen.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, text: str) -> None:
        self.path.write_text(text, encoding="utf-8")

    def test_a_missing_file_is_the_default(self) -> None:
        self.assertEqual(screen.read(self.path), screen.DEFAULT)

    def test_a_valid_file_is_honoured(self) -> None:
        self.write('{"version": 1, "timeout": 45}')
        self.assertEqual(screen.read(self.path), 45)

    def test_zero_means_never(self) -> None:
        self.write('{"version": 1, "timeout": 0}')
        self.assertEqual(screen.read(self.path), screen.NEVER)

    def test_a_negative_timeout_is_the_default_not_never(self) -> None:
        # The safe reading of nonsense is the documented default, never "off".
        self.write('{"timeout": -5}')
        self.assertEqual(screen.read(self.path), screen.DEFAULT)

    def test_broken_json_is_the_default(self) -> None:
        self.write("{not json")
        self.assertEqual(screen.read(self.path), screen.DEFAULT)

    def test_a_document_that_is_not_an_object_is_the_default(self) -> None:
        self.write("[60]")
        self.assertEqual(screen.read(self.path), screen.DEFAULT)

    def test_a_missing_key_is_the_default(self) -> None:
        self.write('{"version": 1}')
        self.assertEqual(screen.read(self.path), screen.DEFAULT)


class WriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "screen.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_it_round_trips(self) -> None:
        self.assertTrue(screen.write(30, self.path).ok)
        self.assertEqual(screen.read(self.path), 30)

    def test_zero_round_trips_as_never(self) -> None:
        self.assertTrue(screen.write(screen.NEVER, self.path).ok)
        self.assertEqual(screen.read(self.path), screen.NEVER)

    def test_the_file_is_json_with_a_version(self) -> None:
        screen.write(120, self.path)
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(document["version"], screen.SCHEMA_VERSION)
        self.assertEqual(document["timeout"], 120)

    def test_rubbish_is_refused_and_leaves_the_file_alone(self) -> None:
        screen.write(60, self.path)
        result = screen.write("soon", self.path)
        self.assertFalse(result.ok)
        self.assertIn("not a number", result.detail)
        self.assertEqual(screen.read(self.path), 60)

    def test_a_successful_write_leaves_no_temp_file(self) -> None:
        screen.write(15, self.path)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_a_failed_replace_is_a_detail_not_a_crash(self) -> None:
        with mock.patch("os.replace", side_effect=OSError("boom")):
            result = screen.write(15, self.path)
        self.assertFalse(result.ok)
        self.assertIn("could not write", result.detail)


class PathTests(unittest.TestCase):
    def test_the_setting_lives_under_the_config_dir(self) -> None:
        with mock.patch.dict("os.environ", {"DOSH_CONFIG_DIR": "/tmp/dosh-config-x"}):
            self.assertEqual(
                screen.setting_path(), Path("/tmp/dosh-config-x") / screen.SETTING_FILE
            )

    def test_the_environment_override_is_what_the_bare_calls_use(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"DOSH_CONFIG_DIR": tmp}):
                self.assertEqual(screen.read(), screen.DEFAULT)
                self.assertTrue(screen.write(120).ok)
                self.assertEqual(screen.read(), 120)


class DefaultTests(unittest.TestCase):
    def test_the_default_is_the_documented_sixty(self) -> None:
        # The port's daemon and the phosh fallback both carry this number too; pinning
        # it here means a change to it is a failing test rather than a phone that
        # sleeps at a different time than the panel says.
        self.assertEqual(screen.DEFAULT, 60)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

"""appearance.py: the scheme and the motion switch, as a file.

Stdlib only, like the module: the file is the contract between the settings panel (which
writes it) and every other surface (which reads it when it builds its stylesheet).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import appearance


class FileCase(unittest.TestCase):
    """A scratch ``appearance.json`` for one test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "appearance.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, text: str) -> None:
        self.path.write_text(text, encoding="utf-8")


class ReadTests(FileCase):
    def test_a_missing_file_is_the_defaults(self) -> None:
        self.assertEqual(appearance.read(self.path), appearance.Settings())

    def test_the_defaults_are_dark_and_motion(self) -> None:
        self.assertEqual(appearance.scheme(self.path), appearance.DARK)
        self.assertFalse(appearance.reduce_motion(self.path))

    def test_a_valid_file_is_read(self) -> None:
        self.write('{"scheme": "light", "reduce_motion": true}')
        self.assertEqual(appearance.scheme(self.path), appearance.LIGHT)
        self.assertTrue(appearance.reduce_motion(self.path))

    def test_rubbish_reads_as_the_defaults(self) -> None:
        # "I do not know" is not something the caller can act on, and a typo must not
        # leave a surface with no colours at all.
        for text in ("not json", "[]", '{"scheme": "neon"}', "", '{"reduce_motion": 1}'):
            with self.subTest(text=text):
                self.write(text)
                settings = appearance.read(self.path)
                self.assertIn(settings.scheme, appearance.SCHEMES)


class WriteTests(FileCase):
    def test_it_round_trips(self) -> None:
        self.assertTrue(appearance.write(scheme="light", path=self.path).ok)
        self.assertEqual(appearance.scheme(self.path), appearance.LIGHT)

    def test_one_field_at_a_time(self) -> None:
        # The panel has two controls; a tap on one must not reset the other.
        appearance.write(scheme="light", path=self.path)
        appearance.write(reduce_motion=True, path=self.path)
        settings = appearance.read(self.path)
        self.assertEqual(settings.scheme, appearance.LIGHT)
        self.assertTrue(settings.reduce_motion)

    def test_an_unknown_scheme_is_refused_and_changes_nothing(self) -> None:
        appearance.write(scheme="light", path=self.path)
        result = appearance.write(scheme="neon", path=self.path)
        self.assertFalse(result.ok)
        self.assertIn("scheme", result.detail)
        self.assertEqual(appearance.scheme(self.path), appearance.LIGHT)

    def test_the_file_is_json_with_a_version(self) -> None:
        appearance.write(scheme="light", path=self.path)
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(document["version"], appearance.SCHEMA_VERSION)
        self.assertEqual(document["scheme"], appearance.LIGHT)

    def test_a_successful_write_leaves_no_temp_file(self) -> None:
        appearance.write(reduce_motion=True, path=self.path)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_a_failed_replace_is_a_detail_not_a_crash(self) -> None:
        with mock.patch("os.replace", side_effect=OSError("boom")):
            result = appearance.write(scheme="light", path=self.path)
        self.assertFalse(result.ok)
        self.assertIn("could not write", result.detail)


class SchemeNameTests(unittest.TestCase):
    def test_every_stored_scheme_is_one_palette_has(self) -> None:
        from dosh import palette

        for name in appearance.SCHEMES:
            with self.subTest(scheme=name):
                self.assertIn(name, palette.SCHEMES)


class PathTests(unittest.TestCase):
    def test_the_setting_lives_under_the_config_dir(self) -> None:
        with mock.patch.dict("os.environ", {"DOSH_CONFIG_DIR": "/tmp/dosh-config-y"}):
            self.assertEqual(
                appearance.setting_path(), Path("/tmp/dosh-config-y") / appearance.SETTING_FILE
            )

    def test_the_environment_override_is_what_the_bare_calls_use(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"DOSH_CONFIG_DIR": tmp}):
                self.assertEqual(appearance.scheme(), appearance.DARK)
                self.assertTrue(appearance.write(scheme="light").ok)
                self.assertEqual(appearance.scheme(), appearance.LIGHT)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

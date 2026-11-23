"""Which applications are installed, and how to start one.

The desktop-entry database is read from a scratch tree rather than the machine
(``$DOSH_APPS_DIRS``), so these tests pin dosh's *decisions* -- that a
``NoDisplay`` entry is not offered, that a user's file shadows the system's,
that ``%U`` leaves an ``Exec`` line without eating the percent in ``100%%`` --
and the machine they run on has no say in any of it.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from dosh import apps as apps_module
from dosh.apps import App

CALCULATOR = """\
[Desktop Entry]
Type=Application
Name=Calculator
Exec=gnome-calculator
Icon=org.gnome.Calculator
Comment=Do sums
Terminal=false
Categories=Utility;Calculator;
"""


def desktop_text(*lines: str) -> str:
    """A desktop entry with exactly the keys a test names."""
    return "[Desktop Entry]\n" + "\n".join(lines) + "\n"


class ScratchTree(unittest.TestCase):
    """A scratch XDG data tree, and the environment left the way it was found."""

    KEYS = ("DOSH_APPS_DIRS", "XDG_DATA_HOME", "XDG_DATA_DIRS")

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dosh-apps-"))
        self.saved = {key: os.environ.get(key) for key in self.KEYS}

    def tearDown(self) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.root, ignore_errors=True)

    def data_dir(self, name: str = "data") -> Path:
        """An empty XDG data directory: ``<root>/<name>/applications``."""
        directory = self.root / name
        (directory / "applications").mkdir(parents=True, exist_ok=True)
        return directory

    def write(self, directory: Path, relative: str, text: str) -> Path:
        path = directory / "applications" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    def use(self, *directories: Path) -> None:
        """Point dosh at these data directories, and at nowhere else."""
        os.environ["DOSH_APPS_DIRS"] = os.pathsep.join(str(item) for item in directories)
        os.environ.pop("XDG_DATA_HOME", None)
        os.environ.pop("XDG_DATA_DIRS", None)


class ParseTests(ScratchTree):
    def test_a_minimal_entry_becomes_an_app(self) -> None:
        directory = self.data_dir()
        self.write(directory, "org.gnome.Calculator.desktop", CALCULATOR)
        self.use(directory)
        found = apps_module.discover()
        self.assertEqual(len(found), 1)
        app = found[0]
        self.assertEqual(app.id, "org.gnome.Calculator")
        self.assertEqual(app.name, "Calculator")
        self.assertEqual(app.exec_line, "gnome-calculator")
        self.assertEqual(app.icon, "org.gnome.Calculator")
        self.assertEqual(app.comment, "Do sums")
        self.assertFalse(app.terminal)
        self.assertEqual(app.categories, ("Utility", "Calculator"))

    def test_optional_keys_may_be_absent(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "plain.desktop",
            desktop_text("Type=Application", "Name=Plain", "Exec=plain"),
        )
        self.use(directory)
        app = apps_module.discover()[0]
        self.assertEqual(app.icon, "")
        self.assertEqual(app.comment, "")
        self.assertEqual(app.categories, ())
        self.assertFalse(app.terminal)

    def test_a_missing_name_falls_back_to_the_id(self) -> None:
        directory = self.data_dir()
        self.write(directory, "plain.desktop", desktop_text("Type=Application", "Exec=plain"))
        self.use(directory)
        self.assertEqual(apps_module.discover()[0].name, "plain")

    def test_a_terminal_application_is_kept_and_flagged(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "htop.desktop",
            desktop_text("Type=Application", "Name=htop", "Exec=htop", "Terminal=true"),
        )
        self.use(directory)
        self.assertTrue(apps_module.discover()[0].terminal)

    def test_entries_nested_under_applications_are_found(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "vendor/deep/thing.desktop",
            desktop_text("Type=Application", "Name=Thing", "Exec=thing"),
        )
        self.use(directory)
        self.assertEqual([app.id for app in apps_module.discover()], ["thing"])


class ExclusionTests(ScratchTree):
    def test_no_display_and_hidden_are_left_out(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "shown.desktop",
            desktop_text("Type=Application", "Name=Shown", "Exec=shown"),
        )
        self.write(
            directory,
            "nodisplay.desktop",
            desktop_text("Type=Application", "Name=Nope", "Exec=nope", "NoDisplay=true"),
        )
        self.write(
            directory,
            "hidden.desktop",
            desktop_text("Type=Application", "Name=Gone", "Exec=gone", "Hidden=true"),
        )
        self.use(directory)
        self.assertEqual([app.id for app in apps_module.discover()], ["shown"])

    def test_no_display_false_is_still_offered(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "shown.desktop",
            desktop_text("Type=Application", "Name=Shown", "Exec=shown", "NoDisplay=false"),
        )
        self.use(directory)
        self.assertEqual([app.id for app in apps_module.discover()], ["shown"])

    def test_anything_that_is_not_an_application_is_left_out(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "link.desktop",
            desktop_text("Type=Link", "Name=A Link", "Exec=http://example.com"),
        )
        self.use(directory)
        self.assertEqual(apps_module.discover(), [])

    def test_a_file_that_is_not_a_desktop_entry_is_ignored(self) -> None:
        directory = self.data_dir()
        self.write(directory, "junk.desktop", "not an ini file at all\n")
        self.use(directory)
        self.assertEqual(apps_module.discover(), [])


class OrderingTests(ScratchTree):
    def test_apps_are_sorted_by_name_case_insensitively(self) -> None:
        directory = self.data_dir()
        self.write(
            directory,
            "zzz.desktop",
            desktop_text("Type=Application", "Name=date", "Exec=zzz"),
        )
        self.write(
            directory,
            "aaa.desktop",
            desktop_text("Type=Application", "Name=Banana", "Exec=aaa"),
        )
        self.write(
            directory,
            "mmm.desktop",
            desktop_text("Type=Application", "Name=apple", "Exec=mmm"),
        )
        self.use(directory)
        found = apps_module.discover()
        # Ignoring case: apple < Banana < date.  By id it would be aaa, mmm, zzz,
        # so the names are what decided the order.
        self.assertEqual([app.name for app in found], ["apple", "Banana", "date"])
        self.assertEqual([app.id for app in found], ["mmm", "aaa", "zzz"])


class ShadowingTests(ScratchTree):
    def test_an_earlier_directory_shadows_a_later_one(self) -> None:
        first = self.data_dir("first")
        second = self.data_dir("second")
        self.write(
            first,
            "thing.desktop",
            desktop_text("Type=Application", "Name=First Thing", "Exec=first-thing"),
        )
        self.write(
            second,
            "thing.desktop",
            desktop_text("Type=Application", "Name=Second Thing", "Exec=second-thing"),
        )
        self.use(first, second)
        found = apps_module.discover()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "First Thing")
        self.assertEqual(found[0].exec_line, "first-thing")

    def test_xdg_data_home_shadows_xdg_data_dirs(self) -> None:
        home = self.data_dir("home")
        system = self.data_dir("system")
        self.write(
            home,
            "shared.desktop",
            desktop_text("Type=Application", "Name=User Copy", "Exec=user-copy"),
        )
        self.write(
            system,
            "shared.desktop",
            desktop_text("Type=Application", "Name=System Copy", "Exec=system-copy"),
        )
        os.environ.pop("DOSH_APPS_DIRS", None)
        os.environ["XDG_DATA_HOME"] = str(home)
        os.environ["XDG_DATA_DIRS"] = str(system)
        self.assertEqual(apps_module.discover()[0].name, "User Copy")

    def test_dosh_apps_dirs_replaces_the_xdg_path(self) -> None:
        chosen = self.data_dir("chosen")
        ignored = self.data_dir("ignored")
        self.write(
            chosen,
            "chosen.desktop",
            desktop_text("Type=Application", "Name=Chosen", "Exec=chosen"),
        )
        self.write(
            ignored,
            "ignored.desktop",
            desktop_text("Type=Application", "Name=Ignored", "Exec=ignored"),
        )
        # $DOSH_APPS_DIRS wins outright, which is what makes the suite hermetic.
        os.environ["XDG_DATA_HOME"] = str(ignored)
        os.environ["XDG_DATA_DIRS"] = str(ignored)
        self.use(chosen)
        self.assertEqual([app.name for app in apps_module.discover()], ["Chosen"])


class FindTests(ScratchTree):
    def setUp(self) -> None:
        super().setUp()
        directory = self.data_dir()
        self.write(directory, "org.gnome.Calculator.desktop", CALCULATOR)
        self.write(
            directory,
            "htop.desktop",
            desktop_text("Type=Application", "Name=htop", "Exec=htop", "Terminal=true"),
        )
        self.use(directory)

    def test_by_id(self) -> None:
        found = apps_module.find("org.gnome.Calculator")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "Calculator")

    def test_by_name(self) -> None:
        found = apps_module.find("Calculator")
        self.assertIsNotNone(found)
        self.assertEqual(found.id, "org.gnome.Calculator")

    def test_ignoring_case(self) -> None:
        self.assertEqual(apps_module.find("calculator").name, "Calculator")
        self.assertEqual(apps_module.find("HTOP").id, "htop")

    def test_the_desktop_suffix_is_optional(self) -> None:
        found = apps_module.find("org.gnome.Calculator.desktop")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "Calculator")

    def test_an_unknown_name_is_none(self) -> None:
        self.assertIsNone(apps_module.find("Nothing Here"))
        self.assertIsNone(apps_module.find(""))


class FieldCodeTests(unittest.TestCase):
    def test_the_argument_codes_are_removed(self) -> None:
        for code in ("U", "u", "F", "f", "i", "c", "k"):
            with self.subTest(code=code):
                self.assertEqual(apps_module.exec_argv("app %{0}".format(code)), ["app"])

    def test_a_double_percent_becomes_one_percent(self) -> None:
        self.assertEqual(
            apps_module.exec_argv("notify-send '100%% done'"),
            ["notify-send", "100% done"],
        )

    def test_a_double_percent_is_not_read_as_a_field_code(self) -> None:
        # ``%%f`` is a literal percent and an "f".  Removing ``%f`` first -- the
        # naive way -- leaves ``--set=100%``: a different argument.
        self.assertEqual(
            apps_module.exec_argv("app --set=100%%f"),
            ["app", "--set=100%f"],
        )

    def test_a_quoted_argument_with_spaces_survives(self) -> None:
        self.assertEqual(
            apps_module.exec_argv('app --title "two words" %U'),
            ["app", "--title", "two words"],
        )

    def test_unknown_and_trailing_percents_are_left_alone(self) -> None:
        self.assertEqual(apps_module.exec_argv("app --dpi 100%"), ["app", "--dpi", "100%"])
        self.assertEqual(apps_module.exec_argv("app %z"), ["app", "%z"])


class LaunchTests(unittest.TestCase):
    def test_launch_is_detached_and_strips_the_field_codes(self) -> None:
        app = App(id="calc", name="Calculator", exec_line="gnome-calculator %U")
        with mock.patch.object(apps_module.subprocess, "Popen") as popen:
            self.assertIsNone(apps_module.launch(app))
        self.assertEqual(popen.call_args.args[0], ["gnome-calculator"])
        options = popen.call_args.kwargs
        self.assertTrue(options["start_new_session"])
        self.assertIs(options["stdin"], subprocess.DEVNULL)

    def test_an_entry_with_no_exec_line_is_an_error_not_a_silent_no_op(self) -> None:
        with self.assertRaises(ValueError):
            apps_module.launch(App(id="broken", name="Broken"))


class AppShapeTests(unittest.TestCase):
    def test_an_app_is_frozen(self) -> None:
        app = App(id="x", name="X")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            app.name = "Y"


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


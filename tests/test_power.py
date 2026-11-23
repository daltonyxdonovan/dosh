"""The power modal: what each square runs, and what it says when it cannot.

No display here, deliberately -- the same rule the drawer and the lock screen tests
follow.  The surface needs a compositor; the part that decides whether a square does
what it says is three lookups and one string, and those are pure functions
(``command_for``, ``command_line``, ``failure_message``).

The seam that matters most is the CLI one: the port opens this modal by running
``dosh power`` from pu-screen's hold handler, so the command name and the subcommand
have to agree or the button is dead in the only way that is hard to see -- a hold
that does nothing at all.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from dosh import cli, power


class ActionsTests(unittest.TestCase):
    """The three squares the owner named, in the order the owner named them."""

    def test_the_three_actions_are_reboot_poweroff_bootloader(self) -> None:
        self.assertEqual(power.ACTIONS, ("reboot", "poweroff", "bootloader"))

    def test_every_action_has_a_label_and_an_icon(self) -> None:
        for action in power.ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(power.LABELS[action])
                self.assertTrue(power.ICONS[action])

    def test_the_labels_say_what_the_owner_said(self) -> None:
        self.assertEqual(power.LABELS[power.REBOOT], "Reboot")
        self.assertEqual(power.LABELS[power.POWEROFF], "Power off")
        self.assertEqual(power.LABELS[power.BOOTLOADER], "Bootloader")

    def test_reboot_runs_systemctl_reboot(self) -> None:
        self.assertEqual(power.command_for(power.REBOOT), ["systemctl", "reboot"])

    def test_poweroff_runs_systemctl_poweroff(self) -> None:
        self.assertEqual(power.command_for(power.POWEROFF), ["systemctl", "poweroff"])

    def test_no_square_goes_through_a_shell(self) -> None:
        # A list, not a string: nothing in this module may be reinterpreted by sh.
        for action in power.ACTIONS:
            with self.subTest(action=action):
                argv = power.command_for(action)
                self.assertIsInstance(argv, list)
                for part in argv:
                    self.assertNotIn(";", part)
                    self.assertNotIn("|", part)

    def test_an_unknown_action_is_an_error(self) -> None:
        with self.assertRaises(KeyError):
            power.command_for("halt")


class BootloaderCommandTests(unittest.TestCase):
    """The bootloader square is the port's, not a guess, and it is overridable."""

    def setUp(self) -> None:
        self.clean = dict(os.environ)
        os.environ.pop(power.BOOTLOADER_ENV, None)
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        os.environ.clear()
        os.environ.update(self.clean)

    def test_the_default_is_the_ports_own_helper(self) -> None:
        self.assertEqual(power.command_for(power.BOOTLOADER), [power.BOOTLOADER_COMMAND])

    def test_the_environment_can_name_another_helper(self) -> None:
        with mock.patch.dict(os.environ, {power.BOOTLOADER_ENV: "/opt/pu/bl"}):
            self.assertEqual(power.command_for(power.BOOTLOADER), ["/opt/pu/bl"])

    def test_a_multi_word_override_is_split_not_shelled(self) -> None:
        with mock.patch.dict(os.environ, {power.BOOTLOADER_ENV: "/opt/pu/bl --arm"}):
            self.assertEqual(power.command_for(power.BOOTLOADER), ["/opt/pu/bl", "--arm"])

    def test_blank_override_is_ignored(self) -> None:
        with mock.patch.dict(os.environ, {power.BOOTLOADER_ENV: "   "}):
            self.assertEqual(
                power.command_for(power.BOOTLOADER), [power.BOOTLOADER_COMMAND]
            )


class CommandLineTests(unittest.TestCase):
    def test_it_reads_as_the_command_a_human_would_type(self) -> None:
        self.assertEqual(power.command_line(power.REBOOT), "systemctl reboot")

    def test_a_part_with_a_space_is_quoted_on_the_way_out(self) -> None:
        # shlex.quote, so the line in the log and in the tooltip can be pasted into a
        # shell and mean the same thing.
        with mock.patch.object(power, "command_for", return_value=["/o dd/bl", "--arm"]):
            self.assertEqual(power.command_line(power.REBOOT), "'/o dd/bl' --arm")

    def test_a_spaced_path_must_be_quoted_inside_the_variable(self) -> None:
        # The variable is a *command line*, not a path: shlex.split sees `/o dd/bl` as
        # two words.  That is the documented contract, so it is pinned here rather than
        # left as a surprise for whoever sets it.
        with mock.patch.dict(os.environ, {power.BOOTLOADER_ENV: "/o dd/bl"}):
            self.assertEqual(power.command_for(power.BOOTLOADER), ["/o", "dd/bl"])
        with mock.patch.dict(os.environ, {power.BOOTLOADER_ENV: "'/o dd/bl'"}):
            self.assertEqual(power.command_for(power.BOOTLOADER), ["/o dd/bl"])


class FailureMessageTests(unittest.TestCase):
    """A square that fails must say so, and say why.  This is the bootloader's job."""

    def test_a_systemd_failure_names_the_command_and_the_reason(self) -> None:
        message = power.failure_message(power.REBOOT, 1, "Job for reboot failed")
        self.assertIn("systemctl reboot", message)
        self.assertIn("Job for reboot failed", message)

    def test_only_the_first_line_of_a_long_stderr_is_used(self) -> None:
        # It is drawn on a phone, in a card: a wall of text is not a message.
        message = power.failure_message(power.POWEROFF, 1, "first\nsecond\nthird")
        self.assertIn("first", message)
        self.assertNotIn("second", message)

    def test_an_empty_detail_is_not_an_empty_message(self) -> None:
        message = power.failure_message(power.REBOOT, 1, "")
        self.assertIn("no output", message)

    def test_the_bootloader_names_the_permission_wall(self) -> None:
        message = power.failure_message(
            power.BOOTLOADER,
            1,
            "dd: failed to open '/dev/disk/by-partlabel/misc': Permission denied",
        )
        self.assertIn("Permission denied", message)
        # ...and the reason, not just the symptom.
        self.assertIn("root", message.lower())
        self.assertIn("docs/FASTBOOT.md", message)

    def test_a_missing_helper_says_which_command_and_which_variable(self) -> None:
        message = power.failure_message(power.BOOTLOADER, 127, "No such file or directory")
        self.assertIn(power.BOOTLOADER_COMMAND, message)
        self.assertIn(power.BOOTLOADER_ENV, message)

    def test_the_messages_are_ascii(self) -> None:
        for code in (1, 127):
            with self.subTest(code=code):
                for action in power.ACTIONS:
                    # encode() raises if the message is not ASCII, which is a house
                    # rule: this phone's fonts are missing the fancy glyphs.
                    power.failure_message(action, code, "boom").encode("ascii")


class CliTests(unittest.TestCase):
    """The seam pu-screen uses: it runs `dosh power`."""

    def test_power_is_a_subcommand_of_the_cli(self) -> None:
        parser = cli.build_parser()
        choices = set(parser._subparsers._group_actions[0].choices)  # noqa: SLF001
        self.assertIn("power", choices)

    def test_the_subcommand_has_a_handler(self) -> None:
        args = cli.build_parser().parse_args(["power"])
        self.assertEqual(args.command, "power")
        self.assertTrue(callable(getattr(args, "handler", None)))

    def test_the_handler_calls_the_modals_main(self) -> None:
        with mock.patch.object(power, "main", return_value=0) as modal:
            code = cli.main(["power"])
        self.assertEqual(code, 0)
        modal.assert_called_once()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

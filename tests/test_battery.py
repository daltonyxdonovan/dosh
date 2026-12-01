"""battery.py: the reading, the drawing, and the animation's own arithmetic.

No battery and no display are needed -- ``read`` takes a root and the sysfs files are
written into a scratch tree, exactly as ``test_device`` fakes the backlight.  The
animation is exercised through :class:`dosh.battery.Animator`, which is why the tick
logic was kept out of the ``sleep`` loop: a stream can be stepped by hand.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import battery, palette, stream


class SupplyTree:
    """A fake ``/sys/class/power_supply`` with one battery and one adapter."""

    def __init__(self, *, capacity=76, status="Charging", online=True):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.battery = self.root / "BAT0"
        self.battery.mkdir()
        (self.battery / "type").write_text("Battery\n")
        (self.battery / "capacity").write_text("{0}\n".format(capacity))
        (self.battery / "status").write_text("{0}\n".format(status))
        self.adapter = self.root / "AC"
        self.adapter.mkdir()
        (self.adapter / "type").write_text("Mains\n")
        (self.adapter / "online").write_text("1\n" if online else "0\n")

    def set(self, *, capacity=None, status=None, online=None):
        if capacity is not None:
            (self.battery / "capacity").write_text("{0}\n".format(capacity))
        if status is not None:
            (self.battery / "status").write_text("{0}\n".format(status))
        if online is not None:
            (self.adapter / "online").write_text("1\n" if online else "0\n")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._tmp.cleanup()


class ReadTests(unittest.TestCase):
    def test_a_missing_tree_is_absent_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            reading = battery.read(empty)
        self.assertFalse(reading.present)
        self.assertIsNone(reading.capacity)

    def test_it_reads_capacity_and_status(self) -> None:
        with SupplyTree(capacity=42, status="Discharging", online=False) as tree:
            reading = battery.read(str(tree.root))
        self.assertTrue(reading.present)
        self.assertEqual(reading.capacity, 42)
        self.assertEqual(reading.status, "discharging")
        self.assertFalse(reading.on_ac)

    def test_capacity_is_clamped(self) -> None:
        with SupplyTree(capacity=250) as tree:
            self.assertEqual(battery.read(str(tree.root)).capacity, 100)

    def test_the_adapter_is_seen(self) -> None:
        with SupplyTree(online=True) as tree:
            self.assertTrue(battery.read(str(tree.root)).on_ac)
        with SupplyTree(online=False) as tree:
            self.assertFalse(battery.read(str(tree.root)).on_ac)

    def test_the_environment_can_point_elsewhere(self) -> None:
        with SupplyTree(capacity=33) as tree:
            with mock.patch.dict("os.environ", {battery.SUPPLY_ENV: str(tree.root)}):
                self.assertEqual(battery.read().capacity, 33)


class StateTests(unittest.TestCase):
    def state(self, *, status="", on_ac=False, present=True, capacity=50) -> str:
        reading = battery.Reading(present=present, capacity=capacity, status=status, on_ac=on_ac)
        return battery.state_of(reading)

    def test_no_battery_is_unknown(self) -> None:
        self.assertEqual(self.state(present=False), battery.UNKNOWN)

    def test_the_specific_statuses_win(self) -> None:
        self.assertEqual(self.state(status="charging"), battery.CHARGING)
        self.assertEqual(self.state(status="discharging"), battery.DISCHARGING)
        self.assertEqual(self.state(status="full", on_ac=True), battery.FULL)

    def test_not_charging_is_plugged_only_when_a_cable_is_in(self) -> None:
        self.assertEqual(self.state(status="not charging", on_ac=True), battery.PLUGGED)
        self.assertEqual(self.state(status="not charging", on_ac=False), battery.DISCHARGING)

    def test_an_unknown_status_follows_the_adapter(self) -> None:
        self.assertEqual(self.state(status="", on_ac=True), battery.CHARGING)
        self.assertEqual(self.state(status="unknowable", on_ac=False), battery.DISCHARGING)


class GaugeTests(unittest.TestCase):
    """The picture itself: cells for most fonts, an icon ladder for a patched one."""

    def test_cells_fill_from_the_left(self) -> None:
        # The empties are *outlined* (U+25AF), which is what makes five of them read as a
        # gauge rather than as a bar of one colour.
        self.assertEqual(
            battery.gauge(battery.BY_NAME["cells"], filled=3),
            "\u25ae\u25ae\u25ae\u25af\u25af",
        )

    def test_ascii_keeps_its_brackets(self) -> None:
        # Cells say "battery" on their own; hashes need the outline to say it for them.
        self.assertEqual(battery.gauge(battery.ASCII_TIER, filled=2), "[##---]")

    def test_the_ladder_has_a_rung_per_step(self) -> None:
        nerd = battery.BY_NAME["nerd"]
        rungs = [battery.gauge(nerd, filled=count) for count in range(6)]
        self.assertEqual(rungs, list(nerd.ladder) + [nerd.ladder[-1]])

    def test_the_ladder_survives_a_nonsense_count(self) -> None:
        nerd = battery.BY_NAME["nerd"]
        self.assertEqual(battery.gauge(nerd, filled=-5), nerd.ladder[0])
        self.assertEqual(battery.gauge(nerd, filled=99), nerd.ladder[-1])


class TextTests(unittest.TestCase):
    """``text`` is the *plain* form, and it takes its tier explicitly -- which is the only
    way these can be stated: the tier in force is a fact about the machine, by design."""

    CELLS = "\u25ae"
    EMPTY = "\u25af"

    def text(self, reading, **kwargs) -> str:
        kwargs.setdefault("tier", battery.BY_NAME["cells"])
        return battery.text(reading, **kwargs)

    def test_a_discharging_gauge_is_the_honest_fraction(self) -> None:
        reading = battery.Reading(True, 60, "discharging", False)
        self.assertEqual(self.text(reading), "{0} 60%".format(self.CELLS * 3 + self.EMPTY * 2))

    def test_a_low_battery_still_draws_one_cell(self) -> None:
        # 6% of five cells rounds to nothing; an empty gauge reads as dead, and a dead
        # battery is not one that is still holding a charge.
        reading = battery.Reading(True, 6, "discharging", False)
        self.assertEqual(self.text(reading), "{0} 6%".format(self.CELLS + self.EMPTY * 4))

    def test_zero_is_empty(self) -> None:
        reading = battery.Reading(True, 0, "discharging", False)
        self.assertEqual(self.text(reading), "{0} 0%".format(self.EMPTY * 5))

    def test_charging_walks_the_frames(self) -> None:
        reading = battery.Reading(True, 50, "charging", True)
        filled = [
            self.text(reading, frame=frame).count(self.CELLS)
            for frame in range(len(battery.CHARGE_FRAMES))
        ]
        self.assertEqual(filled, list(battery.CHARGE_FRAMES))
        # ...and it starts and ends near empty, so the loop has no seam.
        self.assertEqual(filled[0], 1)
        self.assertEqual(filled[-1], battery.CHARGE_FRAMES[-1])

    def test_the_ascii_tier_is_plain_characters_only(self) -> None:
        reading = battery.Reading(True, 60, "discharging", False)
        plain = battery.text(reading, tier=battery.ASCII_TIER)
        self.assertEqual(plain, "[###--] 60%")
        for glyph in (self.CELLS, self.EMPTY, "\u2588"):
            self.assertNotIn(glyph, plain)

    def test_the_nerd_tier_says_charging_with_a_bolt(self) -> None:
        nerd = battery.BY_NAME["nerd"]
        charging = battery.Reading(True, 50, "charging", True)
        self.assertTrue(battery.text(charging, tier=nerd).startswith(nerd.bolt))
        still = battery.Reading(True, 50, "discharging", False)
        self.assertFalse(battery.text(still, tier=nerd).startswith(nerd.bolt))

    def test_no_battery_is_no_text(self) -> None:
        self.assertEqual(self.text(battery.Reading(present=False)), "")

    def test_missing_capacity_is_the_gauge_alone(self) -> None:
        reading = battery.Reading(True, None, "charging", True)
        self.assertNotIn("%", self.text(reading))


class ClassTests(unittest.TestCase):
    def classes(self, reading, **kwargs):
        return battery.classes(reading, **kwargs)

    def test_warning_only_while_discharging(self) -> None:
        low = battery.Reading(True, 15, "discharging", False)
        charging_low = battery.Reading(True, 15, "charging", True)
        self.assertIn("warning", self.classes(low))
        self.assertNotIn("warning", self.classes(charging_low))

    def test_critical_blinks_between_two_classes(self) -> None:
        dead = battery.Reading(True, 5, "discharging", False)
        self.assertIn("critical", self.classes(dead, frame=0))
        self.assertIn("blink0", self.classes(dead, frame=0))
        self.assertIn("blink1", self.classes(dead, frame=1))

    def test_a_charging_battery_is_never_critical(self) -> None:
        # 4% on a cable is being fixed, not dying.
        self.assertNotIn("critical", self.classes(battery.Reading(True, 4, "charging", True)))

    def test_the_flash_class_is_passed_through(self) -> None:
        reading = battery.Reading(True, 50, "charging", True)
        self.assertIn("plug", self.classes(reading, flash="plug"))


class PayloadTests(unittest.TestCase):
    def test_render_is_one_line_of_parseable_json(self) -> None:
        reading = battery.Reading(True, 76, "charging", True)
        line = battery.render(reading, frame=2)
        self.assertNotIn("\n", line)
        document = json.loads(line)
        self.assertEqual(document["percentage"], 76)
        self.assertIn("charging", document["class"])
        self.assertIn("%", document["text"])

    def test_the_first_line_carries_the_class(self) -> None:
        # Waybar only picks up classes from output that carries them; the module's
        # very first line must still name its state or the colour never appears.
        animator = battery.Animator(ascii_only=False)
        document = json.loads(animator.step(battery.Reading(True, 76, "charging", True)))
        self.assertTrue(document["class"])

    def test_no_battery_is_an_empty_readout(self) -> None:
        document = json.loads(battery.render(battery.Reading(present=False)))
        self.assertEqual(document["text"], "")
        self.assertEqual(document["percentage"], 0)
        self.assertEqual(document["tooltip"], "No battery")



class AnimatorTests(unittest.TestCase):
    def test_it_reports_the_current_line_every_tick(self) -> None:
        # The Animator says what the module should *say*; whether to send it is
        # dosh.stream's job, and the change-and-heartbeat rules are tested there.
        animator = battery.Animator(ascii_only=False)
        still = battery.Reading(True, 80, "discharging", False)
        first = animator.step(still)
        self.assertIsInstance(first, str)
        self.assertEqual(animator.step(still), first)  # a still battery says the same

    def test_the_frame_advances_only_while_something_is_animating(self) -> None:
        animator = battery.Animator(ascii_only=False)
        charging = battery.Reading(True, 50, "charging", True)
        self.assertNotEqual(animator.step(charging), animator.step(charging))
        # A discharging battery at a healthy level is still: the same line twice.
        still = battery.Reading(True, 80, "discharging", False)
        animator.step(still)
        self.assertEqual(animator.step(still), animator.step(still))

    def test_charging_keeps_moving(self) -> None:
        animator = battery.Animator(ascii_only=False)
        charging = battery.Reading(True, 50, "charging", True)
        lines = [animator.step(charging) for _ in range(6)]
        self.assertTrue(all(line is not None for line in lines))
        self.assertGreater(len(set(lines)), 1)

    def test_plugging_in_flashes_once(self) -> None:
        animator = battery.Animator(ascii_only=False)
        animator.step(battery.Reading(True, 50, "discharging", False))
        first_plugged = json.loads(animator.step(battery.Reading(True, 50, "charging", True)))
        second = json.loads(animator.step(battery.Reading(True, 50, "charging", True)))
        self.assertIn(battery.FLASH_PLUG, first_plugged["class"])
        self.assertNotIn(battery.FLASH_PLUG, second["class"])

    def test_unplugging_flashes_once(self) -> None:
        animator = battery.Animator(ascii_only=False)
        animator.step(battery.Reading(True, 50, "charging", True))
        first = json.loads(animator.step(battery.Reading(True, 50, "discharging", False)))
        self.assertIn(battery.FLASH_UNPLUG, first["class"])

    def test_charging_to_full_does_not_flash(self) -> None:
        # Both mean "a cable is in": the state changed, but the owner did nothing.
        animator = battery.Animator(ascii_only=False)
        animator.step(battery.Reading(True, 99, "charging", True))
        later = json.loads(animator.step(battery.Reading(True, 100, "full", True)))
        self.assertNotIn(battery.FLASH_PLUG, later["class"])
        self.assertNotIn(battery.FLASH_UNPLUG, later["class"])

    def test_critical_keeps_blinking(self) -> None:
        animator = battery.Animator(ascii_only=False)
        dead = battery.Reading(True, 4, "discharging", False)
        lines = [animator.step(dead) for _ in range(4)]
        self.assertTrue(all(line is not None for line in lines))
        self.assertGreater(len(set(lines)), 1)


class AsciiModeTests(unittest.TestCase):
    def test_the_environment_word_switches_the_glyphs(self) -> None:
        with mock.patch.dict("os.environ", {"DOSH_BAR_ASCII": "1"}):
            self.assertTrue(battery.ascii_mode())
        with mock.patch.dict("os.environ", {"DOSH_BAR_ASCII": "0"}):
            self.assertFalse(battery.ascii_mode())

    def test_text_honours_the_environment_when_it_is_not_told_otherwise(self) -> None:
        # `ascii_only=None` is the path the module actually runs on, so the env has to
        # reach it -- a previous version lost the return statement off this function and
        # every test still passed, because nothing asked for the environment at all.
        reading = battery.Reading(True, 60, "discharging", False)
        with mock.patch.dict("os.environ", {battery.PLAIN_ENV: "1"}):
            self.assertEqual(battery.text(reading), "[###--] 60%")

    def test_ascii_mode_no_longer_forces_the_bracket_bar(self) -> None:
        # It used to, and that is the reading of the flag this fixes: DOSH_BAR_ASCII exists
        # because the fonts have no *Nerd Font* glyphs, and the cells are not Nerd Font
        # glyphs -- so the ladder goes, and the gauge stays.
        reading = battery.Reading(True, 60, "discharging", False)
        with mock.patch.dict("os.environ", {"DOSH_BAR_ASCII": "1"}):
            text = battery.text(reading)
        self.assertNotIn(battery.BY_NAME["nerd"].ladder[-1], text)


class SummaryTests(unittest.TestCase):
    def test_it_is_one_human_line(self) -> None:
        reading = battery.Reading(True, 76, "charging", True)
        self.assertEqual(battery.summary(reading), "76%  charging")
        self.assertEqual(battery.summary(battery.Reading(present=False)), "no battery")


class WatchTests(unittest.TestCase):
    def test_a_broken_pipe_ends_the_loop(self) -> None:
        class Angry:
            def write(self, _text):
                raise BrokenPipeError()

            def flush(self):  # pragma: no cover - not reached
                pass

        # The real loop would install SIGINT/SIGTERM handlers, and the broken-pipe
        # guard points fd 1 at /dev/null; neither belongs in a unit test.
        with SupplyTree(capacity=50, status="Charging") as tree:
            with mock.patch.object(stream, "silence_stdout"), mock.patch("signal.signal"):
                code = battery.watch(
                    root=str(tree.root), poll_ms=1, ascii_only=False, stdout=Angry()
                )
        self.assertEqual(code, 0)


class FakeFontconfig:
    """A fontconfig that says whatever a test tells it to."""

    def __init__(self, *, nerd: bool = False, glyphs=()) -> None:
        self.nerd = nerd
        self.glyphs = set(glyphs)
        self.calls = []

    def __call__(self, argv, timeout=None, **_kwargs):
        self.calls.append(list(argv))
        if argv[1] == ":family":
            out = "FiraCode Nerd Font\n" if self.nerd else "Ubuntu\n"
        else:
            code = int(argv[1].split("=", 1)[1], 16)
            out = "DejaVu Sans\n" if code in self.glyphs else ""
        return subprocess.CompletedProcess(list(argv), 0, out, "")


class TierProbeTests(unittest.TestCase):
    """Which glyphs are used is *asked of the machine*, not assumed: a missing glyph is a
    tofu box, and that is the one thing a shell must never show."""

    def test_a_nerd_font_wins(self) -> None:
        self.assertEqual(battery.probe_tier(run=FakeFontconfig(nerd=True)).name, "nerd")

    def test_no_patched_glyphs_skips_the_ladder_but_still_probes_the_drawn_ones(self) -> None:
        # This is what DOSH_BAR_ASCII=1 means for the battery: the flag exists because the
        # fonts have no *Nerd Font* glyphs, and cells are not Nerd Font glyphs.
        fake = FakeFontconfig(nerd=True, glyphs={0x25AE})
        self.assertEqual(battery.probe_tier(run=fake, patched=False).name, "cells")
        self.assertEqual(battery.probe_tier(run=fake).name, "nerd")

    def test_cells_beat_blocks(self) -> None:
        fake = FakeFontconfig(glyphs={0x25AE, 0x2588})
        self.assertEqual(battery.probe_tier(run=fake).name, "cells")

    def test_blocks_when_the_cells_are_missing(self) -> None:
        self.assertEqual(battery.probe_tier(run=FakeFontconfig(glyphs={0x2588})).name, "blocks")

    def test_ascii_when_nothing_else_can_be_drawn(self) -> None:
        self.assertIs(battery.probe_tier(run=FakeFontconfig()), battery.ASCII_TIER)

    def test_it_asks_about_the_codepoints_the_tiers_draw_with(self) -> None:
        fake = FakeFontconfig(glyphs={0x25AE})
        battery.probe_tier(run=fake)
        asked = [call[1] for call in fake.calls if call[1] != ":family"]
        self.assertEqual(asked, [":charset=25ae"])

    def test_dosh_bar_ascii_drops_the_ladder_but_not_the_drawn_tiers(self) -> None:
        fake = FakeFontconfig(nerd=True, glyphs={0x25AE})
        self.assertEqual(battery.font_tier(ascii_only=True, run=fake).name, "cells")

    def test_dosh_bar_plain_demands_the_floor(self) -> None:
        with mock.patch.dict("os.environ", {battery.PLAIN_ENV: "1"}):
            self.assertIs(battery.font_tier(), battery.ASCII_TIER)


class ColourTests(unittest.TestCase):
    """The colours are palette *names*, so the palette stays the only place one lives."""

    def test_charging_is_the_accent(self) -> None:
        self.assertEqual(
            battery.fill_colour(battery.Reading(True, 50, "charging", True)), "orange"
        )

    def test_warning_is_the_soft_accent_and_critical_blinks(self) -> None:
        low = battery.Reading(True, 15, "discharging", False)
        self.assertEqual(battery.fill_colour(low), "orange_soft")
        dead = battery.Reading(True, 5, "discharging", False)
        self.assertNotEqual(
            battery.fill_colour(dead, frame=0), battery.fill_colour(dead, frame=1)
        )

    def test_a_charging_battery_is_never_alarmed(self) -> None:
        # 4% on a cable is being fixed, not dying.
        self.assertEqual(
            battery.fill_colour(battery.Reading(True, 4, "charging", True)), "orange"
        )


class MarkupTests(unittest.TestCase):
    """The gauge is two colours, which is the whole reason this is markup and not CSS."""

    def markup(self, reading, **kwargs) -> str:
        kwargs.setdefault("tier", battery.BY_NAME["cells"])
        return battery.markup(reading, **kwargs)

    def test_the_filled_and_the_empty_halves_are_two_colours(self) -> None:
        text = self.markup(battery.Reading(True, 60, "discharging", False))
        self.assertIn(palette.color("fg"), text)
        self.assertIn(palette.color("fg_faint"), text)

    def test_the_number_is_the_third_colour(self) -> None:
        text = self.markup(battery.Reading(True, 60, "discharging", False))
        self.assertIn(palette.color("fg_dim"), text)

    def test_the_colours_follow_the_scheme(self) -> None:
        text = self.markup(battery.Reading(True, 60, "discharging", False), scheme="light")
        self.assertIn(palette.color("fg", scheme="light"), text)
        self.assertNotIn(palette.color("fg", scheme="dark"), text)

    def test_a_nerd_tier_glyph_is_one_colour_and_needs_no_empty_half(self) -> None:
        nerd = battery.BY_NAME["nerd"]
        text = self.markup(battery.Reading(True, 50, "charging", True), tier=nerd)
        self.assertIn(nerd.bolt, text)
        self.assertNotIn("\u25af", text)

    def test_no_battery_is_no_markup(self) -> None:
        self.assertEqual(self.markup(battery.Reading(present=False)), "")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()



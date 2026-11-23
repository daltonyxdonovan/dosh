"""Live network traffic: the numbers behind the homescreen's traffic tile.

The real tree is faked under a temporary directory.  Sysfs is empty in a
container, different on every machine, and its counters move between two reads,
so a test against the real thing could only ever be flaky; the ``net_dir``
keyword (and ``$DOSH_NET_DIR``) is the seam that keeps this hermetic.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dosh import traffic


def write_counter(root: Path, name: str, *, rx: int = 0, tx: int = 0) -> None:
    """Give ``name`` the two files the kernel would."""
    stats = root / name / "statistics"
    stats.mkdir(parents=True, exist_ok=True)
    (stats / "rx_bytes").write_text("{0}\n".format(rx), encoding="ascii")
    (stats / "tx_bytes").write_text("{0}\n".format(tx), encoding="ascii")


class NetTreeTestCase(unittest.TestCase):
    """One fake ``/sys/class/net`` per test."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="dosh-net-")
        self.root = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()


class InterfacesTests(NetTreeTestCase):
    def test_loopback_is_excluded(self) -> None:
        for name in ("lo", "usb0", "wlp1s0"):
            (self.root / name).mkdir()
        self.assertEqual(traffic.interfaces(net_dir=str(self.root)), ["usb0", "wlp1s0"])

    def test_the_list_is_sorted(self) -> None:
        for name in ("wlp1s0", "usb0"):
            (self.root / name).mkdir()
        self.assertEqual(traffic.interfaces(net_dir=str(self.root)), ["usb0", "wlp1s0"])

    def test_a_missing_directory_is_empty_not_an_error(self) -> None:
        self.assertEqual(traffic.interfaces(net_dir=str(self.root / "nope")), [])

    def test_the_environment_variable_is_the_other_seam(self) -> None:
        write_counter(self.root, "usb0", rx=1, tx=2)
        with mock.patch.dict(os.environ, {"DOSH_NET_DIR": str(self.root)}):
            self.assertEqual(traffic.interfaces(), ["usb0"])
            self.assertEqual(traffic.counters().rx_bytes, 1)

    def test_the_keyword_beats_the_environment(self) -> None:
        write_counter(self.root, "usb0", rx=7, tx=0)
        with mock.patch.dict(os.environ, {"DOSH_NET_DIR": "/nowhere-at-all"}):
            self.assertEqual(traffic.counters(net_dir=str(self.root)).rx_bytes, 7)


class CountersTests(NetTreeTestCase):
    def test_totals_sum_every_interface(self) -> None:
        write_counter(self.root, "usb0", rx=100, tx=200)
        write_counter(self.root, "wlp1s0", rx=1000, tx=2000)
        self.assertEqual(
            traffic.counters(net_dir=str(self.root)),
            traffic.Counters(rx_bytes=1100, tx_bytes=2200),
        )

    def test_loopback_traffic_is_not_counted(self) -> None:
        write_counter(self.root, "lo", rx=999, tx=999)
        write_counter(self.root, "usb0", rx=1, tx=1)
        self.assertEqual(
            traffic.counters(net_dir=str(self.root)),
            traffic.Counters(rx_bytes=1, tx_bytes=1),
        )

    def test_an_interface_that_vanishes_mid_refresh_is_skipped(self) -> None:
        write_counter(self.root, "usb0", rx=10, tx=20)
        # Listed when we ask, gone when we read -- the cable-pull race, pinned
        # by naming an interface that was never on disk.
        with mock.patch.object(traffic, "interfaces", return_value=["usb0", "vanished"]):
            totals = traffic.counters(net_dir=str(self.root))
        self.assertEqual(totals, traffic.Counters(rx_bytes=10, tx_bytes=20))

    def test_a_file_caught_mid_write_does_not_break_the_total(self) -> None:
        write_counter(self.root, "usb0", rx=10, tx=20)
        stats = self.root / "wlp1s0" / "statistics"
        stats.mkdir(parents=True)
        (stats / "rx_bytes").write_text("", encoding="ascii")  # nothing written yet
        (stats / "tx_bytes").write_text("500\n", encoding="ascii")
        self.assertEqual(
            traffic.counters(net_dir=str(self.root)),
            traffic.Counters(rx_bytes=10, tx_bytes=520),
        )

    def test_a_counter_that_is_not_a_number_is_skipped_not_fatal(self) -> None:
        write_counter(self.root, "usb0", rx=10, tx=20)
        stats = self.root / "wlp1s0" / "statistics"
        stats.mkdir(parents=True)
        (stats / "rx_bytes").write_text("n/a\n", encoding="ascii")
        (stats / "tx_bytes").write_text("30\n", encoding="ascii")
        self.assertEqual(
            traffic.counters(net_dir=str(self.root)),
            traffic.Counters(rx_bytes=10, tx_bytes=50),
        )

    def test_totals_stay_exact_above_the_float_range(self) -> None:
        # 2**53 is where float() stops counting by ones, so two counters that
        # cross it would lose a byte if the total ever saw a float.
        write_counter(self.root, "usb0", rx=2 ** 53, tx=0)
        write_counter(self.root, "wlp1s0", rx=1, tx=0)
        self.assertEqual(traffic.counters(net_dir=str(self.root)).rx_bytes, 2 ** 53 + 1)

    def test_an_empty_net_directory_is_zero_not_an_error(self) -> None:
        self.assertEqual(
            traffic.counters(net_dir=str(self.root)),
            traffic.Counters(rx_bytes=0, tx_bytes=0),
        )


class HumanTests(unittest.TestCase):
    def test_bytes_have_no_decimal(self) -> None:
        self.assertEqual(traffic.human(0), "0 B")
        self.assertEqual(traffic.human(812), "812 B")
        self.assertEqual(traffic.human(1023), "1023 B")

    def test_a_kilobyte_steps_up(self) -> None:
        self.assertEqual(traffic.human(1024), "1.0 KB")

    def test_one_decimal_above_kilobytes(self) -> None:
        self.assertEqual(traffic.human(12697), "12.4 KB")  # 12.4 KB
        self.assertEqual(traffic.human(3879731), "3.7 MB")  # 3.7 MB

    def test_gigabytes(self) -> None:
        self.assertEqual(traffic.human(1288490188), "1.2 GB")  # 1.2 GB

    def test_a_number_that_would_be_four_digits_moves_up_a_unit(self) -> None:
        # 1023.9 MB would be four digits and a point on a 150px label; the same
        # traffic is 1.0 GB.  Both spellings of the same value must agree.
        self.assertEqual(traffic.human(1073636966), "1.0 GB")  # 1023.9 MB
        self.assertEqual(traffic.human(1024 ** 3 - 1), "1.0 GB")

    def test_a_multi_gigabyte_counter(self) -> None:
        self.assertEqual(traffic.human(5 * 1024 ** 3 + 512 * 1024 ** 2), "5.5 GB")

    def test_the_label_stays_narrow(self) -> None:
        # GB is the ceiling, so the widest realistic label is 999.0 GB; a
        # phone's since-boot counters do not reach the next decade.
        sizes = (0, 1, 512, 1023, 1024, 12697, 1024 ** 2, 1024 ** 3, 999 * 1024 ** 3)
        for size in sizes:
            with self.subTest(size=size):
                self.assertLessEqual(len(traffic.human(size)), 8)

    def test_half_a_tenth_rounds_up_without_a_float(self) -> None:
        # Exactly 1.25 GB is 12.5 tenths.  Integer arithmetic rounds half up to
        # 1.3; a float through "{:.1f}" rounds half to even and would say 1.2.
        self.assertEqual(traffic.human(1342177280), "1.3 GB")

    def test_a_huge_unsigned_counter_keeps_its_magnitude(self) -> None:
        # The largest unsigned 64-bit counter is about 2**34 GB; the digits are
        # exact because nothing on the way went through float().
        self.assertEqual(traffic.human(2 ** 64 - 1), "17179869184.0 GB")


class SummaryTests(NetTreeTestCase):
    def test_the_line_is_tx_then_rx(self) -> None:
        write_counter(self.root, "usb0", rx=12697, tx=3879731)
        self.assertEqual(traffic.summary(net_dir=str(self.root)), "TX 3.7MB RX 12KB")

    def test_it_sums_the_live_links(self) -> None:
        write_counter(self.root, "usb0", rx=1024, tx=1024)
        write_counter(self.root, "wlp1s0", rx=1024, tx=1024)
        self.assertEqual(traffic.summary(net_dir=str(self.root)), "TX 2.0KB RX 2.0KB")

    def test_it_is_ascii_and_fits_a_half_tile(self) -> None:
        # No arrows and no middle dot: the phone's fonts turn a missing glyph
        # into a box, which is the whole reason for DOSH_BAR_ASCII=1.  And the
        # line now shares a row with the Notifications tile, so anything wider
        # than LINE_COLUMNS is ellipsised -- which is what this pins.
        cases = (
            (999 * 1024 ** 3, 999 * 1024 ** 3),
            (108_700_000, 7_300_000),
            (812, 0),
            (1024, 1023),
            (0, 0),
        )
        for rx, tx in cases:
            with self.subTest(rx=rx, tx=tx):
                write_counter(self.root, "usb0", rx=rx, tx=tx)
                line = traffic.summary(net_dir=str(self.root))
                self.assertTrue(line.isascii())
                self.assertLessEqual(len(line), traffic.LINE_COLUMNS)

    def test_an_empty_tree_says_zero(self) -> None:
        self.assertEqual(traffic.summary(net_dir=str(self.root)), "TX 0B RX 0B")


class CompactHumanTests(unittest.TestCase):
    """The half-tile spelling: no space before the unit, no tenth it cannot pay for."""

    def test_bytes_have_no_decimal(self) -> None:
        self.assertEqual(traffic.human_compact(0), "0B")
        self.assertEqual(traffic.human_compact(812), "812B")
        self.assertEqual(traffic.human_compact(-5), "0B")

    def test_a_space_before_the_unit_is_the_one_thing_it_removes(self) -> None:
        self.assertEqual(traffic.human_compact(1024), "1.0KB")
        self.assertEqual(traffic.human(1024), "1.0 KB")

    def test_the_tenth_survives_below_ten_of_a_unit(self) -> None:
        self.assertEqual(traffic.human_compact(12697), "12KB")  # 12.4 KB
        self.assertEqual(traffic.human_compact(3879731), "3.7MB")

    def test_the_tenth_goes_at_ten_of_a_unit(self) -> None:
        # 108.7 MB spelled with its tenth is eight columns; the half tile cannot
        # pay for that, and "109MB" is five.
        self.assertEqual(traffic.human_compact(108 * 1024 ** 2 + 734003), "109MB")

    def test_it_still_moves_up_a_unit_when_the_number_would_be_four_digits(self) -> None:
        self.assertEqual(traffic.human_compact(1024 ** 3 - 1), "1.0GB")

    def test_no_realistic_figure_is_wider_than_five_columns(self) -> None:
        sizes = (0, 1, 512, 1023, 1024, 12697, 1024 ** 2, 999 * 1024 ** 2, 1024 ** 3)
        for size in sizes:
            with self.subTest(size=size):
                self.assertLessEqual(len(traffic.human_compact(size)), 5)

    def test_half_a_tenth_rounds_up_without_a_float(self) -> None:
        # 1342177280 bytes is 1.25 GB exactly; integer arithmetic rounds half up
        # to 1.3 where a float through "{:.1f}" would round half to even.
        self.assertEqual(traffic.human_compact(1342177280), "1.3GB")

    def test_the_astronomical_case_keeps_its_magnitude(self) -> None:
        # Not a phone's traffic, but the digits are exact because nothing on the
        # way went through float().
        self.assertEqual(traffic.human_compact(2 ** 64 - 1), "17179869184GB")


class NoCountersTests(unittest.TestCase):
    def test_the_tile_label_is_ascii_and_short(self) -> None:
        # The tile is half width now: this is the label that goes on it, and the
        # long explanation goes to the log instead.
        self.assertTrue(traffic.NO_COUNTERS.isascii())
        self.assertLessEqual(len(traffic.NO_COUNTERS), 12)


class UnavailableReasonTests(unittest.TestCase):
    def test_it_names_the_resolved_directory(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            with mock.patch.dict(os.environ, {"DOSH_NET_DIR": scratch}):
                self.assertIn(scratch, traffic.unavailable_reason())

    def test_it_is_ascii_and_says_what_to_do(self) -> None:
        with mock.patch.dict(os.environ, {"DOSH_NET_DIR": "/nowhere-at-all"}):
            reason = traffic.unavailable_reason()
        self.assertTrue(reason.isascii())
        self.assertIn("DOSH_NET_DIR", reason)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

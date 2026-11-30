"""gestures.py: the four movements, and the numbers they share.

No display, no compositor, no finger: every decision is a function of an offset and a
velocity, which is the whole reason the arithmetic was pulled out of the surfaces.
"""

from __future__ import annotations

import unittest

from dosh import gestures


class HomeTests(unittest.TestCase):
    def test_a_tap_is_not_a_swipe(self) -> None:
        self.assertFalse(gestures.should_go_home(0.0))

    def test_a_short_slow_drag_stays_put(self) -> None:
        self.assertFalse(gestures.should_go_home(-10.0, velocity=-50.0))

    def test_swiping_up_past_the_threshold_goes_home(self) -> None:
        self.assertTrue(gestures.should_go_home(-gestures.SWIPE_UP))
        self.assertTrue(gestures.should_go_home(-120.0))

    def test_a_short_flick_goes_home(self) -> None:
        self.assertTrue(gestures.should_go_home(-8.0, velocity=-2000.0))

    def test_dragging_down_does_not(self) -> None:
        self.assertFalse(gestures.should_go_home(40.0, velocity=1200.0))


class RecentsTests(unittest.TestCase):
    def test_a_long_pull_is_the_switcher(self) -> None:
        self.assertFalse(gestures.should_open_switcher(-gestures.SWIPE_UP))
        self.assertTrue(gestures.should_open_switcher(-gestures.SWITCH_UP))

    def test_the_two_thresholds_are_ordered(self) -> None:
        # Past SWIPE_UP is home; past SWITCH_UP is the switcher, and the switcher's is
        # the longer one -- so "keep going" is a real, distinguishable gesture.
        self.assertGreater(gestures.SWITCH_UP, gestures.SWIPE_UP)

    def test_a_hold_only_counts_after_a_swipe_up(self) -> None:
        self.assertTrue(gestures.held_after_swipe(-gestures.SWIPE_UP))
        self.assertTrue(gestures.held_after_swipe(-200.0))
        # A pause with no upward travel is not recents.
        self.assertFalse(gestures.held_after_swipe(-5.0))
        self.assertFalse(gestures.held_after_swipe(40.0))

    def test_the_hold_is_short_enough_to_be_the_same_gesture(self) -> None:
        self.assertGreater(gestures.HOLD_MS, 0)
        self.assertLess(gestures.HOLD_MS, 400)


class QuickSwitchTests(unittest.TestCase):
    def test_a_sideways_flick_either_way_switches(self) -> None:
        self.assertTrue(gestures.should_quick_switch(gestures.QUICK_SWITCH_TRAVEL))
        self.assertTrue(gestures.should_quick_switch(-gestures.QUICK_SWITCH_TRAVEL))

    def test_a_fast_short_flick_switches(self) -> None:
        self.assertTrue(gestures.should_quick_switch(5.0, velocity=-1500.0))

    def test_a_nudge_does_not(self) -> None:
        self.assertFalse(gestures.should_quick_switch(10.0))
        self.assertFalse(gestures.should_quick_switch(-10.0, velocity=100.0))

    def test_it_is_a_longer_gesture_than_home(self) -> None:
        # Otherwise every sloppy swipe up would quick-switch instead.
        self.assertGreater(gestures.QUICK_SWITCH_TRAVEL, gestures.SWIPE_UP)


class BackTests(unittest.TestCase):
    def test_inward_is_inward_from_either_edge(self) -> None:
        self.assertEqual(gestures.inward("left", 80.0), 80.0)
        self.assertEqual(gestures.inward("right", -80.0), 80.0)
        # ...and outward is not inward, from either.
        self.assertEqual(gestures.inward("left", -80.0), -80.0)
        self.assertEqual(gestures.inward("right", 80.0), -80.0)

    def test_both_edges_share_one_threshold(self) -> None:
        for edge in gestures.EDGES:
            with self.subTest(edge=edge):
                far = gestures.BACK_TRAVEL if edge == "left" else -gestures.BACK_TRAVEL
                self.assertTrue(gestures.should_go_back(gestures.inward(edge, far)))
                self.assertFalse(gestures.should_go_back(gestures.inward(edge, far / 3)))

    def test_a_short_flick_back_counts(self) -> None:
        self.assertTrue(gestures.should_go_back(10.0, velocity=1500.0))

    def test_dragging_outward_never_goes_back(self) -> None:
        self.assertFalse(gestures.should_go_back(gestures.inward("left", -200.0)))
        self.assertFalse(gestures.should_go_back(gestures.inward("right", 200.0)))

    def test_the_edge_inset_is_real_but_not_greedy(self) -> None:
        # It is a strip over every window's edge, so it has to be narrow -- and wide
        # enough to hit with a thumb.
        self.assertGreaterEqual(gestures.EDGE_WIDTH, 12)
        self.assertLessEqual(gestures.EDGE_WIDTH, 32)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

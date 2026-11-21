"""The notification store: the part everything else depends on."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from pathlib import Path

from dosh import store as store_module
from dosh.store import Note, Store, clean_text, relative_time, strip_markup


class NoteTests(unittest.TestCase):
    def test_markup_and_entities_are_stripped(self) -> None:
        note = Note(summary="disk <b>full</b>", body="a &amp; b &lt; c")
        self.assertEqual(note.summary, "disk full")
        self.assertEqual(note.body, "a & b < c")

    def test_control_characters_are_deleted(self) -> None:
        note = Note(body="a\x07b\n\n\n\n\nc")
        self.assertEqual(note.body, "ab\n\nc")

    def test_text_is_bounded(self) -> None:
        note = Note(summary="x" * 500)
        self.assertLessEqual(len(note.summary), store_module.SUMMARY_LIMIT)
        self.assertTrue(note.summary.endswith("\u2026"))

    def test_unsurprising_input_does_not_break_construction(self) -> None:
        note = Note(id="7", urgency="9", progress="900", created="nope", pinned="yes")
        self.assertEqual(note.id, 7)
        self.assertEqual(note.urgency, 2)
        self.assertEqual(note.progress, 100)
        self.assertTrue(note.pinned)
        self.assertGreater(note.created, 0)

    def test_actions_come_in_pairs(self) -> None:
        note = Note(actions=["default", "Open", "reply", "Reply"])
        self.assertEqual(note.actions, (("default", "Open"), ("reply", "Reply")))
        self.assertEqual(note.default_action(), "default")
        self.assertEqual(Note(actions=["reply", "Reply"]).default_action(), "reply")
        self.assertIsNone(Note().default_action())

    def test_title_falls_back_to_whatever_exists(self) -> None:
        self.assertEqual(Note(summary="s", body="b").title, "s")
        self.assertEqual(Note(body="b").title, "b")
        self.assertEqual(Note(app="ptyxis").title, "ptyxis")
        self.assertEqual(Note().title, "Notification")

    def test_round_trip_through_json(self) -> None:
        note = Note(app="a", summary="s", body="b", actions=["default", "Open"], pinned=True)
        self.assertEqual(Note.from_dict(note.to_dict()).to_dict(), note.to_dict())

    def test_from_dict_rejects_nonsense(self) -> None:
        with self.assertRaises(ValueError):
            Note.from_dict(["not", "an", "object"])

    def test_expiry_semantics(self) -> None:
        self.assertFalse(Note().is_expired())
        self.assertFalse(Note(expires_at=time.time() - 60, pinned=True).is_expired())
        self.assertTrue(Note(expires_at=time.time() - 60).is_expired())


class HelperTests(unittest.TestCase):
    def test_strip_markup_keeps_words(self) -> None:
        self.assertEqual(strip_markup('<a href="x">link</a> text'), "link text")

    def test_strip_markup_leaves_maths_alone(self) -> None:
        self.assertEqual(strip_markup("a < b and c > d"), "a < b and c > d")

    def test_clean_text_coerces(self) -> None:
        self.assertEqual(clean_text(None, 10), "")
        self.assertEqual(clean_text(12, 10), "12")

    def test_relative_time(self) -> None:
        now = 1_000_000.0
        self.assertEqual(relative_time(now, now), "now")
        self.assertEqual(relative_time(now - 70, now), "1m")
        self.assertEqual(relative_time(now - 600, now), "10m")
        self.assertEqual(relative_time(now - 7200, now), "2h")
        self.assertEqual(relative_time(now - 172800, now), "2d")
        self.assertEqual(relative_time(0, now), "")
        self.assertTrue(relative_time(now - 40 * 86400, now))


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="dosh-store-"))
        self.path = self.directory / "notifications.json"
        self.store = Store(self.path)

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_add_assigns_increasing_ids(self) -> None:
        first = self.store.add(Note(summary="one"))
        second = self.store.add(Note(summary="two"))
        self.assertEqual((first.id, second.id), (1, 2))
        self.assertEqual(self.store.badge(), 2)

    def test_order_is_pinned_first_then_newest(self) -> None:
        old = self.store.add(Note(summary="old", created=time.time() - 100))
        self.store.add(Note(summary="new"))
        self.assertEqual([note.summary for note in self.store.all()], ["new", "old"])
        self.store.set_pinned(old.id, True)
        self.assertEqual([note.summary for note in self.store.all()], ["old", "new"])

    def test_replaces_id_keeps_the_id_and_the_pin(self) -> None:
        original = self.store.add(Note(summary="first"))
        self.store.set_pinned(original.id, True)
        replacement = self.store.add(Note(summary="second"), replaces_id=original.id)
        self.assertEqual(replacement.id, original.id)
        self.assertTrue(replacement.pinned)
        self.assertEqual(self.store.badge(), 1)
        self.assertEqual(self.store.all()[0].summary, "second")

    def test_replaces_id_for_an_unknown_id_behaves_like_a_new_note(self) -> None:
        self.assertEqual(self.store.add(Note(summary="x"), replaces_id=999).id, 1)
        self.assertEqual(self.store.badge(), 1)

    def test_dismiss_and_clear(self) -> None:
        keep = self.store.add(Note(summary="keep"))
        drop = self.store.add(Note(summary="drop"))
        self.store.set_pinned(keep.id, True)
        self.assertTrue(self.store.dismiss(drop.id))
        self.assertFalse(self.store.dismiss(drop.id))
        self.assertEqual([note.summary for note in self.store.all()], ["keep"])
        self.assertEqual(self.store.clear(), [])
        self.assertEqual(len(self.store.clear(include_pinned=True)), 1)
        self.assertEqual(self.store.badge(), 0)

    def test_clear_keeps_pinned_by_default(self) -> None:
        pinned = self.store.add(Note(summary="pinned"))
        self.store.add(Note(summary="other"))
        self.store.set_pinned(pinned.id, True)
        self.assertEqual(len(self.store.clear()), 1)
        self.assertEqual([note.summary for note in self.store.all()], ["pinned"])

    def test_unpinning_gives_the_note_a_fresh_window(self) -> None:
        note = self.store.add(Note(summary="x", expires_at=time.time() - 10))
        self.store.set_pinned(note.id, True)
        self.assertEqual(self.store.badge(), 1)  # pinned outlives its expiry
        self.store.set_pinned(note.id, False)
        self.assertEqual(self.store.badge(), 1)  # unpinning refreshed the deadline
        self.assertGreater(self.store.get(note.id).expires_at, time.time())

    def test_toggle_pinned_reports_the_new_state(self) -> None:
        note = self.store.add(Note(summary="x"))
        self.assertTrue(self.store.toggle_pinned(note.id))
        self.assertFalse(self.store.toggle_pinned(note.id))
        self.assertIsNone(self.store.toggle_pinned(999))

    def test_expire_only_takes_unpinned_notes_past_their_time(self) -> None:
        gone = self.store.add(Note(summary="gone", expires_at=time.time() - 5))
        sticky = self.store.add(Note(summary="sticky"))
        pinned = self.store.add(Note(summary="pinned", expires_at=time.time() - 5))
        self.store.set_pinned(pinned.id, True)
        removed = self.store.expire()
        self.assertEqual([note.id for note in removed], [gone.id])
        self.assertEqual(sorted(note.id for note in self.store.all()), [sticky.id, pinned.id])

    def test_expired_notes_are_hidden_from_reads(self) -> None:
        self.store.add(Note(summary="brief", expires_at=time.time() + 0.05))
        self.assertEqual(self.store.badge(), 1)
        time.sleep(0.08)
        self.assertEqual(self.store.badge(), 0)
        self.assertEqual(self.store.all(), [])
        # Hidden, not deleted: the daemon is what reaps them.
        self.assertIn("brief", self.path.read_text())

    def test_next_expiry_ignores_pinned_and_sticky(self) -> None:
        self.assertIsNone(self.store.next_expiry())
        self.store.add(Note(summary="sticky"))
        self.assertIsNone(self.store.next_expiry())
        soon = time.time() + 5
        pinned = self.store.add(Note(summary="pinned", expires_at=soon))
        self.store.set_pinned(pinned.id, True)
        self.assertIsNone(self.store.next_expiry())
        self.store.add(Note(summary="soon", expires_at=soon))
        self.assertAlmostEqual(self.store.next_expiry(), soon, places=3)

    def test_prune_drops_the_oldest_unpinned(self) -> None:
        for index in range(store_module.MAX_NOTES + 5):
            self.store.add(Note(summary="n{0}".format(index), created=index))
        self.assertEqual(self.store.badge(), store_module.MAX_NOTES)
        summaries = [note.summary for note in self.store.all()]
        self.assertNotIn("n0", summaries)
        self.assertIn("n{0}".format(store_module.MAX_NOTES + 4), summaries)

    def test_prune_never_drops_pinned_notes(self) -> None:
        first = self.store.add(Note(summary="pinned", created=0))
        self.store.set_pinned(first.id, True)
        for index in range(1, store_module.MAX_NOTES + 5):
            self.store.add(Note(summary="n{0}".format(index), created=index))
        self.assertIn("pinned", [note.summary for note in self.store.all()])

    def test_a_corrupt_store_is_quarantined_not_fatal(self) -> None:
        self.path.write_text("{ this is not json", encoding="utf-8")
        self.assertEqual(Store(self.path).badge(), 0)
        self.assertEqual(len(list(self.directory.glob("*.corrupt-*"))), 1)

    def test_a_store_that_is_not_an_object_is_quarantined(self) -> None:
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertEqual(Store(self.path).badge(), 0)
        self.assertEqual(len(list(self.directory.glob("*.corrupt-*"))), 1)

    def test_unreadable_rows_are_skipped(self) -> None:
        self.path.write_text(
            json.dumps(
                {"version": 1, "next_id": 3, "notes": ["nope", {}, {"id": 3, "summary": "ok"}]}
            ),
            encoding="utf-8",
        )
        self.assertEqual([note.summary for note in Store(self.path).all()], ["ok"])

    def test_next_id_never_reuses_a_known_id(self) -> None:
        self.store.add(Note(summary="one"))
        document = json.loads(self.path.read_text())
        document["next_id"] = 1
        self.path.write_text(json.dumps(document))
        self.assertEqual(Store(self.path).add(Note(summary="two")).id, 2)

    def test_save_is_atomic_and_private(self) -> None:
        self.store.add(Note(summary="secret"))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertFalse(list(self.directory.glob("*.tmp")))
        self.assertTrue(list(self.directory.glob("*.lock")))

    def test_reload_if_changed_notices_another_writers_work(self) -> None:
        self.store.add(Note(summary="mine"))
        Store(self.path).add(Note(summary="theirs"))
        self.assertTrue(self.store.reload_if_changed())
        self.assertFalse(self.store.reload_if_changed())
        self.assertEqual(self.store.badge(), 2)

    def test_two_writers_do_not_clobber_each_other(self) -> None:
        # The daemon and a CLI invocation, standing in for separate processes:
        # every mutation re-reads under the lock.
        one = Store(self.path)
        two = Store(self.path)
        one.add(Note(summary="a"))
        two.add(Note(summary="b"))
        one.set_pinned(2, True)
        stored = Store(self.path)
        self.assertEqual(sorted(note.summary for note in stored.all()), ["a", "b"])
        self.assertTrue([note for note in stored.all() if note.pinned])

    def test_missing_directory_is_created(self) -> None:
        nested = self.directory / "deep" / "down" / "notifications.json"
        Store(nested).add(Note(summary="x"))
        self.assertTrue(nested.exists())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

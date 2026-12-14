"""Unit tests for review.py: the payload sent to Claude and reply handling (no network)."""
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import review
from core import Store

MON = date(2026, 12, 14)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "projects.json", today=lambda: MON + timedelta(days=2))
        self.p = self.store.add_project("Thesis", deadline=MON + timedelta(days=10))

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_week(self):
        payload = review.week_payload(self.store, MON - timedelta(days=7))
        self.assertTrue(review.is_empty(payload))

    def test_payload_and_hash_changes(self):
        g = self.store.add_goal(self.p.id, "Draft intro", day=MON)
        self.store.add_milestone(self.p.id, "Ch 1", due=MON + timedelta(days=5))
        a = review.week_payload(self.store, MON)
        self.assertFalse(review.is_empty(a))
        proj = a["projects"][0]
        self.assertEqual(proj["name"], "Thesis")
        self.assertEqual(proj["goals"][0]["done"], False)
        whats = [u["what"] for u in a["upcoming"]]
        self.assertIn("project deadline", whats)
        self.assertIn("milestone: Ch 1", whats)
        self.store.set_goal_done(g["id"], True)
        b = review.week_payload(self.store, MON)
        self.assertNotEqual(a["hash"], b["hash"])
        self.assertIn('"Draft intro"', review.build_prompt(b))

    def test_status(self):
        payload = {"hash": "abc"}
        self.assertEqual(review.status(None, payload), "none")
        self.assertEqual(review.status({"hash": "abc"}, payload), "current")
        self.assertEqual(review.status({"hash": "old"}, payload), "stale")

    def test_reply_text(self):
        ok = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="thinking"),
                                                               SimpleNamespace(type="text", text=" hi ")])
        self.assertEqual(review.reply_text(ok), "hi")
        refused = SimpleNamespace(stop_reason="refusal", content=[])
        with self.assertRaises(review.ReviewError):
            review.reply_text(refused)
        empty = SimpleNamespace(stop_reason="end_turn", content=[])
        with self.assertRaises(review.ReviewError):
            review.reply_text(empty)

    def test_store_roundtrip(self):
        path = Path(self._tmp.name) / "reviews.json"
        rs = review.ReviewStore(path)
        rs.put(MON, {"text": "x", "hash": "h"})
        self.assertEqual(review.ReviewStore(path).get(MON)["text"], "x")

    def test_no_key(self):
        with self.assertRaises(review.ReviewError):
            review.make_client("")


if __name__ == "__main__":
    unittest.main()

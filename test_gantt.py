"""Gantt rows and scale maths (no drawing)."""
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gantt  # noqa: E402
from core import Store  # noqa: E402

T = date(2026, 12, 16)  # a Wednesday


class GanttTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "projects.json", today=lambda: T)
        self.p = self.store.add_project("Thesis", start=T - timedelta(days=10), deadline=T + timedelta(days=30))

    def tearDown(self):
        self._tmp.cleanup()

    def test_collapsed_project_is_one_row(self):
        self.store.add_milestone(self.p.id, "M", due=T + timedelta(days=5))
        rows = gantt.build_rows(self.store, set())
        self.assertEqual([r.kind for r in rows], ["project"])
        self.assertEqual((rows[0].start, rows[0].end), (T - timedelta(days=10), T + timedelta(days=30)))
        self.assertFalse(rows[0].open_end)

    def test_expanded_rows_and_milestone_start_chain(self):
        m1 = self.store.add_milestone(self.p.id, "A", due=T + timedelta(days=5))
        self.store.add_milestone(self.p.id, "B", due=T + timedelta(days=20))
        self.store.add_task(self.p.id, "dated", milestone_id=m1.id, due=T - timedelta(days=1))
        self.store.add_task(self.p.id, "undated")
        rows = gantt.build_rows(self.store, {self.p.id})
        self.assertEqual([r.kind for r in rows], ["project", "milestone", "milestone", "task"])
        a, b, task = rows[1], rows[2], rows[3]
        self.assertEqual(a.start, T - timedelta(days=10))  # starts at the project start
        self.assertEqual(b.start, T + timedelta(days=5))    # starts where the previous one ended
        self.assertTrue(task.overdue)

    def test_project_without_dates_spans_children(self):
        q = self.store.add_project("Side", start=None)
        self.store.add_task(q.id, "x", due=T + timedelta(days=40))
        row = next(r for r in gantt.build_rows(self.store, set()) if r.id == q.id)
        self.assertEqual(row.start, T)  # new projects start today
        self.assertEqual(row.end, T + timedelta(days=40))  # no deadline: runs to the last child date
        self.assertTrue(row.open_end)

    def test_finished_projects_hidden_unless_asked(self):
        self.store.update_project(self.p.id, name="Thesis", color="#000", status="done",
                                  start=None, deadline=None, description="")
        self.assertEqual(gantt.build_rows(self.store, set()), [])
        self.assertEqual(len(gantt.build_rows(self.store, set(), include_done=True)), 1)

    def test_scale(self):
        rows = gantt.build_rows(self.store, set())
        sc = gantt.make_scale(rows, T, 10)
        self.assertEqual(sc.first.weekday(), 0)  # starts on a Monday
        self.assertLessEqual(sc.first, T - timedelta(days=17))
        self.assertGreaterEqual(sc.last, T + timedelta(days=51))
        self.assertEqual(sc.x(sc.first + timedelta(days=3)), 30)
        self.assertEqual(sc.date_at(35), sc.first + timedelta(days=3))


if __name__ == "__main__":
    unittest.main()

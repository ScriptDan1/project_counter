"""Unit tests for core.py: projects, milestones, tasks, daily goals, leftovers, streaks."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import core
from core import ModelError, Store

D0 = date(2026, 12, 14)  # a Monday


class Clock:
    def __init__(self, d):
        self.d = d

    def __call__(self):
        return self.d


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "projects.json"
        self.clock = Clock(D0)
        self.store = Store(self.path, today=self.clock)

    def tearDown(self):
        self._tmp.cleanup()

    def reload(self):
        return Store(self.path, today=self.clock)


class ProjectTests(Base):
    def test_add_and_persist(self):
        p = self.store.add_project("Thesis", deadline=D0 + timedelta(days=30))
        m = self.store.add_milestone(p.id, "Lit review", due=D0 + timedelta(days=7))
        t = self.store.add_task(p.id, "Read 5 papers", milestone_id=m.id, due=D0 + timedelta(days=3))
        s = self.reload()
        self.assertEqual(s.project(p.id).name, "Thesis")
        self.assertEqual(s.project(p.id).start, D0.isoformat())
        self.assertEqual(s.milestone(m.id).due, "2026-12-21")
        self.assertEqual(s.task(t.id).milestone_id, m.id)
        self.assertEqual(s.task(t.id).created, D0.isoformat())

    def test_validation(self):
        with self.assertRaises(ModelError):
            self.store.add_project("  ")
        with self.assertRaises(ModelError):
            self.store.add_project("a/b")
        with self.assertRaises(ModelError):
            self.store.add_project("X", start=D0, deadline=D0 - timedelta(days=1))
        p = self.store.add_project("X")
        q = self.store.add_project("Y")
        with self.assertRaises(ModelError):
            self.store.update_project(q.id, name="x", color="#000", status="active", start=None,
                                      deadline=None, description="")
        m = self.store.add_milestone(p.id, "M")
        with self.assertRaises(ModelError):  # milestone from another project
            self.store.add_task(q.id, "T", milestone_id=m.id)

    def test_progress(self):
        p = self.store.add_project("P")
        m = self.store.add_milestone(p.id, "M")
        self.assertEqual(self.store.milestone_progress(m.id).total, 1)  # no tasks: done flag
        self.assertEqual(self.store.milestone_progress(m.id).done, 0)
        t1 = self.store.add_task(p.id, "a", milestone_id=m.id)
        self.store.add_task(p.id, "b", milestone_id=m.id)
        self.store.add_task(p.id, "c")
        self.store.set_task_status(t1.id, "done")
        self.assertEqual(self.store.milestone_progress(m.id).percent, 50)
        pr = self.store.project_progress(p.id)
        self.assertEqual((pr.done, pr.total), (1, 3))
        self.assertEqual(self.store.task(t1.id).done_on, D0.isoformat())
        self.store.set_task_status(t1.id, "todo")
        self.assertIsNone(self.store.task(t1.id).done_on)

    def test_delete_milestone_keeps_tasks(self):
        p = self.store.add_project("P")
        m = self.store.add_milestone(p.id, "M")
        t = self.store.add_task(p.id, "a", milestone_id=m.id)
        self.store.delete_milestone(m.id)
        self.assertIsNone(self.store.task(t.id).milestone_id)

    def test_delete_project_removes_children_keeps_history_text(self):
        p = self.store.add_project("P")
        t = self.store.add_task(p.id, "a")
        self.store.add_goal(p.id, task_id=t.id, day=D0 - timedelta(days=1))
        self.store.delete_project(p.id)
        self.assertEqual(self.store.tasks, [])
        old = self.store.goals(D0 - timedelta(days=1))
        self.assertEqual(old[0]["text"], "a")
        self.assertIsNone(old[0]["task_id"])

    def test_days_left_text(self):
        self.assertEqual(core.days_left_text(None, D0), "no deadline")
        self.assertEqual(core.days_left_text(D0, D0), "due today")
        self.assertEqual(core.days_left_text(D0 + timedelta(days=1), D0), "due tomorrow")
        self.assertEqual(core.days_left_text(D0 + timedelta(days=5), D0), "5 d left")
        self.assertEqual(core.days_left_text(D0 - timedelta(days=2), D0), "2 d overdue")


class GoalTests(Base):
    def setUp(self):
        super().setUp()
        self.p = self.store.add_project("P")

    def test_task_goal_ticks_task_both_ways(self):
        t = self.store.add_task(self.p.id, "Write intro")
        g = self.store.add_goal(self.p.id, task_id=t.id)
        self.assertEqual(self.store.task(t.id).status, "doing")  # put on today's list
        self.store.set_goal_done(g["id"], True)
        self.assertTrue(self.store.task(t.id).done)
        self.store.set_goal_done(g["id"], False)
        self.assertEqual(self.store.task(t.id).status, "doing")
        # finishing the task in the Projects tab ticks today's goal
        self.store.set_task_status(t.id, "done")
        self.assertTrue(self.store.goals()[0]["done"])

    def test_no_duplicate_task_goal(self):
        t = self.store.add_task(self.p.id, "x")
        self.store.add_goal(self.p.id, task_id=t.id)
        with self.assertRaises(ModelError):
            self.store.add_goal(self.p.id, task_id=t.id)

    def test_star_needs_goals_and_all_done(self):
        self.assertFalse(self.store.is_star(D0))  # no goals is not a star
        a = self.store.add_goal(self.p.id, "a")
        b = self.store.add_goal(self.p.id, "b")
        self.store.set_goal_done(a["id"], True)
        self.assertFalse(self.store.is_star(D0))
        self.store.set_goal_done(b["id"], True)
        self.assertTrue(self.store.is_star(D0))

    def test_leftovers_keep_and_drop(self):
        y = D0 - timedelta(days=1)
        a = self.store.add_goal(self.p.id, "carry me", day=y)
        b = self.store.add_goal(self.p.id, "drop me", day=y)
        done = self.store.add_goal(self.p.id, "done", day=y)
        self.store.set_goal_done(done["id"], True)
        self.assertEqual([g["text"] for _d, g in self.store.leftovers()], ["carry me", "drop me"])
        new = self.store.keep_leftover(a["id"])
        self.assertEqual(new["carried"], 1)
        self.store.drop_leftover(b["id"])
        self.assertEqual(self.store.leftovers(), [])
        self.assertEqual([g["text"] for g in self.store.goals()], ["carry me"])
        self.assertFalse(self.store.is_star(y))  # the old day stays a miss
        # carried again next day
        self.clock.d = D0 + timedelta(days=1)
        again = self.store.keep_leftover(new["id"])
        self.assertEqual(again["carried"], 2)

    def test_keep_leftover_of_finished_task_does_nothing(self):
        y = D0 - timedelta(days=1)
        t = self.store.add_task(self.p.id, "x")
        g = self.store.add_goal(self.p.id, task_id=t.id, day=y)
        self.store.set_task_status(t.id, "done")
        self.assertIsNone(self.store.keep_leftover(g["id"]))
        self.assertEqual(self.store.goals(), [])

    def test_leftovers_window(self):
        self.store.add_goal(self.p.id, "old", day=D0 - timedelta(days=core.LEFTOVER_DAYS + 1))
        self.store.add_goal(self.p.id, "today")
        self.assertEqual(self.store.leftovers(), [])

    def test_streaks_and_summary(self):
        for i in (3, 2, 1):  # three star days in a row before today
            g = self.store.add_goal(self.p.id, f"g{i}", day=D0 - timedelta(days=i))
            self.store.set_goal_done(g["id"], True)
        miss = self.store.add_goal(self.p.id, "miss", day=D0 - timedelta(days=5))
        self.store.add_goal(self.p.id, "today")  # unfinished today doesn't break it
        self.assertEqual(core.streaks(self.store), (3, 3))
        s = core.summarize(self.store)
        self.assertEqual((s.stars_30, s.goal_days_30), (3, 4))
        self.assertIsNotNone(miss)

    def test_summary_overdue_and_soon(self):
        self.store.add_task(self.p.id, "late", due=D0 - timedelta(days=1))
        self.store.add_task(self.p.id, "soon", due=D0 + timedelta(days=2))
        self.store.add_milestone(self.p.id, "M", due=D0 + timedelta(days=3))
        s = core.summarize(self.store)
        self.assertEqual(s.overdue, 1)
        self.assertEqual([x[1] for x in s.due_soon], ["soon", "◆ M"])

    def test_activity(self):
        t = self.store.add_task(self.p.id, "x")
        self.store.set_task_status(t.id, "done")
        m = self.store.add_milestone(self.p.id, "M")
        self.store.set_milestone_done(m.id, True)
        a = self.store.activity(D0)
        self.assertEqual([x.id for x in a["tasks_done"]], [t.id])
        self.assertEqual([x.id for x in a["milestones_done"]], [m.id])
        self.assertTrue(self.store.has_activity(D0))


class FileTests(Base):
    def test_corrupt_file_is_moved_aside(self):
        self.path.write_text("{not json")
        s = self.reload()
        self.assertIsNotNone(s.recovered_from)
        self.assertTrue(s.recovered_from.exists())

    def test_newer_version_refused(self):
        self.path.write_text(json.dumps({"version": 99}))
        with self.assertRaises(core.UnsupportedVersion):
            self.reload()

    def test_api_key_file_is_private(self):
        key_path = Path(self._tmp.name) / "cfg" / "secrets.json"
        core.save_api_key("sk-test", key_path)
        self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(core.load_api_key(key_path), ("sk-test", "saved"))
        core.save_api_key("", key_path)
        self.assertFalse(key_path.exists())


if __name__ == "__main__":
    unittest.main()

"""Main UI flows, offscreen: ticking goals, keeping leftovers, tasks to today, dialogs."""
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QSystemTrayIcon  # noqa: E402

import core  # noqa: E402

T = date(2026, 12, 14)


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qa = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name)
        self.env = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(t / "d"), "XDG_CONFIG_HOME": str(t / "c")})
        self.env.start()
        import app
        self.app = app
        self.store = core.Store(core.default_data_path(), today=lambda: T)
        self.p = self.store.add_project("Thesis")
        self.win = app.CounterWindow(self.store, QSystemTrayIcon())

    def tearDown(self):
        self.win.deleteLater()
        self.env.stop()
        self._tmp.cleanup()

    def pump(self):
        for _ in range(3):
            self.qa.processEvents()

    def test_type_goal_matches_open_task_and_tick_finishes_it(self):
        t = self.store.add_task(self.p.id, "Write intro")
        tp = self.win.today_panel
        tp.refresh()
        tp.goal_edit.setText("write INTRO")
        tp._add_typed()
        self.pump()
        g = self.store.goals()[0]
        self.assertEqual(g["task_id"], t.id)
        row = tp.rows.itemAt(0).widget()
        row.check.setChecked(True)
        self.pump()
        self.assertTrue(self.store.task(t.id).done)
        self.assertTrue(self.store.is_star(T))

    def test_keep_all_leftovers(self):
        self.store.add_goal(self.p.id, "old", day=T - timedelta(days=1))
        self.win.today_panel.refresh()
        self.assertTrue(self.win.today_panel.left_box.isVisibleTo(self.win))
        self.win.today_panel._leftovers_all(True)
        self.pump()
        self.assertEqual([g["carried"] for g in self.store.goals()], [1])
        self.assertFalse(self.win.today_panel.left_box.isVisibleTo(self.win))

    def test_task_to_today_and_project_detail(self):
        t = self.store.add_task(self.p.id, "x")
        pp = self.win.projects_panel
        pp.open(self.p.id)
        pp._to_today(t.id)
        self.assertEqual(self.store.goals()[0]["task_id"], t.id)
        pp.task_edit.setText("new one")
        pp.add_task()
        self.assertEqual(len(self.store.tasks_for(self.p.id)), 2)

    def test_dialogs_apply(self):
        from ui_common import MilestoneDialog, ProjectDialog
        d = ProjectDialog(self.store, None)
        d.name.setText("Second")
        d._save()
        self.assertIsNotNone(self.store.project(d.result_id))
        dup = ProjectDialog(self.store, None)
        dup.name.setText("thesis")
        dup._save()  # duplicate name: error shown, nothing added
        self.assertFalse(dup.error.isHidden())
        m = MilestoneDialog(self.store, None, self.p.id)
        m.title.setText("Draft")
        m._save()
        self.assertEqual(self.store.milestones_for(self.p.id)[0].title, "Draft")

    def test_every_tab_builds(self):
        self.store.add_milestone(self.p.id, "M", due=T + timedelta(days=3))
        for i in range(self.win.tabs.count()):
            self.win.tabs.setCurrentIndex(i)
            self.pump()


if __name__ == "__main__":
    unittest.main()

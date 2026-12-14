"""Unit tests for obsidian.py against a temp folder standing in for a vault."""
import tempfile
import unittest
from datetime import date
from pathlib import Path

import obsidian
from core import Store

TODAY = date(2026, 12, 14)


class ObsidianTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.vault = root / "vault"
        self.vault.mkdir()
        self.store = Store(root / "projects.json", today=lambda: TODAY)
        self.store.set_settings(obsidian_enabled=True, obsidian_vault=str(self.vault),
                                obsidian_folder="Project Log")
        self.note = self.vault / "Project Log" / "2026-12-14.md"
        self.p = self.store.add_project("Thesis")

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_note_without_activity(self):
        self.assertIsNone(obsidian.write_day_note(self.store, TODAY))
        self.assertFalse(self.note.exists())

    def test_goals_tasks_and_milestones(self):
        g = self.store.add_goal(self.p.id, "Draft intro")
        self.store.set_goal_note(g["id"], "first pass\nneeds refs")
        self.store.set_goal_done(g["id"], True)
        self.store.add_goal(self.p.id, "Email supervisor", carried=2)
        t = self.store.add_task(self.p.id, "Fix figure 3")
        self.store.set_task_status(t.id, "done")
        m = self.store.add_milestone(self.p.id, "Chapter 1")
        self.store.set_milestone_done(m.id, True)
        self.assertEqual(obsidian.write_day_note(self.store, TODAY), self.note)
        text = self.note.read_text(encoding="utf-8")
        self.assertIn("generator: project-counter", text)
        self.assertIn("goals-done: 1", text)
        self.assertIn("**1 / 2 goals done**", text)
        self.assertIn("## [[Thesis]]", text)
        self.assertIn("- [x] Draft intro", text)
        self.assertIn("  needs refs", text)
        self.assertIn("- [ ] Email supervisor *(carried ×2)*", text)
        self.assertIn("- [x] Fix figure 3 *(task)*", text)
        self.assertIn("Milestone reached: **Chapter 1**", text)

    def test_user_text_below_block_is_kept(self):
        self.store.add_goal(self.p.id, "a")
        obsidian.write_day_note(self.store, TODAY)
        self.note.write_text(self.note.read_text() + "\nmy own words\n")
        self.store.add_goal(self.p.id, "b")
        obsidian.write_day_note(self.store, TODAY)
        text = self.note.read_text()
        self.assertIn("my own words", text)
        self.assertIn("- [ ] b", text)

    def test_write_all_includes_task_only_days(self):
        t = self.store.add_task(self.p.id, "x")
        self.store.set_task_status(t.id, "done")
        self.assertEqual(obsidian.write_all(self.store), 1)


if __name__ == "__main__":
    unittest.main()

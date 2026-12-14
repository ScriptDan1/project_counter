"""Moving the data folder (Edit -> Storage): verified copy, switch, cleanup, rollback,
drive-not-mounted detection. Uses temp folders for XDG_DATA_HOME / XDG_CONFIG_HOME."""
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import core
import storage
from core import Store

D = date(2026, 12, 14)


def load():
    return Store(core.default_data_path(), today=lambda: D)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(t / "data"),
                                                "XDG_CONFIG_HOME": str(t / "config")})
        self.env.start()
        self.home = core.default_data_root()
        self.drive = t / "drive"
        self.drive.mkdir()
        s = load()
        s.add_project("Thesis")
        (self.home / "reviews.json").write_text("{}")
        (self.home / "projects.json.corrupt-1").write_text("{")
        for keep in ("app/app.py", "venv/bin/python"):
            (self.home / keep).parent.mkdir(parents=True, exist_ok=True)
            (self.home / keep).write_text("x")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_move_to_drive_and_back(self):
        target = storage.resolve_target(self.drive)
        self.assertEqual(target, self.drive / "ProjectCounter")
        seen = []
        result = storage.move_data(target, lambda d, t: seen.append((d, t)))
        self.assertEqual(core.data_root(), target)
        self.assertTrue(core.storage_available())
        self.assertEqual(result["files"], 3)
        self.assertEqual(seen[-1][0], seen[-1][1])
        self.assertEqual(load().projects[0].name, "Thesis")
        for gone in ("projects.json", "reviews.json", "projects.json.corrupt-1"):
            self.assertFalse((self.home / gone).exists(), gone)
        for keep in ("app/app.py", "venv/bin/python"):
            self.assertTrue((self.home / keep).exists(), keep)
        storage.move_data(storage.resolve_target(self.home))
        self.assertIsNone(core.configured_data_root())
        self.assertEqual(load().projects[0].name, "Thesis")
        self.assertFalse(target.exists())

    def test_unmounted_drive_is_detected(self):
        target = storage.resolve_target(self.drive)
        storage.move_data(target)
        (target / core.STORAGE_MARKER).unlink()
        self.assertFalse(core.storage_available())

    def test_failed_check_leaves_everything_as_it_was(self):
        target = storage.resolve_target(self.drive)
        real = storage._sha256
        with mock.patch.object(storage, "_sha256", lambda p: "bad" if target in p.parents else real(p)):
            with self.assertRaises(storage.StorageError):
                storage.move_data(target)
        self.assertIsNone(core.configured_data_root())
        self.assertTrue((self.home / "projects.json").exists())
        self.assertFalse(target.exists())

    def test_refusals(self):
        cur = core.data_root()
        with self.assertRaisesRegex(storage.StorageError, "inside"):
            storage.check_target(self.home / "sub" / "x", cur)
        with self.assertRaisesRegex(storage.StorageError, "doesn't exist"):
            storage.check_target(self.drive / "nope" / "ProjectCounter", cur)

    def test_use_existing_data_elsewhere(self):
        other = self.drive / "ProjectCounter"
        other.mkdir()
        with self.assertRaises(storage.StorageError):
            storage.use_existing(other)
        Store(other / "projects.json", today=lambda: D).add_project("Other")
        with self.assertRaisesRegex(storage.StorageError, "already has"):
            storage.check_target(other, core.data_root())
        storage.use_existing(other)
        self.assertEqual(core.data_root(), other)
        self.assertEqual(storage.resolve_target(other), other)
        self.assertTrue((self.home / "projects.json").exists())


if __name__ == "__main__":
    unittest.main()

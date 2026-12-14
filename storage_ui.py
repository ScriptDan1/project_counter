"""Edit -> Storage: where Project Counter keeps your data, and moving it (e.g. to another
drive). Also the start-up check for a drive that isn't mounted, and the app restart."""
from __future__ import annotations

import html
import shutil
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import core
import storage

WAIT_FOR_DRIVE_S = 30  # at login, an external drive can mount a little after the desktop


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class _Worker(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(object, object)

    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn

    def start(self) -> "_Worker":
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self) -> None:
        try:
            result = self.fn(self.progress.emit)
        except storage.StorageError as e:
            self.failed.emit(str(e))
        except OSError as e:
            self.failed.emit(f"Nothing was moved: {e}")
        except Exception as e:  # never let a worker thread die silently
            self.failed.emit(f"Unexpected error, nothing was moved: {e}")
        else:
            self.done.emit(result)


class StoragePanel(QWidget):
    """Shows the data folder and moves it. on_switched(new_root, moved) is called after a
    move (moved=True: same data, new place) or a switch to other data (moved=False); the app
    then restarts on the new folder."""

    def __init__(self, store: core.Store, on_switched, parent=None):
        super().__init__(parent)
        self.store, self.on_switched = store, on_switched
        self._worker = None
        self._cancel = False

        intro = QLabel(
            "Everything you create lives in one folder: your projects, milestones, tasks, "
            "daily goals and weekly reviews. Put it on another drive if you like. The app "
            "itself stays where it is.")
        intro.setWordWrap(True)
        self.where = QLabel()
        self.where.setWordWrap(True)
        self.where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status = QLabel()
        self.status.setWordWrap(True)

        self.move_btn = QPushButton("Move to…")
        self.move_btn.setToolTip("Copies everything, checks every file, then switches and removes the old copy")
        self.move_btn.clicked.connect(self._move)
        self.back_btn = QPushButton("Move back to default")
        self.back_btn.clicked.connect(self._move_back)
        self.use_btn = QPushButton("Use existing data…")
        self.use_btn.setToolTip("After a reinstall: point Project Counter at data that's already on a drive")
        self.use_btn.clicked.connect(self._use_existing)
        open_btn = QPushButton("Open folder")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(core.data_root()))))
        row = QHBoxLayout()
        for b in (self.move_btn, self.back_btn, self.use_btn, open_btn):
            row.addWidget(b)
        row.addStretch()
        note = QLabel(
            "Tips: use a drive formatted as ext4 (Linux file permissions), and have it mount "
            "automatically at login. If the drive isn't connected, Project Counter waits for it "
            "instead of starting with empty data.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")

        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addWidget(self.where)
        lay.addLayout(row)
        lay.addWidget(self.status)
        lay.addWidget(note)
        lay.addStretch()
        self.refresh()

    def refresh(self) -> None:
        root = core.data_root()
        default = core.configured_data_root() is None
        try:
            size = storage.data_size(root)
            free = shutil.disk_usage(root).free
            usage = f"{human(size)} of data · {human(free)} free on that drive"
        except OSError:
            usage = "<span style='color:#dc2626'>not reachable right now</span>"
        self.where.setText(
            f"<b>Data folder:</b> {html.escape(str(root))}"
            + (" <span style='color: gray'>(default)</span>" if default else "")
            + f"<br><span style='color: gray'>{usage}</span>")
        self.back_btn.setEnabled(not default)

    # -- actions --

    def _error(self, text: str) -> None:
        self.status.setText(f"<span style='color:#dc2626'>{html.escape(text)}</span>")

    def _pick(self, title: str) -> Path | None:
        start = str(core.data_root().parent)
        path = QFileDialog.getExistingDirectory(self, title, start)
        return Path(path) if path else None

    def _move(self) -> None:
        picked = self._pick("Move Project Counter's data to…")
        if picked is None:
            return
        target = storage.resolve_target(picked)
        if storage.has_data(target):
            if QMessageBox.question(
                    self, "Project Counter data found",
                    f"{target} already holds Project Counter data.\n\nSwitch to that data? Your "
                    "current data stays where it is, untouched.") == QMessageBox.Yes:
                self._switch_to(target)
            return
        self._start_move(target)

    def _move_back(self) -> None:
        self._start_move(core.default_data_root())

    def _use_existing(self) -> None:
        picked = self._pick("Folder with Project Counter data")
        if picked is None:
            return
        target = picked if storage.has_data(picked) else storage.resolve_target(picked)
        if QMessageBox.question(
                self, "Use this data?",
                f"Switch Project Counter to the data in {target}?\n\nYour current data stays where "
                "it is, untouched. Project Counter restarts.") != QMessageBox.Yes:
            return
        self._switch_to(target)

    def _switch_to(self, target: Path) -> None:
        try:
            storage.use_existing(target)
        except (storage.StorageError, OSError) as e:
            self._error(str(e))
            return
        self.on_switched(target, False)

    def _start_move(self, target: Path) -> None:
        current = core.data_root()
        try:
            storage.check_target(target, current)
            size, n = storage.data_size(current), len(storage.data_files(current))
        except (storage.StorageError, OSError) as e:
            self._error(str(e))
            return
        if QMessageBox.question(
                self, "Move your data?",
                f"Move {human(size)} ({n} files) to:\n{target}\n\nEvery file is checked before "
                f"the old copy is removed. Project Counter restarts when it's done.") != QMessageBox.Yes:
            return
        self._cancel = False
        dlg = QProgressDialog("Moving your data…", "Cancel", 0, 1000, self)
        dlg.setWindowTitle("Project Counter storage")
        dlg.setWindowModality(Qt.ApplicationModal)
        dlg.setMinimumDuration(0)
        dlg.canceled.connect(lambda: setattr(self, "_cancel", True))
        self._dlg = dlg

        def run(report):
            def progress(done, total):
                if self._cancel:
                    raise storage.StorageError("Cancelled. Nothing was moved.")
                report(done, total)
            return storage.move_data(target, progress)

        self._worker = _Worker(run, self)
        self._worker.progress.connect(
            lambda d, t: dlg.setValue(int(1000 * d / t) if t else 1000))
        self._worker.done.connect(self._moved)
        self._worker.failed.connect(self._move_failed)
        self.move_btn.setEnabled(False)
        self._worker.start()

    def _move_failed(self, msg: str) -> None:
        self._dlg.close()
        self.move_btn.setEnabled(True)
        self.refresh()
        self._error(msg)

    def _moved(self, result: dict) -> None:
        self._dlg.setValue(1000)
        self._dlg.close()
        self.on_switched(result["to"], True)


def restart_app() -> None:
    """Start a fresh copy (which waits for this one to exit) and quit."""
    QProcess.startDetached(sys.executable, [str(Path(sys.argv[0]).resolve()), "--restarted"])
    QApplication.quit()


def wait_for_old_instance(name: str, timeout_s: float = 15) -> None:
    """After a restart: wait until the previous copy has quit (single-instance socket)."""
    from PySide6.QtNetwork import QLocalSocket as Sock
    end = time.time() + timeout_s
    while time.time() < end:
        s = Sock()
        s.connectToServer(name)
        if not s.waitForConnected(200):
            return
        s.abort()
        time.sleep(0.3)


def ensure_storage() -> bool:
    """At start-up: make sure the data folder (drive) is there. Waits briefly (the drive may
    still be mounting at login), then asks. Never starts on an empty stand-in folder."""
    end = time.time() + WAIT_FOR_DRIVE_S
    while not core.storage_available() and time.time() < end:
        QApplication.processEvents()
        time.sleep(0.5)
    while not core.storage_available():
        root = core.configured_data_root()
        box = QMessageBox(QMessageBox.Warning, "Project Counter",
                          f"Project Counter's data folder isn't available:\n{root}\n\n"
                          "Connect or mount the drive, then press Retry.")
        retry = box.addButton("Retry", QMessageBox.AcceptRole)
        choose = box.addButton("Choose another folder…", QMessageBox.ActionRole)
        box.addButton("Quit", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is retry:
            continue
        if box.clickedButton() is choose:
            path = QFileDialog.getExistingDirectory(None, "Folder with Project Counter data")
            if path:
                p = Path(path)
                target = p if storage.has_data(p) else storage.resolve_target(p)
                try:
                    storage.use_existing(target)
                except (storage.StorageError, OSError) as e:
                    QMessageBox.warning(None, "Project Counter", str(e))
            continue
        return False
    return True

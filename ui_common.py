"""Shared Qt pieces for Project Counter: colours, small widgets, the edit dialogs and a
background-job helper."""
from __future__ import annotations

import html
import math
import threading
from datetime import date, timedelta

from PySide6.QtCore import QDate, QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import core
from core import ModelError, Store

GOOD, BAD, WARN, ACCENT = "#22c55e", "#ef4444", "#d97706", "#3b82f6"
STAR_COLOR, STAR_EDGE = "#facc15", "#a16207"
STATUS_LABEL = {"active": "Active", "paused": "Paused", "done": "Done"}
TASK_LABEL = {"todo": "To do", "doing": "Doing", "done": "Done"}
TASK_COLOR = {"todo": "#6b7280", "doing": "#2563eb", "done": GOOD}


def esc(text: str) -> str:
    return html.escape(text or "")


def qdate(d: date) -> QDate:
    return QDate(d.year, d.month, d.day)


def pydate(q: QDate) -> date:
    return date(q.year(), q.month(), q.day())


def bold_font(widget: QWidget, delta: float = 0) -> QFont:
    f = QFont(widget.font())
    f.setPointSizeF(widget.font().pointSizeF() + delta)
    f.setBold(True)
    return f


def star_path(cx: float, cy: float, r: float) -> QPainterPath:
    path = QPainterPath()
    for k in range(10):
        radius = r if k % 2 == 0 else r * 0.45
        a = -math.pi / 2 + k * math.pi / 5
        pt = QPointF(cx + radius * math.cos(a), cy + radius * math.sin(a))
        path.moveTo(pt) if k == 0 else path.lineTo(pt)
    path.closeSubpath()
    return path


def draw_gold_star(p: QPainter, cx: float, cy: float, r: float) -> None:
    p.setPen(QPen(QColor(STAR_EDGE), max(r / 8, 1)))
    p.setBrush(QColor(STAR_COLOR))
    p.drawPath(star_path(cx, cy, r))


def color_icon(color: str, size: int = 12) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(1, 1, size - 2, size - 2))
    p.end()
    return QIcon(pm)


def dot(color: str) -> str:
    return f"<span style='color:{color}'>●</span>"


def muted(text: str) -> str:
    return f"<span style='color: gray'>{text}</span>"


def due_html(d: date | None, today: date, done: bool = False) -> str:
    if d is None:
        return ""
    text = core.days_left_text(d, today, finished=done)
    if not done and d < today:
        return f"<span style='color:{BAD}'>{text}</span>"
    if not done and (d - today).days <= 2:
        return f"<span style='color:{WARN}'>{text}</span>"
    return muted(text)


def tray_icon(done: int, total: int, star: bool) -> QIcon:
    """Gold star when today's goals are all done; else a ring filled to the share done."""
    size = 64
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if star:
        draw_gold_star(p, size / 2, size / 2 + 2, size / 2 - 3)
    else:
        rect = QRectF(8, 8, size - 16, size - 16)
        p.setPen(QPen(QColor(255, 255, 255, 200), 2))
        p.setBrush(QColor(0, 0, 0, 110))
        p.drawEllipse(rect.adjusted(-4, -4, 4, 4))
        if total:
            p.setPen(QPen(QColor(ACCENT), 10, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(rect.adjusted(3, 3, -3, -3), 90 * 16, -int(360 * 16 * done / total))
        # a check-list glyph in the middle
        p.setPen(QPen(QColor(255, 255, 255, 230), 4, Qt.SolidLine, Qt.RoundCap))
        for i in range(3):
            y = 24 + i * 8
            p.drawLine(QPointF(24, y), QPointF(40, y))
    p.end()
    return QIcon(pm)


class Job(QObject):
    """Run fn() on a background thread; report back on the UI thread via signals."""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent: QObject, errors: tuple = ()):
        super().__init__(parent)
        self.fn, self.errors = fn, errors

    def start(self) -> "Job":
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self) -> None:
        try:
            result = self.fn()
        except self.errors as e:
            self.failed.emit(str(e))
        except Exception as e:  # never let a worker thread die silently
            self.failed.emit(f"Unexpected error: {e}")
        else:
            self.done.emit(result)


class CappedScroll(QScrollArea):
    """Grows with its content up to max_h, then scrolls."""

    def __init__(self, inner: QWidget, max_h: int):
        super().__init__()
        self.inner, self.max_h = inner, max_h
        self.setWidget(inner)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        pol = self.sizePolicy()
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        inner = self.inner
        need = inner.heightForWidth(w) if inner.hasHeightForWidth() else inner.sizeHint().height()
        if need < 0:
            need = inner.sizeHint().height()
        if need > self.max_h and inner.hasHeightForWidth():
            need = inner.heightForWidth(w - self.verticalScrollBar().sizeHint().width())
        return max(0, min(need, self.max_h))

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self.heightForWidth(max(self.width(), 300)))

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


class StatTile(QFrame):
    def __init__(self, caption: str):
        super().__init__()
        self.setObjectName("tile")
        self.setStyleSheet("#tile { border: 1px solid rgba(127,127,127,80); border-radius: 6px; }")
        self.value = QLabel()
        self.value.setFont(bold_font(self, 4))
        self.caption = QLabel(caption)
        self.caption.setStyleSheet("color: gray;")
        self.sub = QLabel()
        self.sub.setStyleSheet("color: gray;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(0)
        lay.addWidget(self.caption)
        lay.addWidget(self.value)
        lay.addWidget(self.sub)

    def set(self, value: str, sub: str = "") -> None:
        self.value.setText(value)
        self.sub.setText(sub)


class OptionalDate(QWidget):
    """A checkbox + date picker: unchecked means 'no date'."""

    def __init__(self, label: str, value: date | None, default: date):
        super().__init__()
        self.check = QCheckBox(label)
        self.edit = QDateEdit()
        self.edit.setCalendarPopup(True)
        self.edit.setDisplayFormat("ddd d MMM yyyy")
        self.edit.setDate(qdate(value or default))
        self.check.setChecked(value is not None)
        self.edit.setEnabled(value is not None)
        self.check.toggled.connect(self.edit.setEnabled)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.check)
        lay.addWidget(self.edit, 1)

    def value(self) -> date | None:
        return pydate(self.edit.date()) if self.check.isChecked() else None


class _EditDialog(QDialog):
    """Base: a form, an error line, Save/Cancel and optionally Delete."""

    def __init__(self, parent, title: str, deletable: bool):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self.deleted = False
        self.form = QFormLayout()
        self.error = QLabel()
        self.error.setStyleSheet(f"color: {BAD};")
        self.error.setWordWrap(True)
        self.error.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        if deletable:
            delete = buttons.addButton("Delete…", QDialogButtonBox.DestructiveRole)
            delete.clicked.connect(self._delete)
        lay = QVBoxLayout(self)
        lay.addLayout(self.form)
        lay.addWidget(self.error)
        lay.addWidget(buttons)

    def _save(self) -> None:
        try:
            self.apply()
        except ModelError as e:
            self.error.setText(str(e))
            self.error.show()
            return
        self.accept()

    def _delete(self) -> None:
        if QMessageBox.question(self, self.windowTitle(), self.delete_question()) != QMessageBox.Yes:
            return
        self.remove()
        self.deleted = True
        self.accept()

    def note_edit(self, text: str) -> QPlainTextEdit:
        e = QPlainTextEdit(text)
        e.setTabChangesFocus(True)
        e.setFixedHeight(90)
        return e


class ProjectDialog(_EditDialog):
    def __init__(self, store: Store, parent, project: core.Project | None = None):
        super().__init__(parent, "Edit project" if project else "New project", deletable=project is not None)
        self.store, self.project = store, project
        today = store.today()
        self.result_id: str | None = project.id if project else None
        self.name = QLineEdit(project.name if project else "")
        self.name.setPlaceholderText("e.g. Thesis, Website redesign")
        self._color = project.color if project else store.next_color()
        self.color_btn = QPushButton()
        self.color_btn.clicked.connect(self._pick_color)
        self._paint_color()
        self.status = QComboBox()
        for k, v in STATUS_LABEL.items():
            self.status.addItem(v, k)
        self.status.setCurrentIndex(max(self.status.findData(project.status if project else "active"), 0))
        start = project.start_date if project else today
        self.start = OptionalDate("Start", start, today)
        self.deadline = OptionalDate("Deadline", project.deadline_date if project else None,
                                     today + timedelta(days=30))
        self.description = self.note_edit(project.description if project else "")
        self.description.setPlaceholderText("What does done look like?")
        name_row = QHBoxLayout()
        name_row.addWidget(self.name, 1)
        name_row.addWidget(self.color_btn)
        self.form.addRow("Name", name_row)
        self.form.addRow("Status", self.status)
        self.form.addRow("", self.start)
        self.form.addRow("", self.deadline)
        self.form.addRow("Goal", self.description)
        if project:
            archive = QPushButton("Archive (hide everywhere)")
            archive.setToolTip("Keeps its history; unarchive from Edit → Archived")
            archive.clicked.connect(self._archive)
            self.form.addRow("", archive)
        self.archived = False

    def _paint_color(self) -> None:
        self.color_btn.setIcon(color_icon(self._color, 16))
        self.color_btn.setText("Colour")

    def _pick_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._color), self, "Project colour")
        if c.isValid():
            self._color = c.name()
            self._paint_color()

    def apply(self) -> None:
        kw = dict(status=self.status.currentData(), start=self.start.value(),
                  deadline=self.deadline.value(), description=self.description.toPlainText())
        if self.project:
            self.store.update_project(self.project.id, name=self.name.text(), color=self._color, **kw)
        else:
            self.result_id = self.store.add_project(self.name.text(), color=self._color, **kw).id

    def _archive(self) -> None:
        self.store.archive_project(self.project.id)
        self.archived = True
        self.accept()

    def delete_question(self) -> str:
        n = len(self.store.tasks_for(self.project.id))
        return (f"Delete “{self.project.name}” with its milestones and {n} task(s)?\n\n"
                "Past daily goals keep their text. This can't be undone; Archive keeps everything.")

    def remove(self) -> None:
        self.store.delete_project(self.project.id)


class MilestoneDialog(_EditDialog):
    def __init__(self, store: Store, parent, project_id: str, milestone: core.Milestone | None = None):
        super().__init__(parent, "Edit milestone" if milestone else "New milestone", deletable=milestone is not None)
        self.store, self.project_id, self.milestone = store, project_id, milestone
        today = store.today()
        self.title = QLineEdit(milestone.title if milestone else "")
        self.title.setPlaceholderText("A bigger goal, e.g. 'First draft finished'")
        self.start = OptionalDate("Start", milestone.start_date if milestone else None, today)
        self.due = OptionalDate("Due", milestone.due_date if milestone else today + timedelta(days=14),
                                today + timedelta(days=14))
        self.reached = QCheckBox("Reached")
        self.reached.setChecked(bool(milestone and milestone.done))
        self.note = self.note_edit(milestone.note if milestone else "")
        self.form.addRow("Title", self.title)
        self.form.addRow("", self.start)
        self.form.addRow("", self.due)
        if milestone:
            self.form.addRow("", self.reached)
        self.form.addRow("Note", self.note)

    def apply(self) -> None:
        if self.milestone:
            self.store.update_milestone(self.milestone.id, title=self.title.text(), start=self.start.value(),
                                        due=self.due.value(), note=self.note.toPlainText(),
                                        done=self.reached.isChecked())
        else:
            self.store.add_milestone(self.project_id, self.title.text(), start=self.start.value(),
                                     due=self.due.value(), note=self.note.toPlainText())

    def delete_question(self) -> str:
        return f"Delete milestone “{self.milestone.title}”? Its tasks stay, without a milestone."

    def remove(self) -> None:
        self.store.delete_milestone(self.milestone.id)


class TaskDialog(_EditDialog):
    def __init__(self, store: Store, parent, task: core.Task):
        super().__init__(parent, "Edit task", deletable=True)
        self.store, self.task = store, task
        today = store.today()
        self.title = QLineEdit(task.title)
        self.milestone = QComboBox()
        self.milestone.addItem("No milestone", None)
        for m in store.milestones_for(task.project_id):
            self.milestone.addItem(m.title, m.id)
        self.milestone.setCurrentIndex(max(self.milestone.findData(task.milestone_id), 0))
        self.status = QComboBox()
        for k, v in TASK_LABEL.items():
            self.status.addItem(v, k)
        self.status.setCurrentIndex(self.status.findData(task.status))
        self.start = OptionalDate("Start", task.start_date, today)
        self.due = OptionalDate("Due", task.due_date, today + timedelta(days=3))
        self.note = self.note_edit(task.note)
        self.form.addRow("Task", self.title)
        self.form.addRow("Milestone", self.milestone)
        self.form.addRow("Status", self.status)
        self.form.addRow("", self.start)
        self.form.addRow("", self.due)
        self.form.addRow("Note", self.note)

    def apply(self) -> None:
        self.store.update_task(self.task.id, title=self.title.text(), milestone_id=self.milestone.currentData(),
                               status=self.status.currentData(), start=self.start.value(),
                               due=self.due.value(), note=self.note.toPlainText())

    def delete_question(self) -> str:
        return f"Delete task “{self.task.title}”?"

    def remove(self) -> None:
        self.store.delete_task(self.task.id)


class NoteDialog(QDialog):
    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self.edit = QPlainTextEdit(text)
        self.edit.setPlaceholderText("What happened, what's next, links…")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.edit)
        lay.addWidget(buttons)

    def text(self) -> str:
        return self.edit.toPlainText()

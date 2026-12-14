#!/usr/bin/env python3
"""Project Counter: a tray app for personal projects. Each day you pick a few goals (tasks
from your projects, or quick one-off goals) and tick them off; projects have milestones,
tasks, deadlines and a Gantt timeline. Unfinished goals are offered again the next morning.

Left-click the tray icon to open the window.
"""
from __future__ import annotations

import os
import sys
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QFont, QPainter, QPen
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

import core
import obsidian
import review
import storage_ui
from core import ModelError, Store, UnsupportedVersion, default_data_path, summarize, week_days, week_start
from gantt import ZOOMS, GanttView
from ui_common import (
    ACCENT,
    BAD,
    GOOD,
    STATUS_LABEL,
    TASK_COLOR,
    TASK_LABEL,
    WARN,
    CappedScroll,
    Job,
    MilestoneDialog,
    NoteDialog,
    ProjectDialog,
    StatTile,
    TaskDialog,
    bold_font,
    color_icon,
    dot,
    draw_gold_star,
    due_html,
    esc,
    muted,
    star_path,
    tray_icon,
)

APP_NAME = "Project Counter"
INSTANCE_NAME = f"project-counter-{os.getuid()}"
CONSOLE_KEYS_URL = "https://platform.claude.com/keys/api-keys"
WINDOW_W = 640
REVIEW_MODELS = [("claude-opus-5-5", "Claude Opus 5.5"), ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
                 ("claude-haiku-5-5", "Claude Haiku 5.5")]


def small_button(text: str, tip: str = "") -> QToolButton:
    b = QToolButton()
    b.setText(text)
    b.setAutoRaise(True)
    if tip:
        b.setToolTip(tip)
    return b


def wrap_label(text: str = "", gray: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setTextFormat(Qt.RichText)
    if gray:
        lbl.setStyleSheet("color: gray;")
    return lbl


def clear_layout(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def section(title: str) -> QLabel:
    lbl = QLabel(title)
    lbl.setFont(bold_font(lbl, 1))
    return lbl


# ---- Today tab ----------------------------------------------------------------------


class GoalRow(QWidget):
    def __init__(self, panel: "TodayPanel", g: dict):
        super().__init__()
        self.panel, self.g = panel, g
        store = panel.store
        p = store.project(g.get("project_id"))
        self.check = QCheckBox(g["text"])
        self.check.setChecked(bool(g.get("done")))
        if g.get("done"):
            f = self.check.font()
            f.setStrikeOut(True)
            self.check.setFont(f)
            self.check.setStyleSheet("color: gray;")
        self.check.toggled.connect(lambda on: panel.tick(g["id"], on))
        chip = QLabel(f"{dot(p.color)} {esc(p.name)}" if p else muted("(deleted)"))
        chip.setStyleSheet("color: gray;")
        t = store.task(g.get("task_id"))
        extra = []
        if g.get("carried"):
            extra.append(f"<span style='color:{WARN}' title='Carried over from earlier days'>↻{g['carried']}</span>")
        if t and t.due_date and not t.done:
            extra.append(due_html(t.due_date, store.today()))
        info = QLabel("  ".join(extra))
        note_btn = small_button("✎" + ("•" if g.get("note") else ""), g.get("note") or "Add a note")
        note_btn.clicked.connect(lambda: panel.edit_note(g["id"]))
        up = small_button("▲", "Move up")
        up.clicked.connect(lambda: panel.move(g["id"], -1))
        rm = small_button("✕", "Remove from today")
        rm.clicked.connect(lambda: panel.remove(g["id"]))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.check, 1)
        lay.addWidget(info)
        lay.addWidget(chip)
        lay.addWidget(note_btn)
        lay.addWidget(up)
        lay.addWidget(rm)


class TodayPanel(QWidget):
    """Today's goals, yesterday's leftovers (Keep / Drop) and the add row."""

    def __init__(self, win: "CounterWindow"):
        super().__init__()
        self.win, self.store = win, win.store
        self.title = QLabel("Today")
        self.title.setFont(bold_font(self, 3))
        self.summary = QLabel()
        self.date_label = QLabel()
        head = QHBoxLayout()
        head.addWidget(self.title)
        head.addWidget(self.summary)
        head.addStretch()
        head.addWidget(self.date_label)

        # leftovers
        self.left_box = QFrame()
        self.left_box.setObjectName("left")
        self.left_box.setStyleSheet(f"#left {{ border: 1px solid {WARN}; border-radius: 6px; }}")
        self.left_rows = QVBoxLayout()
        self.left_rows.setSpacing(2)
        keep_all, drop_all = QPushButton("Keep all"), QPushButton("Drop all")
        keep_all.clicked.connect(lambda: self._leftovers_all(True))
        drop_all.clicked.connect(lambda: self._leftovers_all(False))
        left_head = QLabel("<b>Unfinished from before</b> · keep them for today?")
        lb = QHBoxLayout()
        lb.addStretch()
        lb.addWidget(keep_all)
        lb.addWidget(drop_all)
        left_lay = QVBoxLayout(self.left_box)
        left_lay.addWidget(left_head)
        left_lay.addLayout(self.left_rows)
        left_lay.addLayout(lb)

        self.rows = QVBoxLayout()
        self.rows.setSpacing(2)
        self.empty = wrap_label("", gray=True)

        # add row
        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(130)
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        self.goal_edit = QLineEdit()
        self.goal_edit.setPlaceholderText("Add a goal for today… (type to pick an open task)")
        self.goal_edit.returnPressed.connect(self._add_typed)
        self.completer = QCompleter([], self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchContains)
        self.goal_edit.setCompleter(self.completer)
        add = QPushButton("+")
        add.setFixedWidth(32)
        add.clicked.connect(self._add_typed)
        self.tasks_btn = QPushButton("From tasks ▾")
        self.tasks_btn.setToolTip("Pick open tasks from any project")
        self.tasks_menu = QMenu(self)
        self.tasks_menu.aboutToShow.connect(self._fill_tasks_menu)
        self.tasks_btn.setMenu(self.tasks_menu)
        add_row = QHBoxLayout()
        add_row.addWidget(self.project_combo)
        add_row.addWidget(self.goal_edit, 1)
        add_row.addWidget(add)
        add_row.addWidget(self.tasks_btn)
        self.add_widget = QWidget()
        self.add_widget.setLayout(add_row)
        add_row.setContentsMargins(0, 0, 0, 0)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(head)
        lay.addWidget(self.left_box)
        lay.addWidget(self.empty)
        lay.addLayout(self.rows)
        lay.addSpacing(6)
        lay.addWidget(self.add_widget)

    # -- data --

    def refresh(self) -> None:
        store = self.store
        today = store.today()
        st = store.day_status(today)
        self.date_label.setText(muted(f"{today:%A, %d %b %Y}"))
        self.summary.setText("<b style='color:#ca8a04'>★ all done</b>" if st.star
                             else muted(f"{st.done}/{st.total} done") if st.total else "")

        clear_layout(self.left_rows)
        lefts = store.leftovers()
        for d, g in lefts:
            p = store.project(g.get("project_id"))
            row = QHBoxLayout()
            when = "yesterday" if d == today - timedelta(days=1) else f"{d:%a %d %b}"
            lbl = QLabel(f"{dot(p.color) if p else ''} {esc(g['text'])} {muted('· ' + when)}"
                         + (f" <span style='color:{WARN}'>↻{g['carried']}</span>" if g.get("carried") else ""))
            lbl.setWordWrap(True)
            keep, drop = QPushButton("Keep"), QPushButton("Drop")
            keep.clicked.connect(lambda _c=False, gid=g["id"]: self._leftover(gid, True))
            drop.clicked.connect(lambda _c=False, gid=g["id"]: self._leftover(gid, False))
            row.addWidget(lbl, 1)
            row.addWidget(keep)
            row.addWidget(drop)
            self.left_rows.addLayout(row)
        self.left_box.setVisible(bool(lefts))

        clear_layout(self.rows)
        goals = store.goals(today)
        for g in goals:
            self.rows.addWidget(GoalRow(self, g))
        has_projects = bool(store.open_projects())
        if not has_projects:
            self.empty.setText("No projects yet. Create one in the <b>Projects</b> tab, then plan your day here.")
        elif not goals:
            self.empty.setText("No goals for today yet. Type one below, or pick from <b>From tasks</b>.")
        self.empty.setVisible(not goals)
        self.add_widget.setEnabled(has_projects)

        current = self.project_combo.currentData()
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        for p in store.open_projects():
            self.project_combo.addItem(color_icon(p.color), p.name, p.id)
        idx = self.project_combo.findData(current)
        self.project_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.project_combo.blockSignals(False)
        self._project_changed()

    def _project_changed(self, *_a) -> None:
        pid = self.project_combo.currentData()
        today_tasks = {g.get("task_id") for g in self.store.goals()}
        titles = [t.title for t in self.store.open_tasks(pid) if t.id not in today_tasks] if pid else []
        self.completer.model().setStringList(titles)

    def _fill_tasks_menu(self) -> None:
        self.tasks_menu.clear()
        today_tasks = {g.get("task_id") for g in self.store.goals()}
        any_task = False
        for p in self.store.open_projects():
            ts = [t for t in self.store.tasks_for(p.id) if not t.done and t.id not in today_tasks]
            if not ts:
                continue
            any_task = True
            sub = self.tasks_menu.addMenu(color_icon(p.color), p.name)
            for t in ts:
                due = f"  ·  {core.days_left_text(t.due_date, self.store.today())}" if t.due_date else ""
                act = sub.addAction(("▶ " if t.status == "doing" else "") + t.title + due)
                act.triggered.connect(lambda _c=False, pid=p.id, tid=t.id: self._add(pid, task_id=tid))
        if not any_task:
            a = self.tasks_menu.addAction("No open tasks. Add some in the Projects tab.")
            a.setEnabled(False)

    # -- actions --

    def _add_typed(self) -> None:
        pid = self.project_combo.currentData()
        text = self.goal_edit.text().strip()
        if not pid or not text:
            return
        match = next((t for t in self.store.open_tasks(pid) if t.title.lower() == text.lower()), None)
        if self._add(pid, text=text, task_id=match.id if match else None):
            self.goal_edit.clear()
            self.goal_edit.setFocus()

    def _add(self, pid: str, text: str = "", task_id: str | None = None) -> bool:
        try:
            self.store.add_goal(pid, text, task_id=task_id)
        except ModelError as e:
            self.win.set_status(str(e), error=True)
            return False
        self.win.after_change("Added")
        return True

    def tick(self, gid: str, on: bool) -> None:
        try:
            g = self.store.set_goal_done(gid, on)
        except ModelError as e:
            self.win.set_status(str(e), error=True)
            return
        st = self.store.day_status(self.store.today())
        msg = "★ All of today's goals done!" if st.star else (f"Done: {g['text']}" if on else "Unticked")
        QTimer.singleShot(0, lambda: self.win.after_change(msg))  # not while the checkbox is emitting

    def edit_note(self, gid: str) -> None:
        found = self.store.find_goal(gid)
        if not found:
            return
        dlg = NoteDialog(self, f"Note · {found[1]['text']}", found[1].get("note", ""))
        if dlg.exec() == QDialog.Accepted:
            try:
                self.store.set_goal_note(gid, dlg.text())
            except ModelError as e:
                self.win.set_status(str(e), error=True)
                return
            self.win.after_change("Note saved")

    def move(self, gid: str, delta: int) -> None:
        self.store.move_goal(gid, delta)
        self.win.refresh()

    def remove(self, gid: str) -> None:
        self.store.remove_goal(gid)
        QTimer.singleShot(0, lambda: self.win.after_change("Removed"))

    def _leftover(self, gid: str, keep: bool) -> None:
        try:
            if keep:
                self.store.keep_leftover(gid)
            else:
                self.store.drop_leftover(gid)
        except ModelError as e:
            self.win.set_status(str(e), error=True)
        QTimer.singleShot(0, lambda: self.win.after_change("Kept for today" if keep else "Dropped"))

    def _leftovers_all(self, keep: bool) -> None:
        for _d, g in self.store.leftovers():
            if keep:
                self.store.keep_leftover(g["id"])
            else:
                self.store.drop_leftover(g["id"])
        QTimer.singleShot(0, lambda: self.win.after_change("Kept all for today" if keep else "Dropped all"))

    def focus_input(self) -> None:
        if self.add_widget.isEnabled():
            self.goal_edit.setFocus()


# ---- Projects tab ---------------------------------------------------------------------


class ClickFrame(QFrame):
    def __init__(self, on_click):
        super().__init__()
        self.on_click = on_click
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.on_click()


def progress_bar(fraction: float, color: str, height: int = 8) -> QProgressBar:
    bar = QProgressBar()
    bar.setRange(0, 1000)
    bar.setValue(int(1000 * fraction))
    bar.setTextVisible(False)
    bar.setFixedHeight(height)
    bar.setStyleSheet(f"QProgressBar {{ border: none; border-radius: {height // 2}px; "
                      f"background: rgba(127,127,127,50); }} "
                      f"QProgressBar::chunk {{ border-radius: {height // 2}px; background: {color}; }}")
    return bar


class ProjectsPanel(QWidget):
    """A list of project cards; click one for its milestones and task checklist."""

    def __init__(self, win: "CounterWindow"):
        super().__init__()
        self.win, self.store = win, win.store
        self.current: str | None = None
        self.show_done_tasks = False
        self.stack = QStackedWidget()

        # list page
        title = QLabel("Projects")
        title.setFont(bold_font(self, 3))
        self.show_finished = QCheckBox("Show finished")
        self.show_finished.toggled.connect(lambda _on: self.refresh(fit=True))
        new_btn = QPushButton("+ New project")
        new_btn.clicked.connect(self.new_project)
        head = QHBoxLayout()
        head.addWidget(title)
        head.addStretch()
        head.addWidget(self.show_finished)
        head.addWidget(new_btn)
        self.cards_box = QVBoxLayout()
        self.cards_box.setSpacing(6)
        cards = QWidget()
        cards_lay = QVBoxLayout(cards)
        cards_lay.setContentsMargins(0, 0, 4, 0)
        cards_lay.addLayout(self.cards_box)
        cards_lay.addStretch()
        self.list_empty = wrap_label("No projects yet. Make one with <b>+ New project</b>: give it a "
                                     "deadline, break it into milestones (bigger goals) and tasks, then "
                                     "pick a few tasks each day in <b>Today</b>.", gray=True)
        list_page = QWidget()
        lp = QVBoxLayout(list_page)
        lp.setContentsMargins(0, 0, 0, 0)
        lp.addLayout(head)
        lp.addWidget(self.list_empty)
        lp.addWidget(CappedScroll(cards, 560))

        # detail page
        back = QPushButton("◀ All projects")
        back.clicked.connect(self.show_list)
        self.d_title = QLabel()
        self.d_title.setFont(bold_font(self, 3))
        edit_btn = QPushButton("Edit…")
        edit_btn.clicked.connect(lambda: self.edit_project(self.current))
        d_head = QHBoxLayout()
        d_head.addWidget(back)
        d_head.addWidget(self.d_title, 1)
        d_head.addWidget(edit_btn)
        self.d_info = wrap_label()
        self.d_desc = wrap_label(gray=True)
        self.d_bar_box = QVBoxLayout()

        self.ms_box = QVBoxLayout()
        self.ms_box.setSpacing(2)
        add_ms = QPushButton("+ Milestone")
        add_ms.clicked.connect(self.new_milestone)
        ms_head = QHBoxLayout()
        ms_head.addWidget(section("Milestones"))
        ms_head.addStretch()
        ms_head.addWidget(add_ms)

        self.task_edit = QLineEdit()
        self.task_edit.setPlaceholderText("New task… (Enter)")
        self.task_edit.returnPressed.connect(self.add_task)
        self.task_ms = QComboBox()
        self.task_done_toggle = QCheckBox("Show done")
        self.task_done_toggle.toggled.connect(self._toggle_done)
        t_head = QHBoxLayout()
        t_head.addWidget(section("Tasks"))
        t_head.addStretch()
        t_head.addWidget(self.task_done_toggle)
        t_add = QHBoxLayout()
        t_add.addWidget(self.task_edit, 1)
        t_add.addWidget(self.task_ms)
        self.tasks_box = QVBoxLayout()
        self.tasks_box.setSpacing(1)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 4, 0)
        bl.addWidget(self.d_info)
        bl.addLayout(self.d_bar_box)
        bl.addWidget(self.d_desc)
        bl.addSpacing(6)
        bl.addLayout(ms_head)
        bl.addLayout(self.ms_box)
        bl.addSpacing(6)
        bl.addLayout(t_head)
        bl.addLayout(t_add)
        bl.addLayout(self.tasks_box)
        bl.addStretch()
        detail_page = QWidget()
        dp = QVBoxLayout(detail_page)
        dp.setContentsMargins(0, 0, 0, 0)
        dp.addLayout(d_head)
        dp.addWidget(CappedScroll(body, 560))

        self.stack.addWidget(list_page)
        self.stack.addWidget(detail_page)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)

    # Report only the current page's height, so the window fits it.
    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        page = self.stack.currentWidget()
        h = page.heightForWidth(w) if page.hasHeightForWidth() else -1
        return max(h if h > 0 else page.sizeHint().height(), page.minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self.heightForWidth(max(self.width(), 300)))

    # -- navigation --

    def show_list(self) -> None:
        self.current = None
        self.refresh(fit=True)

    def open(self, pid: str) -> None:
        self.current = pid
        self.task_done_toggle.blockSignals(True)
        self.task_done_toggle.setChecked(False)
        self.task_done_toggle.blockSignals(False)
        self.show_done_tasks = False
        self.refresh(fit=True)

    def _toggle_done(self, on: bool) -> None:
        self.show_done_tasks = on
        self.refresh(fit=True)

    def refresh(self, fit: bool = False) -> None:
        if self.current and not self.store.project(self.current):
            self.current = None
        if self.current:
            self._fill_detail()
            self.stack.setCurrentIndex(1)
        else:
            self._fill_list()
            self.stack.setCurrentIndex(0)
        if fit:
            self.win.fit_soon()

    def _fill_list(self) -> None:
        clear_layout(self.cards_box)
        store, today = self.store, self.store.today()
        projects = store.visible_projects(include_done=self.show_finished.isChecked())
        for p in projects:
            card = ClickFrame(lambda pid=p.id: self.open(pid))
            card.setObjectName("card")
            card.setStyleSheet("#card { border: 1px solid rgba(127,127,127,70); border-left: 4px solid "
                               f"{p.color}; border-radius: 6px; }}")
            pr = store.project_progress(p.id)
            name = QLabel(f"<b>{esc(p.name)}</b>" + (f"  {muted(STATUS_LABEL[p.status])}" if p.status != "active" else ""))
            due = QLabel(due_html(p.deadline_date, today, p.status == "done") or muted("no deadline"))
            top = QHBoxLayout()
            top.addWidget(name, 1)
            top.addWidget(due)
            nxt = next((m for m in store.milestones_for(p.id) if not m.done), None)
            bits = [f"{pr.done}/{pr.total} tasks" if pr.total else "no tasks yet"]
            if nxt:
                bits.append(f"next ◆ {esc(nxt.title)}" + (f" ({due_html(nxt.due_date, today)})" if nxt.due_date else ""))
            doing = [t for t in store.tasks_for(p.id) if t.status == "doing"]
            if doing:
                bits.append(f"doing: {esc(doing[0].title)}" + (f" +{len(doing) - 1}" if len(doing) > 1 else ""))
            info = wrap_label(muted(" · ").join(bits), gray=False)
            info.setStyleSheet("color: gray;")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 6, 10, 8)
            cl.setSpacing(3)
            cl.addLayout(top)
            cl.addWidget(progress_bar(pr.fraction, p.color if p.status != "done" else GOOD))
            cl.addWidget(info)
            self.cards_box.addWidget(card)
        self.list_empty.setVisible(not projects)

    def _fill_detail(self) -> None:
        store, today = self.store, self.store.today()
        p = store.project(self.current)
        pr = store.project_progress(p.id)
        self.d_title.setText(f"{dot(p.color)} {esc(p.name)}")
        bits = [f"<b>{STATUS_LABEL[p.status]}</b>"]
        if p.start_date:
            bits.append(f"started {p.start_date:%d %b %Y}")
        if p.deadline_date:
            bits.append(f"deadline {p.deadline_date:%d %b %Y} ({due_html(p.deadline_date, today, p.status == 'done')})")
        else:
            bits.append("no deadline")
        bits.append(f"{pr.done}/{pr.total} tasks done" if pr.total else "no tasks yet")
        self.d_info.setText(" · ".join(bits))
        clear_layout(self.d_bar_box)
        self.d_bar_box.addWidget(progress_bar(pr.fraction, p.color, 10))
        self.d_desc.setText(esc(p.description).replace("\n", "<br>"))
        self.d_desc.setVisible(bool(p.description))

        # milestones
        clear_layout(self.ms_box)
        ms = store.milestones_for(p.id)
        if not ms:
            self.ms_box.addWidget(wrap_label("Break the project into bigger goals, each with a due date. "
                                             "Tasks can belong to a milestone.", gray=True))
        for m in ms:
            mp = store.milestone_progress(m.id)
            row = QHBoxLayout()
            cb = QCheckBox(("◆ " if not m.done else "✓ ") + m.title)
            cb.setChecked(m.done)
            cb.toggled.connect(lambda on, mid=m.id: self._milestone_done(mid, on))
            row.addWidget(cb, 1)
            bar = progress_bar(mp.fraction, p.color, 6)
            bar.setFixedWidth(90)
            bar.setToolTip(f"{mp.done}/{mp.total} tasks")
            row.addWidget(bar)
            row.addWidget(QLabel(muted(f"{mp.done}/{mp.total}")))
            due = QLabel(due_html(m.due_date, today, m.done) or muted("no date"))
            due.setMinimumWidth(80)
            due.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(due)
            e = small_button("✎", "Edit milestone")
            e.clicked.connect(lambda _c=False, mid=m.id: self.edit_milestone(mid))
            row.addWidget(e)
            self.ms_box.addLayout(row)

        # task milestone picker
        cur = self.task_ms.currentData()
        self.task_ms.clear()
        self.task_ms.addItem("No milestone", None)
        for m in ms:
            if not m.done:
                self.task_ms.addItem("◆ " + m.title, m.id)
        i = self.task_ms.findData(cur)
        self.task_ms.setCurrentIndex(i if i >= 0 else 0)

        # tasks, grouped by milestone
        clear_layout(self.tasks_box)
        today_tasks = {g.get("task_id") for g in store.goals()}
        all_tasks = store.tasks_for(p.id)
        n_done = sum(t.done for t in all_tasks)
        self.task_done_toggle.setText(f"Show done ({n_done})")
        groups = [(m.title, m.id) for m in ms] + [("No milestone", None)]
        shown = 0
        for title, mid in groups:
            ts = [t for t in store.tasks_for(p.id, mid) if self.show_done_tasks or not t.done]
            if not ts:
                continue
            if len(groups) > 1:
                self.tasks_box.addWidget(QLabel(muted(("◆ " if mid else "") + esc(title))))
            for t in ts:
                self.tasks_box.addWidget(self._task_row(t, today, t.id in today_tasks))
                shown += 1
        if not all_tasks:
            self.tasks_box.addWidget(wrap_label("No tasks yet. Type one above and press Enter.", gray=True))
        elif not shown:
            self.tasks_box.addWidget(wrap_label("All tasks done. 🎉", gray=True))

    def _task_row(self, t: core.Task, today: date, on_today: bool) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(12, 0, 0, 0)
        cb = QCheckBox(t.title)
        cb.setChecked(t.done)
        if t.done:
            f = cb.font()
            f.setStrikeOut(True)
            cb.setFont(f)
            cb.setStyleSheet("color: gray;")
        cb.toggled.connect(lambda on, tid=t.id: self._task_done(tid, on))
        row.addWidget(cb, 1)
        if t.note:
            n = QLabel("📝")
            n.setToolTip(esc(t.note))
            row.addWidget(n)
        if not t.done:
            st = QPushButton(TASK_LABEL[t.status])
            st.setFlat(True)
            st.setToolTip("Click to switch To do ↔ Doing")
            st.setStyleSheet(f"color: {TASK_COLOR[t.status]}; font-weight: bold; padding: 0 4px;")
            st.clicked.connect(lambda _c=False, tid=t.id, s=t.status: self._cycle(tid, s))
            row.addWidget(st)
        due = QLabel(due_html(t.due_date, today, t.done))
        row.addWidget(due)
        if not t.done:
            td = small_button("☀" if not on_today else "✓☀",
                              "On today's list" if on_today else "Add to today's goals")
            td.setEnabled(not on_today)
            td.clicked.connect(lambda _c=False, tid=t.id: self._to_today(tid))
            row.addWidget(td)
        e = small_button("✎", "Edit task (dates, milestone, note)")
        e.clicked.connect(lambda _c=False, tid=t.id: self.edit_task(tid))
        row.addWidget(e)
        return w

    # -- actions --

    def new_project(self) -> None:
        dlg = ProjectDialog(self.store, self)
        if dlg.exec() == QDialog.Accepted and dlg.result_id:
            self.win.after_change("Project created")
            self.open(dlg.result_id)

    def edit_project(self, pid: str | None) -> None:
        p = self.store.project(pid)
        if not p:
            return
        dlg = ProjectDialog(self.store, self, p)
        if dlg.exec() == QDialog.Accepted:
            if dlg.deleted or dlg.archived:
                self.current = None
            self.win.after_change("Deleted" if dlg.deleted else "Archived" if dlg.archived else "Saved")
            self.refresh(fit=True)

    def new_milestone(self) -> None:
        if MilestoneDialog(self.store, self, self.current).exec() == QDialog.Accepted:
            self.win.after_change("Milestone added")

    def edit_milestone(self, mid: str) -> None:
        m = self.store.milestone(mid)
        if m and MilestoneDialog(self.store, self, m.project_id, m).exec() == QDialog.Accepted:
            self.win.after_change("Saved")

    def edit_task(self, tid: str) -> None:
        t = self.store.task(tid)
        if t and TaskDialog(self.store, self, t).exec() == QDialog.Accepted:
            self.win.after_change("Saved")

    def add_task(self) -> None:
        text = self.task_edit.text().strip()
        if not text or not self.current:
            return
        try:
            self.store.add_task(self.current, text, milestone_id=self.task_ms.currentData())
        except ModelError as e:
            self.win.set_status(str(e), error=True)
            return
        self.task_edit.clear()
        self.win.after_change("Task added")
        self.task_edit.setFocus()

    def _task_done(self, tid: str, on: bool) -> None:
        self.store.set_task_status(tid, "done" if on else "doing")
        QTimer.singleShot(0, lambda: self.win.after_change("Task done" if on else "Reopened"))

    def _cycle(self, tid: str, status: str) -> None:
        self.store.set_task_status(tid, "doing" if status == "todo" else "todo")
        self.win.refresh()

    def _milestone_done(self, mid: str, on: bool) -> None:
        self.store.set_milestone_done(mid, on)
        QTimer.singleShot(0, lambda: self.win.after_change("◆ Milestone reached!" if on else "Milestone reopened"))

    def _to_today(self, tid: str) -> None:
        t = self.store.task(tid)
        try:
            self.store.add_goal(t.project_id, task_id=tid)
        except ModelError as e:
            self.win.set_status(str(e), error=True)
            return
        self.win.after_change(f"Added to today: {t.title}")


# ---- Timeline tab -----------------------------------------------------------------------


class TimelinePanel(QWidget):
    def __init__(self, win: "CounterWindow"):
        super().__init__()
        self.win = win
        self.gantt = GanttView(win.store, self._edit, on_resized=win.fit_soon)
        title = QLabel("Timeline")
        title.setFont(bold_font(self, 3))
        head = QHBoxLayout()
        head.addWidget(title)
        head.addStretch()
        group = QButtonGroup(self)
        for name, ppd in ZOOMS.items():
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(ppd == self.gantt.px_per_day)
            b.clicked.connect(lambda _c=False, v=ppd: self.gantt.set_zoom(v))
            group.addButton(b)
            head.addWidget(b)
        today_btn = QPushButton("Today")
        today_btn.clicked.connect(lambda: self.gantt.scroll_to(win.store.today(), 0.25))
        head.addWidget(today_btn)
        opts = QHBoxLayout()
        self.done_cb = QCheckBox("Show finished")
        self.done_cb.toggled.connect(self._show_done)
        expand = QPushButton("Expand all")
        expand.clicked.connect(lambda: self._expand(True))
        collapse = QPushButton("Collapse all")
        collapse.clicked.connect(lambda: self._expand(False))
        opts.addWidget(wrap_label("Click a project to expand it · double-click to edit", gray=True), 1)
        opts.addWidget(self.done_cb)
        opts.addWidget(expand)
        opts.addWidget(collapse)
        self.empty = wrap_label("Nothing to show yet. Projects with a start and deadline, milestones and "
                                "tasks with due dates appear here.", gray=True)
        self.scroll = CappedScroll(self.gantt, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(head)
        lay.addLayout(opts)
        lay.addWidget(self.empty)
        lay.addWidget(self.scroll)

    def refresh(self) -> None:
        self.gantt.refresh()
        self.empty.setVisible(not self.gantt.rows)
        self.scroll.setVisible(bool(self.gantt.rows))

    def _show_done(self, on: bool) -> None:
        self.gantt.include_done = on
        self.refresh()
        self.win.fit_soon()

    def _expand(self, on: bool) -> None:
        self.gantt.expanded = {p.id for p in self.win.store.visible_projects(True)} if on else set()
        self.refresh()
        self.win.fit_soon()

    def _edit(self, row) -> None:
        pp = self.win.projects_panel
        if row.kind == "project":
            pp.edit_project(row.id)
        elif row.kind == "milestone":
            pp.edit_milestone(row.id)
        else:
            pp.edit_task(row.id)


# ---- History tab ------------------------------------------------------------------------


class HabitGrid(QWidget):
    """Rows = projects, columns = days. Cell = share of that project's goals done; the
    bottom row stars days where every goal was done."""

    CELL, GAP, HEADER, SEP = 18, 3, 30, 8
    DAYS = 21

    def __init__(self, store: Store, on_day_clicked):
        super().__init__()
        self.store, self.on_day_clicked = store, on_day_clicked
        self.end = store.today()
        self.rows: list[core.Project] = []
        self.name_w = 80
        self.setCursor(Qt.PointingHandCursor)
        self.recompute()

    def days(self) -> list[date]:
        return [self.end - timedelta(days=i) for i in range(self.DAYS - 1, -1, -1)]

    def shift(self, days: int) -> None:
        self.end = min(self.end + timedelta(days=days), self.store.today())
        self.recompute()

    def recompute(self) -> None:
        self.rows = self.store.projects_for_range(self.days())
        fm = self.fontMetrics()
        widest = max([fm.horizontalAdvance(p.name) for p in self.rows] + [fm.horizontalAdvance("All goals")])
        self.name_w = min(widest + 12, 150)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        step = self.CELL + self.GAP
        return QSize(self.name_w + self.DAYS * step, self.HEADER + (len(self.rows) + 1) * step + self.SEP)

    minimumSizeHint = sizeHint

    def _col_x(self, i: int) -> int:
        return self.name_w + i * (self.CELL + self.GAP)

    def _row_y(self, r: int) -> int:
        y = self.HEADER + r * (self.CELL + self.GAP)
        return y + self.SEP if r >= len(self.rows) else y

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        text = self.palette().windowText().color()
        mute = QColor(text)
        mute.setAlpha(90)
        faint = QColor(text)
        faint.setAlpha(40)
        today = self.store.today()
        days = self.days()
        c = self.CELL
        small = QFont(self.font())
        small.setPointSizeF(max(self.font().pointSizeF() - 1.5, 6))
        p.setFont(small)
        for i, d in enumerate(days):
            x = self._col_x(i)
            if i == 0 or d.day == 1:
                p.setPen(mute)
                p.drawText(QRectF(x, 0, 40, 14), Qt.AlignLeft | Qt.AlignVCenter, f"{d:%b}")
            p.setPen(QColor(ACCENT) if d == today else (mute if d.weekday() >= 5 else text))
            p.drawText(QRectF(x - 4, 14, c + 8, 14), Qt.AlignCenter, str(d.day))
        p.setFont(self.font())
        for r, proj in enumerate(self.rows):
            y = self._row_y(r)
            p.setPen(text if not proj.archived else mute)
            name = self.fontMetrics().elidedText(proj.name, Qt.ElideRight, self.name_w - 8)
            p.drawText(QRectF(0, y, self.name_w - 6, c), Qt.AlignLeft | Qt.AlignVCenter, name)
            for i, d in enumerate(days):
                rect = QRectF(self._col_x(i), y, c, c)
                st = self.store.day_status(d, proj.id)
                if not st.total:
                    p.setPen(Qt.NoPen)
                    p.setBrush(faint)
                    p.drawEllipse(rect.center(), 1.5, 1.5)
                elif st.done == 0:
                    p.setPen(QPen(mute, 1))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
                elif not st.star:
                    col = QColor(proj.color)
                    col.setAlpha(int(50 + 150 * st.fraction))
                    p.setPen(Qt.NoPen)
                    p.setBrush(col)
                    p.drawRoundedRect(rect, 4, 4)
                else:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(proj.color))
                    p.drawRoundedRect(rect, 4, 4)
                    p.setBrush(QColor("white"))
                    p.drawPath(star_path(rect.center().x(), rect.center().y() + 0.5, c * 0.36))
        sep_y = self._row_y(len(self.rows)) - self.SEP / 2 - self.GAP / 2
        p.setPen(QPen(faint, 1))
        p.drawLine(QPointF(0, sep_y), QPointF(self.width(), sep_y))
        y = self._row_y(len(self.rows))
        p.setPen(text)
        p.drawText(QRectF(0, y, self.name_w - 6, c), Qt.AlignLeft | Qt.AlignVCenter, "All goals")
        for i, d in enumerate(days):
            rect = QRectF(self._col_x(i), y, c, c)
            st = self.store.day_status(d)
            if st.star:
                draw_gold_star(p, rect.center().x(), rect.center().y() + 0.5, c * 0.55)
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(mute if st.done else faint)
                r = 1.5 + 4 * st.fraction
                p.drawEllipse(rect.center(), r, r)
        p.end()

    def _day_at(self, pos) -> date | None:
        if pos.x() < self.name_w or pos.y() < self.HEADER:
            return None
        i = int((pos.x() - self.name_w) // (self.CELL + self.GAP))
        days = self.days()
        return days[i] if 0 <= i < len(days) else None

    def event(self, e) -> bool:
        if e.type() == QEvent.ToolTip:
            d = self._day_at(e.pos())
            if d is None:
                QToolTip.hideText()
                return True
            st = self.store.day_status(d)
            lines = [f"<b>{d:%a %d %b %Y}</b>",
                     "★ All goals done" if st.star else (f"{st.done} / {st.total} goals done" if st.total else "No goals")]
            for g in self.store.goals(d)[:12]:
                lines.append(("✓ " if g.get("done") else "✗ ") + esc(g["text"]))
            lines.append("<i>Click to open the Obsidian note</i>")
            QToolTip.showText(e.globalPos(), "<br>".join(lines), self)
            return True
        return super().event(e)

    def mousePressEvent(self, e) -> None:
        d = self._day_at(e.position())
        if d is not None and e.button() == Qt.LeftButton:
            self.on_day_clicked(d)


class HistoryPanel(QWidget):
    def __init__(self, win: "CounterWindow"):
        super().__init__()
        self.win, self.store = win, win.store
        self.t_streak, self.t_best = StatTile("Current streak"), StatTile("Best streak")
        self.t_30, self.t_tasks = StatTile("Last 30 days"), StatTile("Tasks done")
        tiles = QHBoxLayout()
        for t in (self.t_streak, self.t_best, self.t_30, self.t_tasks):
            tiles.addWidget(t)
        self.coming = wrap_label()
        self.grid = HabitGrid(self.store, win.open_note_for)
        self.prev_btn, self.next_btn, today_btn = QPushButton("◀"), QPushButton("▶"), QPushButton("Today")
        for b in (self.prev_btn, self.next_btn):
            b.setFixedWidth(32)
        self.prev_btn.clicked.connect(lambda: self._page(-7))
        self.next_btn.clicked.connect(lambda: self._page(7))
        today_btn.clicked.connect(lambda: self._page(None))
        self.range_label = QLabel()
        head = QHBoxLayout()
        head.addWidget(QLabel(f"<b>Last {HabitGrid.DAYS} days</b>"))
        head.addWidget(self.range_label)
        head.addStretch()
        for b in (self.prev_btn, self.next_btn, today_btn):
            head.addWidget(b)
        foot = wrap_label("A ★ day is one where every daily goal was done. Missed or carried goals "
                          "keep their day unstarred.", gray=True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(tiles)
        lay.addWidget(self.coming)
        lay.addSpacing(6)
        lay.addLayout(head)
        lay.addWidget(self.grid, 0, Qt.AlignLeft)
        lay.addWidget(foot)

    def _page(self, delta: int | None) -> None:
        if delta is None:
            self.grid.end = self.store.today()
            self.grid.recompute()
        else:
            self.grid.shift(delta)
        self.refresh()

    def refresh(self) -> None:
        sm = summarize(self.store)
        self.t_streak.set(f"{sm.current_streak} ★", "days in a row")
        self.t_best.set(f"{sm.best_streak} ★", "days")
        self.t_30.set(f"{sm.stars_30} ★", f"{sm.rate_30:.0%} of goal days" if sm.rate_30 is not None else "no goal days yet")
        self.t_tasks.set(str(sm.tasks_done_7), "in the last 7 days")
        lines = []
        if sm.overdue:
            lines.append(f"<b style='color:{BAD}'>{sm.overdue} overdue</b> (tasks, milestones or deadlines)")
        if sm.due_soon:
            items = [f"{dot(p.color)} {esc(label)} {muted(f'· {d:%a %d %b}')}" for d, label, p in sm.due_soon[:6]]
            lines.append("<b>Due in the next 7 days</b><br>" + "<br>".join(items))
        self.coming.setText("<br>".join(lines))
        self.coming.setVisible(bool(lines))
        self.grid.recompute()
        days = self.grid.days()
        self.range_label.setText(muted(f"{days[0]:%d %b} – {days[-1]:%d %b}"))
        self.next_btn.setEnabled(self.grid.end < self.store.today())


# ---- Output tab -------------------------------------------------------------------------


class OutputPanel(QWidget):
    """One week at a time: Claude's weekly review, then what got done each day."""

    def __init__(self, win: "CounterWindow"):
        super().__init__()
        self.win, self.store = win, win.store
        self.reviews = review.ReviewStore(review.default_path())
        self.monday = week_start(self.store.today())
        self._job: Job | None = None

        self.week_label = QLabel()
        self.week_label.setFont(bold_font(self, 2))
        prev_b, next_b, this_b = QPushButton("◀"), QPushButton("▶"), QPushButton("This week")
        for b in (prev_b, next_b):
            b.setFixedWidth(32)
        self.next_b = next_b
        prev_b.clicked.connect(lambda: self._shift(-7))
        next_b.clicked.connect(lambda: self._shift(7))
        this_b.clicked.connect(lambda: self._shift(None))
        head = QHBoxLayout()
        head.addWidget(self.week_label)
        head.addStretch()
        for b in (prev_b, next_b, this_b):
            head.addWidget(b)

        self.review_status = wrap_label(gray=True)
        self.review_btn = QPushButton("Write review")
        self.review_btn.clicked.connect(self.write_review)
        rv_head = QHBoxLayout()
        rv_head.addWidget(section("Weekly review"))
        rv_head.addWidget(self.review_status, 1)
        rv_head.addWidget(self.review_btn)
        self.review_view = QTextBrowser()
        self.review_view.setOpenExternalLinks(True)
        self.review_view.setMinimumHeight(120)
        self.review_view.setMaximumHeight(260)

        self.log = QTextBrowser()
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(self._anchor)
        self.log.setMinimumHeight(180)
        self.log.setMaximumHeight(300)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(head)
        lay.addLayout(rv_head)
        lay.addWidget(self.review_view)
        lay.addWidget(section("Done this week"))
        lay.addWidget(self.log)

    def _shift(self, delta: int | None) -> None:
        cur = week_start(self.store.today())
        self.monday = cur if delta is None else min(self.monday + timedelta(days=delta), cur)
        self.refresh()

    def refresh(self) -> None:
        store, today = self.store, self.store.today()
        days = week_days(self.monday)
        this_week = self.monday == week_start(today)
        self.week_label.setText(("This week" if this_week else f"Week of {self.monday:%d %b %Y}")
                                + f"  {muted(f'{days[0]:%d %b} – {days[-1]:%d %b}')}")
        self.next_b.setEnabled(not this_week)

        # review
        payload = review.week_payload(store, self.monday)
        rec = self.reviews.get(self.monday)
        st = review.status(rec, payload)
        enabled = store.settings["review_enabled"]
        busy = self._job is not None
        self.review_view.setMaximumHeight(260 if rec else 70)
        self.review_view.setMinimumHeight(120 if rec else 50)
        if rec:
            self.review_view.setMarkdown(rec["text"])
        else:
            self.review_view.setHtml(muted(
                "Nothing logged this week yet." if review.is_empty(payload) else
                "Claude reads this week's goals, finished tasks, milestones and deadlines, and writes a short "
                "review per project plus next steps. It sends only those titles and notes."))
        when = ""
        if rec:
            try:
                when = f"written {datetime.fromisoformat(rec['updated']):%a %d %b %H:%M}"
            except (KeyError, ValueError):
                when = "written"
        self.review_status.setText(
            "writing…" if busy else
            ("off (Edit → Claude API)" if not enabled else
             f"{when} · <span style='color:{WARN}'>out of date</span>" if st == "stale" else when))
        self.review_btn.setText("Rewrite" if rec else "Write review")
        self.review_btn.setEnabled(enabled and not busy and not review.is_empty(payload))

        # day log
        parts = []
        for d in reversed(days):
            if d > today:
                continue
            act = store.activity(d)
            ds = store.day_status(d)
            star = " <span style='color:#ca8a04'>★</span>" if ds.star else ""
            head = f"<b>{d:%A %d %b}</b>{star}"
            if ds.total:
                head += " " + muted(f"· {ds.done}/{ds.total} goals")
            items = []
            goal_tasks = {g.get("task_id") for g in act["goals"]}
            for g in act["goals"]:
                p = store.project(g.get("project_id"))
                mark = (f"<span style='color:{GOOD}'>✓</span>" if g.get("done") else
                        muted("○") if d == today else f"<span style='color:{BAD}'>✗</span>")
                carried = f" <span style='color:{WARN}'>↻{g['carried']}</span>" if g.get("carried") else ""
                fate = muted(f" · {g['fate']}") if g.get("fate") and not g.get("done") else ""
                note = f"<br><span style='color: gray'>&nbsp;&nbsp;&nbsp;{esc(g['note']).replace(chr(10), '<br>&nbsp;&nbsp;&nbsp;')}</span>" if g.get("note") else ""
                items.append(f"{mark} {dot(p.color) if p else ''} {esc(g['text'])}{carried}{fate}{note}")
            for t in act["tasks_done"]:
                if t.id in goal_tasks:
                    continue
                p = store.project(t.project_id)
                items.append(f"<span style='color:{GOOD}'>✓</span> {dot(p.color) if p else ''} {esc(t.title)} {muted('· task')}")
            for m in act["milestones_done"]:
                p = store.project(m.project_id)
                items.append(f"◆ {dot(p.color) if p else ''} <b>{esc(m.title)}</b> {muted('· milestone reached')}")
            if not items:
                continue
            link = f" <a href='note:{d.isoformat()}'>note</a>" if store.settings["obsidian_enabled"] else ""
            parts.append(f"<p style='margin:6px 0 2px 0'>{head}{link}</p>" + "<br>".join(items))
        self.log.setHtml("".join(parts) or muted("Nothing done this week yet."))

    def _anchor(self, url: QUrl) -> None:
        s = url.toString()
        if s.startswith("note:"):
            self.win.open_note_for(date.fromisoformat(s[5:]))

    def write_review(self) -> None:
        key, _src = core.load_api_key()
        payload = review.week_payload(self.store, self.monday)
        model = self.store.settings["review_model"]
        monday = self.monday
        try:
            client = review.make_client(key)
        except review.ReviewError as e:
            self.win.set_status(str(e), error=True)
            return
        self._job = Job(lambda: review.write_review(client, payload, model), self, (review.ReviewError,))

        def done(rec):
            self._job = None
            self.reviews.put(monday, rec)
            self.win.set_status("Weekly review written")
            self.refresh()
            self.win.fit_soon()

        def failed(msg):
            self._job = None
            self.win.set_status(msg, error=True)
            self.refresh()

        self._job.done.connect(done)
        self._job.failed.connect(failed)
        self._job.start()
        self.refresh()


# ---- Edit tab ---------------------------------------------------------------------------


class SettingsPanel(QWidget):
    """Obsidian, Claude API, archived projects and storage."""

    def __init__(self, win: "CounterWindow"):
        super().__init__()
        self.win, self.store = win, win.store
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_obsidian_tab(), "Obsidian")
        self.tabs.addTab(self._build_claude_tab(), "Claude API")
        self.archived_page = QWidget()
        self.archived_lay = QVBoxLayout(self.archived_page)
        self.tabs.addTab(self.archived_page, "Archived")
        self.storage_panel = storage_ui.StoragePanel(self.store, self._storage_switched)
        self.tabs.addTab(self.storage_panel, "Storage")
        self.tabs.currentChanged.connect(lambda _i: win.fit_soon())
        self.error = QLabel()
        self.error.setStyleSheet(f"color: {BAD};")
        self.error.setWordWrap(True)
        save = QPushButton("Save")
        save.clicked.connect(self.save)
        bottom = QHBoxLayout()
        bottom.addWidget(self.error, 1)
        bottom.addWidget(save)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.tabs)
        lay.addLayout(bottom)
        self.reload()

    def _build_obsidian_tab(self) -> QWidget:
        self.ob_enabled = QCheckBox("Write a daily note to my Obsidian vault")
        self.ob_vault = QLineEdit()
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_vault)
        vault_row = QHBoxLayout()
        vault_row.addWidget(self.ob_vault, 1)
        vault_row.addWidget(browse)
        self.ob_folder = QLineEdit()
        rewrite = QPushButton("Rewrite all notes")
        rewrite.clicked.connect(self._rewrite_all)
        w = QWidget()
        form = QFormLayout(w)
        form.addRow(self.ob_enabled)
        form.addRow("Vault folder", vault_row)
        form.addRow("Notes folder", self.ob_folder)
        form.addRow(wrap_label("Each day gets one note listing its goals (done or not), finished tasks and "
                               "milestones, linked to a [[project]] page. Project Counter rewrites only the "
                               "block between its markers; anything you write below it is kept.", gray=True))
        form.addRow(rewrite)
        return w

    def _build_claude_tab(self) -> QWidget:
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText("sk-ant-…")
        show = QPushButton("Show")
        show.setCheckable(True)
        show.toggled.connect(lambda on: (self.api_key_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password),
                                         show.setText("Hide" if on else "Show")))
        get_key = QPushButton("Get a key…")
        get_key.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(CONSOLE_KEYS_URL)))
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(show)
        key_row.addWidget(get_key)
        self.key_source = wrap_label(gray=True)
        self.review_enabled = QCheckBox("Weekly review in the Output tab")
        self.model_combo = QComboBox()
        for mid, name in REVIEW_MODELS:
            self.model_combo.addItem(name, mid)
        self.test_btn = QPushButton("Test connection")
        self.test_btn.clicked.connect(self._test)
        self.test_result = wrap_label()
        test_row = QHBoxLayout()
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_result, 1)
        w = QWidget()
        form = QFormLayout(w)
        form.addRow("API key", key_row)
        form.addRow(self.key_source)
        form.addRow("Review", self.review_enabled)
        form.addRow("Model", self.model_combo)
        form.addRow(wrap_label("A review is one request (low effort) when you press Write review; nothing "
                               "is sent automatically. If the model declines, Claude's default fallback "
                               "model answers instead.", gray=True))
        form.addRow(test_row)
        return w

    def reload(self) -> None:
        s = self.store.settings
        self.ob_enabled.setChecked(bool(s["obsidian_enabled"]))
        self.ob_vault.setText(s["obsidian_vault"])
        self.ob_folder.setText(s["obsidian_folder"])
        key, source = core.load_api_key()
        self._loaded_key = key if source == "saved" else ""
        self.api_key_edit.setText(self._loaded_key)
        self.key_source.setText({
            "saved": f"Saved in {core.secrets_path()} (only you can read it). Never written to your projects or notes.",
            "environment": "Using ANTHROPIC_API_KEY from your environment. Paste a key to use a different one.",
        }.get(source, "No key yet. Create one in the Anthropic Console and paste it here."))
        self.review_enabled.setChecked(bool(s["review_enabled"]))
        self.model_combo.setCurrentIndex(max(self.model_combo.findData(s["review_model"]), 0))
        self._fill_archived()
        self.error.clear()

    def _fill_archived(self) -> None:
        clear_layout(self.archived_lay)
        arch = [p for p in self.store.projects if p.archived]
        if not arch:
            self.archived_lay.addWidget(wrap_label("No archived projects.", gray=True))
        for p in arch:
            row = QHBoxLayout()
            row.addWidget(QLabel(f"{dot(p.color)} {esc(p.name)}"), 1)
            b = QPushButton("Unarchive")
            b.clicked.connect(lambda _c=False, pid=p.id: self._unarchive(pid))
            row.addWidget(b)
            self.archived_lay.addLayout(row)
        self.archived_lay.addStretch()

    def _unarchive(self, pid: str) -> None:
        self.store.archive_project(pid, False)
        self._fill_archived()
        self.win.after_change("Unarchived")

    def _browse_vault(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose your Obsidian vault", self.ob_vault.text())
        if d:
            self.ob_vault.setText(d)

    def _obsidian_settings(self) -> dict:
        vault, folder = self.ob_vault.text().strip(), self.ob_folder.text().strip()
        if self.ob_enabled.isChecked():
            if not vault or not Path(vault).expanduser().is_dir():
                raise ValueError(f"Obsidian vault folder not found: {vault or '(empty)'}")
            fp = Path(folder or ".")
            if fp.is_absolute() or ".." in fp.parts:
                raise ValueError("Notes folder must be a folder inside the vault, e.g. 'Project Log'")
        return {"obsidian_enabled": self.ob_enabled.isChecked(), "obsidian_vault": vault, "obsidian_folder": folder}

    def _rewrite_all(self) -> None:
        try:
            settings = self._obsidian_settings()
            if not settings["obsidian_enabled"]:
                raise ValueError("Turn on the Obsidian note first")
            self.store.set_settings(**settings)
            n = obsidian.write_all(self.store)
        except (OSError, ValueError) as e:
            self.error.setText(str(e))
            return
        self.error.clear()
        QMessageBox.information(self, APP_NAME, f"Wrote {n} daily note(s).")

    def _test(self) -> None:
        key = self.api_key_edit.text().strip() or core.load_api_key()[0]
        model = self.model_combo.currentData()
        try:
            client = review.make_client(key)
        except review.ReviewError as e:
            self.test_result.setText(f"<span style='color:{BAD}'>{esc(str(e))}</span>")
            return
        self.test_btn.setEnabled(False)
        self.test_result.setText(muted("Testing…"))
        job = Job(lambda: review.test_connection(client, model), self, (review.ReviewError,))
        self._test_job = job

        def ok(name):
            self.test_btn.setEnabled(True)
            self.test_result.setText(f"<span style='color:{GOOD}'>✓ Connected. {esc(name)} is available.</span>")

        def fail(msg):
            self.test_btn.setEnabled(True)
            self.test_result.setText(f"<span style='color:{BAD}'>{esc(msg)}</span>")

        job.done.connect(ok)
        job.failed.connect(fail)
        job.start()

    def save(self) -> None:
        try:
            settings = self._obsidian_settings()
            self.store.set_settings(**settings, review_enabled=self.review_enabled.isChecked(),
                                    review_model=self.model_combo.currentData())
            new_key = self.api_key_edit.text().strip()
            if new_key != self._loaded_key:
                core.save_api_key(new_key)
        except (ValueError, OSError) as e:
            self.error.setText(str(e))
            return
        self.reload()
        self.win.set_status("Saved")
        err = self.win.write_note(self.store.today())
        if err:
            self.win.set_status(f"Saved, but the Obsidian note failed: {err}", error=True)

    def _storage_switched(self, root: Path, moved: bool) -> None:
        if moved:
            self.store.path = default_data_path()
            self.win.output_panel.reviews.path = review.default_path()
        QMessageBox.information(self, APP_NAME, f"Your data is now in:\n{root}\n\n{APP_NAME} will restart.")
        storage_ui.restart_app()


# ---- window -------------------------------------------------------------------------------


class TabView(QWidget):
    """Tab bar + stacked pages; the window sizes to the current page only."""

    def __init__(self):
        super().__init__()
        self.bar = QTabBar()
        self.bar.setExpanding(False)
        self.stack = QStackedWidget()
        self.stack.setFrameShape(QFrame.StyledPanel)
        self.bar.currentChanged.connect(self.stack.setCurrentIndex)
        self.currentChanged = self.bar.currentChanged
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.bar)
        lay.addWidget(self.stack)

    def addTab(self, page: QWidget, name: str) -> None:
        self.stack.addWidget(page)
        self.bar.addTab(name)

    def count(self) -> int:
        return self.stack.count()

    def widget(self, i: int) -> QWidget:
        return self.stack.widget(i)

    def currentIndex(self) -> int:
        return self.bar.currentIndex()

    def setCurrentIndex(self, i: int) -> None:
        self.bar.setCurrentIndex(i)

    def currentWidget(self) -> QWidget:
        return self.stack.currentWidget()


def padded(widget: QWidget) -> QWidget:
    page = QWidget()
    lay = QVBoxLayout(page)
    lay.addWidget(widget)
    lay.addStretch()
    return page


class CounterWindow(QWidget):
    TODAY, PROJECTS, TIMELINE, HISTORY, OUTPUT, EDIT = range(6)

    def __init__(self, store: Store, tray: QSystemTrayIcon):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint)
        self.store, self.tray = store, tray
        self.setWindowTitle(APP_NAME)
        self.setFixedWidth(WINDOW_W)
        self._grow_up = True
        self._refit_pending = False

        self.today_panel = TodayPanel(self)
        self.projects_panel = ProjectsPanel(self)
        self.timeline_panel = TimelinePanel(self)
        self.history_panel = HistoryPanel(self)
        self.output_panel = OutputPanel(self)
        self.settings_panel = SettingsPanel(self)
        self.tabs = TabView()
        for w, name in ((self.today_panel, "Today"), (self.projects_panel, "Projects"),
                        (self.timeline_panel, "Timeline"), (self.history_panel, "History"),
                        (self.output_panel, "Output"), (self.settings_panel, "Edit")):
            self.tabs.addTab(padded(w), name)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.hide()
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)
        lay.addWidget(self.status)

        self.shown_day = store.today()
        self.day_timer = QTimer(self)
        self.day_timer.timeout.connect(self._check_day)
        self.day_timer.start(30_000)
        self._tab_changed(self.TODAY)

    # -- sizing --

    def _tab_changed(self, index: int) -> None:
        for i in range(self.tabs.count()):
            pol = QSizePolicy.Preferred if i == index else QSizePolicy.Ignored
            self.tabs.widget(i).setSizePolicy(pol, pol)
        self.set_status("")
        if index == self.HISTORY:
            self.history_panel.grid.end = self.store.today()
        if index == self.EDIT:
            self.settings_panel.reload()
        self.refresh()
        self.fit_soon()
        if index == self.TODAY:
            self.today_panel.focus_input()

    def fit_soon(self) -> None:
        self._fit_height()
        QTimer.singleShot(0, self._fit_height)

    def _fit_height(self) -> None:
        """Resize to the current tab. Opened from a bottom panel, the bottom edge stays put."""
        old = self.frameGeometry() if self.isVisible() else None
        current = self.tabs.currentWidget()
        for wdg in [current, *current.findChildren(QWidget)]:
            wdg.updateGeometry()
            if wdg.layout() is not None:
                wdg.layout().invalidate()
        if not self._refit_pending:
            self._refit_pending = True
            QTimer.singleShot(0, self._refit)
        self.tabs.stack.updateGeometry()
        self.tabs.layout().invalidate()
        lay = self.layout()
        lay.invalidate()
        lay.activate()
        m = lay.contentsMargins()
        inner_w = self.width() - m.left() - m.right()
        frame = 2 * self.tabs.stack.frameWidth()
        page = current
        need = page.heightForWidth(inner_w - frame) if page.hasHeightForWidth() else -1
        if need <= 0:
            need = page.sizeHint().height()
        need = max(need, page.minimumSizeHint().height())
        h = m.top() + m.bottom() + self.tabs.bar.sizeHint().height() + frame + need
        if not self.status.isHidden():
            h += lay.spacing() + max(self.status.heightForWidth(inner_w), self.status.sizeHint().height())
        if old is None:
            self.resize(self.width(), h)
            return
        area = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        deco = max(0, old.height() - self.height())
        h = min(h, area.height() - deco)
        frame_h = h + deco
        y = old.bottom() - frame_h + 1 if self._grow_up else old.top()
        y = min(max(y, area.top()), area.bottom() - frame_h + 1)
        x = min(max(old.left(), area.left()), area.right() - old.width() + 1)
        dx = self.geometry().left() - old.left()
        dy = self.geometry().top() - old.top()
        self.setGeometry(x + dx, y + dy, self.width(), h)  # one call: Cinnamon clamps split moves

    def _refit(self) -> None:
        self._refit_pending = True
        try:
            if self.isVisible():
                self._fit_height()
        finally:
            self._refit_pending = False

    # -- updates --

    def _check_day(self) -> None:
        if self.store.today() != self.shown_day:
            self.history_panel.grid.end = self.store.today()
            self.set_status("")
            self.refresh()
            if self.isVisible():
                self.fit_soon()

    def set_status(self, text: str, error: bool = False) -> None:
        self.status.setStyleSheet(f"color: {BAD};" if error else "")
        self.status.setText(text)
        self.status.setVisible(bool(text))
        if self.isVisible():
            self._fit_height()

    def write_note(self, day: date) -> str | None:
        try:
            obsidian.write_day_note(self.store, day)
        except (OSError, ValueError) as e:
            return str(e)
        return None

    def after_change(self, message: str) -> None:
        err = self.write_note(self.store.today())
        if err:
            self.set_status(f"{message}, but the Obsidian note failed: {err}", error=True)
        else:
            self.set_status(message + (" · note updated" if self.store.settings["obsidian_enabled"] else ""))
        self.refresh()
        self.fit_soon()

    def refresh(self) -> None:
        today = self.store.today()
        self.shown_day = today
        st = self.store.day_status(today)
        self.tray.setIcon(tray_icon(st.done, st.total, st.star))
        tip = [f"{APP_NAME}: " + ("★ all of today's goals done" if st.star else
                                  f"{st.done}/{st.total} goals done today" if st.total else "no goals for today yet")]
        for g in self.store.goals(today)[:8]:
            tip.append(("✓ " if g.get("done") else "• ") + g["text"])
        self.tray.setToolTip("\n".join(tip))
        i = self.tabs.currentIndex()
        if i == self.TODAY:
            self.today_panel.refresh()
        elif i == self.PROJECTS:
            self.projects_panel.refresh()
        elif i == self.TIMELINE:
            self.timeline_panel.refresh()
        elif i == self.HISTORY:
            self.history_panel.refresh()
        elif i == self.OUTPUT:
            self.output_panel.refresh()

    # -- actions --

    def open_note_for(self, day: date) -> None:
        if not self.store.settings["obsidian_enabled"]:
            self.set_status("Obsidian notes are off. Turn them on in Edit → Obsidian.", error=True)
            return
        try:
            path = obsidian.note_path(self.store, day)
            if not path.exists():
                obsidian.write_day_note(self.store, day)
        except (OSError, ValueError) as e:
            self.set_status(f"Obsidian: {e}", error=True)
            return
        if not path.exists():
            self.set_status(f"No note for {day:%d %b}: nothing happened that day.", error=True)
            return
        uri = QUrl.fromEncoded(("obsidian://open?path=" + urllib.parse.quote(str(path), safe="")).encode())
        if not QDesktopServices.openUrl(uri):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def toggle(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show_near_cursor()

    def show_near_cursor(self, tab: int | None = None) -> None:
        tab = self.TODAY if tab is None else tab
        if self.tabs.currentIndex() != tab:
            self.tabs.setCurrentIndex(tab)
        else:
            self._tab_changed(tab)
        pos = QCursor.pos()
        area = (QApplication.screenAt(pos) or QApplication.primaryScreen()).availableGeometry()
        h = self.frameGeometry().height()
        y = pos.y() - h - 12
        self._grow_up = y >= area.top()
        if not self._grow_up:
            y = pos.y() + 12
        x = min(max(pos.x() - self.width() // 2, area.left()), area.right() - self.frameGeometry().width() + 1)
        y = min(max(y, area.top()), area.bottom() - h + 1)
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.fit_soon()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()


# ---- entry point --------------------------------------------------------------------------


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    if "--restarted" in sys.argv:
        storage_ui.wait_for_old_instance(INSTANCE_NAME)
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_NAME)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        return 0
    QLocalServer.removeServer(INSTANCE_NAME)
    server = QLocalServer()
    server.listen(INSTANCE_NAME)

    if not storage_ui.ensure_storage():
        return 0
    try:
        store = Store(default_data_path())
    except UnsupportedVersion as e:
        QMessageBox.critical(None, APP_NAME, str(e))
        return 1
    if not store.settings["obsidian_vault"]:
        vault = obsidian.detect_vault()
        if vault:
            store.set_settings(obsidian_vault=str(vault))  # found, but stays off until you turn it on

    tray = QSystemTrayIcon()
    window = CounterWindow(store, tray)
    menu = QMenu()
    for text, fn in (("Open", window.show_near_cursor),
                     ("Projects…", lambda: window.show_near_cursor(window.PROJECTS)),
                     ("Timeline…", lambda: window.show_near_cursor(window.TIMELINE)),
                     ("Open today's note", lambda: window.open_note_for(store.today())),
                     ("Open data file", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(store.path))))):
        act = QAction(text, menu)
        act.triggered.connect(fn)
        menu.addAction(act)
    menu.addSeparator()
    quit_act = QAction("Quit", menu)
    quit_act.triggered.connect(app.quit)
    menu.addAction(quit_act)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: window.toggle() if reason == QSystemTrayIcon.Trigger else None)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), window.show_near_cursor()))

    attempts = {"n": 0}

    def show_tray() -> None:
        if QSystemTrayIcon.isSystemTrayAvailable() or attempts["n"] >= 30:
            tray.show()
            if store.recovered_from:
                tray.showMessage(APP_NAME, "Data file was unreadable; moved it to "
                                 f"{store.recovered_from.name} and started a new one.", QSystemTrayIcon.Warning)
            return
        attempts["n"] += 1
        QTimer.singleShot(2000, show_tray)

    show_tray()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

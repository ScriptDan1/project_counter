"""Timeline tab: a Gantt chart of projects, their milestones and dated tasks.

build_rows() and Scale are plain logic (tested without drawing). GanttView draws them:
a fixed name column on the left, the bars in a horizontally scrolling area on the right.
Click a project name to expand/collapse it; double-click any row to edit it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QToolTip, QWidget

import core
from core import Store
from ui_common import BAD, esc

ZOOMS = {"Week": 26, "Month": 9, "Quarter": 3}  # pixels per day


@dataclass
class Row:
    kind: str                 # "project" | "milestone" | "task"
    id: str
    project_id: str
    label: str
    color: str
    start: date | None
    end: date | None
    depth: int = 0
    progress: float | None = None
    done: bool = False
    overdue: bool = False
    open_end: bool = False    # project without a deadline: bar fades out
    expanded: bool = False
    tip: str = ""


def _max(*ds):
    ds = [d for d in ds if d]
    return max(ds) if ds else None


def _min(*ds):
    ds = [d for d in ds if d]
    return min(ds) if ds else None


def build_rows(store: Store, expanded: set[str], include_done: bool = False) -> list[Row]:
    today = store.today()
    rows: list[Row] = []
    for p in store.visible_projects(include_done=include_done):
        ms = store.milestones_for(p.id)
        dated = [t for t in store.tasks_for(p.id) if t.due_date or t.start_date]
        child_dates = [d for m in ms for d in (m.start_date, m.due_date)] + \
                      [d for t in dated for d in (t.start_date, t.due_date)]
        start = p.start_date or _min(*child_dates) or today
        end = p.deadline_date or _max(*child_dates, today)
        if end < start:
            end = start
        prog = store.project_progress(p.id)
        finished = p.status == "done"
        overdue = bool(p.deadline_date and p.deadline_date < today and not finished)
        tip = [f"<b>{esc(p.name)}</b> · {p.status}",
               f"{start:%d %b %Y} → " + (f"{p.deadline_date:%d %b %Y}" if p.deadline_date else "no deadline"),
               f"{prog.done}/{prog.total} tasks done" if prog.total else "no tasks yet",
               core.days_left_text(p.deadline_date, today, finished)]
        rows.append(Row("project", p.id, p.id, p.name, p.color, start, end, 0,
                        prog.fraction if prog.total else None, finished, overdue,
                        open_end=p.deadline_date is None, expanded=p.id in expanded, tip="<br>".join(tip)))
        if p.id not in expanded:
            continue
        prev_due = start
        for m in ms:
            mp = store.milestone_progress(m.id)
            m_end = m.due_date
            m_start = m.start_date or (min(prev_due, m_end) if m_end else None)
            if m_end:
                prev_due = m_end
            rows.append(Row("milestone", m.id, p.id, m.title, p.color, m_start, m_end, 1, mp.fraction, m.done,
                            bool(m_end and m_end < today and not m.done),
                            tip=f"<b>◆ {esc(m.title)}</b><br>"
                                + (f"due {m_end:%d %b %Y}" if m_end else "no due date")
                                + f"<br>{mp.done}/{mp.total} tasks"
                                + ("<br>✓ reached" if m.done else "")))
        for t in sorted(dated, key=lambda t: (t.start_date or t.due_date, t.title.lower())):
            if t.done and not include_done and t.done_on and date.fromisoformat(t.done_on) < today - timedelta(days=7):
                continue  # long-finished tasks clutter the chart
            rows.append(Row("task", t.id, p.id, t.title, p.color, t.start_date or t.due_date, t.due_date or t.start_date,
                            2, None, t.done, bool(t.due_date and t.due_date < today and not t.done),
                            tip=f"<b>{esc(t.title)}</b> · {t.status}<br>"
                                + (f"{t.start_date:%d %b} → " if t.start_date else "")
                                + (f"due {t.due_date:%d %b %Y}" if t.due_date else "")))
    return rows


@dataclass
class Scale:
    first: date
    last: date
    px_per_day: float

    def x(self, d: date) -> float:
        return (d - self.first).days * self.px_per_day

    def width(self) -> int:
        return int(self.x(self.last + timedelta(days=1)))

    def date_at(self, x: float) -> date:
        return self.first + timedelta(days=int(x // self.px_per_day))


def make_scale(rows: list[Row], today: date, px_per_day: float) -> Scale:
    ds = [d for r in rows for d in (r.start, r.end) if d] + [today]
    first = min(ds) - timedelta(days=7)
    last = max(ds) + timedelta(days=21)
    first -= timedelta(days=first.weekday())  # start on a Monday
    return Scale(first, last, px_per_day)


# ---- drawing ------------------------------------------------------------------------

ROW_H, HEADER_H, NAME_W = 24, 34, 170


def _ink(widget: QWidget, alpha: int) -> QColor:
    c = QColor(widget.palette().windowText().color())
    c.setAlpha(alpha)
    return c


class _Names(QWidget):
    def __init__(self, view: "GanttView"):
        super().__init__()
        self.view = view
        self.setFixedWidth(NAME_W)
        self.setMouseTracking(True)

    def sizeHint(self) -> QSize:
        return QSize(NAME_W, HEADER_H + ROW_H * max(len(self.view.rows), 1))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        text = self.palette().windowText().color()
        bold = QFont(self.font())
        bold.setBold(True)
        for i, r in enumerate(self.view.rows):
            y = HEADER_H + i * ROW_H
            if i % 2:
                p.fillRect(QRectF(0, y, NAME_W, ROW_H), _ink(self, 12))
            x = 4 + r.depth * 14
            if r.kind == "project":
                p.setPen(_ink(self, 160))
                p.drawText(QRectF(x, y, 12, ROW_H), Qt.AlignCenter, "▾" if r.expanded else "▸")
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(r.color))
                p.drawEllipse(QPointF(x + 18, y + ROW_H / 2), 4, 4)
                x += 26
                p.setFont(bold)
            else:
                p.setFont(self.font())
            p.setPen(_ink(self, 110) if r.done else (QColor(BAD) if r.overdue else text))
            label = ("◆ " if r.kind == "milestone" else "") + r.label
            fm2 = p.fontMetrics()
            p.drawText(QRectF(x, y, NAME_W - x - 4, ROW_H), Qt.AlignLeft | Qt.AlignVCenter,
                       fm2.elidedText(label, Qt.ElideRight, int(NAME_W - x - 4)))
        p.end()

    def _row_at(self, y: float) -> int:
        i = int((y - HEADER_H) // ROW_H)
        return i if y >= HEADER_H and 0 <= i < len(self.view.rows) else -1

    def mousePressEvent(self, e) -> None:
        i = self._row_at(e.position().y())
        if i >= 0 and e.button() == Qt.LeftButton and self.view.rows[i].kind == "project":
            self.view.toggle(self.view.rows[i].id)

    def mouseDoubleClickEvent(self, e) -> None:
        i = self._row_at(e.position().y())
        if i >= 0:
            self.view.on_edit(self.view.rows[i])

    def event(self, e) -> bool:
        if e.type() == QEvent.ToolTip:
            i = self._row_at(e.pos().y())
            if i >= 0:
                QToolTip.showText(e.globalPos(), self.view.rows[i].tip, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)


class _Chart(QWidget):
    def __init__(self, view: "GanttView"):
        super().__init__()
        self.view = view
        self.setMouseTracking(True)

    def sizeHint(self) -> QSize:
        sc = self.view.scale
        return QSize(sc.width() if sc else 400, HEADER_H + ROW_H * max(len(self.view.rows), 1))

    def paintEvent(self, _e) -> None:
        sc = self.view.scale
        if sc is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        today = self.view.store.today()
        h = self.height()
        rows = self.view.rows
        small = QFont(self.font())
        small.setPointSizeF(max(self.font().pointSizeF() - 1.5, 6))
        p.setFont(small)
        ppd = sc.px_per_day

        # stripes, weekends, grid and header
        for i in range(len(rows)):
            if i % 2:
                p.fillRect(QRectF(0, HEADER_H + i * ROW_H, self.width(), ROW_H), _ink(self, 12))
        d = sc.first
        while d <= sc.last:
            x = sc.x(d)
            if ppd >= 20 and d.weekday() >= 5:
                p.fillRect(QRectF(x, HEADER_H, ppd, h - HEADER_H), _ink(self, 14))
            if d.day == 1 or d == sc.first:
                p.setPen(_ink(self, 170))
                p.drawText(QRectF(x + 3, 0, 120, 16), Qt.AlignLeft | Qt.AlignVCenter, f"{d:%b %Y}")
                p.setPen(QPen(_ink(self, 60), 1))
                p.drawLine(QPointF(x, 0), QPointF(x, h))
            show_tick = ppd >= 20 or (ppd >= 6 and d.weekday() == 0) or (ppd < 6 and d.day in (1, 15))
            if show_tick:
                p.setPen(_ink(self, 120))
                w = max(ppd * (1 if ppd >= 20 else 7), 20)
                p.drawText(QRectF(x, 16, w, 16), Qt.AlignLeft | Qt.AlignVCenter, f" {d.day}")
                if ppd < 20:
                    p.setPen(QPen(_ink(self, 25), 1))
                    p.drawLine(QPointF(x, HEADER_H), QPointF(x, h))
            d += timedelta(days=1)
        p.setPen(QPen(_ink(self, 60), 1))
        p.drawLine(QPointF(0, HEADER_H - 0.5), QPointF(self.width(), HEADER_H - 0.5))

        # bars
        for i, r in enumerate(rows):
            y = HEADER_H + i * ROW_H
            self._draw_row(p, sc, r, y, today)

        # today line
        tx = sc.x(today) + ppd / 2
        p.setPen(QPen(QColor(BAD), 1.5, Qt.DashLine))
        p.drawLine(QPointF(tx, HEADER_H - 4), QPointF(tx, h))
        p.end()

    def _draw_row(self, p: QPainter, sc: Scale, r: Row, y: float, today: date) -> None:
        col = QColor(r.color)
        faded = QColor(col)
        faded.setAlpha(70)
        ppd = sc.px_per_day
        if r.kind == "project" and r.start and r.end:
            x0, x1 = sc.x(r.start), sc.x(r.end) + ppd
            rect = QRectF(x0, y + 5, max(x1 - x0, 4), ROW_H - 10)
            p.setPen(Qt.NoPen)
            p.setBrush(faded if not r.done else _ink(self, 40))
            p.drawRoundedRect(rect, 4, 4)
            if r.progress:
                p.setBrush(col if not r.done else _ink(self, 90))
                p.drawRoundedRect(QRectF(rect.x(), rect.y(), rect.width() * r.progress, rect.height()), 4, 4)
            if r.open_end:  # no deadline: dashed tail
                p.setPen(QPen(col, 1, Qt.DotLine))
                p.drawLine(QPointF(x1, y + ROW_H / 2), QPointF(x1 + 40, y + ROW_H / 2))
            else:  # deadline flag
                p.setPen(QPen(QColor(BAD) if r.overdue else col, 2))
                p.drawLine(QPointF(x1, y + 2), QPointF(x1, y + ROW_H - 2))
                flag = QPainterPath()
                flag.moveTo(x1, y + 2)
                flag.lineTo(x1 + 8, y + 5)
                flag.lineTo(x1, y + 8)
                flag.closeSubpath()
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(BAD) if r.overdue else col)
                p.drawPath(flag)
            if r.progress is not None:
                p.setPen(_ink(self, 200))
                p.drawText(QRectF(x1 + (46 if r.open_end else 12), y, 60, ROW_H), Qt.AlignLeft | Qt.AlignVCenter,
                           f"{round(100 * r.progress)}%")
        elif r.kind == "milestone":
            if r.start and r.end and r.end > r.start:
                x0, x1 = sc.x(r.start), sc.x(r.end) + ppd / 2
                rect = QRectF(x0, y + 8, x1 - x0, ROW_H - 16)
                p.setPen(Qt.NoPen)
                p.setBrush(faded)
                p.drawRoundedRect(rect, 3, 3)
                if r.progress:
                    p.setBrush(col)
                    p.drawRoundedRect(QRectF(x0, rect.y(), rect.width() * r.progress, rect.height()), 3, 3)
            if r.end:
                cx, cy, s = sc.x(r.end) + ppd / 2, y + ROW_H / 2, 7
                diamond = QPainterPath()
                diamond.moveTo(cx, cy - s)
                diamond.lineTo(cx + s, cy)
                diamond.lineTo(cx, cy + s)
                diamond.lineTo(cx - s, cy)
                diamond.closeSubpath()
                p.setPen(QPen(QColor(BAD) if r.overdue else col.darker(130), 1.5))
                p.setBrush(col if r.done else self.palette().base().color())
                p.drawPath(diamond)
        elif r.kind == "task" and r.start and r.end:
            x0, x1 = sc.x(r.start), sc.x(r.end) + ppd
            c = _ink(self, 90) if r.done else (QColor(BAD) if r.overdue else col)
            if r.end > r.start:
                p.setPen(Qt.NoPen)
                p.setBrush(c)
                p.drawRoundedRect(QRectF(x0, y + 9, x1 - x0, ROW_H - 18), 3, 3)
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(c)
                p.drawEllipse(QPointF(x0 + ppd / 2, y + ROW_H / 2), 4, 4)
            if r.done:
                p.setPen(_ink(self, 150))
                p.drawText(QRectF(x1 + 3, y, 20, ROW_H), Qt.AlignLeft | Qt.AlignVCenter, "✓")

    def _row_at(self, y: float) -> int:
        i = int((y - HEADER_H) // ROW_H)
        return i if y >= HEADER_H and 0 <= i < len(self.view.rows) else -1

    def mouseDoubleClickEvent(self, e) -> None:
        i = self._row_at(e.position().y())
        if i >= 0:
            self.view.on_edit(self.view.rows[i])

    def event(self, e) -> bool:
        if e.type() == QEvent.ToolTip and self.view.scale:
            i = self._row_at(e.pos().y())
            d = self.view.scale.date_at(e.pos().x())
            if i >= 0:
                QToolTip.showText(e.globalPos(), f"{self.view.rows[i].tip}<br><i>{d:%a %d %b}</i>", self)
            elif e.pos().y() < HEADER_H:
                QToolTip.showText(e.globalPos(), f"{d:%a %d %b %Y}", self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)


class GanttView(QWidget):
    """Name column + scrolling chart. on_edit(row) is called on double-click."""

    def __init__(self, store: Store, on_edit, on_resized=None):
        super().__init__()
        self.store, self.on_edit, self.on_resized = store, on_edit, on_resized
        self.expanded: set[str] = set()
        self.include_done = False
        self.px_per_day = ZOOMS["Month"]
        self.rows: list[Row] = []
        self.scale: Scale | None = None
        self.names = _Names(self)
        self.chart = _Chart(self)
        self.hscroll = QScrollArea()
        self.hscroll.setWidget(self.chart)
        self.hscroll.setFrameShape(QFrame.NoFrame)
        self.hscroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.hscroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.names, 0, Qt.AlignTop)
        lay.addWidget(self.hscroll, 1)
        self._scrolled_once = False

    def toggle(self, pid: str) -> None:
        if pid in self.expanded:
            self.expanded.discard(pid)
        else:
            self.expanded.add(pid)
        self.refresh()
        if self.on_resized:
            self.on_resized()

    def set_zoom(self, ppd: float) -> None:
        center = None
        if self.scale:
            sb = self.hscroll.horizontalScrollBar()
            center = self.scale.date_at(sb.value() + self.hscroll.viewport().width() / 2)
        self.px_per_day = ppd
        self.refresh()
        if center:
            self.scroll_to(center, 0.5)

    def refresh(self) -> None:
        self.rows = build_rows(self.store, self.expanded, self.include_done)
        self.scale = make_scale(self.rows, self.store.today(), self.px_per_day)
        h = HEADER_H + ROW_H * max(len(self.rows), 1)
        self.chart.setFixedSize(self.scale.width(), h)
        self.names.setFixedHeight(h)
        self.hscroll.setFixedHeight(h + self.hscroll.horizontalScrollBar().sizeHint().height() + 2)
        self.updateGeometry()
        self.names.update()
        self.chart.update()
        if not self._scrolled_once:
            self._scrolled_once = True
            self.scroll_to(self.store.today(), 0.25)

    def scroll_to(self, d: date, frac: float) -> None:
        if not self.scale:
            return
        x = self.scale.x(d) - self.hscroll.viewport().width() * frac
        self.hscroll.horizontalScrollBar().setValue(int(max(0, x)))

    def sizeHint(self) -> QSize:
        return QSize(500, self.hscroll.height())

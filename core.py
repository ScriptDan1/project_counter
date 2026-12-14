"""Pure logic for Project Counter: projects, milestones, tasks, daily goals, streaks and the
JSON store. No Qt imports, so all of it is unit-testable without a display.

projects.json (version 1):

    {
      "version": 1,
      "settings":   {"obsidian_enabled": false, ...},
      "projects":   [{"id": "p1", "name": "Thesis", "color": "#3b82f6", "status": "active",
                      "start": "2026-12-01", "deadline": "2027-03-01", "description": "",
                      "archived": false}],
      "milestones": [{"id": "m1", "project_id": "p1", "title": "Literature review",
                      "start": "2026-12-01", "due": "2026-12-20", "done_on": null, "note": ""}],
      "tasks":      [{"id": "t1", "project_id": "p1", "milestone_id": "m1", "title": "Read 5 papers",
                      "status": "doing", "start": null, "due": "2026-12-15", "done_on": null,
                      "note": "", "created": "2026-12-14"}],
      "days": {
        "2026-12-14": {"goals": [{"id": "g1", "project_id": "p1", "task_id": "t1", "text": "Read 5 papers",
                                  "done": false, "done_at": null, "note": "", "carried": 0,
                                  "fate": null}]}
      }
    }

A daily goal is either linked to a task (task_id) or free text under a project. Ticking a
linked goal finishes the task. Unfinished goals from earlier days are "leftovers" until you
Keep (copied to today, carried+1) or Drop them; either way the old day stays a miss.
A day is a hit (star) when it had goals and every one was done.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

VERSION = 1
APP_SLUG = "project-counter"
PALETTE = ["#3b82f6", "#ef4444", "#f59e0b", "#8b5cf6", "#14b8a6", "#ec4899", "#84cc16", "#0ea5e9"]
FORBIDDEN_NAME_CHARS = set('[]|#^\\/:')  # break Obsidian [[links]] or file names
STATUSES = ("active", "paused", "done")
TASK_STATUSES = ("todo", "doing", "done")
MAX_TITLE = 200
MAX_NOTE = 5000
LEFTOVER_DAYS = 14  # how far back unfinished goals are offered for carrying over

DEFAULT_SETTINGS = {
    "obsidian_enabled": False,
    "obsidian_vault": "",
    "obsidian_folder": "Project Log",
    "review_enabled": True,
    "review_model": "claude-opus-5-5",
}


class UnsupportedVersion(Exception):
    pass


class ModelError(ValueError):
    """User-facing validation problem."""


# ---- records ----------------------------------------------------------------------


def new_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def _d(v) -> date | None:
    if isinstance(v, date):
        return v
    if isinstance(v, str) and v:
        try:
            return date.fromisoformat(v)
        except ValueError:
            return None
    return None


def _iso(v: date | None) -> str | None:
    return v.isoformat() if v else None


@dataclass
class Project:
    id: str
    name: str
    color: str = PALETTE[0]
    status: str = "active"
    start: str | None = None
    deadline: str | None = None
    description: str = ""
    archived: bool = False

    @property
    def start_date(self) -> date | None:
        return _d(self.start)

    @property
    def deadline_date(self) -> date | None:
        return _d(self.deadline)


@dataclass
class Milestone:
    id: str
    project_id: str
    title: str
    start: str | None = None
    due: str | None = None
    done_on: str | None = None
    note: str = ""

    @property
    def done(self) -> bool:
        return bool(self.done_on)

    @property
    def start_date(self) -> date | None:
        return _d(self.start)

    @property
    def due_date(self) -> date | None:
        return _d(self.due)


@dataclass
class Task:
    id: str
    project_id: str
    title: str
    milestone_id: str | None = None
    status: str = "todo"
    start: str | None = None
    due: str | None = None
    done_on: str | None = None
    note: str = ""
    created: str | None = None

    @property
    def done(self) -> bool:
        return self.status == "done"

    @property
    def start_date(self) -> date | None:
        return _d(self.start)

    @property
    def due_date(self) -> date | None:
        return _d(self.due)


def _from_dict(cls, d: object):
    if not isinstance(d, dict):
        raise ValueError(f"bad {cls.__name__} record")
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in d.items() if k in names})


def clean_title(text: str) -> str:
    t = " ".join((text or "").split())
    if not t:
        raise ModelError("Give it a name.")
    if len(t) > MAX_TITLE:
        raise ModelError(f"Keep names under {MAX_TITLE} characters.")
    return t


def clean_project_name(text: str) -> str:
    t = clean_title(text)
    bad = FORBIDDEN_NAME_CHARS & set(t)
    if bad:
        raise ModelError(f"Project names can't contain {' '.join(sorted(bad))}")
    return t


def clean_note(note: str) -> str:
    n = (note or "").strip()
    if len(n) > MAX_NOTE:
        raise ModelError(f"Keep notes under {MAX_NOTE} characters.")
    return n


def check_range(start: date | None, end: date | None, what: str = "end") -> None:
    if start and end and end < start:
        raise ModelError(f"The {what} date is before the start date.")


# ---- progress -----------------------------------------------------------------------


@dataclass
class Progress:
    done: int
    total: int

    @property
    def fraction(self) -> float:
        return self.done / self.total if self.total else 0.0

    @property
    def percent(self) -> int:
        return round(100 * self.fraction)


def days_left_text(deadline: date | None, today: date, finished: bool = False) -> str:
    if deadline is None:
        return "no deadline"
    if finished:
        return f"due {deadline:%d %b}"
    n = (deadline - today).days
    if n < 0:
        return f"{-n} d overdue"
    if n == 0:
        return "due today"
    if n == 1:
        return "due tomorrow"
    return f"{n} d left"


# ---- where the data lives -----------------------------------------------------
# Everything you create lives in one data folder, ~/.local/share/project-counter by default;
# Edit -> Storage can move it. The choice is kept in ~/.config/project-counter/storage.json.

STORAGE_MARKER = ".project-counter-data"


def default_data_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / APP_SLUG


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / APP_SLUG


def storage_config_path() -> Path:
    return config_dir() / "storage.json"


_root_cache: dict[str, tuple[int, Path | None]] = {}


def configured_data_root() -> Path | None:
    cfg = storage_config_path()
    try:
        mtime = cfg.stat().st_mtime_ns
    except OSError:
        return None
    hit = _root_cache.get(str(cfg))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        raw = json.loads(cfg.read_text(encoding="utf-8")).get("data_dir")
    except (OSError, ValueError, AttributeError):
        raw = None
    root = Path(raw) if isinstance(raw, str) and raw.startswith("/") else None
    _root_cache[str(cfg)] = (mtime, root)
    return root


def data_root() -> Path:
    return configured_data_root() or default_data_root()


def storage_available() -> bool:
    root = configured_data_root()
    return root is None or (root / STORAGE_MARKER).is_file()


def default_data_path() -> Path:
    return data_root() / "projects.json"


# ---- API key (its own file, 0600) ---------------------------------------------------


def secrets_path() -> Path:
    return config_dir() / "secrets.json"


def load_api_key(path: Path | None = None) -> tuple[str, str]:
    """(key, source): source is 'saved', 'environment' or ''. The saved key wins."""
    path = path or secrets_path()
    try:
        key = json.loads(path.read_text(encoding="utf-8")).get("anthropic_api_key", "")
    except (OSError, ValueError, AttributeError):
        key = ""
    if key:
        return key, "saved"
    env = os.environ.get("ANTHROPIC_API_KEY", "")
    return (env, "environment") if env else ("", "")


def save_api_key(key: str, path: Path | None = None) -> None:
    """Store the key in a file only this user can read (0600 in a 0700 folder).
    An empty key deletes the file."""
    path = path or secrets_path()
    key = key.strip()
    if not key:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"anthropic_api_key": key}, f)
    os.replace(tmp, path)


# ---- store ------------------------------------------------------------------


@dataclass
class DayStatus:
    total: int
    done: int

    @property
    def star(self) -> bool:
        return self.total > 0 and self.done == self.total

    @property
    def fraction(self) -> float:
        return self.done / self.total if self.total else 0.0


class Store:
    def __init__(self, path: Path, today: Callable[[], date] = date.today):
        self.path = Path(path)
        self._today = today
        self.settings: dict = dict(DEFAULT_SETTINGS)
        self.projects: list[Project] = []
        self.milestones: list[Milestone] = []
        self.tasks: list[Task] = []
        self.days: dict[str, dict] = {}
        self.recovered_from: Path | None = None
        self._load()

    def today(self) -> date:
        return self._today()

    # ---- persistence ----

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("not an object")
            version = raw.get("version", 1)
            if isinstance(version, int) and version > VERSION:
                raise UnsupportedVersion(
                    f"{self.path} was written by a newer Project Counter (v{version}); not touching it.")
            settings = raw.get("settings") or {}
            self.settings = {**DEFAULT_SETTINGS, **{k: v for k, v in settings.items() if k in DEFAULT_SETTINGS}}
            self.projects = [_from_dict(Project, d) for d in raw.get("projects") or []]
            self.milestones = [_from_dict(Milestone, d) for d in raw.get("milestones") or []]
            self.tasks = [_from_dict(Task, d) for d in raw.get("tasks") or []]
            days = raw.get("days") or {}
            if not isinstance(days, dict):
                raise ValueError("bad days")
            self.days = {}
            for k, rec in days.items():
                date.fromisoformat(k)
                goals = [g for g in (rec or {}).get("goals") or [] if isinstance(g, dict) and g.get("id")]
                self.days[k] = {"goals": goals}
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, AttributeError, TypeError, KeyError):
            backup = self.path.with_name(f"{self.path.name}.corrupt-{datetime.now():%Y%m%d-%H%M%S}")
            self.path.rename(backup)
            self.recovered_from = backup
            self.settings = dict(DEFAULT_SETTINGS)
            self.projects, self.milestones, self.tasks, self.days = [], [], [], {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        payload = {
            "version": VERSION,
            "settings": self.settings,
            "projects": [asdict(p) for p in self.projects],
            "milestones": [asdict(m) for m in self.milestones],
            "tasks": [asdict(t) for t in self.tasks],
            "days": {k: v for k, v in sorted(self.days.items()) if v["goals"]},
        }
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def set_settings(self, **kw) -> None:
        unknown = set(kw) - set(DEFAULT_SETTINGS)
        if unknown:
            raise KeyError(f"unknown settings: {unknown}")
        self.settings.update(kw)
        self.save()

    # ---- projects ----

    def project(self, pid: str | None) -> Project | None:
        return next((p for p in self.projects if p.id == pid), None)

    def visible_projects(self, include_done: bool = True) -> list[Project]:
        order = {"active": 0, "paused": 1, "done": 2}
        out = [p for p in self.projects if not p.archived and (include_done or p.status != "done")]
        return sorted(out, key=lambda p: (order.get(p.status, 3), p.deadline or "9999", p.name.lower()))

    def open_projects(self) -> list[Project]:
        return [p for p in self.visible_projects(include_done=False)]

    def add_project(self, name: str, color: str | None = None, status: str = "active",
                    start: date | None = None, deadline: date | None = None,
                    description: str = "") -> Project:
        name = clean_project_name(name)
        if any(o.name.lower() == name.lower() and not o.archived for o in self.projects):
            raise ModelError(f"There's already a project called {name}.")
        p = Project(id=new_id("p"), name=name, color=color or self.next_color(), status="active")
        self._apply_project(p, status=status, start=start or self.today(), deadline=deadline,
                            description=description)
        self.projects.append(p)
        self.save()
        return p

    def _apply_project(self, p: Project, *, status: str, start: date | None, deadline: date | None,
                       description: str) -> None:
        if status not in STATUSES:
            raise ModelError(f"Unknown status {status!r}")
        check_range(start, deadline, "deadline")
        p.status, p.start, p.deadline = status, _iso(start), _iso(deadline)
        p.description = clean_note(description)

    def update_project(self, pid: str, *, name: str, color: str, status: str, start: date | None,
                       deadline: date | None, description: str) -> Project:
        p = self._need(self.project(pid))
        name = clean_project_name(name)
        if any(o.name.lower() == name.lower() and o.id != pid and not o.archived for o in self.projects):
            raise ModelError(f"There's already a project called {name}.")
        self._apply_project(p, status=status, start=start, deadline=deadline, description=description)
        p.name, p.color = name, color
        self.save()
        return p

    def archive_project(self, pid: str, archived: bool = True) -> None:
        self._need(self.project(pid)).archived = archived
        self.save()

    def delete_project(self, pid: str) -> None:
        """Removes the project, its milestones and tasks. Past daily goals keep their text."""
        self._need(self.project(pid))
        self.projects = [p for p in self.projects if p.id != pid]
        self.milestones = [m for m in self.milestones if m.project_id != pid]
        gone = {t.id for t in self.tasks if t.project_id == pid}
        self.tasks = [t for t in self.tasks if t.project_id != pid]
        for rec in self.days.values():
            for g in rec["goals"]:
                if g.get("task_id") in gone:
                    g["task_id"] = None
        today = self.days.get(self.today().isoformat())
        if today:
            today["goals"] = [g for g in today["goals"] if g.get("project_id") != pid or g.get("done")]
        self.save()

    def next_color(self) -> str:
        used = {p.color for p in self.projects if not p.archived}
        return next((c for c in PALETTE if c not in used), PALETTE[len(self.projects) % len(PALETTE)])

    def project_progress(self, pid: str) -> Progress:
        ts = self.tasks_for(pid)
        return Progress(sum(t.done for t in ts), len(ts))

    # ---- milestones ----

    def milestone(self, mid: str | None) -> Milestone | None:
        return next((m for m in self.milestones if m.id == mid), None)

    def milestones_for(self, pid: str) -> list[Milestone]:
        ms = [m for m in self.milestones if m.project_id == pid]
        return sorted(ms, key=lambda m: (m.due or "9999", m.start or "", m.title.lower()))

    def add_milestone(self, pid: str, title: str, start: date | None = None, due: date | None = None,
                      note: str = "") -> Milestone:
        self._need(self.project(pid))
        check_range(start, due, "due")
        m = Milestone(id=new_id("m"), project_id=pid, title=clean_title(title), start=_iso(start),
                      due=_iso(due), note=clean_note(note))
        self.milestones.append(m)
        self.save()
        return m

    def update_milestone(self, mid: str, *, title: str, start: date | None, due: date | None,
                         note: str, done: bool) -> Milestone:
        m = self._need(self.milestone(mid))
        check_range(start, due, "due")
        m.title, m.start, m.due, m.note = clean_title(title), _iso(start), _iso(due), clean_note(note)
        if done and not m.done_on:
            m.done_on = self.today().isoformat()
        elif not done:
            m.done_on = None
        self.save()
        return m

    def set_milestone_done(self, mid: str, done: bool) -> None:
        m = self._need(self.milestone(mid))
        m.done_on = (m.done_on or self.today().isoformat()) if done else None
        self.save()

    def delete_milestone(self, mid: str) -> None:
        """Tasks in it stay, without a milestone."""
        self._need(self.milestone(mid))
        self.milestones = [m for m in self.milestones if m.id != mid]
        for t in self.tasks:
            if t.milestone_id == mid:
                t.milestone_id = None
        self.save()

    def milestone_progress(self, mid: str) -> Progress:
        m = self._need(self.milestone(mid))
        ts = [t for t in self.tasks if t.milestone_id == mid]
        if not ts:
            return Progress(1 if m.done else 0, 1)
        return Progress(sum(t.done for t in ts), len(ts))

    # ---- tasks ----

    def task(self, tid: str | None) -> Task | None:
        return next((t for t in self.tasks if t.id == tid), None)

    def tasks_for(self, pid: str, milestone_id: str | None | bool = False) -> list[Task]:
        """milestone_id False = all tasks of the project; None = those without a milestone."""
        ts = [t for t in self.tasks if t.project_id == pid
              and (milestone_id is False or t.milestone_id == milestone_id)]
        order = {"doing": 0, "todo": 1, "done": 2}
        return sorted(ts, key=lambda t: (order.get(t.status, 3), t.due or "9999", t.created or "", t.title.lower()))

    def open_tasks(self, pid: str | None = None) -> list[Task]:
        live = {p.id for p in self.open_projects()}
        return [t for t in self.tasks if not t.done and t.project_id in live
                and (pid is None or t.project_id == pid)]

    def add_task(self, pid: str, title: str, milestone_id: str | None = None, due: date | None = None,
                 start: date | None = None, note: str = "") -> Task:
        self._need(self.project(pid))
        if milestone_id and (m := self.milestone(milestone_id)) and m.project_id != pid:
            raise ModelError("That milestone belongs to another project.")
        check_range(start, due, "due")
        t = Task(id=new_id("t"), project_id=pid, title=clean_title(title), milestone_id=milestone_id or None,
                 start=_iso(start), due=_iso(due), note=clean_note(note), created=self.today().isoformat())
        self.tasks.append(t)
        self.save()
        return t

    def update_task(self, tid: str, *, title: str, milestone_id: str | None, status: str,
                    start: date | None, due: date | None, note: str) -> Task:
        t = self._need(self.task(tid))
        if status not in TASK_STATUSES:
            raise ModelError(f"Unknown status {status!r}")
        if milestone_id and (m := self.milestone(milestone_id)) and m.project_id != t.project_id:
            raise ModelError("That milestone belongs to another project.")
        check_range(start, due, "due")
        t.title, t.milestone_id, t.note = clean_title(title), milestone_id or None, clean_note(note)
        t.start, t.due = _iso(start), _iso(due)
        self._set_task_status(t, status)
        self._sync_goals_from_task(t)
        self.save()
        return t

    def set_task_status(self, tid: str, status: str) -> None:
        t = self._need(self.task(tid))
        if status not in TASK_STATUSES:
            raise ModelError(f"Unknown status {status!r}")
        self._set_task_status(t, status)
        self._sync_goals_from_task(t)
        self.save()

    def _set_task_status(self, t: Task, status: str) -> None:
        if status == "done" and t.status != "done":
            t.done_on = self.today().isoformat()
        elif status != "done":
            t.done_on = None
        t.status = status

    def _sync_goals_from_task(self, t: Task) -> None:
        """A task finished (or reopened) elsewhere ticks (unticks) today's goal for it."""
        rec = self.days.get(self.today().isoformat())
        for g in (rec or {"goals": []})["goals"]:
            if g.get("task_id") == t.id:
                g["text"] = t.title
                if t.done != bool(g.get("done")):
                    g["done"] = t.done
                    g["done_at"] = datetime.now().isoformat(timespec="seconds") if t.done else None

    def delete_task(self, tid: str) -> None:
        self._need(self.task(tid))
        self.tasks = [t for t in self.tasks if t.id != tid]
        for rec in self.days.values():
            for g in rec["goals"]:
                if g.get("task_id") == tid:
                    g["task_id"] = None
        self.save()

    # ---- daily goals ----

    def goals(self, day: date | None = None) -> list[dict]:
        rec = self.days.get((day or self.today()).isoformat())
        return list(rec["goals"]) if rec else []

    def _goals_ref(self, day: date) -> list[dict]:
        return self.days.setdefault(day.isoformat(), {"goals": []})["goals"]

    def find_goal(self, gid: str) -> tuple[date, dict] | None:
        for k, rec in self.days.items():
            for g in rec["goals"]:
                if g["id"] == gid:
                    return date.fromisoformat(k), g
        return None

    def add_goal(self, pid: str, text: str = "", task_id: str | None = None, day: date | None = None,
                 carried: int = 0) -> dict:
        day = day or self.today()
        self._need(self.project(pid))
        if task_id:
            t = self._need(self.task(task_id))
            if t.project_id != pid:
                raise ModelError("That task belongs to another project.")
            if any(g.get("task_id") == task_id for g in self._goals_ref(day)):
                raise ModelError(f"“{t.title}” is already on that day's list.")
            text = t.title
            if t.status == "todo":
                t.status = "doing"
        g = {"id": new_id("g"), "project_id": pid, "task_id": task_id, "text": clean_title(text),
             "done": False, "done_at": None, "note": "", "carried": carried, "fate": None}
        if task_id and self._need(self.task(task_id)).done:
            g["done"], g["done_at"] = True, datetime.now().isoformat(timespec="seconds")
        self._goals_ref(day).append(g)
        self.save()
        return g

    def set_goal_done(self, gid: str, done: bool) -> dict:
        found = self.find_goal(gid)
        if not found:
            raise ModelError("That goal no longer exists.")
        day, g = found
        g["done"] = done
        g["done_at"] = datetime.now().isoformat(timespec="seconds") if done else None
        t = self.task(g.get("task_id"))
        if t:
            if done and not t.done:
                t.status, t.done_on = "done", day.isoformat()
            elif not done and t.done:
                t.status, t.done_on = "doing", None
        self.save()
        return g

    def set_goal_note(self, gid: str, note: str) -> None:
        found = self.find_goal(gid)
        if not found:
            raise ModelError("That goal no longer exists.")
        found[1]["note"] = clean_note(note)
        self.save()

    def remove_goal(self, gid: str) -> None:
        found = self.find_goal(gid)
        if not found:
            raise ModelError("That goal no longer exists.")
        day, g = found
        self._goals_ref(day).remove(g)
        self.save()

    def move_goal(self, gid: str, delta: int) -> None:
        found = self.find_goal(gid)
        if not found:
            return
        goals = self._goals_ref(found[0])
        i = goals.index(found[1])
        j = max(0, min(len(goals) - 1, i + delta))
        goals.insert(j, goals.pop(i))
        self.save()

    def leftovers(self) -> list[tuple[date, dict]]:
        """Unfinished goals from the last LEFTOVER_DAYS days nobody has kept or dropped yet."""
        today = self.today()
        out = []
        for i in range(LEFTOVER_DAYS, 0, -1):
            d = today - timedelta(days=i)
            for g in self.goals(d):
                if not g.get("done") and not g.get("fate"):
                    out.append((d, g))
        return out

    def keep_leftover(self, gid: str) -> dict | None:
        """Copy an old unfinished goal to today (carried+1). The old one stays a miss."""
        found = self.find_goal(gid)
        if not found:
            raise ModelError("That goal no longer exists.")
        _day, g = found
        g["fate"] = "kept"
        pid = g.get("project_id")
        t = self.task(g.get("task_id"))
        if not self.project(pid) or (t and t.done):
            self.save()  # project gone or task finished since: nothing to carry
            return None
        today = self._goals_ref(self.today())
        if t and any(x.get("task_id") == t.id for x in today):
            self.save()
            return None
        new = {"id": new_id("g"), "project_id": pid, "task_id": t.id if t else None,
               "text": t.title if t else g["text"], "done": False, "done_at": None, "note": g.get("note", ""),
               "carried": int(g.get("carried") or 0) + 1, "fate": None}
        today.append(new)
        self.save()
        return new

    def drop_leftover(self, gid: str) -> None:
        found = self.find_goal(gid)
        if not found:
            raise ModelError("That goal no longer exists.")
        found[1]["fate"] = "dropped"
        self.save()

    def day_status(self, day: date, pid: str | None = None) -> DayStatus:
        gs = [g for g in self.goals(day) if pid is None or g.get("project_id") == pid]
        return DayStatus(len(gs), sum(bool(g.get("done")) for g in gs))

    def is_star(self, day: date) -> bool:
        return self.day_status(day).star

    def projects_for_range(self, days: list[date]) -> list[Project]:
        """Projects that had goals on any of these days (plus open ones), for the History grid."""
        seen = {g.get("project_id") for d in days for g in self.goals(d)}
        out = [p for p in self.projects if p.id in seen or (not p.archived and p.status == "active")]
        return sorted(out, key=lambda p: p.name.lower())

    def first_day(self) -> date | None:
        keys = [k for k, v in self.days.items() if v["goals"]]
        return date.fromisoformat(min(keys)) if keys else None

    # ---- activity (Output + Obsidian + weekly review) ----

    def activity(self, day: date) -> dict:
        """What moved on a day: goals (done / missed), tasks finished, milestones reached."""
        key = day.isoformat()
        return {
            "goals": self.goals(day),
            "tasks_done": [t for t in self.tasks if t.done_on == key],
            "milestones_done": [m for m in self.milestones if m.done_on == key],
        }

    def has_activity(self, day: date) -> bool:
        a = self.activity(day)
        return bool(a["goals"] or a["tasks_done"] or a["milestones_done"])

    # ---- helpers ----

    @staticmethod
    def _need(obj):
        if obj is None:
            raise ModelError("That item no longer exists.")
        return obj


# ---- stats ------------------------------------------------------------------------


@dataclass
class Summary:
    current_streak: int
    best_streak: int
    stars_30: int
    goal_days_30: int
    tasks_done_7: int
    overdue: int
    due_soon: list = field(default_factory=list)  # (date, label, project) within 7 days

    @property
    def rate_30(self) -> float | None:
        return self.stars_30 / self.goal_days_30 if self.goal_days_30 else None


def streaks(store: Store) -> tuple[int, int]:
    """(current, best) runs of star days. Days without goals break a streak; today only
    counts once it's a star (an unfinished today doesn't break the current streak)."""
    first = store.first_day()
    today = store.today()
    if first is None:
        return 0, 0
    best = run = 0
    d = first
    while d <= today:
        if store.is_star(d):
            run += 1
            best = max(best, run)
        elif d != today:
            run = 0
        d += timedelta(days=1)
    return run, best


def summarize(store: Store) -> Summary:
    today = store.today()
    cur, best = streaks(store)
    window = [today - timedelta(days=i) for i in range(30)]
    goal_days = [d for d in window if store.day_status(d).total and d != today or store.is_star(d)]
    goal_days = sorted(set(goal_days))
    stars = sum(store.is_star(d) for d in goal_days)
    week = {(today - timedelta(days=i)).isoformat() for i in range(7)}
    tasks_done = sum(t.done_on in week for t in store.tasks)
    live = {p.id: p for p in store.open_projects()}
    overdue = 0
    soon = []
    horizon = today + timedelta(days=7)
    for t in store.tasks:
        if t.done or t.project_id not in live or not t.due_date:
            continue
        if t.due_date < today:
            overdue += 1
        elif t.due_date <= horizon:
            soon.append((t.due_date, t.title, live[t.project_id]))
    for m in store.milestones:
        if m.done or m.project_id not in live or not m.due_date:
            continue
        if m.due_date < today:
            overdue += 1
        elif m.due_date <= horizon:
            soon.append((m.due_date, "◆ " + m.title, live[m.project_id]))
    for p in live.values():
        if p.deadline_date and p.deadline_date < today:
            overdue += 1
        elif p.deadline_date and p.deadline_date <= horizon:
            soon.append((p.deadline_date, "⚑ Deadline", p))
    soon.sort(key=lambda x: (x[0], x[1]))
    return Summary(cur, best, stars, len(goal_days), tasks_done, overdue, soon)


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_days(start: date) -> list[date]:
    return [start + timedelta(days=i) for i in range(7)]

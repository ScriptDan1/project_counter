"""Weekly review: Claude reads one week (Mon-Sun) of daily goals, finished tasks, milestones
and upcoming deadlines, and writes a short review per project plus what to focus on next.

One Messages API call per review (no agent, no tools). Results go to reviews.json keyed by
the week's Monday with a hash of what was sent, so a review shows as out of date once that
week's data changes. No Qt here; `anthropic` is imported inside functions only.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from core import Store, data_root, days_left_text, week_days

MODEL = "claude-opus-5-5"
MAX_NOTE = 600
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = """You write a weekly review for one person's personal projects, from the log \
their project tracker keeps. You get JSON with the week's daily goals (done or missed, and how \
often a goal was carried over), tasks finished, milestones reached, and open deadlines.

Write in plain Markdown, second person, under 250 words in total:
- One "### <project name>" section per project that had activity or a deadline within 14 days: \
what moved, what slipped (missed or repeatedly carried goals), and the deadline outlook.
- Then "### Next week": the 3 most useful concrete next steps across all projects, as bullets.
Be specific and factual; only use what the log shows. No preamble, no sign-off."""


class ReviewError(Exception):
    """User-facing problem (no key, API failure, refusal)."""


def week_payload(store: Store, monday: date) -> dict:
    days = week_days(monday)
    today = store.today()
    projects: dict[str, dict] = {}

    def proj(pid: str | None) -> dict:
        p = store.project(pid)
        name = p.name if p else "(deleted project)"
        return projects.setdefault(pid or "-", {
            "name": name, "status": p.status if p else "deleted",
            "deadline": p.deadline if p else None,
            "goals": [], "tasks_finished": [], "milestones_reached": []})

    for d in days:
        act = store.activity(d)
        for g in act["goals"]:
            proj(g.get("project_id"))["goals"].append({
                "day": d.isoformat(), "text": g["text"], "done": bool(g.get("done")),
                "carried": int(g.get("carried") or 0), "note": (g.get("note") or "")[:MAX_NOTE]})
        for t in act["tasks_done"]:
            proj(t.project_id)["tasks_finished"].append({"day": d.isoformat(), "title": t.title,
                                                          "note": (t.note or "")[:MAX_NOTE]})
        for m in act["milestones_done"]:
            proj(m.project_id)["milestones_reached"].append({"day": d.isoformat(), "title": m.title})

    end = days[-1]
    horizon = end + timedelta(days=14)
    upcoming = []
    for p in store.open_projects():
        if p.deadline_date and p.deadline_date <= horizon:
            upcoming.append({"project": p.name, "what": "project deadline", "due": p.deadline,
                             "status": days_left_text(p.deadline_date, min(today, end))})
            proj(p.id)
        for m in store.milestones_for(p.id):
            if not m.done and m.due_date and m.due_date <= horizon:
                pr = store.milestone_progress(m.id)
                upcoming.append({"project": p.name, "what": f"milestone: {m.title}", "due": m.due,
                                 "progress": f"{pr.done}/{pr.total} tasks",
                                 "status": days_left_text(m.due_date, min(today, end))})
                proj(p.id)
        for t in store.tasks_for(p.id):
            if not t.done and t.due_date and t.due_date <= horizon:
                upcoming.append({"project": p.name, "what": f"task: {t.title}", "due": t.due,
                                 "status": days_left_text(t.due_date, min(today, end))})
    upcoming.sort(key=lambda u: u["due"])

    body = {"week": f"{days[0].isoformat()} to {end.isoformat()}",
            "projects": sorted(projects.values(), key=lambda x: x["name"].lower()),
            "upcoming": upcoming}
    blob = json.dumps(body, sort_keys=True, ensure_ascii=False)
    return {**body, "monday": monday.isoformat(), "hash": hashlib.sha256(blob.encode()).hexdigest()[:16]}


def is_empty(payload: dict) -> bool:
    return not any(p["goals"] or p["tasks_finished"] or p["milestones_reached"] for p in payload["projects"])


def build_prompt(payload: dict) -> str:
    body = {k: payload[k] for k in ("week", "projects", "upcoming")}
    return "Here is the week's log:\n\n" + json.dumps(body, indent=1, ensure_ascii=False)


def make_client(key: str):
    if not key:
        raise ReviewError("No Claude API key yet. Add one in Edit → Claude API.")
    try:
        import anthropic
    except ImportError as e:
        raise ReviewError("The anthropic package isn't installed. Re-run install.sh.") from e
    return anthropic.Anthropic(api_key=key, timeout=180.0)


def _call(client, model: str, prompt: str):
    import anthropic

    try:
        return client.beta.messages.create(
            model=model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",  # a safety-classifier decline re-runs on a fallback model
            output_config={"effort": "low"},
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError as e:
        raise ReviewError("Claude rejected the API key. Check it in Edit → Claude API.") from e
    except anthropic.PermissionDeniedError as e:
        raise ReviewError("This API key isn't allowed to use that model.") from e
    except anthropic.NotFoundError as e:
        raise ReviewError(f"Model {model} wasn't found.") from e
    except anthropic.RateLimitError as e:
        raise ReviewError("Rate limited by the Claude API. Try again in a minute.") from e
    except anthropic.BadRequestError as e:
        raise ReviewError(f"Claude API: {e.message}") from e
    except anthropic.APIStatusError as e:
        raise ReviewError(f"Claude API error {e.status_code}. Try again later.") from e
    except anthropic.APIConnectionError as e:
        raise ReviewError("Couldn't reach the Claude API. Check your internet connection.") from e


def reply_text(response) -> str:
    if getattr(response, "stop_reason", None) == "refusal":
        raise ReviewError("Claude declined to write this review.")
    text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text").strip()
    if not text:
        raise ReviewError("Claude returned an empty review. Try again.")
    if response.stop_reason == "max_tokens":
        text += "\n\n*(cut off)*"
    return text


def write_review(client, payload: dict, model: str = MODEL) -> dict:
    """Runs on a worker thread. Returns the record to store."""
    response = _call(client, model, build_prompt(payload))
    return {"text": reply_text(response), "hash": payload["hash"], "model": getattr(response, "model", model),
            "updated": datetime.now().isoformat(timespec="seconds")}


def test_connection(client, model: str = MODEL) -> str:
    import anthropic

    try:
        return client.models.retrieve(model).display_name
    except anthropic.AuthenticationError as e:
        raise ReviewError("Claude rejected the API key.") from e
    except anthropic.NotFoundError as e:
        raise ReviewError(f"Model {model} isn't available to this key.") from e
    except anthropic.APIStatusError as e:
        raise ReviewError(f"Claude API error {e.status_code}.") from e
    except anthropic.APIConnectionError as e:
        raise ReviewError("Couldn't reach the Claude API.") from e


# ---- storage ------------------------------------------------------------------------


def default_path() -> Path:
    return data_root() / "reviews.json"


class ReviewStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.records = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            self.records = {}

    def get(self, monday: date) -> dict | None:
        return self.records.get(monday.isoformat())

    def put(self, monday: date, record: dict) -> None:
        self.records[monday.isoformat()] = record
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.records, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)


def status(record: dict | None, payload: dict) -> str:
    """'none' | 'current' | 'stale'."""
    if not record:
        return "none"
    return "current" if record.get("hash") == payload["hash"] else "stale"

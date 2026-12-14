# Project Counter

A tray app for Linux (PySide6, tested on Cinnamon/X11) for personal projects: plan a few goals each day, track milestones, tasks and deadlines, and see it all on a Gantt timeline. Forked from Study Counter, with learning features swapped for project ones.

## Features

- **Today:** the day's goals. Pick open tasks from any project ("From tasks") or type a quick goal. Ticking a task's goal finishes the task.
  - Each morning, unfinished goals from earlier days are listed with **Keep** (moves to today, marked ↻ carried) or **Drop**.
  - A day is a ★ when every goal on it was done.
- **Projects:** cards with status, progress and days to the deadline. Each project has:
  - **milestones** (bigger goals with due dates and their own progress);
  - a **task checklist** grouped by milestone, with To do / Doing / Done, due dates and notes;
  - ☀ to put a task on today's list.
- **Timeline:** a Gantt chart of projects, milestones and dated tasks, with deadline flags, a today line and overdue items in red. Zoom by week, month or quarter. Double-click any bar to edit it.
- **History:** streaks, 30-day ★ rate, tasks done, what's due in the next 7 days, and a per-project grid of daily goals.
- **Output:** what got done each day of the week, plus a Claude **weekly review** per project with next steps. It's one request, sent only when you press Write review.
- **Obsidian:** a daily "Project Log" note with goals (checkboxes), finished tasks and milestones, linked to `[[project]]` pages.
- **Storage:** move the data folder to another drive.

## Install

Needs PySide6 (system Python) and `uv`.

```bash
./install.sh
```

The installer creates a venv at `~/.local/share/project-counter/venv` (reusing system PySide6), copies the app to `~/.local/share/project-counter/app`, and adds menu and autostart entries. It runs alongside Study Counter: separate data, settings, tray icon and API key.

## Data

Kept outside this repo:

- **projects, goals and reviews:** `~/.local/share/project-counter/` (movable from within the app);
- **API key:** `~/.config/project-counter/secrets.json`, mode 0600. Paste it in Edit → Claude API.

## Tests

```bash
QT_QPA_PLATFORM=offscreen ~/.local/share/project-counter/venv/bin/python -m unittest
```

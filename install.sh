#!/usr/bin/env bash
# Installs Project Counter to ~/.local/share/project-counter/app, adds it to the app menu
# and to login autostart. Re-run after editing the code to update the installed copy.
#
# Runs from its own venv (~/.local/share/project-counter/venv) that reuses the system
# PySide6 (--system-site-packages) and adds the `anthropic` SDK for the weekly review.
# Needs `uv` (Arch's system Python is externally managed and has no pip).
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
DEST="$DATA/project-counter/app"
VENV="$DATA/project-counter/venv"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
APPS="$DATA/applications"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"

/usr/bin/python3 -c "import PySide6" || { echo "PySide6 is missing for /usr/bin/python3" >&2; exit 1; }
[ -x "$UV" ] || { echo "uv not found; install it or create $VENV yourself" >&2; exit 1; }

if [ ! -x "$VENV/bin/python" ]; then
  "$UV" venv --system-site-packages --python /usr/bin/python3 "$VENV"
fi
"$UV" pip install --quiet --python "$VENV/bin/python" "anthropic>=2,<3"
"$VENV/bin/python" -c "import anthropic, PySide6"

mkdir -p "$DEST" "$AUTOSTART" "$APPS"
cp "$SRC"/core.py "$SRC"/obsidian.py "$SRC"/review.py "$SRC"/gantt.py "$SRC"/ui_common.py \
   "$SRC"/storage.py "$SRC"/storage_ui.py "$SRC"/app.py "$DEST/"

entry() {
cat <<DESKTOP
[Desktop Entry]
Type=Application
Name=Project Counter
Comment=Daily goals, milestones, tasks and a Gantt timeline for your projects
Exec="$VENV/bin/python" "$DEST/app.py"
Icon=view-calendar-tasks
Terminal=false
Categories=Utility;Office;ProjectManagement;
DESKTOP
}

entry > "$APPS/project-counter.desktop"
{ entry; echo "X-GNOME-Autostart-enabled=true"; echo "X-GNOME-Autostart-Delay=6"; } \
  > "$AUTOSTART/project-counter.desktop"

echo "Installed to:      $DEST"
echo "Python (venv):     $VENV"
echo "Autostart entry:   $AUTOSTART/project-counter.desktop"
echo "Menu entry:        $APPS/project-counter.desktop"
echo "Data file:         $DATA/project-counter/projects.json"
echo
echo "Start it now with: \"$VENV/bin/python\" \"$DEST/app.py\" &"

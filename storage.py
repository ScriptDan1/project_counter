"""Move Project Counter's data folder (projects, weekly reviews, attachments) to another place, e.g. a second drive. No Qt here.

A move copies every data file, checks each copy (size + SHA-256), and only then points the
app at the new folder and deletes the old copies. Anything that goes wrong before the switch
leaves the old data untouched and removes the partial copy.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import uuid
from pathlib import Path

import core

DATA_ITEMS = ("projects.json", "reviews.json", "attachments")
DATA_GLOBS = ("projects.json.*",)  # backups the app made (before-entry-ids, v1-backup, ...)
FOLDER_NAME = "ProjectCounter"      # made inside the folder you pick
HEADROOM = 50 * 1024 * 1024


class StorageError(Exception):
    """User-facing storage problem."""


def data_files(root: Path) -> list[Path]:
    """Every file belonging to the data (relative to root), not the app code or venv."""
    out: list[Path] = []
    tops = [root / n for n in DATA_ITEMS] + [p for g in DATA_GLOBS for p in sorted(root.glob(g))]
    for top in tops:
        if top.is_symlink():
            continue
        if top.is_file():
            out.append(top.relative_to(root))
        elif top.is_dir():
            for dirpath, _dirs, files in os.walk(top):
                for f in sorted(files):
                    p = Path(dirpath) / f
                    if p.is_file() and not p.is_symlink():
                        out.append(p.relative_to(root))
    return out


def data_size(root: Path) -> int:
    return sum((root / f).stat().st_size for f in data_files(root))


def has_data(root: Path) -> bool:
    return (root / "projects.json").is_file()


def resolve_target(picked: Path) -> Path:
    """The folder you pick -> the data folder used: the picked folder itself if it already
    is a Project Counter data folder (or the default location), else <picked>/ProjectCounter."""
    picked = Path(picked).expanduser()
    if (picked / core.STORAGE_MARKER).exists() or picked == core.default_data_root():
        return picked
    return picked / FOLDER_NAME


def _inside(a: Path, b: Path) -> bool:
    a, b = a.resolve(), b.resolve()
    return a == b or b in a.parents


def supports_unix_permissions(folder: Path) -> bool:
    """The review database (PostgreSQL) needs a 0700 folder; exFAT/NTFS can't do that."""
    probe = folder / f".sc-perm-{uuid.uuid4().hex[:8]}"
    try:
        probe.mkdir()
        probe.chmod(0o700)
        return stat.S_IMODE(probe.stat().st_mode) == 0o700
    except OSError:
        return False
    finally:
        try:
            probe.rmdir()
        except OSError:
            pass


def check_target(target: Path, current: Path) -> None:
    """Raise StorageError if data can't move from current to target."""
    target, current = Path(target), Path(current)
    if not target.is_absolute():
        raise StorageError("Pick a full folder path.")
    if _inside(target, current) or _inside(current, target):
        raise StorageError("That's the current data folder, or inside it (or contains it). Pick another place.")
    if has_data(target):
        raise StorageError(f"{target} already has Project Counter data. Use it instead, or pick another folder.")
    parent = target if target.exists() else target.parent
    if not parent.is_dir():
        raise StorageError(f"{parent} doesn't exist. Is the drive plugged in and mounted?")
    if not os.access(parent, os.W_OK):
        raise StorageError(f"Project Counter can't write to {parent}.")
    if not supports_unix_permissions(parent):
        raise StorageError(
            f"The drive holding {parent} can't keep Linux file permissions (it's probably exFAT "
            "or NTFS), which the review database needs. Format it as ext4 and try again.")
    need = data_size(current) + HEADROOM
    free = shutil.disk_usage(parent).free
    if free < need:
        raise StorageError(f"Not enough space there: need {need / 1e6:.0f} MB, {free / 1e6:.0f} MB free.")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_pointer(root: Path | None) -> None:
    """Point the app at root (None = default location). Atomic."""
    cfg = core.storage_config_path()
    if root is None or Path(root) == core.default_data_root():
        cfg.unlink(missing_ok=True)
        return
    cfg.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.with_suffix(".tmp")
    tmp.write_text(json.dumps({"data_dir": str(root)}, indent=1), encoding="utf-8")
    os.replace(tmp, cfg)


def mark(root: Path) -> None:
    (root / core.STORAGE_MARKER).write_text(
        "This folder holds Project Counter's data. Don't delete this file: the app uses it to "
        "check the drive is connected.\n", encoding="utf-8")


def move_data(target: Path, progress=None) -> dict:
    """Move the data from the current folder to target, verified. progress(done, total)
    in bytes. Returns {"files", "bytes", "from", "to"}."""
    current = core.data_root()
    target = Path(target)
    check_target(target, current)
    files = data_files(current)
    total = sum((current / f).stat().st_size for f in files)
    created = not target.exists()
    target.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    done = 0
    try:
        _copy_dirs(current, target)  # every folder, even empty ones 
        for rel in files:
            src, dst = current / rel, target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied.append(rel)
            if dst.stat().st_size != src.stat().st_size or _sha256(dst) != _sha256(src):
                raise StorageError(f"The copy of {rel} didn't match the original. Nothing was moved.")
            done += src.stat().st_size
            if progress:
                progress(done, total)
        _copy_dirs(current, target)  # restore folder permissions/times after writing into them
        if target != core.default_data_root():
            mark(target)
        write_pointer(target)
    except BaseException:
        for rel in copied:  # undo: the old data is still complete and in use
            (target / rel).unlink(missing_ok=True)
        _prune_empty(target, keep_root=not created)
        raise
    # switched: now remove the old copies (only the data files, never app code or venv)
    for rel in files:
        (current / rel).unlink(missing_ok=True)
    for name in ("attachments",):
        if (current / name).is_dir():
            _prune_empty(current / name, keep_root=False)
    if current != core.default_data_root():
        (current / core.STORAGE_MARKER).unlink(missing_ok=True)
        _prune_empty(current, keep_root=False)
    return {"files": len(files), "bytes": total, "from": current, "to": target}


def use_existing(target: Path) -> None:
    """Point the app at a folder that already holds Project Counter data (e.g. after a
    reinstall). The current data is left where it is."""
    target = Path(target)
    if not has_data(target):
        raise StorageError(f"{target} has no Project Counter data.")
    if target != core.default_data_root() and not (target / core.STORAGE_MARKER).exists():
        mark(target)
    write_pointer(target)


def _copy_dirs(src_root: Path, dst_root: Path) -> None:
    """Recreate the folder tree, empty folders included, with the same permissions."""
    for name in ("attachments",):
        top = src_root / name
        if not top.is_dir():
            continue
        for dirpath, _dirs, _files in os.walk(top):
            dst = dst_root / Path(dirpath).relative_to(src_root)
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copystat(dirpath, dst)


def _prune_empty(top: Path, keep_root: bool) -> None:
    if not top.is_dir():
        return
    for dirpath, _dirs, _files in sorted(os.walk(top), key=lambda t: -len(t[0])):
        p = Path(dirpath)
        if p == top and keep_root:
            continue
        try:
            p.rmdir()
        except OSError:
            pass

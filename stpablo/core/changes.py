"""The change log (spec 4.8): every change St.Pablo makes to files is recorded with what, where, when and why,
with a backup first, so it can be undone one at a time or a whole setup at once.

Kinds: "changed" (a file that existed: its backup is restored), "created" (a new file: deleted, only if nobody edited
it since), "folder" (a new folder such as .venv or node_modules: deleted). Backups live in ~/.stpablo/backups/."""
import hashlib
import shutil
import time
import uuid
from pathlib import Path

from stpablo.core import projects

MAX_BACKUP = 5_000_000   # top-level files bigger than this are not backed up before a command (and not tracked)


class UndoError(Exception):
    pass


def _table(db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS changes (
        id INTEGER PRIMARY KEY, setup TEXT NOT NULL, folder TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL,
        backup TEXT, digest TEXT, why TEXT NOT NULL, at TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0)""")


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _backup_dir() -> Path:
    d = projects._home() / "backups" / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def record(setup: str, folder: Path, kind: str, path: Path, why: str, backup: Path | None = None) -> None:
    digest = _digest(path) if kind == "created" and path.is_file() else None
    with projects._db() as db:
        _table(db)
        db.execute("INSERT INTO changes (setup, folder, kind, path, backup, digest, why, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (setup, str(folder.resolve()), kind, str(path.resolve()), str(backup) if backup else None, digest, why, projects._now()))


def write_file(setup: str, folder: Path, rel: str, content: str, why: str) -> None:
    """Write one file inside `folder`, backing up the old one, and record it."""
    target = folder / rel
    if target.is_symlink() or not target.resolve().is_relative_to(folder.resolve()):
        raise UndoError(f"{rel} is outside the folder, so St.Pablo did not write it.")
    backup = None
    if existed := target.exists():
        backup = _backup_dir() / Path(rel).name
        shutil.copy2(target, backup)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    record(setup, folder, "changed" if existed else "created", target, why, backup)


def before_command(folder: Path) -> dict:
    """What the folder's top level looks like before a command, with backups of its small files."""
    snap, backups = {}, None
    for p in folder.iterdir():
        if p.is_symlink():
            continue
        if p.is_dir():
            snap[p.name] = None
        elif p.stat().st_size <= MAX_BACKUP:
            backups = backups or _backup_dir()
            shutil.copy2(p, backups / p.name)
            snap[p.name] = _digest(p)
    return {"snap": snap, "backups": backups}


def after_command(setup: str, folder: Path, before: dict, why: str) -> list[str]:
    """Record what a command created or changed at the folder's top level; returns the names."""
    snap, backups, names = before["snap"], before["backups"], []
    for p in sorted(folder.iterdir()):
        if p.is_symlink():
            continue
        if p.name not in snap:
            record(setup, folder, "folder" if p.is_dir() else "created", p, why)
            names.append(p.name)
        elif p.is_file() and snap[p.name] and _digest(p) != snap[p.name]:
            record(setup, folder, "changed", p, why, backups / p.name)
            names.append(p.name)
    return names


def listing(setup: str | None = None) -> list[dict]:
    with projects._db() as db:
        _table(db)
        sql, args = "SELECT * FROM changes", ()
        if setup:
            sql, args = sql + " WHERE setup = ?", (setup,)
        return [dict(r) for r in db.execute(sql + " ORDER BY id", args)]


def last() -> dict | None:
    return next((c for c in reversed(listing()) if not c["undone"]), None)


def describe(c: dict) -> str:
    what = {"changed": "changed", "created": "created", "folder": "created the folder"}[c["kind"]]
    return f"{c['at'][:16].replace('T', ' ')}  [{c['setup']}]  {what} {c['path']}  ({c['why']})"


def undo(c: dict) -> str:
    """Undo one change; returns what was done. Raises UndoError with a plain reason when it would lose work."""
    path, folder = Path(c["path"]), Path(c["folder"])
    if c["undone"]:
        raise UndoError("this change was already undone.")
    if path.is_symlink() or path == folder or not path.resolve().is_relative_to(folder):
        raise UndoError(f"{path} is no longer inside {folder}; St.Pablo leaves it alone.")
    if c["kind"] == "changed":
        if not c["backup"] or not Path(c["backup"]).is_file():
            raise UndoError(f"the backup of {path.name} is missing, so St.Pablo cannot put the old version back.")
        if path.exists():   # keep what is there now, in case it holds later work
            shutil.copy2(path, _backup_dir() / path.name)
        shutil.copy2(c["backup"], path)
        done = f"put back the earlier {path.name}"
    elif c["kind"] == "created":
        if path.exists() and _digest(path) != c["digest"]:
            raise UndoError(f"{path.name} was edited after St.Pablo created it. Delete it yourself if you no longer need it.")
        path.unlink(missing_ok=True)
        done = f"deleted {path.name}"
    else:
        shutil.rmtree(path, ignore_errors=True)
        done = f"deleted the folder {path.name}"
    with projects._db() as db:
        db.execute("UPDATE changes SET undone = 1 WHERE id = ?", (c["id"],))
    return done

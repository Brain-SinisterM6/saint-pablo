"""Projects and memory (spec 5.4). One SQLite file holds the projects and every message (the session log); each
project's decisions live in a Markdown file the user can read and edit; a main index lists the projects.

  ~/.stpablo/stpablo.db                      projects, messages
  ~/.stpablo/projects/<slug>/memory.md       the project's memory (decisions, conventions)
  ~/.stpablo/index.md                        main index, rebuilt after every change
  ~/projects/<slug>/                         the code St.Pablo builds (stpablo.core.build); never deleted by St.Pablo
"""
import re
import shutil
from contextlib import contextmanager
import sqlite3
from datetime import datetime, timezone

from stpablo.core import settings

MAX_NAME = 60
MAX_MEMORY = 6000   # characters of memory.md given to the AI with every message


class ProjectError(Exception):
    pass


def _home():
    return settings.path().parent


@contextmanager
def _db():
    """One connection per use: committed on success, rolled back on error, always closed."""
    _home().mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(_home() / "stpablo.db")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
            created TEXT NOT NULL, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            role TEXT NOT NULL, content TEXT NOT NULL, at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS messages_project ON messages(project_id, id);
        CREATE TABLE IF NOT EXISTS builds (
            project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
            spec TEXT NOT NULL, files TEXT NOT NULL, done TEXT NOT NULL, folder TEXT NOT NULL,
            status TEXT NOT NULL, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS queue (
            id INTEGER PRIMARY KEY, project TEXT, text TEXT NOT NULL, reason TEXT, at TEXT NOT NULL,
            done INTEGER NOT NULL DEFAULT 0);
    """)
    try:
        with db:
            yield db
    finally:
        db.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(name: str) -> str:
    """"Wallpaper App!" -> "wallpaper-app": letters, digits and dashes only, so it is safe as a folder name."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:MAX_NAME]


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())[:MAX_NAME]
    if not slugify(name):
        raise ProjectError("a project name needs at least one letter or digit.")
    return name


def _row(r) -> dict:
    return {"slug": r["slug"], "name": r["name"], "created": r["created"], "updated": r["updated"]}


def all_projects() -> list[dict]:
    with _db() as db:
        return [_row(r) for r in db.execute("SELECT * FROM projects ORDER BY updated DESC")]


def find(name_or_slug: str) -> dict | None:
    slug = slugify(name_or_slug or "")
    with _db() as db:
        r = db.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
    return _row(r) if r else None


def create(name: str) -> dict:
    name = _clean_name(name)
    slug, now = slugify(name), _now()
    try:
        with _db() as db:
            db.execute("INSERT INTO projects (slug, name, created, updated) VALUES (?, ?, ?, ?)", (slug, name, now, now))
    except sqlite3.IntegrityError:
        raise ProjectError(f'a project called "{name}" already exists. Open it, or choose another name.')
    memory = memory_path(slug)
    memory.parent.mkdir(parents=True, exist_ok=True)
    if not memory.exists():
        memory.write_text(f"# {name}\n\nWhat St.Pablo remembers about this project. You can edit this file.\n\n")
    write_index()
    return find(slug)


def rename(slug: str, new_name: str) -> dict:
    p = _need(slug)
    new_name = _clean_name(new_name)
    new_slug = slugify(new_name)
    if new_slug != p["slug"] and find(new_slug):
        raise ProjectError(f'a project called "{new_name}" already exists.')
    with _db() as db:
        db.execute("UPDATE projects SET slug = ?, name = ?, updated = ? WHERE slug = ?", (new_slug, new_name, _now(), p["slug"]))
    old_dir = memory_path(p["slug"]).parent
    if new_slug != p["slug"] and old_dir.exists():
        old_dir.rename(memory_path(new_slug).parent)
    write_index()
    return find(new_slug)


def delete(slug: str) -> None:
    """Removes the project's conversation and memory. Never touches a code folder (spec: those need their own confirmation)."""
    p = _need(slug)
    with _db() as db:
        db.execute("DELETE FROM projects WHERE slug = ?", (p["slug"],))
    shutil.rmtree(memory_path(p["slug"]).parent, ignore_errors=True)
    write_index()


def _need(slug: str) -> dict:
    p = find(slug)
    if not p:
        raise ProjectError(f'there is no project called "{slug}".')
    return p


# ---- Session log ----

def add_message(slug: str, role: str, content: str) -> None:
    now = _now()
    with _db() as db:
        cur = db.execute("UPDATE projects SET updated = ? WHERE slug = ?", (now, slug))
        if cur.rowcount:
            db.execute("INSERT INTO messages (project_id, role, content, at) SELECT id, ?, ?, ? FROM projects WHERE slug = ?",
                       (role, content, now, slug))
    if cur.rowcount:
        from stpablo.core import knowledge   # the session log layer of the knowledge base (spec 5.4)
        knowledge.add(slug, "session", f"{role}: {content}", "conversation")


def history(slug: str, limit: int = 200) -> list[dict]:
    with _db() as db:
        rows = db.execute("""SELECT role, content FROM (
                               SELECT m.id, m.role, m.content FROM messages m JOIN projects p ON p.id = m.project_id
                               WHERE p.slug = ? ORDER BY m.id DESC LIMIT ?) ORDER BY id""", (slug, limit)).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


# ---- Memory ----

def memory_path(slug: str):
    return _home() / "projects" / slugify(slug) / "memory.md"


def memory(slug: str) -> str:
    try:
        return memory_path(slug).read_text()[-MAX_MEMORY:]
    except OSError:
        return ""


def queue_add(project: str | None, text: str, reason: str) -> None:
    """A task the local model found too hard, kept for when an online provider is available (spec 5.2, 5.6)."""
    with _db() as db:
        db.execute("INSERT INTO queue (project, text, reason, at) VALUES (?, ?, ?, ?)", (project, text, reason, _now()))


def queued() -> list[dict]:
    with _db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM queue WHERE done = 0 ORDER BY id")]


def queue_done(task_id: int | None = None) -> None:
    """Mark one task done, or all of them (None)."""
    with _db() as db:
        db.execute("UPDATE queue SET done = 1 WHERE done = 0" + (" AND id = ?" if task_id else ""), (task_id,) if task_id else ())


def remember(slug: str, fact: str) -> bool:
    """Adds one line to memory.md. False when it is empty or already there."""
    fact = " ".join(fact.split()).strip(" .-")[:300]
    if not fact or fact.lower() in memory(slug).lower():
        return False
    path = memory_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(f"- {fact} ({datetime.now().strftime('%d %b %Y')})\n")
    from stpablo.core import knowledge   # the project layer of the knowledge base (spec 5.4)
    knowledge.add(slug, "project", fact, "memory.md")
    return True


def write_index() -> None:
    lines = ["# St.Pablo projects", "", "Rebuilt by St.Pablo after every change; edit each project's memory.md instead.", ""]
    for p in all_projects():
        lines.append(f"- **{p['name']}** (`{p['slug']}`), last used {p['updated'][:10]}: projects/{p['slug']}/memory.md")
    (_home() / "index.md").write_text("\n".join(lines) + "\n")

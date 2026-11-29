"""Build from plain sentences (spec 4.1, 14.1 principle 5). Separate stages, each its own AI call:

  understand and clarify  "build a todo app" -> at most one round of questions
  spec                    a short Markdown spec with the file list, shown with [Build it | Change something]
  build                   one AI call per file, written into ~/projects/<slug>; saved after each file, so a
                          stopped build resumes with "continue building"

  check and refine        stpablo.core.check: read-only checks, then build scripts only after a yes; errors fixed by the AI

Languages: Python, JavaScript, Java (including Android Studio projects) and C++."""
import functools
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Iterator

from stpablo.core import conversation, env_scan, projects
from stpablo.core.ai import AIError

BUILD_RE = re.compile(r"^\s*(?:please\s+)?(?:build|make|create|generate|write)\s+(?:me\s+)?(?:a|an)\s+(.+?)\s*$", re.I)
BUILD_IT_RE = re.compile(r"^\s*(?:ok,?\s+|please\s+)?(?:build|make)\s+(?:it|this|the project)(?:\s+now)?[.!]?\s*$", re.I)
CONTINUE_RE = re.compile(r"^\s*(?:continue|resume)(?: the)? build(?:ing)?[.!]?\s*$", re.I)
APPROVE = {"build it", "yes", "y", "ok", "okay", "go", "go ahead", "build", "start", "oui"}
CANCEL = {"cancel", "stop", "no", "n", "never mind", "forget it", "non"}

MAX_FILES = 40
MAX_FILE_BYTES = 200_000
CONTEXT_BYTES = 30_000   # files already written that are shown to the AI when it writes the next one
SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# Folders an editor or git may run things from when the project is opened: never written by a build.
FORBIDDEN = {".git", ".vscode", ".idea"}

SPEC_SYSTEM = (
    "You are St.Pablo's planner. The user wants software built. Write a short spec in Markdown, in exactly this shape:\n"
    "# <project name, 2 to 4 words>\n"
    "Language: <Python, JavaScript, Java, Android (Java) or C++>\n"
    "## What it does\n<two or three sentences>\n"
    "## Features\n- <one per line>\n"
    "## Files\n- `relative/path` - <what the file holds>\n\n"
    "Rules: only Python, JavaScript (HTML and CSS are fine for web pages), Java or C++. A phone app is an Android "
    "Studio project in Java with Gradle files (settings.gradle, build.gradle, app/build.gradle, AndroidManifest.xml); "
    "no Gradle wrapper (gradlew, gradle-wrapper.jar) and no images or other binary files: use vector drawables in XML. "
    "C++ uses C++17 with a CMakeLists.txt. If the user wants another language (Kotlin, C#, Swift, PHP...), reply with "
    "only: UNSUPPORTED: <the language>. "
    f"Keep it as small as the request allows, at most {MAX_FILES} files, relative paths only, include a README.md. "
    "Do not write any code in the spec. "
    "Answer in the language the user writes in, but keep the headings and 'Language:' in English."
)
ASK = ("If something essential is genuinely unclear, instead of the spec ask at most three short questions: a line "
       "containing only QUESTIONS:, then one numbered question per line, each followed by up to four short answer "
       "choices in square brackets separated by |. Otherwise write the spec.")
NO_ASK = "You already asked your questions: write the spec now, choosing sensible defaults for anything still open."
FILE_SYSTEM = ("You are St.Pablo's builder. Write the complete content of one file of the project described by the spec. "
               "Reply with the file content only: no explanation, no Markdown fences. Make it work with the other files.")


def projects_dir() -> Path:
    return Path(os.environ.get("STPABLO_PROJECTS") or Path.home() / "projects")


@functools.cache
def _environment() -> str:   # scanned once per run: it calls every tool's --version
    return env_scan.summary(env_scan.scan())


def safe_path(path: str) -> str | None:
    """A file path from the AI, or None when it could leave the project folder or touch a forbidden folder."""
    path = path.strip().strip("`'\"")
    parts = path.split("/")
    if not path or len(path) > 200 or len(parts) > 12:   # Android: app/src/main/java/com/example/app/X.java
        return None
    if any(p in ("", ".", "..") or not SEGMENT_RE.match(p) or p.lower() in FORBIDDEN for p in parts):
        return None
    return path


def parse_spec(text: str) -> dict | None:
    """{"name", "language", "files": [[path, purpose]]} from a spec, or None when it cannot be read."""
    name = re.search(r"^#\s+(.+?)\s*$", text, re.M)
    language = re.search(r"^\**Language:?\**:?\s*(.+?)\s*$", text, re.M | re.I)
    section = re.search(r"^##\s+Files\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S | re.I)
    if not (name and section):
        return None
    files, seen = [], {"SPEC.md"}   # St.Pablo writes SPEC.md itself
    for line in section.group(1).splitlines():
        m = re.match(r"^\s*[-*]\s*(`[^`]+`|\S+)\s*(?:[-:–—]\s*(.*))?$", line)
        if not m:
            continue
        path = safe_path(m.group(1))
        if path is None:
            return {"error": f"the spec names a file St.Pablo will not write: {m.group(1)}"}
        if path not in seen:
            seen.add(path)
            files.append([path, (m.group(2) or "").strip()])
    if not files:
        return None
    if len(files) > MAX_FILES:
        return {"error": f"the spec has {len(files)} files; the limit is {MAX_FILES}. Ask for a smaller first version."}
    return {"name": name.group(1).strip("# "), "language": language.group(1) if language else "", "files": files}


# ---- Saved builds (one per project) ----

def load(slug: str) -> dict | None:
    with projects._db() as db:
        r = db.execute("SELECT b.* FROM builds b JOIN projects p ON p.id = b.project_id WHERE p.slug = ?", (slug,)).fetchone()
    if not r:
        return None
    return {"spec": r["spec"], "files": json.loads(r["files"]), "done": json.loads(r["done"]),
            "folder": r["folder"], "status": r["status"]}


def save(slug: str, b: dict) -> None:
    with projects._db() as db:
        db.execute("""INSERT OR REPLACE INTO builds (project_id, spec, files, done, folder, status, updated)
                      SELECT id, ?, ?, ?, ?, ?, ? FROM projects WHERE slug = ?""",
                   (b["spec"], json.dumps(b["files"]), json.dumps(b["done"]), b["folder"], b["status"], projects._now(), slug))


# ---- Stages ----

def _ask(session, system: str, user: str) -> str:
    return "".join(session.ai.stream([{"role": "system", "content": system}, {"role": "user", "content": user}]))


RETRY_WAIT = 5


def _ask_retrying(session, system: str, user: str) -> str:
    """Free providers are often briefly busy (503): one file is tried up to three times before the build stops."""
    for attempt in range(3):
        try:
            return _ask(session, system, user)
        except AIError as e:
            if e.kind != "provider" or attempt == 2:
                raise
            time.sleep(RETRY_WAIT)


def _error(session, text: str) -> dict:
    return {"type": "status", "state": "error", "text": f"{session.name} hit a problem: {text}"}


def start(request: str, session) -> Iterator[dict]:
    session.draft = {"request": request, "answers": [], "changes": None, "spec": None}
    yield from _draft(session)


def _draft(session) -> Iterator[dict]:
    """The clarify and spec stages: questions (once), or a spec shown with [Build it | Change something]."""
    d = session.draft
    yield {"type": "status", "state": "thinking", "text": f"{session.name} is drafting the spec..."}
    system = f"{SPEC_SYSTEM}\n{NO_ASK if d['answers'] or d['spec'] else ASK}\nThis computer has: {_environment()}."
    if session.project:
        system += f"\nThe project is \"{session.project['name']}\". Decisions to respect:\n{projects.memory(session.project['slug'])}"
    user = d["request"] + "".join(f"\n\nAnswers to your questions:\n{a}" for a in d["answers"])
    if d["spec"]:
        user += f"\n\nYour current spec:\n{d['spec']}\n\nChange it like this, and write the whole spec again:\n{d['changes']}"
    try:
        text = _ask(session, system, user).strip()
    except AIError as e:
        session.pending = None
        yield _error(session, e.message)
        return
    if m := re.match(r"^\W*UNSUPPORTED:\s*(.+)", text):
        session.pending, session.draft = None, None
        yield {"type": "message", "text": (f"{session.name} builds Python, JavaScript, Java and C++ projects for now; "
                                            f"{m.group(1).strip()} needs a language pack, which arrives later.")}
        return
    q = conversation.QUESTIONS_RE.search(text)
    if q and not d["answers"] and not d["spec"] and (items := conversation.parse_questions(text[q.end():])):
        session.pending = "build?"
        if intro := text[:q.start()].strip():
            yield {"type": "message", "text": intro}
        yield {"type": "status", "state": "asking", "text": f"{session.name} has " + ("a question:" if len(items) == 1 else "a few questions:")}
        yield {"type": "questions", "items": items}
        return
    spec = parse_spec(text)
    if spec is None or "error" in spec:
        session.pending = None
        yield _error(session, spec["error"] if spec else "the AI's spec could not be read. Try again, or describe the app differently.")
        return
    d["spec"], d["parsed"], session.pending = text, spec, "spec?"
    yield {"type": "message", "text": text}
    yield {"type": "status", "state": "asking", "text": f"{session.name} has a question:"}
    yield {"type": "questions", "items": [{"text": f"Build {spec['name']} ({len(spec['files'])} files)?",
                                           "options": ["Build it", "Change something"]}]}


def respond(text: str, session) -> Iterator[dict]:
    """The user's answer while a build waits: answers to the questions, or a reply to the spec."""
    word = text.lower().strip().rstrip(".!")
    if word in CANCEL:
        session.pending, session.draft = None, None
        yield {"type": "status", "state": "done", "text": f"{session.name} cancelled the build."}
        return
    if session.pending == "build?":
        session.draft["answers"].append(text)
        yield from _draft(session)
    elif word in APPROVE:
        session.pending = None
        yield from _approve(session)
    elif word == "change something":
        yield {"type": "message", "text": "What would you like to change? Type it below."}
    else:
        session.draft["changes"] = text
        yield from _draft(session)


def _approve(session) -> Iterator[dict]:
    d, session.draft = session.draft, None
    if session.project:
        slug = session.project["slug"]
    else:   # "build a ..." with no project open: the spec names it
        base, n = d["parsed"]["name"], 1
        while projects.find(name := base if n == 1 else f"{base} {n}"):
            n += 1
        try:
            slug = projects.create(name)["slug"]
        except projects.ProjectError as e:
            yield _error(session, str(e))
            return
    folder = projects_dir() / slug
    if load(slug):   # changing a finished build comes with the check and refine stages (week 6)
        yield _error(session, "this project already has a build. Start a new project for another one.")
        return
    if folder.exists() and any(folder.iterdir()):
        yield _error(session, (f"{folder} already has files, and St.Pablo never overwrites them. "
                               "Start a new project for this build, or move that folder away."))
        return
    projects.add_message(slug, "user", d["request"])
    projects.add_message(slug, "assistant", d["spec"])
    if session.project:
        session.history += [{"role": "user", "content": d["request"]}, {"role": "assistant", "content": d["spec"]}]
    else:   # opened after saving, so the page's restored conversation already holds the request and the spec
        yield from conversation.open_project(session, projects.find(slug))
    b = {"spec": d["spec"], "files": d["parsed"]["files"], "done": [], "folder": str(folder), "status": "building"}
    save(slug, b)
    yield from _run(session, b)


def resume(session) -> Iterator[dict]:
    b = load(session.project["slug"]) if session.project else None
    if not b or b["status"] == "done":
        yield {"type": "message", "text": "There is no stopped build to continue in this project."}
        return
    yield from _run(session, b)


def _run(session, b: dict) -> Iterator[dict]:
    """The build stage: one file at a time, saved after each, so "continue building" resumes at the next one."""
    slug, folder, total, started = session.project["slug"], Path(b["folder"]), len(b["files"]), time.monotonic()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SPEC.md").write_text(b["spec"].rstrip() + "\n")
    plan = "\n".join(f"- {p}: {why}" for p, why in b["files"])
    for path, purpose in b["files"]:
        if path in b["done"]:
            continue
        yield {"type": "progress", "file": path, "n": len(b["done"]) + 1, "total": total}
        written = _written(folder, b["done"])
        try:
            content = _strip_fences(_ask_retrying(session, FILE_SYSTEM, (
                f"Spec:\n{b['spec']}\n\nAll files:\n{plan}\n\n{written}"
                f"Write the file {path} ({purpose}).")))
        except AIError as e:
            b["status"] = "stopped"
            save(slug, b)
            yield _error(session, f"{e.message} {len(b['done'])} of {total} files are written. Say \"continue building\" to carry on.")
            return
        if len(content.encode()) > MAX_FILE_BYTES:
            b["status"] = "stopped"
            save(slug, b)
            yield _error(session, f"the AI wrote more than {MAX_FILE_BYTES // 1000} KB for {path}, so St.Pablo stopped.")
            return
        target = folder / path
        if not target.resolve().is_relative_to(folder.resolve()):   # also checked in safe_path: belt and braces
            yield _error(session, f"{path} would be outside the project folder.")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        b["done"].append(path)
        save(slug, b)
    b["status"] = "done"
    save(slug, b)
    from stpablo.core import check   # check uses this module's helpers

    def finish() -> Iterator[dict]:
        yield {"type": "status", "state": "done", "text": (f"{session.name} has finished. Project: {shown(folder)}  |  "
                                                            f"Files: {total}  |  Time: {_duration(time.monotonic() - started)}")}
        if editor := open_in_editor(folder):
            yield {"type": "status", "state": "done", "text": f"{session.name} opened the project in {editor}."}
        else:
            yield {"type": "message", "text": f"No editor was found (VS Code or Android Studio). Open the folder {shown(folder)} in yours."}
    yield from check.after_build(session, b, finish)


def shown(folder: Path) -> str:
    return str(folder).replace(str(Path.home()), "~", 1)


def _written(folder: Path, done: list[str]) -> str:
    # shortcut: shows earlier files only while they fit in 30 KB; past that the AI sees just the file list. Fine for small projects.
    parts, size = [], 0
    for p in done:
        text = (folder / p).read_text(errors="replace")
        size += len(text)
        if size > CONTEXT_BYTES:
            break
        parts.append(f"--- {p} ---\n{text}\n")
    return "Files already written:\n" + "".join(parts) + "\n" if parts else ""


def _strip_fences(text: str) -> str:
    lines = text.strip("\n").splitlines()
    if lines and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    return "\n".join(lines) + "\n"


def _duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s}s" if m else f"{s}s"


def _android_studio() -> str | None:
    found = next((p for c in ("studio", "studio.sh", "android-studio") if (p := shutil.which(c))), None)
    return found or next((str(p) for f in env_scan.KNOWN_FOLDERS["Android Studio"]
                          if (p := Path(f).expanduser() / "bin" / "studio.sh").exists()), None)


def open_in_editor(folder: Path) -> str | None:
    """Opens the project (Android projects in Android Studio when it is installed); the editor's name, or None."""
    from stpablo.core.check import is_android
    editors = [("Android Studio", _android_studio())] if is_android(folder) else []
    name, cmd = next(((n, c) for n, c in [*editors, ("VS Code", shutil.which("code"))] if c), (None, None))
    if cmd:
        subprocess.Popen([cmd, str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return name

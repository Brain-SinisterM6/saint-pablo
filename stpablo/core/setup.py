"""Repo setup assistant (spec 4.6, roadmap week 8): "help me run the code in ~/Downloads/x".

  safety scan   stpablo.core.scan first: Danger stops, Warning asks
  understand    language, framework, dependencies, database, configuration and entry point, read from the files
                (rules, not the AI: it works offline and gives the same answer every time)
  compare       what it needs against the environment scan
  plan          plain-language steps with the exact commands; [Yes | Step by step | No]
  set up        each command only after a yes; every change logged for `stpablo undo` (stpablo.core.changes)
  guide         SETUP-GUIDE.md, and a README.md when there is none

Stop rule: St.Pablo never installs or upgrades system tools, never uses sudo, never changes system settings, never
touches a database and never overwrites a configuration file. Those become instructions for the user, with a safer
alternative (a private .venv, another port, a separate database)."""
import json
import os
import re
import shutil
import socket
import subprocess
import tomllib
from pathlib import Path
from typing import Iterator

from stpablo.core import changes, env_scan, projects, scan

SETUP_RE = re.compile(r"^\s*(?:please\s+)?(?:help\s+me\s+)?(?:run|set\s*up|install)\s+(?:(?:the\s+)?(?:code|project|repo)\s+)?"
                      r"(?:(?:in|at|from)\s+)?(.+?)\s*$", re.I)
STEP_TIMEOUT = 1800
ENV_EXAMPLES = (".env.example", ".env.sample", ".env.dist", "example.env")
VENV_PY = Path(".venv") / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
HOW = {   # where to get a tool St.Pablo will not install itself
    "Python": "https://www.python.org/downloads/ (Ubuntu: sudo apt install python3 python3-venv)",
    "Node.js": "https://nodejs.org (several versions side by side: https://github.com/nvm-sh/nvm)",
    "npm": "comes with Node.js: https://nodejs.org",
    "Yarn": "npm install --global yarn (or: corepack enable)",
    "pnpm": "npm install --global pnpm (or: corepack enable)",
    "PHP": "https://www.php.net/downloads (Ubuntu: sudo apt install php-cli; Windows: XAMPP)",
    "Composer": "https://getcomposer.org/download/",
    "Java": "https://adoptium.net (Ubuntu: sudo apt install openjdk-17-jdk)",
    "Maven": "https://maven.apache.org/install.html (Ubuntu: sudo apt install maven)",
    "Gradle": "https://gradle.org/install/",
    "CMake": "https://cmake.org/download/ (Ubuntu: sudo apt install cmake)",
    "C++ (g++)": "Ubuntu: sudo apt install build-essential; macOS: xcode-select --install",
    "MySQL": "https://dev.mysql.com/downloads/ (or XAMPP)",
    "PostgreSQL": "https://www.postgresql.org/download/",
    "Android Studio": "https://developer.android.com/studio",
}
SAFER = {"Python": "install the newer Python next to the one you have (pyenv, or python.org), so other projects keep theirs",
         "Node.js": "install the newer Node.js with nvm, which keeps several versions side by side",
         "PHP": "install the newer PHP next to the current one (XAMPP or a second php package)",
         "Java": "install the newer JDK next to the current one and point JAVA_HOME at it in this terminal only"}
DB_WORDS = {"mysql": "MySQL", "mariadb": "MySQL", "pgsql": "PostgreSQL", "postgres": "PostgreSQL",
            "postgresql": "PostgreSQL", "mongodb": "MongoDB", "mongodb+srv": "MongoDB"}
DATABASES = {"MySQL": {"mysql", "mysql2", "pymysql", "mysqlclient", "mysql-connector-python"},
             "PostgreSQL": {"pg", "psycopg2", "psycopg2-binary", "psycopg", "asyncpg"},
             "MongoDB": {"mongoose", "mongodb", "pymongo", "motor"}}
PORTS = {"Django": 8000, "Flask": 5000, "FastAPI": 8000, "Streamlit": 8501, "Next.js": 3000, "Vite": 5173,
         "React": 3000, "Express": 3000, "Laravel": 8000}
OTHER_PORT = {"Django": "python manage.py runserver {p}", "Flask": "flask run --port {p}", "FastAPI": "uvicorn ... --port {p}",
              "Streamlit": "streamlit run ... --server.port {p}", "Next.js": "npm run dev -- -p {p}",
              "Vite": "npm run dev -- --port {p}", "Laravel": "php artisan serve --port={p}"}


def _version(v: str | None) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def min_version(spec: str | None) -> str | None:
    """'>=3.10' -> '3.10', '^18.0' -> '18.0', '~=3.9' -> '3.9'.
    shortcut: upper limits (<4) are ignored; fine until a project pins an old version."""
    if not spec:
        return None
    m = re.search(r"(?:>=|\^|~=|~|==|>)\s*v?(\d+(?:\.\d+)*)", spec) or re.match(r"^\s*v?(\d+(?:\.\d+)*)", spec)
    return m.group(1) if m else None


def _read(folder: Path, name: str) -> str:
    return scan._read(folder / name)


def _env_example(folder: Path) -> tuple[str | None, dict]:
    for name in ENV_EXAMPLES:
        if text := _read(folder, name):
            values = dict(re.findall(r"^[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=[ \t]*\"?([^\"\n#]*)\"?", text, re.M))   # [ \t]: an empty value stays empty
            return name, values
    return None, {}


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def analyse(folder: Path, tools: dict[str, str | None] | None = None) -> dict:
    """What the project is and needs, and the plan. `tools`: name -> version from the environment scan."""
    if tools is None:
        tools = {t["name"]: t["version"] for t in env_scan.scan()["tools"]}
    a = {"kind": "", "framework": None, "needs": [], "steps": [], "notes": [], "start": None}
    deps = {n.lower() for _, _, n, _ in scan.dependencies(folder)}

    def need(label: str, tool: str, minimum: str | None = None) -> bool:
        found = tools.get(tool, False)
        ok = found is not False and (not minimum or not found or _version(found) >= _version(minimum))
        status = "Not found" if found is False else f"Found: {tool} {found or ''}".rstrip()
        a["needs"].append({"label": label, "status": status, "ok": ok, "tool": tool})
        if found is False:
            a["notes"].append(f"Install {tool} yourself: {HOW.get(tool, 'see its website')}. St.Pablo does not install system tools.")
        elif not ok:
            a["notes"].append(f"This project needs {tool} {minimum} or newer and you have {found}. St.Pablo will not upgrade it: "
                              f"other projects may depend on your current version. Safer: {SAFER.get(tool, 'install the newer version next to the current one')}.")
        return ok

    def step(text: str, argv: list[str] | None = None, internet: bool = False, file: tuple[str, str] | None = None):
        a["steps"].append({"text": text, "argv": argv, "internet": internet, "file": file})

    pkg = {}
    if pj := _read(folder, "package.json"):
        try:
            pkg = json.loads(pj)
        except ValueError:
            a["notes"].append("package.json could not be read (it is not valid JSON).")
    py = any(folder.glob("requirements*.txt")) or (folder / "pyproject.toml").is_file() or (folder / "setup.py").is_file()

    # ---- Python ----
    if py:
        pyproject = {}
        try:
            pyproject = tomllib.loads(_read(folder, "pyproject.toml")).get("project", {})
        except tomllib.TOMLDecodeError:
            pass
        wanted = min_version(pyproject.get("requires-python") or _read(folder, ".python-version").strip()
                             or _read(folder, "runtime.txt").replace("python-", ""))
        a["framework"] = next((f for f, d in (("Django", "django"), ("FastAPI", "fastapi"), ("Flask", "flask"),
                                              ("Streamlit", "streamlit")) if d in deps), None)
        if (folder / "manage.py").is_file():
            a["framework"] = "Django"
        a["kind"] = f"Python {'web application (' + a['framework'] + ')' if a['framework'] else 'project'}"
        need(f"Python {wanted or '3'}" + (" or newer" if wanted else ""), "Python", wanted)
        if (folder / ".venv").exists():
            a["notes"].append("The project already has a .venv folder: St.Pablo installs into it and does not recreate it.")
        else:
            step("Create a private Python environment in .venv, so nothing is installed for the whole computer",
                 ["python3", "-m", "venv", ".venv"])
        req = folder / "requirements.txt"
        if req.is_file() and not req.is_symlink():
            step("Install the project's Python packages into .venv", [str(VENV_PY), "-m", "pip", "install", "-r", "requirements.txt"], True)
        elif (folder / "pyproject.toml").is_file() or (folder / "setup.py").is_file():
            step("Install the project and its Python packages into .venv", [str(VENV_PY), "-m", "pip", "install", "-e", "."], True)
        if a["framework"] == "Django":
            step("Prepare the database tables (Django migrate)", [str(VENV_PY), "manage.py", "migrate"])
            a["start"] = f"{VENV_PY} manage.py runserver"
        elif a["framework"] == "Streamlit":
            a["start"] = f"{VENV_PY} -m streamlit run {_first(folder, ('app.py', 'main.py', 'streamlit_app.py'))}"
        elif a["framework"] == "FastAPI":
            module = next((p.stem for p in folder.glob("*.py") if "FastAPI(" in _read(folder, p.name)), "main")
            a["start"] = f"{VENV_PY} -m uvicorn {module}:app --reload"
        elif a["framework"] == "Flask":
            a["start"] = f"{VENV_PY} -m flask --app {_first(folder, ('app.py', 'main.py', 'wsgi.py'))} run"
        elif entry := _first(folder, ("main.py", "app.py", "run.py", "__main__.py"), None):
            a["start"] = f"{VENV_PY} {entry}"

    # ---- JavaScript ----
    if pkg:
        all_deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
        fw = next((f for f, d in (("Next.js", "next"), ("Vite", "vite"), ("React", "react-scripts"), ("Express", "express"),
                                  ("Vue", "vue"), ("React", "react")) if d in all_deps), None)
        a["framework"] = a["framework"] or fw
        a["kind"] = a["kind"] or f"JavaScript {'application (' + fw + ')' if fw else 'project'}"
        wanted = min_version((pkg.get("engines") or {}).get("node"))
        need(f"Node.js {wanted or ''}".rstrip() + (" or newer" if wanted else ""), "Node.js", wanted)
        if (folder / "pnpm-lock.yaml").is_file():
            need("pnpm", "pnpm") and step("Install the project's packages (pnpm)", ["pnpm", "install", "--frozen-lockfile"], True)
        elif (folder / "yarn.lock").is_file():
            need("Yarn", "Yarn") and step("Install the project's packages (Yarn)", ["yarn", "install", "--frozen-lockfile"], True)
        elif all_deps:
            lock = (folder / "package-lock.json").is_file()
            step("Install the project's packages into node_modules" + (" (exact versions from package-lock.json)" if lock else ""),
                 ["npm", "ci" if lock else "install"], True)
        scripts = pkg.get("scripts") or {}
        a["start"] = a["start"] or ("npm run dev" if "dev" in scripts else "npm start" if "start" in scripts
                                    else f"node {pkg['main']}" if isinstance(pkg.get("main"), str) else None)

    # ---- PHP ----
    if composer := _read(folder, "composer.json"):
        try:
            cj = json.loads(composer)
        except ValueError:
            cj = {}
        laravel = (folder / "artisan").is_file()
        a["framework"] = a["framework"] or ("Laravel" if laravel else None)
        a["kind"] = a["kind"] or f"PHP {'web application (Laravel)' if laravel else 'project'}"
        wanted = min_version((cj.get("require") or {}).get("php"))
        need(f"PHP {wanted or ''}".rstrip() + (" or newer" if wanted else ""), "PHP", wanted)
        need("Composer", "Composer")
        step("Install the project's PHP packages into vendor", ["composer", "install"], True)
        if laravel:
            a["start"] = "php artisan serve"

    # ---- Java and C++ ----
    android = any(folder.rglob("AndroidManifest.xml")) if (folder / "settings.gradle").exists() or (folder / "settings.gradle.kts").exists() else False
    if android:
        a["kind"] = a["kind"] or "Android app (Java or Kotlin, Gradle)"
        need("Android Studio", "Android Studio")
        a["notes"].append("Android apps are set up by Android Studio: open the folder there and it downloads what the project needs.")
    elif (folder / "pom.xml").is_file():
        a["kind"] = a["kind"] or "Java project (Maven)"
        need("Java", "Java") and need("Maven", "Maven")
        step("Build the project with Maven", ["mvn", "-q", "package", "-DskipTests"], True)
    elif any((folder / f).is_file() for f in ("build.gradle", "build.gradle.kts")):
        a["kind"] = a["kind"] or "Java project (Gradle)"
        need("Java", "Java")
        if (folder / "gradlew").is_file():
            step("Build the project with its Gradle wrapper (it downloads Gradle the first time)", ["sh", "gradlew", "build"], True)
        elif need("Gradle", "Gradle"):
            step("Build the project with Gradle", ["gradle", "build"], True)
    elif (folder / "CMakeLists.txt").is_file():
        a["kind"] = a["kind"] or "C++ project (CMake)"
        need("A C++ compiler", "C++ (g++)") and need("CMake", "CMake")
        step("Prepare the build in the build folder (CMake)", ["cmake", "-S", ".", "-B", "build"])
        step("Compile the project", ["cmake", "--build", "build"])
    elif (folder / "Makefile").is_file():
        a["kind"] = a["kind"] or "C or C++ project (Makefile)"
        need("A C++ compiler", "C++ (g++)")
        step("Compile the project (make)", ["make"])

    # ---- Configuration, database, port ----
    example, values = _env_example(folder)
    if example and (folder / ".env").exists():
        a["notes"].append(f"There is already a .env file: St.Pablo keeps it and does not overwrite it with {example}.")
    elif example:
        a["steps"].insert(_after_install(a), {"text": f"Create the .env configuration file from {example} (check its values afterwards)",
                                              "argv": None, "internet": False, "file": (".env", _read(folder, example))})
        if a["framework"] == "Laravel":
            a["steps"].append({"text": "Create the app's secret key in .env", "argv": ["php", "artisan", "key:generate"],
                               "internet": False, "file": None})
    db_kind = (values.get("DB_CONNECTION") or values.get("DATABASE_URL", "").split(":")[0]).lower()
    db = DB_WORDS.get(db_kind) or next((d for d, names in DATABASES.items() if names & deps), None)
    if db:
        if db in ("MySQL", "PostgreSQL"):
            need(f"{db} database server", db)
        name = values.get("DB_DATABASE") or values.get("DB_NAME") or projects.slugify(folder.name).replace("-", "_")
        a["notes"].append(f"Create a database called {name} in {db} yourself (and put its user and password in .env). "
                          "St.Pablo does not touch databases, so an existing one can never be overwritten; "
                          "use a new database for this project rather than one another project uses.")
        if a["framework"] == "Laravel":
            a["steps"].append({"text": "Prepare the database tables (after you created the database)",
                               "argv": ["php", "artisan", "migrate"], "internet": False, "file": None})
    raw = (values.get("PORT") or values.get("APP_PORT") or "").strip()
    port = int(raw) if raw.isdigit() else PORTS.get(a["framework"] or "")
    if port and _port_in_use(port):
        other = OTHER_PORT.get(a["framework"] or "", "").format(p=port + 1) or f"port {port + 1}"
        a["notes"].append(f"Port {port} is already used by another program on this computer. St.Pablo will not stop it or "
                          f"change its settings. Start this project on another port: {other}.")
    if any((folder / f).exists() for f in ("docker-compose.yml", "compose.yaml", "Dockerfile")):
        a["notes"].append("The project also has Docker files; St.Pablo sets it up without Docker (Docker is outside its scope).")
    if not a["kind"]:
        a["kind"] = "project St.Pablo does not recognise (no requirements.txt, package.json, composer.json, pom.xml, Gradle or CMake file)"
    return a


def _first(folder: Path, names: tuple, default="app.py"):
    return next((n for n in names if (folder / n).is_file()), default)


def _after_install(a: dict) -> int:
    """.env goes after the package installs and before migrations and key generation."""
    return next((i for i, s in enumerate(a["steps"]) if s["argv"] and any(w in s["argv"] for w in ("migrate", "key:generate"))), len(a["steps"]))


def blocked(a: dict) -> list[str]:
    return [n["tool"] for n in a["needs"] if not n["ok"]]


def shown(s: dict) -> str:
    return " ".join(s["argv"]) if s["argv"] else f"write {s['file'][0]}"


def plan_text(folder: Path, a: dict) -> str:
    lines = [f"This is a {a['kind']}.", ""]
    if a["needs"]:
        width = max(len(n["label"]) for n in a["needs"]) + 2
        lines += ["It needs:", *(f"- {n['label']:<{width}} {n['status']:<26} {'OK' if n['ok'] else 'MISSING'}" for n in a["needs"]), ""]
    if a["steps"]:
        lines += ["Setup plan:", *(f"{i}. {s['text']}  ({shown(s)})" for i, s in enumerate(a["steps"], 1)), ""]
    if a["notes"]:
        lines += ["For you to know or do:", *(f"- {n}" for n in a["notes"]), ""]
    if a["start"]:
        lines.append(f"To start it afterwards (in {folder}): {a['start']}")
    return "\n".join(lines).rstrip()


def guide(folder: Path, a: dict) -> str:
    """SETUP-GUIDE.md: the same plan, written so a person (or their team) can repeat it without St.Pablo."""
    out = [f"# Setting up {folder.name}", "", f"This is a {a['kind']}. Written by St.Pablo.", ""]
    if a["needs"]:
        out += ["## What you need", "", *(f"- {n['label']}" + (f": {HOW[n['tool']]}" if n["tool"] in HOW else "") for n in a["needs"]), ""]
    if a["steps"]:
        out += ["## Steps", "", "Run these in the project folder, in this order:", ""]
        for i, s in enumerate(a["steps"], 1):
            cmd = " ".join(s["argv"]) if s["argv"] else f"cp {_example_name(s)} .env"
            out += [f"{i}. {s['text']}:", "", "   ```", f"   {cmd}", "   ```", ""]
    if a["notes"]:
        out += ["## Good to know", "", *(f"- {n}" for n in a["notes"]), ""]
    if a["start"]:
        out += ["## Start it", "", "```", a["start"], "```", ""]
    out += ["## Undo", "", f"`stpablo undo --setup {projects.slugify(folder.name)}` removes what St.Pablo set up "
            "(.venv, node_modules, vendor, .env...). Database changes are not undone: drop the database yourself.", ""]
    return "\n".join(out)


def _example_name(s: dict) -> str:
    return re.search(r"from (\S+)", s["text"]).group(1)


# ---- The conversation ----

def sentence(text: str, session):
    """A handler for "help me run the code in <folder>" / "set up <folder>", or None (not a folder: ordinary chat)."""
    if not (m := SETUP_RE.match(text)):
        return None
    folder = Path(m.group(1).strip("\"'")).expanduser()
    if not folder.is_dir() or folder.is_symlink():
        return None
    return lambda s: start(folder.resolve(), s)


def _status(session, state, text):
    return {"type": "status", "state": state, "text": f"{session.name} {text}"}


def _ask(session, text, options):
    yield _status(session, "asking", "has a question:")
    yield {"type": "questions", "items": [{"text": text, "options": options}]}


def start(folder: Path, session) -> Iterator[dict]:
    if not session.local:
        yield _status(session, "error", "sets up folders only for someone at the computer running it.")
        return
    yield _status(session, "thinking", f"is scanning {folder.name} for safety...")
    report = scan.scan(folder, offline=session.mode == "offline")
    # .venv, node_modules... that an earlier St.Pablo setup created here are expected, not a warning
    ours = {Path(c["path"]) for c in changes.listing() if c["kind"] == "folder" and not c["undone"] and c["folder"] == str(folder)}
    report.findings = [f for f in report.findings if not (f.level == scan.WARNING and folder / f.path in ours)]
    if report.level == scan.DANGER:
        yield {"type": "message", "text": report.text(), "mono": True}
        yield _status(session, "error", "stopped: the safety scan found Danger, so it will not set this code up.")
        return
    if report.level == scan.WARNING:
        yield {"type": "message", "text": report.text(), "mono": True}
        session.pending, session.draft = "setup-warn?", {"folder": folder}
        yield from _ask(session, "The safety scan found warnings. Continue with the setup anyway?", ["Continue", "Stop"])
        return
    yield _status(session, "done", "found no threats. (No scan can prove code is safe.)")
    yield from _plan(folder, session)


def _plan(folder: Path, session) -> Iterator[dict]:
    yield _status(session, "thinking", "is analysing the project...")
    a = analyse(folder)
    yield {"type": "message", "text": plan_text(folder, a), "mono": True}
    runnable = a["steps"]
    if missing := blocked(a):
        yield _status(session, "done", f"can start once you have installed or updated: {', '.join(missing)}. "
                      f"Then say: set up {folder}")
        return
    if not runnable:
        yield _status(session, "done", "has no setup steps to run for this project.")
        return
    if session.mode == "offline" and any(s["internet"] for s in runnable):
        yield _status(session, "done", "is in offline mode, and some steps download packages. Say \"go online\", then set it up again.")
        return
    session.pending, session.draft = "setup?", {"folder": folder, "analysis": a, "i": 0, "step_by_step": False}
    yield from _ask(session, "May St.Pablo start?", ["Yes", "Step by step", "No"])


def respond(text: str, session) -> Iterator[dict]:
    word, d = text.lower().strip().rstrip(".!"), session.draft
    pending, session.pending = session.pending, None
    if pending == "setup-warn?":
        if word in ("continue", "yes", "y", "ok"):
            yield from _plan(d["folder"], session)
        else:
            session.draft = None
            yield _status(session, "done", "stopped. Nothing was changed.")
        return
    if pending == "setup?":
        if word in ("no", "n", "stop", "cancel"):
            session.draft = None
            yield _status(session, "done", "did not change anything. The plan is above if you want to do it yourself.")
            return
        d["step_by_step"] = word.startswith("step")
    elif pending == "setup-step?":
        if word in ("stop", "no", "n", "cancel"):
            yield from _finish(session, d, stopped=True)
            return
        if word == "skip":
            d["i"] += 1
        else:
            yield from _do(session, d)
            if session.pending is None and d.get("failed"):
                return
    yield from _run(session, d)


def _run(session, d: dict) -> Iterator[dict]:
    steps = d["analysis"]["steps"]
    while d["i"] < len(steps):
        if d["step_by_step"]:
            s = steps[d["i"]]
            session.pending = "setup-step?"
            yield from _ask(session, f"Step {d['i'] + 1} of {len(steps)}: {s['text']} ({shown(s)})?", ["Run it", "Skip", "Stop"])
            return
        yield from _do(session, d)
        if d.get("failed"):
            return
    yield from _finish(session, d)


def _do(session, d: dict) -> Iterator[dict]:
    """One step: a command (with the folder's changes logged) or a file St.Pablo writes."""
    folder, s, name = d["folder"], d["analysis"]["steps"][d["i"]], projects.slugify(d["folder"].name)
    n, total = d["i"] + 1, len(d["analysis"]["steps"])
    yield _status(session, "thinking", f"is on step {n} of {total}: {s['text']}...")
    if s["file"]:
        rel, content = s["file"]
        if (folder / rel).exists():   # created since the plan: never overwritten
            yield _status(session, "done", f"kept the existing {rel}.")
        else:
            changes.write_file(name, folder, rel, content, f"setup: {s['text']}")
        d["i"] += 1
        return
    argv = list(s["argv"])
    if argv[0] != str(VENV_PY):
        argv[0] = shutil.which(argv[0]) or argv[0]
    before = changes.before_command(folder)
    try:
        r = subprocess.run(argv, cwd=folder, capture_output=True, text=True, timeout=STEP_TIMEOUT)
        ok, output = r.returncode == 0, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        ok, output = False, f"it took longer than {STEP_TIMEOUT // 60} minutes and was stopped."
    except OSError as e:
        ok, output = False, str(e)
    made = changes.after_command(name, folder, before, f"setup: {s['text']}")
    if not ok:
        d["failed"] = True
        session.draft = None
        yield _status(session, "error", f"hit a problem at step {n} ({shown(s)}). Changes so far are kept; "
                      f"undo them with: stpablo undo --setup {name}")
        yield {"type": "message", "text": output[-1500:] or "(no output)", "mono": True}
        yield {"type": "message", "text": f"When it is fixed, say: set up {folder} (finished steps are skipped or quick)."}
        return
    d["i"] += 1
    if made:
        yield _status(session, "done", f"step {n} done (new or changed: {', '.join(made)}).")


def _finish(session, d: dict, stopped: bool = False) -> Iterator[dict]:
    folder, a, name = d["folder"], d["analysis"], projects.slugify(d["folder"].name)
    session.draft = None
    changes.write_file(name, folder, "SETUP-GUIDE.md", guide(folder, a), "setup: the setup guide")
    if not any((folder / n).exists() for n in ("README.md", "README", "README.rst", "README.txt")):
        changes.write_file(name, folder, "README.md", f"# {folder.name}\n\nA {a['kind']}.\n\n"
                           f"See SETUP-GUIDE.md to set it up." + (f"\n\nStart it with:\n\n```\n{a['start']}\n```\n" if a["start"] else "\n"),
                           "setup: README was missing")
        yield _status(session, "done", "wrote a README.md (there was none).")
    yield _status(session, "done", ("stopped the setup. " if stopped else "has finished the setup. ") +
                  f"SETUP-GUIDE.md is in {folder}. Undo everything with: stpablo undo --setup {name}")
    if a["start"] and not stopped:
        yield {"type": "message", "text": f"To start it: cd {folder} && {a['start']}"}

"""Check and refine (spec 14.1 principle 5, roadmap week 6): after a build, look for errors and let the AI fix them.

Owner's rule (29 Nov 2026): checks that only read the code run on their own (Python compiled in memory, node --check,
javac -proc:none, g++ -fsyntax-only). Anything that runs scripts the AI wrote (gradle, cmake, make) shows the exact
command and waits for a yes. Every rewritten file is backed up and logged first (stpablo.core.changes), so `stpablo undo` reverses it."""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Iterator

from stpablo.core import build, changes, scan
from stpablo.core.ai import AIError

ROUNDS = 3              # fix rounds before St.Pablo stops and shows what is left
MAX_OUTPUT = 6000       # characters of errors shown to the AI and the user
CHECK_TIMEOUT, SCRIPT_TIMEOUT = 60, 600
CHECK_RE = re.compile(r"^\s*(?:please\s+)?(?:check|fix)(?:\s+(?:it|the\s+(?:build|code|project|errors)))?[.!]?\s*$", re.I)
# An include outside the project would put that file's text in the error output, which goes to the AI provider.
OUTSIDE_INCLUDE = re.compile(r'^\s*#\s*include\s*[<"]\s*(?:/|[A-Za-z]:|[^>"]*\.\.)', re.M)
CPP = (".cpp", ".cc", ".cxx", ".c++")
FIX_PROMPT = "The check reported these errors:\n{errors}\n\nWrite the corrected complete file {path}."


def is_android(folder: Path) -> bool:
    return any(folder.rglob("AndroidManifest.xml"))


def _run(argv: list[str], folder: Path, timeout: int) -> str:
    """The output of a failed command ("" when it worked)."""
    try:
        r = subprocess.run(argv, cwd=folder, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"{' '.join(argv)} took longer than {timeout} seconds and was stopped."
    except OSError as e:
        return f"{argv[0]} could not start: {e}"
    return "" if r.returncode == 0 else (r.stdout + r.stderr).strip() or f"{argv[0]} failed ({r.returncode})"


def read_only(folder: Path, paths: list[str]) -> tuple[str, list[str]]:
    """(errors, notes): run every check that only reads the code. Notes say what was skipped and why."""
    errors, notes = [], []
    for p in paths:   # Python: compiled in memory, never run, no __pycache__ left behind
        if p.endswith(".py"):
            try:
                compile((folder / p).read_text(errors="replace"), p, "exec")
            except SyntaxError as e:
                errors.append(f"{p}:{e.lineno}: SyntaxError: {e.msg}")
    js = [p for p in paths if p.endswith((".js", ".mjs", ".cjs"))]
    if js and (node := shutil.which("node")):
        errors += [out for p in js if (out := _run([node, "--check", p], folder, CHECK_TIMEOUT))]
    elif js:
        notes.append("Node.js is not installed, so the JavaScript was not checked.")
    java = [p for p in paths if p.endswith(".java")]
    if java and is_android(folder):
        pass   # needs the Android libraries: checked by the gradle build instead
    elif java and (javac := shutil.which("javac")):
        with tempfile.TemporaryDirectory() as out:   # -proc:none: no annotation processors, nothing of the project runs
            errors.append(_run([javac, "-proc:none", "-implicit:none", "-d", out, *java], folder, CHECK_TIMEOUT))
    elif java:
        notes.append("Java (javac) is not installed, so the Java code was not checked.")
    cpp = [p for p in paths if p.endswith(CPP)]
    if cpp and (gpp := shutil.which("g++") or shutil.which("clang++")):
        if outside := [p for p in paths if p.endswith((*CPP, ".h", ".hpp")) and OUTSIDE_INCLUDE.search((folder / p).read_text(errors="replace"))]:
            notes.append(f"{outside[0]} includes a file outside the project, so St.Pablo did not check the C++ code.")
        else:
            errors += [out for p in cpp if (out := _run([gpp, "-std=c++17", "-fsyntax-only", "-I.", "-Iinclude", p], folder, CHECK_TIMEOUT))]
    elif cpp:
        notes.append("No C++ compiler (g++ or clang++) is installed, so the C++ code was not checked.")
    return "\n".join(e for e in errors if e)[:MAX_OUTPUT], notes


def script(folder: Path) -> tuple[list[list[str]] | None, str | None]:
    """(commands that run the project's own build scripts, or None; a note when the tool for them is missing)."""
    if any((folder / f).exists() for f in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")):
        if gradle := shutil.which("gradle"):
            return [[gradle, "assembleDebug" if is_android(folder) else "build", "--no-daemon", "--console=plain"]], None
        return None, "Gradle is not installed, so St.Pablo did not run the gradle build. Android Studio builds it when you open the project."
    if (folder / "CMakeLists.txt").exists():
        if cmake := shutil.which("cmake"):
            return [[cmake, "-S", ".", "-B", "build"], [cmake, "--build", "build"]], None
        return None, "CMake is not installed, so St.Pablo did not build the C++ project."
    if (folder / "Makefile").exists() and (make := shutil.which("make")):
        return [[make]], None
    return None, None


def _shown(cmds: list[list[str]]) -> str:
    return " && ".join(" ".join([Path(c[0]).name, *c[1:]]) for c in cmds)


def rewrite(session, slug: str, folder: Path, path: str, system: str, user: str, why: str) -> str | None:
    """Ask the AI for the whole file and write it (backed up and logged, so `stpablo undo` can reverse it).
    Returns a problem, or None when written."""
    content = build._strip_fences(build._ask_retrying(session, system, user))
    if len(content.encode()) > build.MAX_FILE_BYTES:
        return f"the AI wrote more than {build.MAX_FILE_BYTES // 1000} KB for {path}, so St.Pablo left it unchanged."
    try:
        changes.write_file(slug, folder, path, content, why)
    except changes.UndoError as e:
        return str(e)
    return None


def _files_in(errors: str, paths: list[str], folder: Path) -> list[str]:
    """The project files an error output names (node and gradle print full paths, the others relative ones)."""
    errors = errors.replace(f"{folder.resolve()}/", "").replace(f"{folder}/", "")
    return [p for p in paths if re.search(r"(?:^|[\s(\"'])" + re.escape(p) + r"(?=[:(\s,\"']|$)", errors, re.M)]


def refine(session, slug: str, folder: Path, b: dict, find_errors, doing: str = "checking the code") -> Iterator[dict]:
    """Find errors, fix the files they name, look again: at most ROUNDS fix rounds."""
    paths = [p for p, _ in b["files"]]
    for attempt in range(ROUNDS + 1):
        yield {"type": "status", "state": "thinking", "text": f"{session.name} is {doing}..."}
        errors = find_errors()
        if not errors:
            yield {"type": "status", "state": "done", "text": f"{session.name} found no errors" + (" after fixing them." if attempt else ".")}
            return
        bad = _files_in(errors, paths, folder)
        if attempt == ROUNDS or not bad:
            why = f"still finds errors after {ROUNDS} rounds of fixes" if bad else "found errors it cannot match to a file"
            yield {"type": "status", "state": "error", "text": f"{session.name} {why}. Say \"fix it\" to try again, or fix them in your editor."}
            yield {"type": "message", "text": errors, "mono": True}
            return
        for p in bad:
            yield {"type": "status", "state": "thinking", "text": f"{session.name} is fixing {p}..."}
            try:
                problem = rewrite(session, slug, folder, p, build.FILE_SYSTEM, (
                    f"Spec:\n{b['spec']}\n\n{build._written(folder, paths)}" + FIX_PROMPT.format(errors=errors, path=p)), "fixing errors the check found")
            except AIError as e:
                problem = e.message
            if problem:
                yield build._error(session, problem)
                return


def after_build(session, b: dict, finish) -> Iterator[dict]:
    """Run right after a build (or on "check it"): read-only checks, then ask before running build scripts.
    `finish` is what comes after (the finished line, opening the editor), now or once the user has answered."""
    slug, folder = session.project["slug"], Path(b["folder"])
    paths = [p for p, _ in b["files"]]
    notes = []

    def find():
        errors, found = read_only(folder, paths)
        notes[:] = found
        return errors
    yield from refine(session, slug, folder, b, find)
    for n in notes:
        yield {"type": "message", "text": n}
    # The AI sometimes names packages that do not exist; attackers register such names ("slopsquatting").
    for file, eco, name, _ in scan.dependencies(folder):
        if hit := scan.check_name(name, eco):
            yield {"type": "status", "state": "error" if hit[0] == scan.DANGER else "asking",
                   "text": f"{session.name} found a risky package in {file}: it {hit[1]}. Check the name before installing."}
    cmds, note = script(folder)
    if note:
        yield {"type": "message", "text": note}
    if not cmds:
        yield from finish()
        return
    session.pending, session.draft = "run?", {"cmds": cmds, "build": b, "finish": finish}
    yield {"type": "status", "state": "asking", "text": f"{session.name} has a question:"}
    yield {"type": "questions", "items": [{
        "text": (f"Run `{_shown(cmds)}` in {build.shown(folder)}? It runs the project's own build scripts, which the AI "
                 f"wrote, on this computer (up to {ROUNDS + 1} times while fixing errors)."),
        "options": ["Run it", "Skip"]}]}


def respond(text: str, session) -> Iterator[dict]:
    """The answer to "Run ...?"."""
    d, session.pending, session.draft = session.draft, None, None
    if text.lower().strip().rstrip(".!") in build.APPROVE | {"run it", "run"}:
        folder = Path(d["build"]["folder"])
        find = lambda: next((out for c in d["cmds"] if (out := _run(c, folder, SCRIPT_TIMEOUT))), "")[-MAX_OUTPUT:]  # noqa: E731
        yield from refine(session, session.project["slug"], folder, d["build"], find, f"running {_shown(d['cmds'])}")
    else:
        yield {"type": "status", "state": "done", "text": f"{session.name} did not run it."}
    yield from d["finish"]()


def check(session) -> Iterator[dict]:
    """"check it" / "fix it": check the open project's finished build again."""
    b = build.load(session.project["slug"]) if session.project else None
    if not b or b["status"] != "done":
        yield {"type": "message", "text": "There is no finished build to check in this project. Build one first (\"build a ...\")."}
        return
    yield from after_build(session, b, lambda: iter(()))

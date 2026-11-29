"""Documentation on request (spec 4.4): README.md, DEVNOTES.md and the explanation of one function.
Nothing here runs unless the user asks for it."""
import re
from pathlib import Path
from typing import Iterator

from stpablo.core import build, check
from stpablo.core.ai import AIError

DOC_RE = re.compile(r"^\s*(?:please\s+)?(?:write|make|create|generate|update)\s+(?:a\s+|the\s+)?"
                    r"(readme|devnotes|dev\s*notes|developer\s+notes|docs|documentation)(?:\.md)?[.!]?\s*$", re.I)
EXPLAIN_RE = re.compile(r"^\s*(?:please\s+)?explain\s+(?:the\s+|what\s+)?(?:function\s+|method\s+|class\s+)?`?"
                        r"([A-Za-z_][\w.]*?)`?(?:\(\))?(?:\s+(?:function|method|class|does))?\s*\??\s*$", re.I)
DOCS = {
    "README.md": ("You are St.Pablo's documenter. Write README.md for the people who will use this project: what it does, "
                  "what to install, how to run it, how to use it. Markdown only, no fences around the whole file."),
    "DEVNOTES.md": ("You are St.Pablo's documenter. Write DEVNOTES.md for developers: for each file, each function, method "
                    "and class in order: what it does, its inputs and outputs, and anything surprising. Markdown only, "
                    "no fences around the whole file."),
}
EXPLAIN = ("You are St.Pablo. Explain the code the user asks about to a developer new to this project: what it does, "
           "its inputs and outputs, how it fits with the rest, and anything surprising. Be clear and brief. "
           "Answer in the language the user writes in.")
CODE = (".py", ".js", ".mjs", ".cjs", ".ts", ".java", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".html", ".css")


def _build(session) -> dict | None:
    b = build.load(session.project["slug"]) if session.project else None
    return b if b and b["status"] == "done" else None


def sentence(text: str, session):
    """A handler for "write the readme", "write devnotes", "explain <name>", or None (not a documentation sentence)."""
    if m := DOC_RE.match(text):
        word = m.group(1).lower()
        names = ["README.md"] if word == "readme" else ["DEVNOTES.md"] if "note" in word else list(DOCS)
        return lambda s: write(s, names)
    if (m := EXPLAIN_RE.match(text)) and (b := _build(session)) and (where := _defined_in(Path(b["folder"]), b, m.group(1))):
        return lambda s: explain(s, b, m.group(1), where)
    return None   # "explain recursion": an ordinary question for the conversation


def write(session, names: list[str]) -> Iterator[dict]:
    if not (b := _build(session)):
        yield {"type": "message", "text": "There is no finished build in this project to document. Build one first (\"build a ...\")."}
        return
    slug, folder = session.project["slug"], Path(b["folder"])
    code = [p for p, _ in b["files"] if p not in DOCS]
    for name in names:
        yield {"type": "status", "state": "thinking", "text": f"{session.name} is writing {name}..."}
        existed = (folder / name).exists()
        try:
            problem = check.rewrite(session, slug, folder, name, DOCS[name],
                                    f"Spec:\n{b['spec']}\n\n{build._written(folder, code)}Write {name}.", f"writing {name} on request")
        except AIError as e:
            problem = e.message
        if problem:
            yield build._error(session, problem)
            return
        if name not in [p for p, _ in b["files"]]:
            b["files"].append([name, "documentation"])
            build.save(slug, b)
        yield {"type": "status", "state": "done", "text": f"{session.name} wrote {build.shown(folder / name)}" + (" (the old one is backed up: `stpablo undo` puts it back)." if existed else ".")}


def _defined_in(folder: Path, b: dict, name: str) -> list[str]:
    """The project's code files that mention the name, the file defining it first."""
    short = re.escape(name.rsplit(".", 1)[-1])
    found = []
    for p, _ in b["files"]:
        if p.endswith(CODE) and (f := folder / p).exists() and re.search(rf"\b{short}\b", text := f.read_text(errors="replace")):
            defines = re.search(rf"(?:def|function|class|interface|struct)\s+{short}\b|\b{short}\s*\([^;]*\)\s*\{{|{short}\s*=\s*(?:async\s*)?(?:function|\()", text)
            found.insert(0, p) if defines else found.append(p)
    return found


def explain(session, b: dict, name: str, where: list[str]) -> Iterator[dict]:
    folder = Path(b["folder"])
    yield {"type": "status", "state": "thinking", "text": f"{session.name} is reading {where[0]}..."}
    question = f"Explain {name}."
    answer = ""
    try:
        for piece in session.ai.stream([{"role": "system", "content": EXPLAIN},
                                        {"role": "user", "content": f"{build._written(folder, where)}{question}"}]):
            answer += piece
            yield {"type": "delta", "text": piece}
    except AIError as e:
        yield build._error(session, e.message)
        return
    session.history += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
    if session.project:
        build.projects.add_message(session.project["slug"], "user", question)
        build.projects.add_message(session.project["slug"], "assistant", answer)

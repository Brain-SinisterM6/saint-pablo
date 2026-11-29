"""The conversation engine (spec 14.1, principles 1 and 2): the terminal and the web page both send each
message here and show the events it yields, so every feature is written once.

Events: {"type": "status", "state": "thinking|done|idle|error", "text"}, {"type": "message", "text"},
{"type": "delta", "text"} (one piece of an answer, shown as it arrives), {"type": "mode", "mode"},
{"type": "questions", "items": [{"text", "options": [...]}]} (spec 3.3 "has a few questions": buttons on the web
page, a numbered list in the terminal), {"type": "project", "project": {"slug", "name"} | None} (the open project
changed), {"type": "history", "messages": [{"role", "text"}]} (the conversation of a project just opened),
{"type": "progress", "file", "n", "total"} (a build is writing file n of total).
A pending question: "offline?", "build?", "spec?", "run?" (may St.Pablo run the project's build scripts),
"setup-warn?", "setup?" or "setup-step?" (stpablo.core.setup)."""
import re
from dataclasses import dataclass, field
from typing import Iterator

from stpablo.core import projects
from stpablo.core.ai import AIError, AIProvider

MODES = ("online", "offline", "auto")
# Plain-sentence mode switching (spec 5.3): "go offline", "switch to online", "use auto mode".
MODE_RE = re.compile(r"^\s*(?:go|switch(?: to)?|use|set(?: mode)?(?: to)?)\s+(online|offline|auto)(?:\s+mode)?\s*$", re.I)
# The hidden end of an answer: REMEMBER: lines (saved to the project's memory) and the QUESTIONS: block (buttons).
TAIL_RE = re.compile(r"^[ \t]*\**(?:(?i:QUESTIONS):?\**[ \t]*$|REMEMBER:)", re.M)   # REMEMBER only in capitals
QUESTIONS_RE = re.compile(r"^[ \t]*\**QUESTIONS:?\**[ \t]*$", re.M | re.I)
REMEMBER_LINE = re.compile(r"^[ \t]*\**REMEMBER:\**[ \t]*(.+)$", re.M)
NEW_RE = re.compile(r"^\s*(?:new|create|start)(?: a)?(?: new)? project(?: called| named)?\s+(.+?)\s*$", re.I)
OPEN_RE = re.compile(r"^\s*(?:open|switch to|go to)(?: the)? project\s+(.+?)\s*$", re.I)
CLOSE_RE = re.compile(r"^\s*close(?: the)? project\s*$", re.I)
REMEMBER_RE = re.compile(r"^\s*remember(?: that)?[:,]?\s+(.+?)\s*$", re.I)
QUESTION_RE = re.compile(r"^\s*\d+[.)]\s*(.+?)\s*$")
CHOICES_RE = re.compile(r"\s*\[([^\]]*)\]")
# "scan ~/Downloads/repo", "safety scan ./x", "is ~/Downloads/repo safe?"
SCAN_RE = re.compile(r"^\s*(?:please\s+)?(?:safety\s+)?scan\s+(?:the\s+)?(?:folder\s+|repo\s+)?(.+?)\s*$|"
                     r"^\s*is\s+(?:the\s+)?(?:folder\s+|repo\s+)?(.+?)\s+safe\s*\??\s*$", re.I)
YES = {"yes", "y", "ok", "okay", "sure", "switch to offline", "go offline", "switch", "oui"}
HELP_RE = re.compile(r"^\s*(?:help|\?|commands|what can (?:you|st\.?\s*pablo) do\??)\s*$", re.I)
HELP = """What {name} understands (type it as a sentence):

Projects   new project <name>       open project <name>     close project
           remember that <decision>
Build      build a <what you want>  build it (from the conversation so far)
           continue building        check it / fix it
Documents  write the readme         write devnotes          explain <function>
Code you   scan <folder>            is <folder> safe?
received   help me run the code in <folder>   (or: set up <folder>)
Mode       go online / go offline / use auto mode

In a terminal also: stpablo undo, stpablo undo --list, stpablo undo --setup <name>,
stpablo scan <folder>, stpablo key, stpablo models. Anything else is a question for the AI."""
HISTORY = 20   # recent messages sent to the AI; older decisions reach it through the project memory

SYSTEM = (
    "You are St.Pablo, a developer tool that builds software from plain sentences. "
    "In this conversation you do not create files: help the user think through what they want to build, "
    "suggest a plan, and write short code examples when useful. When they are ready, tell them to say "
    "\"build it\" (or \"build a ...\"): St.Pablo then drafts a spec and writes the project. "
    "St.Pablo also does these itself when the user types the sentence, so point them to it rather than explaining by "
    "hand: \"scan <folder>\" (safety check of downloaded code), \"set up <folder>\" (run a downloaded project), "
    "\"check it\" / \"fix it\" (find and fix errors in the build), \"write the readme\", \"write devnotes\", "
    "\"explain <function>\", and \"help\" for the full list. "
    "When a request is unclear, ask at most three short questions before planning. Put them at the very end of "
    "your answer, after a line containing only QUESTIONS:, one per line, numbered, each followed by up to four "
    "short answer choices in square brackets separated by |, for example: "
    "1. Where should wallpapers come from? [a local folder | an online source] "
    "Write nothing after the questions. "
    "When the user settles a lasting decision about the project (language, platform, data source, a rule it must follow), "
    "add one line per decision at the end of your answer, before any questions: REMEMBER: <the decision in a few words>. "
    "Answer in the language the user writes in. Be clear and brief."
)


@dataclass
class Session:
    mode: str = "auto"
    name: str = "St.Pablo"   # the terminal says "St.Pablo", the web page "Saint Pablo" (owner's choice)
    ai: AIProvider | None = None
    history: list[dict] = field(default_factory=list)
    pending: str | None = None   # "offline?", "build?" (answers to build questions) or "spec?" (reply to a spec)
    draft: dict | None = None    # the build being planned (stpablo.core.build)
    project: dict | None = None  # {"slug", "name"}; None: chatting without saving
    local: bool = True           # on this computer (the terminal, or the web page at 127.0.0.1): may read its folders


def visible(answer: str) -> str:
    """The part of an answer shown to the user (the REMEMBER: and QUESTIONS: tail is hidden)."""
    m = TAIL_RE.search(answer)
    return answer[:m.start()].rstrip() if m else answer


def open_project(session: Session, p: dict | None) -> Iterator[dict]:
    session.project = {"slug": p["slug"], "name": p["name"]} if p else None
    session.history = projects.history(p["slug"]) if p else []
    yield {"type": "project", "project": session.project}
    yield {"type": "history", "messages": [{"role": m["role"], "text": visible(m["content"])} for m in session.history]}


def _system(session: Session) -> str:
    if not session.project:
        return SYSTEM
    return (f"{SYSTEM}\n\nThe open project is \"{session.project['name']}\". "
            f"What you remember about it (decisions to respect):\n{projects.memory(session.project['slug'])}")


def _project_sentence(text: str, session: Session) -> Iterator[dict] | None:
    """Plain sentences for projects: "new project X", "open project X", "close project", "remember that X"."""
    try:
        if m := NEW_RE.match(text):
            p = projects.create(m.group(1))
            return _done(session, open_project(session, p), f"{session.name} created the project {p['name']} and opened it.")
        if m := OPEN_RE.match(text):
            p = projects.find(m.group(1))
            if not p:
                raise projects.ProjectError(f'there is no project called "{m.group(1)}". Create it with: new project {m.group(1)}')
            return _done(session, open_project(session, p), f"{session.name} opened {p['name']}.")
        if CLOSE_RE.match(text):
            return _done(session, open_project(session, None), f"{session.name} closed the project.")
        if m := REMEMBER_RE.match(text):
            if not session.project:
                raise projects.ProjectError("open or create a project first, so St.Pablo knows where to remember it.")
            projects.remember(session.project["slug"], m.group(1))
            return iter([{"type": "status", "state": "done", "text": f"{session.name} will remember: {m.group(1)}"}])
    except projects.ProjectError as e:
        return iter([{"type": "status", "state": "error", "text": f"{session.name} hit a problem: {e}"}])
    return None


def _done(session: Session, events: Iterator[dict], note: str) -> Iterator[dict]:
    yield from events
    yield {"type": "status", "state": "done", "text": note}


def parse_questions(text: str) -> list[dict]:
    """The numbered lines after QUESTIONS: (at most 3), each with its answer choices."""
    items = []
    for line in text.splitlines():
        if m := QUESTION_RE.match(line):
            q = m.group(1)
            c = CHOICES_RE.search(q)   # the AI may put the choices mid-sentence: "Do you prefer [A | B]?"
            options = [o.strip() for o in c.group(1).split("|") if o.strip()][:4] if c else []
            items.append({"text": CHOICES_RE.sub("", q, count=1).strip(), "options": options})
    return items[:3]


def _ask_ai(session: Session) -> Iterator[dict]:
    """Stream the answer, holding back the hidden tail (REMEMBER: lines, QUESTIONS: block)."""
    answer, sent, cut = "", 0, None
    for piece in session.ai.stream([{"role": "system", "content": _system(session)}, *session.history[-HISTORY:]]):
        answer += piece
        if cut is None and (m := TAIL_RE.search(answer)):
            cut = m.start()
        safe = cut if cut is not None else max(sent, len(answer) - len("**QUESTIONS:**\n"))  # a marker may be half-arrived
        if safe > sent:
            yield {"type": "delta", "text": answer[sent:safe]}
            sent = safe
    if cut is None and len(answer) > sent:
        yield {"type": "delta", "text": answer[sent:]}
    session.history.append({"role": "assistant", "content": answer})
    tail = answer[cut:] if cut is not None else ""
    if session.project:   # the session log: saved only once the answer arrived whole
        slug = session.project["slug"]
        projects.add_message(slug, "user", session.history[-2]["content"])
        projects.add_message(slug, "assistant", answer)
        for fact in REMEMBER_LINE.findall(tail):
            if projects.remember(slug, fact):
                yield {"type": "status", "state": "done", "text": f"{session.name} will remember: {fact.strip()}"}
    q = QUESTIONS_RE.search(tail)
    if q and (items := parse_questions(tail[q.end():])):
        yield {"type": "status", "state": "asking", "text": f"{session.name} has " + ("a question:" if len(items) == 1 else "a few questions:")}
        yield {"type": "questions", "items": items}


def _scan(path: str, session: Session) -> Iterator[dict]:
    """The repository safety scan (spec 4.7). Only for someone at this computer: it reads its folders."""
    from stpablo.core import scan
    if not session.local:
        yield {"type": "status", "state": "error", "text": f"{session.name} scans folders only for someone at the computer running it."}
        return
    yield {"type": "status", "state": "thinking", "text": f"{session.name} is scanning {path.strip(chr(34) + chr(39))}..."}
    try:
        report = scan.scan(path.strip("\"'"), offline=session.mode == "offline")
    except (NotADirectoryError, OSError) as e:
        yield {"type": "status", "state": "error", "text": f"{session.name} hit a problem: {e}"}
        return
    yield {"type": "message", "text": report.text(), "mono": True}
    state = {"Danger": "error", "Warning": "asking", "Safe": "done"}[report.level]
    yield {"type": "status", "state": state, "text": f"{session.name} safety scan result: {report.level}."}


def _build_sentence(text: str, build, session: Session):
    """The build sentences: "build a ...", "build it" (from the conversation so far), "continue building",
    "check it" / "fix it", "write the readme" / "write devnotes", "explain <function>"."""
    from stpablo.core import check, document
    if check.CHECK_RE.match(text):
        return check.check
    if handler := document.sentence(text, session):
        return handler
    if m := build.BUILD_RE.match(text):
        return lambda s: build.start(text, s)
    if build.BUILD_IT_RE.match(text):
        return lambda s: build.start("\n".join(f"{m['role']}: {m['content']}" for m in s.history[-HISTORY:]) or text, s)
    if build.CONTINUE_RE.match(text):
        return build.resume
    return None


def handle(text: str, session: Session) -> Iterator[dict]:
    """Every event of _handle, with a line first whenever the AI provider changed (stpablo.core.ai.Fallback).
    An unexpected error never ends the session: it is saved to ~/.stpablo/errors.log and shown in one line."""
    try:
        for event in _handle(text, session):
            if note := getattr(session.ai, "note", None):
                session.ai.note = None
                yield {"type": "status", "state": "done", "text": note}
            yield event
    except Exception:   # a bug or an odd file must not crash the terminal or drop the browser tab
        import traceback
        session.pending, session.draft = None, None   # a half-answered question would trap the next message
        log = projects._home() / "errors.log"
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a") as f:
                f.write(f"--- {projects._now()}  message: {text[:200]!r}\n{traceback.format_exc()}\n")
        except OSError:
            pass
        yield {"type": "status", "state": "error",
               "text": f"{session.name} hit an unexpected problem and stopped that task. Details are in {log}."}


def _handle(text: str, session: Session) -> Iterator[dict]:
    text = text.strip()
    if not text:
        return
    from stpablo.core import build, check   # both use this module's helpers
    if session.pending and session.pending.startswith("setup"):
        from stpablo.core import setup
        yield from setup.respond(text, session)
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    if session.pending in ("build?", "spec?", "run?"):
        yield from (check.respond if session.pending == "run?" else build.respond)(text, session)
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    if session.pending == "offline?":
        session.pending = None
        if text.lower().rstrip(".!") in YES:
            text = "go offline"
        elif text.lower().rstrip(".!") in {"no", "n", "stay online", "non"}:
            yield {"type": "status", "state": "done", "text": f"{session.name} stays online. Try again when you are connected."}
            return
    if m := SCAN_RE.match(text):
        yield from _scan(m.group(1) or m.group(2), session)
        return
    if HELP_RE.match(text):
        yield {"type": "message", "text": HELP.format(name=session.name), "mono": True}
        return
    from stpablo.core import setup   # needs no AI: it reads the files with rules
    if setting_up := setup.sentence(text, session):
        yield from setting_up(session)
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    if (events := _project_sentence(text, session)) is not None:
        yield from events
        return
    if m := MODE_RE.match(text):
        session.mode = m.group(1).lower()
        note = (f"{session.name} is now offline. Switching to local model." if session.mode == "offline"
                else f"{session.name} is now in {session.mode} mode.")
        yield {"type": "mode", "mode": session.mode}
        yield {"type": "status", "state": "done", "text": note}
        return
    building = _build_sentence(text, build, session)
    if building and session.mode != "offline" and session.ai is not None:
        yield from building(session)
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    yield {"type": "status", "state": "thinking", "text": f"{session.name} is thinking..."}
    if session.mode == "offline":
        yield {"type": "message", "text": (f"{session.name} is in offline mode, and the local model arrives in week 9 of the build. "
                                            "Type \"go online\" to use your AI provider.")}
    elif session.ai is None:
        yield {"type": "message", "text": (f"No AI provider is set up yet ({session.mode} mode). Add a key with the "
                                            "\"AI providers\" button in the web page, or run `stpablo key add` in a terminal. "
                                            "Free keys: Google Gemini (aistudio.google.com) or Groq (console.groq.com).")}
    else:
        session.history.append({"role": "user", "content": text})
        try:
            yield from _ask_ai(session)
        except AIError as e:
            session.history.pop()   # the question goes unanswered: don't keep it half in the conversation
            if e.kind != "offline":
                yield {"type": "status", "state": "error", "text": f"{session.name} hit a problem: {e.message}"}
                return
            # No connection (spec 5.3). Auto mode would use the local model; online mode asks before switching.
            if session.mode == "auto":
                yield {"type": "message", "text": f"{session.name} is not connected, so auto mode would use the local model, which arrives in week 9."}
            else:
                session.pending = "offline?"
                yield {"type": "status", "state": "asking", "text": f"{session.name} has a question:"}
                yield {"type": "questions", "items": [{"text": "There is no internet connection. Switch to offline mode?",
                                                       "options": ["Switch to offline", "Stay online"]}]}
                return
    yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}

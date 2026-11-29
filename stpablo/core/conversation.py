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
import copy
import re
from dataclasses import dataclass, field
from typing import Iterator

from stpablo.core import projects
from stpablo.core.ai import AIError, AIProvider, Router

MODES = ("online", "offline", "auto")
# Plain-sentence mode switching (spec 5.3): "go offline", "switch to online", "use auto mode".
MODE_RE = re.compile(r"^\s*(?:(?:go|switch|change|move|set(?: mode)?)(?: to| into)?|use|turn on)\s+(online|offline|auto)(?:\s+mode)?[.!]?\s*$", re.I)
# The hidden end of an answer: REMEMBER: lines (saved to the project's memory) and the QUESTIONS: block (buttons).
TAIL_RE = re.compile(r"^[ \t]*\**(?:(?i:QUESTIONS):?\**[ \t]*$|REMEMBER:)", re.M)   # REMEMBER only in capitals
QUESTIONS_RE = re.compile(r"^[ \t]*\**QUESTIONS:?\**[ \t]*$", re.M | re.I)
REMEMBER_LINE = re.compile(r"^[ \t]*\**REMEMBER:\**[ \t]*(.+)$", re.M)
NEW_RE = re.compile(r"^\s*(?:new|create|start)(?: a)?(?: new)? project(?: called| named)?\s+(.+?)\s*$", re.I)
OPEN_RE = re.compile(r"^\s*(?:open|switch to|go to)(?: the| my)? project\s+(.+?)\s*$", re.I)
CLOSE_RE = re.compile(r"^\s*(?:close|exit|leave)(?: the| this| my)?(?: current)? project[.!]?\s*$", re.I)
# 2. greetings and thanks are answered at once, without the AI
GREET_RE = re.compile(r"^\s*(?:(hi|hello|hey|good (?:morning|afternoon|evening))|(bonjour|salut|bonsoir)|(thanks|thank you|thx)|(merci))"
                      r"[\s,!.]*(?:st\.?\s*pablo|saint pablo)?[\s!.]*$", re.I)
REMEMBER_RE = re.compile(r"^\s*remember(?: that)?[:,]?\s+(.+?)\s*$", re.I)
QUESTION_RE = re.compile(r"^\s*\d+[.)]\s*(.+?)\s*$")
CHOICES_RE = re.compile(r"\s*\[([^\]]*)\]")
# "scan ~/Downloads/repo", "safety scan ./x", "is ~/Downloads/repo safe?"
SCAN_RE = re.compile(r"^\s*(?:please\s+)?(?:safety\s+)?scan\s+(?:the\s+)?(?:folder\s+|repo\s+)?(.+?)\s*$|"
                     r"^\s*is\s+(?:the\s+)?(?:folder\s+|repo\s+)?(.+?)\s+safe\s*\??\s*$", re.I)
QUEUE_SHOW_RE = re.compile(r"^\s*(?:show|list|what is in)(?: the)? (?:queue|queued tasks?)\??\s*$", re.I)
QUEUE_RUN_RE = re.compile(r"^\s*run(?: the)?(?: next)? (?:queue|queued tasks?)[.!]?\s*$", re.I)
QUEUE_CLEAR_RE = re.compile(r"^\s*(?:clear|empty)(?: the)? (?:queue|queued tasks)[.!]?\s*$", re.I)
HARD_CHOICES = ["Queue it for later", "Go online for this task", "Try it locally anyway"]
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
Queue      show queue               run queued task         clear queue
           (tasks the local model found too hard, kept for when you are online)

In a terminal also: stpablo undo, stpablo undo --list, stpablo undo --setup <name>,
stpablo scan <folder>, stpablo key, stpablo models, stpablo model (the local model). Anything else is a question for the AI."""
HISTORY = 20   # recent messages sent to the AI; older decisions reach it through the project memory
# The project tools cost the local model about 740 more words to read per question (measured: 886 prompt tokens with
# them, 144 without, about 4 minutes on a laptop CPU): offered only when the question is about the project's code.
CODE_QUESTION_RE = re.compile(r"\b(?:code|file|files|folder|function|method|class|variable|bug|error|line|handler|readme|"
                              r"database|table|tables|query|commit|commits|git|diff|changed|this project|the project|my project|"
                              r"where is|which file|look at)\b|`[^`]+`|\b[\w-]+\.(?:py|js|html|css|json|java|cpp|h|md|db|sql|ts)\b", re.I)
HISTORY_LOCAL = 6   # the local model reads slowly (about 3 words a second on a laptop CPU): a short conversation
# A small model follows few rules well, and reads every word of them before answering: so few words, never changing,
# first in the prompt (Ollama then reuses its reading of them). The question buttons and REMEMBER: lines are online only.
LOCAL_SYSTEM = (
    "You are St.Pablo, a developer assistant running offline on the user's computer. Answer in the user's language, "
    "briefly: about 120 words at most unless they ask for more. Help plan software and give short code examples. "
    "You cannot run commands, open or close projects, or change files yourself: to build something the user types "
    "\"build a ...\", and \"help\" lists the other commands. If the request is too big for you (a large program, a "
    "complex algorithm, security-critical code), reply with only: TOO_HARD: <the reason in a few words>."
)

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
    retry: dict | None = None    # the task the local model found too hard, while St.Pablo asks what to do with it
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


def _local(session: Session) -> bool:
    return isinstance(session.ai, Router) and session.ai.uses_local()


def _system(session: Session) -> str:
    """The instructions: the short ones for the local model, the full ones online; then the project's memory."""
    text = LOCAL_SYSTEM if _local(session) else SYSTEM
    if session.project:
        text += (f"\n\nThe open project is \"{session.project['name']}\". "
                 f"What you remember about it (decisions to respect):\n{projects.memory(session.project['slug'])}")
    return text


def _prompt(session: Session) -> list[dict]:
    """The messages for the AI. Notes from the knowledge base change with every question: online they join the
    instructions; for the local model they go with the newest message, so everything before it stays the same and
    Ollama does not read it again."""
    local = _local(session)
    system, history = _system(session), [dict(m) for m in session.history[-(HISTORY_LOCAL if local else HISTORY):]]
    if session.project and history:
        from stpablo.core import knowledge
        if notes := knowledge.search(session.project["slug"], history[-1]["content"]):
            block = "Earlier notes that may help (older than this conversation):\n" + "\n".join(f"- {n}" for n in notes)
            if local:
                history[-1]["content"] += f"\n\n({block})"
            else:
                system += f"\n\n{block}"
    return [{"role": "system", "content": system}, *history]


def warm(session: Session) -> None:
    """Load the local model and let it read the instructions now, so the first answer starts sooner (background)."""
    if isinstance(session.ai, Router):
        session.ai.mode = session.mode   # the mode may have just changed ("go offline")
    if _local(session):
        from stpablo.core import local, settings
        local.warm(settings.load(), _system(session))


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
    messages = _prompt(session)
    question = session.history[-1]["content"] if session.history else ""
    if isinstance(session.ai, Router) and session.project and CODE_QUESTION_RE.search(question):   # MCP tools
        from pathlib import Path
        from stpablo.core import build
        b = build.load(session.project["slug"])
        session.ai.workspace = Path(b["folder"]) if b and Path(b["folder"]).is_dir() else None
    for piece in session.ai.stream(messages):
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


def _ready(session: Session) -> bool:
    return session.ai is not None and (not isinstance(session.ai, Router) or session.ai.ready())


def _mode_hints(session: Session) -> Iterator[dict]:
    """After a mode switch: say if the local model is missing, or if tasks wait in the queue."""
    router = session.ai if isinstance(session.ai, Router) else None
    if session.mode == "offline" and router:
        from stpablo.core import local, settings
        if not local.running(settings.load()):   # Ollama's address is on this computer: no internet request
            yield {"type": "status", "state": "error", "text": f"{session.name} cannot reach the local model. {local.INSTALL}"}
        else:
            warm(session)
    elif session.mode != "offline" and (n := len(projects.queued())):
        yield {"type": "status", "state": "done", "text": f"{n} task{'s are' if n > 1 else ' is'} queued for online. Say \"run queued task\"."}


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
    router = session.ai if isinstance(session.ai, Router) else None
    before = (session.pending, copy.deepcopy(session.draft), session.history[:])   # to retry a too-hard task as it was
    try:
        for event in _handle(text, session):
            if note := getattr(session.ai, "note", None):
                session.ai.note = None
                yield {"type": "status", "state": "done", "text": note}
            yield event
        if router and router.hard:
            yield from _too_hard(text, session, router, before)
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
    finally:
        if router:
            router.once, router.hard, router.workspace = None, None, None


def _too_hard(text: str, session: Session, router: Router, before: tuple) -> Iterator[dict]:
    """Spec 5.3: the local model found the task too hard. Three choices: queue it, go online for it, try anyway."""
    from stpablo.core import build
    slug = session.project["slug"] if session.project else None
    stopped = slug and (b := build.load(slug)) and b["status"] == "stopped"
    # a build stopped half-way resumes with "continue building"; anything else is asked again exactly as it was
    session.retry = ({"text": "continue building", "pending": None, "draft": None, "history": None, "reason": router.hard}
                     if stopped else {"text": text, "pending": before[0], "draft": before[1], "history": before[2], "reason": router.hard})
    session.pending = "hard?"
    options = HARD_CHOICES if router.online is not None else [HARD_CHOICES[0], HARD_CHOICES[2]]
    yield {"type": "status", "state": "asking", "text": f"{session.name} has a question:"}
    yield {"type": "questions", "items": [{"text": f"The local model says this is too big for it ({router.hard}). What should St.Pablo do?",
                                           "options": options}]}


def _hard_answer(text: str, session: Session) -> Iterator[dict]:
    r, session.retry, session.pending = session.retry, None, None
    word = text.lower().strip().rstrip(".!")
    router = session.ai if isinstance(session.ai, Router) else None
    if word.startswith("queue") or router is None:
        projects.queue_add(session.project["slug"] if session.project else None, r["text"], r["reason"])
        yield {"type": "status", "state": "done", "text": (f"{session.name} queued it. When you are online, say \"run queued task\" "
                                                            f"({len(projects.queued())} waiting).")}
        return
    if word.startswith("go online") or word == "online":
        if router.online is None:
            yield {"type": "status", "state": "error", "text": f"{session.name} has no online provider. Add one with `stpablo key add`."}
            return
        router.once = "online"
    elif word.startswith("try"):
        router.once = "anyway"
    else:
        yield {"type": "status", "state": "done", "text": f"{session.name} left it. Ask again any time."}
        return
    if r["history"] is not None:
        session.pending, session.draft, session.history = r["pending"], r["draft"], r["history"]
    yield from _handle(r["text"], session)


def _queue(text: str, session: Session) -> Iterator[dict] | None:
    """"show queue", "run queued task", "clear queue"."""
    tasks = projects.queued()
    if QUEUE_SHOW_RE.match(text):
        lines = [f"{i}. {t['text'][:120]}" + (f"  [{t['project']}]" if t["project"] else "") + f"  ({t['reason']})"
                 for i, t in enumerate(tasks, 1)]
        return iter([{"type": "message", "text": "\n".join(lines) if lines else "Nothing is queued."}])
    if QUEUE_CLEAR_RE.match(text):
        projects.queue_done()
        return iter([{"type": "status", "state": "done", "text": f"{session.name} cleared the queue ({len(tasks)} tasks)."}])
    if QUEUE_RUN_RE.match(text):
        return _run_queued(tasks, session)
    return None


def _run_queued(tasks: list[dict], session: Session) -> Iterator[dict]:
    router = session.ai if isinstance(session.ai, Router) else None
    if not tasks:
        yield {"type": "message", "text": "Nothing is queued."}
        return
    if router is None or router.online is None or session.mode == "offline":
        yield {"type": "status", "state": "error", "text": (f"{session.name} runs queued tasks with your online provider. "
                                                             "Say \"go online\" (and add a key with `stpablo key add` if you have none).")}
        return
    task = tasks[0]
    if task["project"] and (not session.project or session.project["slug"] != task["project"]) and (p := projects.find(task["project"])):
        yield from open_project(session, p)
    projects.queue_done(task["id"])
    router.once = "online"
    yield {"type": "status", "state": "thinking", "text": f"{session.name} is running a queued task: {task['text'][:80]}"}
    yield from _handle(task["text"], session)
    if left := len(tasks) - 1:
        yield {"type": "status", "state": "done", "text": f"{left} more queued. Say \"run queued task\" for the next."}


def _handle(text: str, session: Session) -> Iterator[dict]:
    text = text.strip()
    if not text:
        return
    if isinstance(session.ai, Router):
        session.ai.mode = session.mode
    from stpablo.core import build, check   # both use this module's helpers
    if session.pending == "hard?":
        yield from _hard_answer(text, session)
        return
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
    if (events := _queue(text, session)) is not None:
        yield from events
        return
    if HELP_RE.match(text):
        yield {"type": "message", "text": HELP.format(name=session.name), "mono": True}
        return
    from stpablo.core import setup   # needs no AI: it reads the files with rules
    if setting_up := setup.sentence(text, session):
        yield from setting_up(session)
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    if m := GREET_RE.match(text):
        reply = (f"Hello! What would you like to build? Type \"help\" to see what {session.name} can do." if m.group(1) else
                 f"Bonjour ! Que voulez-vous créer ? Tapez \"help\" pour voir ce que {session.name} sait faire." if m.group(2) else
                 "You're welcome." if m.group(3) else "Avec plaisir.")
        yield {"type": "message", "text": reply}
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    if (events := _project_sentence(text, session)) is not None:
        yield from events
        if session.project is not None or CLOSE_RE.match(text):
            warm(session)   # the project's memory is part of the instructions: let the local model read them now
        return
    if m := MODE_RE.match(text):
        session.mode = m.group(1).lower()
        note = (f"{session.name} is now offline. Switching to local model." if session.mode == "offline"
                else f"{session.name} is now in {session.mode} mode.")
        yield {"type": "mode", "mode": session.mode}
        yield {"type": "status", "state": "done", "text": note}
        yield from _mode_hints(session)
        return
    building = _build_sentence(text, build, session)
    if building and _ready(session):
        yield from building(session)
        yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}
        return
    yield {"type": "status", "state": "thinking", "text": f"{session.name} is thinking..."}
    if not _ready(session):
        yield {"type": "message", "text": (f"No AI provider is set up yet ({session.mode} mode). Add a key with the "
                                            "\"AI providers\" button in the web page, or run `stpablo key add` in a terminal. "
                                            "Free keys: Google Gemini (aistudio.google.com) or Groq (console.groq.com).")}
    else:
        session.history.append({"role": "user", "content": text})
        try:
            yield from _ask_ai(session)
        except AIError as e:
            session.history.pop()   # the question goes unanswered: don't keep it half in the conversation
            if e.kind != "offline" or session.mode != "online":   # auto mode already moved to the local model
                yield {"type": "status", "state": "error", "text": f"{session.name} hit a problem: {e.message}"}
            else:   # no connection in online mode (spec 5.3): ask, never switch on its own
                session.pending = "offline?"
                yield {"type": "status", "state": "asking", "text": f"{session.name} has a question:"}
                yield {"type": "questions", "items": [{"text": "There is no internet connection. Switch to offline mode?",
                                                       "options": ["Switch to offline", "Stay online"]}]}
                return
    yield {"type": "status", "state": "idle", "text": f"{session.name} is ready."}

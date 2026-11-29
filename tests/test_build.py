from pathlib import Path

from fastapi.testclient import TestClient

from stpablo.core import build, conversation, projects
from stpablo.core.ai import AIError, Router
from stpablo.core.conversation import Session
from stpablo.web import app as web



def ai_router(provider):
    """A session's AI with only an online provider (no local model)."""
    return Router(provider, None)

SPEC = """# Todo App
Language: JavaScript
## What it does
A todo list in the browser.
## Features
- add and tick todos
## Files
- `index.html` - the page
- `js/app.js` - the logic
- README.md - how to open it
"""


class ScriptedAI:
    """Answers the spec stage with `specs` (in order) and each file request with that file's content."""
    def __init__(self, *specs, fail_on=None):
        self.specs, self.fail_on, self.calls, self.busy = list(specs), fail_on, [], 0

    def stream(self, messages):
        self.calls.append(messages)
        user = messages[-1]["content"]
        if "Write the file" not in user:
            yield self.specs.pop(0)
            return
        path = user.rsplit("Write the file ", 1)[1].split(" (")[0]
        if path == self.fail_on:
            raise AIError("quota", "the free quota is used up for now.")
        if self.busy:
            self.busy -= 1
            raise AIError("provider", "the AI provider answered with an error (503).")
        yield f"```\n// {path}\n```"


def run(text, s):
    return list(conversation.handle(text, s))


def texts(events):
    return " ".join(e.get("text", "") for e in events)


def test_spec_then_build_writes_every_file_into_its_project_folder():
    s = Session(mode="online", ai=ScriptedAI(SPEC))
    events = run("build a todo app in the browser", s)
    assert any(e["type"] == "message" and e["text"].startswith("# Todo App") for e in events)
    assert events[-2]["items"][0]["options"] == ["Build it", "Change something"] and s.pending == "spec?"
    assert not (build.projects_dir() / "todo-app").exists()   # nothing written before the user says yes

    events = run("Build it", s)
    folder = build.projects_dir() / "todo-app"
    assert s.project["slug"] == "todo-app"
    restored = next(e for e in events if e["type"] == "history")["messages"]
    assert [m["role"] for m in restored] == ["user", "assistant"]   # the web page redraws these: nothing lost
    assert [e["file"] for e in events if e["type"] == "progress"] == ["index.html", "js/app.js", "README.md"]
    assert (folder / "js/app.js").read_text() == "// js/app.js\n"   # fences removed
    assert (folder / "SPEC.md").read_text() == SPEC
    assert "has finished" in texts(events) and "Files: 3" in texts(events)
    assert build.load("todo-app")["status"] == "done"
    assert projects.history("todo-app")[-1]["content"] == SPEC.strip()   # the spec is in the project's conversation


def test_questions_first_then_changes_then_cancel():
    asked = "A few things:\nQUESTIONS:\n1. Where do todos live? [this browser | a server]"
    s = Session(mode="online", ai=ScriptedAI(asked, SPEC, SPEC.replace("Todo App", "Todo Pro")))
    events = run("make a todo app", s)
    assert events[-2]["type"] == "questions" and s.pending == "build?"
    run("this browser", s)
    assert "Answers to your questions:\nthis browser" in s.ai.calls[1][-1]["content"]
    assert "write the spec now" in s.ai.calls[1][0]["content"]   # one round of questions only
    assert "What would you like to change" in texts(run("Change something", s))
    events = run("call it Todo Pro", s)
    assert "Change it like this" in s.ai.calls[2][-1]["content"] and "Todo Pro" in texts(events)
    assert "cancelled" in texts(run("cancel", s)) and s.pending is None and s.draft is None
    assert not build.projects_dir().exists()


def test_a_stopped_build_resumes_at_the_next_file():
    ai = ScriptedAI(SPEC, fail_on="js/app.js")
    s = Session(mode="online", ai=ai)
    run("build a todo app", s)
    events = run("yes", s)
    assert "continue building" in events[-2]["text"] and build.load("todo-app")["done"] == ["index.html"]
    ai.fail_on = None
    events = run("continue building", s)
    assert [e["file"] for e in events if e["type"] == "progress"] == ["js/app.js", "README.md"]
    assert build.load("todo-app")["status"] == "done"
    assert "no stopped build" in texts(run("continue building", s))


def test_never_overwrites_and_refuses_unsafe_paths_and_other_languages():
    projects.create("Todo App")
    folder = build.projects_dir() / "todo-app"
    folder.mkdir(parents=True)
    (folder / "mine.txt").write_text("keep me")
    s = Session(mode="online", ai=ScriptedAI(SPEC))
    run("open project todo app", s)
    run("build a todo app", s)
    events = run("build it", s)
    assert "never overwrites" in events[-2]["text"] and sorted(p.name for p in folder.iterdir()) == ["mine.txt"]

    for bad in ["../evil.py", "/etc/passwd", ".git/hooks/pre-commit", ".vscode/tasks.json", "a\\b.py", "~/x", "a//b"]:
        assert build.safe_path(bad) is None, bad
    assert build.safe_path("src/app.py") == "src/app.py" and build.safe_path(".gitignore") == ".gitignore"
    events = run("build a game", Session(mode="online", ai=ScriptedAI(SPEC.replace("`index.html`", "`../index.html`"))))
    assert "will not write" in events[-2]["text"]

    events = run("build an ios app", Session(mode="online", ai=ScriptedAI("UNSUPPORTED: Swift")))
    assert "Swift needs a language pack" in texts(events)


def test_offline_builds_with_the_local_model_and_no_key_says_how_to_add_one():
    online, local_ai = ScriptedAI(), ScriptedAI(SPEC)
    events = run("build a todo app", Session(mode="offline", ai=Router(online, local_ai)))
    assert online.calls == [] and any(e.get("text", "").startswith("# Todo App") for e in events)
    assert "stpablo key add" in texts(run("build a todo app", Session(mode="auto", ai=None)))


def test_build_it_uses_the_conversation_so_far():
    s = Session(mode="online", ai=ScriptedAI(SPEC))
    s.history = [{"role": "user", "content": "a todo list for my phone browser"}]
    run("build it", s)
    assert "user: a todo list for my phone browser" in s.ai.calls[0][-1]["content"]


def test_web_shows_progress(monkeypatch):
    monkeypatch.setattr(web.local, "router", lambda s: ai_router(ScriptedAI(SPEC)))
    client = TestClient(web.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 5000))
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"text": "build a todo app", "mode": "online"})
        while (e := ws.receive_json()).get("state") != "idle":
            pass
        monkeypatch.setattr(web.local, "router", lambda s: ai_router(ScriptedAI()))   # new provider object per message, as in real use
        ws.send_json({"text": "Build it", "mode": "online"})
        seen = []
        while not ((e := ws.receive_json())["type"] == "status" and e["state"] == "idle"):
            seen.append(e)
    assert [e["n"] for e in seen if e["type"] == "progress"] == [1, 2, 3]
    assert Path(build.projects_dir() / "todo-app" / "index.html").exists()


def test_a_busy_provider_is_retried(monkeypatch):
    monkeypatch.setattr(build, "RETRY_WAIT", 0)
    ai = ScriptedAI(SPEC)
    s = Session(mode="online", ai=ai)
    run("build a todo app", s)
    ai.busy = 2   # two 503s, then it answers
    assert "has finished" in texts(run("build it", s))
    ai2 = ScriptedAI(SPEC)
    s2 = Session(mode="online", ai=ai2)
    run("build a todo app", s2)
    ai2.busy = 3   # still busy after three tries: stops, resumable
    assert "continue building" in texts(run("build it", s2))

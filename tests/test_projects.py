from stpablo.core.ai import Router
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from stpablo import cli
from stpablo.core import conversation, projects, settings
from stpablo.core.conversation import Session
from stpablo.web import app as web


class FakeAI:
    def __init__(self, answer="Sure."):
        self.answer, self.calls = answer, []

    def stream(self, messages):
        self.calls.append(messages)
        yield from self.answer


def run(text, s):
    return list(conversation.handle(text, s))


def test_create_rename_delete_and_index():
    p = projects.create("  Wallpaper   App! ")
    assert p["slug"] == "wallpaper-app" and p["name"] == "Wallpaper App!"
    assert projects.memory_path("wallpaper-app").exists()
    for bad in ["", "!!!", "wallpaper app"]:   # empty, no letters, already exists
        try:
            projects.create(bad)
            assert False, bad
        except projects.ProjectError:
            pass
    projects.add_message("wallpaper-app", "user", "hello")
    p = projects.rename("wallpaper-app", "Daily Wallpaper")
    assert p["slug"] == "daily-wallpaper" and projects.history("daily-wallpaper") == [{"role": "user", "content": "hello"}]
    assert projects.memory_path("daily-wallpaper").exists() and not projects.memory_path("wallpaper-app").parent.exists()
    index = (settings.path().parent / "index.md").read_text()
    assert "Daily Wallpaper" in index and "Wallpaper App!" not in index
    projects.delete("daily-wallpaper")
    assert projects.all_projects() == [] and not projects.memory_path("daily-wallpaper").parent.exists()


def test_conversation_is_kept_and_restored_after_a_restart():
    ai = FakeAI("Python it is.\nREMEMBER: written in Python\nQUESTIONS:\n1. Which OS? [Android | iOS]")
    s = Session(mode="online", ai=ai)
    events = run("new project wallpaper app", s)
    assert s.project == {"slug": "wallpaper-app", "name": "wallpaper app"} and any(e["type"] == "project" for e in events)
    events = run("build it in python", s)
    shown = "".join(e["text"] for e in events if e["type"] == "delta")
    assert shown == "Python it is.\n" and "REMEMBER" not in shown
    assert any("will remember: written in Python" in e.get("text", "") for e in events)
    assert any(e["type"] == "questions" for e in events)
    assert "- written in Python" in projects.memory("wallpaper-app")

    fresh = Session(mode="online", ai=FakeAI())   # St.Pablo restarted
    events = run("open project Wallpaper App", fresh)
    restored = next(e for e in events if e["type"] == "history")["messages"]
    assert restored == [{"role": "user", "text": "build it in python"}, {"role": "assistant", "text": "Python it is."}]
    run("and add a settings screen", fresh)
    sent = fresh.ai.calls[0]
    assert "written in Python" in sent[0]["content"]            # memory reaches the AI
    assert sent[-2]["content"].startswith("Python it is.")      # and so does the earlier conversation


def test_remember_that_and_errors():
    s = Session(mode="online", ai=FakeAI())
    assert "open or create a project first" in run("remember that it must work offline", s)[-1]["text"]
    run("new project notes", s)
    assert "will remember" in run("Remember that it must work offline", s)[-1]["text"]
    run("remember that it must work offline", s)   # not added twice
    assert projects.memory("notes").count("must work offline") == 1
    assert "no project called" in run("open project nothing", s)[-1]["text"]
    run("close project", s)
    assert s.project is None and s.history == []
    run("plan an app", s)   # without a project nothing is saved
    assert projects.history("notes") == []


def test_lowercase_remember_in_an_answer_stays_visible():
    s = Session(mode="online", ai=FakeAI("Tips:\nRemember: back up first."))
    run("new project tips", s)
    shown = "".join(e["text"] for e in run("any tips?", s) if e["type"] == "delta")
    assert "Remember: back up first." in shown and projects.memory("tips").count("- ") == 0


def test_terminal_reopens_the_last_project_and_shows_it_in_the_prompt(monkeypatch):
    monkeypatch.setattr(cli.env_scan, "scan", lambda: {"tools": []})
    monkeypatch.setattr(cli.local, "router", lambda s: Router(FakeAI("Noted."), None))
    settings.save(settings.Settings(mode="online"))
    out = CliRunner().invoke(cli.app, [], input="new project shop\nremember that [/bold] tags stay text\nplan the checkout\nexit\n").output
    assert "will remember: [/bold] tags stay text" in out
    assert "st.pablo [shop] (online) >" in out
    out = CliRunner().invoke(cli.app, [], input="exit\n").output
    assert "Project: shop" in out and "Continuing shop" in out and "Noted." in out


def test_project_commands():
    r = CliRunner()
    assert r.invoke(cli.app, ["project", "new", "my", "shop"]).exit_code == 0 and settings.load().project == "my-shop"
    assert "my shop" in r.invoke(cli.app, ["project"]).output
    assert r.invoke(cli.app, ["project", "rename", "my shop", "big shop"]).exit_code == 0 and settings.load().project == "big-shop"
    assert r.invoke(cli.app, ["project", "delete", "big", "shop"], input="n\n").exit_code == 0 and projects.find("big-shop")
    assert r.invoke(cli.app, ["project", "delete", "big", "shop"], input="y\n").exit_code == 0 and not projects.find("big-shop")
    assert settings.load().project is None


def test_web_projects():
    c = TestClient(web.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 5000))
    web_ai = FakeAI("Hi.")
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(web.local, "router", lambda s: Router(web_ai, None))
    try:
        with c.websocket_connect("/ws") as ws:
            ws.send_json({"new": "Web App", "mode": "online"})
            got = []
            while not got or got[-1].get("state") not in ("done", "error"):
                got.append(ws.receive_json())
            assert got[0] == {"type": "project", "project": {"slug": "web-app", "name": "Web App"}}
            ws.send_json({"text": "plan an app", "mode": "online"})
            while ws.receive_json().get("state") != "idle":
                pass
        assert [p["slug"] for p in c.get("/api/projects").json()] == ["web-app"]
        assert c.patch("/api/projects/web-app", json={"name": "Site"}).json()["slug"] == "site"
        assert projects.history("site")[0]["content"] == "plan an app"
        lan = TestClient(web.app, base_url="http://192.168.1.10:8080", client=("192.168.1.50", 5000))
        assert lan.delete("/api/projects/site").status_code == 403 and projects.find("site")
        assert c.delete("/api/projects/site").status_code == 200 and not projects.find("site")
    finally:
        mp.undo()

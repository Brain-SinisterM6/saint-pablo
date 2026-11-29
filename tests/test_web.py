from fastapi.testclient import TestClient

from stpablo.core import env_scan
from stpablo.web.app import app, reply

client = TestClient(app)


def test_page_and_assets_load():
    assert "Saint Pablo" in client.get("/").text
    for path in ("/static/app.css", "/static/app.js", "/static/img/logo-96.webp"):
        assert client.get(path).status_code == 200


def test_env_scan_shape():
    env = client.get("/api/env").json()
    assert env["os"] and env["summary"].startswith("Found:")
    assert all({"name", "category", "version"} <= t.keys() for t in env["tools"])


def test_summary_format():
    fake = {"tools": [{"name": "Java", "version": "17"}, {"name": "VS Code", "version": None}]}
    assert env_scan.summary(fake) == "Found: Java 17, VS Code"
    assert env_scan.summary({"tools": []}) == "Found: no known development tools"


def test_mysql_version_uses_server_number(monkeypatch):
    class Out:
        stdout, stderr = "mysql  Ver 15.1 Distrib 10.11.6-MariaDB, for debian-linux-gnu", ""
    monkeypatch.setattr(env_scan.subprocess, "run", lambda *a, **k: Out)
    assert env_scan._version("mysql", ["--version"]) == "10.11.6"


def test_plain_sentence_mode_switch():
    for text, mode in [("go offline", "offline"), ("Switch to online", "online"), ("use auto mode", "auto")]:
        assert reply(text, "auto")[0] == {"type": "mode", "mode": mode}
    # a request that merely mentions a mode is not a switch
    assert reply("plan an app that works offline", "auto")[0]["type"] == "status"
    assert reply("   ", "auto") == []


def test_websocket_round_trip_and_bad_mode():
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"text": "plan a todo app", "mode": "nonsense"})
        events = [ws.receive_json() for _ in range(3)]
    assert events[0]["state"] == "thinking"
    assert "stpablo key add" in events[1]["text"] and events[2]["state"] == "idle"   # auto: no key, no local model

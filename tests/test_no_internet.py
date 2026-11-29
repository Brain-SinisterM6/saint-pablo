"""Spec 5.3: in manual offline mode St.Pablo makes no internet request at all. Every connection and name lookup to
anything but this computer is blocked and recorded while a whole session runs offline; none may be attempted."""
import socket

import pytest
from typer.testing import CliRunner

from stpablo import cli
from stpablo.core import ai, build, conversation, scan, settings
from stpablo.core.conversation import Session

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", None}
SPEC = """# Todo App
Language: JavaScript
## What it does
Todos in the browser.
## Files
- `index.html` - the page
- `app.js` - the logic
- `package.json` - packages
"""


class LocalModel:
    """Stands in for Ollama's model."""
    def __init__(self):
        self.calls = 0

    def stream(self, messages):
        self.calls += 1
        user = messages[-1]["content"]
        if "Write the file " in user:
            path = user.rsplit("Write the file ", 1)[1].split(" (")[0]
            yield '{"name": "todo", "dependencies": {"express": "4"}}' if path == "package.json" else f"// {path}\n"
        elif user.endswith("Write README.md."):
            yield "# Todo App\n"
        elif messages[0]["content"].startswith("You are St.Pablo's planner"):
            yield SPEC
        else:
            yield "A local answer."


@pytest.fixture
def no_internet(monkeypatch):
    tried = []
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(sock, address):
        if isinstance(address, tuple) and address[0] not in LOCAL_HOSTS:
            tried.append(address[0])
            raise OSError("blocked: no internet in offline mode")
        return real_connect(sock, address)

    def lookup(host, *args, **kwargs):
        if host not in LOCAL_HOSTS:
            tried.append(host)
            raise socket.gaierror("blocked: no internet in offline mode")
        return real_lookup(host, *args, **kwargs)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    tools = []
    monkeypatch.setattr(scan, "_tool", lambda argv, cwd: tools.append(argv))   # npm audit, osv-scanner... would ask the internet
    return tried, tools


def test_a_whole_offline_session_makes_no_internet_request(no_internet, tmp_path):
    tried, tools = no_internet
    online = ai.OpenAICompatible("https://api.groq.com/openai/v1", "m", "secret")   # a real provider: it must never be called
    model = LocalModel()
    s = Session(mode="offline", ai=ai.Router(online, model))
    say = lambda text: list(conversation.handle(text, s))  # noqa: E731

    say("go offline")
    say("new project todo")
    say("hello, what can we build?")
    say("build a todo app")
    events = say("Build it")
    assert "has finished" in " ".join(e.get("text", "") for e in events)
    say("check it")
    say("write the readme")
    say("explain total")
    received = tmp_path / "received"
    (received / "src").mkdir(parents=True)
    (received / "requirements.txt").write_text("flask==3.0.0\n")
    (received / "package.json").write_text('{"dependencies": {"express": "4"}}')
    (received / "package-lock.json").write_text("{}")
    say(f"scan {received}")
    events = say(f"set up {received}")
    assert "offline mode" in " ".join(e.get("text", "") for e in events)   # the plan is shown, nothing downloads
    settings.save(settings.Settings(mode="offline"))
    assert CliRunner().invoke(cli.app, ["model", "pull"]).exit_code == 1

    assert model.calls >= 4 and (build.projects_dir() / "todo" / "app.js").exists()
    assert tried == [], f"offline mode tried to reach: {tried}"
    assert tools == [], f"offline mode ran tools that use the internet: {tools}"


def test_the_guard_itself_catches_a_request(no_internet):
    tried, _ = no_internet
    with pytest.raises(ai.AIError):
        list(ai.OpenAICompatible("https://api.groq.com/openai/v1", "m", "k").stream([]))
    assert tried == ["api.groq.com"]

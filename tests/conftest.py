import pytest

from stpablo.core import build, keys, local


# Every test runs on a temporary settings folder and an in-memory key store: tests never see or use real keys.
@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STPABLO_HOME", str(tmp_path))
    monkeypatch.setenv("STPABLO_PROJECTS", str(tmp_path / "code"))   # builds never write to the real ~/projects
    monkeypatch.setattr(build, "open_in_editor", lambda folder: False)   # nor open VS Code
    monkeypatch.setattr(build, "_environment", lambda: "Found: Python 3.12")
    monkeypatch.setattr(local, "DEFAULT_URL", "http://127.0.0.1:9")   # never a real Ollama: port 9 refuses at once
    store = {}
    monkeypatch.setattr(keys, "_set", lambda p, k: store.__setitem__(p, k))
    monkeypatch.setattr(keys, "_get", lambda p: store.get(p))
    monkeypatch.setattr(keys, "_delete", lambda p: store.pop(p, None))
    return store



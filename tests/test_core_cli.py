from typer.testing import CliRunner

from stpablo import cli
from stpablo.core import conversation, settings
from stpablo.core.conversation import Session

runner = CliRunner()


def test_settings_default_save_and_bad_file(tmp_path, monkeypatch):
    monkeypatch.setenv("STPABLO_HOME", str(tmp_path))
    assert settings.load().mode == "auto"
    settings.save(settings.Settings(mode="offline"))
    assert settings.load().mode == "offline"
    (tmp_path / "settings.json").write_text("{not json")
    assert settings.load().mode == "auto"  # a damaged file never stops St.Pablo


def test_one_engine_for_both_interfaces():
    s = Session(mode="auto")
    assert list(conversation.handle("go offline", s))[0] == {"type": "mode", "mode": "offline"}
    assert s.mode == "offline"
    events = list(conversation.handle("plan a todo app", s))
    assert events[0]["state"] == "thinking" and "offline mode" in events[1]["text"]
    assert list(conversation.handle("   ", s)) == []


def test_progress_line():
    assert cli.progress_line(60) == "[######----]  60%"
    assert cli.progress_line(100) == "[##########] 100%"


def test_mode_command_saves_and_shows(tmp_path, monkeypatch):
    monkeypatch.setenv("STPABLO_HOME", str(tmp_path))
    assert "auto" in runner.invoke(cli.app, ["mode"]).output
    assert runner.invoke(cli.app, ["mode", "offline"]).exit_code == 0
    assert "offline" in runner.invoke(cli.app, ["mode"]).output
    assert runner.invoke(cli.app, ["mode", "sideways"]).exit_code != 0


def test_launch_screen_and_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("STPABLO_HOME", str(tmp_path))
    monkeypatch.setattr(cli.env_scan, "scan", lambda: {"tools": [{"name": "Python", "version": "3.12"}]})
    out = runner.invoke(cli.app, [], input="plan a todo app\ngo offline\nexit\n").output
    assert "██" in out and "Mode: Auto" in out and "Found: Python 3.12" in out
    assert "St.Pablo is ready. What would you like to build?" in out
    assert "St.Pablo is thinking..." in out and "St.Pablo is now offline" in out
    assert settings.load().mode == "offline"  # a sentence switch is remembered


def test_an_unexpected_error_is_logged_and_the_session_carries_on(monkeypatch):
    from stpablo.core import projects
    s = conversation.Session(pending="setup?", draft={"x": 1})
    monkeypatch.setattr(conversation, "_handle", lambda t, s: (_ for _ in ()).throw(OSError("disk full")))
    events = list(conversation.handle("anything", s))
    assert events[-1]["state"] == "error" and "unexpected problem" in events[-1]["text"]
    assert s.pending is None and s.draft is None
    assert "OSError: disk full" in (projects._home() / "errors.log").read_text()


def test_help_lists_the_sentences_and_the_ai_knows_them():
    text = list(conversation.handle("help", conversation.Session()))[0]
    assert text["mono"] and "set up <folder>" in text["text"] and "write devnotes" in text["text"]
    assert "set up <folder>" in conversation.SYSTEM and "scan <folder>" in conversation.SYSTEM

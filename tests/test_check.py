import shutil
from pathlib import Path

import pytest

from stpablo.core import build, check, conversation, projects
from stpablo.core.conversation import Session

SPEC = """# Calc Tool
Language: Python
## What it does
Adds numbers.
## Features
- add
## Files
- `calc.py` - the adder
{extra}"""


class FakeAI:
    """Spec, then file contents from `files`; a fix request gets `fixed`; docs and explanations get fixed text."""
    def __init__(self, files, fixed="def add(a, b):\n    return a + b\n", extra=""):
        self.files, self.fixed, self.extra, self.calls = files, fixed, extra, []

    def stream(self, messages):
        user = messages[-1]["content"]
        self.calls.append(user)
        if "Write the corrected complete file" in user:
            yield self.fixed
        elif "Write the file " in user:
            yield self.files[user.rsplit("Write the file ", 1)[1].split(" (")[0]]
        elif user.endswith("Write README.md."):
            yield "# Calc Tool\nRun `python calc.py`.\n"
        elif user.endswith("Explain add."):
            yield from ("add returns", " the sum.")
        else:
            yield SPEC.format(extra=self.extra)


def run(text, s):
    return list(conversation.handle(text, s))


def texts(events):
    return " ".join(e.get("text", "") for e in events)


def built(ai):
    s = Session(mode="online", ai=ai)
    run("build a calculator", s)
    return s, run("Build it", s)


def test_an_error_is_fixed_by_the_ai_and_the_broken_file_is_backed_up():
    s, events = built(FakeAI({"calc.py": "def add(a, b:\n    return a + b\n"}))
    folder = build.projects_dir() / "calc-tool"
    assert "is fixing calc.py" in texts(events) and "found no errors after fixing them" in texts(events)
    assert (folder / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"
    assert "calc.py:1: SyntaxError" in s.ai.calls[-1] or any("SyntaxError" in c for c in s.ai.calls)
    from stpablo.core import changes
    fix = changes.last()
    assert fix["setup"] == "calc-tool" and fix["kind"] == "changed" and "fixing errors" in fix["why"]
    assert Path(fix["backup"]).read_text().startswith("def add(a, b:")
    changes.undo(fix)   # stpablo undo puts the broken version back
    assert (folder / "calc.py").read_text().startswith("def add(a, b:")
    assert "has finished" in texts(events) and not (folder / "__pycache__").exists()   # checked, never run


def test_it_stops_after_three_rounds_and_shows_what_is_left():
    s, events = built(FakeAI({"calc.py": "def add(:\n"}, fixed="still broken(\n"))
    assert "still finds errors after 3 rounds" in texts(events) and "SyntaxError" in texts(events)
    assert sum("corrected complete file" in c for c in s.ai.calls) == 3


@pytest.mark.skipif(not shutil.which("make"), reason="needs make")
def test_build_scripts_run_only_after_a_yes(tmp_path):
    makefile = "all:\n\ttouch ran.txt\n"
    ai = FakeAI({"calc.py": "x = 1\n", "Makefile": makefile}, extra="- `Makefile` - builds it\n")
    s, events = built(ai)
    folder = build.projects_dir() / "calc-tool"
    assert s.pending == "run?" and "Run `make`" in events[-2]["items"][0]["text"] and not (folder / "ran.txt").exists()
    assert "has finished" not in texts(events)   # the finished line waits for the answer
    events = run("Skip", s)
    assert not (folder / "ran.txt").exists() and "did not run it" in texts(events) and "has finished" in texts(events)
    run("check it", s)
    events = run("Run it", s)
    assert (folder / "ran.txt").exists() and "running make" in texts(events) and s.pending is None


def test_cpp_including_a_file_outside_the_project_is_not_compiled(tmp_path):
    (tmp_path / "main.cpp").write_text('#include "../../etc/passwd"\nint main() {}\n')
    errors, notes = check.read_only(tmp_path, ["main.cpp"])
    assert errors == "" and "outside the project" in notes[0]


@pytest.mark.skipif(not shutil.which("g++"), reason="needs g++")
def test_cpp_errors_name_their_file(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.cpp").write_text("int main() { return x; }\n")
    errors, _ = check.read_only(tmp_path, ["src/main.cpp"])
    assert check._files_in(errors, ["src/main.cpp", "main.cpp"], tmp_path) == ["src/main.cpp"]


def test_readme_on_request_and_explain_a_function():
    s, _ = built(FakeAI({"calc.py": "def add(a, b):\n    return a + b\n"}))
    folder = build.projects_dir() / "calc-tool"
    events = run("write the readme", s)
    assert (folder / "README.md").read_text().startswith("# Calc Tool") and "wrote" in texts(events)
    assert ["README.md", "documentation"] in build.load("calc-tool")["files"]
    events = run("explain add", s)
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "add returns the sum."
    assert "def add" in s.ai.calls[-1]   # the code went with the question
    before = len(s.ai.calls)
    run("explain recursion", s)   # not in the code: an ordinary question
    assert "def add" not in s.ai.calls[before]


def test_check_without_a_build_says_so():
    events = run("check it", Session(mode="online", ai=FakeAI({})))
    assert "no finished build" in texts(events)


def test_a_build_that_names_a_fake_package_is_flagged():
    files = {"calc.py": "x = 1\n", "requirements.txt": "reqeusts==2.0\n"}
    _, events = built(FakeAI(files, extra="- `requirements.txt` - packages\n"))
    assert "risky package in requirements.txt" in texts(events) and "reqeusts" in texts(events)

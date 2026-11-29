import json
import os
import sqlite3
import subprocess

import pytest

from stpablo.core import ai
from stpablo.core.mcp import Pool


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "shop"
    (root / "src").mkdir(parents=True)
    (root / "src" / "cart.py").write_text("def total(items):\n    return sum(i.price for i in items)\n")
    (root / "README.md").write_text("# Shop\n")
    (tmp_path / "secret.txt").write_text("outside")
    os.symlink(tmp_path / "secret.txt", root / "link.txt")
    db = sqlite3.connect(root / "shop.db")
    db.execute("CREATE TABLE items (name TEXT, price REAL)")
    db.execute("INSERT INTO items VALUES ('pen', 1.5)")
    db.commit()
    db.close()
    return root


@pytest.fixture
def pool():
    p = Pool()
    yield p
    p.stop_all()


def test_files_tools_read_only_inside_the_project(project, pool):
    names = {t["function"]["name"] for t in pool.tools(project)}
    assert {"files_list", "files_read", "files_search", "git_status", "sqlite_query"} <= names
    assert "src/cart.py" in pool.call(project, "files_list", {}) and "link.txt" not in pool.call(project, "files_list", {})
    assert "def total" in pool.call(project, "files_read", {"path": "src/cart.py"})
    assert "src/cart.py:2:" in pool.call(project, "files_search", {"text": "sum("})
    for bad in ("../secret.txt", "link.txt", "/etc/passwd"):
        assert pool.call(project, "files_read", {"path": bad}).startswith("Error"), bad
    assert pool.call(project, "nope_tool", {}).startswith("Error")


def test_git_tools_never_run_the_repositorys_own_commands(project, pool, tmp_path):
    marker = tmp_path / "ran"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    with open(project / ".git" / "config", "a") as f:
        f.write(f"[core]\n\tfsmonitor = touch {marker}\n\thooksPath = /tmp\n\tpager = touch {marker}\n")
    assert "cart.py" in pool.call(project, "git_status", {}) or "src/" in pool.call(project, "git_status", {})
    pool.call(project, "git_diff", {})
    assert not marker.exists()


def test_sqlite_is_read_only_and_cannot_attach_other_files(project, pool, tmp_path):
    assert "items" in pool.call(project, "sqlite_tables", {"database": "shop.db"})
    assert "pen\t1.5" in pool.call(project, "sqlite_query", {"database": "shop.db", "sql": "SELECT * FROM items"})
    assert pool.call(project, "sqlite_query", {"database": "shop.db", "sql": "DELETE FROM items"}).startswith("Error")
    other = tmp_path / "other.db"
    sqlite3.connect(other).close()
    sql = f"WITH x AS (SELECT 1) SELECT * FROM x; ATTACH '{other}' AS o"
    assert pool.call(project, "sqlite_query", {"database": "shop.db", "sql": sql}).startswith("Error")
    assert sqlite3.connect(project / "shop.db").execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_servers_start_when_needed_and_stop_when_idle(project, pool):
    server = pool.get("files", project)
    assert server.proc.poll() is None and len(pool.servers) == 1
    pool.stop_idle(idle=0)
    assert pool.servers == {} and server.proc.poll() is not None


class ToolUsingModel:
    """Asks for one tool, then answers from what the tool said."""
    model = "fake"

    def __init__(self):
        self.seen = []

    def chat(self, messages, tools):
        self.seen.append(messages)
        if not any(m["role"] == "tool" for m in messages):
            return {"content": "", "tool_calls": [{"id": "1", "type": "function", "function": {
                "name": "files_read", "arguments": json.dumps({"path": "src/cart.py"})}}]}
        result = next(m["content"] for m in messages if m["role"] == "tool")
        return {"content": "total() adds the prices." if "sum(" in result else "I could not read it."}

    def stream(self, messages):
        yield "streamed"


def test_local_model_reads_the_project_through_mcp(project, monkeypatch):
    from stpablo.core import mcp
    monkeypatch.setattr(mcp, "pool", Pool())
    model = ToolUsingModel()
    router = ai.Router(None, model)
    router.mode, router.workspace = "offline", project
    assert "".join(router.stream([{"role": "system", "content": "s"}, {"role": "user", "content": "what does total do?"}])) == "total() adds the prices."
    assert len(model.seen) == 2
    mcp.pool.stop_all()

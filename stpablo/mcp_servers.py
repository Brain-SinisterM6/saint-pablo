"""St.Pablo's built-in MCP servers (spec 8.4.4, roadmap week 9): `python -m stpablo.mcp_servers <files|git|sqlite> <folder>`.

They speak the Model Context Protocol over stdin/stdout (JSON-RPC, one message per line), so the local model can look
things up in the open project. All three only read, and only inside <folder>: no writes, no links followed out of
it, no network. Shipped with St.Pablo so offline mode never has to download a server."""
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

PROTOCOL = "2025-06-18"
MAX_TEXT = 12_000
SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist", "vendor"}


class ToolError(Exception):
    pass


def _inside(root: Path, rel: str) -> Path:
    p = (root / (rel or ".")).resolve()   # resolving follows any link, so one pointing out of the folder is caught
    if not p.is_relative_to(root):
        raise ToolError(f"{rel} is outside the project folder.")
    return p


# ---- files ----

def files_list(root: Path, path: str = ".") -> str:
    base = _inside(root, path)
    out = []
    for dirpath, dirs, names in os.walk(base, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (Path(dirpath) / d).is_symlink())
        out += [str((Path(dirpath) / n).relative_to(root)) for n in sorted(names) if not (Path(dirpath) / n).is_symlink()]
        if len(out) > 500:
            return "\n".join(out[:500]) + "\n... (more files not shown)"
    return "\n".join(out) or "(no files)"


def files_read(root: Path, path: str) -> str:
    p = _inside(root, path)
    if p.is_symlink() or not p.is_file():
        raise ToolError(f"{path} is not a file in the project.")
    text = p.read_bytes()[:MAX_TEXT * 2].decode("utf-8", errors="replace")
    return text[:MAX_TEXT] + ("\n... (cut)" if len(text) > MAX_TEXT else "")


def files_search(root: Path, text: str) -> str:
    if not text.strip():
        raise ToolError("give some text to search for.")
    hits = []
    for rel in files_list(root).splitlines():
        p = root / rel
        if rel.startswith("...") or not p.is_file() or p.stat().st_size > 1_000_000:
            continue
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if text.lower() in line.lower():
                hits.append(f"{rel}:{n}: {line.strip()[:160]}")
                if len(hits) >= 60:
                    return "\n".join(hits) + "\n... (more matches)"
    return "\n".join(hits) or "no matches"


# ---- git (read-only; the repository's own settings cannot run commands) ----

GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat",
            "-c", "core.sshCommand=false", "-c", "diff.external=", "--no-pager"]


def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", *GIT_SAFE, "-C", str(root), *args], capture_output=True, text=True, timeout=20,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ToolError(f"git did not answer: {e}")
    if r.returncode:
        raise ToolError(r.stderr.strip()[:500] or "git failed (is this folder a git repository?)")
    return r.stdout[:MAX_TEXT] or "(nothing)"


def git_status(root: Path) -> str:
    return _git(root, "status", "--short", "--branch")


def git_log(root: Path, count: int = 10) -> str:
    return _git(root, "log", f"-{max(1, min(int(count), 50))}", "--oneline", "--no-decorate")


def git_diff(root: Path, path: str = "") -> str:
    if path:
        _inside(root, path)
    return _git(root, "diff", "--no-ext-diff", "--no-textconv", *(["--", path] if path else []))


# ---- sqlite (read-only, no ATTACH) ----

def _db(root: Path, path: str) -> sqlite3.Connection:
    p = _inside(root, path)
    if p.is_symlink() or not p.is_file():
        raise ToolError(f"{path} is not a database file in the project.")
    db = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_PRAGMA)
                      else sqlite3.SQLITE_OK)
    return db


def sqlite_tables(root: Path, database: str) -> str:
    with _db(root, database) as db:
        rows = db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    return "\n\n".join(f"{n}:\n{sql}" for n, sql in rows) or "(no tables)"


def sqlite_query(root: Path, database: str, sql: str) -> str:
    if not re.match(r"^\s*(select|with)\b", sql, re.I):
        raise ToolError("only SELECT queries are allowed.")
    try:
        with _db(root, database) as db:
            cur = db.execute(sql)
            rows = cur.fetchmany(100)
            head = [d[0] for d in cur.description or []]
    except sqlite3.Error as e:
        raise ToolError(str(e))
    return "\n".join(["\t".join(head), *("\t".join(str(v) for v in r) for r in rows)])[:MAX_TEXT]


def _s(**props):
    return {"type": "object", "properties": {k: {"type": t, "description": d} for k, (t, d) in props.items()},
            "required": [k for k, (_, d) in props.items() if not d.startswith("optional")]}


TOOLS = {
    "files": {
        "files_list": (files_list, "List the project's files (or those under a folder).", _s(path=("string", "optional: a folder, default the whole project"))),
        "files_read": (files_read, "Read one file of the project.", _s(path=("string", "the file's path in the project"))),
        "files_search": (files_search, "Find lines containing some text in the project's files.", _s(text=("string", "the text to find"))),
    },
    "git": {
        "git_status": (git_status, "Show which files changed since the last commit.", _s()),
        "git_log": (git_log, "Show the latest commits.", _s(count=("integer", "optional: how many, default 10"))),
        "git_diff": (git_diff, "Show uncommitted changes, for one file or all.", _s(path=("string", "optional: one file"))),
    },
    "sqlite": {
        "sqlite_tables": (sqlite_tables, "List the tables of a SQLite database file in the project.", _s(database=("string", "the .db or .sqlite file"))),
        "sqlite_query": (sqlite_query, "Run a read-only SELECT on a SQLite database file in the project.",
                         _s(database=("string", "the .db or .sqlite file"), sql=("string", "a SELECT query"))),
    },
}


def serve(kind: str, root: Path, stdin=sys.stdin, stdout=sys.stdout) -> None:
    tools = TOOLS[kind]
    for line in stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" not in msg:
            continue   # notifications (initialized, cancelled) need no answer
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                      "serverInfo": {"name": f"stpablo-{kind}", "version": "0.1"}}
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": d, "inputSchema": schema} for n, (_, d, schema) in tools.items()]}
        elif method == "tools/call" and params.get("name") in tools:
            fn = tools[params["name"]][0]
            try:
                result = {"content": [{"type": "text", "text": fn(root, **(params.get("arguments") or {}))}], "isError": False}
            except (ToolError, TypeError, ValueError, OSError) as e:
                result = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        elif method == "ping":
            result = {}
        else:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"unknown method {method}"}}
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
            continue
        stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n")
        stdout.flush()


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in TOOLS:
        sys.exit("usage: python -m stpablo.mcp_servers <files|git|sqlite> <folder>")
    serve(sys.argv[1], Path(sys.argv[2]).resolve())

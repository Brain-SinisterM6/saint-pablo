"""A small MCP client (spec 8.4.4, 8.4.7): the local model asks MCP servers about the open project.

Servers are started when a tool is first needed and stopped after IDLE seconds without use (and when St.Pablo
exits), so they take no memory while unused. The built-in servers (stpablo.mcp_servers) only read; servers from
plugins (week 14) will be added to SERVERS the same way."""
import atexit
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from stpablo import __version__

IDLE = 300          # seconds a server may sit unused before it is stopped
TIMEOUT = 30        # seconds to wait for one answer
SERVERS = {kind: [sys.executable, "-m", "stpablo.mcp_servers", kind] for kind in ("files", "git", "sqlite")}


class MCPError(Exception):
    pass


class Server:
    def __init__(self, argv: list[str], root: Path):
        self.proc = subprocess.Popen([*argv, str(root)], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id, self.used = 0, time.monotonic()
        self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "stpablo", "version": __version__}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = self.request("tools/list").get("tools", [])

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)   # the server ended

    def _send(self, msg: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise MCPError("the tool server stopped.") from e

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self.used = time.monotonic()
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + TIMEOUT
        while True:
            try:
                line = self.lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise MCPError(f"the tool server did not answer {method} in {TIMEOUT} seconds.")
            if line is None:
                raise MCPError("the tool server stopped.")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == self.next_id:
                if "error" in msg:
                    raise MCPError(msg["error"].get("message", "the tool server refused the request."))
                return msg.get("result") or {}

    def call(self, name: str, arguments: dict) -> str:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        return text or "(no result)"

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Pool:
    """The servers in use, one per (kind, folder); idle ones are stopped whenever the pool is used."""
    def __init__(self):
        self.servers: dict[tuple[str, str], Server] = {}
        self.lock = threading.Lock()

    def get(self, kind: str, root: Path) -> Server:
        with self.lock:
            self.stop_idle()
            key = (kind, str(root))
            if key not in self.servers or self.servers[key].proc.poll() is not None:
                self.servers[key] = Server(SERVERS[kind], root)
            return self.servers[key]

    def stop_idle(self, idle: float = IDLE) -> None:
        now = time.monotonic()
        for key, s in list(self.servers.items()):
            if now - s.used > idle or s.proc.poll() is not None:
                s.stop()
                del self.servers[key]

    def stop_all(self) -> None:
        self.stop_idle(idle=-1)

    def tools(self, root: Path) -> list[dict]:
        """Every tool of every built-in server, in the shape chat models expect (OpenAI "function" tools)."""
        out = []
        for kind in SERVERS:
            for t in self.get(kind, root).tools:
                out.append({"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                              "parameters": t.get("inputSchema", {"type": "object"})}})
        return out

    def call(self, root: Path, name: str, arguments: dict) -> str:
        kind = name.split("_", 1)[0]
        if kind not in SERVERS:
            return f"Error: there is no tool called {name}."
        try:
            return self.get(kind, root).call(name, arguments)
        except MCPError as e:
            return f"Error: {e}"


pool = Pool()
atexit.register(pool.stop_all)

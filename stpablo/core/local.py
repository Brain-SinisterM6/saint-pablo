"""The local model (spec 5.2, roadmap week 9): Ollama on this computer, nothing on the internet.

Chat goes through Ollama's OpenAI-compatible address (the same adapter as the online providers); downloads,
the list of installed models and embeddings (stpablo.core.knowledge) use Ollama's own API. Ollama unloads a model
after a few idle minutes by itself, so it uses no memory while St.Pablo is not asking it anything."""
import json
import os
import threading
from typing import Iterator

import httpx

from stpablo.core import ai

DEFAULT_URL = "http://127.0.0.1:11434"
# Best first; St.Pablo recommends the first that fits the computer's memory (spec 5.2: 8 GB machines, a smaller fallback).
# shortcut: model names age like the online defaults; `stpablo model use <name>` picks any model Ollama has.
MODELS = [("qwen3.5:4b", 8, "about 3.4 GB"), ("phi4-mini", 8, "about 2.5 GB"), ("llama3.2:3b", 4, "about 2.0 GB")]
EMBED_MODEL = "all-minilm"   # about 46 MB: turns text into numbers for the knowledge base's search
KEEP_ALIVE = "30m"   # Ollama's default is 5 minutes; reloading the model and re-reading the instructions is slow
INSTALL = "Install Ollama from https://ollama.com (Linux: curl -fsSL https://ollama.com/install.sh | sh), then run: stpablo model pull"


def url(s) -> str:
    return (getattr(s, "ollama_url", None) or DEFAULT_URL).rstrip("/")


def memory_gb() -> float:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (ValueError, OSError, AttributeError):   # Windows has no sysconf
        return 8.0


def recommended() -> str:
    gb = memory_gb()
    return next((name for name, need, _ in MODELS if gb >= need - 0.5), MODELS[-1][0])


def chosen(s) -> str:
    return s.local_model or recommended()


def provider(s) -> ai.OpenAICompatible:
    """The local chat model, through the same adapter as the online providers (Ollama ignores the key)."""
    # Thinking off: on a laptop CPU a "thinking" model (qwen3.5) reasons silently for many minutes before answering
    # (measured 29 Nov 2026: over 10 minutes for two sentences with thinking, about 45 seconds without).
    return ai.OpenAICompatible(f"{url(s)}/v1", chosen(s), "ollama", timeout=600, extra={"reasoning_effort": "none", "keep_alive": KEEP_ALIVE})


def _client(s, timeout: float = 5) -> httpx.Client:
    return httpx.Client(base_url=url(s), timeout=httpx.Timeout(timeout, connect=2))


def running(s) -> bool:
    try:
        with _client(s, 2) as c:
            return c.get("/api/version").status_code == 200
    except httpx.HTTPError:
        return False


def installed(s) -> list[str]:
    with _client(s) as c:
        r = c.get("/api/tags")
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]


def has(s, name: str) -> bool:
    names = installed(s)
    return name in names or f"{name}:latest" in names


def pull(s, name: str) -> Iterator[dict]:
    """Download a model; yields Ollama's progress lines ({"status", "total", "completed"})."""
    with httpx.Client(base_url=url(s), timeout=httpx.Timeout(None, connect=5)) as c:
        with c.stream("POST", "/api/pull", json={"model": name, "stream": True}) as r:
            if r.status_code != 200:
                r.read()
                raise ai.AIError("model", f"Ollama could not download {name}: {r.text[:200]}")
            for line in r.iter_lines():
                if line.strip():
                    event = json.loads(line)
                    if "error" in event:
                        raise ai.AIError("model", _pull_error(name, event["error"]))
                    yield event


def _pull_error(name: str, detail: str) -> str:
    """Ollama's error in plain words; a network failure says the download can simply be run again."""
    if any(w in detail for w in ("lookup", "dial tcp", "connection reset", "timeout", "EOF", "no such host", "TLS")):
        return (f"the connection to the download server failed while getting {name} (a network or DNS problem). "
                "Run stpablo model pull again: the parts already downloaded are kept.")
    return f"Ollama could not download {name}: {detail.split(' https://')[0][:200]}"


def embed(s, texts: list[str]) -> list[list[float]]:
    with _client(s, 120) as c:
        r = c.post("/api/embed", json={"model": EMBED_MODEL, "input": texts})
        if r.status_code != 200:
            raise ai.AIError("model", f"the embedding model is not available ({r.status_code}). Run: stpablo model pull")
        return r.json()["embeddings"]


def warm(s, system: str) -> None:
    """In the background: load the model and let it read St.Pablo's instructions once, so it can reuse that reading
    (its prompt cache) when the user's message arrives. Errors are ignored: the real request will report them."""
    def go():
        try:
            httpx.post(f"{url(s)}/v1/chat/completions", timeout=600, json={
                "model": chosen(s), "max_tokens": 1, "reasoning_effort": "none", "keep_alive": KEEP_ALIVE,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": "."}]})
        except httpx.HTTPError:
            pass
    threading.Thread(target=go, daemon=True).start()


def not_running_error() -> ai.AIError:
    return ai.AIError("no_local", f"the local model is not running. {INSTALL}")


def router(s) -> ai.Router:
    """What a session talks to: the user's online provider (if any) and the local model, chosen per mode."""
    return ai.Router(ai.from_settings(s), provider(s))

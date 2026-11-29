"""The AI port and its first adapter (spec 6, 14.1 principle 3). OpenAICompatible covers Gemini, Groq, OpenAI and any
OpenAI-compatible address. Claude gets its own adapter on Anthropic's official library (a later step)."""
import json
from typing import Iterable, Iterator, Protocol

import httpx

# Base address and default model per provider.
# shortcut: default models age; `stpablo models` lists what the provider offers now and `stpablo key set <p> --model` changes it.
CLAUDE_MODEL = "claude-opus-5-5"   # cheaper: claude-sonnet-5-5 or claude-haiku-5-5 (stpablo key set claude --model ...)
PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.1-flash-lite"),
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "cerebras": ("https://api.cerebras.ai/v1", "gpt-oss-120b"),
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat"),  # note: DeepSeek stores data in China
    # {account} is replaced by the Cloudflare account ID (kept in the password store as "cloudflare_account")
    "cloudflare": ("https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
    "openrouter": ("https://openrouter.ai/api/v1", "openrouter/free"),   # picks one of OpenRouter's free models
    "nvidia": ("https://integrate.api.nvidia.com/v1", "meta/llama-3.3-70b-instruct"),
}
# Errors that move a conversation on to the next saved provider (not "offline": every provider would fail the same way).
FALLBACK_KINDS = {"quota", "credit", "provider"}


class AIError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message

    @classmethod
    def from_status(cls, status: int, detail: str = "") -> "AIError":
        if status in (401, 403):
            return cls("key", "the AI provider refused your key. Check it with `stpablo key set <provider>`.")
        if status == 404:
            return cls("model", "the AI provider does not know this model. See the available ones with `stpablo models`.")
        if status == 402:
            return cls("credit", "your account with this AI provider has no credit left. Top it up, or switch provider.")
        if status == 429:
            return cls("quota", "the free quota is used up for now. Try again later, or switch provider.")
        return cls("provider", f"the AI provider answered with an error ({status}). Try again in a moment.")


class AIProvider(Protocol):
    def stream(self, messages: list[dict]) -> Iterator[str]: ...


def parse_sse(lines: Iterable[str]) -> Iterator[str]:
    """Text pieces from an OpenAI-compatible event stream ("data: {...}" lines, ending with "data: [DONE]")."""
    for line in lines:
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            choices = json.loads(data).get("choices") or []
        except ValueError:
            continue
        piece = (choices[0].get("delta") or {}).get("content") if choices else None
        if piece:
            yield piece


class OpenAICompatible:
    def __init__(self, base_url: str, model: str, key: str, timeout: float = 120, transport: httpx.BaseTransport | None = None,
                 extra: dict | None = None):
        self.url, self.model, self.extra = base_url.rstrip("/"), model, extra or {}   # extra: provider-specific request fields
        self.client = httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(timeout, connect=10), transport=transport)

    def stream(self, messages: list[dict]) -> Iterator[str]:
        body = {"model": self.model, "messages": messages, "stream": True, **self.extra}
        try:
            with self.client.stream("POST", f"{self.url}/chat/completions", json=body) as r:
                if r.status_code != 200:
                    r.read()
                    raise AIError.from_status(r.status_code, r.text[:300])
                yield from parse_sse(r.iter_lines())
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise AIError("offline", "cannot reach the AI provider. Check your internet connection.") from e
        except httpx.TransportError as e:   # reached it, then it was too slow or broke off: retried, or the next provider
            raise AIError("provider", "the AI provider took too long or broke off the answer. Try again in a moment.") from e

    def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        """One whole reply (not streamed) that may ask for tools: {"content", "tool_calls"?}."""
        try:
            r = self.client.post(f"{self.url}/chat/completions", json={"model": self.model, "messages": messages, "tools": tools, **self.extra})
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise AIError("offline", "cannot reach the AI provider. Check your internet connection.") from e
        except httpx.TransportError as e:
            raise AIError("provider", "the AI provider took too long or broke off the answer. Try again in a moment.") from e
        if r.status_code != 200:
            raise AIError.from_status(r.status_code, r.text[:300])
        return r.json()["choices"][0]["message"]

    def models(self) -> list[str]:
        try:
            r = self.client.get(f"{self.url}/models")
        except httpx.TransportError as e:
            raise AIError("offline", "cannot reach the AI provider. Check your internet connection.") from e
        if r.status_code != 200:
            raise AIError.from_status(r.status_code)
        return sorted(m.get("id", "") for m in r.json().get("data", []))


class Claude:
    """Claude through Anthropic's official SDK (never through the OpenAI-compatible adapter)."""
    def __init__(self, model: str, key: str, client=None):
        import anthropic
        self.model, self._anthropic = model, anthropic
        self.client = client or anthropic.Anthropic(api_key=key, max_retries=1)

    def stream(self, messages: list[dict]) -> Iterator[str]:
        a = self._anthropic
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        chat = [m for m in messages if m["role"] != "system"]
        try:
            with self.client.messages.stream(model=self.model, max_tokens=16000, system=system, messages=chat,
                                             thinking={"type": "adaptive"}) as s:
                yield from s.text_stream
        except a.APIConnectionError as e:
            raise AIError("offline", "cannot reach the AI provider. Check your internet connection.") from e
        except a.APIStatusError as e:
            raise AIError.from_status(e.status_code, str(e)) from e

    def models(self) -> list[str]:
        return [m.id for m in self.client.models.list()]


class Fallback:
    """Saved providers in order of preference. When one runs out (quota, credit, a provider error) before it has said
    anything, the same request goes to the next one, which then stays in use for this session. `note` tells the user."""
    def __init__(self, chain: list[tuple[str, "AIProvider"]]):
        self.chain, self.note = chain, None

    def stream(self, messages: list[dict]) -> Iterator[str]:
        while True:
            name, provider = self.chain[0]
            started = False
            try:
                for piece in provider.stream(messages):
                    started = True
                    yield piece
                return
            except AIError as e:
                if started or e.kind not in FALLBACK_KINDS or len(self.chain) == 1:
                    raise
                self.chain.pop(0)
                self.note = f"{name}: {e.message.split('.')[0]}, so St.Pablo continues with {self.chain[0][0]}."

    @property
    def model(self) -> str:
        return self.chain[0][1].model

    def models(self) -> list[str]:
        return self.chain[0][1].models()


def one(s, name: str) -> "AIProvider | None":
    """One provider by name, or None when it has no key (or misses its address / account)."""
    from stpablo.core import keys
    if not name or not (key := keys.get(name)):
        return None
    if name == "claude":
        return Claude(s.models.get("claude", CLAUDE_MODEL), key)
    if name == "custom":
        return OpenAICompatible(s.custom_url, s.models.get("custom", ""), key) if s.custom_url else None
    if name not in PROVIDERS:
        return None
    url, default = PROVIDERS[name]
    if "{account}" in url:
        if not (account := keys.get("cloudflare_account")):
            return None
        url = url.format(account=account)
    return OpenAICompatible(url, s.models.get(name, default), key)


def from_settings(s) -> "AIProvider | None":
    """The provider the user chose first, then every other saved one as a fallback; None when none is set up."""
    if not s.provider:
        return None
    from stpablo.core.providers import NAMES
    order = [s.provider, *(n for n in NAMES if n != s.provider)]
    chain = [(n, p) for n in order if (p := one(s, n)) is not None]
    if not chain or chain[0][0] != s.provider:
        return None   # the chosen provider lost its key: say "not set up" rather than quietly use another
    return chain[0][1] if len(chain) == 1 else Fallback(chain)


TOO_HARD_RULE = ("You are a small model running on the user's own computer. If the request needs more than you can do "
                 "reliably (a large or multi-file program, a complex algorithm, security-critical code, a long document), "
                 "reply with only one line: TOO_HARD: <the reason in a few words>. Otherwise answer normally.")


class Router:
    """Chooses the AI for the session's mode (spec 5.3): online uses the user's provider, offline only the local model
    (nothing leaves the computer), auto the provider and the local model when there is no connection.
    The local model can say a task is too hard for it (spec 5.6): `hard` then holds its reason.
    `once` overrides the mode for one task: "online" (go online for this task) or "anyway" (local, no too-hard check)."""
    def __init__(self, online: "AIProvider | None", local: "AIProvider | None"):
        self.online, self.local = online, local
        self.mode, self.once, self.hard, self._note = "auto", None, None, None
        self.workspace = None   # the open project's folder: the local model may read it through MCP tools (stpablo.core.mcp)

    @property
    def note(self) -> str | None:
        return self._note or getattr(self.online, "note", None)

    @note.setter
    def note(self, value: str | None) -> None:
        self._note = value
        if hasattr(self.online, "note"):
            self.online.note = value

    def uses_local(self) -> bool:
        """Whether the next request goes to the local model (auto mode without a key does too)."""
        mode = self.once or self.mode
        return mode in ("offline", "anyway") or (mode == "auto" and self.online is None)

    def ready(self) -> bool:
        return self.online is not None if (self.once or self.mode) == "online" else True

    def stream(self, messages: list[dict]) -> Iterator[str]:
        mode = self.once or self.mode
        if mode == "online" or (mode == "auto" and self.online is not None):
            if self.online is None:
                raise AIError("no_key", "no online AI provider is set up. Add one with `stpablo key add`.")
            started = False
            try:
                for piece in self.online.stream(messages):
                    started = True
                    yield piece
                return
            except AIError as e:
                if mode != "auto" or started or e.kind != "offline":
                    raise
                self.note = "St.Pablo is not connected, so auto mode continues with the local model."
        yield from self._local(messages, check=mode != "anyway", no_key=mode == "auto" and self.online is None)

    def _local(self, messages: list[dict], check: bool, no_key: bool) -> Iterator[str]:
        if self.local is None:
            raise AIError("no_local", "the local model is not set up. Run: stpablo model pull")
        if check:   # the rule goes in the system message, where the small model follows it best
            messages = [dict(m) for m in messages]
            system = next((m for m in messages if m["role"] == "system"), None)
            if not system:
                messages.insert(0, {"role": "system", "content": TOO_HARD_RULE})
            elif "TOO_HARD" not in system["content"]:   # St.Pablo's short local instructions already say it
                system["content"] += "\n\n" + TOO_HARD_RULE
        head, decided = "", not check
        try:
            for piece in self._pieces(messages):
                if decided:
                    yield piece
                    continue
                head += piece
                start = head.lstrip().lstrip("*`").upper()
                if start.startswith("TOO_HARD") or (len(start) < 9 and "TOO_HARD".startswith(start)):
                    continue   # maybe the too-hard line: read it whole before deciding
                decided = True
                yield head
            if not decided and head.lstrip().lstrip("*`").upper().startswith("TOO_HARD"):
                self.hard = head.split(":", 1)[1].strip().strip("*` ").splitlines()[0] if ":" in head else "no reason given"
                raise AIError("too_hard", f"the local model says this task is too big for it ({self.hard}).")
            if not decided and head:
                yield head
        except AIError as e:
            if e.kind == "offline":   # nothing answers on Ollama's address
                from stpablo.core.local import INSTALL
                raise AIError("no_local", ("no AI is available: add an online provider with `stpablo key add`, or "
                                           if no_key else "the local model is not running. ") + INSTALL) from e
            if e.kind == "model":
                raise AIError("model", f"the local model {getattr(self.local, 'model', '')} is not downloaded yet. Run: stpablo model pull") from e
            raise

    TOOL_ROUNDS = 4

    def _pieces(self, messages: list[dict]) -> Iterator[str]:
        """The local answer. With a project folder, the model may first call read-only tools (files, git, sqlite)."""
        if not self.workspace or not hasattr(self.local, "chat"):
            yield from self.local.stream(messages)
            return
        from stpablo.core.mcp import pool
        root = self.workspace
        try:
            tools = pool.tools(root)
        except Exception:   # a tool server that does not start must not stop the answer
            tools = []
        messages = list(messages)
        for _ in range(self.TOOL_ROUNDS if tools else 0):
            try:
                reply = self.local.chat(messages, tools)
            except AIError as e:
                if e.kind in ("offline", "model"):
                    raise
                break   # e.g. a model without tool support: answer without tools
            calls = reply.get("tool_calls") or []
            if not calls:
                if reply.get("content"):
                    yield reply["content"]
                    return
                break
            messages.append({"role": "assistant", "content": reply.get("content") or "", "tool_calls": calls})
            for c in calls:
                fn = c.get("function", {})
                try:
                    args = fn.get("arguments") or {}
                    args = json.loads(args) if isinstance(args, str) else args
                except ValueError:
                    args = {}
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "name": fn.get("name", ""),
                                 "content": pool.call(root, fn.get("name", ""), args if isinstance(args, dict) else {})[:8000]})
        yield from self.local.stream(messages)

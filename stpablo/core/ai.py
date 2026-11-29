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
    def __init__(self, base_url: str, model: str, key: str, timeout: float = 120, transport: httpx.BaseTransport | None = None):
        self.url, self.model = base_url.rstrip("/"), model
        self.client = httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(timeout, connect=10), transport=transport)

    def stream(self, messages: list[dict]) -> Iterator[str]:
        body = {"model": self.model, "messages": messages, "stream": True}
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

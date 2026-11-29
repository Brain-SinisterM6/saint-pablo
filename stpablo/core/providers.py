"""Adding, choosing and testing AI providers: one place used by the terminal (`stpablo key ...`) and the browser form.
Keys go only to the system's password store (stpablo.core.keys), never to settings.json, logs or the screen."""
from stpablo.core import ai, keys, settings

# Where a new user gets a key, and whether it is free (shown by `stpablo key` and the browser form).
GUIDE = {
    "gemini": ("Google Gemini", "https://aistudio.google.com/apikey", "free tier"),
    "groq": ("Groq", "https://console.groq.com/keys", "free tier"),
    "cerebras": ("Cerebras", "https://cloud.cerebras.ai", "free tier"),
    "cloudflare": ("Cloudflare Workers AI", "https://dash.cloudflare.com/profile/api-tokens", "free daily allowance"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/keys", "free models with a daily limit"),
    "nvidia": ("NVIDIA NIM", "https://build.nvidia.com/settings/api-keys", "free credits for developers"),
    "openai": ("OpenAI", "https://platform.openai.com/api-keys", "paid"),
    "claude": ("Claude (Anthropic)", "https://console.anthropic.com/settings/keys", "paid"),
    "deepseek": ("DeepSeek", "https://platform.deepseek.com/api_keys", "paid; data stored in China"),
    "custom": ("Other (OpenAI-compatible)", "", "depends on the provider"),
}
NAMES = tuple(GUIDE)


class SetupError(Exception):
    pass


def listing() -> list[dict]:
    s = settings.load()
    return [{"name": n, "label": label, "signup": url, "price": price, "has_key": keys.get(n) is not None,
             "in_use": s.provider == n, "model": s.models.get(n) or _default_model(n)}
            for n, (label, url, price) in GUIDE.items()]


def _default_model(name: str) -> str:
    return ai.CLAUDE_MODEL if name == "claude" else ai.PROVIDERS.get(name, ("", ""))[1]


def add(name: str, key: str, model: str | None = None, url: str | None = None, account: str | None = None) -> None:
    """Save a provider's key (and its extras) and start using it. Raises SetupError with a plain reason."""
    name, key = (name or "").strip().lower(), (key or "").strip()
    model, url, account = (model or "").strip(), (url or "").strip(), (account or "").strip()
    if name not in NAMES:
        raise SetupError(f'"{name}" is not a provider. Use {", ".join(NAMES)}.')
    if not key or len(key) > 500 or any(c.isspace() for c in key):
        raise SetupError("the key is empty or not valid (no spaces allowed). Copy it again from the provider.")
    s = settings.load()
    if name == "custom":
        if not (url or s.custom_url) or not (model or s.models.get("custom")):
            raise SetupError("an \"Other\" provider needs its address (URL) and a model name.")
        if url and not url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise SetupError("the address must start with https:// (or http://localhost for a model on this computer).")
    if name == "cloudflare" and not (account or keys.get("cloudflare_account")):
        raise SetupError("Cloudflare also needs your Account ID (dash.cloudflare.com, Overview page, right side).")
    try:
        keys.save(name, key)
        if account:
            keys.save("cloudflare_account", account)
    except keys.NoKeyStore:
        raise SetupError("this computer has no password store St.Pablo can use, so the key was not saved. "
                         "On Ubuntu, install and unlock 'GNOME Keyring' (Passwords and Keys), then try again.")
    s.provider = name
    if model:
        s.models[name] = model
    if url:
        s.custom_url = url
    settings.save(s)


def use(name: str) -> None:
    if name not in NAMES or keys.get(name) is None:
        raise SetupError(f"there is no saved key for \"{name}\". Add one first.")
    s = settings.load()
    s.provider = name
    settings.save(s)


def remove(name: str) -> None:
    keys.remove(name)
    if name == "cloudflare":
        keys.remove("cloudflare_account")
    s = settings.load()
    if s.provider == name:
        s.provider = None
        settings.save(s)


def test(name: str | None = None) -> str | None:
    """Send one tiny message ("Reply with: ok"). None means it works; otherwise the plain reason it does not."""
    s = settings.load()
    provider = ai.one(s, name or s.provider)   # only this provider: a fallback would hide a broken key
    if provider is None:
        return "this provider is not set up yet (no key saved)."
    try:
        "".join(provider.stream([{"role": "user", "content": "Reply with just: ok"}]))
    except ai.AIError as e:
        return e.message
    return None

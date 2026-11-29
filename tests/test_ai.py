import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from stpablo import cli
from stpablo.core import ai, conversation, keys, settings
from stpablo.core.conversation import Session
from stpablo.web import app as web


def ai_router(provider):
    """A session's AI with only an online provider (no local model)."""
    return ai.Router(provider, None)


class FakeAI:
    """Stands in for a real provider: answers word by word and remembers what it was sent."""
    def __init__(self, words=("Hello", " there", "!"), error=None):
        self.words, self.error, self.calls = words, error, []

    def stream(self, messages):
        self.calls.append([dict(m) for m in messages])
        if self.error:
            raise self.error
        yield from self.words


def run(text, session):
    return list(conversation.handle(text, session))


def test_answers_word_by_word_and_remembers_the_conversation():
    s = Session(mode="online", ai=FakeAI())
    events = run("plan a todo app", s)
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "Hello there!"
    assert events[0]["state"] == "thinking" and events[-1]["state"] == "idle"
    run("in Python please", s)
    second = s.ai.calls[1]
    assert [m["role"] for m in second[-3:]] == ["user", "assistant", "user"]
    assert second[-2]["content"] == "Hello there!" and second[-1]["content"] == "in Python please"
    assert second[0]["role"] == "system"


def test_without_a_key_it_says_how_to_add_one():
    events = run("plan a todo app", Session(mode="auto", ai=None))
    assert "stpablo key add" in " ".join(e.get("text", "") for e in events)


def test_offline_mode_uses_only_the_local_model():
    online, local = FakeAI(words=("cloud",)), FakeAI(words=("local",))
    events = run("plan a todo app", Session(mode="offline", ai=ai.Router(online, local)))
    assert online.calls == [] and "".join(e["text"] for e in events if e["type"] == "delta") == "local"


def test_provider_errors_become_plain_messages():
    for status, words in [(401, "refused your key"), (429, "quota"), (404, "stpablo models"), (402, "no credit")]:
        err = ai.AIError.from_status(status, "x")
        events = run("plan an app", Session(mode="online", ai=FakeAI(error=err)))
        assert events[-2]["state"] == "error" and words in events[-2]["text"] and events[-1]["state"] == "idle", events


OFFLINE = ai.AIError("offline", "cannot reach the AI provider.")


def test_online_without_connection_asks_before_switching():
    s = Session(mode="online", ai=FakeAI(error=OFFLINE))
    events = run("plan an app", s)
    assert events[-1]["type"] == "questions" and "Switch to offline" in events[-1]["items"][0]["options"]
    assert s.mode == "online" and s.history == []   # never switches on its own (spec 5.3)
    run("Switch to offline", s)
    assert s.mode == "offline"
    s2 = Session(mode="online", ai=FakeAI(error=OFFLINE))
    run("plan an app", s2); run("Stay online", s2)
    assert s2.mode == "online" and s2.pending is None


def test_auto_without_connection_continues_with_the_local_model():
    events = run("plan an app", Session(mode="auto", ai=ai.Router(FakeAI(error=OFFLINE), FakeAI(words=("local",)))))
    assert "not connected" in " ".join(e.get("text", "") for e in events) and events[-1]["state"] == "idle"
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "local"


def test_questions_become_buttons_not_text():
    words = ("I can build that.\n", "QUEST", "IONS:\n1. Where do wallpapers ", "come from? [a local folder | online]\n",
             "2. Can the user change the time?")
    s = Session(mode="online", ai=FakeAI(words=words))
    events = run("plan a wallpaper app", s)
    shown = "".join(e["text"] for e in events if e["type"] == "delta")
    assert shown == "I can build that.\n" and "QUEST" not in shown
    q = next(e for e in events if e["type"] == "questions")["items"]
    assert q == [{"text": "Where do wallpapers come from?", "options": ["a local folder", "online"]},
                 {"text": "Can the user change the time?", "options": []}]
    assert conversation.parse_questions("1. Do you prefer [Android | iOS]?") == [{"text": "Do you prefer?", "options": ["Android", "iOS"]}]
    assert any(e.get("state") == "asking" and "a few questions" in e["text"] for e in events)
    assert "QUESTIONS:" in s.history[-1]["content"]   # the AI sees its own questions next turn


def test_claude_adapter_uses_the_official_sdk():
    import anthropic

    class FakeStream:
        text_stream = iter(["Hi", "!"])
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeMessages:
        def stream(self, **kw):
            self.kw = kw
            return FakeStream()

    class FakeClient:
        messages = FakeMessages()

    c = ai.Claude("claude-opus-5-5", "k", client=FakeClient())
    assert list(c.stream([{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}])) == ["Hi", "!"]
    kw = FakeClient.messages.kw
    assert kw["system"] == "be brief" and kw["messages"] == [{"role": "user", "content": "hi"}] and kw["model"] == "claude-opus-5-5"

    def refuse(**kw):
        raise anthropic.AuthenticationError("no", response=httpx.Response(401, request=httpx.Request("POST", "https://x")), body=None)
    FakeClient.messages.stream = refuse
    with pytest.raises(ai.AIError, match="refused your key"):
        list(c.stream([]))


def test_reads_the_openai_compatible_stream():
    lines = ['data: {"choices":[{"delta":{"role":"assistant"}}]}', "", ': keep-alive',
             'data: {"choices":[{"delta":{"content":"Hel"}}]}', 'data: {"choices":[]}',
             'data: {"choices":[{"delta":{"content":"lo"}}]}', "data: [DONE]", 'data: {"choices":[{"delta":{"content":"late"}}]}']
    assert list(ai.parse_sse(lines)) == ["Hel", "lo"]


def test_real_adapter_against_a_fake_server():
    sent = {}
    def handler(request):
        sent["auth"], sent["url"] = request.headers["authorization"], str(request.url)
        body = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
    a = ai.OpenAICompatible("https://api.example.test/v1", "m1", "secret-key", transport=httpx.MockTransport(handler))
    assert list(a.stream([{"role": "user", "content": "hi"}])) == ["ok"]
    assert sent == {"auth": "Bearer secret-key", "url": "https://api.example.test/v1/chat/completions"}
    bad = ai.OpenAICompatible("https://x.test/v1", "m", "k", transport=httpx.MockTransport(lambda r: httpx.Response(401, text="no")))
    with pytest.raises(ai.AIError, match="refused your key"):
        list(bad.stream([]))


def test_key_command_stores_in_keyring_never_prints_it(home):
    r = CliRunner().invoke(cli.app, ["key", "set", "groq"], input="gsk-secret-123\n")
    assert r.exit_code == 0 and "gsk-secret-123" not in r.output
    assert home["groq"] == "gsk-secret-123" and settings.load().provider == "groq"
    out = CliRunner().invoke(cli.app, ["key"]).output
    assert "groq" in out and "in use" in out and "gsk-secret" not in out
    assert CliRunner().invoke(cli.app, ["key", "set", "nonsense"], input="x\n").exit_code != 0
    CliRunner().invoke(cli.app, ["key", "remove", "groq"])
    assert "groq" not in home and settings.load().provider is None
    assert not list((settings.path().parent).glob("*secret*")) and "gsk" not in settings.path().read_text()


def test_terminal_shows_the_answer(monkeypatch):
    monkeypatch.setattr(cli.env_scan, "scan", lambda: {"tools": []})
    monkeypatch.setattr(cli.local, "router", lambda s: ai_router(FakeAI(words=("Sure,", " let's", " plan it."))))
    settings.save(settings.Settings(mode="online"))
    out = CliRunner().invoke(cli.app, [], input="plan a todo app\nexit\n").output
    assert "Sure, let's plan it." in out


def test_web_page_streams_and_keeps_the_conversation_per_connection(monkeypatch):
    fake = FakeAI(words=("A", "B"))
    monkeypatch.setattr(web.local, "router", lambda s: ai_router(fake))
    with TestClient(web.app).websocket_connect("/ws") as ws:
        ws.send_json({"text": "first", "mode": "online"})
        got = []
        while not got or got[-1].get("state") != "idle":
            got.append(ws.receive_json())
        assert "".join(e["text"] for e in got if e["type"] == "delta") == "AB"
        ws.send_json({"text": "second", "mode": "online"})
        while ws.receive_json().get("state") != "idle":
            pass
    assert fake.calls[1][-2] == {"role": "assistant", "content": "AB"}  # same conversation across messages


def test_key_import_moves_keys_and_deletes_the_file(home, tmp_path):
    f = tmp_path / "Keys.txt"
    f.write_text("# my keys\nGOOGLE GEMINI = AIza-secret-1\nGROQ: gsk-secret-2\nCLOUDFLARE_USERID=acc123\nCLOUDFLARE_API=cf-secret\nnonsense=zzz\n")
    r = CliRunner().invoke(cli.app, ["key", "import", str(f)])
    assert r.exit_code == 0, r.output
    assert "secret" not in r.output and "zzz" not in r.output and "6" in r.output  # line number only
    assert home == {"gemini": "AIza-secret-1", "groq": "gsk-secret-2", "cloudflare_account": "acc123", "cloudflare": "cf-secret"}
    assert f.exists() and "kept" in r.output  # a line was not understood: nothing is lost
    assert settings.load().provider == "gemini" and "secret" not in settings.path().read_text()
    f.write_text("deepseek=sk-secret-3\n")
    assert CliRunner().invoke(cli.app, ["key", "import", str(f)]).exit_code == 0 and not f.exists()
    cf = ai.one(settings.Settings(), "cloudflare")
    assert cf.url == "https://api.cloudflare.com/client/v4/accounts/acc123/ai/v1"


def test_add_provider_checks_its_input(home):
    from stpablo.core import providers
    for args, words in [(("nope", "k"), "not a provider"), (("gemini", ""), "empty"), (("gemini", "a b"), "no spaces"),
                        (("cloudflare", "k"), "Account ID"), (("custom", "k"), "address"),
                        (("custom", "k", "m", "http://evil.example"), "https://")]:
        with pytest.raises(providers.SetupError, match=words):
            providers.add(*args)
    providers.add("cloudflare", "cf-key", account="acc1")
    assert home == {"cloudflare": "cf-key", "cloudflare_account": "acc1"} and settings.load().provider == "cloudflare"
    providers.remove("cloudflare")
    assert home == {} and settings.load().provider is None


def test_cli_walkthrough_saves_and_tests(home, monkeypatch):
    from stpablo.core import providers
    monkeypatch.setattr(providers, "test", lambda name=None: None)
    names = list(providers.NAMES)
    r = CliRunner().invoke(cli.app, ["key", "add"], input=f"{names.index('groq') + 1}\ngsk-secret\n")
    assert r.exit_code == 0, r.output
    assert "console.groq.com" in r.output and "groq works" in r.output and "gsk-secret" not in r.output
    assert home["groq"] == "gsk-secret" and settings.load().provider == "groq"
    monkeypatch.setattr(providers, "test", lambda name=None: "the AI provider refused your key.")
    assert CliRunner().invoke(cli.app, ["key", "test"]).exit_code == 1


def test_browser_form_saves_tests_and_never_returns_keys(home, monkeypatch):
    from stpablo.core import providers
    monkeypatch.setattr(providers, "test", lambda name=None: None)
    c = TestClient(web.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 5000))
    r = c.post("/api/providers", json={"name": "gemini", "key": "AIza-secret"})
    assert r.json() == {"saved": True, "works": True, "problem": None} and home["gemini"] == "AIza-secret"
    listing = c.get("/api/providers")
    assert "AIza-secret" not in listing.text and any(p["name"] == "gemini" and p["in_use"] for p in listing.json())
    assert c.post("/api/providers", json={"name": "gemini", "key": ""}).status_code == 400
    # another website open in the same browser, or a renamed address (DNS rebinding), cannot change keys
    assert c.post("/api/providers", json={"name": "groq", "key": "x"}, headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/providers", json={"name": "groq", "key": "x"}, headers={"host": "evil.example:8080"}).status_code == 403
    assert c.delete("/api/providers/gemini").status_code == 200 and "gemini" not in home


def test_browser_form_refuses_other_computers(home):
    lan = TestClient(web.app, base_url="http://192.168.1.10:8080", client=("192.168.1.50", 5000))
    assert lan.get("/api/providers").status_code == 403
    assert lan.post("/api/providers", json={"name": "groq", "key": "x"}).status_code == 403 and home == {}


def test_a_used_up_provider_hands_the_conversation_to_the_next_saved_one(home):
    quota = ai.AIError.from_status(429)
    first, second = FakeAI(error=quota), FakeAI(words=("from", " groq"))
    s = Session(mode="online", ai=ai.Fallback([("gemini", first), ("groq", second)]))
    events = run("plan an app", s)
    texts = [e.get("text", "") for e in events]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "from groq"
    assert any("gemini" in t and "continues with groq" in t for t in texts)
    assert first.calls[0] == second.calls[0]   # the same request, nothing lost
    run("again", s)
    assert len(first.calls) == 1 and len(second.calls) == 2   # the used-up one is not asked again this session
    # a refused key or no connection is not hidden by a fallback; the last provider's error reaches the user
    for err in (ai.AIError.from_status(401), OFFLINE, quota):
        last = FakeAI(error=err)
        events = run("plan an app", Session(mode="auto", ai=ai.Fallback([("gemini", last), ("groq", FakeAI())]) if err is not quota
                                   else ai.Fallback([("gemini", last)])))
        assert not any(e["type"] == "delta" for e in events)
    # from_settings: chosen provider first, other saved ones behind it; just one saved: no wrapper
    keys.save("groq", "g"); keys.save("gemini", "k")
    chain = ai.from_settings(settings.Settings(provider="groq"))
    assert [n for n, _ in chain.chain] == ["groq", "gemini"]
    assert chain.model == ai.PROVIDERS["groq"][1]   # `stpablo models` shows it
    keys.remove("gemini")
    assert isinstance(ai.from_settings(settings.Settings(provider="groq")), ai.OpenAICompatible)
    assert ai.from_settings(settings.Settings(provider="gemini")) is None   # chosen one has no key


def test_a_slow_provider_is_a_provider_error_not_no_internet():
    def handler(request, exc=[httpx.ReadTimeout("slow"), httpx.ConnectError("no route")]):
        raise exc.pop(0)
    a = ai.OpenAICompatible("https://api.example.test/v1", "m", "k", transport=httpx.MockTransport(handler))
    with pytest.raises(ai.AIError) as slow:
        list(a.stream([]))
    with pytest.raises(ai.AIError) as down:
        list(a.stream([]))
    assert (slow.value.kind, down.value.kind) == ("provider", "offline")

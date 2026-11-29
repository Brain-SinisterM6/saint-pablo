from typer.testing import CliRunner

from stpablo import cli
from stpablo.core import ai, conversation, projects, settings
from stpablo.core.conversation import Session

SPEC = "# Todo App\nLanguage: JavaScript\n## What it does\nTodos.\n## Files\n- `index.html` - the page\n"


class FakeAI:
    def __init__(self, *words, error=None):
        self.words, self.error, self.calls = words, error, []

    def stream(self, messages):
        self.calls.append([dict(m) for m in messages])
        if self.error:
            raise self.error
        yield from self.words


def run(text, s):
    return list(conversation.handle(text, s))


def texts(events):
    return " ".join(e.get("text", "") for e in events)


def answer(events):
    return "".join(e["text"] for e in events if e["type"] == "delta")


TOO_HARD = ("TOO_", "HARD: a whole 3D game engine\n")


def test_too_hard_offers_three_choices_and_go_online_does_it_once():
    online, local = FakeAI("cloud ", "answer"), FakeAI(*TOO_HARD)
    s = Session(mode="offline", ai=ai.Router(online, local))
    events = run("plan a 3D game engine", s)
    assert answer(events) == "" and s.pending == "hard?"
    assert events[-1]["items"][0]["options"] == conversation.HARD_CHOICES and "3D game engine" in events[-1]["items"][0]["text"]
    assert "TOO_HARD:" in local.calls[0][0]["content"]   # the rule is in the system message
    events = run("Go online for this task", s)
    assert answer(events) == "cloud answer" and len(online.calls) == 1
    assert s.mode == "offline" and s.ai.once is None   # only that task went online
    run("and now?", s)
    assert len(online.calls) == 1 and len(local.calls) == 2


def test_try_anyway_drops_the_check():
    local = FakeAI(*TOO_HARD)
    s = Session(mode="offline", ai=ai.Router(None, local))
    events = run("plan a 3D game engine", s)
    assert events[-1]["items"][0]["options"] == [conversation.HARD_CHOICES[0], conversation.HARD_CHOICES[2]]   # no key: no online choice
    events = run("Try it locally anyway", s)
    assert ai.TOO_HARD_RULE not in local.calls[-1][0]["content"] and "game engine" in answer(events)


def test_queue_waits_for_online():
    online = FakeAI("done ", "online")
    s = Session(mode="offline", ai=ai.Router(online, FakeAI(*TOO_HARD)))
    run("new project engine", s)
    run("plan a 3D game engine", s)
    assert "queued it" in texts(run("Queue it for later", s))
    assert "plan a 3D game engine" in texts(run("show queue", s)) and "[engine]" in texts(run("show queue", s))
    assert "go online" in texts(run("run queued task", s)) and online.calls == []
    assert "1 task is queued" in texts(run("go online", s))
    events = run("run queued task", s)
    assert answer(events) == "done online" and projects.queued() == []
    assert "Nothing is queued" in texts(run("show queue", s))


def test_a_build_too_hard_offline_goes_online_for_the_spec():
    online, local = FakeAI(SPEC), FakeAI(*TOO_HARD)
    s = Session(mode="offline", ai=ai.Router(online, local))
    run("build a todo app", s)
    assert s.pending == "hard?"
    events = run("Go online for this task", s)
    assert any(e.get("text", "").startswith("# Todo App") for e in events) and s.pending == "spec?"


def test_answers_starting_like_the_marker_pass_through():
    s = Session(mode="offline", ai=ai.Router(None, FakeAI("T", "he answer", " is 42")))
    assert answer(run("plan an app", s)) == "The answer is 42"
    s = Session(mode="offline", ai=ai.Router(None, FakeAI("Tiny")))
    assert answer(run("plan an app", s)) == "Tiny"


def test_no_key_and_no_local_model_says_both_ways():
    s = Session(mode="auto", ai=ai.Router(None, ai.OpenAICompatible("http://127.0.0.1:9/v1", "m", "k")))
    text = texts(run("plan an app", s))
    assert "stpablo key add" in text and "ollama.com" in text


def test_downloads_are_refused_in_offline_mode():
    s = settings.load()
    s.mode = "offline"
    settings.save(s)
    r = CliRunner().invoke(cli.app, ["model", "pull"])
    assert r.exit_code == 1 and "downloads nothing" in r.output
    r = CliRunner().invoke(cli.app, ["model", "use", "llama3.2:3b"])
    assert settings.load().local_model == "llama3.2:3b"


def test_knowledge_base_bridges_older_decisions_into_the_prompt(monkeypatch):
    from stpablo.core import knowledge, local
    online = FakeAI("ok")
    s = Session(mode="online", ai=ai.Router(online, None))
    run("new project shop", s)
    projects.add_message("shop", "assistant", "Agreed: payments use Stripe in test mode until launch.")
    for i in range(25):   # push the decision out of the recent conversation
        projects.add_message("shop", "user", f"filler message number {i} about colours")
    run("how do payments work here?", s)
    assert "Stripe in test mode" not in projects.memory("shop")   # only in the older conversation
    assert "Stripe in test mode" in online.calls[-1][0]["content"]
    assert knowledge.search("shop", "colours of buttons") and not knowledge.search("shop", "")

    # with the local model running, search uses vectors (made once, then kept)
    monkeypatch.setattr(local, "running", lambda s: True)
    monkeypatch.setattr(local, "embed", lambda s, texts: [[1.0, 0.0] if "Stripe" in t or "pay" in t else [0.0, 1.0] for t in texts])
    hits = knowledge.search("shop", "payments")
    assert hits and "Stripe" in hits[0] and "[session, conversation]" in hits[0]
    from stpablo.core import projects as p
    with p._db() as db:
        assert db.execute("SELECT COUNT(*) FROM knowledge WHERE vector IS NULL").fetchone()[0] < 30


def test_a_failed_download_says_to_run_it_again():
    from stpablo.core import local
    msg = local._pull_error("qwen3.5:4b", 'Get "https://x.r2.cloudflarestorage.com/a?sig=1": dial tcp: lookup x on 127.0.0.53:53: server misbehaving')
    assert "Run stpablo model pull again" in msg and "cloudflarestorage" not in msg
    assert "cloudflarestorage" not in local._pull_error("m", "pull model manifest: file does not exist https://x.example")


def test_the_local_model_never_thinks_silently():
    import httpx
    from stpablo.core import local
    sent = []

    def handler(request):
        sent.append(__import__("json").loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n')
    p = local.provider(settings.Settings())
    p.client = httpx.Client(transport=httpx.MockTransport(handler))
    assert list(p.stream([{"role": "user", "content": "x"}])) == ["hi"]
    assert sent[0]["reasoning_effort"] == "none"


def test_greetings_and_commands_never_wait_for_the_model():
    model = FakeAI("slow answer")
    s = Session(mode="offline", ai=ai.Router(None, model))
    assert "What would you like to build" in texts(run("hello", s)) and "Bonjour" in texts(run("Salut St.Pablo !", s))
    assert "welcome" in texts(run("thanks", s))
    run("new project shop", s)
    for close in ("close the current project", "close this project", "exit the project"):
        run("open project shop", s)
        assert "closed the project" in texts(run(close, s)) and s.project is None
    assert s.mode == "offline" and "auto" in texts(run("go to auto mode", s)) and s.mode == "auto"
    assert model.calls == []   # none of these went to the AI


def test_the_local_model_gets_a_short_stable_prompt(monkeypatch):
    from stpablo.core import knowledge, local
    model, online = FakeAI("ok"), FakeAI("ok")
    s = Session(mode="offline", ai=ai.Router(online, model))
    run("new project shop", s)
    monkeypatch.setattr(knowledge, "search", lambda slug, q: ["[session, conversation] payments use Stripe"])
    for i in range(5):
        run(f"plan step {i}", s)
    system, *history = model.calls[-1]
    assert system["content"].startswith(conversation.LOCAL_SYSTEM) and len(system["content"]) < len(conversation.SYSTEM)
    assert "Stripe" not in system["content"] and "Stripe" in history[-1]["content"]   # notes ride on the newest message
    assert len(history) <= conversation.HISTORY_LOCAL and "Stripe" not in history[0]["content"]
    assert model.calls[-2][0] == system   # the instructions do not change between messages: Ollama reuses its reading
    s.mode = "online"
    run("plan step 9", s)
    assert online.calls[-1][0]["content"].startswith(conversation.SYSTEM) and "Stripe" in online.calls[-1][0]["content"]
    warmed = []
    monkeypatch.setattr(local, "running", lambda st: True)
    monkeypatch.setattr(local, "warm", lambda st, system: warmed.append(system))
    run("go offline", s)
    assert warmed and warmed[0].startswith(conversation.LOCAL_SYSTEM)


def test_project_tools_only_for_questions_about_the_code():
    from stpablo.core.conversation import CODE_QUESTION_RE
    for q in ("Which files does this project have?", "what does incrementCount do in `app.js`?", "Look at index.html",
              "where is the bug?", "show the last commits"):
        assert CODE_QUESTION_RE.search(q), q
    for q in ("What is a REST API? One sentence.", "plan a todo app", "how do I learn Python?"):
        assert not CODE_QUESTION_RE.search(q), q

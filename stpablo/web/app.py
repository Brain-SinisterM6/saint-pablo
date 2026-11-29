"""Web mode (spec 3.2): serves the browser interface and talks to it over a WebSocket."""
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from stpablo import __version__
from starlette.concurrency import iterate_in_threadpool

from stpablo.core import conversation, env_scan, projects, providers, settings
from stpablo.core.ai import from_settings as make_ai
from stpablo.core.conversation import MODES, Session

STATIC = Path(__file__).parent / "static"
MAX_MESSAGE = 8000

app = FastAPI(title="Saint Pablo", version=__version__, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@lru_cache(maxsize=1)
def _cached_scan() -> dict:
    return env_scan.scan()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/info")
def info():
    return {"version": __version__}


@app.get("/api/env")
def environment(refresh: bool = False):
    if refresh:
        _cached_scan.cache_clear()
    result = _cached_scan()
    return {**result, "summary": env_scan.summary(result)}


LOCAL = {"127.0.0.1", "::1", "localhost"}


def _local_problem(conn) -> str | None:
    """Why this request or WebSocket is not St.Pablo's own page on this computer, or None. Blocks someone else on the
    network (stpablo serve --lan has no sign-in yet), DNS rebinding, and another website open in the same browser."""
    if (conn.client.host if conn.client else "") not in LOCAL:
        return "only on the computer running St.Pablo"
    host = conn.headers.get("host", "")
    if host.rsplit(":", 1)[0].strip("[]") not in LOCAL:   # blocks DNS rebinding (another site renamed to this address)
        return "only at http://127.0.0.1"
    origin = conn.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != host:
        return "only from St.Pablo's page"
    return None


def _this_computer_only(request: Request) -> None:
    """Keys can be changed only from this computer, and only by St.Pablo's own page."""
    if problem := _local_problem(request):
        raise HTTPException(403, f"AI keys can be changed {problem}.")


class NewProvider(BaseModel):
    name: str
    key: str
    model: str | None = None
    url: str | None = None
    account: str | None = None


@app.get("/api/providers")
def list_providers(request: Request):
    _this_computer_only(request)
    return providers.listing()


@app.post("/api/providers")
def add_provider(p: NewProvider, request: Request):
    """Save the key, then test it with one tiny message. The key is never sent back."""
    _this_computer_only(request)
    try:
        providers.add(p.name, p.key, p.model, p.url, p.account)
    except providers.SetupError as e:
        raise HTTPException(400, str(e))
    problem = providers.test(p.name)
    return {"saved": True, "works": problem is None, "problem": problem}


@app.post("/api/providers/{name}/use")
def use_provider(name: str, request: Request):
    _this_computer_only(request)
    try:
        providers.use(name)
    except providers.SetupError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.delete("/api/providers/{name}")
def remove_provider(name: str, request: Request):
    _this_computer_only(request)
    if name not in providers.NAMES:
        raise HTTPException(404, "Unknown provider.")
    providers.remove(name)
    return {"ok": True}


class ProjectName(BaseModel):
    name: str


@app.get("/api/projects")
def list_projects():
    return projects.all_projects()


# Rename and delete only from this computer: `stpablo serve --lan` has no sign-in yet (accounts: week 10).
@app.patch("/api/projects/{slug}")
def rename_project(slug: str, body: ProjectName, request: Request):
    _this_computer_only(request)
    try:
        return projects.rename(slug, body.name)
    except projects.ProjectError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{slug}")
def delete_project(slug: str, request: Request):
    _this_computer_only(request)
    try:
        projects.delete(slug)
    except projects.ProjectError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


def reply(text: str, mode: str) -> list[dict]:
    """One message answered by the shared engine, without a conversation around it."""
    return list(conversation.handle(text, Session(mode=mode, name="Saint Pablo")))


@app.websocket("/ws")
async def chat(ws: WebSocket):
    """One conversation per browser tab: the engine remembers earlier messages, and each tab keeps its own mode (spec 5.3)."""
    await ws.accept()
    session = Session(name="Saint Pablo", ai=make_ai(settings.load()),
                      local=_local_problem(ws) is None)   # others may not scan this computer's folders
    try:
        while True:
            data = await ws.receive_json()
            text = str(data.get("text", ""))[:MAX_MESSAGE]
            # Buttons on the page (New project, a project in the list, Close) send these instead of a sentence.
            if "new" in data:
                text = f"new project {str(data['new'])[:projects.MAX_NAME]}"
            elif "open" in data:
                text = f"open project {data['open']}" if data["open"] else "close project"
            session.mode = data.get("mode") if data.get("mode") in MODES else "auto"
            session.ai = make_ai(settings.load())   # picks up a provider added in the form meanwhile
            # The provider answers piece by piece over the network: run it off the event loop.
            async for event in iterate_in_threadpool(conversation.handle(text, session)):
                await ws.send_json(event)
    except WebSocketDisconnect:
        pass

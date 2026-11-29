"""Command line (spec 3.1, 3.3, 5.3): `stpablo` opens the conversation, `stpablo mode` shows or sets the mode,
`stpablo serve` starts web mode. Messages go to the same engine as the web page (stpablo.core.conversation)."""
import socket
try:
    import readline  # noqa: F401  (up-arrow history and line editing at the st.pablo > prompt; not on Windows)
except ImportError:
    pass
from pathlib import Path
from typing import Optional

import httpx
import typer
import uvicorn
from rich.console import Console
from rich.markup import escape

from stpablo import __version__
from stpablo.core import conversation, env_scan, keys, local, projects, providers, settings
from stpablo.core.ai import AIError
from stpablo.core.ai import from_settings as make_ai
from stpablo.core.conversation import MODES, Session

app = typer.Typer(add_completion=False, help="St.Pablo: build software from plain sentences.")
key_app = typer.Typer(help="Your AI provider keys (kept in the system's password store).", invoke_without_command=True)
app.add_typer(key_app, name="key")
project_app = typer.Typer(help="Your projects: each keeps its conversation and memory.", invoke_without_command=True)
app.add_typer(project_app, name="project")
model_app = typer.Typer(help="The local model for offline mode (Ollama on this computer).", invoke_without_command=True)
app.add_typer(model_app, name="model")
NAMES = providers.NAMES
console = Console(highlight=False)

LOGO = r"""
  ███████╗████████╗   ██████╗  █████╗ ██████╗ ██╗      ██████╗
  ██╔════╝╚══██╔══╝   ██╔══██╗██╔══██╗██╔══██╗██║     ██╔═══██╗
  ███████╗   ██║      ██████╔╝███████║██████╔╝██║     ██║   ██║
  ╚════██║   ██║      ██╔═══╝ ██╔══██║██╔══██╗██║     ██║   ██║
  ███████║   ██║   ██╗██║     ██║  ██║██████╔╝███████╗╚██████╔╝
  ╚══════╝   ╚═╝   ╚═╝╚═╝     ╚═╝  ╚═╝╚═════╝ ╚══════╝ ╚═════╝"""
STYLE = {"thinking": "yellow", "asking": "cyan", "done": "green", "error": "red", "idle": "bold"}
EXIT = {"exit", "quit", "bye"}


def progress_line(percent: int, width: int = 10) -> str:
    """The build progress bar of spec 3.3, e.g. "[######----]  60%"."""
    percent = max(0, min(100, percent))
    filled = round(percent * width / 100)
    return f"[{'#' * filled}{'-' * (width - filled)}] {percent:>3}%"


def show(event: dict, state: dict) -> None:
    """Print one engine event. Answer pieces are printed on one line as they arrive (state["open"] = mid-answer)."""
    if event["type"] == "delta":
        if not state.get("open"):
            console.print("  ", end="")
            state["open"] = True
        console.print(event["text"], end="", markup=False, soft_wrap=True)
        return
    if state.pop("open", False):
        console.print()
    if event["type"] == "status":
        console.print(f"  [{STYLE.get(event['state'], 'bold')}]{escape(event['text'])}[/]")
    elif event["type"] == "message":
        console.print("  " + escape(event["text"]).replace("\n", "\n  "), soft_wrap=True)
    elif event["type"] == "history" and event["messages"]:
        console.print(f"  [dim]{len(event['messages'])} earlier messages. The last one:[/]")
        console.print(f"  [dim]{escape(event['messages'][-1]['text'][:400])}[/]")
    elif event["type"] == "progress":
        console.print(f"  [yellow]St.Pablo is working on {escape(event['file'])}...[/] [dim]({event['n']}/{event['total']})[/]")
    elif event["type"] == "questions":
        for n, q in enumerate(event["items"], 1):
            options = f"  [dim]({escape(' / '.join(q['options']))})[/]" if q["options"] else ""
            console.print(f"  {n}. {escape(q['text'])}{options}")


def prompt(session: Session) -> str:
    project = escape(f" [{session.project['slug']}]") if session.project else ""   # [..] would be read as a style tag
    return f"st.pablo{project} ({session.mode}) > "


def conversation_loop() -> None:
    """The launch screen (spec 3.3), then the st.pablo > prompt until the user types exit or presses Ctrl+D."""
    saved = settings.load()
    session = Session(mode=saved.mode, ai=local.router(saved))
    reopen = projects.find(saved.project) if saved.project else None
    console.print(f"[bold yellow]{LOGO}[/]\n")
    provider = f" ({saved.provider.capitalize()})" if session.ai.online and saved.provider else ""
    console.print(f"  v{__version__}  |  Mode: {session.mode.capitalize()}{provider}  |  Project: {reopen['name'] if reopen else 'none'}\n")
    console.print("  St.Pablo is scanning your environment...")
    console.print(f"  {env_scan.summary(env_scan.scan())}\n")
    if reopen:
        for event in conversation.open_project(session, reopen):
            show(event, {})
        console.print(f"  [bold]St.Pablo is ready. Continuing {escape(reopen['name'])}.[/]\n")
    else:
        console.print("  [bold]St.Pablo is ready. What would you like to build?[/]")
        console.print("  [dim]To keep your work between sessions, start with: new project <name>[/]\n")
    if session.mode == "offline":
        conversation.warm(session)   # loads the local model and its instructions while the user types
    while True:
        try:
            text = console.input(prompt(session))
        except (EOFError, KeyboardInterrupt):
            break
        if text.strip().lower() in EXIT:
            break
        state: dict = {}
        for event in conversation.handle(text, session):
            show(event, state)
        project = session.project["slug"] if session.project else None
        if (session.mode, project) != (saved.mode, saved.project):  # "go offline" or "open project X" is kept for next time
            saved.mode, saved.project = session.mode, project
            settings.save(saved)
        console.print()
    console.print("  St.Pablo has finished. Goodbye.")


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context):
    """With no command: open the conversation."""
    if ctx.invoked_subcommand is None:
        conversation_loop()


@app.command()
def mode(new: Optional[str] = typer.Argument(None, help="online, offline or auto")):
    """Show the current mode, or set it (spec 5.3)."""
    s = settings.load()
    if new is None:
        console.print(f"  St.Pablo is in {s.mode} mode.")
        return
    if new not in MODES:
        console.print(f"  [red]St.Pablo hit a problem: \"{new}\" is not a mode. Use online, offline or auto.[/]")
        raise typer.Exit(1)
    s.mode = new
    settings.save(s)
    console.print("  St.Pablo is now offline. Switching to local model." if new == "offline" else f"  St.Pablo is now in {new} mode.")


def _project_error(e: Exception):
    console.print(f"  [red]St.Pablo hit a problem: {e}[/]")
    raise typer.Exit(1)


@project_app.callback()
def project_list(ctx: typer.Context):
    """List your projects, most recent first."""
    if ctx.invoked_subcommand:
        return
    rows = projects.all_projects()
    if not rows:
        console.print("  No projects yet. Create one with: stpablo project new <name>")
    current = settings.load().project
    for p in rows:
        mark = "  (open)" if p["slug"] == current else ""
        console.print(f"  {escape(p['name']):<30} last used {p['updated'][:10]}{mark}")


@project_app.command("new")
def project_new(name: list[str] = typer.Argument(..., help="The project's name, e.g. wallpaper app")):
    """Create a project and open it."""
    try:
        p = projects.create(" ".join(name))
    except projects.ProjectError as e:
        _project_error(e)
    _set_open(p["slug"])
    console.print(f"  [green]St.Pablo created {escape(p['name'])}. Run stpablo to start working on it.[/]")


@project_app.command("open")
def project_open(name: list[str] = typer.Argument(...)):
    """Make a project the one St.Pablo opens at start."""
    p = projects.find(" ".join(name))
    if not p:
        _project_error(f'there is no project called "{" ".join(name)}". See them with: stpablo project')
    _set_open(p["slug"])
    console.print(f"  St.Pablo will open {escape(p['name'])}. Run stpablo to continue.")


@project_app.command("close")
def project_close():
    """Start St.Pablo without a project."""
    _set_open(None)
    console.print("  St.Pablo will start without a project.")


@project_app.command("rename")
def project_rename(old: str, new: str):
    """Rename a project (use quotes for names with spaces)."""
    try:
        p = projects.rename(old, new)
    except projects.ProjectError as e:
        _project_error(e)
    if settings.load().project == projects.slugify(old):
        _set_open(p["slug"])
    console.print(f"  St.Pablo renamed it to {escape(p['name'])}.")


@project_app.command("delete")
def project_delete(name: list[str] = typer.Argument(...), yes: bool = typer.Option(False, "--yes", help="Do not ask first.")):
    """Delete a project's conversation and memory (asks first)."""
    p = projects.find(" ".join(name))
    if not p:
        _project_error(f'there is no project called "{" ".join(name)}".')
    if not yes and not typer.confirm(f"  Delete {escape(p['name'])}, its conversation and its memory? This cannot be undone"):
        console.print("  Nothing was deleted.")
        raise typer.Exit()
    projects.delete(p["slug"])
    if settings.load().project == p["slug"]:
        _set_open(None)
    console.print(f"  St.Pablo deleted {escape(p['name'])}.")


def _set_open(slug):
    s = settings.load()
    s.project = slug
    settings.save(s)


@key_app.callback()
def key_list(ctx: typer.Context):
    """Show which providers have a key (never the keys themselves)."""
    if ctx.invoked_subcommand:
        return
    rows = providers.listing()
    for p in rows:
        state = "key saved" if p["has_key"] else "no key"
        used = "  (in use)" if p["in_use"] and p["has_key"] else ""
        console.print(f"  {p['name']:<11}{state:<11}{p['price']:<28}{used}")
    if not any(p["has_key"] for p in rows):
        console.print("\n  Add one, step by step, with: stpablo key add")


def _report(name: str) -> None:
    console.print(f"  St.Pablo is testing {name}...")
    problem = providers.test(name)
    if problem:
        console.print(f"  [red]St.Pablo hit a problem: {problem}[/]")
        raise typer.Exit(1)
    console.print(f"  [green]{name} works. St.Pablo will use it.[/]")


def _save(name, key, model=None, url=None, account=None) -> None:
    try:
        providers.add(name, key, model, url, account)
    except providers.SetupError as e:
        console.print(f"  [red]St.Pablo hit a problem: {e}[/]")
        raise typer.Exit(1)
    console.print(f"  [green]St.Pablo saved your {name} key in the system's password store.[/]")


@key_app.command("add")
def key_add():
    """Add a provider step by step: choose, get a key, paste it, test it."""
    rows = providers.listing()
    console.print("\n  [bold]Step 1. Choose a provider[/]")
    for n, p in enumerate(rows, 1):
        console.print(f"  {n}. {p['label']:<28} [dim]{p['price']}[/]")
    choice = typer.prompt("  Number", type=int)
    if not 1 <= choice <= len(rows):
        console.print("  [red]St.Pablo hit a problem: that number is not in the list.[/]")
        raise typer.Exit(1)
    p = rows[choice - 1]
    name, url, model, account = p["name"], None, None, None
    console.print(f"\n  [bold]Step 2. Get a key from {p['label']}[/]")
    if p["signup"]:
        console.print(f"  Open {p['signup']} , sign in, create a key and copy it.")
    else:
        url = typer.prompt("  The provider's OpenAI-compatible address (starts with https://)")
        model = typer.prompt("  The model name to use")
    if name == "cloudflare":
        account = typer.prompt("  Your Cloudflare Account ID (dash.cloudflare.com, Overview page, right side)")
    console.print("\n  [bold]Step 3. Paste the key[/] (it will not be shown while you paste)")
    key = typer.prompt("  Key", hide_input=True)
    _save(name, key, model, url, account)
    console.print("\n  [bold]Step 4. Test[/]")
    _report(name)
    console.print("\n  Done. Start St.Pablo with: stpablo   (or the web page: stpablo serve)")


@key_app.command("set")
def key_set(provider: str = typer.Argument(..., help=", ".join(providers.NAMES)),
            model: Optional[str] = typer.Option(None, help="Use this model instead of the provider's default."),
            url: Optional[str] = typer.Option(None, help="custom only: the provider's OpenAI-compatible address."),
            account: Optional[str] = typer.Option(None, help="cloudflare only: your Account ID.")):
    """Save a key (typed, not shown) and use this provider."""
    key = typer.prompt(f"  Paste your {provider} key (it will not be shown)", hide_input=True)
    _save(provider, key, model, url, account)


@key_app.command("use")
def key_use(provider: str):
    """Switch to a provider whose key is already saved."""
    try:
        providers.use(provider)
    except providers.SetupError as e:
        console.print(f"  [red]St.Pablo hit a problem: {e}[/]")
        raise typer.Exit(1)
    console.print(f"  St.Pablo will use {provider}.")


@key_app.command("test")
def key_test(provider: Optional[str] = typer.Argument(None, help="Default: the provider in use.")):
    """Send one tiny message to check that the key works."""
    _report(provider or settings.load().provider or "")


def _label(text: str) -> Optional[str]:
    """'GOOGLE GEMINI' -> gemini, 'CLOUDFLARE_API' -> cloudflare, 'CLOUDFLARE_USERID' -> cloudflare_account."""
    t = text.strip().lower().replace("-", "_").replace(" ", "_")
    if "cloudflare" in t and ("id" in t or "account" in t):
        return "cloudflare_account"
    return next((n for n in NAMES if n in t), None)


@key_app.command("import")
def key_import(file: str = typer.Argument("Keys.txt", help="Lines like: gemini=YOUR_KEY")):
    """Move keys from a text file into the password store, then wipe and delete the file."""
    from pathlib import Path
    path = Path(file)
    if not path.is_file():
        console.print(f"  [red]St.Pablo hit a problem: {file} was not found.[/]")
        raise typer.Exit(1)
    s, saved, skipped = settings.load(), [], []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, key = line.replace(":", "=", 1).partition("=")
        name, key = _label(name), key.strip()
        if not sep or not name or not key:
            skipped.append(str(n))  # line number only: the line may hold a key
            continue
        try:
            keys.save(name, key)
        except keys.NoKeyStore:
            console.print("  [red]St.Pablo hit a problem: no password store is available, so nothing was saved and the file was kept.[/]")
            raise typer.Exit(1)
        saved.append(name)
    if not saved:
        console.print("  [red]St.Pablo found no keys. Write one per line, like: gemini=YOUR_KEY[/]")
        raise typer.Exit(1)
    usable = [n for n in saved if n in NAMES]
    if usable and (not s.provider or keys.get(s.provider) is None):
        s.provider = usable[0]
        settings.save(s)
    console.print(f"  [green]St.Pablo saved {', '.join(saved)} in the system's password store.[/]")
    if "cloudflare" in saved and "cloudflare_account" not in saved and not keys.get("cloudflare_account"):
        console.print("  [yellow]Cloudflare also needs your account ID: add a line cloudflare_account=... and import again.[/]")
    if skipped:  # keep the file so no key is lost
        console.print(f"  [yellow]Lines not understood: {', '.join(skipped)}. {file} was kept: fix those lines and import again.[/]")
    else:
        path.write_bytes(b"\0" * path.stat().st_size)  # overwrite before deleting
        path.unlink()
        console.print(f"  St.Pablo deleted {file}.")
    console.print(f"  In use: {s.provider}. Change with: stpablo key set <provider>")


@key_app.command("remove")
def key_remove(provider: str):
    """Delete a saved key."""
    providers.remove(provider)
    console.print(f"  St.Pablo removed the {provider} key.")


@model_app.callback()
def model_status(ctx: typer.Context):
    """Show the local model: is Ollama running, which model, is it downloaded."""
    if ctx.invoked_subcommand:
        return
    s = settings.load()
    name = local.chosen(s)
    why = "your choice" if s.local_model else f"recommended for {local.memory_gb():.0f} GB of memory"
    console.print(f"  Local model: [bold]{escape(name)}[/] ({why})")
    if not local.running(s):
        console.print(f"  [yellow]Ollama is not running at {local.url(s)}.[/] {escape(local.INSTALL)}")
        raise typer.Exit(1)
    have = local.installed(s)
    for model in (name, local.EMBED_MODEL):
        ok = model in have or f"{model}:latest" in have
        console.print(f"  {model:<16} {'[green]downloaded[/]' if ok else '[yellow]not downloaded: stpablo model pull[/]'}")
    others = [m for m in have if m.split(":latest")[0] not in (name, local.EMBED_MODEL)]
    if others:
        console.print(f"  Also in Ollama: {escape(', '.join(others))}  (choose one with: stpablo model use <name>)")
    console.print("  Other suggestions: " + ", ".join(f"{n} ({size})" for n, _, size in local.MODELS if n != name))


@model_app.command("pull")
def model_pull(name: Optional[str] = typer.Argument(None, help="A model from ollama.com/library; default: the chosen one.")):
    """Download the local model (and the small search model) with Ollama. Needs the internet once."""
    s = settings.load()
    if s.mode == "offline":   # spec 5.3: manual offline mode makes no internet request at all, downloads included
        console.print("  [yellow]St.Pablo is in offline mode, so it downloads nothing. Run: stpablo mode auto[/]")
        raise typer.Exit(1)
    if not local.running(s):
        console.print(f"  [red]Ollama is not running.[/] {escape(local.INSTALL.split(', then')[0])}")
        raise typer.Exit(1)
    for model in (name or local.chosen(s), local.EMBED_MODEL):
        console.print(f"  [yellow]St.Pablo is downloading {escape(model)}...[/]")
        shown: dict[str, int] = {}   # per part: the highest tenth shown (Ollama's count can step back when it retries)
        try:
            for e in local.pull(s, model):
                part = e.get("digest", "")
                if e.get("total") and (pct := int(e.get("completed", 0) * 100 / e["total"])) // 10 > shown.get(part, -1):
                    shown[part] = pct // 10
                    console.print(f"  {escape(e.get('status', '')[:30]):<30} {progress_line(pct)}")
        except (AIError, httpx.HTTPError) as e:
            console.print(f"  [red]St.Pablo hit a problem: {escape(getattr(e, 'message', str(e)))}[/]")
            raise typer.Exit(1)
        console.print(f"  [green]{escape(model)} is ready.[/]")
    if name:
        s.local_model = name
        settings.save(s)
    console.print("  Offline mode is ready: say \"go offline\", or run: stpablo mode offline")


@model_app.command("use")
def model_use(name: str = typer.Argument(..., help="An Ollama model name, e.g. llama3.2:3b")):
    """Choose the local model St.Pablo uses offline."""
    s = settings.load()
    s.local_model = name.strip()
    settings.save(s)
    console.print(f"  St.Pablo will use {escape(s.local_model)} offline.")
    if local.running(s) and not local.has(s, s.local_model):
        console.print(f"  It is not downloaded yet: stpablo model pull {escape(s.local_model)}")


@app.command()
def undo(list_: bool = typer.Option(False, "--list", help="See all changes St.Pablo has made."),
         setup: Optional[str] = typer.Option(None, "--setup", help="Roll back a whole setup, e.g. lab-results-app."),
         yes: bool = typer.Option(False, "--yes", help="Do not ask before rolling back a whole setup.")):
    """Undo the last change St.Pablo made to your files (spec 4.8)."""
    from stpablo.core import changes
    if list_:
        rows = changes.listing()
        if not rows:
            console.print("  St.Pablo has not changed any files yet.")
        for c in rows:
            console.print(f"  {'[dim]undone[/] ' if c['undone'] else ''}{escape(changes.describe(c))}")
        return
    todo = ([c for c in reversed(changes.listing(setup)) if not c["undone"]] if setup
            else [c] if (c := changes.last()) else [])
    if not todo:
        console.print(f"  Nothing to undo{' for ' + escape(setup) if setup else ''}.")
        raise typer.Exit(1 if setup else 0)
    if setup:
        for c in todo:
            console.print(f"  {escape(changes.describe(c))}")
        if not yes and not typer.confirm(f"  Undo these {len(todo)} changes?", default=False):
            raise typer.Exit(1)
    failed = 0
    for c in todo:
        try:
            console.print(f"  [green]St.Pablo {escape(changes.undo(c))}.[/]")
        except changes.UndoError as e:
            failed += 1
            console.print(f"  [red]St.Pablo did not undo {escape(Path(c['path']).name)}: {escape(str(e))}[/]")
    if setup and any("database" in c["why"].lower() or "migrate" in c["why"].lower() for c in todo):
        console.print("  [yellow]Database changes are not undone by St.Pablo: drop the project's database yourself if you made one.[/]")
    raise typer.Exit(1 if failed else 0)


@app.command()
def scan(folder: str = typer.Argument(..., help="The folder to check, e.g. ~/Downloads/some-repo"),
         offline: bool = typer.Option(False, "--offline", help="Use no tool that asks the internet.")):
    """Safety scan of a folder before you use its code (spec 4.7). Nothing in it is run.
    Exit code: 0 safe, 1 warning, 2 danger."""
    from stpablo.core import scan as safety
    console.print(f"  [yellow]St.Pablo is scanning {escape(folder)}...[/]")
    try:
        report = safety.scan(folder, offline=offline or settings.load().mode == "offline")
    except (NotADirectoryError, OSError) as e:
        console.print(f"  [red]St.Pablo hit a problem: {escape(str(e))}[/]")
        raise typer.Exit(2)
    color = {"Danger": "red", "Warning": "yellow", "Safe": "green"}[report.level]
    for line in report.text().splitlines():
        console.print(f"  [{color}]{escape(line)}[/]" if line == report.verdict() else f"  {escape(line)}")
    raise typer.Exit({"Safe": 0, "Warning": 1, "Danger": 2}[report.level])


@app.command()
def models():
    """List the models your provider offers (choose one with: stpablo key set <provider> --model <name>)."""
    provider = make_ai(settings.load())
    if provider is None:
        console.print("  No AI provider is set up yet. Run: stpablo key set gemini")
        raise typer.Exit(1)
    try:
        names = provider.models()
    except AIError as e:
        console.print(f"  [red]St.Pablo hit a problem: {e.message}[/]")
        raise typer.Exit(1)
    console.print(f"  In use: {provider.model}")
    for n in names:
        console.print(f"  {n}")


def _lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))  # no packet is sent; this only picks the outgoing interface
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


@app.command()
def serve(port: int = 8080, lan: bool = typer.Option(False, help="Let other computers on the network connect.")):
    """Start the web interface."""
    host = "0.0.0.0" if lan else "127.0.0.1"
    shown = _lan_ip() if lan else "127.0.0.1"
    console.print("\n  [bold yellow]St.Pablo[/] is starting...")
    console.print(f"  St.Pablo is running at [bold]http://{shown}:{port}[/]")
    if lan:
        # shortcut: no sign-in yet, anyone on the network can use it; add accounts before sharing (roadmap week 10)
        console.print("  [yellow]LAN access enabled. There is no sign-in yet: share only on a network you trust.[/]")
        console.print(f"  Share this address with your team: {shown}:{port}\n")
    uvicorn.run("stpablo.web.app:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    app()

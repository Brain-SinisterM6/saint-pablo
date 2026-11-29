"""Repository safety scan (spec 4.7, roadmap week 7). Reads files only: nothing in the scanned folder is ever run,
imported or installed, and symbolic links are never followed.

Three levels: Danger (St.Pablo will not set the code up), Warning (explained; the user decides), Safe.
Outside tools are used when installed (OSV-Scanner, pip-audit, npm audit, Semgrep, Gitleaks, ClamAV); the ones
that ask the internet are skipped in offline mode. No scan can prove code is safe: the report says so."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DANGER, WARNING = "Danger", "Warning"
MAX_FILES = 50_000
MAX_READ = 2_000_000        # bytes of one file searched for patterns
TOOL_TIMEOUT = 300
HONEST = "No scan can prove that code is safe. St.Pablo reduces the risk; it does not remove it."
CODE = {".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd", ".php",
        ".rb", ".pl", ".java", ".kt", ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".lua", ".vbs", ".json",
        ".toml", ".cfg", ".yml", ".yaml", ".gradle", ".kts", ".html", ".htm", ""}
NOT_EXECUTABLE = {".txt", ".md", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".json", ".py", ".js", ".css", ".html",
                  ".csv", ".pdf", ".ico", ".xml", ".yml", ".yaml", ".toml", ".ini", ".cfg"}
# Files whose long encoded strings are normal (images, lock files, source maps, minified bundles).
ENCODED_OK = {".svg", ".map", ".lock", ".pem", ".crt", ".ipynb", ".min.js", ".min.css"}
SKIP_DIRS = {"__pycache__"}
ENV_DIRS = {"node_modules", "site-packages"}   # installed dependencies; also any folder holding pyvenv.cfg
MAX_SHOWN = 60   # findings listed in the report; the counts include all of them
THEFT = "reads SSH keys, saved passwords, browser data or crypto wallets"
NETWORK = re.compile(r"\b(?:requests\.|urllib|http\.client|socket\.|fetch\(|axios|XMLHttpRequest|smtplib|ftplib|WebClient|"
                     r"Invoke-WebRequest|curl|wget|https?://)")

# (level, what it means in plain words, pattern). Searched in code and script files.
RULES = [
    (DANGER, "downloads code from the internet and runs it",
     re.compile(r"\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b|\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?python|"
                r"\b(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n]*\|\s*(?:iex|Invoke-Expression)\b|"
                r"DownloadString\s*\([^)]*\)\s*\)?\s*\|?\s*(?:iex|Invoke-Expression)", re.I)),
    (DANGER, "decodes hidden code and runs it",
     re.compile(r"\b(?:eval|exec|Function)\s*\(\s*(?:atob|Buffer\.from|base64\.b64decode|codecs\.decode|bytes\.fromhex|"
                r"zlib\.decompress|marshal\.loads|__import__\(\s*['\"](?:base64|zlib|marshal|codecs)['\"]\))")),
    (DANGER, THEFT,   # Danger only with network code in the same file (read, then send); else a Warning
     re.compile(r"\.ssh/id_(?:rsa|ed25519|ecdsa|dsa)\b|\bLogin Data\b|\blogins\.json\b|\bkey4\.db\b|\bwallet\.dat\b|"
                r"nkbihfbeogaeaoehlefnkodbefgpgknn|\bExodus[/\\]|\.electrum[/\\]|google-chrome[/\\]Default|"
                r"Chrome[/\\]User Data|/etc/shadow\b|\.aws/credentials\b|login\.keychain")),
    (WARNING, "sends data to a chat webhook (a common way to steal data)",
     re.compile(r"discord(?:app)?\.com/api/webhooks/|api\.telegram\.org/bot", re.I)),
    (WARNING, "is packed (hidden) JavaScript", re.compile(r"eval\(function\(p,a,c,k,e,[rd]\)")),
    (WARNING, "contacts a server by its bare IP address",
     re.compile(r"\b(?:https?|wss?|tcp)://(?!127\.|0\.0\.0\.0|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)\d{1,3}(?:\.\d{1,3}){3}\b")),
    (WARNING, "has a long encoded string (it may hide code)", re.compile(r"[A-Za-z0-9+/]{400,}={0,2}|(?:\\x[0-9a-fA-F]{2}){80,}")),
]
# Accidentally committed secrets: shown masked, never in full.
SECRETS = re.compile(r"\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:RSA |EC |OPENSSH |DSA |)PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{36}\b|"
                     r"\bAIza[0-9A-Za-z_-]{35}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}")
INSTALL_HOOKS = ("preinstall", "install", "postinstall", "prepare", "prepublish")
GIT_CONFIG = re.compile(r"^\s*(fsmonitor|hookspath|sshcommand|pager|editor|askpass)\s*=", re.I | re.M)
BINARY_MAGIC = {b"\x7fELF": "a Linux program", b"MZ": "a Windows program", b"\xcf\xfa\xed\xfe": "a macOS program",
                b"\xfe\xed\xfa\xcf": "a macOS program", b"\xca\xfe\xba\xbe": "compiled Java or a macOS program"}

# Well-known packages: a name one letter away from one of these is probably a typo-squat.
POPULAR = {
    "pypi": """requests urllib3 numpy pandas django flask fastapi pydantic boto3 botocore setuptools wheel six
        python-dateutil pyyaml cryptography jinja2 click pillow matplotlib scipy pytest sqlalchemy beautifulsoup4
        selenium colorama jellyfish attrs certifi idna charset-normalizer packaging tqdm rich httpx aiohttp scrapy
        tensorflow torch scikit-learn openai anthropic paramiko psycopg2 pymysql redis celery gunicorn uvicorn""".split(),
    "npm": """react react-dom express lodash axios moment chalk commander debug request webpack typescript vue next
        jquery cross-env dotenv uuid yargs eslint prettier mongoose mysql mysql2 nodemailer socket.io body-parser
        cors jsonwebtoken bcrypt electron vite jest mocha redis sqlite3 sass node-sass discord.js
        colors coffee-script babel-cli http-proxy""".split(),
}
# Packages published only to attack (well documented incidents). Their names are never safe.
MALICIOUS = {
    "pypi": {"jeilyfish", "python3-dateutil", "colourama", "urlib3", "acqusition", "setup-tools", "django-server"},
    "npm": {"crossenv", "cross-env.js", "d3.js", "fabric-js", "ffmepg", "gruntcli", "http-proxy.js", "jquery.js",
            "mongose", "mssql-node", "mssql.js", "mysqljs", "nodecaffe", "nodefabric", "nodeffmpeg", "nodemailer-js",
            "nodemailer.js", "nodemssql", "noderequest", "nodesass", "nodesqlite", "shadowsock", "sqlite.js", "sqliter"},
}


@dataclass
class Finding:
    level: str
    path: str
    what: str
    line: int = 0
    snippet: str = ""

    def text(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{self.level:<8} {where}: {self.what}" + (f"\n         {self.snippet}" if self.snippet else "")


@dataclass
class Report:
    folder: Path
    files: int = 0
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def level(self) -> str:
        levels = {f.level for f in self.findings}
        return DANGER if DANGER in levels else WARNING if WARNING in levels else "Safe"

    def count(self, level: str) -> int:
        return sum(f.level == level for f in self.findings)

    def text(self) -> str:
        flagged = len({f.path for f in self.findings})
        first = {lvl: next((f for f in self.findings if f.level == lvl), None) for lvl in (WARNING, DANGER)}
        lines = [f"St.Pablo safety scan: {self.folder.resolve().name}",
                 f"Safe:     {(safe := max(self.files - flagged, 0))} file{'' if safe == 1 else 's'}"]
        for lvl in (WARNING, DANGER):
            n = self.count(lvl)
            lines.append(f"{lvl + ':':<9} {n}" + (f"  ({first[lvl].what}{'' if n == 1 else ', and more below'})" if n else ""))
        if self.findings:
            ordered = sorted(self.findings, key=lambda f: (f.level != DANGER, f.path, f.line))
            lines += ["", *(f.text() for f in ordered[:MAX_SHOWN])]
            if len(ordered) > MAX_SHOWN:
                lines.append(f"... and {len(ordered) - MAX_SHOWN} more (all of them Warnings or Dangers counted above).")
        lines += ["", *self.notes, self.verdict(), HONEST]
        return "\n".join(lines)

    def verdict(self) -> str:
        if self.level == DANGER:
            return "St.Pablo will not set this code up. Do not run it, and do not open it in an editor that runs tasks."
        if self.level == WARNING:
            return "Read the warnings above. Only use this code if you understand and accept them."
        return "St.Pablo found nothing worrying."


def _snippet(line: str, secret: bool = False) -> str:
    line = line.strip()
    if secret:
        line = SECRETS.sub(lambda m: m.group(0)[:4] + "*" * 8, line)
    return line[:120] + ("..." if len(line) > 120 else "")


def _walk(folder: Path, report: Report):
    """Every file (as a relative path), never following links. Git's own folder is checked separately."""
    root = folder.resolve()
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        rel_dir = Path(dirpath).relative_to(folder)
        if rel_dir == Path(".git") or (rel_dir.parts and rel_dir.parts[0] == ".git"):
            dirnames[:] = []
            continue
        for d in list(dirnames):
            p = Path(dirpath) / d
            if p.is_symlink():
                dirnames.remove(d)
                _link(p, root, folder, report)
            elif d in SKIP_DIRS:
                dirnames.remove(d)
            elif d in ENV_DIRS or (p / "pyvenv.cfg").is_file():
                # shortcut: not read line by line (thousands of third-party files); ClamAV, when installed, still scans it
                dirnames.remove(d)
                report.findings.append(Finding(WARNING, str(p.relative_to(folder)), (
                    "is an installed environment St.Pablo does not read line by line. A shared project should not "
                    "include one: delete it and install the dependencies from the project's list instead")))
        for name in filenames:
            p = Path(dirpath) / name
            if p.is_symlink():
                _link(p, root, folder, report)
                continue
            report.files += 1
            if report.files > MAX_FILES:
                report.notes.append(f"The folder has more than {MAX_FILES} files; St.Pablo stopped reading there.")
                return
            yield p


def _link(p: Path, root: Path, folder: Path, report: Report) -> None:
    target = Path(os.path.normpath(p.parent / os.readlink(p)))
    if not (target if target.is_absolute() else (p.parent / target)).resolve().is_relative_to(root):
        report.findings.append(Finding(WARNING, str(p.relative_to(folder)), f"is a link to {target}, outside the folder"))


def _check_file(p: Path, rel: str, report: Report) -> None:
    try:
        with p.open("rb") as f:
            data = f.read(MAX_READ)
    except OSError:
        return
    head = data[:4]
    for magic, kind in BINARY_MAGIC.items():
        if head.startswith(magic) and len(data) > 1024:
            ext = p.suffix.lower()
            if ext in NOT_EXECUTABLE:
                report.findings.append(Finding(DANGER, rel, f"is {kind} disguised as a {ext} file"))
            else:
                report.findings.append(Finding(WARNING, rel, f"is {kind} inside a source code project; St.Pablo cannot read what it does"))
            return
    if b"\0" in data[:8192]:
        return   # other binary files (images, fonts): nothing to read
    text = data.decode("utf-8", errors="replace")
    name = p.name.lower()
    is_code = p.suffix.lower() in CODE or name in ("makefile", "dockerfile")
    if is_code:
        encoded_ok = any(name.endswith(e) for e in ENCODED_OK) or name in ("package-lock.json", "yarn.lock")
        for level, what, rx in RULES:
            if encoded_ok and what.startswith("has a long encoded"):
                continue
            if m := rx.search(text):
                n = text.count("\n", 0, m.start()) + 1
                if what == THEFT and not NETWORK.search(text):
                    level, what = WARNING, "mentions where SSH keys, passwords, browser data or wallets are kept"
                report.findings.append(Finding(level, rel, what, n, _snippet(text.splitlines()[n - 1] if text else "")))
    if m := SECRETS.search(text):
        n = text.count("\n", 0, m.start()) + 1
        report.findings.append(Finding(WARNING, rel, "contains what looks like a secret key or password (it should not be shared)",
                                       n, _snippet(text.splitlines()[n - 1], secret=True)))
    if name == "package.json":
        _package_json(text, rel, report)
    elif name == "setup.py" and re.search(r"\bcmdclass\b|\bos\.system\b|\bsubprocess\b|\burllib\b|\brequests\.", text):
        report.findings.append(Finding(WARNING, rel, "runs its own code when the package is installed (setup.py)"))
    elif rel.replace("\\", "/") == ".vscode/tasks.json" and re.search(r'"runOn"\s*:\s*"folderOpen"', text):
        report.findings.append(Finding(WARNING, rel, "runs a task as soon as the folder is opened in VS Code"))


def _package_json(text: str, rel: str, report: Report) -> None:
    try:
        data = json.loads(text)
    except ValueError:
        return
    scripts = data.get("scripts") if isinstance(data, dict) else None
    for hook in INSTALL_HOOKS:
        if isinstance(scripts, dict) and isinstance(scripts.get(hook), str):
            report.findings.append(Finding(WARNING, rel, f"runs a command automatically on npm install ({hook})",
                                           snippet=_snippet(scripts[hook])))


def _git(folder: Path, report: Report) -> None:
    """A received folder's .git can run commands as soon as git is used in it (fsmonitor, hooks)."""
    git = folder / ".git"
    if not git.is_dir() or git.is_symlink():
        return
    config = git / "config"
    if config.is_file() and not config.is_symlink() and (m := GIT_CONFIG.search(config.read_text(errors="replace"))):
        report.findings.append(Finding(DANGER, ".git/config", f"sets {m.group(1)}, which runs a command when you use git in this folder"))
    hooks = git / "hooks"
    if hooks.is_dir():
        active = sorted(h.name for h in hooks.iterdir() if h.is_file() and not h.name.endswith(".sample"))
        if active:
            report.findings.append(Finding(WARNING, ".git/hooks", f"has git hooks that run when you commit or check out: {', '.join(active)}"))


# ---- Dependencies: typo-squats and known malicious names ----

def _norm(name: str, eco: str) -> str:
    return re.sub(r"[-_.]+", "-", name.lower()) if eco == "pypi" else name.lower()


def _one_away(a: str, b: str) -> bool:
    """One letter added, removed, changed, or two neighbours swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def check_name(name: str, eco: str) -> tuple[str, str] | None:
    n = _norm(name, eco)
    if n in MALICIOUS[eco]:
        return DANGER, f"depends on {name}, a package known to be malicious"
    popular = [_norm(p, eco) for p in POPULAR[eco]]
    if n not in popular and len(n) >= 5 and (twin := next((p for p in popular if _one_away(n, p)), None)):
        return WARNING, f"depends on {name}, one letter away from the popular {twin} (a typo, or a fake package)"
    return None


def _read(p: Path) -> str:
    """A file's text, or "" for a link (it could point outside the folder) or a missing file."""
    return "" if p.is_symlink() or not p.is_file() else p.read_text(errors="replace")


def dependencies(folder: Path) -> list[tuple[str, str, str, str]]:
    """(file, ecosystem, name, pinned version or "") from requirements*.txt, pyproject.toml and package.json."""
    found = []
    for req in sorted(folder.glob("requirements*.txt")):
        for line in _read(req).splitlines():
            if m := re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:==\s*([^\s;#,]+))?", line):
                found.append((req.name, "pypi", m.group(1), m.group(2) or ""))
    if text := _read(folder / "pyproject.toml"):
        try:
            project = tomllib.loads(text).get("project", {})
        except tomllib.TOMLDecodeError:
            project = {}
        specs = list(project.get("dependencies", [])) + [d for ds in project.get("optional-dependencies", {}).values() for d in ds]
        found += [("pyproject.toml", "pypi", m.group(1), "") for d in specs if isinstance(d, str) and (m := re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", d))]
    if text := _read(folder / "package.json"):
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        for key in ("dependencies", "devDependencies", "optionalDependencies"):
            found += [("package.json", "npm", n, "") for n in (data.get(key) or {}) if isinstance(data.get(key), dict)]
    return found


# ---- Outside tools (used when installed) ----

def _tool(argv: list[str], cwd: str) -> tuple[int, str] | None:
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=TOOL_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode, r.stdout


def _tools(folder: Path, report: Report, offline: bool) -> None:
    """Each tool runs from an empty temporary folder, never from the scanned one (so its settings files are not read
    where avoidable), and only reads files. Tools that ask the internet are skipped offline."""
    used, skipped = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for name, online, runner in ADAPTERS:
            if not (exe := shutil.which(name)):
                continue
            if online and offline:
                skipped.append(name)
                continue
            try:
                if runner(exe, folder, tmp, report) is not False:
                    used.append(name)
            except (ValueError, KeyError, TypeError, AttributeError):
                report.notes.append(f"{name} answered in a way St.Pablo could not read; its results are not included.")
    if used:
        report.notes.append("Also checked with: " + ", ".join(used) + ".")
    if skipped:
        report.notes.append("Offline mode: not checked with " + ", ".join(skipped) + " (they need the internet).")
    missing = [n for n, _, _ in ADAPTERS if not shutil.which(n) and n != "npm"]
    if missing:
        report.notes.append("Not installed (optional, they find more): " + ", ".join(missing) + ".")


def _osv(exe, folder, tmp, report):
    if not (out := _tool([exe, "scan", "source", "-r", "--format", "json", str(folder)], tmp)) or not out[1].strip():
        return False
    for result in json.loads(out[1]).get("results", []):
        for pkg in result.get("packages", []):
            p, vulns = pkg["package"], pkg.get("vulnerabilities", [])
            if vulns:
                src = Path(result.get("source", {}).get("path", "")).name or "dependencies"
                report.findings.append(Finding(WARNING, src, f"dependency {p['name']} {p.get('version', '')} has "
                                               f"{len(vulns)} known vulnerabilit{'y' if len(vulns) == 1 else 'ies'} "
                                               f"({vulns[0]['id']}); update suggested"))


def _pip_audit(exe, folder, tmp, report):
    # Only pinned name==version lines, copied out: pip-audit then installs nothing and reads no local paths.
    pinned = [(f, n, v) for f, eco, n, v in dependencies(folder) if eco == "pypi" and v]
    if not pinned:
        return False
    req = Path(tmp) / "requirements.txt"
    req.write_text("".join(f"{n}=={v}\n" for _, n, v in pinned))
    if not (out := _tool([exe, "-r", str(req), "--no-deps", "--disable-pip", "--format", "json", "--progress-spinner", "off"], tmp)):
        return False
    for dep in json.loads(out[1] or "{}").get("dependencies", []):
        if vulns := dep.get("vulns"):
            fix = vulns[0].get("fix_versions") or []
            report.findings.append(Finding(WARNING, "requirements", f"dependency {dep['name']} {dep.get('version', '')} has a known "
                                           f"vulnerability ({vulns[0]['id']})" + (f"; update to {fix[0]}" if fix else "")))


def _npm_audit(exe, folder, tmp, report):
    # Lock file copied to the empty folder: npm then reads none of the project's own settings (.npmrc) and runs no script.
    if not _read(folder / "package-lock.json"):
        return False
    for f in ("package.json", "package-lock.json"):
        if (folder / f).is_file() and not (folder / f).is_symlink():
            shutil.copyfile(folder / f, Path(tmp) / f)
    out = _tool([exe, "audit", "--json", "--package-lock-only", "--ignore-scripts"], tmp)
    if not out or not out[1].strip():
        return False
    for name, v in (json.loads(out[1]).get("vulnerabilities") or {}).items():
        fix = " (a fix is available: npm audit fix)" if v.get("fixAvailable") else ""
        report.findings.append(Finding(WARNING, "package-lock.json", f"dependency {name} has a {v.get('severity', 'known')} "
                                       f"vulnerability{fix}"))


def _semgrep(exe, folder, tmp, report):
    out = _tool([exe, "scan", "--config", "p/default", "--json", "--metrics", "off", "--quiet", str(folder)], tmp)
    if not out or not out[1].strip():
        return False
    for r in json.loads(out[1]).get("results", []):
        if r.get("extra", {}).get("severity") == "ERROR":
            report.findings.append(Finding(WARNING, str(Path(r["path"]).resolve().relative_to(folder.resolve())),
                                           r["extra"].get("message", r["check_id"])[:200], r.get("start", {}).get("line", 0)))


def _gitleaks(exe, folder, tmp, report):
    path = Path(tmp) / "gitleaks.json"
    if not _tool([exe, "dir", str(folder), "--report-format", "json", "--report-path", str(path), "--no-banner",
                  "--exit-code", "0", "--redact"], tmp) or not path.exists():
        return False
    seen = {(f.path, f.line) for f in report.findings}
    for leak in json.loads(path.read_text() or "[]"):
        rel = str(Path(leak["File"]).resolve().relative_to(folder.resolve()))
        if (rel, leak.get("StartLine", 0)) not in seen:
            report.findings.append(Finding(WARNING, rel, f"contains a secret ({leak.get('Description') or leak['RuleID']})",
                                           leak.get("StartLine", 0)))


def _clamav(exe, folder, tmp, report):
    out = _tool([exe, "-r", "--infected", "--no-summary", str(folder)], tmp)
    if not out:
        return False
    for line in out[1].splitlines():
        if line.endswith(" FOUND") and ": " in line:
            path, virus = line[:-6].rsplit(": ", 1)
            report.findings.append(Finding(DANGER, str(Path(path).resolve().relative_to(folder.resolve())),
                                           f"is flagged by the ClamAV antivirus as {virus}"))


# (command, needs the internet, adapter)
ADAPTERS = [("osv-scanner", True, _osv), ("pip-audit", True, _pip_audit), ("npm", True, _npm_audit),
            ("semgrep", True, _semgrep), ("gitleaks", False, _gitleaks), ("clamscan", False, _clamav)]


def scan(folder: str | Path, offline: bool = False, tools: bool = True) -> Report:
    folder = Path(folder).expanduser()
    if folder.is_symlink() or not folder.is_dir():
        raise NotADirectoryError(f"{folder} is not a folder St.Pablo can scan.")
    report = Report(folder)
    for p in _walk(folder, report):
        _check_file(p, str(p.relative_to(folder)), report)
    _git(folder, report)
    for file, eco, name, _ in dependencies(folder):
        if hit := check_name(name, eco):
            report.findings.append(Finding(hit[0], file, hit[1]))
    if tools:
        _tools(folder, report, offline)
    return report

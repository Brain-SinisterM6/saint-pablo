"""Environment scan (spec 7.1): which IDEs, languages, package managers and servers are installed.

Only looks things up on PATH and in well-known folders; never installs or changes anything.
"""
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

# (name, category, commands to look for, command that prints the version)
TOOLS = [
    ("Python", "language", ["python3", "python"], ["--version"]),
    ("Java", "language", ["java"], ["-version"]),
    ("Node.js", "language", ["node"], ["--version"]),
    ("PHP", "language", ["php"], ["--version"]),
    ("C++ (g++)", "language", ["g++", "clang++"], ["--version"]),
    ("Go", "language", ["go"], ["version"]),
    ("Rust", "language", ["rustc"], ["--version"]),
    ("pip", "package manager", ["pip3", "pip"], ["--version"]),
    ("npm", "package manager", ["npm"], ["--version"]),
    ("Maven", "package manager", ["mvn"], ["--version"]),
    ("Gradle", "package manager", ["gradle"], ["--version"]),
    ("CMake", "package manager", ["cmake"], ["--version"]),
    ("Yarn", "package manager", ["yarn"], ["--version"]),
    ("pnpm", "package manager", ["pnpm"], ["--version"]),
    ("Composer", "package manager", ["composer"], ["--version"]),
    ("Git", "tool", ["git"], ["--version"]),
    ("Docker", "server", ["docker"], ["--version"]),
    ("MySQL", "server", ["mysql"], ["--version"]),
    ("PostgreSQL", "server", ["psql"], ["--version"]),
    ("Ollama", "server", ["ollama"], ["--version"]),
    ("VS Code", "ide", ["code"], ["--version"]),
    ("IntelliJ IDEA", "ide", ["idea", "idea.sh"], None),
    ("Android Studio", "ide", ["studio", "studio.sh", "android-studio"], None),
    ("Eclipse", "ide", ["eclipse"], None),
]

# Installs that are usually not on PATH.
KNOWN_FOLDERS = {
    "Android Studio": ["/opt/android-studio", "~/android-studio", "/Applications/Android Studio.app",
                       r"C:\Program Files\Android\Android Studio"],
    "XAMPP": ["/opt/lampp", "/Applications/XAMPP", r"C:\xampp"],
}

VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")


def _version(cmd_path: str, args: list[str] | None) -> str | None:
    if not args:
        return None
    try:
        out = subprocess.run([cmd_path, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = out.stdout + out.stderr  # java prints its version to stderr
    # The mysql client prints its own number first ("Ver 15.1 Distrib 10.11.6-MariaDB"); the server's comes after Distrib.
    match = re.search(r"Distrib (\d+\.\d+(?:\.\d+)?)", text) or VERSION_RE.search(text)
    return match.group(1 if match.re.groups else 0) if match else None


def scan() -> dict:
    found = []
    for name, category, commands, version_args in TOOLS:
        path = next((p for c in commands if (p := shutil.which(c))), None)
        if path:
            found.append({"name": name, "category": category, "version": _version(path, version_args)})
    names = {t["name"] for t in found}
    for name, folders in KNOWN_FOLDERS.items():
        if name not in names and any(Path(os.path.expanduser(f)).exists() for f in folders):
            found.append({"name": name, "category": "ide" if name != "XAMPP" else "server", "version": None})
    return {"os": f"{platform.system()} {platform.release()}", "tools": found}


def summary(result: dict) -> str:
    """One line in the style of the launch screen: 'Found: Java 17, Python 3.11, ...'."""
    parts = [f"{t['name']} {t['version']}" if t["version"] else t["name"] for t in result["tools"]]
    return "Found: " + (", ".join(parts) if parts else "no known development tools")

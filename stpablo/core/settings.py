"""The user's settings file, ~/.stpablo/settings.json (STPABLO_HOME overrides the folder, e.g. in tests)."""
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

Mode = Literal["online", "offline", "auto"]


class Settings(BaseModel):
    mode: Mode = "auto"
    provider: str | None = None           # gemini, groq, openai or custom; the key itself is in the keyring (core/keys.py)
    models: dict[str, str] = {}           # a model chosen per provider, else the provider's default (core/ai.py)
    custom_url: str | None = None         # base address of an OpenAI-compatible provider ("custom")
    project: str | None = None            # the project the terminal reopens at start (its slug)
    local_model: str | None = None        # the Ollama model for offline mode; None: the one recommended for this computer
    ollama_url: str | None = None         # Ollama's address; None: http://127.0.0.1:11434 (this computer)


def path() -> Path:
    return Path(os.environ.get("STPABLO_HOME") or Path.home() / ".stpablo") / "settings.json"


def load() -> Settings:
    try:
        return Settings(**json.loads(path().read_text()))
    except (OSError, ValueError, ValidationError):
        return Settings()  # missing or damaged file: defaults, never a crash


def save(s: Settings) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(s.model_dump_json(indent=2))
    tmp.replace(p)  # written whole or not at all

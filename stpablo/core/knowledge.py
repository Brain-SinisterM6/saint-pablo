"""The knowledge base (spec 5.4): the bridge between online and offline sessions.

Three layers in one table: "static" (general notes, no project; filled by `stpablo learn`, week 12), "project"
(decisions from memory.md) and "session" (what was said). Search uses the local embedding model when Ollama runs
(vectors are made the first time a row is searched, then kept), and simple word matching when it does not, so it
works in every mode. Nothing here uses the internet: Ollama is on this computer."""
import math
import re
from array import array

from stpablo.core import projects

CHUNK = 800          # characters per stored piece
BATCH = 64           # rows given vectors per search (the rest get theirs on later searches)
MIN_SCORE = 0.35     # vector similarity below this is not "relevant"
RECENT = 20          # the newest session rows are already in the conversation the AI sees: not repeated
WORD = re.compile(r"[a-z0-9_]{3,}")


def _table(db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS knowledge (
        id INTEGER PRIMARY KEY, project TEXT, layer TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
        at TEXT NOT NULL, vector BLOB)""")


def add(project: str | None, layer: str, text: str, source: str) -> None:
    text = text.strip()
    if not text:
        return
    with projects._db() as db:
        _table(db)
        for i in range(0, len(text), CHUNK):
            db.execute("INSERT INTO knowledge (project, layer, text, source, at) VALUES (?, ?, ?, ?, ?)",
                       (project, layer, text[i:i + CHUNK], source, projects._now()))


def _rows(project: str) -> list[dict]:
    with projects._db() as db:
        _table(db)
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM knowledge WHERE project = ? OR project IS NULL ORDER BY id", (project,))]
    recent = {r["id"] for r in [r for r in rows if r["layer"] == "session"][-RECENT:]}
    return [r for r in rows if r["id"] not in recent]


def _cosine(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def _words(text: str) -> set[str]:
    return set(WORD.findall(text.lower()))


def search(project: str, query: str, k: int = 4) -> list[str]:
    """The k pieces most related to the query, best first, each labelled with its layer."""
    rows = _rows(project)
    if not rows or not query.strip():
        return []
    scored = _by_vectors(rows, query) if _local_ready() else None
    if scored is None:   # no local model: words in common
        q = _words(query)
        scored = [(len(q & _words(r["text"])) / math.sqrt(len(_words(r["text"])) + 1), r) for r in rows]
        scored = [(sc, r) for sc, r in scored if sc > 0.25]
    best = sorted(scored, key=lambda x: -x[0])[:k]
    return [f"[{r['layer']}, {r['source']}] {r['text']}" for _, r in best]


def _local_ready() -> bool:
    from stpablo.core import local, settings
    return local.running(settings.load())


def _by_vectors(rows: list[dict], query: str):
    """Similarity to the query, giving vectors to rows that have none yet; None when the embedding model fails."""
    from stpablo.core import local, settings
    from stpablo.core.ai import AIError
    s = settings.load()
    missing = [r for r in rows if r["vector"] is None][:BATCH]
    try:
        if missing:
            vectors = local.embed(s, [r["text"] for r in missing])
            with projects._db() as db:
                for r, v in zip(missing, vectors):
                    r["vector"] = array("f", v).tobytes()
                    db.execute("UPDATE knowledge SET vector = ? WHERE id = ?", (r["vector"], r["id"]))
        q = local.embed(s, [query])[0]
    except (AIError, OSError, KeyError, ValueError):
        return None
    out = []
    for r in rows:
        if r["vector"] is not None:
            v = array("f")
            v.frombytes(r["vector"])
            if (score := _cosine(q, v)) >= MIN_SCORE:
                out.append((score, r))
    return out

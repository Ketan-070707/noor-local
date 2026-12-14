"""Recherche dans les fichiers de Ketan par le SENS (pas seulement le nom).

Les documents des dossiers autorises (Documents, Bureau, Telechargements...) sont decoupes en passages,
transformes en vecteurs (embeddings OpenAI, 256 dimensions : rapide et ~0,02 $ par million de jetons)
et ranges dans la base locale. Une question est comparee a tous les passages (similarite cosinus).
L'index se met a jour en arriere-plan, seulement pour les fichiers nouveaux ou modifies.
Rien n'est envoye a OpenAI d'autre que le texte des passages a indexer et la question.
"""
from __future__ import annotations

import array
import math
import operator
import os
import threading
import time
from pathlib import Path

EMBED_MODEL = "text-embedding-3-small"
DIMS = 256
EMBED_USD_PER_1M = 0.02
EXTS = {".pdf", ".docx", ".txt", ".md", ".pptx", ".py", ".tex", ".csv", ".rtf", ".json", ".m", ".lua", ".luau"}
SKIP_DIRS = {"node_modules", ".git", "venv", ".venv", "__pycache__", "site-packages", "NOOR_V4", "AppData",
             "$RECYCLE.BIN", ".cache", "Roblox", "My Games"}
MAX_FILE_MB = 25
MAX_FILES = 4000
CHUNK = 1200
OVERLAP = 150


def chunks_of(text: str, size: int = CHUNK, overlap: int = OVERLAP) -> list[str]:
    text = " ".join((text or "").split())
    if not text:
        return []
    out, i = [], 0
    while i < len(text):
        out.append(text[i:i + size])
        if i + size >= len(text):
            break
        i += size - overlap
    return out[:20]                      # au-dela, le debut du document suffit pour le retrouver


def pack(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def unpack(blob: bytes) -> array.array:
    a = array.array("f")
    a.frombytes(blob)
    return a


def cosine(a, b) -> float:
    dot = sum(map(operator.mul, a, b))
    na = math.sqrt(sum(map(operator.mul, a, a)))
    nb = math.sqrt(sum(map(operator.mul, b, b)))
    return dot / (na * nb) if na and nb else 0.0


def candidate_files(roots: list[Path]) -> dict[str, float]:
    found: dict[str, float] = {}
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            for n in names:
                p = Path(dirpath) / n
                if p.suffix.lower() not in EXTS or n.startswith("~$"):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size > MAX_FILE_MB * 2**20 or st.st_size == 0:
                    continue
                found[str(p)] = st.st_mtime
                if len(found) >= MAX_FILES:
                    return found
    return found


def read_text(p: Path) -> str:
    from noor.tools.files import extract_text  # noqa: PLC0415
    try:
        if p.suffix.lower() in (".pdf", ".docx", ".pptx", ".xlsx"):
            return extract_text(p, 40_000)
        return p.read_text(encoding="utf-8", errors="ignore")[:40_000]
    except Exception:
        return ""


def embed(api_key: str, texts: list[str]) -> tuple[list[list[float]], int]:
    from noor.core.llm import _client, _map_error  # noqa: PLC0415
    try:
        r = _client(api_key).embeddings.create(model=EMBED_MODEL, input=texts, dimensions=DIMS)
    except Exception as exc:
        raise _map_error(exc) from exc
    return [d.embedding for d in r.data], int(getattr(r.usage, "total_tokens", 0) or 0)


INSTANCE = None   # index de l'application (renseigne au demarrage), utilise par l'outil de recherche


class FileIndex:
    """Index incremental, mis a jour dans un thread. Un seul passage a la fois."""

    def __init__(self, store, roots_fn, key_fn, on_usage=None):
        self.store = store
        self.roots_fn = roots_fn
        self.key_fn = key_fn
        self.on_usage = on_usage
        self._lock = threading.Lock()
        self.state = {"running": False, "files": 0, "done": 0, "last": 0.0, "error": ""}

    def update(self, cancel: threading.Event | None = None, budget_files: int = 300) -> dict:
        """Indexe les fichiers nouveaux/modifies (au plus `budget_files` par passage)."""
        if not self._lock.acquire(blocking=False):
            return self.state
        try:
            key = self.key_fn()
            if not key:
                self.state["error"] = "Clé API absente."
                return self.state
            self.state.update(running=True, error="")
            current = candidate_files([Path(r) for r in self.roots_fn()])
            known = self.store.indexed_files()
            gone = [p for p in known if p not in current]
            if gone:
                self.store.forget_files(gone)
            todo = [p for p, m in current.items() if abs(known.get(p, -1) - m) > 1]
            self.state.update(files=len(current), done=len(current) - len(todo))
            for path in todo[:budget_files]:
                if cancel is not None and cancel.is_set():
                    break
                text = read_text(Path(path))
                parts = chunks_of(text)
                if not parts:
                    self.store.replace_file_chunks(path, current[path], [("", pack([0.0] * DIMS))])
                    continue
                name = Path(path).name
                vecs, tokens = embed(key, [f"{name} : {c}" for c in parts])
                if self.on_usage:
                    self.on_usage(EMBED_MODEL, tokens, tokens / 1e6 * EMBED_USD_PER_1M)
                self.store.replace_file_chunks(path, current[path], [(c, pack(v)) for c, v in zip(parts, vecs)])
                self.state["done"] += 1
            self.state["last"] = time.time()
        except Exception as exc:  # reseau, quota... on reessaiera plus tard
            self.state["error"] = getattr(exc, "user_message", "") or type(exc).__name__
        finally:
            self.state["running"] = False
            self._lock.release()
        return self.state

    def search(self, query: str, limit: int = 8) -> list[dict]:
        key = self.key_fn()
        vecs, tokens = embed(key, [query])
        if self.on_usage:
            self.on_usage(EMBED_MODEL, tokens, tokens / 1e6 * EMBED_USD_PER_1M)
        q = array.array("f", vecs[0])
        best: dict[str, tuple[float, int]] = {}
        for row in self.store.chunk_vectors():
            score = cosine(q, unpack(row["vec"]))
            cur = best.get(row["path"])
            if cur is None or score > cur[0]:
                best[row["path"]] = (score, row["id"])
        top = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)[:limit]
        return [{"path": path, "score": sc, "text": self.store.chunk_text(cid)} for path, (sc, cid) in top]


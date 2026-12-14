"""Stockage SQLite : conversations, messages, consommation API.

Regle d'or : un message utilisateur est ecrit ici AVANT tout appel reseau.
Statuts d'un message :
  user      : sent
  assistant : pending -> streaming -> done | stopped | error | interrupted
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 4
DEFAULT_TITLE = "Nouvelle conversation"


@dataclass
class Message:
    id: int
    conv_id: int
    role: str
    content: str
    status: str
    model: str
    error: str
    created_at: float
    steps: str = ""   # JSON : liste des etapes de mission
    files: str = ""   # JSON : liste des fichiers produits
    attachments: str = ""  # JSON : fichiers / images joints par l'utilisateur


@dataclass
class Schedule:
    id: int
    title: str
    prompt: str
    repeat: str        # once | hourly | daily | weekdays | weekly
    time: str          # "HH:MM"
    weekday: int       # 0 = lundi (repeat = weekly)
    date: str          # "YYYY-MM-DD" (repeat = once)
    next_run: float
    last_run: float
    enabled: bool


@dataclass
class Memory:
    id: int
    text: str
    created_at: float
    source: str


@dataclass
class Conversation:
    id: int
    title: str
    created_at: float
    updated_at: float


class Store:
    def __init__(self, path: Path | str):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._migrate()

    # ------------------------------------------------------------------ schema
    def _migrate(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conv_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conv_id, id);
                CREATE TABLE IF NOT EXISTS usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    model TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cost_usd REAL NOT NULL,
                    price_known INTEGER NOT NULL,
                    conv_id INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
                """
            )
            self._db.execute("PRAGMA user_version=1")
            self._db.commit()
            version = 1
        if version < 2:
            self._db.executescript(
                """
                ALTER TABLE messages ADD COLUMN steps TEXT NOT NULL DEFAULT '';
                ALTER TABLE messages ADD COLUMN files TEXT NOT NULL DEFAULT '';
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT ''
                );
                """
            )
            self._db.execute("PRAGMA user_version=2")
            self._db.commit()
            version = 2
        if version < 3:
            self._db.executescript(
                """
                ALTER TABLE messages ADD COLUMN attachments TEXT NOT NULL DEFAULT '';
                CREATE TABLE IF NOT EXISTS schedules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    repeat TEXT NOT NULL,
                    time TEXT NOT NULL DEFAULT '',
                    weekday INTEGER NOT NULL DEFAULT 0,
                    date TEXT NOT NULL DEFAULT '',
                    next_run REAL NOT NULL,
                    last_run REAL NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL
                );
                """
            )
            self._db.execute("PRAGMA user_version=3")
            self._db.commit()
            version = 3
        if version < 4:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS flashcards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    deck TEXT NOT NULL,
                    front TEXT NOT NULL,
                    back TEXT NOT NULL,
                    due REAL NOT NULL,
                    interval_days REAL NOT NULL DEFAULT 0,
                    ease REAL NOT NULL DEFAULT 2.5,
                    reps INTEGER NOT NULL DEFAULT 0,
                    lapses INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cards_due ON flashcards(due);
                CREATE TABLE IF NOT EXISTS file_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    chunk INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    vec BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_path ON file_chunks(path);
                """
            )
            self._db.execute("PRAGMA user_version=4")
            self._db.commit()
            version = 4
        if version < 5:
            # tokens relus depuis le cache d'OpenAI : pour afficher l'economie reelle
            self._db.executescript("ALTER TABLE usage ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0;")
            self._db.execute("PRAGMA user_version=5")
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def integrity_ok(self) -> bool:
        with self._lock:
            return self._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # ----------------------------------------------------------- conversations
    def create_conversation(self, title: str = DEFAULT_TITLE) -> int:
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO conversations(title, created_at, updated_at) VALUES (?,?,?)", (title, now, now)
            )
            self._db.commit()
            return int(cur.lastrowid)

    def conversations(self, search: str = "") -> list[Conversation]:
        with self._lock:
            if search.strip():
                like = f"%{search.strip()}%"
                rows = self._db.execute(
                    """SELECT DISTINCT c.* FROM conversations c
                       LEFT JOIN messages m ON m.conv_id = c.id
                       WHERE c.title LIKE ? OR m.content LIKE ?
                       ORDER BY c.updated_at DESC""",
                    (like, like),
                ).fetchall()
            else:
                rows = self._db.execute("SELECT * FROM conversations ORDER BY updated_at DESC").fetchall()
        return [Conversation(r["id"], r["title"], r["created_at"], r["updated_at"]) for r in rows]

    def conversation(self, conv_id: int) -> Conversation | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        return Conversation(r["id"], r["title"], r["created_at"], r["updated_at"]) if r else None

    def rename_conversation(self, conv_id: int, title: str) -> None:
        with self._lock:
            self._db.execute("UPDATE conversations SET title=? WHERE id=?", (title.strip() or DEFAULT_TITLE, conv_id))
            self._db.commit()

    def delete_conversation(self, conv_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
            self._db.commit()

    def _touch(self, conv_id: int) -> None:
        self._db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (time.time(), conv_id))

    # ---------------------------------------------------------------- messages
    def add_message(self, conv_id: int, role: str, content: str, status: str, model: str = "",
                    attachments: str = "") -> int:
        with self._lock:
            cur = self._db.execute(
                """INSERT INTO messages(conv_id, role, content, status, model, created_at, attachments)
                   VALUES (?,?,?,?,?,?,?)""",
                (conv_id, role, content, status, model, time.time(), attachments),
            )
            self._touch(conv_id)
            self._db.commit()
            return int(cur.lastrowid)

    def update_message(self, msg_id: int, *, content: str | None = None, status: str | None = None,
                       model: str | None = None, error: str | None = None, steps: str | None = None,
                       files: str | None = None) -> None:
        fields, values = [], []
        for name, val in (("content", content), ("status", status), ("model", model), ("error", error),
                          ("steps", steps), ("files", files)):
            if val is not None:
                fields.append(f"{name}=?")
                values.append(val)
        if not fields:
            return
        values.append(msg_id)
        with self._lock:
            self._db.execute(f"UPDATE messages SET {', '.join(fields)} WHERE id=?", values)
            self._db.commit()

    def message(self, msg_id: int) -> Message | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        return self._row_msg(r) if r else None

    def messages(self, conv_id: int) -> list[Message]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM messages WHERE conv_id=? ORDER BY id", (conv_id,)).fetchall()
        return [self._row_msg(r) for r in rows]

    def delete_messages_after(self, conv_id: int, msg_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM messages WHERE conv_id=? AND id>?", (conv_id, msg_id))
            self._db.commit()

    def context_for(self, conv_id: int, before_msg_id: int, max_chars: int) -> list[dict]:
        """Messages a envoyer au modele, du plus ancien au plus recent, tronques par taille."""
        with self._lock:
            rows = self._db.execute(
                """SELECT role, content, status, attachments FROM messages
                   WHERE conv_id=? AND id<? ORDER BY id DESC""",
                (conv_id, before_msg_id),
            ).fetchall()
        picked: list[dict] = []
        total = 0
        for r in rows:
            if r["role"] == "assistant" and (r["status"] not in ("done", "stopped") or not r["content"].strip()):
                continue
            content = r["content"]
            if r["attachments"]:
                try:
                    names = json.loads(r["attachments"])
                except ValueError:
                    names = []
                if names:
                    content += "\n\n[Fichiers joints : " + " ; ".join(names) + "]"
            size = len(content)
            if picked and total + size > max_chars:
                break
            picked.append({"role": r["role"], "content": content})
            total += size
        picked.reverse()
        return picked

    def recover_interrupted(self) -> int:
        """Au demarrage : toute reponse restee en cours est marquee 'interrupted'."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE messages SET status='interrupted' WHERE status IN ('pending','streaming')"
            )
            self._db.commit()
            return cur.rowcount

    @staticmethod
    def _row_msg(r: sqlite3.Row) -> Message:
        keys = r.keys()
        return Message(r["id"], r["conv_id"], r["role"], r["content"], r["status"], r["model"], r["error"],
                       r["created_at"], r["steps"] if "steps" in keys else "", r["files"] if "files" in keys else "",
                       r["attachments"] if "attachments" in keys else "")

    def last_user_message_before(self, conv_id: int, msg_id: int) -> Message | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM messages WHERE conv_id=? AND id<? AND role='user' ORDER BY id DESC "
                                 "LIMIT 1", (conv_id, msg_id)).fetchone()
        return self._row_msg(r) if r else None

    # ------------------------------------------------------ missions programmees
    def add_schedule(self, title: str, prompt: str, repeat: str, time_: str, weekday: int, date: str,
                     next_run: float) -> int:
        with self._lock:
            cur = self._db.execute(
                """INSERT INTO schedules(title, prompt, repeat, time, weekday, date, next_run, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (title, prompt, repeat, time_, weekday, date, next_run, time.time()))
            self._db.commit()
            return int(cur.lastrowid)

    def schedules(self) -> list[Schedule]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM schedules ORDER BY next_run").fetchall()
        return [Schedule(r["id"], r["title"], r["prompt"], r["repeat"], r["time"], r["weekday"], r["date"],
                         r["next_run"], r["last_run"], bool(r["enabled"])) for r in rows]

    def update_schedule(self, sched_id: int, **fields) -> None:
        allowed = {"next_run", "last_run", "enabled", "title", "prompt"}
        items = [(k, v) for k, v in fields.items() if k in allowed]
        if not items:
            return
        with self._lock:
            self._db.execute(f"UPDATE schedules SET {', '.join(k + '=?' for k, _ in items)} WHERE id=?",
                             [v for _, v in items] + [sched_id])
            self._db.commit()

    def delete_schedule(self, sched_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM schedules WHERE id=?", (sched_id,))
            self._db.commit()
            return cur.rowcount > 0

    # ---------------------------------------------------------------- memoire
    # ------------------------------------------------------------ flashcards
    def add_cards(self, deck: str, cards: list[tuple[str, str]]) -> int:
        now = time.time()
        with self._lock:
            self._db.executemany(
                "INSERT INTO flashcards(deck, front, back, due, created_at) VALUES (?, ?, ?, ?, ?)",
                [(deck, f, b, now, now) for f, b in cards])
            self._db.commit()
        return len(cards)

    def decks(self) -> list[dict]:
        now = time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT deck, COUNT(*) AS total, SUM(CASE WHEN due <= ? THEN 1 ELSE 0 END) AS due "
                "FROM flashcards GROUP BY deck ORDER BY MAX(created_at) DESC", (now,)).fetchall()
        return [{"deck": r["deck"], "total": r["total"], "due": r["due"] or 0} for r in rows]

    def due_cards(self, deck: str | None = None, limit: int = 50) -> list[dict]:
        q = "SELECT * FROM flashcards WHERE due <= ?" + (" AND deck = ?" if deck else "") + " ORDER BY due LIMIT ?"
        args = (time.time(), deck, limit) if deck else (time.time(), limit)
        with self._lock:
            return [dict(r) for r in self._db.execute(q, args).fetchall()]

    def update_card(self, card_id: int, **fields) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE flashcards SET {cols} WHERE id = ?", (*fields.values(), card_id))
            self._db.commit()

    def delete_deck(self, deck: str) -> int:
        with self._lock:
            n = self._db.execute("DELETE FROM flashcards WHERE deck = ?", (deck,)).rowcount
            self._db.commit()
        return n

    # --------------------------------------------------------- index fichiers
    def indexed_files(self) -> dict[str, float]:
        with self._lock:
            return {r["path"]: r["mtime"] for r in
                    self._db.execute("SELECT path, MAX(mtime) AS mtime FROM file_chunks GROUP BY path")}

    def replace_file_chunks(self, path: str, mtime: float, chunks: list[tuple[str, bytes]]) -> None:
        with self._lock:
            self._db.execute("DELETE FROM file_chunks WHERE path = ?", (path,))
            self._db.executemany("INSERT INTO file_chunks(path, mtime, chunk, text, vec) VALUES (?, ?, ?, ?, ?)",
                                 [(path, mtime, i, t, v) for i, (t, v) in enumerate(chunks)])
            self._db.commit()

    def forget_files(self, paths: list[str]) -> None:
        with self._lock:
            self._db.executemany("DELETE FROM file_chunks WHERE path = ?", [(p,) for p in paths])
            self._db.commit()

    def chunk_vectors(self, batch: int = 2000):
        """Vecteurs par paquets (sans le texte) : la recherche ne charge jamais tout l'index en memoire."""
        last = 0
        while True:
            with self._lock:
                rows = self._db.execute("SELECT id, path, vec FROM file_chunks WHERE id > ? AND text != '' "
                                        "ORDER BY id LIMIT ?", (last, batch)).fetchall()
            if not rows:
                return
            yield from rows
            last = rows[-1]["id"]

    def chunk_text(self, chunk_id: int) -> str:
        with self._lock:
            r = self._db.execute("SELECT text FROM file_chunks WHERE id = ?", (chunk_id,)).fetchone()
        return r["text"] if r else ""

    def add_memory(self, text: str, source: str = "") -> int:
        with self._lock:
            cur = self._db.execute("INSERT INTO memories(text, created_at, source) VALUES (?,?,?)",
                                   (text.strip(), time.time(), source))
            self._db.commit()
            return int(cur.lastrowid)

    def memories(self) -> list[Memory]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM memories ORDER BY id DESC").fetchall()
        return [Memory(r["id"], r["text"], r["created_at"], r["source"]) for r in rows]

    def update_memory(self, mem_id: int, text: str) -> None:
        with self._lock:
            self._db.execute("UPDATE memories SET text=? WHERE id=?", (text.strip(), mem_id))
            self._db.commit()

    def delete_memory(self, mem_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM memories WHERE id=?", (mem_id,))
            self._db.commit()
            return cur.rowcount > 0

    def relevant_memories(self, query: str, limit: int = 12) -> list[Memory]:
        """Selection simple par mots communs + les plus recents (aucun envoi de toute la base)."""
        mems = self.memories()
        if not mems:
            return []
        words = {w for w in re.findall(r"[\w']{4,}", query.lower())}
        scored = []
        for i, m in enumerate(mems):
            mw = set(re.findall(r"[\w']{4,}", m.text.lower()))
            score = len(words & mw) * 10 - i * 0.01
            scored.append((score, m))
        scored.sort(key=lambda x: x[0], reverse=True)
        picked = [m for s, m in scored if s > 0][:limit]
        for m in mems:  # complete avec les plus recents (preferences generales)
            if len(picked) >= limit:
                break
            if m not in picked:
                picked.append(m)
        return picked

    # ------------------------------------------------------------------ usage
    def add_usage(self, model: str, input_tokens: int, output_tokens: int, cost_usd: float,
                  price_known: bool, conv_id: int | None, cached_tokens: int = 0) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO usage(ts, model, input_tokens, output_tokens, cost_usd, price_known, conv_id,
                                     cached_tokens) VALUES (?,?,?,?,?,?,?,?)""",
                (time.time(), model, input_tokens, output_tokens, cost_usd, int(price_known), conv_id,
                 int(cached_tokens or 0)),
            )
            self._db.commit()

    def usage_summary(self, since_ts: float) -> dict:
        with self._lock:
            r = self._db.execute(
                """SELECT COUNT(*) calls, COALESCE(SUM(input_tokens),0) tin, COALESCE(SUM(output_tokens),0) tout,
                          COALESCE(SUM(cost_usd),0) cost, COALESCE(SUM(1-price_known),0) unknown,
                          COALESCE(SUM(cached_tokens),0) tcached
                   FROM usage WHERE ts>=?""",
                (since_ts,),
            ).fetchone()
        return {"calls": r["calls"], "input_tokens": r["tin"], "output_tokens": r["tout"],
                "cost_usd": float(r["cost"]), "unknown_price_calls": r["unknown"], "cached_tokens": r["tcached"]}

    def usage_by_model(self, since_ts: float) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """SELECT model, COUNT(*) calls, SUM(input_tokens) tin, SUM(output_tokens) tout, SUM(cost_usd) cost
                   FROM usage WHERE ts>=? GROUP BY model ORDER BY cost DESC""",
                (since_ts,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------------- export
    def export_all(self) -> dict:
        out = {"exported_at": datetime.now().isoformat(timespec="seconds"), "conversations": []}
        for c in self.conversations():
            out["conversations"].append({
                "title": c.title,
                "created_at": datetime.fromtimestamp(c.created_at).isoformat(timespec="seconds"),
                "messages": [{"role": m.role, "content": m.content, "status": m.status, "model": m.model,
                              "at": datetime.fromtimestamp(m.created_at).isoformat(timespec="seconds")}
                             for m in self.messages(c.id)],
            })
        return out


def month_start_ts(now: datetime | None = None) -> float:
    now = now or datetime.now()
    return datetime(now.year, now.month, 1).timestamp()


def day_start_ts(now: datetime | None = None) -> float:
    now = now or datetime.now()
    return datetime(now.year, now.month, now.day).timestamp()

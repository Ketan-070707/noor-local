"""Tests des fonctions « boost » : revisions, recherche par le sens, surveillance, mot d'eveil, musique,
modes, hors ligne. Aucun appel reseau : les embeddings et Ollama sont simules."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from noor.core import fileindex, monitor, study  # noqa: E402
from noor.core.store import Store  # noqa: E402
from noor.core.wake import is_wake  # noqa: E402
from noor.system import media  # noqa: E402
from noor.tools import BY_NAME  # noqa: E402
from noor.tools.base import ToolContext, ToolError  # noqa: E402


def _store() -> Store:
    return Store(Path(tempfile.mkdtemp()) / "t.db")


def _ctx(store, cfg=None) -> ToolContext:
    return ToolContext(allowed_roots=[], output_dir=Path(tempfile.mkdtemp()), cancel=threading.Event(),
                       ask=lambda c, d: True, store=store, cfg=cfg if cfg is not None else {})


class StudyTests(unittest.TestCase):
    def test_spaced_repetition(self):
        now = 1_000_000.0
        c = {"interval_days": 0, "ease": 2.5, "reps": 0, "lapses": 0}
        e1 = study.schedule(c, study.EASY, now)
        self.assertEqual(e1["interval_days"], 1.0)
        e2 = study.schedule(dict(c, **e1), study.EASY, now)
        self.assertEqual(e2["interval_days"], 3.0)
        e3 = study.schedule(dict(c, **e2), study.EASY, now)
        self.assertGreater(e3["interval_days"], 6)
        miss = study.schedule(dict(c, **e3), study.MISS, now)
        self.assertEqual(miss["due"], now + 600)                 # ratee : revient dans 10 min
        self.assertEqual((miss["reps"], miss["lapses"]), (0, 1))
        self.assertGreaterEqual(miss["ease"], 1.3)

    def test_cards_in_store_and_tool(self):
        st = _store()
        out = BY_NAME["create_flashcards"].run(_ctx(st), deck="Ma211 Taylor", cards=[
            {"front": "Formule de Taylor-Young à l'ordre 1 ?", "back": "f(a+h) = f(a) + ∇f(a)·h + o(‖h‖)"},
            {"front": "", "back": "vide : ignorée"}])
        self.assertIn("1 cartes", out)
        decks = st.decks()
        self.assertEqual((decks[0]["deck"], decks[0]["total"], decks[0]["due"]), ("Ma211 Taylor", 1, 1))
        card = st.due_cards("Ma211 Taylor")[0]
        st.update_card(card["id"], **study.schedule(card, study.EASY))
        self.assertEqual(st.decks()[0]["due"], 0)
        self.assertIn("0 à revoir", BY_NAME["list_decks"].run(_ctx(st)))
        self.assertEqual(st.delete_deck("Ma211 Taylor"), 1)
        with self.assertRaises(ToolError):
            BY_NAME["create_flashcards"].run(_ctx(st), deck="x", cards=[])


class FileIndexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "cr_tp_cuve.txt").write_text("Compte rendu : cuve rhéographique, lignes équipotentielles, "
                                                   "champ électrique entre deux électrodes.", encoding="utf-8")
        (self.root / "recette.md").write_text("Crêpes : farine, oeufs, lait, beurre fondu.", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "ignore.txt").write_text("champ électrique", encoding="utf-8")
        self.calls = []

        def fake_embed(key, texts):              # « sens » simule : 2 axes (physique, cuisine)
            self.calls.append(len(texts))
            vecs = []
            for t in texts:
                t = t.lower()
                phys = sum(w in t for w in ("électr", "champ", "cuve", "équipot"))
                food = sum(w in t for w in ("crêpe", "farine", "oeuf", "lait"))
                vecs.append([float(phys), float(food)] + [0.0] * (fileindex.DIMS - 2))
            return vecs, 10 * len(texts)
        self._orig = fileindex.embed
        fileindex.embed = fake_embed
        self.store = _store()
        self.usage = []
        self.idx = fileindex.FileIndex(self.store, lambda: [str(self.root)], lambda: "sk-test",
                                       on_usage=lambda m, t, c: self.usage.append(c))

    def tearDown(self):
        fileindex.embed = self._orig

    def test_index_incremental_and_search(self):
        st = self.idx.update()
        self.assertEqual((st["files"], st["done"], st["error"]), (2, 2, ""))   # node_modules ignore
        self.idx.update()
        self.assertEqual(len(self.calls), 2)                                    # rien de nouveau : 0 appel
        hits = self.idx.search("mon TP sur le champ électrique")
        self.assertTrue(hits[0]["path"].endswith("cr_tp_cuve.txt"))
        (self.root / "recette.md").unlink()
        self.idx.update()
        self.assertEqual(len(self.store.indexed_files()), 1)                   # fichier supprime : oublie
        self.assertTrue(all(c >= 0 for c in self.usage))

    def test_tool_needs_opt_in(self):
        fileindex.INSTANCE = self.idx
        try:
            with self.assertRaises(ToolError):
                BY_NAME["search_my_files"].run(_ctx(self.store, {"file_index": False}), query="cuve")
            self.idx.update()
            out = BY_NAME["search_my_files"].run(_ctx(self.store, {"file_index": True}), query="champ électrique")
            self.assertIn("cr_tp_cuve.txt", out.splitlines()[0])
        finally:
            fileindex.INSTANCE = None

    def test_chunks(self):
        self.assertEqual(fileindex.chunks_of(""), [])
        parts = fileindex.chunks_of("a" * 3000)
        self.assertEqual(len(parts), 3)
        self.assertAlmostEqual(fileindex.cosine([1, 0], [1, 0]), 1.0)
        self.assertEqual(list(fileindex.unpack(fileindex.pack([0.5, 2.0]))), [0.5, 2.0])


class MonitorTests(unittest.TestCase):
    def test_sustained_and_cooldown(self):
        m = monitor.Monitor()
        self.assertEqual(m.check(0, 95, 10, 50), [])            # pic bref : rien
        self.assertEqual(m.check(30, 95, 10, None), [])
        self.assertEqual(m.check(50, 95, 10, None), ["ram"])    # 45 s au-dessus de 90 %
        self.assertEqual(m.check(70, 95, 10, None), [])         # pas de rafale d'alertes
        self.assertEqual(m.check(80, 50, 10, None), [])
        self.assertEqual(m.check(100, 50, 99, 3.0), ["disk"])
        self.assertEqual(m.check(230, 50, 99, 3.0), ["cpu"])    # 2 min a fond


class WakeAndMediaTests(unittest.TestCase):
    def test_wake_word(self):
        for t in ("hé nour", "Hey Noor", "ok noor", "eh nord", "salut nour"):
            self.assertTrue(is_wake(t), t)
        for t in ("et nous on y va", "nour", "je crois que hé nour est passé ce matin", "", "ok nous savons que"):
            self.assertFalse(is_wake(t), t)
        self.assertTrue(is_wake("hé nous"))                       # « Noor » entendu comme « nous », appel seul
        self.assertTrue(is_wake("le lourd", ["le lourd"]))         # phrase apprise pendant le test
        self.assertFalse(is_wake("le lourd", []))

    def test_spotify_title(self):
        self.assertEqual(media.parse_title("Daft Punk - One More Time"),
                         {"artist": "Daft Punk", "title": "One More Time"})
        self.assertIsNone(media.parse_title("Spotify Premium"))
        self.assertIsNone(media.parse_title("Spotify"))


class FocusModeTests(unittest.TestCase):
    def test_revision_starts_pomodoro_and_normal_stops(self):
        from noor.tools import boost

        class Cfg(dict):
            def set(self, k, v):
                self[k] = v
        cfg = Cfg()
        calls = []
        boost.pomodoro_hook = lambda w, b: calls.append((w, b))
        try:
            out = BY_NAME["focus_mode"].run(_ctx(None, cfg), mode="revision", work_minutes=50, break_minutes=10)
            self.assertIn("Pomodoro 50 min / 10 min", out)
            self.assertEqual(cfg["focus_mode"], "revision")
            BY_NAME["focus_mode"].run(_ctx(None, cfg), mode="normal")
            self.assertEqual(calls, [(50, 10), (0, 0)])
            self.assertEqual(cfg["focus_mode"], "")
        finally:
            boost.pomodoro_hook = None


class LocalModeTests(unittest.TestCase):
    def test_offline_detection_and_models(self):
        from noor.core import local
        local._online = (time.monotonic(), False)
        self.assertFalse(local.online())                       # resultat garde en cache
        orig = local.models
        local.models = lambda timeout=1.0: ["gemma3:4b", "llama3.2:3b"]
        try:
            self.assertTrue(local.has_model("gemma3:4b"))
            self.assertTrue(local.has_model("gemma3"))
            self.assertFalse(local.has_model("mistral:7b"))
        finally:
            local.models = orig
            local._online = (0.0, True)

    def test_stream_chat_accepts_local_server(self):
        import inspect

        from noor.core import llm
        self.assertIn("base_url", inspect.signature(llm.stream_chat).parameters)


class StoreMigrationTests(unittest.TestCase):
    def test_schema_v4(self):
        st = _store()
        v = st._db.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(v, 5)     # v5 (alpha.16) : colonne usage.cached_tokens
        cols = [r[1] for r in st._db.execute("PRAGMA table_info(usage)")]
        self.assertIn("cached_tokens", cols)


if __name__ == "__main__":
    unittest.main()

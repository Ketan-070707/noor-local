"""Modeles locaux (Ollama) : routage generaliste / maths, streaming, reflexion cachee, un seul modele en RAM.

Aucun vrai Ollama : un faux serveur HTTP local imite son API native (/api/chat, /api/ps, /api/show...).
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

GENERAL = "qwen3.5:4b"
MATH = "phi4-mini-reasoning"


class FakeOllama:
    """Etat partage du faux serveur."""

    def __init__(self):
        self.installed = [GENERAL, MATH + ":latest", "llama3.2:3b"]
        self.loaded: list[str] = []
        self.thinking_models = {GENERAL}          # declare la capacite « thinking »
        self.chats: list[dict] = []
        self.unloaded: list[str] = []
        self.reply = "La réponse est **42**."
        self.raw_think = False                    # le modele ecrit <think>...</think> dans la reponse
        self.delay = 0.0


class _Handler(BaseHTTPRequestHandler):
    state: FakeOllama = None

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        s = self.state
        if self.path == "/api/tags":
            return self._json(200, {"models": [{"name": n} for n in s.installed]})
        if self.path == "/api/ps":
            return self._json(200, {"models": [{"name": n} for n in s.loaded]})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        s = self.state
        d = self._body()
        model = d.get("model", "")
        known = next((n for n in s.installed if n == model or n.split(":")[0] == model), None)
        if self.path == "/api/show":
            if not known:
                return self._json(404, {"error": f"model '{model}' not found"})
            caps = ["completion"] + (["thinking"] if model in s.thinking_models else [])
            return self._json(200, {"capabilities": caps})
        if self.path == "/api/generate" and d.get("keep_alive") == 0:
            s.unloaded.append(model)
            s.loaded = [m for m in s.loaded if m != model]
            return self._json(200, {"done": True})
        if self.path == "/api/chat":
            s.chats.append(d)
            if not known:
                return self._json(404, {"error": f"model \"{model}\" not found, try pulling it first"})
            if d.get("think") and model not in s.thinking_models:
                return self._json(400, {"error": f"\"{model}\" does not support thinking"})
            if known not in s.loaded:
                s.loaded.append(known)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            chunks = []
            if d.get("think"):
                chunks += [{"message": {"role": "assistant", "content": "", "thinking": "Je pose x = 6*7..."}}] * 3
            text = ("<think>calcul interne</think>" + s.reply) if s.raw_think else s.reply
            step = 6
            for i in range(0, len(text), step):
                chunks.append({"message": {"role": "assistant", "content": text[i:i + step]}, "done": False})
            chunks.append({"message": {"role": "assistant", "content": ""}, "done": True,
                           "prompt_eval_count": 321, "eval_count": 54})
            try:
                for c in chunks:
                    self.wfile.write((json.dumps(c) + "\n").encode())
                    self.wfile.flush()
                    if s.delay:
                        time.sleep(s.delay)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return None
        self._json(404, {"error": "unknown"})


class _Cfg(dict):
    def get(self, k, default=None):
        return super().get(k, default)


def _start_server():
    state = FakeOllama()
    handler = type("H", (_Handler,), {"state": state})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state


class RoutingTests(unittest.TestCase):
    def test_math_questions(self):
        from noor.core.local import is_math
        for q in ("Calcule l'intégrale de x² entre 0 et 1", "résous 3x + 2 = 11",
                  "Dérivée de ln(x)/x ?", "Montre par récurrence que 2^n > n",
                  "trouve les valeurs propres de la matrice [[2,1],[1,2]]", "combien font 17*23 ?",
                  "transformée de Laplace de sin(t)", "f(x) = x^3 - 3x, étudie les variations"):
            self.assertTrue(is_math(q), q)

    def test_not_math(self):
        from noor.core.local import is_math
        for q in ("Salut, ça va ?", "Explique-moi la révolution française", "range mon dossier Téléchargements",
                  "calcule la taille de mon dossier Documents", "écris une fonction python qui dérive",
                  "c'est quoi la suite du film ?", "quelle météo demain ?", "ouvre Excel"):
            self.assertFalse(is_math(q), q)

    def test_pick(self):
        from noor.core import local
        installed = [GENERAL, MATH + ":latest"]
        cfg = _Cfg(local_model=GENERAL, local_math_model=MATH)
        # exercice -> modele maths dedie ; le reste -> generaliste
        r = local.pick(cfg, "résous x² = 4", installed)
        self.assertEqual((r.model, r.kind, r.dedicated), (MATH, "math", True))
        r = local.pick(cfg, "bonjour", installed)
        self.assertEqual((r.model, r.kind, r.dedicated), (GENERAL, "general", False))
        # modele maths absent ou non choisi : le generaliste fait les maths, avec la consigne d'exercice
        for c, inst in ((cfg, [GENERAL]), (_Cfg(local_model=GENERAL), installed)):
            r = local.pick(c, "résous x² = 4", inst)
            self.assertEqual((r.model, r.kind, r.dedicated), (GENERAL, "math", False))
        # seulement le modele maths : il repond aux exercices, pas au reste
        only_math = _Cfg(local_math_model=MATH)
        self.assertEqual(local.pick(only_math, "résous x² = 4", installed).model, MATH)
        self.assertIsNone(local.pick(only_math, "bonjour", installed))
        self.assertIsNone(local.pick(_Cfg(), "bonjour", installed))       # rien de configure
        self.assertIsNone(local.pick(cfg, "bonjour", []))                 # Ollama arrete
        self.assertIsNone(local.pick(cfg, "bonjour", [MATH]))             # generaliste pas telecharge
    def test_short_history_and_context(self):
        from noor.core import local
        hist = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"message {i} " + "x" * 300}
                for i in range(40)]
        kept = local.trim_history(hist)
        self.assertLessEqual(len(kept), local.HISTORY_TURNS)
        self.assertLessEqual(sum(len(m["content"]) for m in kept), local.HISTORY_CHARS + 400)
        self.assertTrue(kept[-1]["content"].startswith("message 39"))
        long_q = [{"role": "user", "content": "y" * 9000}]
        self.assertEqual(len(local.trim_history(long_q)[0]["content"]), local.HISTORY_CHARS)

        class M:
            def __init__(self, t):
                self.text = t

        class S:
            def memories(self):
                return [M("Ketan prépare le marché de Noël d'Amiens"), M("Ketan aime le turboréacteur"),
                        M("Ketan est à l'IPSA en aéro 2")]
        ctx = local.local_context(S(), "salut")
        self.assertNotIn("Souvenir", ctx)                                  # rien de lie : aucun souvenir
        self.assertIn("Souvenir : Ketan aime le turboréacteur", local.local_context(S(), "explique le turboréacteur"))

    def test_visible_text_hides_thinking(self):
        from noor.core.local import visible_text
        self.assertEqual(visible_text("<think>blabla</think>Réponse"), "Réponse")
        self.assertEqual(visible_text("<think>en cours..."), "")
        self.assertEqual(visible_text("<thi"), "")
        self.assertEqual(visible_text("raisonnement</think>\n\nRéponse"), "Réponse")
        self.assertEqual(visible_text("Texte normal"), "Texte normal")

    def test_messages_fixed_prefix(self):
        """Consignes identiques d'une question a l'autre (cache Ollama) ; contexte dans la question."""
        from noor.core.local import build_messages
        cfg = _Cfg(custom_instructions="sois bref")
        hist = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
                {"role": "system", "content": "ignoré"}, {"role": "user", "content": "c"}]
        msgs = build_messages(cfg, "general", hist, "Heure : 12:00")
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])
        self.assertIn("[[AGENT]]", msgs[0]["content"])
        self.assertIn("sois bref", msgs[0]["content"])
        self.assertNotIn("12:00", msgs[0]["content"])
        self.assertTrue(msgs[-1]["content"].startswith("[Heure : 12:00]"))
        self.assertTrue(msgs[-1]["content"].endswith("c"))
        self.assertEqual(msgs[1]["content"], "a")                         # historique intact
        other = build_messages(cfg, "math", hist, "Heure : 12:01")
        self.assertEqual(other[0], msgs[0])                               # meme prefixe -> cache
        self.assertIn("Exercice", other[-1]["content"])


class StreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from noor.core import local
        cls.srv, cls.state = _start_server()
        cls._orig_base = local.BASE
        local.BASE = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        local._caps.clear()

    @classmethod
    def tearDownClass(cls):
        from noor.core import local
        local.BASE = cls._orig_base
        local._caps.clear()
        cls.srv.shutdown()

    def setUp(self):
        self.state.chats.clear()
        self.state.unloaded.clear()
        self.state.loaded = []
        self.state.raw_think = False
        self.state.delay = 0.0

    def test_stream_text_usage_and_options(self):
        from noor.core import local
        seen = []
        text, usage = local.stream_chat(GENERAL, [{"role": "user", "content": "hi"}], threading.Event(),
                                        seen.append, think=False, num_ctx=4096, keep_alive_s="2m")
        self.assertEqual(text, "La réponse est **42**.")
        self.assertTrue(seen and seen[-1].startswith("La réponse"))
        self.assertEqual((usage.input_tokens, usage.output_tokens, usage.exact), (321, 54, True))
        sent = self.state.chats[-1]
        self.assertIs(sent["think"], False)
        self.assertEqual(sent["options"]["num_ctx"], 4096)
        self.assertEqual(sent["keep_alive"], "2m")
        self.assertTrue(sent["stream"])

    def test_thinking_is_hidden(self):
        from noor.core import local
        ticks = []
        text, _ = local.stream_chat(GENERAL, [{"role": "user", "content": "x"}], threading.Event(),
                                    lambda t: None, think=True, on_thinking=ticks.append)
        self.assertEqual(text, "La réponse est **42**.")
        self.assertTrue(ticks)                                     # la bulle peut afficher « Réflexion… »
        self.state.raw_think = True                                # reflexion ecrite dans le texte
        shown = []
        text, _ = local.stream_chat(MATH, [{"role": "user", "content": "x"}], threading.Event(), shown.append)
        self.assertEqual(text, "La réponse est **42**.")
        self.assertFalse(any("calcul interne" in s or "<th" in s for s in shown))

    def test_no_think_field_when_unknown(self):
        from noor.core import local
        local.stream_chat(MATH, [{"role": "user", "content": "x"}], threading.Event(), lambda t: None, think=None)
        self.assertNotIn("think", self.state.chats[-1])

    def test_missing_model_and_ollama_down(self):
        from noor.core import llm, local
        with self.assertRaises(llm.LLMError) as cm:
            local.stream_chat("mistral:7b", [{"role": "user", "content": "x"}], threading.Event(), lambda t: None)
        self.assertIn("pas téléchargé", cm.exception.user_message)
        orig = local.BASE
        local.BASE = "http://127.0.0.1:1"                          # rien n'ecoute ici
        try:
            with self.assertRaises(llm.LLMError) as cm:
                local.stream_chat(GENERAL, [{"role": "user", "content": "x"}], threading.Event(), lambda t: None)
            self.assertIn("Ollama ne répond pas", cm.exception.user_message)
            self.assertIsNone(local.models())
            self.assertEqual(local.loaded(), [])
        finally:
            local.BASE = orig

    def test_windows_french_connection_error(self):
        """Windows en français : « Aucune connexion... refusée » doit donner le message clair."""
        import httpx

        from noor.core import local
        fr = "[WinError 10061] Aucune connexion n’a pu être établie car l’ordinateur cible l’a expressément refusée"
        self.assertTrue(local.is_connect_error(httpx.ConnectError(fr)))
        self.assertTrue(local.is_connect_error(ConnectionRefusedError(10061, "refusée")))
        self.assertIn("Ollama ne répond pas", local._error(httpx.ConnectError(fr), GENERAL).user_message)
        self.assertIn("Ollama ne répond pas", local._error(fr, GENERAL).user_message)
        self.assertFalse(local.is_connect_error(ValueError("autre chose")))

    def test_stop_during_stream(self):
        from noor.core import llm, local
        self.state.delay = 0.05
        cancel = threading.Event()
        closers = []
        threading.Timer(0.15, lambda: (cancel.set(), closers[0]())).start()
        t0 = time.monotonic()
        with self.assertRaises(llm.Cancelled):
            local.stream_chat(GENERAL, [{"role": "user", "content": "x"}], cancel, lambda t: None, closers.append)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_keep_only_one_model_in_ram(self):
        from noor.core import local
        self.state.loaded = [MATH + ":latest", "llama3.2:3b"]       # llama : charge par un autre programme
        freed = local.keep_only(GENERAL, {GENERAL, MATH})
        self.assertEqual(freed, [MATH + ":latest"])
        self.assertEqual(self.state.loaded, ["llama3.2:3b"])        # jamais touche
        self.assertEqual(local.keep_only(GENERAL, {GENERAL, MATH}), [])

    def test_capabilities_cached(self):
        from noor.core import local
        local._caps.clear()
        self.assertIn("thinking", local.capabilities(GENERAL))
        self.assertNotIn("thinking", local.capabilities(MATH))
        self.assertEqual(local.capabilities("absent:1b"), [])       # inconnu : pas mis en cache
        self.assertNotIn("absent:1b", local._caps)

    def test_fast_settings(self):
        from noor.core import local
        cfg = _Cfg(low_memory=True)
        self.assertEqual(local.keep_alive(cfg), -1)                       # reste pret tant que Noor tourne
        o = local.options(cfg)
        self.assertEqual((o["num_thread"], o["num_ctx"]), (4, 4096))
        self.assertLessEqual(o["num_predict"], 1024)

    def test_warm_and_release(self):
        from noor.core import local
        self.state.loaded = [MATH + ":latest"]
        cfg = _Cfg(local_model=GENERAL, local_math_model=MATH)
        self.assertTrue(local.warm(cfg))
        sent = self.state.chats[-1]
        self.assertEqual(sent["model"], GENERAL)
        self.assertIs(sent["think"], False)
        self.assertEqual(sent["keep_alive"], -1)
        self.assertEqual(sent["options"]["num_thread"], 4)
        self.assertEqual(sent["messages"][0]["content"], local.system_prompt(cfg))
        self.assertEqual(self.state.loaded, [GENERAL])                    # phi4 libere, qwen pret
        local.release(cfg)
        self.assertEqual(self.state.loaded, [])
        self.assertFalse(local.warm(_Cfg(local_model="")))

    def test_migration_once(self):
        from noor.core import local

        class C(_Cfg):
            def set(self, k, v):
                self[k] = v
        cfg = C(local_model=GENERAL, local_math_model=MATH, local_ctx=8192, local_first=False,
                local_profile_done=False)
        local.migrate(cfg)
        self.assertEqual((cfg["local_math_model"], cfg["local_ctx"], cfg["local_first"]), (MATH, 4096, True))
        cfg["local_first"] = False                                        # choix de Ketan respecte ensuite
        local.migrate(cfg)
        self.assertFalse(cfg["local_first"])


try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except Exception:  # pragma: no cover
    HAVE_QT = False


def _wait(cond, timeout=8.0):
    app = QApplication.instance()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@unittest.skipUnless(HAVE_QT, "PySide6 absent")
class EngineLocalTests(unittest.TestCase):
    """Le moteur choisit le bon modele local, sans cle API ni Internet."""

    @classmethod
    def setUpClass(cls):
        from noor.core import credentials, local
        from noor.core.costs import Pricing
        from noor.core.engine import ChatEngine
        from noor.core.store import Store
        from noor.system import paths
        from noor.system.config import Config

        cls.app = QApplication.instance() or QApplication([])
        tmp = Path(tempfile.mkdtemp(prefix="noor_local_test_"))
        cls.cfg = Config(tmp / "settings.json")
        cls.store = Store(tmp / "t.db")
        cls.engine = ChatEngine(cls.store, cls.cfg, Pricing(paths.asset("pricing.json")))
        cls.cfg.set("local_model", GENERAL)
        cls.cfg.set("local_math_model", MATH)
        cls.cfg.set("local_ctx", 6144)
        cls.srv, cls.state = _start_server()
        cls._orig = (local.BASE, local._online, credentials.get_api_key)
        local.BASE = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        local._caps.clear()
        local._online = (time.monotonic() + 3600, False)            # hors ligne pour tout le test
        credentials.get_api_key = lambda: None

    @classmethod
    def tearDownClass(cls):
        from noor.core import credentials, local
        local.BASE, local._online, credentials.get_api_key = cls._orig
        local._caps.clear()
        cls.srv.shutdown()

    def _ask(self, text):
        cid = self.engine.new_conversation()
        self.engine.send(cid, text)
        self.assertTrue(_wait(lambda: self.store.messages(cid)[1].status in ("done", "error")))
        return self.store.messages(cid)[1]

    def test_math_then_general(self):
        self.state.loaded = [GENERAL]
        msg = self._ask("Résous l'équation 2x + 3 = 7")
        self.assertEqual(msg.status, "done", msg.error)
        self.assertEqual(msg.model, MATH)                                 # exercice -> modele maths
        sent = next(c for c in reversed(self.state.chats) if c["model"] == MATH)
        self.assertNotIn("think", sent)                                   # phi4 : reflexion par defaut
        self.assertEqual(sent["options"], {"num_ctx": 6144, "num_thread": 4, "num_predict": 3072})
        self.assertIn("Exercice", sent["messages"][-1]["content"])
        self.assertIn(GENERAL, self.state.unloaded)                       # un seul modele en RAM
        self.assertIn("42", msg.content)
        self.assertTrue(_wait(lambda: self.state.loaded == [GENERAL]))    # generaliste remis en memoire
        first_system = sent["messages"][0]["content"]

        msg = self._ask("Salut, tu peux m'expliquer ce qu'est un turboréacteur ?")
        self.assertEqual(msg.status, "done", msg.error)
        self.assertEqual(msg.model, GENERAL)
        sent = self.state.chats[-1]
        self.assertIs(sent["think"], False)                               # generaliste : jamais de reflexion
        self.assertEqual(sent["options"]["num_predict"], 900)

        msg = self._ask("Salut, tu peux m'expliquer ce qu'est un turboréacteur ?")
        self.assertEqual(msg.status, "done", msg.error)
        sent = self.state.chats[-1]
        self.assertEqual(sent["messages"][0]["content"], first_system)    # prefixe identique -> cache
        self.assertNotIn("Exercice", sent["messages"][-1]["content"])

    def test_offline_action_explained(self):
        self.state.reply = "[[AGENT]]"
        try:
            msg = self._ask("range mon dossier Téléchargements")
            self.assertEqual(msg.status, "error")
            self.assertIn("Internet", msg.error)
            self.assertNotIn("[[AGENT]]", msg.content or "")
        finally:
            self.state.reply = "La réponse est **42**."
    def test_escalates_to_openai_when_online(self):
        from noor.core import credentials, llm, local
        orig = (llm.stream_chat, credentials.get_api_key, local._online, self.state.reply)
        calls = []

        def fake_openai(api_key, model, messages, cancel, on_text, register_closer=None, reasoning_effort="", **kw):
            calls.append((model, kw))
            on_text("Réponse OpenAI")
            return "Réponse OpenAI", llm.Usage(10, 3, True)

        llm.stream_chat = fake_openai
        credentials.get_api_key = lambda: "sk-test-simule-0000000000"
        local._online = (time.monotonic() + 3600, True)
        self.cfg.set("local_first", True)
        self.cfg.set("agent_enabled", False)
        self.state.reply = "[[AGENT]]"
        try:
            msg = self._ask("range mon dossier Téléchargements")
            self.assertEqual(msg.status, "done", msg.error)
            self.assertEqual(msg.content, "Réponse OpenAI")
            self.assertEqual(self.state.chats[-1]["model"], GENERAL)   # jamais le modele maths pour une action
            self.assertIn("[[AGENT]]", self.state.chats[-1]["messages"][0]["content"])
            self.assertTrue(calls and "base_url" not in calls[-1][1])
        finally:
            llm.stream_chat, credentials.get_api_key, local._online, self.state.reply = orig
            self.cfg.set("local_first", False)
            self.cfg.set("agent_enabled", True)

    def test_usage_is_free(self):
        self._ask("bonjour")
        rows = self.store._db.execute("SELECT model, cost_usd FROM usage WHERE model=?", (GENERAL,)).fetchall()
        self.assertTrue(rows)
        self.assertTrue(all(r[1] == 0 for r in rows))


if __name__ == "__main__":
    unittest.main()

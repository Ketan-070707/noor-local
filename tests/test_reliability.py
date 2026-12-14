"""Tests de fiabilite (4.0.0-alpha.14) : filet d'erreurs global et lecture de la musique.

La musique est testee avec un FAUX Windows : une fausse session Spotify remplace l'API media
de Windows (paquets winrt), donc ces tests tournent aussi sous Linux. Aucun reseau.
"""
from __future__ import annotations

import array
import asyncio
import logging
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from noor.system import log, media  # noqa: E402
# precharges ici : les faux modules (mock.patch.dict sur sys.modules) retirent a la fin du test tout
# module importe pendant le test ; precharges, ils restent les memes pour toute la suite de tests
from noor import apicheck  # noqa: E402, F401
from noor.core import agent, costs, credentials, llm, store  # noqa: E402, F401
from noor.system import config  # noqa: E402, F401
from tests import fake_openai  # noqa: E402, F401


# ------------------------------------------------------------------ filet d'erreurs
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


class CrashHandlerTests(unittest.TestCase):
    def setUp(self):
        self._old = (sys.excepthook, threading.excepthook)
        self.cap = _Capture()
        logging.getLogger("crash").addHandler(self.cap)
        self._tmp = tempfile.mkdtemp()
        self._env = mock.patch.dict("os.environ", {"NOOR_DATA_DIR": self._tmp})
        self._env.start()
        Path(self._tmp, "logs").mkdir()

    def tearDown(self):
        sys.excepthook, threading.excepthook = self._old
        logging.getLogger("crash").removeHandler(self.cap)
        self._env.stop()

    def test_erreur_non_rattrapee_journalisee(self):
        log.install_crash_handlers()
        try:
            raise ValueError("boum dans un clic")
        except ValueError:
            sys.excepthook(*sys.exc_info())
        self.assertTrue(any("non rattrapee" in r.getMessage() for r in self.cap.records))
        self.assertIs(self.cap.records[-1].exc_info[0], ValueError)

    def test_erreur_dans_un_fil_journalisee(self):
        log.install_crash_handlers()

        def bad():
            raise RuntimeError("boum dans un fil")

        t = threading.Thread(target=bad, name="fil-test")
        t.start()
        t.join()
        msgs = [r.getMessage() for r in self.cap.records]
        self.assertTrue(any("fil-test" in m for m in msgs), msgs)

    def test_installation_ne_plante_jamais(self):
        # dossier de logs absent : faulthandler echoue, mais rien ne doit lever
        with mock.patch.object(log, "_crash_file", None), \
                mock.patch.object(log.paths, "logs_dir", return_value=Path(self._tmp, "absent", "x")):
            log.install_crash_handlers()


# ------------------------------------------------------------------ musique : faux Windows
class _Props:
    def __init__(self, title, artist, thumb=True):
        self.title, self.artist = title, artist
        self.thumbnail = object() if thumb else None


class _Session:
    """Fausse session Spotify : on lui donne une suite d'etats (ou d'exceptions) a renvoyer."""
    source_app_user_model_id = "Spotify.exe"

    def __init__(self, script):
        self.script = list(script)
        self.current = self.script[0]

    async def try_get_media_properties_async(self):
        if self.script:
            self.current = self.script.pop(0)
        if isinstance(self.current, Exception):
            raise self.current
        return self.current

    def get_playback_info(self):
        return types.SimpleNamespace(playback_status=4)


class _Manager:
    session: _Session | None = None

    @classmethod
    async def request_async(cls):
        return cls()

    def get_sessions(self):
        return [self.session]


def _fake_winrt():
    """Faux paquets winrt installes dans sys.modules le temps d'un test."""
    control = types.ModuleType("winrt.windows.media.control")
    control.GlobalSystemMediaTransportControlsSessionManager = _Manager
    return {"winrt": types.ModuleType("winrt"), "winrt.windows": types.ModuleType("winrt.windows"),
            "winrt.windows.media": types.ModuleType("winrt.windows.media"),
            "winrt.windows.media.control": control}


class MusicWatcherTests(unittest.TestCase):
    def setUp(self):
        media._covers.clear()
        media._cover_tries.clear()
        media._wr.update({"ok": None, "track": None, "ts": 0.0})
        media._last_request = time.monotonic() + 3600     # toujours « demande » : pas de mise en veille
        self.patches = [mock.patch.dict(sys.modules, _fake_winrt()),
                        mock.patch.object(media, "WATCH_EVERY_S", 0.001)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        media._last_request = 0.0

    def _run(self, script, covers, rounds):
        """Fait tourner le vrai fil de lecture (_watch) pendant `rounds` tours, puis l'arrete."""
        _Manager.session = _Session(script)
        cover_calls = []
        it = iter(covers)

        async def fake_read_cover(_ref):
            cover_calls.append(_Manager.session.current.title)
            return next(it, b"IMG")

        seen = []
        self.ts = []
        real_sleep = asyncio.sleep

        async def counting_sleep(_s):
            with media._lock:
                seen.append(dict(media._wr["track"]) if media._wr["track"] else None)
                self.ts.append(media._wr["ts"])
            if len(seen) >= rounds:
                raise asyncio.CancelledError
            await real_sleep(0)

        with mock.patch.object(media, "_read_cover", fake_read_cover), \
                mock.patch.object(asyncio, "sleep", counting_sleep):
            try:
                asyncio.run(media._watch())
            except asyncio.CancelledError:
                pass
        return seen, cover_calls

    def test_erreur_passagere_garde_le_morceau(self):
        a = _Props("Titre A", "Artiste")
        seen, _ = self._run([a, a, RuntimeError("COM occupe"), a, a], [], rounds=5)
        # jamais « aucun morceau » au milieu : sinon fausse animation « nouveau titre »
        self.assertNotIn(None, seen)
        self.assertTrue(all(s["title"] == "Titre A" for s in seen))

    def test_pochette_lue_seulement_quand_le_titre_est_stable(self):
        a, b = _Props("A", "X"), _Props("B", "X")
        _, calls = self._run([a, a, b, b, b], [b"COVER_A", b"COVER_B"], rounds=5)
        self.assertEqual(calls, ["A", "B"])                 # pas de lecture au tour du changement
        self.assertEqual(media.cover("A", "X"), b"COVER_A")
        self.assertEqual(media.cover("B", "X"), b"COVER_B")

    def test_pochette_vide_reessayee_puis_abandonnee(self):
        a = _Props("A", "X")
        _, calls = self._run([a] * 3, [b"", b"IMG"], rounds=3)
        self.assertEqual(media.cover("A", "X"), b"IMG")      # 1er essai vide, 2e reussi
        media._covers.clear()
        media._cover_tries.clear()
        _, calls = self._run([a] * 20, [b""] * 20, rounds=20)
        self.assertEqual(len(calls), media.MAX_COVER_TRIES)  # pas de boucle infinie
        self.assertIsNone(media.cover("A", "X"))

    def test_erreurs_en_serie_rendent_la_source_perimee(self):
        a = _Props("A", "X")
        err = RuntimeError("API cassee")
        n = media.MAX_ERRORS + 3
        self._run([a] + [err] * (n - 1), [], rounds=n)
        # tours 2..MAX_ERRORS : erreurs passageres, ts rafraichi ; ensuite ts fige
        # => now_playing() verra la source perimee et repassera au titre de la fenetre
        figes = self.ts[media.MAX_ERRORS - 1:]
        self.assertEqual(len(set(figes)), 1, self.ts)
        self.assertGreater(self.ts[media.MAX_ERRORS - 1], self.ts[0])

    def test_mise_en_veille_sans_demande(self):
        media._last_request = 0.0                           # personne ne demande la musique
        _Manager.session = _Session([_Props("A", "X")])
        calls = []
        orig = _Session.try_get_media_properties_async

        async def spy(self):
            calls.append(1)
            return await orig(self)

        sleeps = []

        async def fake_sleep(s):
            sleeps.append(s)
            if len(sleeps) >= 3:
                raise asyncio.CancelledError

        with mock.patch.object(_Session, "try_get_media_properties_async", spy), \
                mock.patch.object(asyncio, "sleep", fake_sleep):
            try:
                asyncio.run(media._watch())
            except asyncio.CancelledError:
                pass
        self.assertEqual(calls, [])                         # Windows n'est pas interroge
        self.assertTrue(all(s == media.IDLE_SLEEP_S for s in sleeps))
        self.assertLess(media.IDLE_SLEEP_S, media.STALE_AFTER_S)


# ------------------------------------------------------------------ budget
class BudgetTests(unittest.TestCase):
    def setUp(self):
        from noor.core import costs  # noqa: PLC0415
        from noor.system import paths  # noqa: PLC0415
        self.costs = costs
        self.p = costs.Pricing(paths.asset("pricing.json"))

    def test_modeles_recents_ont_un_prix(self):
        self.assertEqual(self.p.price_for("gpt-5.4-mini"), (0.75, 4.50))
        self.assertEqual(self.p.price_for("gpt-5.4-mini-2026-03-17"), (0.75, 4.50))
        self.assertIsNotNone(self.p.price_for("gpt-6.2-sol"))

    def test_modele_inconnu_jamais_gratuit(self):
        cost, known = self.p.cost_usd("gpt-9-inconnu", 100_000, 10_000)
        self.assertFalse(known)
        self.assertGreater(cost, 0)
        # aucun modele connu ne coute plus cher : on ne sous-estime jamais
        for m in self.p.table:
            self.assertGreaterEqual(cost, self.p.cost_usd(m, 100_000, 10_000)[0])
        # un nom proche ne doit pas prendre le prix d'un petit modele par erreur
        self.assertIsNone(self.p.price_for("gpt-5.4"))

    def test_table_illisible_reste_prudente(self):
        bad = Path(tempfile.mkdtemp()) / "pricing.json"
        bad.write_text("{pas du json", encoding="utf-8")
        p = self.costs.Pricing(bad)
        cost, known = p.cost_usd("gpt-5.4-mini", 1_000_000, 0)
        self.assertFalse(known)
        self.assertEqual(cost, self.costs.SAFETY_PRICE[0])
        self.assertAlmostEqual(p.tool_cost_usd("web_search", 100), 1.0)

    def test_prix_recherche_web(self):
        self.assertAlmostEqual(self.p.tool_cost_usd("web_search", 3), 0.03)
        self.assertAlmostEqual(self.p.tool_cost_usd("web_search_preview", 2), 0.05)
        self.assertAlmostEqual(self.p.tool_cost_usd("outil_inconnu", 1), 0.025)   # le plus cher
        self.assertEqual(self.p.tool_cost_usd("web_search", -4), 0)

    def test_budget_se_bloque_avec_un_modele_absent_de_la_table(self):
        from noor.core.store import Store  # noqa: PLC0415
        store = Store(Path(tempfile.mkdtemp()) / "b.db")
        try:
            for _ in range(20):        # 20 appels d'un modele que la table ne connait pas
                cost, known = self.p.cost_usd("gpt-5.5", 50_000, 5_000)
                store.add_usage("gpt-5.5", 50_000, 5_000, cost, known, None)
            st = self.costs.budget_status(store, budget_eur=5.0, usd_to_eur=0.92)
            self.assertTrue(st.exhausted, st)       # avant : 0 EUR compte, jamais bloque
            self.assertEqual(st.unknown_price_calls, 20)
        finally:
            store.close()

    def test_mission_compte_les_recherches_web(self):
        import threading as th  # noqa: PLC0415
        from noor.core import agent as agent_mod  # noqa: PLC0415
        from noor.core import llm  # noqa: PLC0415
        from noor.core.store import Store  # noqa: PLC0415
        from noor.system.config import Config  # noqa: PLC0415
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        tmp = Path(tempfile.mkdtemp())
        cfg = Config(tmp / "settings.json")
        cfg.set("output_dir", str(tmp / "out"))
        cfg.set("allowed_folders", [str(tmp)])
        store = Store(tmp / "db.db")
        agent_mod._NO_BUILTIN_SEARCH.clear()
        turn = text_turn("Il fait 12 degres.")
        turn["search"] = "meteo Paris"
        tools: list = []
        orig = llm._client
        llm._client = lambda key: FakeClient([turn])
        try:
            agent_mod.Mission(
                api_key="sk-test", model="gpt-5.4-mini", cfg=cfg, store=store,
                history=[{"role": "user", "content": "Quel temps a Paris ?"}], cancel=th.Event(),
                on_text=lambda t: None, on_steps=lambda s: None, ask_scope=lambda c, d: "deny",
                ask_action=lambda c, d: True, record_usage=lambda m, u: None, budget_ok=lambda: "",
                register_closer=lambda f: None, record_tool=lambda t, n: tools.append((t, n))).run()
        finally:
            llm._client = orig
            store.close()
        self.assertEqual(tools, [("web_search", 1)])


# ------------------------------------------------------------------ pannes : cle invalide, coupure Internet
def _fake_openai_module():
    """Faux module openai avec la meme hierarchie d'exceptions que le vrai SDK (v1/v2)."""
    m = types.ModuleType("openai")

    class APIError(Exception):
        pass

    class APIConnectionError(APIError):
        pass

    class APITimeoutError(APIConnectionError):
        pass

    class APIStatusError(APIError):
        status_code = 500

    def status(name, code):
        return type(name, (APIStatusError,), {"status_code": code})

    m.APIError, m.APIConnectionError, m.APITimeoutError, m.APIStatusError = (
        APIError, APIConnectionError, APITimeoutError, APIStatusError)
    m.AuthenticationError = status("AuthenticationError", 401)
    m.PermissionDeniedError = status("PermissionDeniedError", 403)
    m.NotFoundError = status("NotFoundError", 404)
    m.BadRequestError = status("BadRequestError", 400)
    m.RateLimitError = status("RateLimitError", 429)
    return m


class ApiFailureTests(unittest.TestCase):
    """Ce que voit l'utilisateur quand l'API echoue : un message clair, jamais un plantage."""

    def setUp(self):
        from noor.core import llm  # noqa: PLC0415
        self.llm = llm
        self.oa = _fake_openai_module()
        self._p = mock.patch.dict(sys.modules, {"openai": self.oa})
        self._p.start()
        self._orig_client = llm._client

    def tearDown(self):
        self.llm._client = self._orig_client
        self._p.stop()

    def _client_raising(self, exc, mid_stream=False):
        def create(**_kw):
            if not mid_stream:
                raise exc

            class S:
                def __iter__(self):
                    raise exc

                def close(self):
                    pass
            return S()
        ns = types.SimpleNamespace
        return ns(chat=ns(completions=ns(create=create)), responses=ns(create=create))

    def test_messages_clairs(self):
        cases = {
            self.oa.AuthenticationError("401 invalid_api_key"): ("Clé API invalide", False),
            self.oa.APIConnectionError("Connection error."): ("Pas de connexion", True),
            self.oa.APITimeoutError("timed out"): ("Pas de connexion", True),
            self.oa.RateLimitError("insufficient_quota"): ("Crédit API épuisé", False),
            self.oa.RateLimitError("Rate limit reached"): ("Trop de requêtes", True),
            self.oa.NotFoundError("model not found"): ("Modèle introuvable", False),
            self.oa.APIStatusError("boom"): ("Erreur du serveur", True),
            KeyError("x"): ("Erreur inattendue", False),
        }
        for exc, (msg, retry) in cases.items():
            err = self.llm._map_error(exc)
            self.assertIn(msg, err.user_message, type(exc).__name__)
            self.assertEqual(err.retryable, retry, type(exc).__name__)

    def test_chat_cle_invalide_et_coupure(self):
        for exc in (self.oa.AuthenticationError("401"), self.oa.APIConnectionError("down")):
            for mid in (False, True):            # avant le flux, ou coupure PENDANT la reponse
                self.llm._client = lambda key, base_url=None, e=exc, m=mid: self._client_raising(e, m)
                with self.assertRaises(self.llm.LLMError):
                    self.llm.stream_chat("sk-x", "gpt-5.4-mini", [{"role": "user", "content": "hi"}],
                                         threading.Event(), lambda t: None)

    def test_agent_cle_invalide_et_coupure(self):
        from noor.core import agent as agent_mod  # noqa: PLC0415
        from noor.core.store import Store  # noqa: PLC0415
        from noor.system.config import Config  # noqa: PLC0415
        tmp = Path(tempfile.mkdtemp())
        cfg = Config(tmp / "settings.json")
        cfg.set("output_dir", str(tmp / "out"))
        cfg.set("allowed_folders", [str(tmp)])
        store = Store(tmp / "db.db")
        try:
            for exc, msg in ((self.oa.AuthenticationError("401"), "Clé API invalide"),
                             (self.oa.APIConnectionError("down"), "Pas de connexion")):
                for mid in (False, True):
                    self.llm._client = lambda key, base_url=None, e=exc, m=mid: self._client_raising(e, m)
                    mission = agent_mod.Mission(
                        api_key="sk-x", model="gpt-5.4-mini", cfg=cfg, store=store,
                        history=[{"role": "user", "content": "Range mes fichiers"}], cancel=threading.Event(),
                        on_text=lambda t: None, on_steps=lambda s: None, ask_scope=lambda c, d: "deny",
                        ask_action=lambda c, d: True, record_usage=lambda m_, u: None, budget_ok=lambda: "",
                        register_closer=lambda f: None)
                    with self.assertRaises(self.llm.LLMError) as cm:
                        mission.run()
                    self.assertIn(msg, cm.exception.user_message)
        finally:
            store.close()

    def test_delai_de_connexion_court(self):
        self.assertLessEqual(self.llm.CONNECT_TIMEOUT_S, 15)
        t = self.llm._timeout(60.0)
        connect = getattr(t, "connect", None)
        if connect is not None:                     # httpx installe (cas du PC)
            self.assertEqual(connect, self.llm.CONNECT_TIMEOUT_S)
            self.assertEqual(t.read, 60.0)
        else:
            self.assertEqual(t, 60.0)


class ApicheckScriptTests(unittest.TestCase):
    """Le script de verification reelle, joue contre un faux OpenAI : il doit conclure « tout est bon »."""

    def test_script_complet(self):
        from noor import apicheck  # noqa: PLC0415
        from noor.core import credentials  # noqa: PLC0415
        oa = _fake_openai_module()
        ns = types.SimpleNamespace

        class FakeOpenAI:
            def __init__(self, api_key="", base_url=None, **_kw):
                self.key, self.base_url = api_key, base_url
                self.models = ns(list=self._models)
                self.chat = ns(completions=ns(create=self._create))
                self.responses = ns(create=self._responses)
                FakeOpenAI.calls.append(self)

            calls: list = []
            n_resp = [0]

            def _responses(self, **kw):
                FakeOpenAI.n_resp[0] += 1
                deferred = any(t.get("type") == "tool_search" for t in kw.get("tools", []))
                cached = 0 if FakeOpenAI.n_resp[0] == 1 else 4096
                return ns(usage=ns(input_tokens=4000 if deferred else 5500, output_tokens=2,
                                   input_tokens_details=ns(cached_tokens=cached, cache_write_tokens=0)))

            def _models(self):
                if self.key == apicheck.FAKE_KEY:
                    raise oa.AuthenticationError("401 invalid_api_key")
                return [ns(id="gpt-5.4-nano"), ns(id="gpt-5.4-mini")]

            def _create(self, **_kw):
                if self.base_url:
                    raise oa.APIConnectionError("Connection refused")
                chunk = ns(usage=None, choices=[ns(delta=ns(content="OK"))])
                end = ns(usage=ns(prompt_tokens=12, completion_tokens=1), choices=[])

                class S:
                    def __iter__(self):
                        return iter([chunk, end])

                    def close(self):
                        pass
                return S()

        oa.OpenAI = FakeOpenAI
        tmp = tempfile.mkdtemp()
        with mock.patch.dict(sys.modules, {"openai": oa}), \
                mock.patch.dict("os.environ", {"NOOR_DATA_DIR": tmp}), \
                mock.patch.object(credentials, "get_api_key", return_value="sk-vraie-cle-de-test-123456"), \
                mock.patch("builtins.print"):
            code = apicheck.run()
        rapport = Path(tmp, "verif_api.txt").read_text(encoding="utf-8")
        self.assertEqual(code, 0, rapport)
        self.assertIn("Tout est bon", rapport)
        self.assertNotIn("sk-vraie-cle-de-test-123456", rapport)      # jamais la cle en clair
        self.assertIn("gpt-5.4-nano", rapport)                       # le modele le moins cher est choisi
        self.assertIn("[OK] 4. Mise en cache", rapport)
        self.assertIn("[OK] 5. Outils a la demande acceptes", rapport)
        self.assertIn("4000 tokens au lieu de 5500", rapport)


# ------------------------------------------------------------------ erreurs autrefois muettes
class SilentErrorTests(unittest.TestCase):
    def _fake_keyring(self, can_delete: bool):
        store = {("NOOR_V4", "openai_api_key"): "sk-secret-1234567890"}

        def delete_password(service, account):
            if not can_delete:
                raise RuntimeError("acces refuse")
            store.pop((service, account), None)
        return types.SimpleNamespace(get_password=lambda s, a: store.get((s, a)),
                                     set_password=lambda s, a, k: store.__setitem__((s, a), k),
                                     delete_password=delete_password)

    def test_oublier_la_cle_echec_signale(self):
        from noor.core import credentials  # noqa: PLC0415
        with mock.patch.object(credentials, "_keyring", return_value=self._fake_keyring(can_delete=False)):
            with self.assertRaises(credentials.CredentialError):     # avant : rien, la cle restait en place
                credentials.delete_api_key()

    def test_oublier_la_cle_reussite(self):
        from noor.core import credentials  # noqa: PLC0415
        kr = self._fake_keyring(can_delete=True)
        with mock.patch.object(credentials, "_keyring", return_value=kr):
            credentials.delete_api_key()
            self.assertIsNone(credentials.get_api_key())
            credentials.delete_api_key()                             # deja absente : pas une erreur


class RamCheckTests(unittest.TestCase):
    def test_classement_des_processus(self):
        from noor.ramcheck import classify  # noqa: PLC0415
        pyw = r"C:\Users\k\AppData\Local\NOOR\venv\Scripts\pythonw.exe"
        self.assertEqual(classify("pythonw.exe", [pyw, r"C:\NOOR_V4\noor_launcher.pyw"]), "noor")
        self.assertEqual(classify("python.exe", ["python", "-m", "noor"]), "noor")
        self.assertIsNone(classify("python.exe", ["python", "-m", "noor.ramcheck"]))   # pas la mesure elle-meme
        self.assertEqual(classify("ollama.exe", ["ollama", "serve"]), "ollama")
        self.assertEqual(classify("ollama app.exe", []), "ollama")
        self.assertEqual(classify("llama-server.exe", []), "ollama")
        self.assertIsNone(classify("chrome.exe", ["chrome"]))
        self.assertIsNone(classify("python.exe", ["python", "autre_script.py"]))


# ------------------------------------------------------------------ phase A : mise en cache
class _MissionBase(unittest.TestCase):
    def setUp(self):
        from noor.core.store import Store  # noqa: PLC0415
        from noor.system.config import Config  # noqa: PLC0415
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config(self.tmp / "settings.json")
        self.cfg.set("output_dir", str(self.tmp / "out"))
        self.cfg.set("allowed_folders", [str(self.tmp)])
        self.store = Store(self.tmp / "db.db")
        self.usage: list = []
        agent._NO_BUILTIN_SEARCH.clear()
        agent._NO_TOOL_SEARCH.clear()
        self._orig = llm._client

    def tearDown(self):
        llm._client = self._orig
        self.store.close()

    def _run(self, client, question="Bonjour", model="gpt-5.4-mini", history=None, extra=""):
        llm._client = lambda key, base_url=None: client
        agent.Mission(
            api_key="sk-x", model=model, cfg=self.cfg, store=self.store,
            history=history or [{"role": "user", "content": question}], cancel=threading.Event(),
            on_text=lambda t: None, on_steps=lambda s: None, ask_scope=lambda c, d: "always",
            ask_action=lambda c, d: True, record_usage=lambda m, u: self.usage.append(u),
            budget_ok=lambda: "", register_closer=lambda f: None, extra_instructions=extra).run()


class PromptCacheTests(_MissionBase):

    def test_debut_identique_d_un_message_a_l_autre(self):
        """Le coeur de la phase A : outils + consignes identiques, meme si l'heure et les souvenirs changent."""
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        c1, c2 = FakeClient([text_turn("A")]), FakeClient([text_turn("B")])
        self._run(c1, "Ou sont mes cours ?")
        self.store.add_memory("Ketan range ses cours dans Documents/IPSA")
        with mock.patch.object(llm, "french_now", return_value="lundi 1 janvier 2030, 23:59"):
            self._run(c2, "Ou sont mes cours d'IPSA ?", extra=llm.VOICE_RULE)
        r1, r2 = c1.requests[0], c2.requests[0]
        self.assertEqual(r1["tools"], r2["tools"])
        self.assertEqual(r1["input"][0], r2["input"][0])                 # consignes fixes identiques
        self.assertNotEqual(r1["input"][-2], r2["input"][-2])            # contexte variable different
        self.assertIn("2030", r2["input"][-2]["content"])
        self.assertIn(llm.VOICE_RULE.strip()[:30], r2["input"][-2]["content"])
        self.assertEqual(r1["extra_body"], {"prompt_cache_key": agent.PROMPT_CACHE_KEY})

    def test_historique_avant_le_contexte(self):
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        c = FakeClient([text_turn("OK")])
        hist = [{"role": "user", "content": "Q1"}, {"role": "assistant", "content": "R1"},
                {"role": "user", "content": "Q2"}]
        self._run(c, history=hist)
        roles = [i["role"] for i in c.requests[0]["input"]]
        self.assertEqual(roles, ["developer", "user", "assistant", "developer", "user"])
        self.assertEqual(c.requests[0]["input"][-1]["content"], "Q2")

    def test_etapes_suivantes_sans_consignes_renvoyees(self):
        from tests.fake_openai import FakeClient, call_turn, text_turn  # noqa: PLC0415
        c = FakeClient([call_turn("", ("list_decks", {})), text_turn("Fini.")])
        self._run(c)
        second = c.requests[1]
        self.assertEqual(second["previous_response_id"], "resp_1")
        self.assertTrue(all(i.get("type") == "function_call_output" for i in second["input"]))

    def test_tokens_en_cache_remontes(self):
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        turn = text_turn("OK")
        turn["cached"] = 900
        self._run(FakeClient([turn]))
        self.assertEqual(self.usage[-1].cached_tokens, 900)
        self.assertEqual(self.usage[-1].input_tokens, 1000)

    def test_prix_du_cache(self):
        p = costs.Pricing(Path(__file__).resolve().parents[1] / "assets" / "pricing.json")
        full, _ = p.cost_usd("gpt-5.4-mini", 1_000_000, 0)
        cached, _ = p.cost_usd("gpt-5.4-mini", 1_000_000, 0, cached_tokens=900_000)
        self.assertAlmostEqual(full, 0.75)
        self.assertAlmostEqual(cached, 0.1 * 0.75 + 0.9 * 0.075)          # ~5x moins cher
        # modele sans prix de cache dans la table : remise prudente de 50 %
        c2, _ = p.cost_usd("chat-latest", 1_000_000, 0, cached_tokens=1_000_000)
        self.assertAlmostEqual(c2, 5.0 * costs.CACHED_FALLBACK_FACTOR)
        # modele inconnu : aucune remise (on ne sous-estime jamais)
        u1, _ = p.cost_usd("gpt-9", 1_000_000, 0)
        u2, _ = p.cost_usd("gpt-9", 1_000_000, 0, cached_tokens=1_000_000)
        self.assertEqual(u1, u2)
        # ecriture dans le cache : 1,25x ; valeurs absurdes bornees
        w, _ = p.cost_usd("gpt-5.4-mini", 1_000_000, 0, cache_write_tokens=1_000_000)
        self.assertAlmostEqual(w, 0.75 * 1.25)
        b, _ = p.cost_usd("gpt-5.4-mini", 100, 0, cached_tokens=10_000)
        self.assertGreaterEqual(b, 0)

    def test_budget_affiche_la_part_en_cache(self):
        self.store.add_usage("gpt-5.4-mini", 1000, 100, 0.001, True, None, cached_tokens=800)
        st = costs.budget_status(self.store, 15.0, 0.92)
        self.assertEqual(st.cached_tokens_month, 800)
        self.assertAlmostEqual(st.cache_percent, 80.0)

    def test_mode_rapide_cle_de_cache_et_tokens(self):
        ns = types.SimpleNamespace
        seen = {}

        def create(**kw):
            seen.update(kw)
            usage = ns(prompt_tokens=2000, completion_tokens=5,
                       prompt_tokens_details=ns(cached_tokens=1536, cache_write_tokens=0))
            return iter([ns(usage=None, choices=[ns(delta=ns(content="Salut"))]), ns(usage=usage, choices=[])])

        client = ns(chat=ns(completions=ns(create=create)))
        llm._client = lambda key, base_url=None: client
        text, usage = llm.stream_chat("sk-x", "gpt-5.4-mini", [{"role": "user", "content": "hi"}],
                                      threading.Event(), lambda t: None)
        self.assertEqual(usage.cached_tokens, 1536)
        self.assertEqual(seen["extra_body"], {"prompt_cache_key": llm.PROMPT_CACHE_KEY})
        seen.clear()
        llm.stream_chat("", "gemma3:4b", [{"role": "user", "content": "hi"}], threading.Event(),
                        lambda t: None, base_url="http://localhost:11434/v1")
        self.assertNotIn("extra_body", seen)                              # rien d'OpenAI envoye a Ollama


# ------------------------------------------------------------------ phase B : outils a la demande
class ToolSearchTests(_MissionBase):
    def test_modeles_compatibles(self):
        for m, ok in (("gpt-5.4-mini", True), ("gpt-5.4", True), ("gpt-5.5", True), ("gpt-6.2-sol", True),
                      ("gpt-5.4-mini-2026-03-17", True), ("gpt-5.3", False), ("gpt-5-mini", False),
                      ("gpt-4o-mini", False), ("o4-mini", False), ("", False), ("gemma3:4b", False)):
            self.assertEqual(agent.supports_tool_search(m), ok, m)

    def test_desactive_par_defaut(self):
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        c = FakeClient([text_turn("OK")])
        self._run(c)
        tools = c.requests[0]["tools"]
        self.assertFalse(any(t.get("type") == "tool_search" for t in tools))
        self.assertFalse(any(t.get("defer_loading") for t in tools))

    def test_active_outils_rares_differes(self):
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        self.cfg.set("tool_search", True)
        c = FakeClient([text_turn("OK")])
        self._run(c)
        tools = c.requests[0]["tools"]
        deferred = {t["name"] for t in tools if t.get("defer_loading")}
        self.assertTrue(deferred and deferred <= agent.DEFERRED_TOOLS)
        self.assertIn("read_file", {t.get("name") for t in tools if not t.get("defer_loading")})
        self.assertEqual(sum(t.get("type") == "tool_search" for t in tools), 1)

    def test_ancien_modele_jamais_differe(self):
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        self.cfg.set("tool_search", True)
        c = FakeClient([text_turn("OK")])
        self._run(c, model="gpt-4o-mini")
        self.assertFalse(any(t.get("type") == "tool_search" for t in c.requests[0]["tools"]))

    def test_refus_d_openai_repli_automatique(self):
        from tests.fake_openai import FakeClient, text_turn  # noqa: PLC0415
        self.cfg.set("tool_search", True)
        c = FakeClient([text_turn("OK")], reject_tool_search=True)
        self._run(c)                                     # ne doit PAS echouer
        self.assertTrue(any(t.get("type") == "tool_search" for t in c.requests[0]["tools"]))
        self.assertFalse(any(t.get("type") == "tool_search" for t in c.requests[1]["tools"]))
        self.assertIn("gpt-5.4-mini", agent._NO_TOOL_SEARCH)
        # la recherche Internet integree n'a pas ete coupee a tort
        self.assertTrue(any(t.get("type") == "web_search" for t in c.requests[1]["tools"]))
        c2 = FakeClient([text_turn("OK")], reject_tool_search=True)
        self._run(c2)                                    # mission suivante : on ne reessaie pas
        self.assertEqual(len(c2.requests), 1)


# ------------------------------------------------------------------ couper la parole sans s'entendre soi-meme
class BargeInTests(unittest.TestCase):
    """Piece simulee : Noor parle, sa voix revient dans le micro (retard, volume variable), puis Ketan parle."""

    @staticmethod
    def _room(echo_gain, user_level=0.0, variance=0.5, seed=1, user_at=10.0, duration=20.0):
        import math  # noqa: PLC0415
        import random  # noqa: PLC0415
        from noor.core.bargein import BargeInDetector  # noqa: PLC0415
        rnd, det, dt, t, played = random.Random(seed), BargeInDetector(), 0.02, 0.0, []
        while t < duration:
            lvl = 0.0 if int(t * 3) % 7 == 0 else 0.05 + 0.3 * abs(math.sin(t * 7 + rnd.random()))
            det.played(t, dt, lvl)
            played.append((t, lvl))
            past = [lv for (tt, lv) in played if t - 0.14 <= tt <= t - 0.10] or [0.0]
            mic = math.hypot(echo_gain * max(past) * (1 - variance + 2 * variance * rnd.random()), 0.005)
            if user_level and t >= user_at:
                mic = math.hypot(mic, user_level * (0.6 + 0.8 * rnd.random()))
            if det.mic(t, mic):
                return t
            t += dt
        return None

    def test_jamais_coupe_par_son_propre_echo(self):
        # casque (echo 2 %) jusqu'a haut-parleurs tres forts (echo 150 %), echo tres irregulier
        for gain in (0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 1.5):
            for seed in range(15):
                self.assertIsNone(self._room(gain, variance=0.9, seed=seed), (gain, seed))

    def test_ketan_peut_couper_la_parole(self):
        for gain, voice in ((0.02, 0.05), (0.05, 0.1), (0.2, 0.2), (0.5, 0.4)):
            t = self._room(gain, voice, variance=0.3, seed=3)
            self.assertIsNotNone(t, (gain, voice))
            self.assertLess(t - 10.0, 2.5)                  # en moins de 2,5 s (souvent ~0,3 s)

    def test_toux_ou_claquement_ignores(self):
        from noor.core.bargein import BargeInDetector  # noqa: PLC0415
        det = BargeInDetector()
        det.played(0.0, 5.0, 0.2)
        t = 1.0
        for _ in range(int(0.2 / 0.02)):                    # bruit fort mais 200 ms seulement
            self.assertFalse(det.mic(t, 0.9))
            t += 0.02
        self.assertFalse(det.mic(t, 0.01))

    def test_voix_douce_pas_apprise_comme_echo(self):
        from noor.core.bargein import BargeInDetector  # noqa: PLC0415
        det = BargeInDetector()
        det.played(0.0, 60.0, 0.2)
        for i in range(500):                                # echo stable : 10 % du volume joue
            det.mic(i * 0.02, 0.02)
        g = det.gain
        for i in range(500, 520):                           # Ketan parle doucement (sous le seuil)
            det.mic(i * 0.02, 1.7 * g * 0.2)
        self.assertLess(det.gain, g * 1.2)                  # le seuil n'a pas grimpe pour autant

    def test_volume_lineaire(self):
        from noor.core.bargein import linear_rms  # noqa: PLC0415
        self.assertEqual(linear_rms(b""), 0.0)
        full = array.array("h", [32767, -32767] * 100).tobytes()
        self.assertAlmostEqual(linear_rms(full), 1.0, places=3)
        f = array.array("f", [0.5, -0.5] * 100).tobytes()
        self.assertAlmostEqual(linear_rms(f, is_float=True), 0.5, places=3)


if __name__ == "__main__":
    unittest.main()

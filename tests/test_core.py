"""Tests unitaires du coeur (sans interface, sans reseau). Lancer : python -m unittest discover tests"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="noor_test_")
os.environ["NOOR_DATA_DIR"] = TMP

from noor.core import costs, llm  # noqa: E402
from noor.core.store import Store  # noqa: E402
from noor.system import config as config_mod  # noqa: E402
from noor.system import log  # noqa: E402
from noor.system import paths  # noqa: E402


class ConfigTests(unittest.TestCase):
    def test_roundtrip_and_defaults(self):
        p = Path(TMP) / "cfg1.json"
        c = config_mod.Config(p)
        self.assertEqual(c.get("monthly_budget_eur"), 15.0)
        self.assertEqual(c.get("accent"), "#0A84FF")
        c.set("accent", "#FF375F")
        c2 = config_mod.Config(p)
        self.assertEqual(c2.get("accent"), "#FF375F")

    def test_unknown_key_rejected(self):
        c = config_mod.Config(Path(TMP) / "cfg2.json")
        with self.assertRaises(KeyError):
            c.set("nimporte_quoi", 1)

    def test_corrupted_file_recovers(self):
        p = Path(TMP) / "cfg3.json"
        p.write_text("{pas du json", encoding="utf-8")
        c = config_mod.Config(p)
        self.assertEqual(c.get("monthly_budget_eur"), 15.0)
        self.assertTrue(p.with_suffix(".corrompu.json").exists())

    def test_listener_called(self):
        c = config_mod.Config(Path(TMP) / "cfg4.json")
        seen = []
        c.on_change(lambda k, v: seen.append((k, v)))
        c.set("chat_veil", 0.3)
        self.assertEqual(seen, [("chat_veil", 0.3)])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(TMP) / f"db_{self._testMethodName}.db"
        self.s = Store(self.path)

    def tearDown(self):
        self.s.close()

    def test_message_saved_before_api_and_survives_restart(self):
        cid = self.s.create_conversation()
        uid = self.s.add_message(cid, "user", "Bonjour", "sent")
        aid = self.s.add_message(cid, "assistant", "", "pending")
        self.s.update_message(aid, content="Bon", status="streaming")
        self.s.close()
        s2 = Store(self.path)
        self.assertEqual(s2.recover_interrupted(), 1)
        msgs = s2.messages(cid)
        self.assertEqual([m.id for m in msgs], [uid, aid])
        self.assertEqual(msgs[0].content, "Bonjour")
        self.assertEqual(msgs[1].status, "interrupted")
        self.assertEqual(msgs[1].content, "Bon")
        s2.close()
        self.s = Store(self.path)

    def test_context_skips_failed_and_truncates(self):
        cid = self.s.create_conversation()
        self.s.add_message(cid, "user", "a" * 100, "sent")
        a1 = self.s.add_message(cid, "assistant", "reponse", "done")
        self.s.add_message(cid, "user", "b" * 100, "sent")
        self.s.add_message(cid, "assistant", "", "error")
        self.s.add_message(cid, "user", "c" * 100, "sent")
        target = self.s.add_message(cid, "assistant", "", "pending")
        ctx = self.s.context_for(cid, target, max_chars=10_000)
        self.assertEqual([m["role"] for m in ctx], ["user", "assistant", "user", "user"])
        ctx_small = self.s.context_for(cid, target, max_chars=150)
        self.assertEqual(ctx_small[-1]["content"], "c" * 100)
        self.assertLessEqual(len(ctx_small), 2)
        self.assertTrue(a1)

    def test_search_rename_delete(self):
        cid = self.s.create_conversation()
        self.s.add_message(cid, "user", "parle-moi du gradient", "sent")
        other = self.s.create_conversation()
        self.s.rename_conversation(other, "Recette")
        self.assertEqual([c.id for c in self.s.conversations("gradient")], [cid])
        self.assertEqual([c.id for c in self.s.conversations("Recette")], [other])
        self.s.delete_conversation(cid)
        self.assertEqual(self.s.messages(cid), [])

    def test_edit_truncates(self):
        cid = self.s.create_conversation()
        u1 = self.s.add_message(cid, "user", "1", "sent")
        self.s.add_message(cid, "assistant", "r1", "done")
        self.s.add_message(cid, "user", "2", "sent")
        self.s.delete_messages_after(cid, u1)
        self.assertEqual(len(self.s.messages(cid)), 1)

    def test_integrity(self):
        self.assertTrue(self.s.integrity_ok())


class CostTests(unittest.TestCase):
    def setUp(self):
        self.p = costs.Pricing(paths.asset("pricing.json"))

    def test_price_lookup_with_dated_model(self):
        self.assertIsNotNone(self.p.price_for("gpt-4o-mini"))
        self.assertEqual(self.p.price_for("gpt-4o-mini-2024-07-18"), self.p.price_for("gpt-4o-mini"))
        self.assertIsNone(self.p.price_for("modele-inconnu"))

    def test_cost_computation(self):
        cost, known = self.p.cost_usd("gpt-4o-mini", 1_000_000, 0)
        self.assertTrue(known)
        self.assertAlmostEqual(cost, self.p.price_for("gpt-4o-mini")[0])
        # modele inconnu : compte au tarif le plus cher (avant : 0 EUR, le budget ne bloquait jamais)
        cost, known = self.p.cost_usd("inconnu", 1_000_000, 0)
        self.assertFalse(known)
        self.assertAlmostEqual(cost, max(p[0] for p in self.p.table.values()))

    def test_budget_and_alerts(self):
        s = Store(Path(TMP) / "budget.db")
        s.add_usage("gpt-4o-mini", 0, 0, 8.0, True, None)  # 8 $
        st = costs.budget_status(s, 15.0, 1.0)
        self.assertAlmostEqual(st.month_eur, 8.0)
        self.assertFalse(st.exhausted)
        self.assertEqual(costs.new_alerts(st.percent, []), [50])
        s.add_usage("gpt-4o-mini", 0, 0, 7.5, True, None)
        st = costs.budget_status(s, 15.0, 1.0)
        self.assertTrue(st.exhausted)
        self.assertEqual(costs.new_alerts(st.percent, [50]), [75, 90, 100])
        s.close()


class RouterTests(unittest.TestCase):
    def test_routing(self):
        self.assertEqual(llm.choose_model("salut", "big", "small", True), "small")
        self.assertEqual(llm.choose_model("explique le gradient", "big", "small", True), "big")
        self.assertEqual(llm.choose_model("x" * 400, "big", "small", True), "big")
        self.assertEqual(llm.choose_model("salut", "big", "small", False), "big")
        self.assertEqual(llm.choose_model("salut", "", "", True), llm.FALLBACK_MODEL)
        self.assertEqual(llm.choose_model("salut", "", "small", True), "small")

    def test_system_prompt_is_french(self):
        self.assertIn("français", llm.system_prompt())
        self.assertIn("Sois bref", llm.system_prompt("Sois bref"))
        self.assertIn("decembre", llm.french_now(datetime(2026, 12, 2, 23, 0)))


class LogTests(unittest.TestCase):
    def test_secret_masking(self):
        raw = "cle=sk-proj-ABCDEFGHIJKLMNOP123456 api_key: sk-zzzzzzzzzzzz Authorization: Bearer abc.def"
        masked = log.mask_secrets(raw)
        self.assertNotIn("ABCDEFGHIJKLMNOP", masked)
        self.assertNotIn("zzzzzzzzzzzz", masked)
        self.assertNotIn("abc.def", masked)

    def test_filter_on_record(self):
        rec = logging.LogRecord("t", logging.INFO, __file__, 1, "key %s", ("sk-1234567890abcdef",), None)
        log.SecretFilter().filter(rec)
        self.assertNotIn("1234567890abcdef", rec.getMessage())


class PricingFileTests(unittest.TestCase):
    def test_pricing_file_valid_json(self):
        data = json.loads(paths.asset("pricing.json").read_text(encoding="utf-8"))
        self.assertIn("_note", data)


if __name__ == "__main__":
    unittest.main()


class ThemeTests(unittest.TestCase):
    def test_stylesheet_is_pure_ascii(self):
        """Une seule propriete CSS accentuee (ex. 'sélection-...') casse tout le style de l'interface."""
        src = (Path(__file__).resolve().parents[1] / "noor/ui/theme.py").read_text(encoding="utf-8")
        css = src[src.index("def stylesheet"):]
        bad = [line for line in css.splitlines() if any(ord(c) > 127 for c in line)]
        self.assertEqual(bad, [])

    def test_no_translucent_child_widgets(self):
        """WA_TranslucentBackground sur un widget enfant perce la fenetre (le bureau apparait a travers)."""
        src = (Path(__file__).resolve().parents[1] / "noor/ui/chat.py").read_text(encoding="utf-8")
        self.assertNotIn("WA_TranslucentBackground", src)


class ScheduleTests(unittest.TestCase):
    def test_next_runs(self):
        from noor.core import schedule as sc
        now = datetime(2026, 12, 4, 10, 30)  # vendredi
        self.assertEqual(datetime.fromtimestamp(sc.next_run("daily", "08:00", after=now)), datetime(2026, 12, 5, 8, 0))
        self.assertEqual(datetime.fromtimestamp(sc.next_run("daily", "11:00", after=now)), datetime(2026, 12, 4, 11, 0))
        self.assertEqual(datetime.fromtimestamp(sc.next_run("weekly", "08:00", 0, after=now)), datetime(2026, 12, 7, 8))
        self.assertEqual(datetime.fromtimestamp(sc.next_run("weekdays", "09:00", after=now)), datetime(2026, 12, 7, 9))
        self.assertEqual(datetime.fromtimestamp(sc.next_run("hourly", "00:15", after=now)), datetime(2026, 12, 4, 11, 15))
        self.assertEqual(datetime.fromtimestamp(sc.next_run("once", "18:00", date="2026-12-24", after=now)),
                         datetime(2026, 12, 24, 18))
        self.assertEqual(sc.next_run("once", "08:00", date="2026-12-01", after=now), 0.0)
        with self.assertRaises(sc.ScheduleError):
            sc.next_run("daily", "25:00", after=now)
        self.assertIn("lundi", sc.describe("weekly", "08:00", 0, ""))

    def test_store_schedules_and_attachments(self):
        s = Store(Path(TMP) / "sched.db")
        sid = s.add_schedule("Tri", "Range mes telechargements", "weekly", "08:00", 0, "", 123.0)
        s.update_schedule(sid, enabled=0, last_run=5.0)
        sc = s.schedules()[0]
        self.assertFalse(sc.enabled)
        self.assertEqual(sc.last_run, 5.0)
        self.assertTrue(s.delete_schedule(sid))
        cid = s.create_conversation()
        uid = s.add_message(cid, "user", "regarde", "sent", attachments='["C:/a.png"]')
        aid = s.add_message(cid, "assistant", "", "pending")
        self.assertEqual(s.last_user_message_before(cid, aid).id, uid)
        self.assertIn("a.png", s.message(uid).attachments)
        s.close()


class AudioTests(unittest.TestCase):
    def test_wav_level_and_speakable(self):
        import math as _m
        from noor.core import audio
        pcm = array_pcm = b"".join(int(12000 * _m.sin(i / 8)).to_bytes(2, "little", signed=True) for i in range(16000))
        wav = Path(TMP) / "t.wav"
        audio.write_wav(wav, pcm, 16000)
        self.assertAlmostEqual(audio.duration_s(wav), 1.0, places=2)
        self.assertGreater(audio.rms_level(array_pcm), 0.3)
        self.assertEqual(audio.rms_level(b"\x00\x00" * 100), 0.0)
        txt = audio.speakable("## Titre\n**Gras** et `code` [lien](https://x.fr)\n```py\nprint(1)\n```\n- point")
        self.assertNotIn("**", txt)
        self.assertNotIn("https", txt)
        self.assertNotIn("print", txt)
        long = audio.speakable("Phrase. " * 300, limit=100)
        self.assertLess(len(long), 160)
        import array as _a
        f = _a.array("f", [0.5, -0.5, 2.0]).tobytes()
        self.assertEqual(len(audio.float32_to_int16(f)), 6)


class AudioApiTests(unittest.TestCase):
    def test_transcribe_and_synthesize_with_fallback(self):
        from types import SimpleNamespace as NS
        from noor.core import audio
        calls = []

        def tr_create(model, file, language):
            calls.append(model)
            if model == "gpt-4o-mini-transcribe":
                raise RuntimeError("Error code: 404 - model not found")
            return NS(text=" Bonjour Noor ")

        def sp_create(**kw):
            calls.append(kw["model"])
            return NS(content=b"ID3fake")

        orig = llm._client
        llm._client = lambda key: NS(audio=NS(transcriptions=NS(create=tr_create), speech=NS(create=sp_create)))
        try:
            wav = Path(TMP) / "v.wav"
            audio.write_wav(wav, b"\x00\x00" * 1600, 16000)
            self.assertEqual(audio.transcribe("sk-x", wav), ("Bonjour Noor", "whisper-1"))
            out = Path(TMP) / "v.mp3"
            self.assertEqual(audio.synthesize("sk-x", "Salut", "nova", out), "gpt-4o-mini-tts")
            self.assertEqual(out.read_bytes(), b"ID3fake")
        finally:
            llm._client = orig


class StreamingSpeechTests(unittest.TestCase):
    def test_ready_cut(self):
        from noor.core.audio import ready_cut
        self.assertEqual(ready_cut("Salut. Ca va", False), 0)                     # trop court : on attend
        t = "Le gradient indique la plus forte pente. Il est orthogonal aux lignes de niv"
        cut = ready_cut(t, False)
        self.assertEqual(t[:cut], "Le gradient indique la plus forte pente.")
        self.assertEqual(ready_cut("fin sans point", True), len("fin sans point"))
        self.assertEqual(ready_cut("3.5 est un nombre decimal sans fin de phrase ici", False), 0)

    def test_goodbye(self):
        from noor.core.audio import is_goodbye
        for t in ("Au revoir.", "c'est tout", "Merci, c'est bon !", "stop", "à plus"):
            self.assertTrue(is_goodbye(t), t)
        for t in ("stop la musique et dis-moi la météo", "au revoir en anglais ça se dit comment ?", ""):
            self.assertFalse(is_goodbye(t), t)


class VoiceRuleTests(unittest.TestCase):
    def test_voice_rule_reaches_both_paths(self):
        src = (Path(__file__).resolve().parents[1] / "noor" / "core" / "engine.py").read_text(encoding="utf-8")
        self.assertIn("llm.VOICE_RULE if job.voice", src)
        self.assertIn("extra_instructions=llm.VOICE_RULE", src)


class RealtimeTests(unittest.TestCase):
    def test_session_update(self):
        from noor.core import realtime as rt
        ev = rt.session_update("gpt-realtime-2.1-mini", "marin", "consignes", barge_in=False)
        s = ev["session"]
        self.assertEqual(ev["type"], "session.update")
        self.assertEqual(s["type"], "realtime")
        self.assertEqual(s["audio"]["input"]["format"], {"type": "audio/pcm", "rate": 24000})
        self.assertFalse(s["audio"]["input"]["turn_detection"]["interrupt_response"])
        self.assertEqual({t["name"] for t in s["tools"]}, {"agir_sur_le_pc", "terminer_conversation"})
        self.assertNotIn("noise_reduction", rt.session_update("m", "v", "i", True, False)["session"]["audio"]["input"])

    def test_usage_cost(self):
        from noor.core import realtime as rt
        usage = {"input_tokens": 1600, "output_tokens": 1300,
                 "input_token_details": {"text_tokens": 1000, "audio_tokens": 600,
                                         "cached_tokens_details": {"text_tokens": 400, "audio_tokens": 0}},
                 "output_token_details": {"text_tokens": 100, "audio_tokens": 1200}}
        i, o, cost, known = rt.usage_cost("gpt-realtime-2.1-mini", usage)
        expected = (600 * 0.6 + 400 * 0.06 + 600 * 10 + 100 * 2.4 + 1200 * 20) / 1e6
        self.assertEqual((i, o, known), (1600, 1300, True))
        self.assertAlmostEqual(cost, expected)
        self.assertLess(cost, 0.05)          # une minute de conversation : quelques centimes

    def test_function_calls(self):
        from noor.core import realtime as rt
        resp = {"output": [{"type": "message"},
                           {"type": "function_call", "call_id": "c1", "name": "agir_sur_le_pc",
                            "arguments": "{\"demande\": \"libere la RAM\"}"},
                           {"type": "function_call", "call_id": "c2", "name": "terminer_conversation",
                            "arguments": "pas du json"}]}
        self.assertEqual(rt.function_calls(resp), [("c1", "agir_sur_le_pc", {"demande": "libere la RAM"}),
                                                   ("c2", "terminer_conversation", {})])

    def test_audio_conversion(self):
        import array
        from noor.core import realtime as rt
        mono = array.array("h", [0, 1000, -1000, 32767] * 60).tobytes()       # 240 echantillons a 24 kHz
        out = rt.from_api(mono, 48000, 2, False)                             # haut-parleur 48 kHz stereo
        self.assertEqual(len(out), 240 * 2 * 2 * 2)
        back = rt.to_api(out, 48000, 2, False)
        self.assertEqual(back, mono)                                         # aller-retour sans perte
        f = rt.from_api(mono, 24000, 1, True)
        self.assertEqual(len(f), 240 * 4)
        a, b = array.array("h"), array.array("h")
        a.frombytes(rt.to_api(f, 24000, 1, True))
        b.frombytes(mono)
        self.assertTrue(all(abs(x - y) <= 1 for x, y in zip(a, b)))           # flottant : arrondi pres
        self.assertEqual(rt.to_api(b"", 44100, 2, False), b"")

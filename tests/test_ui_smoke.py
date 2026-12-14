"""Tests de demarrage de l'interface et tests SIMULES du moteur (faux fournisseur, aucun appel reseau).

Ignores automatiquement si PySide6 n'est pas installe. Lances par l'installateur sur Windows.
"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NOOR_DATA_DIR"] = tempfile.mkdtemp(prefix="noor_ui_test_")

try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except Exception:  # pragma: no cover
    HAVE_QT = False


def _wait(cond, timeout=5.0):
    app = QApplication.instance()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@unittest.skipUnless(HAVE_QT, "PySide6 absent")
class UiAndEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from noor.core import credentials, llm
        from noor.core.costs import Pricing
        from noor.core.engine import ChatEngine
        from noor.core.store import Store
        from noor.system import paths
        from noor.system.config import Config

        cls.app = QApplication.instance() or QApplication([])
        paths.ensure_dirs()
        cls.cfg = Config(paths.config_file())
        cls.store = Store(paths.db_file())
        cls.pricing = Pricing(paths.asset("pricing.json"))
        cls.engine = ChatEngine(cls.store, cls.cfg, cls.pricing)
        cls.cfg.set("agent_enabled", False)  # tests 1 a 3 : mode discussion simple
        cls.out_dir = Path(os.environ["NOOR_DATA_DIR"]) / "resultats"
        cls.cfg.set("output_dir", str(cls.out_dir))
        cls.cfg.set("allowed_folders", [os.environ["NOOR_DATA_DIR"]])
        cls.cfg.set("music_popup", False)     # la vraie musique du PC ne doit pas perturber les tests

        # Faux fournisseur : diffuse lentement et respecte l'annulation.
        cls._orig_stream = llm.stream_chat
        cls._orig_key = credentials.get_api_key

        def fake_stream(api_key, model, messages, cancel, on_text, register_closer=None, reasoning_effort="", **_kw):
            text = ""
            words = (["[[AGENT]]"] if cls.fast_reply == "agent" else
                     ["Bonjour", " Ketan", ", ceci", " est", " un", " test", "."] * 3)
            for word in words:
                if cancel.is_set():
                    raise llm.Cancelled()
                text += word
                on_text(text)
                time.sleep(0.03)
            return text, llm.Usage(100, 20, True)

        cls.fast_reply = "text"
        llm.stream_chat = fake_stream
        credentials.get_api_key = lambda: "sk-test-simule-0000000000"

    @classmethod
    def tearDownClass(cls):
        from noor.core import credentials, llm
        llm.stream_chat = cls._orig_stream
        credentials.get_api_key = cls._orig_key
        llm._client = cls._orig_client

    _orig_client = None

    def test_1_message_saved_and_answered(self):
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Salut")
        msgs = self.store.messages(cid)
        self.assertEqual(msgs[0].content, "Salut")          # sauvegarde AVANT la reponse
        self.assertTrue(_wait(lambda: self.store.messages(cid)[1].status == "done"))
        final = self.store.messages(cid)[1]
        self.assertIn("Ketan", final.content)
        self.assertTrue(final.model)

    def test_2_queue_and_stop(self):
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Premier")
        self.engine.send(cid, "Deuxieme")
        self.assertEqual(self.engine.queued_count(), 1)
        self.assertTrue(_wait(lambda: bool(self.engine.text_of(self.store.messages(cid)[1].id))))
        t0 = time.monotonic()
        self.engine.stop()
        self.assertLess(time.monotonic() - t0, 0.5)          # Stop en moins de 500 ms
        self.assertFalse(self.engine.busy)
        statuses = [m.status for m in self.store.messages(cid) if m.role == "assistant"]
        self.assertEqual(statuses, ["stopped", "stopped"])
        _wait(lambda: False, 1.0)  # le thread annule se termine sans modifier le statut
        statuses = [m.status for m in self.store.messages(cid) if m.role == "assistant"]
        self.assertEqual(statuses, ["stopped", "stopped"])

    def test_3_budget_blocks_calls(self):
        self.cfg.set("monthly_budget_eur", 0.0001)
        self.store.add_usage("gpt-4o-mini", 0, 0, 1.0, True, None)
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Bloque ?")
        self.assertTrue(_wait(lambda: self.store.messages(cid)[1].status == "error"))
        self.assertIn("Budget", self.store.messages(cid)[1].error)
        self.cfg.set("monthly_budget_eur", 15.0)

    def test_5_agent_mission_with_permission_card(self):
        from noor.core import llm
        from tests.fake_openai import FakeClient, call_turn, text_turn

        type(self)._orig_client = llm._client
        client = FakeClient([
            call_turn("Je cree le tableau.", ("create_excel", {"path": "budget.xlsx", "sheets": [
                {"name": "Budget", "rows": [["Poste", "Montant"], ["Loyer", "500"]]}]})),
            text_turn("Tableau cree."),
        ])
        llm._client = lambda key: client
        self.cfg.set("agent_enabled", True)
        self.cfg.set("fast_mode", False)
        self.cfg.set("perm_write", "ask")
        asked = []
        self.engine.permission_requested.connect(lambda c, k, cat, d: asked.append((k, cat)))
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Fais-moi un tableau de budget")
        self.assertTrue(_wait(lambda: bool(asked)))
        self.assertEqual(asked[0], ("scope", "write"))
        self.engine.answer_permission("mission")
        self.assertTrue(_wait(lambda: self.store.messages(cid)[1].status == "done"))
        msg = self.store.messages(cid)[1]
        self.assertTrue((self.out_dir / "budget.xlsx").exists())
        self.assertIn("budget.xlsx", msg.files)
        self.assertIn("done", msg.steps)
        self.assertIn("Tableau cree", msg.content)
        self.cfg.set("agent_enabled", False)

    def test_6_stop_during_permission_wait(self):
        from noor.core import llm
        from tests.fake_openai import FakeClient, call_turn

        type(self)._orig_client = type(self)._orig_client or llm._client
        client = FakeClient([call_turn("", ("write_text_file", {"path": "x.txt", "content": "x"}))])
        llm._client = lambda key: client
        self.cfg.set("agent_enabled", True)
        self.cfg.set("fast_mode", False)
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Ecris un fichier")
        self.assertTrue(_wait(lambda: self.engine.pending_permission is not None))
        self.engine.stop()
        self.assertFalse(self.engine.busy)
        self.assertIsNone(self.engine.pending_permission)
        self.assertEqual(self.store.messages(cid)[1].status, "stopped")
        self.assertFalse((self.out_dir / "x.txt").exists())
        self.cfg.set("agent_enabled", False)

    def test_7_fast_mode_answers_directly(self):
        self.cfg.set("agent_enabled", True)
        self.cfg.set("fast_mode", True)
        type(self).fast_reply = "text"
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Explique le gradient")
        self.assertTrue(_wait(lambda: self.store.messages(cid)[1].status == "done"))
        self.assertIn("Ketan", self.store.messages(cid)[1].content)
        self.cfg.set("agent_enabled", False)

    def test_8_fast_mode_escalates_to_agent(self):
        from noor.core import llm
        from tests.fake_openai import FakeClient, text_turn

        type(self)._orig_client = type(self)._orig_client or llm._client
        client = FakeClient([text_turn("Voici les actualites du jour.")])
        llm._client = lambda key: client
        self.cfg.set("agent_enabled", True)
        self.cfg.set("fast_mode", True)
        type(self).fast_reply = "agent"
        cid = self.engine.new_conversation()
        self.engine.send(cid, "Quelles sont les actus aujourd'hui ?")
        self.assertTrue(_wait(lambda: self.store.messages(cid)[1].status == "done"))
        msg = self.store.messages(cid)[1]
        self.assertIn("actualites", msg.content)
        self.assertNotIn("[[AGENT]]", msg.content)
        self.assertEqual(len(client.requests), 1)
        type(self).fast_reply = "text"
        self.cfg.set("agent_enabled", False)

    def test_4_interface_builds_and_morphs(self):
        from noor.app import Controller
        c = Controller(self.app, self.cfg, self.store, self.pricing, self.engine)
        isl = c.island
        self.assertEqual(isl.state, "compact")
        self.assertLessEqual(isl.height(), 40)                # la pilule reste petite
        for _ in range(6):                                    # detection du survol sans erreur
            isl._poll_hover()
        self.assertFalse(isl._hovering or isl.height() > 46)
        # la pilule laisse passer les clics quand on la survole en passant ; elle ne devient cliquable
        # qu'apres ~1 s immobile dessus
        import noor.ui.island as island_mod
        from PySide6.QtCore import QPoint
        centre = isl._target_rect("compact", hover=False).center()
        cursor = {"pos": QPoint(centre)}

        class FakeCursor:
            @staticmethod
            def pos():
                return QPoint(cursor["pos"])
        real_cursor = island_mod.QCursor
        island_mod.QCursor = FakeCursor
        try:
            t0 = time.monotonic()
            while time.monotonic() - t0 < 0.5:               # passage rapide : rien n'est capte
                isl._poll_hover()
                cursor["pos"] = QPoint(centre.x() + (int((time.monotonic() - t0) * 100) % 30) - 15, centre.y())
                time.sleep(0.05)
            self.assertFalse(isl._hovering)
            self.assertLess(isl._fade_target, 0.5)            # souris proche : la pilule s'efface (on voit derriere)
            cursor["pos"] = QPoint(centre)
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.3 and not isl._hovering:   # immobile ~1 s : cliquable
                isl._poll_hover()
                time.sleep(0.05)
            self.assertTrue(isl._hovering)
            self.assertFalse(isl._click_through)
            self.assertEqual(isl._fade_target, 1.0)            # cliquable : elle reapparait
            _wait(lambda: isl._anim.state() != isl._anim.State.Running, 1)
            cursor["pos"] = QPoint(centre.x(), centre.y() + 300)  # on s'en va : les clics passent de nouveau
            isl._poll_hover()
            self.assertFalse(isl._hovering)
            self.assertTrue(isl._click_through)
            self.assertEqual(isl._fade_target, 1.0)
            _wait(lambda: isl._anim.state() != isl._anim.State.Running, 1)
        finally:
            island_mod.QCursor = real_cursor
        settings = isl.panel.settings
        for i in range(settings.stack.count()):               # chaque page de reglages se construit
            settings.nav.setCurrentRow(i)
        settings.refresh()
        isl.set_state("expanded", animate=False)             # l'onglet doit etre visible pour mesurer
        isl.panel.show_page(2)                               # onglet Mon PC : mesures reelles
        self.assertTrue(isl.panel.mypc.isVisible())
        self.assertTrue(_wait(lambda: isl.panel.mypc.cpu.big.text() != "--", 20))
        isl.panel.show_page(0)                               # onglet cache -> la collecte s'arrete
        self.assertTrue(isl.panel.mypc._stop.is_set())
        isl.collapse()
        # pieces jointes : une image collee est reduite et apparait dans la barre
        from PySide6.QtGui import QImage
        img = QImage(2400, 1200, QImage.Format.Format_RGB32)
        img.fill(0x336699)
        isl.panel.chat.composer.image_pasted.emit(img)
        self.assertEqual(len(isl.panel.chat.attach_bar.files), 1)
        saved = QImage(isl.panel.chat.attach_bar.files[0])
        self.assertLessEqual(max(saved.width(), saved.height()), 1600)
        isl.panel.chat.attach_bar.take()
        # missions programmees : une mission en retard est lancee dans sa conversation dediee
        import time as _t
        self.cfg.set("agent_enabled", False)
        self.store.add_schedule("Test", "Dis bonjour", "daily", "08:00", 0, "", _t.time() - 5)
        c.run_due_schedules()
        conv = next(x for x in self.store.conversations() if x.title == "Missions programmées")
        self.assertIn("Dis bonjour", self.store.messages(conv.id)[0].content)
        self.assertGreater(self.store.schedules()[0].next_run, _t.time())
        _wait(lambda: not self.engine.busy, 5)
        isl.set_state("expanded", animate=False)
        self.assertTrue(isl.panel.isVisible())
        self.assertGreater(isl.width(), 600)
        isl.panel.show_page(1)
        isl.panel.show_page(0)
        isl.collapse()
        self.assertFalse(isl.panel.isVisible())
        self.cfg.set("accent", "#FF375F")
        self.cfg.set("avatar_size", 100)
        self.assertEqual(c.avatar.width(), 100 + 28)
        # « Regarde mon ecran » : une capture est jointe et Noor s'ouvre sur la discussion
        c.capture_screen()
        self.assertTrue(_wait(lambda: bool(isl.panel.chat.attach_bar.files), 5))
        self.assertTrue(isl.expanded)
        isl.panel.chat.attach_bar.take()
        isl.panel.chat.composer.clear()
        # stop d'urgence complet (mission + voix) sans erreur, meme sans rien en cours
        c.stop_all()
        self.assertFalse(c.voice.listening)
        # onglet Revisions : une seance complete au clavier
        self.store.add_cards("Test", [("2+2 ?", "4"), ("Capitale ?", "Paris")])
        isl.set_state("expanded", animate=False)
        isl.panel.show_page(3)
        sp = isl.panel.study
        sp.start("Test")
        self.assertEqual(sp.stack.currentIndex(), 1)
        sp._reveal()
        self.assertEqual(sp.answer.text(), "4")
        sp._grade(2)
        sp._reveal()
        sp._grade(0)                                          # ratee : revient en fin de seance
        self.assertEqual(len(sp.queue), 3)
        sp._reveal()
        sp._grade(2)
        self.assertIn("terminée", sp.front.text())
        self.assertEqual(self.store.decks()[0]["due"], 0)
        sp.refresh()
        isl.panel.show_page(0)
        isl.collapse()
        # pilule : minuteur Pomodoro puis musique
        isl.start_pomodoro(25, 5)
        self.assertTrue(isl._compact_text().startswith("Révision  2"))
        isl.start_pomodoro(0, 0)
        isl._music = {"app": "Spotify", "artist": "Daft Punk", "title": "One More Time", "playing": True}
        self.assertFalse(isl._compact_text().startswith("♪"))       # replie : l'heure, pas le titre
        isl._hovering = True
        self.assertEqual(isl._compact_text(), "♪ One More Time · Daft Punk")
        isl._hovering = False
        isl.repaint()
        # animation « nouveau titre » : s'ouvre puis se replie
        self.cfg.set("music_popup", True)
        isl._music_since = 0.0                               # fin du delai de demarrage
        isl._show_music_popup("track")
        if isl.state == "music":
            isl.repaint()
            isl._end_music_popup(force=True)
        self.assertNotEqual(isl.state, "music")
        self.cfg.set("music_popup", False)
        self.assertIsNotNone(isl._vivid_color(isl._logo))
        isl._music = None
        # carte « texte selectionne »
        card = c.selection.card
        card.open_for("Le gradient est orthogonal aux lignes de niveau.", 0)
        self.assertTrue(card.isVisible())
        self.assertIn("gradient", card.preview.text())
        card.close()
        # economie de memoire : longue discussion -> seuls les derniers messages sont affiches
        chat = isl.panel.chat
        big = self.store.create_conversation("Longue")
        for i in range(60):
            self.store.add_message(big, "user" if i % 2 == 0 else "assistant", f"message {i}", "done")
        chat.open(big)
        self.assertEqual(len(chat.messages.bubbles), chat.VISIBLE_MESSAGES)
        self.assertIsNotNone(chat.messages._older_btn)
        chat.open(big, show_all=True)
        self.assertEqual(len(chat.messages.bubbles), 60)
        # replie et inactif : bulles et images liberees, puis tout revient a l'ouverture
        isl.collapse()
        before, after = c.trim_memory(force=True)
        self.assertEqual(len(chat.messages.bubbles), 0)
        isl.set_state("expanded", animate=False)
        isl.panel.show_page(0)
        self.assertTrue(_wait(lambda: len(chat.messages.bubbles) == chat.VISIBLE_MESSAGES, 3))
        isl.collapse()
        # conversation naturelle : les evenements du serveur s'ecrivent dans la discussion (sans reseau)
        rv = c.rt
        rv._conv = isl.panel.chat.ensure_conversation()
        rv.conversation = True
        rv._on_event({"type": "input_audio_buffer.committed", "item_id": "u1"})
        rv._on_event({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                      "transcript": "Salut Noor"})
        rv._on_event({"type": "response.output_audio_transcript.done", "item_id": "a1", "transcript": "Salut !"})
        rv._on_event({"type": "response.done", "response": {"usage": {}, "output": [
            {"type": "function_call", "call_id": "c9", "name": "terminer_conversation", "arguments": "{}"}]}})
        msgs = self.store.messages(rv._conv)
        self.assertEqual([m.content for m in msgs[-2:]], ["Salut Noor", "Salut !"])
        self.assertTrue(_wait(lambda: not rv.conversation, 3))   # « au revoir » : la conversation se ferme
        self.assertEqual(rv.state, "")
        # pages de reglages Voix et Planification construites
        names = [settings.nav.item(i).text().strip() for i in range(settings.nav.count())]
        self.assertIn("Voix", names)
        self.assertIn("Planification", names)
        c.shutdown()


if __name__ == "__main__":
    unittest.main()

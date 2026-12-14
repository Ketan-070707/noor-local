"""Tests REELS des outils (fichiers, documents, Python, extraction HTML). Aucun appel reseau."""
from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path

from noor.tools import BY_NAME, ToolContext, ToolError
from noor.tools.web import _TextExtractor

try:
    import docx  # noqa: F401
    import openpyxl  # noqa: F401
    import pptx  # noqa: F401
    import pypdf  # noqa: F401
    import reportlab  # noqa: F401
    HAVE_DOCS = True
except Exception:  # pragma: no cover
    HAVE_DOCS = False


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="noor_tools_"))
        self.allowed = self.tmp / "autorise"
        self.allowed.mkdir()
        self.asked: list[str] = []
        self.answer = True
        self.ctx = ToolContext(allowed_roots=[self.allowed], output_dir=self.allowed / "Noor",
                               cancel=threading.Event(), ask=self._ask, python_exe=sys.executable)

    def _ask(self, cat, detail):
        self.asked.append(detail)
        return self.answer

    def call(self, name, **args):
        return BY_NAME[name].run(self.ctx, **args)

    def test_write_read_list_find_move(self):
        out = self.call("write_text_file", path="notes/cours.md", content="# Gradient\nnabla f")
        self.assertIn("cours.md", out)
        with self.assertRaises(ToolError):  # pas d'ecrasement silencieux
            self.call("write_text_file", path="notes/cours.md", content="x")
        self.assertIn("nabla", self.call("read_file", path=str(self.allowed / "Noor/notes/cours.md")))
        self.assertIn("cours.md", self.call("list_folder", path=str(self.allowed / "Noor/notes")))
        self.assertIn("cours.md", self.call("find_files", query="cours"))
        self.assertIn("cours.md", self.call("find_files", query="*.md"))
        self.call("make_folder", path=str(self.allowed / "Rangement"))
        self.call("move_path", source=str(self.allowed / "Noor/notes/cours.md"), destination=str(self.allowed / "Rangement"))
        self.assertTrue((self.allowed / "Rangement/cours.md").exists())

    def test_write_outside_allowed_is_refused(self):
        with self.assertRaises(ToolError):
            self.call("write_text_file", path=str(self.tmp / "dehors.txt"), content="non")
        self.assertFalse((self.tmp / "dehors.txt").exists())

    def test_trash_asks_confirmation(self):
        f = self.allowed / "a_jeter.txt"
        f.write_text("x")
        self.answer = False
        with self.assertRaises(ToolError):
            self.call("delete_to_trash", path=str(f))
        self.assertTrue(f.exists())
        self.assertTrue(self.asked)

    @unittest.skipUnless(HAVE_DOCS, "bibliotheques documents absentes")
    def test_documents_are_real_files(self):
        blocks = [
            {"type": "heading", "text": "Introduction", "level": 1},
            {"type": "paragraph", "text": "Le **gradient** donne la direction de *plus forte pente* : é è à œ €."},
            {"type": "bullets", "items": ["point 1", "point 2"]},
            {"type": "numbered", "items": ["etape 1", "etape 2"]},
            {"type": "table", "rows": [["x", "f(x)"], ["1", "2"], ["2", "4"]]},
            {"type": "code", "text": "def f(x):\n    return x**2"},
        ]
        self.call("create_word", path="fiche", title="Fiche Ma211", blocks=blocks)
        self.call("create_pdf", path="fiche.pdf", title="Fiche Ma211", blocks=blocks)
        self.call("create_excel", path="notes.xlsx", sheets=[
            {"name": "Notes", "rows": [["Matiere", "Note", "Coef"], ["Maths", "14,5", "3"], ["Physique", "12", "2"],
                                        ["Moyenne", "=SUMPRODUCT(B2:B3,C2:C3)/SUM(C2:C3)", ""]]}])
        self.call("create_powerpoint", path="expose.pptx", title="Expose", subtitle="IPSA",
                  slides=[{"title": "Plan", "bullets": ["A", "B"], "notes": "dire bonjour"}])
        out = self.allowed / "Noor"
        for name in ("fiche.docx", "fiche.pdf", "notes.xlsx", "expose.pptx"):
            self.assertTrue((out / name).exists() and (out / name).stat().st_size > 1000, name)
        # relecture par le meme outil que l'agent
        self.assertIn("gradient", self.call("read_file", path=str(out / "fiche.docx")))
        self.assertIn("gradient", self.call("read_file", path=str(out / "fiche.pdf")))
        self.assertIn("Physique", self.call("read_file", path=str(out / "notes.xlsx")))
        self.assertIn("Plan", self.call("read_file", path=str(out / "expose.pptx")))
        import openpyxl
        ws = openpyxl.load_workbook(out / "notes.xlsx").active
        self.assertEqual(ws["B2"].value, 14.5)       # "14,5" converti en nombre
        self.assertTrue(str(ws["B4"].value).startswith("="))
        # pas d'ecrasement : un 2e fichier est numerote
        self.call("create_word", path="fiche", title="Fiche 2", blocks=blocks)
        self.assertTrue((out / "fiche (2).docx").exists())
        self.assertEqual(len(self.ctx.produced), 5)

    def test_run_python_and_stop(self):
        out = self.call("run_python", code="open('resultat.txt','w').write('ok')\nprint(6*7)")
        self.assertIn("42", out)
        self.assertTrue((self.allowed / "Noor/resultat.txt").exists())
        self.assertIn("resultat.txt", out)
        self.ctx.cancel.set()
        with self.assertRaises(ToolError):
            self.call("run_python", code="import time\ntime.sleep(30)")

    def test_run_python_timeout(self):
        with self.assertRaises(ToolError):
            self.call("run_python", code="import time\ntime.sleep(30)", timeout=5)

    def test_html_extraction(self):
        p = _TextExtractor("https://exemple.fr/cours/")
        p.feed("<html><head><title>Cours</title><style>x{}</style></head><body><nav>menu</nav>"
               "<h1>Gradient</h1><p>Le gradient est un vecteur.</p><a href='td4.pdf'>TD 4</a></body></html>")
        text = p.text()
        self.assertIn("Gradient", text)
        self.assertNotIn("menu", text)
        self.assertEqual(p.links[0], ("TD 4", "https://exemple.fr/cours/td4.pdf"))
        self.assertEqual(p.title, "Cours")

    def test_every_tool_has_valid_schema(self):
        for t in BY_NAME.values():
            s = t.schema()
            self.assertEqual(s["type"], "function")
            self.assertEqual(s["parameters"]["type"], "object")
            self.assertTrue(t.description and t.category)


if __name__ == "__main__":
    unittest.main()


class OptimizeTests(unittest.TestCase):
    def setUp(self):
        self.asked: list[str] = []
        self.answer = True
        self.tmp = Path(tempfile.mkdtemp(prefix="noor_opt_"))
        self.ctx = ToolContext(allowed_roots=[self.tmp], output_dir=self.tmp, cancel=threading.Event(),
                               ask=lambda c, d: self.asked.append(d) or self.answer, python_exe=sys.executable)

    def test_protection(self):
        from noor.tools.optimize import is_protected
        for n in ("explorer.exe", "svchost.exe", "python.exe", "pythonw.exe", "python3.12", "csrss.exe", "Noor.exe"):
            self.assertTrue(is_protected(n), n)
        for n in ("chrome.exe", "Discord.exe", "steam.exe"):
            self.assertFalse(is_protected(n), n)

    def test_category_and_permission_key(self):
        from noor.core.agent import PERM_KEYS
        from noor.system.config import DEFAULTS
        for name in ("free_ram", "close_app", "clean_temp", "set_startup_app", "power_plan"):
            self.assertEqual(BY_NAME[name].category, "optimize")
        self.assertEqual(PERM_KEYS["optimize"], "perm_optimize")
        self.assertIn("perm_optimize", DEFAULTS)

    def test_pc_health_reports_real_numbers(self):
        out = BY_NAME["pc_health"].run(self.ctx)
        self.assertIn("RAM :", out)
        self.assertIn("Applications par RAM", out)

    def test_close_app_refuses_python_and_unknown(self):
        with self.assertRaises(ToolError):
            BY_NAME["close_app"].run(self.ctx, name="python")
        with self.assertRaises(ToolError):
            BY_NAME["close_app"].run(self.ctx, name="application_qui_nexiste_pas_123")

    def test_clean_temp_asks_and_respects_refusal(self):
        import os
        import time
        old_tmp = tempfile.tempdir
        tempfile.tempdir = str(self.tmp)
        try:
            junk = self.tmp / "vieux.tmp"
            junk.write_bytes(b"x" * 2048)
            past = time.time() - 3 * 86400
            os.utime(junk, (past, past))
            fresh = self.tmp / "recent.tmp"
            fresh.write_text("garde-moi")
            self.answer = False
            with self.assertRaises(ToolError):
                BY_NAME["clean_temp"].run(self.ctx)
            self.assertTrue(junk.exists())
            self.answer = True
            out = BY_NAME["clean_temp"].run(self.ctx)
            self.assertFalse(junk.exists())
            self.assertTrue(fresh.exists())          # moins de 24 h : garde
            self.assertIn("1 fichiers supprimés", out)
            self.assertEqual(len(self.asked), 2)
        finally:
            tempfile.tempdir = old_tmp


class ControlScreenTests(unittest.TestCase):
    """Boucle de controle de l'ecran avec un faux modele et une fausse souris (aucune vraie action)."""

    def setUp(self):
        from noor.system import control as sysctl
        from noor.tools import control
        self.sysctl, self.control = sysctl, control
        self.done: list = []
        self.saved = {n: getattr(sysctl, n) for n in ("click", "move", "scroll", "drag", "type_text", "press",
                                                       "cursor_pos", "IS_WINDOWS")}
        sysctl.click = lambda x, y, button="left", count=1: self.done.append(("click", x, y, button, count))
        sysctl.type_text = lambda t: self.done.append(("type", t))
        sysctl.press = lambda keys: self.done.append(("keys", tuple(keys)))
        sysctl.move = lambda x, y: self.done.append(("move", x, y))
        sysctl.cursor_pos = lambda: self.pos
        sysctl.IS_WINDOWS = True
        self.pos = (0, 0)
        self.saved_shot = control._shot
        control._shot = lambda: ("data:image/jpeg;base64,AAAA", 2.0, 2.0)
        self.hook_calls: list = []
        control.ui_hook = self.hook_calls.append
        self.asked: list = []
        self.answer = True
        self.ctx = ToolContext(allowed_roots=[], output_dir=Path(tempfile.mkdtemp()), cancel=threading.Event(),
                               ask=lambda c, d: self.asked.append(d) or self.answer, api_key="sk-test",
                               cfg={"control_model": "gpt-5.4-mini", "control_max_steps": 10},
                               progress=lambda d: None)

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(self.sysctl, n, v)
        self.control._shot = self.saved_shot
        self.control.ui_hook = None

    def _fake_client(self, responses):
        class R:
            def __init__(self, output, text=""):
                self.output, self.output_text, self.id, self.usage = output, text, f"r{len(calls)}", None
        calls: list = []

        class Responses:
            def create(_self, **kw):
                calls.append(kw)
                out, text = responses[len(calls) - 1]
                return R(out, text)

        class Client:
            responses = Responses()

        from noor.core import llm
        self._orig_client = llm._client
        llm._client = lambda key: Client()
        self.addCleanup(lambda: setattr(llm, "_client", self._orig_client))
        return calls

    def test_key_codes(self):
        from noor.system.control import key_code
        self.assertEqual(key_code("ctrl"), 0x11)
        self.assertEqual(key_code("Enter"), 0x0D)
        self.assertEqual(key_code("a"), ord("A"))
        self.assertEqual(key_code("F5"), 0x74)
        self.assertIsNone(key_code("é"))

    def test_loop_executes_scaled_actions_and_finishes(self):
        calls = self._fake_client([
            ([{"type": "computer_call", "call_id": "c1", "actions": [
                {"type": "click", "button": "left", "x": 100, "y": 50},
                {"type": "type", "text": "bonjour"},
                {"type": "keypress", "keys": ["CTRL", "S"]}]}], ""),
            ([{"type": "message"}], "Document enregistré."),
        ])
        out = BY_NAME["control_screen"].run(self.ctx, task="Écris bonjour et enregistre")
        self.assertIn("Document enregistré", out)
        self.assertEqual(self.done[0], ("click", 200, 100, "left", 1))        # coordonnees x2 (ecran Retina)
        self.assertEqual(self.done[1], ("type", "bonjour"))
        self.assertEqual(self.done[2], ("keys", ("CTRL", "S")))
        self.assertEqual(calls[1]["input"][0]["type"], "computer_call_output")
        self.assertEqual(calls[1]["previous_response_id"], "r1")
        self.assertEqual(self.hook_calls, [True, False])                     # Noor se met en retrait puis revient

    def test_user_takeover_stops(self):
        self._fake_client([([{"type": "computer_call", "call_id": "c1", "actions": [
            {"type": "move", "x": 10, "y": 10}, {"type": "click", "x": 20, "y": 20}]}], "")])
        orig_move = self.sysctl.move

        def move_then_user_grabs(x, y):
            orig_move(x, y)
            self.pos = (900, 900)            # la vraie souris a bouge pendant ce temps
        self.sysctl.move = move_then_user_grabs
        positions = iter([(20, 20), (900, 900), (900, 900)])
        self.sysctl.cursor_pos = lambda: next(positions)
        with self.assertRaises(ToolError):
            BY_NAME["control_screen"].run(self.ctx, task="test")
        self.assertNotIn("click", [d[0] for d in self.done])
        self.assertEqual(self.hook_calls, [True, False])

    def test_safety_check_needs_ketan(self):
        self._fake_client([([{"type": "computer_call", "call_id": "c1", "actions": [{"type": "screenshot"}],
                              "pending_safety_checks": [{"id": "s1", "code": "malicious_instructions",
                                                         "message": "Instructions suspectes"}]}], "")])
        self.answer = False
        with self.assertRaises(ToolError):
            BY_NAME["control_screen"].run(self.ctx, task="test")
        self.assertIn("Instructions suspectes", self.asked[0])

    def test_permission_category(self):
        from noor.core.agent import PERM_KEYS
        from noor.system.config import DEFAULTS
        self.assertEqual(BY_NAME["control_screen"].category, "screen")
        self.assertEqual(PERM_KEYS["screen"], "perm_screen")
        self.assertEqual(DEFAULTS["perm_screen"], "ask")                     # jamais sans question par defaut

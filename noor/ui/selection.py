"""Texte selectionne -> action, dans n'importe quelle application.

Raccourci (Ctrl+Alt+X par defaut) : Noor copie la selection, ouvre une petite carte pres de la souris
(Expliquer, Traduire, Corriger, Resumer, Reformuler, ou une question libre), affiche la reponse au fil de l'eau,
et propose Copier, Remplacer (colle le resultat a la place de la selection) ou Continuer dans Noor.
Le presse-papiers d'origine est restaure apres la copie.
"""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
                               QWidget)

from noor.core import credentials, llm
from noor.system import log
from noor.ui import theme

_log = log.get("selection")

ACTIONS = [
    ("Expliquer", "Explique clairement et simplement ce texte (contexte : étudiant ingénieur). Va à l'essentiel."),
    ("Traduire", "Traduis ce texte : en anglais s'il est en français, sinon en français. Donne seulement la "
                 "traduction, naturelle et fidèle."),
    ("Corriger", "Corrige l'orthographe, la grammaire et la ponctuation de ce texte sans changer le sens ni le "
                 "style. Donne seulement le texte corrigé."),
    ("Résumer", "Résume ce texte en quelques points clés."),
    ("Reformuler", "Reformule ce texte de façon plus claire et plus fluide, même langue, même ton. Donne seulement "
                   "le texte reformulé."),
]
REPLACEABLE = {"Traduire", "Corriger", "Reformuler"}


def _mods_released(timeout: float = 1.0) -> None:
    """Attend que Ctrl/Alt/Maj du raccourci soient relaches (sinon Ctrl+C deviendrait Ctrl+Alt+C)."""
    try:
        import ctypes  # noqa: PLC0415
        get = ctypes.windll.user32.GetAsyncKeyState
    except Exception:
        return
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not any(get(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B)):
            return
        time.sleep(0.02)


def _clip_seq() -> int:
    try:
        import ctypes  # noqa: PLC0415
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def _foreground() -> int:
    try:
        import ctypes  # noqa: PLC0415
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _activate(hwnd: int) -> None:
    try:
        import ctypes  # noqa: PLC0415
        ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


class SelectionCard(QFrame):
    _sig_text = Signal(str)
    _sig_done = Signal(str)

    def __init__(self, ctx, parent=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.ctx = ctx
        self.setObjectName("SelectionCard")
        self.setStyleSheet(f"QFrame#SelectionCard {{ background: {theme.SURFACE}; border-radius: 16px; "
                           f"border: 1px solid {theme.SEPARATOR_HEX}; }}")
        self.setFixedWidth(460)
        self.source = ""
        self.result = ""
        self.action = ""
        self.target_hwnd = 0
        self._cancel = threading.Event()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.preview = QLabel("")
        self.preview.setObjectName("Muted")
        self.preview.setWordWrap(True)
        lay.addWidget(self.preview)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for label, _prompt in ACTIONS:
            b = QPushButton(label)
            b.setObjectName("Plain")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, a=label: self.run(a))
            chips.addWidget(b)
        lay.addLayout(chips)
        self.ask = QLineEdit()
        self.ask.setPlaceholderText("Ou pose ta question sur ce texte, puis Entrée…")
        self.ask.returnPressed.connect(lambda: self.run("Question"))
        lay.addWidget(self.ask)
        self.out = QTextBrowser()
        self.out.setOpenExternalLinks(True)
        self.out.setMinimumHeight(140)
        self.out.hide()
        lay.addWidget(self.out)
        foot = QHBoxLayout()
        self.copy_btn = QPushButton("Copier")
        self.replace_btn = QPushButton("Remplacer")
        self.chat_btn = QPushButton("Continuer dans Noor")
        for b in (self.copy_btn, self.replace_btn, self.chat_btn):
            b.setObjectName("Plain")
            b.hide()
            foot.addWidget(b)
        self.replace_btn.setObjectName("Accent")
        foot.addStretch(1)
        lay.addLayout(foot)
        self.copy_btn.clicked.connect(self._copy)
        self.replace_btn.clicked.connect(self._replace)
        self.chat_btn.clicked.connect(self._to_chat)
        QShortcut(QKeySequence("Esc"), self, activated=self.close)
        self._sig_text.connect(self._on_text)
        self._sig_done.connect(self._on_done)

    def open_for(self, text: str, hwnd: int) -> None:
        self._cancel.set()
        self.source, self.target_hwnd, self.result = text, hwnd, ""
        short = " ".join(text.split())
        self.preview.setText("« " + (short[:160] + "…" if len(short) > 160 else short) + " »")
        self.out.hide()
        self.out.clear()
        for b in (self.copy_btn, self.replace_btn, self.chat_btn):
            b.hide()
        self.ask.clear()
        self.adjustSize()
        pos = QCursor.pos() + QPoint(12, 16)
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        x = min(max(g.left() + 8, pos.x()), g.right() - self.width() - 8)
        y = min(max(g.top() + 8, pos.y()), g.bottom() - 380)
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.ask.setFocus()

    def run(self, action: str) -> None:
        prompt = dict(ACTIONS).get(action)
        if action == "Question":
            q = self.ask.text().strip()
            if not q:
                return
            prompt = f"Réponds à cette question sur le texte : {q}"
        key = credentials.get_api_key()
        if not key:
            self._show_text("Ajoute ta clé API dans Réglages.")
            return
        problem = self.ctx.engine._budget_problem()
        if problem:
            self._show_text(problem)
            return
        self.action = action
        self.result = ""
        self._cancel.set()
        self._cancel = threading.Event()
        self.out.show()
        self.out.setPlainText("…")
        self.adjustSize()
        model = (self.ctx.cfg.get("model_eco") or self.ctx.cfg.get("model_main") or llm.FALLBACK_MODEL).strip()
        messages = [{"role": "system", "content": "Tu es Noor. Réponds en français sauf pour une traduction. "
                                                  "Markdown léger autorisé."},
                    {"role": "user", "content": f"{prompt}\n\n---\n{self.source[:12000]}"}]
        cancel = self._cancel
        threading.Thread(target=self._work, args=(key, model, messages, cancel), daemon=True).start()

    def _work(self, key, model, messages, cancel) -> None:
        try:
            text, usage = llm.stream_chat(key, model, messages, cancel, self._sig_text.emit)
            cost, known = self.ctx.engine.pricing.cost_usd(model, usage.input_tokens, usage.output_tokens)
            self.ctx.store.add_usage(model, usage.input_tokens, usage.output_tokens, cost, known, None)
            if not cancel.is_set():
                self._sig_done.emit(text)
        except llm.Cancelled:
            pass
        except llm.LLMError as exc:
            if not cancel.is_set():
                self._sig_text.emit(exc.user_message)
        except Exception as exc:
            _log.exception("Action sur la selection")
            self._sig_text.emit(f"Erreur : {type(exc).__name__}")

    def _show_text(self, text: str) -> None:
        self.out.show()
        self.out.setPlainText(text)
        self.adjustSize()

    def _on_text(self, text: str) -> None:
        self.result = text
        self.out.setMarkdown(text)

    def _on_done(self, text: str) -> None:
        self.result = text
        self.out.setMarkdown(text)
        self.copy_btn.show()
        self.chat_btn.show()
        self.replace_btn.setVisible(self.action in REPLACEABLE)
        self.adjustSize()

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.result)
        self.copy_btn.setText("Copié ✓")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copier"))

    def _replace(self) -> None:
        """Colle le resultat a la place de la selection dans l'application d'origine."""
        from noor.system import control  # noqa: PLC0415
        cb = QGuiApplication.clipboard()
        old = cb.text()
        cb.setText(self.result)
        self.close()
        _activate(self.target_hwnd)

        def paste():
            try:
                control.press(["CTRL", "V"])
            except Exception:
                # collage impossible : on laisse le resultat dans le presse-papiers (Ctrl+V a la main)
                # au lieu de remettre l'ancien contenu, sinon le texte de Noor serait perdu
                _log.warning("Collage automatique impossible", exc_info=True)
                return
            QTimer.singleShot(600, lambda: cb.setText(old))
        QTimer.singleShot(180, paste)

    def _to_chat(self) -> None:
        self.close()
        self.ctx.action("ask", f"À propos de ce texte :\n\n{self.source[:6000]}\n\n({self.action}) "
                               f"Ta première réponse était :\n{self.result[:4000]}\n\nContinuons.")

    def closeEvent(self, e):
        self._cancel.set()
        super().closeEvent(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        # clic ailleurs : la carte se ferme (sauf pendant la reponse)
        if e.type() == e.Type.ActivationChange and not self.isActiveWindow() and self.isVisible() \
                and not (self.out.isVisible() and not self.copy_btn.isVisible()):
            QTimer.singleShot(150, lambda: None if self.isActiveWindow() else self.hide())


class SelectionHelper(QObject):
    """Recupere la selection (copie simulee) puis ouvre la carte."""
    _sig_got = Signal(str, int)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.card = SelectionCard(ctx)
        self._sig_got.connect(self._on_got)

    def trigger(self) -> None:
        hwnd = _foreground()
        cb = QGuiApplication.clipboard()
        old_mime = cb.mimeData()
        saved = {f: bytes(old_mime.data(f)) for f in old_mime.formats()[:8]} if old_mime else {}
        before = _clip_seq()

        def work():
            from noor.system import control  # noqa: PLC0415
            _mods_released()
            try:
                control.press(["CTRL", "C"])
            except Exception:
                _log.warning("Copie de la sélection impossible", exc_info=True)
            end = time.monotonic() + 0.6
            while time.monotonic() < end and _clip_seq() == before:
                time.sleep(0.02)
            self._sig_got.emit("" if _clip_seq() == before else "__read__", hwnd)

        self._saved = saved
        threading.Thread(target=work, daemon=True).start()

    def _on_got(self, flag: str, hwnd: int) -> None:
        cb = QGuiApplication.clipboard()
        text = cb.text() if flag else ""
        if flag and self._saved:   # on remet le presse-papiers d'origine
            from PySide6.QtCore import QMimeData  # noqa: PLC0415
            m = QMimeData()
            for f, data in self._saved.items():
                m.setData(f, data)
            cb.setMimeData(m)
        if not text.strip():
            self.ctx.action("notify", "Rien de sélectionné",
                            "Sélectionne un texte dans n'importe quelle application, puis refais le raccourci.")
            return
        self.card.open_for(text.strip(), hwnd)

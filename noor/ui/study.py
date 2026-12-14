"""Onglet Révisions : paquets de cartes, séance de révision avec répétition espacée."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout,
                               QWidget)

from noor.core import study
from noor.ui.context import AppContext
from noor.ui.widgets import Block, Group, page


class StudyPage(QWidget):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.queue: list[dict] = []
        self.pos = 0
        self.deck = ""
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        root.addWidget(self.stack)

        # --- liste des paquets
        self.list_area, self.list_lay = page("Révisions")
        intro = Group("Créer", "Donne un cours ou un TD (PDF, Word, PowerPoint) : Noor en fait une fiche de synthèse "
                               "et des cartes. Tu peux aussi lui demander dans la discussion « fais-moi des flashcards "
                               "sur le chapitre Taylor ».")
        make = QPushButton("Créer depuis un fichier…")
        make.setObjectName("Accent")
        make.setCursor(Qt.CursorShape.PointingHandCursor)
        make.clicked.connect(self._from_file)
        intro.row("Nouveau paquet", make)
        self.list_lay.addWidget(intro)
        self.decks_group = Group("Mes paquets")
        self.list_lay.addWidget(self.decks_group)
        self.list_lay.addStretch(1)
        self.stack.addWidget(self.list_area)

        # --- seance de revision
        card = QWidget()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(24, 12, 24, 24)
        cl.setSpacing(14)
        top = QHBoxLayout()
        back = QPushButton("‹ Paquets")
        back.setObjectName("Plain")
        back.clicked.connect(self.refresh)
        self.progress = QLabel("")
        self.progress.setObjectName("Muted")
        top.addWidget(back)
        top.addStretch(1)
        top.addWidget(self.progress)
        cl.addLayout(top)
        self.face = QFrame()
        self.face.setObjectName("StudyCard")
        fl = QVBoxLayout(self.face)
        fl.setContentsMargins(28, 28, 28, 28)
        self.front = QLabel("")
        self.front.setWordWrap(True)
        self.front.setObjectName("StudyFront")
        self.front.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer = QLabel("")
        self.answer.setWordWrap(True)
        self.answer.setObjectName("StudyBack")
        self.answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        fl.addWidget(self.front)
        fl.addSpacing(12)
        fl.addWidget(self.answer)
        fl.addStretch(1)
        cl.addWidget(self.face, 1)
        self.reveal = QPushButton("Afficher la réponse")
        self.reveal.setObjectName("Accent")
        self.reveal.clicked.connect(self._reveal)
        cl.addWidget(self.reveal)
        grades = QHBoxLayout()
        self.grade_btns = []
        for label, g in (("Raté", study.MISS), ("Difficile", study.HARD), ("Facile", study.EASY)):
            b = QPushButton(label)
            b.setObjectName("Plain")
            b.setMinimumHeight(40)
            b.clicked.connect(lambda _=False, g=g: self._grade(g))
            grades.addWidget(b)
            self.grade_btns.append(b)
        cl.addLayout(grades)
        self.stack.addWidget(card)
        self.refresh()

    # ------------------------------------------------------------------ liste
    def refresh(self) -> None:
        self.stack.setCurrentIndex(0)
        self.decks_group.clear()
        decks = self.ctx.store.decks()
        if not decks:
            self.decks_group.add(Block(QLabel("Aucun paquet pour l'instant.")))
            return
        for d in decks:
            btn = QPushButton(f"Réviser ({d['due']})" if d["due"] else "À jour ✓")
            btn.setObjectName("Accent" if d["due"] else "Plain")
            btn.setEnabled(bool(d["due"]))
            btn.clicked.connect(lambda _=False, name=d["deck"]: self.start(name))
            rm = QPushButton("Supprimer")
            rm.setObjectName("Plain")
            rm.clicked.connect(lambda _=False, name=d["deck"]: self._delete(name))
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.addWidget(btn)
            rl.addWidget(rm)
            self.decks_group.row(f"{d['deck']}  ·  {d['total']} cartes", row)

    def _delete(self, deck: str) -> None:
        self.ctx.store.delete_deck(deck)
        self.refresh()

    def _from_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Cours ou TD", "", "Documents (*.pdf *.docx *.pptx *.txt *.md)")
        if path:
            self.ctx.action("ask", f"Fais-moi une fiche de révision (document Word) et 15 à 25 flashcards à partir "
                                   f"de ce fichier : {path}")

    # ----------------------------------------------------------------- seance
    def start(self, deck: str) -> None:
        self.deck = deck
        self.queue = self.ctx.store.due_cards(deck)
        self.pos = 0
        if not self.queue:
            self.refresh()
            return
        self.stack.setCurrentIndex(1)
        self._show()

    def _show(self) -> None:
        if self.pos >= len(self.queue):
            self.front.setText("Séance terminée 🎉")
            self.answer.setText(f"{len(self.queue)} cartes revues dans « {self.deck} ».")
            self.reveal.hide()
            for b in self.grade_btns:
                b.hide()
            self.progress.setText("")
            return
        c = self.queue[self.pos]
        self.progress.setText(f"{self.pos + 1} / {len(self.queue)}")
        self.front.setText(c["front"])
        self.answer.setText("")
        self.reveal.show()
        for b in self.grade_btns:
            b.hide()

    def _reveal(self) -> None:
        c = self.queue[self.pos]
        self.answer.setText(c["back"])
        self.reveal.hide()
        hints = [study.when(study.schedule(c, g)["interval_days"]) for g in (study.MISS, study.HARD, study.EASY)]
        for b, (label, h) in zip(self.grade_btns, zip(("Raté", "Difficile", "Facile"), hints)):
            b.setText(f"{label}\n{h}")
            b.show()

    def _grade(self, grade: int) -> None:
        c = self.queue[self.pos]
        self.ctx.store.update_card(c["id"], **study.schedule(c, grade))
        if grade == study.MISS:            # une carte ratee revient en fin de seance
            self.queue.append(dict(c, reps=0))
        self.pos += 1
        self._show()

    def keyPressEvent(self, e):
        if self.stack.currentIndex() == 1:
            if e.key() == Qt.Key.Key_Space and self.reveal.isVisible():
                self._reveal()
                return
            keys = {Qt.Key.Key_1: study.MISS, Qt.Key.Key_2: study.HARD, Qt.Key.Key_3: study.EASY}
            if e.key() in keys and self.grade_btns[0].isVisible():
                self._grade(keys[e.key()])
                return
        super().keyPressEvent(e)

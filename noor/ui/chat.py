"""Page de discussion facon iMessage : bulles arrondies, points d'écriture, texte qui s'écrit en douceur,
étapes de mission, fichiers produits, carte d'autorisation, zone de saisie en pilule."""
from __future__ import annotations

import html
import json
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from noor.core.store import Message
from noor.system import paths
from noor.ui import theme
from noor.ui.context import AppContext
from noor.ui.widgets import TypingDots

SUGGESTIONS = [
    "Fais-moi une fiche de révision en PDF sur le gradient et les dérivées partielles",
    "Range mon dossier Téléchargements par type de fichier",
    "Cherche les dernières actus sur l'aéronautique et résume-les dans un document Word",
    "Qu'est-ce qui consomme le plus de RAM sur mon PC en ce moment ?",
]


class ChatBackground(QWidget):
    """Fond fixe du chat (ne defile pas) avec voile sombre pour la lisibilite."""

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self._src = QPixmap()
        self._scaled = QPixmap()
        self.reload()

    def reload(self) -> None:
        self._src = QPixmap(self.ctx.background_path())
        self._scaled = QPixmap()
        self.update()

    def release(self) -> None:
        """Libere les images (rechargees au prochain affichage)."""
        self._src = QPixmap()
        self._scaled = QPixmap()
        self._released = True

    def showEvent(self, e):
        if getattr(self, "_released", False):
            self._released = False
            self._src = QPixmap(self.ctx.background_path())
        super().showEvent(e)

    def resizeEvent(self, e):
        self._scaled = QPixmap()
        super().resizeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 20, 20)
        p.setClipPath(path)
        p.fillRect(self.rect(), QColor(theme.SURFACE))
        if not self._src.isNull():
            if self._scaled.isNull() or self._scaled.size() != self._cover_size():
                self._scaled = self._render_background()
            p.drawPixmap((self.width() - self._scaled.width()) // 2, (self.height() - self._scaled.height()) // 2,
                         self._scaled)
        veil = max(0.0, min(0.85, float(self.ctx.cfg.get("chat_veil"))))
        p.fillRect(self.rect(), QColor(0, 0, 0, int(veil * 255)))

    def _render_background(self) -> QPixmap:
        size = self._cover_size()
        smooth = Qt.TransformationMode.SmoothTransformation
        factor = {"light": 3, "strong": 6}.get(self.ctx.cfg.get("chat_blur"), 0)
        if not factor:
            return self._src.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, smooth)
        small = self._src.scaled(max(8, size.width() // factor), max(8, size.height() // factor),
                                 Qt.AspectRatioMode.KeepAspectRatioByExpanding, smooth)
        # deux passes : le flou est doux, sans effet de pixels
        return small.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, smooth)

    def _cover_size(self) -> QSize:
        s = self._src.size()
        s.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
        return s


class BubbleFrame(QFrame):
    """Bulle dessinee a la main : coins parfaitement arrondis et lisses, quel que soit le style Qt."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._color = QColor(theme.BUBBLE_IN)
        self.setAutoFillBackground(False)  # jamais de fond translucide sur un enfant : ca percerait la fenetre

    def set_color(self, color: QColor) -> None:
        if color != self._color:
            self._color = color
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path.addRoundedRect(r, min(19.0, r.height() / 2), min(19.0, r.height() / 2))
        p.fillPath(path, self._color)


class Bubble(QWidget):
    action = Signal(str, int)  # nom d'action, msg_id

    def __init__(self, ctx: AppContext, msg: Message, logo: QPixmap, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.msg_id = msg.id
        self.role = msg.role
        self._target = ""       # texte complet recu
        self._shown = 0         # nombre de caracteres affiches (effet d'ecriture fluide)
        self._typer = QTimer(self, interval=16)
        self._typer.timeout.connect(self._type_step)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 1, 0, 1)
        row.setSpacing(8)

        self.frame = BubbleFrame()
        inner = QVBoxLayout(self.frame)
        inner.setContentsMargins(15, 9, 15, 10)
        inner.setSpacing(6)
        self.steps_label = QLabel()
        self.steps_label.setTextFormat(Qt.TextFormat.RichText)
        self.steps_label.setWordWrap(True)
        self.steps_label.setFont(theme.app_font(9))
        self.steps_label.hide()
        inner.addWidget(self.steps_label)
        self.thumbs = QHBoxLayout()
        self.thumbs.setSpacing(6)
        inner.addLayout(self.thumbs)
        self.attach_label = QLabel()
        self.attach_label.setTextFormat(Qt.TextFormat.RichText)
        self.attach_label.setOpenExternalLinks(True)
        self.attach_label.setWordWrap(True)
        self.attach_label.setFont(theme.app_font(9.5))
        self.attach_label.hide()
        inner.addWidget(self.attach_label)
        self.dots = TypingDots()
        self.dots.hide()
        inner.addWidget(self.dots)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                           | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.label.setOpenExternalLinks(True)
        self.label.setFont(theme.app_font(10.5))
        inner.addWidget(self.label)
        self.files_label = QLabel()
        self.files_label.setTextFormat(Qt.TextFormat.RichText)
        self.files_label.setWordWrap(True)
        self.files_label.setOpenExternalLinks(True)
        self.files_label.setFont(theme.app_font(9.5))
        self.files_label.hide()
        inner.addWidget(self.files_label)

        # Pied de bulle : hauteur FIXE et fondu a l'opacite -> rien ne bouge au survol.
        self.footer_w = QWidget()
        self.footer_w.setFixedHeight(22)
        footer = QHBoxLayout(self.footer_w)
        footer.setContentsMargins(6, 0, 6, 0)
        footer.setSpacing(2)
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setFont(theme.app_font(8.5))
        self.buttons: dict[str, QPushButton] = {}
        if msg.role == "user":
            footer.addStretch(1)
        footer.addWidget(self.status)
        for key, label in (("copy", "Copier"), ("edit", "Modifier"), ("regen", "Régénérer"), ("retry", "Réessayer")):
            b = QPushButton(label)
            b.setObjectName("Ghost")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.action.emit(k, self.msg_id))
            self.buttons[key] = b
            footer.addWidget(b)
        if msg.role != "user":
            footer.addStretch(1)
        self._render_attachments(msg)
        self._fade = QGraphicsOpacityEffect(self.footer_w)
        self._fade.setOpacity(0.0)
        self.footer_w.setGraphicsEffect(self._fade)

        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(self.frame)
        col.addWidget(self.footer_w)

        if msg.role == "user":
            row.addStretch(1)
            row.addLayout(col)
        else:
            av = QLabel()
            av.setPixmap(logo)
            av.setFixedSize(28, 28)
            row.addWidget(av, 0, Qt.AlignmentFlag.AlignTop)
            row.addLayout(col)
            row.addStretch(1)
        self.refresh(msg, animate=False)

    # ----------------------------------------------------------- survol
    def enterEvent(self, e):
        self._fade.setOpacity(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._fade.setOpacity(self._rest_opacity)
        super().leaveEvent(e)

    def set_max_width(self, w: int) -> None:
        for lab in (self.label, self.steps_label, self.files_label):
            lab.setMaximumWidth(max(200, w - 30))

    # ---------------------------------------------------------- rendu
    def _render_steps(self, steps: list) -> None:
        if not steps:
            self.steps_label.hide()
            return
        icons = {"done": ("✓", theme.GREEN), "running": ("●", self.ctx.cfg.get("accent")),
                 "error": ("✕", theme.ORANGE), "refused": ("⊘", theme.RED)}
        shown = steps[-8:]
        lines = []
        if len(steps) > len(shown):
            lines.append(f"<span style='color:{theme.TEXT_2}'>... {len(steps) - len(shown)} étape(s) avant</span>")
        for st in shown:
            icon, col = icons.get(st.get("status"), ("•", theme.TEXT_2))
            detail = st.get("detail") or ""
            extra = (f" <span style='color:{theme.TEXT_3}'>({html.escape(detail[:120])})</span>"
                     if detail and st.get("status") in ("error", "refused") else "")
            lines.append(f"<span style='color:{col}'>{icon}</span>&nbsp; "
                         f"<span style='color:{theme.TEXT_2}'>{html.escape(st.get('label', ''))}</span>{extra}")
        self.steps_label.setText("<br>".join(lines))
        self.steps_label.show()

    def _render_attachments(self, msg: Message) -> None:
        try:
            items = json.loads(msg.attachments) if msg.attachments else []
        except ValueError:
            items = []
        others = []
        for a in items:
            pth = Path(a)
            if pth.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp") and pth.exists():
                pm = QPixmap(str(pth))
                if not pm.isNull():
                    lab = QLabel()
                    lab.setPixmap(pm.scaled(QSize(180, 140), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
                    self.thumbs.addWidget(lab)
                    continue
            others.append(pth)
        if others:
            self.attach_label.setText("<br>".join(
                f"<a style='color:white; text-decoration:none' href='{p.as_uri() if p.is_absolute() else ''}'>"
                f"\u25A4&nbsp; {html.escape(p.name)}</a>" for p in others))
            self.attach_label.show()

    def _render_files(self, files: list) -> None:
        files = [f for f in files if Path(f).exists()]
        if not files:
            self.files_label.hide()
            return
        acc = self.ctx.cfg.get("accent")
        rows = []
        for f in files[:12]:
            p = Path(f)
            rows.append(f"<a style='color:{acc}; text-decoration:none' href='{p.as_uri()}'>"
                        f"▤&nbsp; {html.escape(p.name)}</a>"
                        f"<span style='color:{theme.TEXT_3}'>&nbsp;&nbsp;&middot;&nbsp;&nbsp;</span>"
                        f"<a style='color:{theme.TEXT_2}; text-decoration:none' href='{p.parent.as_uri()}'>Afficher "
                        f"dans le dossier</a>")
        self.files_label.setText("<br>".join(rows))
        self.files_label.show()

    def refresh(self, msg: Message, live_text: str | None = None, live_steps: list | None = None,
                animate: bool = True) -> None:
        st = msg.status
        text = live_text if live_text is not None else msg.content
        if msg.role == "assistant":
            steps = live_steps
            if steps is None:
                try:
                    steps = json.loads(msg.steps) if msg.steps else []
                except ValueError:
                    steps = []
            self._render_steps(steps)
            try:
                self._render_files(json.loads(msg.files) if msg.files else [])
            except ValueError:
                self.files_label.hide()

        if msg.role == "user":
            self.frame.set_color(QColor(self.ctx.cfg.get("accent")))
            self.label.setTextFormat(Qt.TextFormat.PlainText)
            self.label.setStyleSheet("color: white; background: transparent;")
            self.label.setText(text)
            self.status.setText("")
            visible = {"copy", "edit"}
            self._rest_opacity = 0.0
        else:
            self.frame.set_color(QColor(74, 30, 30) if st == "error" else QColor(theme.BUBBLE_IN))
            self.label.setTextFormat(Qt.TextFormat.MarkdownText)
            waiting = st in ("streaming", "pending") and not text
            self.dots.setVisible(waiting and self.steps_label.isHidden())
            if st == "error":
                self._set_text((text + "\n\n" if text else "") + f"**Erreur** : {msg.error}", animate=False)
            elif waiting:
                self._set_text("*En file d'attente...*" if st == "pending" else "", animate=False)
            elif not text and st in ("stopped", "interrupted"):
                self._set_text("*Pas de réponse.*", animate=False)
            else:
                self._set_text(text, animate=animate and (st == "streaming" or self._typer.isActive()))
            self.label.setVisible(bool(self._target))
            labels = {"done": msg.model, "stopped": "arrêté", "interrupted": "interrompu (Noor a été fermé)",
                      "pending": "en attente"}
            self.status.setText(labels.get(st, ""))
            if st == "done":
                visible = {"copy", "regen"}
            elif st == "stopped":
                visible = {"copy", "regen"} if text else {"regen"}
            elif st in ("error", "interrupted"):
                visible = {"retry"} | ({"copy"} if text else set())
            else:
                visible = set()
            # les actions de rattrapage restent visibles ; les autres apparaissent au survol
            self._rest_opacity = 1.0 if st in ("error", "interrupted") else 0.0
        if not self.underMouse():
            self._fade.setOpacity(self._rest_opacity)
        for k, b in self.buttons.items():
            b.setVisible(k in visible)

    # ------------------------------------------------- ecriture fluide
    def _set_text(self, text: str, animate: bool) -> None:
        self._target = text
        if not animate or not self.ctx.cfg.get("animations") or len(text) < self._shown:
            self._shown = len(text)
            self._typer.stop()
            self.label.setText(text)
        elif not self._typer.isActive():
            self._typer.start()

    def _type_step(self) -> None:
        remaining = len(self._target) - self._shown
        if remaining <= 0:
            self._typer.stop()
            return
        # rattrape d'autant plus vite que le retard est grand : fluide sans jamais trainer
        step = max(2, remaining // 8)
        self._shown = min(len(self._target), self._shown + step)
        self.label.setText(self._target[: self._shown])
        self.label.setVisible(True)

    def finish_typing(self) -> None:
        if self._typer.isActive():
            self._typer.stop()
            self._shown = len(self._target)
            self.label.setText(self._target)


class Welcome(QWidget):
    picked = Signal(str)

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(theme.circular_pixmap(ctx.logo_path(), 88, 2.0))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("Salut Ketan")
        title.setObjectName("Title")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub = QLabel("Demande-moi n'importe quoi, ou donne-moi une mission.")
        sub.setObjectName("Muted")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(logo)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(14)
        for s in SUGGESTIONS:
            b = QPushButton(s)
            b.setObjectName("Suggestion")
            b.setMaximumWidth(520)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, t=s: self.picked.emit(t))
            lay.addWidget(b, 0, Qt.AlignmentFlag.AlignCenter)


class MessageList(QScrollArea):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.container = QWidget()
        self.container.setAutoFillBackground(False)  # le fond fixe du chat reste visible derriere
        self.lay = QVBoxLayout(self.container)
        self.lay.setContentsMargins(18, 18, 18, 8)
        self.lay.setSpacing(4)
        self.lay.addStretch(1)
        self.setWidget(self.container)
        self.bubbles: dict[int, Bubble] = {}
        self._logo = theme.circular_pixmap(ctx.logo_path(), 28, 2.0)
        self.bubble_action = None  # callback(nom, msg_id)
        # suit le bas de la conversation tant que l'utilisateur n'est pas remonte lire plus haut
        self._stick = True
        self.verticalScrollBar().rangeChanged.connect(self._on_range)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    def _on_scroll(self, v: int) -> None:
        bar = self.verticalScrollBar()
        self._stick = v >= bar.maximum() - 60

    def _on_range(self, _lo: int, hi: int) -> None:
        if self._stick:
            self.verticalScrollBar().setValue(hi)

    def clear(self) -> None:
        for b in self.bubbles.values():
            b.setParent(None)
            b.deleteLater()
        self.bubbles.clear()

    def set_older(self, count: int, show_all) -> None:
        """Bouton « messages precedents » en haut de la liste."""
        if getattr(self, "_older_btn", None) is not None:
            self._older_btn.setParent(None)
            self._older_btn.deleteLater()
            self._older_btn = None
        if count > 0 and show_all:
            btn = QPushButton(f"Afficher les {count} messages précédents")
            btn.setObjectName("Plain")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda: QTimer.singleShot(0, show_all))
            self.lay.insertWidget(1, btn, 0, Qt.AlignmentFlag.AlignHCenter)
            self._older_btn = btn

    def add(self, msg: Message) -> None:
        if msg.id in self.bubbles:
            return
        b = Bubble(self.ctx, msg, self._logo)
        b.set_max_width(int(self.viewport().width() * 0.76))
        if self.bubble_action:
            b.action.connect(self.bubble_action)
        self.lay.addWidget(b)
        self.bubbles[msg.id] = b
        if msg.role == "user":
            self._stick = True

    def refresh(self, msg_id: int, animate: bool = True) -> None:
        b = self.bubbles.get(msg_id)
        msg = self.ctx.store.message(msg_id)
        if not b or not msg:
            return
        b.refresh(msg, self.ctx.engine.text_of(msg_id), self.ctx.engine.steps_of(msg_id), animate=animate)

    def scroll_to_bottom(self) -> None:
        self._stick = True
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(self.verticalScrollBar().maximum()))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = int(self.viewport().width() * 0.76)
        for b in self.bubbles.values():
            b.set_max_width(w)


class PermissionBar(QFrame):
    """Carte d'autorisation : une seule question par catégorie et par mission."""

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        self.title = QLabel()
        self.title.setFont(theme.app_font(10.5, theme.QFont.Weight.DemiBold))
        self.title.setWordWrap(True)
        self.detail = QLabel()
        self.detail.setObjectName("Muted")
        self.detail.setWordWrap(True)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_mission = QPushButton("Autoriser pour cette mission")
        self.b_mission.setObjectName("Accent")
        self.b_always = QPushButton("Toujours autoriser")
        self.b_deny = QPushButton("Refuser")
        self.b_deny.setObjectName("Danger")
        for b in (self.b_mission, self.b_always, self.b_deny):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(b)
        row.addStretch(1)
        lay.addWidget(self.title)
        lay.addWidget(self.detail)
        lay.addLayout(row)
        self._kind = "scope"
        self.b_mission.clicked.connect(lambda: self._answer("mission" if self._kind == "scope" else "yes"))
        self.b_always.clicked.connect(lambda: self._answer("always"))
        self.b_deny.clicked.connect(lambda: self._answer("deny" if self._kind == "scope" else "no"))
        self.hide()

    def show_request(self, kind: str, category: str, detail: str) -> None:
        from noor.tools import CATEGORY_LABELS  # noqa: PLC0415
        self._kind = kind
        if kind == "scope":
            self.title.setText(f"Noor demande l'autorisation : {CATEGORY_LABELS.get(category, category)}")
            self.detail.setText(f"Pour : {detail}. Une seule question pour toute la mission.")
            self.b_mission.setText("Autoriser pour cette mission")
            self.b_always.show()
        else:
            self.title.setText("Confirmation nécessaire")
            self.detail.setText(detail)
            self.b_mission.setText("Confirmer")
            self.b_always.hide()
        self.show()

    def _answer(self, answer: str) -> None:
        self.hide()
        self.ctx.engine.answer_permission(answer)


class Composer(QPlainTextEdit):
    submitted = Signal()
    files_added = Signal(list)
    image_pasted = Signal(QImage)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Composer")
        self.setPlaceholderText("Message à Noor")
        self.setFont(theme.app_font(10.5))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(2)
        self.document().contentsChanged.connect(self._fit)
        self._fit()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.submitted.emit()
            return
        super().keyPressEvent(e)

    def canInsertFromMimeData(self, source) -> bool:
        return source.hasImage() or source.hasUrls() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        if source.hasImage():
            img = QImage(source.imageData())
            if not img.isNull():
                self.image_pasted.emit(img)
                return
        if source.hasUrls():
            files = [u.toLocalFile() for u in source.urls() if u.isLocalFile()]
            if files:
                self.files_added.emit(files)
                return
        super().insertFromMimeData(source)

    def _fit(self) -> None:
        lines = max(1, min(7, int(self.document().size().height())))
        self.setFixedHeight(max(30, int(self.fontMetrics().lineSpacing() * lines + 12)))


class MicButton(QPushButton):
    """Bouton micro dessine (pas d'emoji) ; rouge et pulsant pendant l'ecoute."""

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.listening = False
        self.level = 0.0
        self.setFixedSize(30, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Parler à Noor (Ctrl+Alt+Espace)")
        self.setStyleSheet("background: transparent; border: none;")

    def set_listening(self, on: bool) -> None:
        self.listening = on
        self.level = 0.0
        self.update()

    def set_level(self, lvl: float) -> None:
        self.level = lvl
        if self.listening:
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self.rect().center()
        if self.listening:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 69, 58, 70))
            r = 11 + 4 * self.level
            p.drawEllipse(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r))
            p.setBrush(QColor(theme.RED))
            p.drawEllipse(QRectF(c.x() - 11, c.y() - 11, 22, 22))
            ink = QColor("white")
        else:
            ink = QColor(theme.TEXT_2 if not self.underMouse() else theme.TEXT)
        from PySide6.QtGui import QPen  # noqa: PLC0415
        p.setPen(QPen(ink, 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(c.x() - 3, c.y() - 8, 6, 10), 3, 3)
        p.drawArc(QRectF(c.x() - 6, c.y() - 4, 12, 10), 200 * 16, 140 * 16)
        p.drawLine(int(c.x()), int(c.y() + 6), int(c.x()), int(c.y() + 8))


class AttachBar(QWidget):
    """Pastilles des fichiers prets a etre envoyes (clic sur la croix pour retirer)."""
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.files: list[str] = []
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(16, 0, 16, 0)
        self.lay.setSpacing(6)
        self.lay.addStretch(1)
        self.hide()

    def add(self, path: str) -> None:
        if path in self.files or len(self.files) >= 10:
            return
        self.files.append(path)
        chip = QPushButton(f"\u25A4  {Path(path).name[:34]}   \u2715")
        chip.setObjectName("Chip")
        chip.setToolTip(f"{path}\n(cliquer pour retirer)")
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        chip.clicked.connect(lambda _=False, p=path, c=chip: self._remove(p, c))
        self.lay.insertWidget(self.lay.count() - 1, chip)
        self.show()
        self.changed.emit()

    def _remove(self, path: str, chip: QPushButton) -> None:
        self.files.remove(path)
        chip.deleteLater()
        self.setVisible(bool(self.files))
        self.changed.emit()

    def take(self) -> list[str]:
        out = list(self.files)
        self.files.clear()
        while self.lay.count() > 1:
            w = self.lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.hide()
        self.changed.emit()
        return out


IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


def prepare_attachment(path: str) -> str:
    """Image : copie reduite (1600 px max, JPEG) dans les donnees de Noor -> envoi rapide et peu couteux.
    Autre fichier : chemin d'origine (Noor le lira avec ses outils)."""
    p = Path(path)
    if p.suffix.lower() not in IMAGE_EXT:
        return str(p)
    img = QImage(str(p))
    if img.isNull():
        return str(p)
    return save_image(img, p.stem)


def save_image(img: QImage, stem: str = "image") -> str:
    from datetime import datetime  # noqa: PLC0415
    folder = paths.data_dir() / "attachments"
    folder.mkdir(parents=True, exist_ok=True)
    if max(img.width(), img.height()) > 1600:
        img = img.scaled(1600, 1600, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    dest = folder / f"{datetime.now():%Y%m%d_%H%M%S}_{''.join(c for c in stem if c.isalnum() or c in '-_')[:40]}.jpg"
    img.save(str(dest), "JPG", 85)
    return str(dest)


class ChatPage(QWidget):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.current: int | None = None
        self._released = False
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # ---- barre laterale
        side = QWidget()
        side.setFixedWidth(220)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(8)
        top = QHBoxLayout()
        lab = QLabel("Conversations")
        lab.setFont(theme.app_font(11.5, theme.QFont.Weight.Bold))
        new_btn = QPushButton("+")
        new_btn.setObjectName("RoundAdd")
        new_btn.setToolTip("Nouvelle conversation")
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.clicked.connect(self.new_conversation)
        top.addWidget(lab)
        top.addStretch(1)
        top.addWidget(new_btn)
        self.search = QLineEdit()
        self.search.setObjectName("Search")
        self.search.setPlaceholderText("⌕  Rechercher")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _: self.reload_list())
        self.list = QListWidget()
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        self.list.itemClicked.connect(
            lambda it: QTimer.singleShot(0, lambda cid=it.data(Qt.ItemDataRole.UserRole): self.open(cid)))
        sl.addLayout(top)
        sl.addWidget(self.search)
        sl.addWidget(self.list, 1)

        # ---- zone de discussion
        self.bg = ChatBackground(ctx)
        cl = QVBoxLayout(self.bg)
        cl.setContentsMargins(0, 0, 0, 12)
        cl.setSpacing(8)
        self.messages = MessageList(ctx)
        self.messages.bubble_action = self._on_bubble_action
        self.welcome = Welcome(ctx)
        self.welcome.picked.connect(self._use_suggestion)
        cl.addWidget(self.messages, 1)
        cl.addWidget(self.welcome, 1)

        self.permission = PermissionBar(ctx)
        perm_row = QHBoxLayout()
        perm_row.setContentsMargins(16, 0, 16, 0)
        perm_row.addWidget(self.permission)
        cl.addLayout(perm_row)

        self.attach_bar = AttachBar()
        cl.addWidget(self.attach_bar)
        box = QFrame()
        box.setObjectName("ComposerBox")
        bl = QHBoxLayout(box)
        bl.setContentsMargins(6, 5, 6, 5)
        bl.setSpacing(6)
        attach = QPushButton("+")
        attach.setObjectName("RoundAdd")
        attach.setToolTip("Joindre des fichiers ou des images (ou glisse-les ici, ou Ctrl+V)")
        attach.setCursor(Qt.CursorShape.PointingHandCursor)
        attach.clicked.connect(self._pick_files)
        bl.addWidget(attach, 0, Qt.AlignmentFlag.AlignBottom)
        self.composer = Composer()
        self.composer.submitted.connect(lambda: self.submit())
        self.composer.files_added.connect(self.add_files)
        self.composer.image_pasted.connect(lambda img: self.attach_bar.add(save_image(img, "capture")))
        self.send_btn = QPushButton("↑")
        self.send_btn.setObjectName("Send")
        self.send_btn.setToolTip("Envoyer (Entrée)")
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.clicked.connect(lambda: self.submit())
        self.send_btn.setEnabled(False)
        self.composer.textChanged.connect(self._update_send)
        self.attach_bar.changed.connect(self._update_send)
        self.stop_btn = QPushButton("■")
        self.stop_btn.setObjectName("StopBtn")
        self.stop_btn.setToolTip("Stop (Ctrl+Alt+Q)")
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.clicked.connect(lambda: ctx.action("stop"))
        self.stop_btn.hide()
        self.mic = MicButton(ctx)
        self.mic.clicked.connect(lambda: ctx.action("voice_toggle"))
        bl.addWidget(self.composer, 1)
        bl.addWidget(self.mic, 0, Qt.AlignmentFlag.AlignBottom)
        bl.addWidget(self.stop_btn, 0, Qt.AlignmentFlag.AlignBottom)
        bl.addWidget(self.send_btn, 0, Qt.AlignmentFlag.AlignBottom)
        bar = QHBoxLayout()
        bar.setContentsMargins(16, 0, 16, 0)
        bar.addWidget(box)
        cl.addLayout(bar)
        self.hint = QLabel("")
        self.hint.setObjectName("Muted")
        self.hint.setFont(theme.app_font(8.5))
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setFixedHeight(14)
        cl.addWidget(self.hint)

        root.addWidget(side)
        root.addWidget(self.bg, 1)

        e = ctx.engine
        e.message_added.connect(self._on_added)
        e.message_changed.connect(self._on_changed)
        e.conversations_changed.connect(self.reload_list)
        e.busy_changed.connect(self._on_busy)
        e.activity.connect(lambda t: self._update_hint())
        e.permission_requested.connect(self._on_permission)
        e.permission_cleared.connect(self.permission.hide)

        self.setAcceptDrops(True)
        self.reload_list()
        convs = ctx.store.conversations()
        if convs:
            self.open(convs[0].id)
        else:
            self._show_welcome(True)

    # --------------------------------------------------------- conversations
    def reload_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for c in self.ctx.store.conversations(self.search.text()):
            it = QListWidgetItem(c.title)
            it.setData(Qt.ItemDataRole.UserRole, c.id)
            it.setToolTip(c.title)
            self.list.addItem(it)
            if c.id == self.current:
                it.setSelected(True)
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)

    def new_conversation(self) -> None:
        self.current = None
        self._released = False
        self.messages.clear()
        self.list.clearSelection()
        self._show_welcome(True)
        self.composer.setFocus()

    VISIBLE_MESSAGES = 40   # au-dela, les anciens messages ne sont affiches qu'a la demande (moins de RAM)

    def open(self, conv_id: int, show_all: bool = False) -> None:
        self.current = conv_id
        self._released = False
        self.messages.clear()
        msgs = self.ctx.store.messages(conv_id)
        hidden = 0 if show_all else max(0, len(msgs) - self.VISIBLE_MESSAGES)
        self.messages.set_older(hidden, lambda: self.open(conv_id, show_all=True))
        for m in msgs[hidden:]:
            self.messages.add(m)
            if m.role == "assistant":
                self.messages.refresh(m.id, animate=False)
        self._show_welcome(not msgs)
        self.messages.scroll_to_bottom()
        self._select_current()

    def release(self) -> None:
        """Noor replie et inactif : on retire les bulles et les images (reconstruites a l'ouverture)."""
        if self._released:
            return
        self._released = True
        self.messages.clear()
        self.messages.set_older(0, None)
        self.bg.release()

    def showEvent(self, e):
        if getattr(self, "_released", False):
            self._released = False
            if self.current is not None:
                self.open(self.current)
        super().showEvent(e)

    def _select_current(self) -> None:
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setSelected(it.data(Qt.ItemDataRole.UserRole) == self.current)
        self.list.blockSignals(False)

    def _list_menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        if not it:
            return
        cid = it.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        ren = m.addAction("Renommer")
        dele = m.addAction("Supprimer")
        with self.ctx.modal():
            chosen = m.exec(self.list.mapToGlobal(pos))
            if chosen == ren:
                text, ok = QInputDialog.getText(self, "Renommer", "Nouveau nom :", text=it.text())
                if ok:
                    self.ctx.store.rename_conversation(cid, text)
                    self.reload_list()
            elif chosen == dele:
                r = QMessageBox.question(self, "Supprimer", f"Supprimer définitivement « {it.text()} » ?")
                if r == QMessageBox.StandardButton.Yes:
                    self.ctx.store.delete_conversation(cid)
                    if cid == self.current:
                        self.new_conversation()
                    self.reload_list()

    # ----------------------------------------------------------------- envoi
    def submit(self, spoken: bool = False, voice: bool = False) -> int | None:
        text = self.composer.toPlainText().strip()
        if not text and not self.attach_bar.files:
            return None
        if self.current is None:
            self.current = self.ctx.engine.new_conversation()
            self._show_welcome(False)
        self.composer.clear()
        return self.ctx.engine.send(self.current, text, self.attach_bar.take(), spoken=spoken, voice=voice)

    def ensure_conversation(self) -> int:
        """Discussion ouverte (en cree une si besoin) : la conversation vocale y ecrit."""
        if self.current is None:
            self.current = self.ctx.engine.new_conversation()
            self._show_welcome(False)
        return self.current

    def send_spoken(self, text: str, voice: bool = True) -> int | None:
        """Phrase dite a l'oral : envoyee directement (avec les pieces jointes en attente, ex. capture d'ecran)."""
        self.composer.setPlainText(text)
        return self.submit(spoken=not voice, voice=voice)

    def _update_send(self) -> None:
        self.send_btn.setEnabled(bool(self.composer.toPlainText().strip() or self.attach_bar.files))

    # ------------------------------------------------------ pieces jointes
    def add_files(self, files: list) -> None:
        for f in files:
            if Path(f).is_file():
                self.attach_bar.add(prepare_attachment(f))
        self.composer.setFocus()

    def _pick_files(self) -> None:
        with self.ctx.modal():
            from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415
            files, _ = QFileDialog.getOpenFileNames(self, "Joindre des fichiers", str(Path.home() / "Documents"))
        self.add_files(files)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasImage():
            e.acceptProposedAction()

    def dropEvent(self, e):
        md = e.mimeData()
        if md.hasUrls():
            self.add_files([u.toLocalFile() for u in md.urls() if u.isLocalFile()])
        elif md.hasImage():
            self.attach_bar.add(save_image(QImage(md.imageData()), "image"))
        e.acceptProposedAction()

    def focus_composer(self) -> None:
        self.composer.setFocus()

    def _use_suggestion(self, text: str) -> None:
        self.composer.setPlainText(text)
        cur = self.composer.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        self.composer.setTextCursor(cur)
        self.composer.setFocus()

    def _show_welcome(self, show: bool) -> None:
        self.welcome.setVisible(show)
        self.messages.setVisible(not show)

    # ------------------------------------------------------- signaux moteur
    def _on_added(self, conv_id: int, msg_id: int) -> None:
        if conv_id != self.current or self._released:
            return
        msg = self.ctx.store.message(msg_id)
        if msg:
            self._show_welcome(False)
            self.messages.add(msg)

    def _on_changed(self, conv_id: int, msg_id: int) -> None:
        if conv_id != self.current or self._released:
            return
        if msg_id not in self.messages.bubbles:
            self.open(conv_id)
        else:
            self.messages.refresh(msg_id)

    def _on_permission(self, conv_id: int, kind: str, category: str, detail: str) -> None:
        if conv_id != self.current:
            self.open(conv_id)
        self.permission.show_request(kind, category, detail)

    def _on_busy(self, busy: bool) -> None:
        self.stop_btn.setVisible(busy)
        self._update_hint()

    def _update_hint(self) -> None:
        q = self.ctx.engine.queued_count()
        self.hint.setText((f"{q} message(s) en file d'attente" if q else "") if self.ctx.engine.busy else "")

    def _on_bubble_action(self, name: str, msg_id: int) -> None:
        msg = self.ctx.store.message(msg_id)
        if not msg or self.current is None:
            return
        if name == "copy":
            QGuiApplication.clipboard().setText(msg.content)
            b = self.messages.bubbles.get(msg_id)
            if b:
                b.buttons["copy"].setText("Copié ✓")
                QTimer.singleShot(1200, lambda: b.buttons["copy"].setText("Copier"))
        elif name in ("regen", "retry"):
            self.ctx.engine.regenerate(self.current, msg_id)
            self.open(self.current)
        elif name == "edit":
            with self.ctx.modal():
                text, ok = QInputDialog.getMultiLineText(self, "Modifier le message",
                                                         "La suite de la conversation sera régénérée :", msg.content)
            if ok and text.strip():
                self.ctx.engine.edit_user_message(self.current, msg_id, text)
                self.open(self.current)

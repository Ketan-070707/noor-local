"""Avatar flottant : la petite tete de Noor posee sur le bureau.

- clic : ouvre/ferme Noor ;  glisser : déplacer ;  Ctrl+molette : taille ;  clic droit : menu.
- position et taille memorisees ; ne prend jamais le focus ;
- etats : repos (respiration lente), réflexion (anneau tournant), terminé (eclat vert), erreur (anneau rouge).
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QConicalGradient, QCursor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

from noor.ui import theme
from noor.ui.context import AppContext

MARGIN = 14  # place pour le halo


class FloatingAvatar(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.ctx = ctx
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setToolTip("Noor - clique pour me parler")
        self.mode = "idle"
        self._t = 0.0
        self._press: QPoint | None = None
        self._dragged = False
        self._pix = None
        self._size = 84

        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)
        self._flash = QTimer(self, singleShot=True, interval=1600)
        self._flash.timeout.connect(lambda: self.set_mode("idle"))

        ctx.engine.busy_changed.connect(lambda b: self.set_mode("thinking" if b else "idle"))
        ctx.engine.reply_done.connect(self._on_done)
        ctx.cfg.on_change(self._on_cfg)
        self.apply_size(int(ctx.cfg.get("avatar_size")))
        self._restore_position()
        if ctx.cfg.get("avatar_visible"):
            self.show()

    # ---------------------------------------------------------------- taille
    def apply_size(self, size: int) -> None:
        self._size = max(48, min(160, size))
        side = self._size + 2 * MARGIN
        center = self.geometry().center() if self.isVisible() else None
        self.setFixedSize(side, side)
        self._pix = theme.circular_pixmap(self.ctx.face_path(), self._size, 2.0)
        if center is not None:
            self.move(center - QPoint(side // 2, side // 2))
        self.update()

    def _restore_position(self) -> None:
        pos = self.ctx.cfg.get("avatar_pos")
        if isinstance(pos, list) and len(pos) == 2:
            p = QPoint(int(pos[0]), int(pos[1]))
            if any(s.availableGeometry().contains(p + QPoint(self.width() // 2, self.height() // 2))
                   for s in QGuiApplication.screens()):
                self.move(p)
                return
        avail = QGuiApplication.primaryScreen().availableGeometry()
        self.move(avail.right() - self.width() - 24, avail.bottom() - self.height() - 24)

    # ----------------------------------------------------------------- etats
    def set_mode(self, mode: str) -> None:
        self.mode = mode
        animated = bool(self.ctx.cfg.get("animations"))
        if mode in ("thinking", "done") and animated:
            self._timer.start()
        elif mode == "idle":
            # au repos : aucune animation, donc zero CPU (objectif batterie)
            self._timer.stop()
        if mode == "thinking":
            self._timer.setInterval(33)
        if mode in ("done", "error"):
            self._flash.start()
        self.update()

    def _on_done(self, _conv: int, _msg: int, status: str) -> None:
        self.set_mode("done" if status == "done" else ("error" if status == "error" else "idle"))

    def _tick(self) -> None:
        self._t += self._timer.interval() / 1000.0
        self.update()

    def _on_cfg(self, key: str, value) -> None:
        if key == "avatar_visible":
            self.setVisible(bool(value))
        elif key == "avatar_size":
            self.apply_size(int(value))
        elif key in ("logo", "accent"):
            self.apply_size(self._size)
        elif key == "animations":
            self.set_mode(self.mode)

    # ---------------------------------------------------------------- dessin
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = self._size / 2
        accent = QColor(self.ctx.cfg.get("accent"))
        if self.mode == "thinking" and self.ctx.cfg.get("animations"):
            c = QPointF(c.x(), c.y() + 1.5 * math.sin(self._t * 5))  # petit hochement pendant la reflexion

        # ombre douce
        for i in range(6):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 14))
            p.drawEllipse(QPointF(c.x(), c.y() + 3), r + 6 - i, r + 6 - i)

        # halo / anneau selon l'etat
        ring = QRectF(c.x() - r - 4, c.y() - r - 4, 2 * r + 8, 2 * r + 8)
        if self.mode == "thinking":
            grad = QConicalGradient(c, -math.degrees(self._t * 4))
            grad.setColorAt(0.0, accent)
            grad.setColorAt(0.5, QColor(accent.red(), accent.green(), accent.blue(), 0))
            grad.setColorAt(1.0, accent)
            p.setPen(QPen(grad, 4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(ring)
        elif self.mode == "done":
            p.setPen(QPen(QColor(theme.GREEN), 4))
            p.drawEllipse(ring)
        elif self.mode == "error":
            p.setPen(QPen(QColor(theme.RED), 4))
            p.drawEllipse(ring)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 200), 2.5))
            p.drawEllipse(ring.adjusted(1.5, 1.5, -1.5, -1.5))

        if self._pix is not None:
            p.drawPixmap(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), self._pix, QRectF(self._pix.rect()))

        # petite pastille d'activite
        dot = QColor(theme.GREEN) if self.mode != "thinking" else accent
        p.setPen(QPen(QColor(0, 0, 0), 2))
        p.setBrush(dot)
        p.drawEllipse(QPointF(c.x() + r * 0.72, c.y() + r * 0.72), 6, 6)

    # ----------------------------------------------------------------- souris
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._origin = self.pos()
            self._dragged = False
        elif e.button() == Qt.MouseButton.RightButton:
            self._menu(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        if self._press is None:
            return
        delta = e.globalPosition().toPoint() - self._press
        if not self._dragged and delta.manhattanLength() > 4:
            self._dragged = True
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
        if self._dragged:
            self.move(self._origin + delta)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        self._press = None
        self.unsetCursor()
        if self._dragged:
            self.ctx.cfg.set("avatar_pos", [self.x(), self.y()])
        else:
            self.ctx.action("toggle")

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            step = 8 if e.angleDelta().y() > 0 else -8
            self.ctx.cfg.set("avatar_size", max(48, min(160, self._size + step)))

    def _menu(self, pos: QPoint) -> None:
        m = QMenu()
        m.addAction("Ouvrir Noor", lambda: self.ctx.action("toggle"))
        if self.ctx.engine.busy:
            m.addAction("Stop", self.ctx.engine.stop)
        m.addAction("Réglages", lambda: self.ctx.action("settings"))
        m.addSeparator()
        m.addAction("Masquer l'avatar", lambda: self.ctx.cfg.set("avatar_visible", False))
        m.addAction("Quitter Noor", lambda: self.ctx.action("quit"))
        with self.ctx.modal():
            m.exec(pos)

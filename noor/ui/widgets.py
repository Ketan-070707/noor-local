"""Composants facon iOS : interrupteur anime, contrôle segmente, groupes de réglages, points de saisie,
pastilles de couleur, et filtre anti-molette (la molette fait defiler la page au lieu de changer les valeurs)."""
from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QAbstractSlider, QAbstractSpinBox, QComboBox, QFrame, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from noor.ui import theme


# --------------------------------------------------------------- interrupteur
class Switch(QAbstractButton):
    """Interrupteur iOS (vert quand actif), avec glissement anime du bouton."""

    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 28)
        self._pos = 1.0 if checked else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.valueChanged.connect(self._set_pos)
        self.toggled.connect(self._animate)

    def _set_pos(self, v) -> None:
        self._pos = float(v)
        self.update()

    def _animate(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def sizeHint(self) -> QSize:
        return QSize(46, 28)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        off, on = QColor("#39393D"), QColor(theme.GREEN)
        t = self._pos
        track = QColor(int(off.red() + (on.red() - off.red()) * t), int(off.green() + (on.green() - off.green()) * t),
                       int(off.blue() + (on.blue() - off.blue()) * t))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 0, 46, 28), 14, 14)
        x = 2 + t * 18
        p.setBrush(QColor(0, 0, 0, 40))
        p.drawEllipse(QRectF(x, 3, 24, 24))
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(x, 2, 24, 24))


# ---------------------------------------------------------- controle segmente
class Segmented(QFrame):
    changed = Signal(object)

    def __init__(self, options: list[tuple[str, object]], current=None, parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self._buttons: list[tuple[QPushButton, object]] = []
        for label, value in options:
            b = QPushButton(label)
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, v=value: self.set_value(v, emit=True))
            lay.addWidget(b)
            self._buttons.append((b, value))
        self.set_value(current if current is not None else options[0][1])

    def set_value(self, value, emit: bool = False) -> None:
        for b, v in self._buttons:
            b.setChecked(v == value)
        self._value = value
        if emit:
            self.changed.emit(value)

    def value(self):
        return self._value


# ------------------------------------------------------------ groupes iOS
class Group(QFrame):
    """Carte arrondie contenant des lignes separees par un trait fin (style Réglages iOS)."""

    def __init__(self, title: str = "", footer: str = "", parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        if title:
            t = QLabel(title.upper())
            t.setObjectName("GroupTitle")
            t.setContentsMargins(16, 0, 0, 0)
            outer.addWidget(t)
        self.card = QFrame()
        self.card.setObjectName("Group")
        self.rows = QVBoxLayout(self.card)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        outer.addWidget(self.card)
        if footer:
            f = QLabel(footer)
            f.setObjectName("GroupFooter")
            f.setWordWrap(True)
            f.setContentsMargins(16, 0, 16, 0)
            outer.addWidget(f)
        self._count = 0

    def add(self, widget: QWidget) -> QWidget:
        if self._count:
            sep = QFrame()
            sep.setObjectName("Separator")
            sep.setFixedHeight(1)
            wrap = QHBoxLayout()
            wrap.setContentsMargins(16, 0, 0, 0)
            wrap.addWidget(sep)
            self.rows.addLayout(wrap)
        self.rows.addWidget(widget)
        self._count += 1
        return widget

    def row(self, title: str, control: QWidget | None = None, subtitle: str = "") -> QWidget:
        return self.add(Row(title, control, subtitle))

    def clear(self) -> None:
        """Retire toutes les lignes (pour reconstruire une liste)."""
        while self.rows.count():
            item = self.rows.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                lay = item.layout()
                while lay.count():
                    sub = lay.takeAt(0)
                    if sub.widget() is not None:
                        sub.widget().deleteLater()
        self._count = 0


class Row(QWidget):
    def __init__(self, title: str, control: QWidget | None = None, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setMinimumHeight(46)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 14, 8)
        lay.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(1)
        t = QLabel(title)
        t.setObjectName("RowTitle")
        t.setWordWrap(True)
        col.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("RowSubtitle")
            s.setWordWrap(True)
            col.addWidget(s)
        lay.addLayout(col, 1)
        if control is not None:
            lay.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)


class Block(QWidget):
    """Ligne pleine largeur (champ de texte, liste...) a l'interieur d'un groupe."""

    def __init__(self, *widgets: QWidget, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(8)
        for w in widgets:
            if isinstance(w, QWidget):
                lay.addWidget(w)
            else:
                lay.addLayout(w)


def page(title: str) -> tuple[QScrollArea, QVBoxLayout]:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    body = QWidget()
    lay = QVBoxLayout(body)
    lay.setContentsMargins(6, 4, 14, 24)
    lay.setSpacing(22)
    h = QLabel(title)
    h.setObjectName("PageTitle")
    lay.addWidget(h)
    area.setWidget(body)
    return area, lay


# --------------------------------------------------------- icones de menu
def icon_tile(glyph: str, color: str, size: int = 26) -> QPixmap:
    ratio = 2.0
    px = QPixmap(int(size * ratio), int(size * ratio))
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(QRectF(0, 0, size * ratio, size * ratio), 7 * ratio, 7 * ratio)
    f = QFont(theme.FONT_FALLBACK)
    f.setPixelSize(int(size * ratio * 0.55))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(QRectF(0, 0, size * ratio, size * ratio), Qt.AlignmentFlag.AlignCenter, glyph)
    p.end()
    px.setDevicePixelRatio(ratio)
    return px


# ------------------------------------------------------- pastilles couleur
class ColorDots(QWidget):
    picked = Signal(str)
    COLORS = ["#0A84FF", "#5E5CE6", "#BF5AF2", "#FF375F", "#FF453A", "#FF9F0A", "#FFD60A", "#30D158", "#64D2FF"]

    def __init__(self, current: str, parent=None):
        super().__init__(parent)
        self.current = current.upper()
        self.setFixedHeight(30)
        self.setMinimumWidth(len(self.COLORS) * 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, c in enumerate(self.COLORS):
            center = QPointF(15 + i * 30, 15)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c))
            p.drawEllipse(center, 11, 11)
            if c.upper() == self.current:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor("white"), 2))
                p.drawEllipse(center, 14, 14)

    def mousePressEvent(self, e):
        i = int(e.position().x() // 30)
        if 0 <= i < len(self.COLORS):
            self.current = self.COLORS[i].upper()
            self.update()
            self.picked.emit(self.COLORS[i])


# ---------------------------------------------------- points "en train d'ecrire"
class TypingDots(QWidget):
    """Les trois points iMessage, animes uniquement quand ils sont visibles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(46, 20)
        self._t = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, e):
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _tick(self):
        self._t += 0.033
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            phase = (math.sin(self._t * 6 - i * 0.7) + 1) / 2
            c = QColor(255, 255, 255, int(90 + 130 * phase))
            p.setBrush(c)
            p.drawEllipse(QPointF(9 + i * 14, 10 - 2.5 * phase), 4, 4)


# ------------------------------------------------------------- anti-molette
class WheelGuard(QObject):
    """La molette sur un curseur, une liste deroulante ou un champ numerique NON sélectionné fait defiler
    la page au lieu de modifier la valeur (corrige « tout bouge quand je passe la souris sur les réglages »)."""

    def __init__(self, area: QScrollArea):
        super().__init__(area)
        self.area = area

    def eventFilter(self, obj, e):
        # liste deroulante ouverte : la molette doit faire defiler la liste, pas la page
        if isinstance(obj, QComboBox) and obj.view().isVisible():
            return False
        if e.type() == QEvent.Type.Wheel and not obj.hasFocus():
            bar = self.area.verticalScrollBar()
            bar.setValue(bar.value() - int(e.angleDelta().y() / 1.5))
            return True
        return False

    @classmethod
    def protect(cls, area: QScrollArea) -> None:
        guard = cls(area)
        for w in area.widget().findChildren(QWidget):
            if isinstance(w, (QAbstractSlider, QAbstractSpinBox, QComboBox)):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                w.installEventFilter(guard)
            if isinstance(w, QComboBox):
                w.setMaxVisibleItems(12)


def expanding(w: QWidget) -> QWidget:
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return w

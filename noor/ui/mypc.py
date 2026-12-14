"""Onglet « Mon PC » : cartes facon iOS avec mini-graphiques en direct.

Les mesures tournent dans un thread, une fois par seconde, UNIQUEMENT quand l'onglet est visible.
"""
from __future__ import annotations

import threading
from collections import deque

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from noor.system import hwinfo
from noor.ui import theme
from noor.ui.context import AppContext


class _Bridge(QObject):
    static_ready = Signal(object)
    snapshot = Signal(object)


class Spark(QWidget):
    """Mini-graphique lisse des 60 dernieres secondes."""

    def __init__(self, color: str, maximum: float | None = 100.0, parent=None):
        super().__init__(parent)
        self.values: deque[float] = deque(maxlen=60)
        self.color = QColor(color)
        self.maximum = maximum
        self.setFixedHeight(46)

    def push(self, v: float) -> None:
        self.values.append(v)
        self.update()

    def paintEvent(self, _):
        if len(self.values) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        top = self.maximum or max(1.0, max(self.values) * 1.2)
        step = w / (self.values.maxlen - 1)
        x0 = w - step * (len(self.values) - 1)
        pts = [QPointF(x0 + i * step, h - 2 - (h - 4) * min(1.0, v / top)) for i, v in enumerate(self.values)]
        line = QPainterPath(pts[0])
        for a, b in zip(pts, pts[1:]):
            mid = (a.x() + b.x()) / 2
            line.cubicTo(QPointF(mid, a.y()), QPointF(mid, b.y()), b)
        area = QPainterPath(line)
        area.lineTo(pts[-1].x(), h)
        area.lineTo(pts[0].x(), h)
        area.closeSubpath()
        grad = QLinearGradient(0, 0, 0, h)
        c1, c2 = QColor(self.color), QColor(self.color)
        c1.setAlpha(90)
        c2.setAlpha(0)
        grad.setColorAt(0, c1)
        grad.setColorAt(1, c2)
        p.fillPath(area, grad)
        p.setPen(QPen(self.color, 2))
        p.drawPath(line)


class Bar(QWidget):
    def __init__(self, color: str, warn_high: bool = True, parent=None):
        super().__init__(parent)
        self.warn_high = warn_high  # rouge quand c'est plein (disque) ; pas pour la batterie
        self.ratio = 0.0
        self.color = QColor(color)
        self.setFixedHeight(8)

    def set_ratio(self, r: float) -> None:
        self.ratio = max(0.0, min(1.0, r))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        bg = QPainterPath()
        bg.addRoundedRect(r, 4, 4)
        p.fillPath(bg, QColor(theme.SURFACE_3))
        if self.ratio > 0:
            fg = QPainterPath()
            fg.addRoundedRect(QRectF(0, 0, max(8.0, r.width() * self.ratio), r.height()), 4, 4)
            col = self.color
            if self.warn_high:
                col = QColor(theme.RED) if self.ratio > 0.9 else (QColor(theme.ORANGE) if self.ratio > 0.75 else col)
            p.fillPath(fg, col)


class Card(QFrame):
    def __init__(self, title: str, color: str, parent=None):
        super().__init__(parent)
        self.setObjectName("Group")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 14, 16, 14)
        self.lay.setSpacing(4)
        head = QHBoxLayout()
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {color}; font-size: 9pt;")
        t = QLabel(title.upper())
        t.setObjectName("GroupTitle")
        head.addWidget(dot)
        head.addWidget(t)
        head.addStretch(1)
        self.lay.addLayout(head)
        self.big = QLabel("--")
        self.big.setFont(theme.app_font(22, theme.QFont.Weight.Bold))
        self.lay.addWidget(self.big)
        self.sub = QLabel("")
        self.sub.setObjectName("Muted")
        self.sub.setWordWrap(True)
        self.lay.addWidget(self.sub)


class MyPCPage(QScrollArea):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        outer = QVBoxLayout(body)
        outer.setContentsMargins(4, 0, 12, 16)
        outer.setSpacing(14)
        self.setWidget(body)

        head = QHBoxLayout()
        title = QLabel("Mon PC")
        title.setObjectName("PageTitle")
        self.host = QLabel("")
        self.host.setObjectName("Muted")
        boost = QPushButton("Optimiser maintenant")
        boost.setObjectName("Accent")
        boost.setCursor(Qt.CursorShape.PointingHandCursor)
        boost.clicked.connect(lambda: self.ctx.action(
            "ask", "Optimise mon PC maintenant : libère la RAM et ferme ce qui est inutile en arrière-plan, "
                   "sans toucher à ce sur quoi je travaille. Donne-moi les chiffres avant/après."))
        ask = QPushButton("Analyser")
        ask.setCursor(Qt.CursorShape.PointingHandCursor)
        ask.clicked.connect(self._ask_noor)
        head.addWidget(title)
        head.addWidget(self.host, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        head.addWidget(ask)
        head.addWidget(boost)
        outer.addLayout(head)

        grid = QGridLayout()
        grid.setSpacing(14)
        acc = ctx.cfg.get("accent")
        self.cpu = Card("Processeur", acc)
        self.cpu_spark = Spark(acc)
        self.cpu.lay.addWidget(self.cpu_spark)
        self.ram = Card("Mémoire", "#64D2FF")
        self.ram_spark = Spark("#64D2FF")
        self.ram.lay.addWidget(self.ram_spark)
        self.bat = Card("Batterie", theme.GREEN)
        self.bat_bar = Bar(theme.GREEN, warn_high=False)
        self.bat.lay.addWidget(self.bat_bar)
        self.bat.lay.addStretch(1)
        self.net = Card("Réseau", "#BF5AF2")
        self.net_spark = Spark("#BF5AF2", None)
        self.net.lay.addWidget(self.net_spark)
        self.disk = Card("Stockage", theme.ORANGE)
        self.disk_rows = QVBoxLayout()
        self.disk_rows.setSpacing(8)
        self.disk.lay.addLayout(self.disk_rows)
        self.disk.lay.addStretch(1)
        self.sys = Card("Système", "#8E8E93")
        self.sys.big.setFont(theme.app_font(13, theme.QFont.Weight.DemiBold))
        self.sys.lay.addStretch(1)
        self.procs = Card("Applications les plus gourmandes", theme.RED)
        self.procs.big.hide()
        self.proc_label = QLabel()
        self.proc_label.setTextFormat(Qt.TextFormat.RichText)
        self.procs.lay.addWidget(self.proc_label)

        grid.addWidget(self.cpu, 0, 0)
        grid.addWidget(self.ram, 0, 1)
        grid.addWidget(self.bat, 0, 2)
        grid.addWidget(self.net, 1, 0)
        grid.addWidget(self.disk, 1, 1)
        grid.addWidget(self.sys, 1, 2)
        grid.addWidget(self.procs, 2, 0, 1, 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        outer.addLayout(grid)
        note = QLabel("Température du processeur et charge de la carte graphique : non disponibles via Windows "
                      "sans pilote dédié, donc non affichées plutôt qu'inventées.")
        note.setObjectName("GroupFooter")
        note.setWordWrap(True)
        outer.addWidget(note)
        outer.addStretch(1)

        self._bridge = _Bridge()
        self._bridge.static_ready.connect(self._on_static)
        self._bridge.snapshot.connect(self._on_snapshot)
        self._static: hwinfo.StaticInfo | None = None
        self._last: hwinfo.Snapshot | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._disk_widgets: dict[str, tuple[QLabel, Bar]] = {}

    # ---------------------------------------------- collecte (thread, visible seulement)
    def showEvent(self, e):
        super().showEvent(e)
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="noor-mypc")
            self._thread.start()

    def hideEvent(self, e):
        self._stop.set()
        super().hideEvent(e)

    def _loop(self) -> None:
        try:
            if self._static is None:
                self._bridge.static_ready.emit(hwinfo.static_info())
            col = hwinfo.Collector()
            while not self._stop.wait(1.0):
                self._bridge.snapshot.emit(col.sample())
        except Exception:  # un capteur qui echoue ne doit jamais faire tomber Noor
            from noor.system import log  # noqa: PLC0415
            log.get("mypc").exception("Collecte materielle")

    # ------------------------------------------------------------- affichage
    def _on_static(self, st: hwinfo.StaticInfo) -> None:
        self._static = st
        self.host.setText(f"  {st.hostname}")
        self.cpu.sub.setText(f"{st.cpu}\n{st.cores} cœurs · {st.threads} threads")
        gpus = "\n".join(st.gpus) if st.gpus else hwinfo.UNAVAILABLE
        self.sys.big.setText(st.windows)
        self._sys_static = f"Carte graphique : {gpus}"

    def _on_snapshot(self, s: hwinfo.Snapshot) -> None:
        self._last = s
        freq = f" · {s.cpu_freq_mhz / 1000:.2f} GHz" if s.cpu_freq_mhz else ""
        self.cpu.big.setText(f"{s.cpu_percent:.0f} %")
        if self._static:
            self.cpu.sub.setText(f"{self._static.cpu}\n{self._static.cores} cœurs · {self._static.threads} threads"
                                 f"{freq}")
        self.cpu_spark.push(s.cpu_percent)
        self.ram.big.setText(f"{s.ram_percent:.0f} %")
        self.ram.sub.setText(f"{s.ram_used_gb:.1f} Go utilisés sur {s.ram_total_gb:.1f} Go\n"
                             f"{s.ram_total_gb - s.ram_used_gb:.1f} Go disponibles")
        self.ram_spark.push(s.ram_percent)
        if s.battery_percent is None:
            self.bat.big.setText("—")
            self.bat.sub.setText("Batterie : non disponible")
        else:
            self.bat.big.setText(f"{s.battery_percent:.0f} %")
            state = "En charge" if s.battery_plugged else "Sur batterie"
            left = (f" · environ {hwinfo.human_duration(s.battery_left_s)} restantes"
                    if s.battery_left_s and not s.battery_plugged else "")
            self.bat.sub.setText(state + left)
            self.bat_bar.color = QColor(theme.GREEN if s.battery_percent > 20 else theme.RED)
            self.bat_bar.set_ratio(s.battery_percent / 100)
        self.net.big.setText(f"↓ {hwinfo.human_rate(s.net_down_bps)}")
        wifi = f"Wi-Fi : {s.wifi_ssid} ({s.wifi_signal})" if s.wifi_ssid else "Wi-Fi : non connecté ou filaire"
        self.net.sub.setText(f"↑ {hwinfo.human_rate(s.net_up_bps)}\n{wifi}")
        self.net_spark.push(s.net_down_bps)
        for drive, free, total in s.disks:
            if drive not in self._disk_widgets:
                lab = QLabel()
                bar = Bar(theme.ORANGE)
                self.disk_rows.addWidget(lab)
                self.disk_rows.addWidget(bar)
                self._disk_widgets[drive] = (lab, bar)
            lab, bar = self._disk_widgets[drive]
            lab.setText(f"{drive}  —  {free:.0f} Go libres sur {total:.0f} Go")
            bar.set_ratio(1 - free / total if total else 0)
        if self._disk_widgets:
            first = s.disks[0] if s.disks else None
            self.disk.big.setText(f"{first[1]:.0f} Go libres" if first else "—")
        self.sys.sub.setText(f"Allumé depuis {hwinfo.human_duration(s.uptime_s)}\n{getattr(self, '_sys_static', '')}")
        rows = "".join(
            f"<tr><td style='padding:3px 18px 3px 0'>{n}</td>"
            f"<td style='color:{theme.TEXT_2}; padding-right:18px' align='right'>{c:.0f} % CPU</td>"
            f"<td style='color:{theme.TEXT_2}' align='right'>{m:,.0f} Mo</td></tr>".replace(",", " ")
            for n, c, m in s.top)
        self.proc_label.setText(f"<table width='100%'>{rows}</table>")

    def _ask_noor(self) -> None:
        if not (self._static and self._last):
            return
        text = ("Analyse l'état de mon PC à partir de ces mesures réelles, dis-moi ce qui consomme trop et "
                "propose des actions concrètes :\n\n" + hwinfo.summary_for_ai(self._static, self._last))
        self.ctx.action("ask", text)

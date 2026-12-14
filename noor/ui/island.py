"""Dynamic Island : la pilule en haut de l'écran qui se transforme en application complete.

Points clés :
- repliée, la pilule LAISSE PASSER LES CLICS (fenetre transparente aux clics) : elle ne bloque jamais
  ce qui est derriere (onglets du navigateur, barres de titre...) ;
- elle ne devient cliquable que si la souris reste dessus ~0,3 s sans bouton enfonce : elle grossit
  légèrement pour le signaler, un clic l'ouvre ;
- la fenetre a toujours exactement la taille visible de la pilule ; jamais de vol de focus repliée.
"""
from __future__ import annotations

import math
import time
from collections import deque
from datetime import datetime

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from noor.system import winapi
from noor.ui import theme
from noor.ui.chat import ChatPage
from noor.ui.context import AppContext
from noor.ui.mypc import MyPCPage
from noor.ui.settings import SettingsPage
from noor.ui.study import StudyPage
from noor.ui.widgets import Segmented

SIZES = {"compact": (190, 34), "activity": (370, 50), "music": (380, 70)}   # music : animation façon iPhone
HOVER_GROW = (22, 6)
EXPANDED = (940, 680)
TOP_GAP = 8
ARM_S = 0.9              # la pilule ne capte la souris qu'apres 0,9 s IMMOBILE dessus (sinon les clics passent)
ARM_JITTER = 4           # tolerance de mouvement (pixels) pendant ce temps
SEE_THROUGH = 0.12       # opacite de la pilule quand la souris s'en approche : on voit ce qu'il y a derriere
NEAR_MARGIN = (36, 24)   # distance (x, y) a partir de laquelle elle s'efface
STATE_POPUP_S = 2.0      # lecture/pause : animation plus courte qu'un nouveau titre
COVER_PX = 128           # taille de la pochette gardee en memoire
MUSIC_GRACE_S = 5.0      # au lancement de Noor : pas d'animation pour la musique deja en cours


class MainPanel(QWidget):
    """Contenu de l'état developpe."""
    collapse_requested = Signal()

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self.ctx = ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.logo = QLabel()
        self.logo.setPixmap(theme.circular_pixmap(ctx.logo_path(), 30, 2.0))
        name_col = QVBoxLayout()
        name_col.setSpacing(0)
        name = QLabel("Noor")
        name.setFont(theme.app_font(13, theme.QFont.Weight.Bold))
        self.state = QLabel("En ligne")
        self.state.setObjectName("Muted")
        name_col.addWidget(name)
        name_col.addWidget(self.state)
        self.tabs = Segmented([("Discussion", 0), ("Révisions", 3), ("Mon PC", 2), ("Réglages", 1)], 0)
        self.tabs.changed.connect(self.show_page)
        close = QPushButton("✕")
        close.setObjectName("Ghost")
        close.setToolTip("Replier (Échap)")
        close.setFixedSize(30, 30)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.collapse_requested.emit)
        head.addWidget(self.logo)
        head.addLayout(name_col)
        head.addStretch(1)
        head.addWidget(self.tabs)
        head.addStretch(1)
        head.addWidget(close)

        self.pages = QStackedWidget()
        self.chat = ChatPage(ctx)
        self.settings = SettingsPage(ctx)
        self.mypc = MyPCPage(ctx)
        self.pages.addWidget(self.chat)
        self.pages.addWidget(self.settings)
        self.pages.addWidget(self.mypc)
        self.study = StudyPage(ctx)
        self.pages.addWidget(self.study)
        lay.addLayout(head)
        lay.addWidget(self.pages, 1)

        ctx.engine.activity.connect(self._on_activity)
        ctx.engine.busy_changed.connect(lambda b: None if b else self.state.setText("En ligne"))

    def _on_activity(self, text: str) -> None:
        self.state.setText(text or "En ligne")

    def show_page(self, idx: int) -> None:
        self.pages.setCurrentIndex(idx)
        self.tabs.set_value(idx)
        if idx == 1:
            self.settings.refresh()
        elif idx == 3:
            self.study.refresh()
            self.study.setFocus()
        else:
            self.chat.focus_composer()

    def ask(self, text: str) -> None:
        """Envoie une demande preparee (ex. depuis Mon PC) dans la discussion."""
        self.show_page(0)
        self.chat.composer.setPlainText(text)
        self.chat.submit()

    def reload_images(self) -> None:
        self.logo.setPixmap(theme.circular_pixmap(self.ctx.logo_path(), 30, 2.0))
        self.chat.bg.reload()


class Island(QWidget):
    expanded_changed = Signal(bool)

    def __init__(self, ctx: AppContext):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint)
        self.ctx = ctx
        self.setWindowTitle("NOOR")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        # Etat : initialise AVANT toute construction qui pourrait declencher un dessin.
        self.state = "compact"
        self._busy = False
        self._activity = ""
        self._phase = 0.0
        self._hidden_for_fullscreen = False
        self._hovering = False
        self._arm_anchor = None
        self._click_through = None
        self._listening = False
        self._voice_state = ""
        self._music: dict | None = None
        self._music_since = time.monotonic()   # debut de l'observation : delai de grace au lancement
        self._popup_kind = ""               # track (nouveau titre) | state (lecture/pause)
        self._cover_key: tuple | None = None
        self._cover_pix: QPixmap | None = None
        self._cover_color: QColor | None = None
        self._wake = False
        self._pomo: dict | None = None
        self._levels: deque[float] = deque([0.0] * 24, maxlen=24)
        self._logo = theme.circular_pixmap(ctx.logo_path(), 26, 2.0)
        self._radius = SIZES["compact"][1] / 2

        self.panel = MainPanel(ctx, self)
        self.panel.hide()
        self.panel.collapse_requested.connect(self.collapse)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(380)
        self._anim.setEasingCurve(QEasingCurve.Type.OutBack)
        self._anim.valueChanged.connect(self._on_anim)
        self._anim.finished.connect(self._on_anim_done)
        self._from = QRect()
        self._to = QRect()

        self._clock = QTimer(self, interval=15_000)
        self._clock.timeout.connect(self.update)
        self._clock.start()
        self._pulse = QTimer(self, interval=33)
        self._pulse.timeout.connect(self._tick)
        self._fullscreen_timer = QTimer(self, interval=2000)
        self._fullscreen_timer.timeout.connect(self._check_fullscreen)
        self._fullscreen_timer.start()
        self._fade_target = 1.0
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._hover_timer = QTimer(self, interval=50)
        self._hover_timer.timeout.connect(self._poll_hover)
        self._hover_timer.start()
        self._music_timer = QTimer(self, interval=1000)
        self._music_timer.timeout.connect(self._poll_music)
        self._music_timer.start()
        self._pomo_timer = QTimer(self, interval=1000)
        self._pomo_timer.timeout.connect(self._tick_pomodoro)
        self._activity_timer = QTimer(self, singleShot=True, interval=3500)
        self._activity_timer.timeout.connect(self._end_activity)
        self._popup_timer = QTimer(self, singleShot=True)
        self._popup_timer.timeout.connect(self._end_music_popup)

        ctx.engine.busy_changed.connect(self.set_busy)
        ctx.engine.activity.connect(self._on_activity)
        ctx.cfg.on_change(self._on_cfg)
        self._set_focusable(False)
        self.setGeometry(self._target_rect("compact"))
        if ctx.cfg.get("island_mode") == "visible":
            self.show()

    # -------------------------------------------------------- clics traversants
    def _apply_click_through(self, enabled: bool, force: bool = False) -> None:
        if not force and enabled == self._click_through:
            return
        self._click_through = enabled
        if self.isVisible():
            winapi.set_click_through(int(self.winId()), enabled)

    def showEvent(self, e):
        super().showEvent(e)
        self._apply_click_through(not self.expanded and not self._hovering, force=True)

    def _poll_hover(self) -> None:
        """La pilule laisse TOUJOURS passer les clics, sauf si le curseur reste immobile dessus ~1 s :
        elle s'agrandit alors un peu (signe qu'elle est cliquable). Passer dessus ou cliquer derriere
        (onglet, barre de titre...) n'est donc jamais bloque."""
        if self.expanded or not self.isVisible() or self._anim.state() == QVariantAnimation.State.Running:
            return
        pos = QCursor.pos()
        base = self._target_rect(self.state, hover=False)
        near = base.adjusted(-NEAR_MARGIN[0], -NEAR_MARGIN[1], NEAR_MARGIN[0], NEAR_MARGIN[1]).contains(pos)
        self._fade_to(1.0 if (self._hovering or not near) else SEE_THROUGH)
        if self._hovering:
            if not self.geometry().adjusted(-6, -6, 6, 10).contains(pos):
                self._hovering = False
                self._arm_anchor = None
                self._apply_click_through(True)
                self._move_to(self._target_rect(self.state), animate=True, duration=180)
            return
        # securite : si Windows a perdu le style (fenetre recreee...), on le remet
        if self._click_through and not winapi.is_click_through(int(self.winId())):
            self._apply_click_through(True, force=True)
        inside = base.contains(pos)
        if not inside or winapi.mouse_button_down():
            self._arm_anchor = None
            return
        now = time.monotonic()
        a = self._arm_anchor
        if a is None or abs(pos.x() - a[0]) + abs(pos.y() - a[1]) > ARM_JITTER:
            self._arm_anchor = (pos.x(), pos.y(), now)
        elif now - a[2] >= ARM_S:
            self._hovering = True
            self._arm_anchor = None
            self._fade_to(1.0)
            self._apply_click_through(False)
            self._move_to(self._target_rect(self.state), animate=True, duration=200)

    # ------------------------------------------------------ musique & Pomodoro
    def _poll_music(self) -> None:
        cfg = self.ctx.cfg
        if not (cfg.get("music_in_island") or cfg.get("music_popup")):
            if self._music is not None:
                self._music = None
                self.update()
            return
        if self.expanded or self._hidden_for_fullscreen:
            return
        from noor.system import media  # noqa: PLC0415
        try:
            m = media.now_playing()
        except Exception:
            m = None
        first = time.monotonic() - self._music_since < MUSIC_GRACE_S   # la source de la musique se met en place
        if m == self._music:
            return
        prev, self._music = self._music, m
        if m and m.get("title") and not first:
            new_track = not prev or (prev.get("title"), prev.get("artist")) != (m["title"], m.get("artist"))
            if new_track and m.get("playing"):
                self._show_music_popup("track")
            elif not new_track and prev.get("playing") != m.get("playing"):
                self._show_music_popup("state")
        if not m and self.state == "music":
            self._end_music_popup(force=True)
        if bool(m) != bool(prev):
            self._refit()
        self.update()

    # ----------------------------------------------- animation « nouveau titre »
    def _show_music_popup(self, kind: str) -> None:
        """La pilule s'ouvre avec la pochette, le titre et des barres qui dansent, puis se replie seule."""
        cfg = self.ctx.cfg
        if (not cfg.get("music_popup") or time.monotonic() - self._music_since < MUSIC_GRACE_S or self.expanded or self._busy or self._listening or self._voice_state
                or self._hidden_for_fullscreen or self.state == "activity"):
            return
        self._popup_kind = kind
        self._load_cover()
        if not self.isVisible():                 # mode « pilule cachee » : elle apparait juste pour l'animation
            self.setGeometry(self._target_rect("compact"))
            self.show()
        if not self._pulse.isActive():
            self._pulse.start()
        secs = float(cfg.get("music_popup_seconds") or 5) if kind == "track" else STATE_POPUP_S
        self._popup_timer.start(int(secs * 1000))
        if self.state != "music":
            self.set_state("music")
        else:
            self.update()

    def _end_music_popup(self, force: bool = False) -> None:
        if self.state != "music":
            return
        if self._hovering and not force:         # souris dessus : on la laisse ouverte
            self._popup_timer.start(1500)
            return
        self._popup_timer.stop()
        if not self._busy and not self._listening and not self._voice_state:
            self._pulse.stop()
        if not self.isVisible():                 # cachee entre-temps (plein ecran) : on ne la reaffiche pas
            self.state = "compact"
            return
        self.set_state("compact")
        if self.ctx.cfg.get("island_mode") == "hidden":
            QTimer.singleShot(420, self._hide_if_compact)

    def _load_cover(self) -> None:
        """Charge la pochette du morceau en cours (elle peut arriver une fraction de seconde apres le titre)."""
        m = self._music
        key = (m.get("title") or "", m.get("artist") or "") if m else None
        if key != self._cover_key:
            self._cover_key, self._cover_pix, self._cover_color = key, None, None
        if key is None or self._cover_pix is not None:
            return
        from noor.system import media  # noqa: PLC0415
        data = media.cover(*key)
        if not data:
            return
        pix = QPixmap()
        if pix.loadFromData(data):
            self._cover_pix = pix.scaled(COVER_PX, COVER_PX, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                         Qt.TransformationMode.SmoothTransformation)
            self._cover_color = self._vivid_color(self._cover_pix)

    @staticmethod
    def _vivid_color(pix: QPixmap) -> QColor | None:
        """Couleur la plus vive de la pochette (pour les barres), eclaircie pour rester lisible sur le noir."""
        img = pix.toImage().scaled(12, 12, Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
        best, score = None, -1.0
        for y in range(img.height()):
            for x in range(img.width()):
                c = QColor(img.pixel(x, y))
                h, sat, light, _ = c.getHsl()
                if light < 35 or light > 235:
                    continue
                sc = sat * (1.0 - abs(light - 140) / 200)
                if sc > score:
                    best, score = c, sc
        if best is None or best.hslSaturation() < 45:
            return QColor(theme.TEXT)            # pochette grise / noir et blanc : barres blanches
        h, sat, light, _ = best.getHsl()
        return QColor.fromHsl(max(0, h), max(sat, 160), max(light, 150))

    def media(self, action: str) -> None:
        from noor.system import media  # noqa: PLC0415
        media.press(action)
        QTimer.singleShot(600, self._poll_music)

    def _media_rects(self) -> list[tuple[str, QRectF]]:
        h = self.height()
        size = 22.0
        x0 = self.width() - 14 - 3 * size - 8
        return [(a, QRectF(x0 + i * (size + 4), (h - size) / 2, size, size))
                for i, a in enumerate(("prev", "playpause", "next"))]

    def set_wake(self, on: bool) -> None:
        """Point orange : le micro ecoute « Hey Noor » (analyse locale)."""
        self._wake = on
        self.update()

    def start_pomodoro(self, work: int, brk: int) -> None:
        """Minuteur Pomodoro dans la pilule ; (0, 0) l'arrete."""
        if work <= 0:
            self._pomo = None
            self._pomo_timer.stop()
        else:
            self._pomo = {"phase": "work", "end": time.time() + work * 60, "work": work, "break": brk, "round": 1}
            self._pomo_timer.start()
        self._refit()
        self.update()

    def _refit(self) -> None:
        """Adapte la largeur de la pilule a son contenu (musique, minuteur)."""
        if not self.expanded and self.isVisible() and self._anim.state() != QVariantAnimation.State.Running:
            self._move_to(self._target_rect(self.state), animate=True, duration=240)

    def _tick_pomodoro(self) -> None:
        if not self._pomo:
            self._pomo_timer.stop()
            return
        if time.time() >= self._pomo["end"]:
            pm = self._pomo
            if pm["phase"] == "work":
                pm.update(phase="break", end=time.time() + pm["break"] * 60)
                self.ctx.action("notify", "Pause !", f"Séance {pm['round']} terminée : {pm['break']} min de pause.")
            else:
                pm.update(phase="work", end=time.time() + pm["work"] * 60, round=pm["round"] + 1)
                self.ctx.action("notify", "Au travail", f"Séance {pm['round']} : {pm['work']} min de concentration.")
        if not self.expanded:
            self.update()

    def _compact_text(self) -> str:
        if self._pomo:
            left = max(0, int(self._pomo["end"] - time.time()))
            label = "Révision" if self._pomo["phase"] == "work" else "Pause"
            return f"{label}  {left // 60:02d}:{left % 60:02d}"
        if (self._music and self._hovering and self.ctx.cfg.get("music_in_island")
                and (self._music.get("title") or self._music.get("playing") is False)):
            m = self._music
            if not m.get("title"):
                return "♪ En pause"
            return ("♪ " if m.get("playing") else "❚❚ ") + m["title"] + (f" · {m['artist']}" if m.get("artist") else "")
        return datetime.now().strftime("%H:%M")

    def _fade_to(self, target: float) -> None:
        """La pilule s'efface quand la souris approche : on voit et on clique ce qu'il y a derriere."""
        if abs(self._fade_target - target) < 0.01:
            return
        self._fade_target = target
        self._fade.stop()
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(target)
        self._fade.setDuration(140 if target < 1 else 220)
        self._fade.start()

    # ------------------------------------------------------------- placement
    def _screen(self):
        if self.ctx.cfg.get("island_follow_mouse") and not self.expanded:
            s = QGuiApplication.screenAt(QCursor.pos())
            if s:
                return s
        return self.screen() or QGuiApplication.primaryScreen()

    def _target_rect(self, state: str, hover: bool | None = None) -> QRect:
        screen = self._screen()
        geo = screen.geometry()
        avail = screen.availableGeometry()
        if state == "expanded":
            w = min(EXPANDED[0], int(avail.width() * 0.94))
            h = min(EXPANDED[1], int(avail.height() * 0.9))
        else:
            w, h = SIZES[state]
            hovering = self._hovering if hover is None else hover
            music_hover = bool(self._music) and hovering and self.ctx.cfg.get("music_in_island")
            if state == "compact" and (self._pomo or music_hover):
                w += 70                      # place pour le titre (au survol) / le minuteur
            if hovering:
                w, h = w + HOVER_GROW[0], h + HOVER_GROW[1]
                if state == "compact" and music_hover and not self._pomo:
                    w += 60                  # boutons precedent / lecture / suivant
        x = geo.x() + (geo.width() - w) // 2
        return QRect(x, geo.y() + TOP_GAP, w, h)

    def _set_focusable(self, focusable: bool) -> None:
        was_visible = self.isVisible()
        flags = self.windowFlags()
        if focusable:
            flags &= ~Qt.WindowType.WindowDoesNotAcceptFocus
        else:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        if flags != self.windowFlags():
            geo = self.geometry()
            self.setWindowFlags(flags)  # recree la fenetre native : showEvent reapplique les clics traversants
            self.setGeometry(geo)
            if was_visible:
                self.show()

    def _move_to(self, rect: QRect, animate: bool, duration: int = 380) -> None:
        self._from = self.geometry()
        self._to = rect
        if animate and self.ctx.cfg.get("animations") and self._from != self._to:
            self._anim.stop()
            self._anim.setDuration(duration)
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.start()
        else:
            self._on_anim(1.0)
            self._on_anim_done()

    # ---------------------------------------------------------------- etats
    @property
    def expanded(self) -> bool:
        return self.state == "expanded"

    def set_state(self, state: str, animate: bool | None = None) -> None:
        if animate is None:
            animate = bool(self.ctx.cfg.get("animations"))
        prev = self.state
        self.state = state
        if state == "expanded":
            self._hovering = False
            self._fade.stop()
            self._fade_target = 1.0
            self.setWindowOpacity(1.0)
            self._apply_click_through(False)
            self._set_focusable(True)
        else:
            self.panel.hide()
        if not self.isVisible():
            self.show()
        self._move_to(self._target_rect(state), animate)
        if (prev == "expanded") != (state == "expanded"):
            self.expanded_changed.emit(state == "expanded")

    def expand(self) -> None:
        self._hidden_for_fullscreen = False
        self.set_state("expanded")

    def collapse(self) -> None:
        if not self.expanded:
            return
        self._hovering = False
        self._arm_anchor = None
        self.set_state("activity" if self._busy else "compact")
        self._set_focusable(False)
        self._apply_click_through(True, force=True)
        if self.ctx.cfg.get("island_mode") == "hidden" and not self._busy:
            QTimer.singleShot(420, self._hide_if_compact)

    def toggle(self) -> None:
        if self.expanded and self.isVisible() and self.isActiveWindow():
            self.collapse()
        else:
            self.expand()
            self.raise_()
            self.activateWindow()

    def _hide_if_compact(self) -> None:
        if not self.expanded and not self._busy and self.ctx.cfg.get("island_mode") == "hidden":
            self.hide()

    def _on_anim(self, t) -> None:
        t = float(t)
        r = QRect(
            round(self._from.x() + (self._to.x() - self._from.x()) * t),
            round(self._from.y() + (self._to.y() - self._from.y()) * t),
            max(20, round(self._from.width() + (self._to.width() - self._from.width()) * t)),
            max(20, round(self._from.height() + (self._to.height() - self._from.height()) * t)),
        )
        self._radius = min(r.height() / 2, 30.0) if r.height() > 80 else r.height() / 2
        self.setGeometry(r)
        self.update()

    def _on_anim_done(self) -> None:
        self.setGeometry(self._to)
        if not self.expanded:
            self._apply_click_through(not self._hovering, force=True)
        self._log_position()
        self._radius = min(self._to.height() / 2, 30.0) if self._to.height() > 80 else self._to.height() / 2
        if self.state == "expanded":
            self.panel.setGeometry(self.rect())
            self.panel.show()
            self.raise_()
            self.activateWindow()
            if self.panel.pages.currentIndex() == 0:
                self.panel.chat.focus_composer()
        self.update()

    def _log_position(self) -> None:
        """Diagnostic : position demandee, position Qt et position reelle Windows."""
        if getattr(self, "_pos_logs", 0) >= 12:
            return
        self._pos_logs = getattr(self, "_pos_logs", 0) + 1
        try:
            from noor.system import log  # noqa: PLC0415
            scr = self.screen()
            native = winapi.window_rect(int(self.winId())) if self.isVisible() else None
            log.get("island").info(
                "etat=%s cible=%s qt=%s natif=%s ecran=%s geo=%s dpr=%.2f", self.state, self._to.getRect(),
                self.geometry().getRect(), native, scr.name() if scr else "?",
                scr.geometry().getRect() if scr else "?", scr.devicePixelRatio() if scr else 0)
        except Exception:
            pass

    # ------------------------------------------------------------------ voix
    def set_listening(self, on: bool) -> None:
        self._listening = on
        if on:
            self._levels.extend([0.0] * 24)
            self._activity_timer.stop()
            if not self._pulse.isActive():
                self._pulse.start()
            if not self.expanded:
                if not self.isVisible():
                    self.show()
                self.set_state("activity")
        else:
            if not self._busy:
                self._pulse.stop()
                self._activity_timer.start()
        self.update()

    def set_voice_state(self, st: str) -> None:
        """'' | listening | thinking | speaking : la pilule montre ou en est la conversation vocale."""
        self._voice_state = st
        if st in ("speaking", "thinking"):
            self._activity_timer.stop()
            if not self._pulse.isActive():
                self._pulse.start()
            if not self.expanded:
                if not self.isVisible():
                    self.show()
                self.set_state("activity")
        elif st == "" and not self._busy and not self._listening:
            self._pulse.stop()
            self._activity_timer.start()
        self.update()

    def push_level(self, lvl: float) -> None:
        self._levels.append(lvl)

    # -------------------------------------------------------------- activite
    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        if busy:
            self._activity_timer.stop()
            if not self._pulse.isActive():
                self._pulse.start()
            if not self.expanded:
                if not self.isVisible():
                    self.show()
                self.set_state("activity")
        else:
            self._pulse.stop()
            self._activity_timer.start()
        self.update()

    def _on_activity(self, text: str) -> None:
        self._activity = text
        self.update()

    def _end_activity(self) -> None:
        if not self._busy and not self._listening and not self._voice_state and self.state == "activity":
            self.set_state("compact")
            if self.ctx.cfg.get("island_mode") == "hidden":
                QTimer.singleShot(420, self._hide_if_compact)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.1) % (2 * math.pi)
        if self.state == "music" and self._cover_pix is None:
            self._load_cover()
        if not self.expanded:
            self.update()

    # ----------------------------------------------------------- plein ecran
    def _check_fullscreen(self) -> None:
        if not self.ctx.cfg.get("hide_in_fullscreen") or self.expanded:
            return
        full = winapi.foreground_is_fullscreen()
        if full and self.isVisible() and not self._busy:
            self._hidden_for_fullscreen = True
            self.hide()
        elif not full and self._hidden_for_fullscreen:
            self._hidden_for_fullscreen = False
            if self.ctx.cfg.get("island_mode") == "visible":
                self.setGeometry(self._target_rect(self.state))
                self.show()

    # --------------------------------------------------------------- reglages
    def _on_cfg(self, key: str, value) -> None:
        if key == "island_mode":
            if value == "visible" and not self.isVisible():
                self.setGeometry(self._target_rect(self.state))
                self.show()
            elif value == "hidden" and not self.expanded and not self._busy:
                self.hide()
        elif key == "logo":
            self._logo = theme.circular_pixmap(self.ctx.logo_path(), 26, 2.0)
            self.panel.reload_images()
            self.update()
        elif key in ("chat_background", "chat_veil", "chat_blur"):
            self.panel.chat.bg.reload()
        elif key in ("island_opacity", "accent"):
            self.update()
        elif key == "music_popup" and not value:
            self._end_music_popup(force=True)

    # ---------------------------------------------------------------- dessin
    def _stop_rect(self) -> QRectF:
        h = self.height()
        return QRectF(self.width() - h + 7, 7, h - 14, h - 14)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        alpha = int(255 * max(0.6, min(1.0, float(self.ctx.cfg.get("island_opacity")))))
        if self.expanded or self.height() > 80:
            p.fillPath(path, QColor(16, 16, 18))          # ouvert : toujours opaque, rien ne transparait
        else:
            p.fillPath(path, QColor(0, 0, 0, alpha))
        p.setPen(QPen(QColor(255, 255, 255, 34 if self._hovering else 22), 1))
        p.drawPath(path)
        if self.expanded or (self._anim.state() == QVariantAnimation.State.Running and self.height() > 80):
            return
        h = self.height()
        d = min(24, h - 10)
        p.drawPixmap(QRectF(8, (h - d) / 2, d, d).toRect(), self._logo)
        p.setFont(theme.app_font(9.5 if h < 44 else 10, theme.QFont.Weight.DemiBold))
        accent = QColor(self.ctx.cfg.get("accent"))
        if self.state == "music":
            self._paint_music(p, path)
            return
        if self.state == "activity" and self._listening:
            text_rect = QRectF(d + 18, 0, self.width() - d - 120, h)
            p.setPen(QColor(theme.TEXT))
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "Je t'écoute…")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent)
            n = len(self._levels)
            for i, lvl in enumerate(self._levels):
                bh = 3 + (h - 18) * min(1.0, lvl * (0.6 + 0.4 * math.sin(self._phase * 3 + i)))
                x = self.width() - 18 - (n - i) * 4.2
                p.drawRoundedRect(QRectF(x, (h - bh) / 2, 2.6, bh), 1.3, 1.3)
        elif self.state == "activity" and self._voice_state == "speaking":
            text_rect = QRectF(d + 18, 0, self.width() - d - 120, h)
            p.setPen(QColor(theme.TEXT))
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "Noor parle…")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.TEXT))
            for i in range(5):
                amp = 0.35 + 0.65 * abs(math.sin(self._phase * 2.2 + i * 0.9))
                bh = 4 + (h - 22) * amp
                x = self.width() - 26 - (4 - i) * 7
                p.drawRoundedRect(QRectF(x, (h - bh) / 2, 3.5, bh), 1.75, 1.75)
        elif self.state == "activity":
            text = self._activity or ("Noor réfléchit..." if self._busy or self._voice_state == "thinking" else "")
            text_rect = QRectF(d + 18, 0, self.width() - d - h - 24, h - 6)
            p.setPen(QColor(theme.TEXT))
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(text_rect.width())))
            if self._busy:
                bar = QRectF(d + 18, h - 10, text_rect.width(), 3)
                track = QPainterPath()
                track.addRoundedRect(bar, 1.5, 1.5)
                p.fillPath(track, QColor(255, 255, 255, 28))
                seg = bar.width() * 0.32
                x = bar.x() + (bar.width() - seg) * (0.5 + 0.5 * math.sin(self._phase))
                moving = QPainterPath()
                moving.addRoundedRect(QRectF(x, bar.y(), seg, bar.height()), 1.5, 1.5)
                p.fillPath(moving, accent)
                sr = self._stop_rect()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 46))
                p.drawEllipse(sr)
                p.setBrush(QColor(theme.TEXT))
                s = sr.width() * 0.34
                p.drawRoundedRect(QRectF(sr.center().x() - s / 2, sr.center().y() - s / 2, s, s), 2, 2)
        else:
            p.setPen(QColor(theme.TEXT))
            text = self._compact_text()
            controls = bool(self._music) and self._hovering and not self._pomo and self.ctx.cfg.get("music_in_island")
            if text[:2] in ("♪ ", "❚❚") or self._pomo:
                right = (3 * 26 + 22) if controls else 30
                rect = QRectF(d + 16, 0, self.width() - d - 16 - right, h)
                p.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width())))
                if controls:
                    glyphs = {"prev": "⏮", "playpause": "⏯", "next": "⏭"}
                    for a, r in self._media_rects():
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(QColor(255, 255, 255, 30))
                        p.drawEllipse(r)
                        p.setPen(QColor(theme.TEXT))
                        p.drawText(r, Qt.AlignmentFlag.AlignCenter, glyphs[a])
                    return
            else:
                p.drawText(QRectF(0, 0, self.width(), h), Qt.AlignmentFlag.AlignCenter, text)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent if self._busy else QColor(theme.ORANGE) if self._wake else QColor(theme.GREEN))
            p.drawEllipse(QPointF(self.width() - 17, h / 2), 3.5, 3.5)

    def _paint_music(self, p: QPainter, path: QPainterPath) -> None:
        """Pochette arrondie, titre, artiste et petites barres qui dansent, comme sur iPhone."""
        m = self._music or {}
        w, h = self.width(), self.height()
        small, big = SIZES["compact"][1], SIZES["music"][1]
        prog = max(0.0, min(1.0, (h - small) / (big - small)))     # le contenu apparait pendant que ca s'ouvre
        if prog <= 0.02:
            return
        p.save()
        p.setClipPath(path)
        p.setOpacity(prog)
        pad = 10.0
        cs = h - 2 * pad
        cover = QRectF(pad + 2, pad, cs, cs)
        cpath = QPainterPath()
        cpath.addRoundedRect(cover, 10, 10)
        accent = QColor(self.ctx.cfg.get("accent"))
        color = self._cover_color or accent
        if self._cover_pix is not None:
            p.save()
            p.setClipPath(cpath, Qt.ClipOperation.IntersectClip)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            src = QRectF(self._cover_pix.rect())
            p.drawPixmap(cover, self._cover_pix, src)
            p.restore()
        else:                                    # pas de pochette : degrade + note de musique
            g = QLinearGradient(cover.topLeft(), cover.bottomRight())
            g.setColorAt(0, accent.lighter(130))
            g.setColorAt(1, accent.darker(170))
            p.fillPath(cpath, g)
            p.setPen(QColor(theme.TEXT))
            p.setFont(theme.app_font(16, theme.QFont.Weight.Bold))
            p.drawText(cover, Qt.AlignmentFlag.AlignCenter, "♪")

        controls = self._hovering and bool(self._music)
        right = (3 * 26 + 22) if controls else 54
        tx = cover.right() + 12
        tw = max(10.0, w - tx - right)
        title = m.get("title") or "Spotify"
        sub = m.get("artist") or ""
        if self._popup_kind == "state":
            sub = ("Lecture" if m.get("playing") else "En pause") + (f" · {sub}" if sub else "")
        p.setFont(theme.app_font(10.5, theme.QFont.Weight.DemiBold))
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(tx, h / 2 - 19, tw, 19), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, int(tw)))
        p.setFont(theme.app_font(9.5))
        p.setPen(QColor(255, 255, 255, 150))
        p.drawText(QRectF(tx, h / 2 + 1, tw, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight, int(tw)))

        if controls:
            glyphs = {"prev": "⏮", "playpause": "⏯", "next": "⏭"}
            p.setFont(theme.app_font(10))
            for a, r in self._media_rects():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 30))
                p.drawEllipse(r)
                p.setPen(QColor(theme.TEXT))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, glyphs[a])
        else:                                    # barres audio : elles dansent en lecture, a plat en pause
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            n, bw, gap = 4, 3.6, 3.4
            playing = bool(m.get("playing"))
            for i in range(n):
                if playing:
                    amp = 0.25 + 0.75 * abs(math.sin(self._phase * (1.7 + 0.45 * i) + i * 1.3))
                else:
                    amp = 0.12
                bh = 4 + 20 * amp
                x = w - 22 - (n - i) * (bw + gap)
                p.drawRoundedRect(QRectF(x, (h - bh) / 2, bw, bh), bw / 2, bw / 2)
        p.restore()

    # ---------------------------------------------------------------- souris
    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self.expanded:
            return super().mousePressEvent(e)
        if self._listening or self._voice_state == "speaking":
            self.ctx.action("voice_toggle")     # en conversation vocale : couper la parole / envoyer
            return
        if self._music and self._hovering and (self.state == "music" or (
                self.state == "compact" and not self._pomo and self.ctx.cfg.get("music_in_island"))):
            for a, r in self._media_rects():
                if r.adjusted(-3, -3, 3, 3).contains(e.position()):
                    self.media(a)
                    return
        if self._busy and self.state == "activity" and self._stop_rect().contains(e.position()):
            self.ctx.engine.stop()
            return
        self.expand()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.expanded:
            self.collapse()
            return
        super().keyPressEvent(e)

    def event(self, e):
        if e.type() == QEvent.Type.WindowDeactivate and self.expanded:
            QTimer.singleShot(200, self._maybe_collapse_on_blur)
        return super().event(e)

    def _maybe_collapse_on_blur(self) -> None:
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415
        if (self.expanded and self.ctx.cfg.get("collapse_on_focus_loss") and self.ctx.modal_depth == 0
                and not self.isActiveWindow() and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None and QApplication.activeWindow() is None):
            self.collapse()

    def resizeEvent(self, e):
        if self.expanded and self.panel.isVisible():
            self.panel.setGeometry(self.rect())
        super().resizeEvent(e)

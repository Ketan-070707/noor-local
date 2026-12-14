"""Point d'entrée de NOOR V4.

Ordre d'initialisation strict (corrige les bugs budget_small / accent des V3) :
  1. dossiers + journaux     4. instance unique
  2. réglages + base         5. moteur
  3. application Qt          6. interface (thème -> pilule -> avatar -> zone de notification -> raccourcis)
Aucun widget n'est créé avant que tout ce dont il a besoin existe.
"""
from __future__ import annotations

import sys
import traceback

from noor.system import log, paths

_log = log.get("app")

INSTANCE_KEY = "NOOR_V4_single_instance"


def main() -> int:
    paths.ensure_dirs()
    log.setup()
    log.install_crash_handlers()     # plus aucune erreur perdue faute de console (pythonw)
    from noor import __version__  # noqa: PLC0415
    _log.info("Démarrage de NOOR %s", __version__)
    try:
        return _run()
    except Exception:
        _log.critical("Plantage au démarrage :\n%s", traceback.format_exc())
        _fatal_dialog(traceback.format_exc())
        return 1


def _run() -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QIcon
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    from noor.core.costs import Pricing
    from noor.core.engine import ChatEngine
    from noor.core.store import Store
    from noor.system import winapi
    from noor.system.config import Config

    # 2. reglages + base
    cfg = Config(paths.config_file())
    store = Store(paths.db_file())
    recovered = store.recover_interrupted()
    if recovered:
        _log.info("%s réponse(s) interrompue(s) au dernier arrêt", recovered)
    pricing = Pricing(paths.asset("pricing.json"))

    # 3. application Qt
    winapi.set_app_user_model_id()
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("NOOR")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(str(paths.asset("noor.ico"))))

    # 4. instance unique : une 2e instance reveille la 1re puis s'arrete
    probe = QLocalSocket()
    probe.connectToServer(INSTANCE_KEY)
    if probe.waitForConnected(300):
        probe.write(b"show")
        probe.flush()
        probe.waitForBytesWritten(300)
        probe.disconnectFromServer()
        _log.info("Instance déjà lancée : réveil et sortie")
        return 0
    QLocalServer.removeServer(INSTANCE_KEY)
    server = QLocalServer()
    server.listen(INSTANCE_KEY)

    # 5. moteur
    engine = ChatEngine(store, cfg, pricing)

    # 6. interface
    controller = Controller(app, cfg, store, pricing, engine)
    engine.warm_local()                 # modele local pret avant la 1re question
    server.newConnection.connect(lambda: _on_wake(server, controller))
    code = app.exec()
    controller.shutdown()
    store.close()
    _log.info("Arrêt de NOOR (code %s)", code)
    return code


def _on_wake(server, controller) -> None:
    conn = server.nextPendingConnection()
    if conn:
        conn.waitForReadyRead(200)
        conn.disconnectFromServer()
    controller.show_expanded()


class Controller:
    def __init__(self, app, cfg, store, pricing, engine):
        from PySide6.QtGui import QAction, QIcon
        from PySide6.QtWidgets import QMenu, QSystemTrayIcon

        from noor.system import winapi
        from noor.ui import theme
        from noor.ui.avatar import FloatingAvatar
        from noor.ui.context import AppContext
        from noor.ui.island import Island

        self.app = app
        self.controlling = False
        self.cfg = cfg
        self.engine = engine
        self.ctx = AppContext(cfg=cfg, store=store, pricing=pricing, engine=engine)
        self.ctx.actions.update({
            "toggle": self.toggle,
            "settings": self.open_settings,
            "quit": self.quit,
            "stop": engine.stop,
            "run_schedules": lambda: self.run_due_schedules(),
        })

        # theme avant tout widget
        theme.apply_palette(app)
        app.setFont(theme.app_font(10))
        app.setStyleSheet(theme.stylesheet(cfg.get("accent")))
        cfg.on_change(self._on_cfg)

        self.island = Island(self.ctx)
        self.ctx.actions["ask"] = self._ask_open
        self.ctx.actions["notify"] = self.notify

        # voix : ecoute, transcription, lecture des reponses
        from noor.ui.voice import VoiceController
        self.voice = VoiceController(self.ctx)
        chat = self.island.panel.chat
        self.voice.listening_changed.connect(self.island.set_listening)
        self.voice.listening_changed.connect(chat.mic.set_listening)
        self.voice.level.connect(self.island.push_level)
        self.voice.level.connect(chat.mic.set_level)
        self.voice.status.connect(self._on_voice_status)
        self.voice.state_changed.connect(self.island.set_voice_state)
        self.voice.utterance.connect(self._on_utterance)
        self._voice_msg: int | None = None
        engine.message_changed.connect(self._on_voice_progress)

        # conversation naturelle (API Realtime) : voix, ecoute et reponse en direct
        from noor.ui.realtime_voice import RealtimeVoice
        self.rt = RealtimeVoice(self.ctx, engine, chat.ensure_conversation)
        self.rt.listening_changed.connect(self.island.set_listening)
        self.rt.listening_changed.connect(chat.mic.set_listening)
        self.rt.level.connect(self.island.push_level)
        self.rt.level.connect(chat.mic.set_level)
        self.rt.status.connect(self._on_voice_status)
        self.rt.state_changed.connect(self.island.set_voice_state)
        self.rt.failed.connect(self._on_realtime_failed)
        self.ctx.actions.update({
            "voice_toggle": self.voice_toggle,
            "stop_reply": engine.stop,
            "stop": self.stop_all,
            "screen": self.capture_screen,
            "speak": lambda text: self.voice.speak(text),
        })
        # « Hey Noor » : mot d'eveil local (desactive par defaut)
        from noor.ui.wakeword import WakeWord
        self.wake = WakeWord(self.ctx)
        self.wake.detected.connect(self._on_wake)
        self.ctx.actions["wake_obj"] = lambda: self.wake
        self.wake.status.connect(lambda t: self.notify("Noor", t))
        self.wake.active_changed.connect(self.island.set_wake)
        self.rt.conversation_changed.connect(self._update_wake_pause)
        self.voice.conversation_changed.connect(self._update_wake_pause)
        self.voice.listening_changed.connect(self._update_wake_pause)
        if cfg.get("wake_word"):
            from PySide6.QtCore import QTimer as _QT
            _QT.singleShot(3000, lambda: self.wake.set_enabled(True))

        # texte selectionne -> action
        from noor.ui.selection import SelectionHelper
        self.selection = SelectionHelper(self.ctx)
        self.avatar = FloatingAvatar(self.ctx)

        # recherche par le sens dans les fichiers (index mis a jour en arriere-plan)
        from PySide6.QtCore import QTimer

        from noor.core import credentials, fileindex
        from noor.core.agent import default_allowed_folders
        self.file_index = fileindex.FileIndex(
            store, lambda: self.cfg.get("allowed_folders") or default_allowed_folders(), credentials.get_api_key,
            on_usage=lambda m, tok, cost: store.add_usage(m, tok, 0, cost, True, None))
        fileindex.INSTANCE = self.file_index
        self.ctx.actions["index_files"] = lambda: self.index_files(force=True)
        self.ctx.actions["briefing_now"] = lambda: self.run_briefing(force=True)
        self._index_timer = QTimer(interval=30 * 60_000)
        self._index_timer.timeout.connect(self.index_files)
        self._index_timer.start()
        QTimer.singleShot(90_000, self.index_files)

        # surveillance du PC (RAM, processeur, disque)
        from noor.core.monitor import Monitor
        self.monitor = Monitor()
        self._monitor_timer = QTimer(interval=15_000)
        self._monitor_timer.timeout.connect(self._monitor_tick)
        self._monitor_timer.start()

        # economie de memoire : replie et inactif, Noor libere ce qui se reconstruit vite
        from PySide6.QtCore import QTimer
        import time as _time
        self._idle_since = _time.monotonic()
        self._trimmed_at = 0.0
        self._mem_timer = QTimer(interval=5000)
        self._mem_timer.timeout.connect(self._memory_tick)
        self._mem_timer.start()
        self.ctx.actions["trim_memory"] = lambda: self.trim_memory(force=True)

        # controle de l'ecran : Noor se met en retrait (pilule petite, absente des captures)
        from PySide6.QtCore import QObject, Signal

        from noor.tools import control as control_tool

        from noor.tools import boost as boost_tool

        class _ControlBridge(QObject):
            changed = Signal(bool)
            pomodoro = Signal(int, int)
            note = Signal(str, str)

        self._control_bridge = _ControlBridge()
        self._control_bridge.changed.connect(self._on_control)
        self._control_bridge.pomodoro.connect(self.island.start_pomodoro)
        self._control_bridge.note.connect(self.notify)
        control_tool.ui_hook = self._control_bridge.changed.emit
        boost_tool.pomodoro_hook = self._control_bridge.pomodoro.emit

        # zone de notification (methode de secours si un raccourci est indisponible)
        self.tray = QSystemTrayIcon(QIcon(str(paths.asset("noor.ico"))))
        self.tray.setToolTip("NOOR")
        menu = QMenu()
        menu.addAction(QAction("Afficher / masquer  (Ctrl+Alt+N)", menu, triggered=self.toggle))
        menu.addAction(QAction("Parler à Noor  (Ctrl+Alt+Espace)", menu, triggered=lambda: self.voice_toggle()))
        menu.addAction(QAction("Regarde mon écran  (Ctrl+Alt+S)", menu, triggered=lambda: self.capture_screen()))
        self.stop_action = QAction("Stop  (Ctrl+Alt+Q)", menu, triggered=lambda: self.stop_all())
        self.stop_action.setEnabled(False)
        menu.addAction(self.stop_action)
        menu.addAction(QAction("Réglages", menu, triggered=self.open_settings))
        menu.addAction(QAction("Afficher l'avatar", menu, triggered=lambda: cfg.set("avatar_visible", True)))
        menu.addSeparator()
        menu.addAction(QAction("Quitter Noor", menu, triggered=self.quit))
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray)
        self.tray.show()
        self._tray_menu = menu

        engine.busy_changed.connect(self.stop_action.setEnabled)
        engine.reply_done.connect(self._on_reply_done)
        engine.budget_alert.connect(self._on_budget_alert)
        engine.permission_requested.connect(self._on_permission)

        # missions programmees : verification toutes les 30 s (cout nul), rattrapage au demarrage
        from PySide6.QtCore import QTimer
        self._sched_timer = QTimer(interval=30_000)
        self._sched_timer.timeout.connect(self.run_due_schedules)
        self._sched_timer.start()
        QTimer.singleShot(8_000, self.run_due_schedules)

        # raccourcis globaux
        self.hotkeys = winapi.HotkeyManager()
        if winapi.IS_WINDOWS:
            app.installNativeEventFilter(self.hotkeys)
        # chaque action a des raccourcis de secours si une autre application a deja pris le premier
        self.hotkey_labels: dict[str, str] = {}
        wanted = {
            "toggle": (["Ctrl+Alt+N", "Ctrl+Alt+Shift+N"], self.toggle, "Afficher / masquer Noor"),
            "stop": (["Ctrl+Alt+Q", "Ctrl+Alt+Shift+Q"], self.stop_all, "Stop d'urgence"),
            "voice": (["Ctrl+Alt+Space", "Ctrl+Alt+V", "Ctrl+Alt+M"], self.voice_toggle, "Parler à Noor"),
            "screen": (["Ctrl+Alt+S", "Ctrl+Alt+E"], self.capture_screen, "Regarde mon écran"),
            "selection": (["Ctrl+Alt+X", "Ctrl+Alt+Shift+X", "Ctrl+Alt+W"], self.selection_action,
                          "Texte sélectionné"),
        }
        replaced = []
        for key, (combos, fn, label) in wanted.items():
            for i, combo in enumerate(combos):
                ok, _why = self.hotkeys.register(combo, fn)
                if ok:
                    self.hotkey_labels[key] = combo.replace("Space", "Espace")
                    if i:
                        replaced.append(f"{label} : {self.hotkey_labels[key]}")
                    break
            else:
                self.hotkey_labels[key] = "indisponible"
                replaced.append(f"{label} : aucun raccourci libre (menu de l'icône près de l'horloge)")
        self.ctx.hotkeys = self.hotkey_labels
        if replaced and winapi.IS_WINDOWS:
            self.notify("Raccourcis adaptés", "Déjà pris par une autre application, remplacés par :\n"
                        + "\n".join(replaced))

    # -------------------------------------------------------------- actions
    def _ask_open(self, text: str) -> None:
        if not self.island.expanded:
            self.island.expand()
        self.island.panel.ask(text)

    def selection_action(self) -> None:
        if self.cfg.get("selection_actions"):
            self.selection.trigger()

    def toggle(self) -> None:
        self.island.toggle()

    def show_expanded(self) -> None:
        self.island.expand()
        self.island.raise_()
        self.island.activateWindow()

    def open_settings(self) -> None:
        self.show_expanded()
        self.island.panel.show_page(1)

    def stop_all(self) -> None:
        """Stop d'urgence : mission, file d'attente, ecoute, voix et conversation vocale."""
        self._voice_msg = None
        self.rt.end_conversation()
        self.voice.end_conversation()
        self.voice.stop_speaking()
        self.engine.stop()

    def index_files(self, force: bool = False) -> None:
        import threading  # noqa: PLC0415
        if not self.cfg.get("file_index") or self.engine._budget_problem():
            return
        if not force and self.engine.busy:
            return
        threading.Thread(target=self.file_index.update, daemon=True, name="noor-index").start()

    def _monitor_tick(self) -> None:
        import os  # noqa: PLC0415
        import threading  # noqa: PLC0415
        import time as _time  # noqa: PLC0415
        if not self.cfg.get("monitor_enabled"):
            return
        try:
            import psutil  # noqa: PLC0415
            ram = psutil.virtual_memory().percent
            cpu = psutil.cpu_percent(interval=None)
            disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\").free / 2**30 \
                if int(_time.time()) % 600 < 15 else None
        except Exception:
            return
        for kind in self.monitor.check(_time.monotonic(), ram, cpu, disk):
            if kind == "ram":
                if self.cfg.get("monitor_auto_optimize"):
                    threading.Thread(target=self._auto_free_ram, args=(ram,), daemon=True).start()
                else:
                    self.notify("RAM presque pleine", f"{ram:.0f} % utilisés depuis un moment. Dis-moi « optimise "
                                "mon PC », ou active l'optimisation automatique (Réglages > Système).")
            elif kind == "cpu":
                self.notify("Processeur à fond", f"{cpu:.0f} % depuis 2 minutes ({self._top_cpu()}). "
                            "Demande-moi de regarder si besoin.")
            elif kind == "disk":
                self.notify("Disque presque plein", f"Plus que {disk:.1f} Go libres sur le disque système. "
                            "Je peux nettoyer les fichiers temporaires si tu veux.")

    def _auto_free_ram(self, ram_before: float) -> None:
        from noor.tools import optimize  # noqa: PLC0415
        try:
            import threading  # noqa: PLC0415

            from noor.tools.base import ToolContext  # noqa: PLC0415
            ctx = ToolContext(allowed_roots=[], output_dir=None, cancel=threading.Event(), ask=lambda c, d: False)
            res = optimize.FreeRam().run(ctx)
            self._control_bridge.note.emit("RAM libérée automatiquement", res.split("Note")[0].strip())
        except Exception as exc:
            _log.warning("Optimisation automatique : %s", exc)

    @staticmethod
    def _top_cpu() -> str:
        try:
            import psutil  # noqa: PLC0415
            import time as _time  # noqa: PLC0415
            procs = list(psutil.process_iter(["name"]))
            for pr in procs:
                try:
                    pr.cpu_percent(None)
                except Exception:
                    pass
            _time.sleep(0.3)
            scored = []
            for pr in procs:
                try:
                    scored.append((pr.cpu_percent(None), pr.info["name"]))
                except Exception:
                    pass
            scored.sort(reverse=True)
            names = [n for _c, n in scored if n and n not in ("System Idle Process", "Idle")]
            return "surtout " + names[0] if names else "cause inconnue"
        except Exception:
            return "cause inconnue"

    IDLE_TRIM_S = 20
    RETRIM_S = 600

    def _busy_anywhere(self) -> bool:
        v = self.voice
        return bool(self.island.expanded or self.engine.busy or self.rt.conversation or v.conversation
                    or v.listening or v.state or self.controlling)

    def _memory_tick(self) -> None:
        import time as _time  # noqa: PLC0415
        now = _time.monotonic()
        if self._busy_anywhere():
            self._idle_since = now
            self._trimmed_at = 0.0
            return
        if not self.cfg.get("low_memory"):
            return
        idle = now - self._idle_since
        if (not self._trimmed_at and idle > self.IDLE_TRIM_S) or \
                (self._trimmed_at and now - self._trimmed_at > self.RETRIM_S):
            self.trim_memory()

    def trim_memory(self, force: bool = False) -> tuple[float, float]:
        import time as _time  # noqa: PLC0415

        from PySide6.QtGui import QPixmapCache  # noqa: PLC0415

        from noor.system import memory  # noqa: PLC0415
        if not force and self._busy_anywhere():
            return 0.0, 0.0
        if not self.island.expanded:
            self.island.panel.chat.release()
        self.voice.release_audio()
        QPixmapCache.clear()
        before, after = memory.trim()
        self._trimmed_at = _time.monotonic()
        log.get("app").info("Memoire allegee : %.0f Mo -> %.0f Mo", before, after)
        return before, after

    def _on_control(self, on: bool) -> None:
        from noor.system import control as sysctl  # noqa: PLC0415
        if on and self.island.expanded:
            self.island.collapse()
        for w in (self.island, self.avatar):
            try:
                sysctl.exclude_from_capture(int(w.winId()), on)
            except Exception:
                pass
        self.controlling = on
        if on:
            self.island._on_activity("Noor contrôle ton PC · Ctrl+Alt+Q pour arrêter")

    # ------------------------------------------------- conversation vocale
    def voice_toggle(self) -> None:
        """Raccourci / micro : conversation naturelle (temps reel) si possible, sinon voix classique."""
        from noor.ui.realtime_voice import available  # noqa: PLC0415
        if self.rt.conversation:
            self.rt.toggle()
        elif self.voice.conversation or self.voice.listening or self.voice.state:
            self.voice.toggle()
        elif self.cfg.get("voice_engine") != "classic" and available():
            self.rt.start_conversation()
        else:
            self.voice.toggle()

    def _on_realtime_failed(self, msg: str) -> None:
        self._on_voice_status(msg + " Voix classique utilisée.")
        self.voice.start_conversation()

    def _on_utterance(self, text: str, conversation: bool) -> None:
        self._voice_msg = self.island.panel.chat.send_spoken(text, voice=conversation)

    def _on_voice_progress(self, _conv: int, msg_id: int) -> None:
        if msg_id == self._voice_msg:
            live = self.engine.text_of(msg_id)
            if live:
                self.voice.feed_reply(live, done=False)

    def capture_screen(self) -> None:
        """« Regarde mon ecran » : capture de l'ecran ou se trouve la souris, jointe a un nouveau message."""
        from PySide6.QtCore import QTimer
        was_open = self.island.expanded
        if was_open:
            self.island.collapse()
        self.island.hide()
        self.avatar_was_visible = self.avatar.isVisible()
        self.avatar.hide()
        QTimer.singleShot(450 if was_open else 150, self._grab_screen)

    def _grab_screen(self) -> None:
        from PySide6.QtGui import QCursor, QGuiApplication
        from noor.ui.chat import save_image
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        shot = screen.grabWindow(0).toImage()
        if getattr(self, "avatar_was_visible", False):
            self.avatar.show()
        chat = self.island.panel.chat
        chat.attach_bar.add(save_image(shot, "ecran"))
        self.show_expanded()
        self.island.panel.show_page(0)
        if not chat.composer.toPlainText().strip():
            chat.composer.setPlainText("Regarde mon écran : ")
            cur = chat.composer.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            chat.composer.setTextCursor(cur)
        chat.composer.setFocus()

    def _on_voice_status(self, text: str) -> None:
        if not text:
            self.island._on_activity("")
            return
        if not self.voice.listening:
            self.island._on_activity(text)
            if not self.island.expanded and not self.engine.busy:
                self.island.set_state("activity")
                self.island._activity_timer.start()

    def quit(self) -> None:
        self.app.quit()

    def shutdown(self) -> None:
        try:
            self.rt.shutdown()
            self.wake.stop()
            self.voice.shutdown()
            self.engine.shutdown()
            self.hotkeys.unregister_all()
            self.tray.hide()
        except Exception:
            _log.exception("Arret")

    def notify(self, title: str, text: str) -> None:
        if self.cfg.get("notifications"):
            self.tray.showMessage(title, text, self.tray.icon(), 5000)

    # ------------------------------------------------- missions programmees
    SCHEDULE_CONV_TITLE = "Missions programmées"

    def run_due_schedules(self) -> None:
        import time as _time
        from datetime import datetime

        from noor.core import schedule as sc
        now = _time.time()
        self.run_briefing()
        for s in self.ctx.store.schedules():
            if not s.enabled or not s.next_run or s.next_run > now:
                continue
            try:
                nxt = 0.0 if s.repeat == "once" else sc.next_run(s.repeat, s.time, s.weekday, s.date,
                                                                  after=datetime.fromtimestamp(now))
            except sc.ScheduleError:
                nxt = 0.0
            self.ctx.store.update_schedule(s.id, last_run=now, next_run=nxt, enabled=int(bool(nxt)))
            conv = next((c.id for c in self.ctx.store.conversations() if c.title == self.SCHEDULE_CONV_TITLE), None)
            if conv is None:
                conv = self.ctx.store.create_conversation(self.SCHEDULE_CONV_TITLE)
            self.engine.send(conv, f"[Mission programmée : {s.title}]\n{s.prompt}")
            self.notify("Mission programmée lancée", s.title)
            _log.info("Mission programmee #%s lancee", s.id)

    BRIEFING_CONV_TITLE = "Briefing du matin"
    _briefing_msg: int | None = None

    def run_briefing(self, force: bool = False) -> bool:
        """Briefing du matin : une fois par jour, a l'heure choisie (ou au premier demarrage apres, avant midi)."""
        from datetime import datetime
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if not force:
            if not self.cfg.get("briefing_enabled") or self.cfg.get("briefing_last") == today:
                return False
            try:
                hh, mm = (int(x) for x in (self.cfg.get("briefing_time") or "08:00").split(":"))
            except ValueError:
                hh, mm = 8, 0
            if (now.hour, now.minute) < (hh, mm) or now.hour >= 12:
                return False
        if self.engine._budget_problem():
            return False
        self.cfg.set("briefing_last", today)
        conv = next((c.id for c in self.ctx.store.conversations() if c.title == self.BRIEFING_CONV_TITLE), None)
        if conv is None:
            conv = self.ctx.store.create_conversation(self.BRIEFING_CONV_TITLE)
        city = (self.cfg.get("briefing_city") or "Paris").strip()
        prompt = ("[Briefing du matin] Fais mon briefing du jour, à l'oral, en 4 à 6 phrases chaleureuses : "
                  f"1) la météo d'aujourd'hui à {city} (cherche-la en ligne) et s'il faut un parapluie ou une veste ; "
                  "2) mes missions programmées du jour s'il y en a ; 3) le nombre de cartes de révision à revoir "
                  "(list_decks) ; 4) un rappel ou un encouragement utile tiré de ce que tu sais de moi. "
                  "Pas de liste, pas de titre.")
        self._briefing_msg = self.engine.send(conv, prompt, voice=True, force_agent=True)
        _log.info("Briefing du matin lance")
        return True

    # -------------------------------------------------------------- signaux
    def _on_tray(self, reason) -> None:
        from PySide6.QtWidgets import QSystemTrayIcon
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.toggle()

    def _on_reply_done(self, conv_id: int, msg_id: int, status: str) -> None:
        if msg_id is not None and msg_id == self._briefing_msg:
            self._briefing_msg = None
            msg = self.ctx.store.message(msg_id)
            if status == "done" and msg:
                self.notify("Briefing du matin", msg.content[:220])
                if self.cfg.get("briefing_speak") and not self.rt.conversation:
                    self.voice.speak(msg.content)
            return
        if msg_id == self._voice_msg:
            self._voice_msg = None
            msg = self.ctx.store.message(msg_id)
            if status == "done" and msg:
                self.voice.feed_reply(msg.content, done=True)
            elif status == "error":
                self.voice.feed_reply(self.voice_error_text(msg), done=True)
            else:
                self.voice.feed_reply("", done=True)
            self._notify_reply(conv_id, msg_id, status)
            return
        if self.rt.conversation:          # la conversation naturelle parle deja elle-meme
            self._notify_reply(conv_id, msg_id, status)
            return
        mode = self.cfg.get("voice_reply")
        spoken = msg_id in self.engine.spoken_replies
        self.engine.spoken_replies.discard(msg_id)
        if status == "done" and (mode == "always" or (mode == "spoken" and spoken)):
            msg = self.ctx.store.message(msg_id)
            if msg and msg.content:
                self.voice.speak(msg.content)
        self._notify_reply(conv_id, msg_id, status)

    @staticmethod
    def voice_error_text(msg) -> str:
        err = (msg.error if msg else "") or ""
        return "Désolé, je n'ai pas pu répondre. " + (err.split(".")[0] + "." if err else "")

    def _notify_reply(self, conv_id: int, msg_id: int, status: str) -> None:
        if self.island.expanded and self.island.isActiveWindow():
            return
        if self.cfg.get("focus_mode") and status == "done":   # mode revision / jeu : pas de bulle
            return
        if status == "done":
            msg = self.ctx.store.message(msg_id)
            preview = (msg.content if msg else "").strip().replace("\n", " ")
            self.notify("Noor a répondu", preview[:140] + ("..." if len(preview) > 140 else ""))
        elif status == "error":
            msg = self.ctx.store.message(msg_id)
            self.notify("Noor : erreur", msg.error if msg else "Erreur")

    def _on_permission(self, _conv: int, kind: str, category: str, detail: str) -> None:
        if self.island.expanded and self.island.isActiveWindow():
            return
        from noor.tools import CATEGORY_LABELS
        what = CATEGORY_LABELS.get(category, category) if kind == "scope" else detail
        self.notify("Noor attend ton accord", f"{what}. Clique sur la pilule pour répondre.")

    def _on_budget_alert(self, level: int, spent: float, budget: float) -> None:
        text = (f"Budget mensuel atteint : {spent:.2f} / {budget:.2f} EUR. Les appels sont bloqués."
                if level >= 100 else f"{level} % du budget utilisé : {spent:.2f} / {budget:.2f} EUR (estimation).")
        self.tray.showMessage("Budget API", text, self.tray.icon(), 8000)

    def _on_wake(self) -> None:
        if not (self.rt.conversation or self.voice.conversation or self.voice.listening):
            self.voice_toggle()

    def _update_wake_pause(self, *_a) -> None:
        busy = self.rt.conversation or self.voice.conversation or self.voice.listening
        self.wake.pause(bool(busy))

    def _on_cfg(self, key: str, value) -> None:
        if key == "wake_word":
            self.wake.set_enabled(bool(value))
        if key == "accent":
            from noor.ui import theme
            self.app.setStyleSheet(theme.stylesheet(value))


def _fatal_dialog(details: str) -> None:
    """Affiche l'erreur au lieu de mourir en silence (bug 'Noor ne demarrait pas' des V3)."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        _app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.critical(None, "NOOR n'a pas pu démarrer",
                             "Une erreur a empêché le démarrage.\n\nLance Diagnostic_NOOR.bat pour une "
                             f"réparation automatique.\n\nJournal : {paths.logs_dir() / 'noor.log'}\n\n"
                             + details[-1500:])
    except Exception:
        pass

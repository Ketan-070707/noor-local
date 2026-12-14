"""Réglages facon iOS / macOS : menu a gauche avec icones colorees, groupes arrondis a droite.

Chaque changement est applique et sauvegarde immediatement. La molette ne modifie jamais une valeur
par accident (WheelGuard) : elle fait defiler la page.
"""
from __future__ import annotations

import logging

import json
import re
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon
from PySide6.QtWidgets import (QColorDialog, QComboBox, QFileDialog, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
                               QSlider, QStackedWidget, QWidget)

from noor.core import costs, credentials, llm
from noor.core.store import month_start_ts
from noor.system import paths, winapi
from noor.ui import theme
from noor.ui.context import AppContext
from noor.ui.widgets import Block, ColorDots, Group, Segmented, Switch, WheelGuard, icon_tile, page

PERM_CHOICES = [("Toujours", "always"), ("Demander", "ask"), ("Jamais", "never")]


class _Bridge(QObject):
    models_ready = Signal(list, str)  # modeles, erreur
    local_state = Signal(object)      # modeles Ollama (liste) ou None
    local_progress = Signal(str)
    local_pulled = Signal(str)


def _muted(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("Muted")
    lab.setWordWrap(True)
    return lab


class SettingsPage(QWidget):
    SECTIONS = [
        ("Intelligence", "✦", "#5E5CE6"),
        ("Agent", "➤", "#FF9F0A"),
        ("Voix", "♪", "#FF2D55"),
        ("Mémoire", "◉", "#FF375F"),
        ("Planification", "◷", "#BF5AF2"),
        ("Dépenses", "€", "#30D158"),
        ("Apparence", "◐", "#0A84FF"),
        ("Comportement", "↕", "#64D2FF"),
        ("Système", "⌂", "#8E8E93"),
    ]

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.cfg = ctx.cfg
        self._bridge = _Bridge()
        self._bridge.models_ready.connect(self._on_models)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)
        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFixedWidth(200)
        self.nav.setIconSize(QSize(26, 26))
        self.nav.setSpacing(1)
        for name, glyph, color in self.SECTIONS:
            it = QListWidgetItem(QIcon(icon_tile(glyph, color)), "  " + name)
            it.setSizeHint(QSize(180, 40))
            self.nav.addItem(it)
        self.stack = QStackedWidget()
        root.addWidget(self.nav)
        root.addWidget(self.stack, 1)

        for build in (self._page_ai, self._page_agent, self._page_voice, self._page_memory, self._page_schedule, self._page_budget,
                      self._page_appearance, self._page_behaviour, self._page_system):
            area, lay = build()
            lay.addStretch(1)
            WheelGuard.protect(area)
            self.stack.addWidget(area)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        ctx.engine.reply_done.connect(lambda *_: self.refresh())

    def _refresh_hotkeys(self) -> None:
        for key, lab in getattr(self, "_hotkey_labels", {}).items():
            combo = self.ctx.hotkeys.get(key)
            if combo:
                lab.setText(combo.replace("+", " + "))

    def refresh(self) -> None:
        if hasattr(self, "ram_label"):
            self._update_ram()
        self._refresh_index_state()
        self._refresh_hotkeys()
        self.refresh_usage()
        self.refresh_memories()
        self.refresh_schedules()

    # --------------------------------------------------------- utilitaires
    def _switch(self, key: str) -> Switch:
        sw = Switch(bool(self.cfg.get(key)))
        sw.toggled.connect(lambda v: self.cfg.set(key, v))
        return sw

    def _slider(self, key: str, lo: int, hi: int, scale: float, width: int = 220) -> QSlider:
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(lo, hi)
        s.setFixedWidth(width)
        s.setValue(int(float(self.cfg.get(key)) * scale))
        s.valueChanged.connect(lambda v: self.cfg.set(key, v / scale if scale != 1.0 else int(v)))
        return s

    # -------------------------------------------------------- Intelligence
    def _page_ai(self):
        area, lay = page("Intelligence")
        g = Group("Clé API OpenAI", "La clé est stockée dans le Gestionnaire d'identifiants Windows, jamais dans un "
                  "fichier. Ton abonnement ChatGPT n'est pas un crédit API.")
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Colle ta clé (sk-...)")
        save = QPushButton("Enregistrer")
        save.setObjectName("Accent")
        save.clicked.connect(self._save_key)
        row = QHBoxLayout()
        row.addWidget(self.key_edit, 1)
        row.addWidget(save)
        g.add(Block(row))
        self.key_state = QLabel()
        self.key_state.setObjectName("Muted")
        self._refresh_key_state()
        test = QPushButton("Tester")
        test.setObjectName("Plain")
        test.clicked.connect(self._test_key)
        g.row("Clé enregistrée", test, "")
        g.add(Block(self.key_state))
        self.test_state = _muted("")
        g.add(Block(self.test_state))
        forget = QPushButton("Oublier la clé")
        forget.setObjectName("Plain")
        forget.clicked.connect(self._forget_key)
        g.row("Supprimer la clé de ce PC", forget)
        lay.addWidget(g)

        g = Group("Modèles", "Les noms sont ceux renvoyés par ton compte après le test. "
                  f"Si rien n'est choisi, Noor utilise {llm.FALLBACK_MODEL}.")
        self.main_combo = self._model_combo("model_main")
        self.eco_combo = self._model_combo("model_eco")
        g.row("Modèle principal", self.main_combo, "Missions, code, raisonnement")
        g.row("Modèle économique", self.eco_combo, "Discussion courante, questions simples")
        g.row("Choix automatique", self._switch("auto_route"), "Le modèle économique pour les demandes simples")
        self.model_warn = _muted("")
        g.add(Block(self.model_warn))
        self._check_models()
        self.cfg.on_change(lambda k, v: self._check_models() if k in ("model_main", "model_eco") else None)
        QTimer.singleShot(1500, self._auto_load_models)
        lay.addWidget(g)

        g = Group("Vitesse", "Mode rapide : Noor répond tout de suite sans charger ses outils, et passe en mode "
                  "agent seulement quand il faut agir (fichiers, Internet, documents). Beaucoup plus rapide.")
        g.row("Mode rapide", self._switch("fast_mode"))
        effort = Segmented([("Minimal", "minimal"), ("Faible", "low"), ("Moyen", "medium"), ("Élevé", "high")],
                           self.cfg.get("reasoning_effort") or "low")
        effort.changed.connect(lambda v: self.cfg.set("reasoning_effort", v))
        g.row("Réflexion", effort, "Pour les modèles qui raisonnent (o3, gpt-5...) : plus bas = plus rapide")
        lay.addWidget(g)

        g = Group("Instructions personnelles")
        self.instr = QPlainTextEdit(self.cfg.get("custom_instructions"))
        self.instr.setPlaceholderText("Ex. : réponds de façon concise ; je suis en 2e année à l'IPSA...")
        self.instr.setFixedHeight(96)
        self._instr_timer = QTimer(self, singleShot=True, interval=600)
        self._instr_timer.timeout.connect(lambda: self.cfg.set("custom_instructions", self.instr.toPlainText()))
        self.instr.textChanged.connect(self._instr_timer.start)
        g.add(Block(self.instr))
        lay.addWidget(g)
        from noor.core import local as local_ai  # noqa: PLC0415
        g = Group("Modèle local (gratuit)", "Des modèles installés sur ton PC avec Ollama répondent aux questions sans "
                  "rien payer : un généraliste, et en option un modèle pour les exercices de maths. "
                  "Le généraliste est chargé au démarrage et reste prêt ; 4 cœurs au maximum pour que le PC reste fluide. Pour agir sur le PC ou chercher en ligne, Noor passe à OpenAI.")
        self.local_status = _muted("Recherche d'Ollama…")
        g.row("Ollama", self.local_status)
        self.local_combo = self._local_combo("local_model", local_ai.SUGGESTED)
        self.local_combo.currentIndexChanged.connect(lambda _i: self._engine_warm())
        g.row("Généraliste", self.local_combo, "qwen3.5:2b si c'est encore trop lent")
        self.local_math_combo = self._local_combo("local_math_model", local_ai.SUGGESTED_MATH,
                                                  "Aucun (le généraliste fait les maths)")
        g.row("Maths", self.local_math_combo, "Seulement pour les exercices ; il réfléchit, donc plus lent")
        g.row("Gratuit d'abord", self._switch("local_first"),
              "Le modèle local répond à tout ce qu'il peut ; OpenAI seulement pour agir ou chercher en ligne")
        inst = QPushButton("Installer Ollama")
        inst.setObjectName("Plain")
        inst.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://ollama.com/download/windows")))
        pull = QPushButton("Télécharger les modèles")
        pull.setObjectName("Plain")
        pull.clicked.connect(self._pull_local)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(inst)
        rl.addWidget(pull)
        g.row("", row)
        lay.addWidget(g)
        self._bridge.local_state.connect(self._on_local_state)
        self._bridge.local_progress.connect(self.local_status.setText)
        threading.Thread(target=lambda: self._bridge.local_state.emit(local_ai.models()), daemon=True).start()
        return area, lay

    def _local_combo(self, key: str, suggested: list, empty: str = "Désactivé") -> QComboBox:
        combo = QComboBox()
        combo.addItem(empty, "")
        for m, hint in suggested:
            combo.addItem(f"{m}  —  {hint}", m)
        cur = self.cfg.get(key) or ""
        if cur and combo.findData(cur) < 0:
            combo.addItem(cur, cur)
        combo.setCurrentIndex(max(0, combo.findData(cur)))
        combo.currentIndexChanged.connect(lambda _i: self.cfg.set(key, combo.currentData() or ""))
        return combo

    def _check_models(self) -> None:
        """Previent si le modele 'economique' est en realite tres cher ou tres lent."""
        eco = (self.cfg.get("model_eco") or "").lower()
        warns = []
        if "pro" in eco.split("-") or eco.endswith("-pro"):
            warns.append(f"« {eco} » est un modèle <b>pro</b> : très cher et lent. Pour le modèle économique, "
                         "choisis plutôt une version <b>mini</b> ou <b>nano</b> (ex. gpt-4.1-mini, gpt-5-mini).")
        elif eco and "mini" not in eco and "nano" not in eco:
            warns.append(f"« {eco} » n'est pas un modèle léger : les réponses simples seront plus lentes et plus "
                         "chères. Une version <b>mini</b> ou <b>nano</b> est conseillée.")
        if hasattr(self, "model_warn"):
            self.model_warn.setText(f"<span style='color:{theme.ORANGE}'>{'<br>'.join(warns)}</span>" if warns else "")
            self.model_warn.setVisible(bool(warns))

    def _choice_combo(self, key: str, values: list, label, after=None) -> QComboBox:
        """Liste deroulante de valeurs predefinies (la valeur actuelle est ajoutee si elle n'y est pas)."""
        c = QComboBox()
        c.setMinimumWidth(150)
        cur = self.cfg.get(key)
        vals = sorted(set(values) | ({cur} if cur is not None else set()))
        for v in vals:
            c.addItem(label(v), v)
        c.setCurrentIndex(max(0, c.findData(cur)))

        def changed(_i):
            self.cfg.set(key, c.currentData())
            if after:
                after()
        c.currentIndexChanged.connect(changed)
        return c

    @staticmethod
    def _model_hint(name: str) -> str:
        n = name.lower()
        if n.endswith("-pro") or "-pro-" in n:
            return "très puissant · très cher et lent"
        if "nano" in n:
            return "ultra rapide · très économique"
        if "mini" in n:
            return "rapide · économique"
        if re.match(r"^(o\d|gpt-5)", n):
            return "raisonne · plus lent"
        return "polyvalent"

    def _model_list(self, eco: bool) -> list[str]:
        models = self.cfg.get("models_cache") or []
        # on masque les versions datees et les apercus pour garder une liste lisible
        clean = [m for m in models if not re.search(r"-\d{4}-\d{2}-\d{2}$|preview|search|audio|realtime|codex", m)]
        if eco:
            light = [m for m in clean if "mini" in m or "nano" in m]
            return light + [m for m in clean if m not in light]
        return sorted(clean, key=lambda m: ("mini" in m or "nano" in m, m))

    def _fill_model_combo(self, combo: QComboBox, key: str) -> None:
        current = self.cfg.get(key) or ""
        names = self._model_list(eco=(key == "model_eco"))
        if current and current not in names:
            names = [current] + names
        combo.blockSignals(True)
        combo.clear()
        if not names:
            combo.addItem("Teste ta clé pour charger les modèles", "")
        for n in names:
            combo.addItem(f"{n}   —   {self._model_hint(n)}", n)
        idx = combo.findData(current)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _model_combo(self, key: str) -> QComboBox:
        c = QComboBox()
        c.setMinimumWidth(320)
        self._fill_model_combo(c, key)
        c.currentIndexChanged.connect(lambda _i, cb=c, k=key: cb.currentData() and self.cfg.set(k, cb.currentData()))
        return c

    def _auto_load_models(self) -> None:
        """Charge la liste des modeles en arriere-plan si elle est absente ou vieille d'un jour."""
        import time as _time  # noqa: PLC0415
        if credentials.get_api_key() and (not self.cfg.get("models_cache")
                                          or _time.time() - float(self.cfg.get("models_cache_ts") or 0) > 86400):
            self._test_key(silent=True)

    def _refresh_key_state(self) -> None:
        self.key_state.setText(credentials.masked(credentials.get_api_key()))

    def _save_key(self) -> None:
        try:
            credentials.set_api_key(self.key_edit.text())
        except credentials.CredentialError as exc:
            self.test_state.setText(str(exc))
            return
        self.key_edit.clear()
        self._refresh_key_state()
        self._test_key()

    def _forget_key(self) -> None:
        try:
            credentials.delete_api_key()
        except credentials.CredentialError as exc:
            self.test_state.setText(str(exc))
        self._refresh_key_state()

    def _test_key(self, silent: bool = False) -> None:
        key = credentials.get_api_key()
        if not key:
            if not silent:
                self.test_state.setText("Enregistre d'abord une clé.")
            return
        if not silent:
            self.test_state.setText("Test en cours...")

        def work():
            try:
                self._bridge.models_ready.emit(llm.list_models(key), "")
            except llm.LLMError as exc:
                self._bridge.models_ready.emit([], exc.user_message)
            except Exception as exc:  # pragma: no cover
                self._bridge.models_ready.emit([], f"Erreur : {type(exc).__name__}")

        threading.Thread(target=work, daemon=True).start()

    def _on_models(self, models: list, error: str) -> None:
        if error:
            self.test_state.setText(f"<span style='color:{theme.RED}'>Échec : {error}</span>")
            return
        import time as _time  # noqa: PLC0415
        self.cfg.set("models_cache", models)
        self.cfg.set("models_cache_ts", _time.time())
        self.test_state.setText(f"<span style='color:{theme.GREEN}'>Connexion réussie</span> : "
                                f"{len(models)} modèles accessibles.")
        if not self.cfg.get("model_eco"):
            for cand in ("gpt-5-mini", "gpt-4.1-mini", "gpt-4o-mini"):
                if cand in models:
                    self.cfg.set("model_eco", cand)
                    break
        if not self.cfg.get("model_main"):
            for cand in ("gpt-5", "gpt-4.1", "gpt-4o"):
                if cand in models:
                    self.cfg.set("model_main", cand)
                    break
        self._fill_model_combo(self.main_combo, "model_main")
        self._fill_model_combo(self.eco_combo, "model_eco")

    def _engine_warm(self) -> None:
        eng = getattr(getattr(self, "ctx", None), "engine", None) or getattr(self, "engine", None)
        if eng is not None and hasattr(eng, "warm_local"):
            eng.warm_local()

    def _on_local_state(self, found) -> None:
        if found is None:
            self.local_status.setText("non installé (ou arrêté)")
            return
        self.local_status.setText("prêt · " + (", ".join(found[:4]) if found else "aucun modèle téléchargé"))
        for m in found:
            for combo in (self.local_combo, self.local_math_combo):
                if combo.findData(m) < 0:
                    combo.addItem(m, m)

    def _pull_local(self) -> None:
        """Telecharge les modeles choisis (les deux recommandes si rien n'est choisi), puis precharge le generaliste."""
        from noor.core import local as local_ai  # noqa: PLC0415
        if not self.local_combo.currentData() and not self.local_math_combo.currentData():
            self.local_combo.setCurrentIndex(max(0, self.local_combo.findData(local_ai.SUGGESTED[0][0])))
            self.local_math_combo.setCurrentIndex(
                max(0, self.local_math_combo.findData(local_ai.SUGGESTED_MATH[0][0])))
        names = list(dict.fromkeys(n for n in (self.local_combo.currentData(), self.local_math_combo.currentData())
                                   if n))

        def work():
            installed = local_ai.models()
            if installed is None:
                self._bridge.local_progress.emit("Ollama ne répond pas : installe-le (ou lance-le) puis réessaie.")
                return
            todo = [n for n in names if not local_ai._matches(n, installed)]
            if not todo:
                self._bridge.local_progress.emit("Modèles déjà téléchargés ✓")
                self._bridge.local_state.emit(installed)
                return
            try:
                for i, name in enumerate(todo, 1):
                    prefix = f"{name} ({i}/{len(todo)})" if len(todo) > 1 else name
                    local_ai.pull(name, lambda pct, st, p=prefix: self._bridge.local_progress.emit(f"{p} : {pct} %"))
                self._bridge.local_progress.emit(", ".join(todo) + " téléchargé ✓")
                self._bridge.local_state.emit(local_ai.models())
                local_ai.warm(self.cfg)
            except Exception as exc:
                self._bridge.local_progress.emit(
                    "Ollama ne répond pas : installe-le puis relance." if local_ai.is_connect_error(exc)
                    else f"Échec : {str(exc)[:80]}")
        self.local_status.setText("Téléchargement de " + " et ".join(names) + "…")
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- Agent
    def _page_agent(self):
        from noor.core.agent import PERM_KEYS, default_allowed_folders, default_output_dir  # noqa: PLC0415
        from noor.tools import CATEGORY_LABELS  # noqa: PLC0415

        area, lay = page("Agent")
        g = Group("", "Noor travaille en arrière-plan ; il ne prend la souris et le clavier que pour le contrôle de "
                      "l'écran, avec ton accord.")
        g.row("Noor peut agir", self._switch("agent_enabled"), "Fichiers, Internet, documents, Python, applications")
        g.row("Recherche Internet intégrée", self._switch("web_search_builtin"),
              "Plus fiable ; facturée à part par OpenAI")
        g.row("Outils chargés à la demande", self._switch("tool_search"),
              "Expérimental (gpt-5.4 et suivants) : un peu moins de tokens. Lance d'abord Verifier_API_NOOR.bat")
        lay.addWidget(g)

        g = Group("Recherche dans mes fichiers", "Noor retrouve tes documents par leur contenu (« mon CR de TP sur "
                  "la cuve »). Pour cela, le texte de tes fichiers (dossiers autorisés ci-dessous) est envoyé à "
                  "OpenAI pour être analysé, une seule fois par fichier. Coût : quelques centimes pour tout indexer.")
        g.row("Activer", self._switch("file_index"))
        self.index_state = _muted("")
        upd = QPushButton("Mettre à jour")
        upd.setObjectName("Plain")
        upd.clicked.connect(lambda: (self.ctx.action("index_files"), self._refresh_index_state()))
        g.row("Index", self.index_state)
        g.row("", upd)
        lay.addWidget(g)
        self._refresh_index_state()

        g = Group("Contrôle de l'écran", "Noor peut voir l'écran et utiliser la souris et le clavier pour une tâche "
                  "dans une application. Il demande d'abord l'autorisation (voir ci-dessous). Ctrl+Alt+Q ou bouger "
                  "la souris toi-même l'arrête aussitôt. Jamais de mot de passe, de paiement ni d'envoi de message "
                  "sans ta demande.")
        cm = QComboBox()
        for m, hint in (("gpt-5.4-mini", "rapide · économique"), ("gpt-5.4", "plus précis · ~3 fois plus cher"),
                        ("gpt-6.2-sol", "le plus fiable · plus cher")):
            cm.addItem(f"{m}  —  {hint}", m)
        cur = self.cfg.get("control_model") or "gpt-5.4-mini"
        if cm.findData(cur) < 0:
            cm.addItem(cur, cur)
        cm.setCurrentIndex(cm.findData(cur))
        cm.currentIndexChanged.connect(lambda _i: self.cfg.set("control_model", cm.currentData()))
        g.row("Modèle de contrôle", cm, "Doit gérer l'outil « computer » d'OpenAI")
        lay.addWidget(g)

        g = Group("Autorisations", "Demander = une seule question par mission. Toujours confirmés à part : "
                  "corbeille, écrasement d'un fichier, exécution d'un programme.")
        self._perm_controls = {}
        for cat, key in PERM_KEYS.items():
            seg = Segmented(PERM_CHOICES, self.cfg.get(key) or "ask")
            seg.changed.connect(lambda v, k=key: self.cfg.set(k, v))
            self._perm_controls[key] = seg
            g.row(CATEGORY_LABELS[cat], seg)
        self.cfg.on_change(self._sync_perm)
        lay.addWidget(g)

        g = Group("Dossiers")
        self.out_btn = QPushButton(self._short(self.cfg.get("output_dir") or default_output_dir()))
        self.out_btn.setObjectName("Plain")
        self.out_btn.clicked.connect(self._pick_output)
        g.row("Résultats", self.out_btn, "Où Noor range les fichiers qu'il crée")
        self.allowed_list = QListWidget()
        self.allowed_list.setObjectName("Boxed")
        self.allowed_list.setFixedHeight(120)
        for f in self.cfg.get("allowed_folders") or default_allowed_folders():
            self.allowed_list.addItem(f)
        add = QPushButton("Ajouter")
        add.setObjectName("Plain")
        add.clicked.connect(self._add_allowed)
        rem = QPushButton("Retirer")
        rem.setObjectName("Plain")
        rem.clicked.connect(self._remove_allowed)
        btns = QHBoxLayout()
        btns.addWidget(QLabel("Noor peut écrire dans :"))
        btns.addStretch(1)
        btns.addWidget(add)
        btns.addWidget(rem)
        g.add(Block(btns, self.allowed_list))
        lay.addWidget(g)

        g = Group("Limites")
        steps = self._choice_combo("max_steps", [20, 40, 80, 150], lambda v: f"{v} étapes")
        g.row("Étapes maximum par mission", steps)
        lay.addWidget(g)
        return area, lay

    def _sync_perm(self, key: str, value) -> None:
        seg = getattr(self, "_perm_controls", {}).get(key)
        if seg is not None and seg.value() != value:
            seg.set_value(value)

    @staticmethod
    def _short(path: str, n: int = 38) -> str:
        return path if len(path) <= n else "..." + path[-(n - 3):]

    def _pick_output(self) -> None:
        with self.ctx.modal():
            path = QFileDialog.getExistingDirectory(self, "Dossier des résultats", str(Path.home() / "Documents"))
        if path:
            self.cfg.set("output_dir", path)
            self.out_btn.setText(self._short(path))

    def _save_allowed(self) -> None:
        self.cfg.set("allowed_folders", [self.allowed_list.item(i).text() for i in range(self.allowed_list.count())])

    def _add_allowed(self) -> None:
        with self.ctx.modal():
            path = QFileDialog.getExistingDirectory(self, "Autoriser l'écriture dans...", str(Path.home()))
        if path:
            self.allowed_list.addItem(path)
            self._save_allowed()

    def _remove_allowed(self) -> None:
        for it in self.allowed_list.selectedItems():
            self.allowed_list.takeItem(self.allowed_list.row(it))
        self._save_allowed()

    # ----------------------------------------------------------------- Voix
    def _page_voice(self):
        from noor.core import audio  # noqa: PLC0415

        area, lay = page("Voix")
        from noor.core import realtime as rt  # noqa: PLC0415

        g = Group("Conversation vocale", "Raccourci vocal (Ctrl+Alt+Espace ou son remplaçant) ou micro : vous "
                  "discutez à l'oral, en direct. Coupe-lui la parole avec le même raccourci ou un clic sur la pilule. "
                  "Dis « au revoir » ou tais-toi 40 secondes pour terminer. Le micro n'est ouvert que pendant "
                  "la conversation, et tout est écrit dans la discussion.")
        eng = Segmented([("Naturelle (temps réel)", "realtime"), ("Classique", "classic")],
                        self.cfg.get("voice_engine") or "realtime")
        eng.changed.connect(lambda v: self.cfg.set("voice_engine", v))
        g.row("Mode", eng, "Naturelle : vraie voix, réponse immédiate. Classique : dictée puis lecture, moins cher")
        rmodel = QComboBox()
        for m, hint in rt.MODELS:
            rmodel.addItem(f"{m}  —  {hint}", m)
        rmodel.setCurrentIndex(max(0, rmodel.findData(self.cfg.get("realtime_model") or rt.MODELS[0][0])))
        rmodel.currentIndexChanged.connect(lambda _i: self.cfg.set("realtime_model", rmodel.currentData()))
        g.row("Modèle vocal", rmodel)
        rvoice = QComboBox()
        for v in rt.VOICES:
            rvoice.addItem(v.capitalize() + ("  (recommandée)" if v in ("marin", "cedar") else ""), v)
        rvoice.setCurrentIndex(max(0, rvoice.findData(self.cfg.get("realtime_voice") or "marin")))
        rvoice.currentIndexChanged.connect(lambda _i: self.cfg.set("realtime_voice", rvoice.currentData()))
        g.row("Voix naturelle", rvoice, "Prise en compte à la prochaine conversation")
        g.row("« Hey Noor »", self._switch("wake_word"),
              "Démarre la conversation à la voix. Micro ouvert en permanence, analysé UNIQUEMENT sur ton PC "
              "(point orange sur la pilule). 40 Mo à télécharger la première fois.")
        self.wake_heard = _muted("Clique sur Tester, puis dis « Hey Noor » 3 ou 4 fois.")
        self.wake_heard.setWordWrap(True)
        wt = QPushButton("Tester ma voix")
        wt.setObjectName("Plain")
        wt.clicked.connect(self._wake_test)
        self.wake_use = QPushButton("C'était moi : apprendre")
        self.wake_use.setObjectName("Accent")
        self.wake_use.hide()
        self.wake_use.clicked.connect(self._wake_learn)
        wr = QWidget()
        wl = QHBoxLayout(wr)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(wt)
        wl.addWidget(self.wake_use)
        g.row("Ce que Noor entend", self.wake_heard)
        g.row("", wr)
        g.row("Couper la parole en parlant", self._switch("voice_barge_in"),
              "Parle par-dessus Noor : il se tait et t'écoute. Marche aussi avec les haut-parleurs "
              "(Noor ne s'entend pas lui-même) ; parle un peu plus fort que lui")
        mic = QComboBox()
        mic.setMinimumWidth(260)
        mic.addItem("Micro par défaut de Windows", "")
        try:
            from PySide6.QtMultimedia import QMediaDevices  # noqa: PLC0415
            for d in QMediaDevices.audioInputs():
                mic.addItem(d.description(), d.description())
        except Exception:
            logging.getLogger("settings").warning("Liste des micros indisponible", exc_info=True)
        mic.setCurrentIndex(max(0, mic.findData(self.cfg.get("mic_device") or "")))
        mic.currentIndexChanged.connect(lambda _i: self.cfg.set("mic_device", mic.currentData() or ""))
        g.row("Micro", mic)
        lay.addWidget(g)

        g = Group("Lecture à voix haute (mode classique)", "Voix utilisée en mode classique et pour lire les réponses "
                  "aux messages TAPÉS. Sans Internet, Noor utilise la voix française de Windows.")
        mode = Segmented([("Jamais", "never"), ("Toujours", "always")],
                         "always" if self.cfg.get("voice_reply") == "always" else "never")
        mode.changed.connect(lambda v: self.cfg.set("voice_reply", v))
        g.row("Lire les réponses tapées", mode)
        voice = QComboBox()
        for v in audio.VOICES:
            voice.addItem(v.capitalize(), v)
        voice.setCurrentIndex(max(0, voice.findData(self.cfg.get("tts_voice") or "nova")))
        voice.currentIndexChanged.connect(lambda _i: self.cfg.set("tts_voice", voice.currentData()))
        g.row("Voix", voice)
        g.row("Volume", self._slider("tts_volume", 10, 100, 100.0))
        test = QPushButton("Écouter")
        test.setObjectName("Plain")
        test.clicked.connect(lambda: self.ctx.action("speak", "Salut Ketan, c'est Noor. Voici ma voix."))
        g.row("Tester la voix", test)
        lay.addWidget(g)
        g = Group("", "Si le micro ne capte rien : Paramètres Windows > Confidentialité et sécurité > Microphone > "
                  "autoriser les applications de bureau.")
        lay.addWidget(g)
        return area, lay

    # -------------------------------------------------------------- Memoire
    def _page_memory(self):
        area, lay = page("Mémoire")
        g = Group("", "Ce que Noor retient de toi d'une conversation à l'autre. Seuls les souvenirs utiles à la "
                  "demande en cours sont envoyés au modèle.")
        g.row("Noor peut mémoriser de lui-même", self._mem_switch())
        lay.addWidget(g)
        g = Group("Souvenirs")
        self.mem_edit = QLineEdit()
        self.mem_edit.setPlaceholderText("Ajouter un souvenir, ex. : mes cours sont dans Documents\\IPSA")
        self.mem_edit.returnPressed.connect(self._add_memory)
        add = QPushButton("Ajouter")
        add.setObjectName("Accent")
        add.clicked.connect(self._add_memory)
        row = QHBoxLayout()
        row.addWidget(self.mem_edit, 1)
        row.addWidget(add)
        self.mem_list = QListWidget()
        self.mem_list.setObjectName("Boxed")
        self.mem_list.setMinimumHeight(220)
        self.mem_list.setWordWrap(True)
        edit = QPushButton("Modifier")
        edit.setObjectName("Plain")
        edit.clicked.connect(self._edit_memory)
        dele = QPushButton("Supprimer")
        dele.setObjectName("Plain")
        dele.clicked.connect(self._delete_memory)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(edit)
        actions.addWidget(dele)
        g.add(Block(row, self.mem_list, actions))
        lay.addWidget(g)
        self.refresh_memories()
        return area, lay

    def _mem_switch(self) -> Switch:
        sw = Switch(self.cfg.get("perm_memory") != "never")
        sw.toggled.connect(lambda v: self.cfg.set("perm_memory", "always" if v else "never"))
        return sw

    def refresh_memories(self) -> None:
        if not hasattr(self, "mem_list"):
            return
        self.mem_list.clear()
        for m in self.ctx.store.memories():
            it = QListWidgetItem(m.text)
            it.setData(Qt.ItemDataRole.UserRole, m.id)
            it.setToolTip(f"#{m.id} - {datetime.fromtimestamp(m.created_at):%d/%m/%Y} - {m.source}")
            self.mem_list.addItem(it)
        if not self.mem_list.count():
            it = QListWidgetItem("Aucun souvenir pour l'instant")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.mem_list.addItem(it)

    def _selected_memory(self) -> int | None:
        it = self.mem_list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _add_memory(self) -> None:
        text = self.mem_edit.text().strip()
        if text:
            self.ctx.store.add_memory(text, source="ajout manuel")
            self.mem_edit.clear()
            self.refresh_memories()

    def _edit_memory(self) -> None:
        mid = self._selected_memory()
        if mid is None:
            return
        current = next((m.text for m in self.ctx.store.memories() if m.id == mid), "")
        with self.ctx.modal():
            text, ok = QInputDialog.getText(self, "Modifier le souvenir", "Souvenir :", text=current)
        if ok and text.strip():
            self.ctx.store.update_memory(mid, text)
            self.refresh_memories()

    def _delete_memory(self) -> None:
        mid = self._selected_memory()
        if mid is not None:
            self.ctx.store.delete_memory(mid)
            self.refresh_memories()

    # --------------------------------------------------------- Planification
    def _page_schedule(self):
        area, lay = page("Planification")
        g = Group("", "Demande simplement à Noor, par exemple : « chaque lundi à 8 h, range mes téléchargements » ou "
                  "« demain à 18 h, rappelle-moi de réviser Ma211 ». Les missions manquées pendant que le PC était "
                  "éteint sont rattrapées au démarrage.")
        g.row("Noor peut programmer des missions", self._sched_switch())
        lay.addWidget(g)
        g = Group("Missions programmées")
        self.sched_list = QListWidget()
        self.sched_list.setObjectName("Boxed")
        self.sched_list.setMinimumHeight(220)
        self.sched_list.setWordWrap(True)
        pause = QPushButton("Pause / reprise")
        pause.setObjectName("Plain")
        pause.clicked.connect(self._toggle_schedule)
        run = QPushButton("Lancer maintenant")
        run.setObjectName("Plain")
        run.clicked.connect(self._run_schedule_now)
        dele = QPushButton("Supprimer")
        dele.setObjectName("Plain")
        dele.clicked.connect(self._delete_schedule)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(run)
        actions.addWidget(pause)
        actions.addWidget(dele)
        g.add(Block(self.sched_list, actions))
        lay.addWidget(g)
        self.refresh_schedules()
        return area, lay

    def _sched_switch(self) -> Switch:
        sw = Switch(self.cfg.get("perm_schedule") != "never")
        sw.toggled.connect(lambda v: self.cfg.set("perm_schedule", "always" if v else "never"))
        return sw

    def refresh_schedules(self) -> None:
        if not hasattr(self, "sched_list"):
            return
        from noor.core import schedule as sc  # noqa: PLC0415
        self.sched_list.clear()
        for s in self.ctx.store.schedules():
            nxt = f"{datetime.fromtimestamp(s.next_run):%d/%m à %H:%M}" if s.next_run else "terminée"
            state = "" if s.enabled else "  (en pause)"
            it = QListWidgetItem(f"{s.title}{state}\n{sc.describe(s.repeat, s.time, s.weekday, s.date)} · "
                                 f"prochaine : {nxt}")
            it.setData(Qt.ItemDataRole.UserRole, s.id)
            it.setToolTip(s.prompt)
            self.sched_list.addItem(it)
        if not self.sched_list.count():
            it = QListWidgetItem("Aucune mission programmée pour l'instant")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.sched_list.addItem(it)

    def _selected_schedule(self):
        it = self.sched_list.currentItem()
        sid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((s for s in self.ctx.store.schedules() if s.id == sid), None)

    def _toggle_schedule(self) -> None:
        s = self._selected_schedule()
        if s is None:
            return
        import time as _time  # noqa: PLC0415
        from noor.core import schedule as sc  # noqa: PLC0415
        if s.enabled:
            self.ctx.store.update_schedule(s.id, enabled=0)
        else:
            try:
                nxt = sc.next_run(s.repeat, s.time, s.weekday, s.date)
            except sc.ScheduleError:
                nxt = 0.0
            self.ctx.store.update_schedule(s.id, enabled=int(bool(nxt)), next_run=nxt or _time.time())
        self.refresh_schedules()

    def _run_schedule_now(self) -> None:
        s = self._selected_schedule()
        if s is None:
            return
        import time as _time  # noqa: PLC0415
        self.ctx.store.update_schedule(s.id, next_run=_time.time() - 1, enabled=1)
        self.ctx.action("run_schedules")
        self.refresh_schedules()

    def _delete_schedule(self) -> None:
        s = self._selected_schedule()
        if s is not None:
            self.ctx.store.delete_schedule(s.id)
            self.refresh_schedules()

    # ------------------------------------------------------------- Depenses
    def _page_budget(self):
        area, lay = page("Dépenses")
        self.usage_lbl = QLabel()
        self.usage_lbl.setWordWrap(True)
        self.usage_lbl.setTextFormat(Qt.TextFormat.RichText)
        g = Group("Ce mois-ci", "Montants estimés à partir des tokens réels et de la table de prix "
                  "(assets/pricing.json, à vérifier). À 100 % du budget, Noor bloque les appels.")
        g.add(Block(self.usage_lbl))
        lay.addWidget(g)
        g = Group("Budget")
        budget = self._choice_combo("monthly_budget_eur", [5.0, 10.0, 15.0, 20.0, 30.0, 50.0, 100.0],
                                    lambda v: f"{v:.0f} € / mois", after=self.refresh_usage)
        g.row("Budget mensuel", budget, "Alertes à 50, 75, 90 et 100 %")
        rate = self._choice_combo("usd_to_eur", [0.85, 0.88, 0.90, 0.92, 0.95, 1.0], lambda v: f"1 $ = {v:.2f} €",
                                  after=self.refresh_usage)
        g.row("Valeur de 1 $ en euros", rate)
        lay.addWidget(g)
        self.refresh_usage()
        return area, lay

    def refresh_usage(self) -> None:
        if not hasattr(self, "usage_lbl"):
            return
        st = costs.budget_status(self.ctx.store, self.cfg.get("monthly_budget_eur"), self.cfg.get("usd_to_eur"))
        rows = self.ctx.store.usage_by_model(month_start_ts())
        color = theme.RED if st.percent >= 90 else (theme.ORANGE if st.percent >= 75 else theme.GREEN)
        bar_w = 100 if st.budget_eur <= 0 else min(100, max(1, int(st.percent)))
        per_model = "".join(
            f"<tr><td style='color:{theme.TEXT_2}; padding-right:14px'>{r['model']}</td>"
            f"<td style='color:{theme.TEXT_2}; padding-right:14px'>{r['calls']} appels</td>"
            f"<td style='color:{theme.TEXT_2}'>{(r['cost'] or 0) * self.cfg.get('usd_to_eur'):.3f} EUR</td></tr>"
            for r in rows)
        unknown = (f"<p style='color:{theme.ORANGE}'>{st.unknown_price_calls} appel(s) sans tarif connu "
                   f"(compté au tarif le plus cher, par prudence : ajoute son prix dans assets/pricing.json).</p>" if st.unknown_price_calls else "")
        self.usage_lbl.setText(
            f"<span style='font-size:22pt; font-weight:700'>{st.month_eur:.2f} EUR</span>"
            f"<span style='color:{theme.TEXT_2}'>&nbsp;&nbsp;sur {st.budget_eur:.2f} EUR</span>"
            f"<table width='100%' cellspacing='0' cellpadding='0' style='margin-top:8px'><tr>"
            f"<td width='{bar_w}%' style='background:{color}; height:6px'></td>"
            f"<td style='background:{theme.SURFACE_3}; height:6px'></td></tr></table>"
            f"<p style='color:{theme.TEXT_2}'>Reste {st.remaining_eur:.2f} EUR &nbsp;&middot;&nbsp; "
            f"aujourd'hui {st.today_eur:.3f} EUR &nbsp;&middot;&nbsp; {st.calls_month} appels &nbsp;&middot;&nbsp; "
            f"{st.input_tokens_month:,} tokens entrants (dont {st.cache_percent:.0f} % en cache, facturés ~10 %), "
            f"{st.output_tokens_month:,} sortants</p>".replace(",", " ")
            + (f"<table>{per_model}</table>" if per_model else "") + unknown)

    # ------------------------------------------------------------ Apparence
    def _page_appearance(self):
        area, lay = page("Apparence")
        g = Group("Couleur d'accent")
        dots = ColorDots(self.cfg.get("accent"))
        dots.picked.connect(lambda c: self.cfg.set("accent", c))
        custom = QPushButton("Autre...")
        custom.setObjectName("Plain")
        custom.clicked.connect(self._pick_accent)
        row = QHBoxLayout()
        row.addWidget(dots)
        row.addStretch(1)
        row.addWidget(custom)
        g.add(Block(row))
        lay.addWidget(g)

        g = Group("Dynamic Island et chat")
        g.row("Opacité de la pilule", self._slider("island_opacity", 60, 100, 100.0))
        g.row("Voile sur le fond du chat", self._slider("chat_veil", 0, 85, 100.0), "Plus fort = texte plus lisible")
        blur = Segmented([("Aucun", "none"), ("Léger", "light"), ("Fort", "strong")], self.cfg.get("chat_blur") or "light")
        blur.changed.connect(lambda v: self.cfg.set("chat_blur", v))
        g.row("Flou du fond", blur, "Comme les fonds d'écran d'iPhone")
        b1 = QPushButton("Choisir...")
        b1.setObjectName("Plain")
        b1.clicked.connect(lambda: self._pick_image("chat_background"))
        g.row("Fond du chat", b1)
        b2 = QPushButton("Choisir...")
        b2.setObjectName("Plain")
        b2.clicked.connect(lambda: self._pick_image("logo"))
        g.row("Logo et avatar", b2)
        b3 = QPushButton("Rétablir")
        b3.setObjectName("Plain")
        b3.clicked.connect(lambda: (self.cfg.set("chat_background", ""), self.cfg.set("logo", "")))
        g.row("Images d'origine", b3)
        lay.addWidget(g)

        g = Group("Avatar flottant", "Glisser pour déplacer, Ctrl + molette pour la taille, clic droit pour le menu.")
        g.row("Afficher l'avatar sur le bureau", self._switch("avatar_visible"))
        g.row("Taille", self._slider("avatar_size", 48, 160, 1.0))
        lay.addWidget(g)

        g = Group("Animations")
        g.row("Animations fluides", self._switch("animations"), "Désactiver pour économiser la batterie")
        lay.addWidget(g)
        return area, lay

    def _pick_accent(self) -> None:
        with self.ctx.modal():
            col = QColorDialog.getColor(QColor(self.cfg.get("accent")), self, "Couleur d'accent")
        if col.isValid():
            self.cfg.set("accent", col.name())

    def _pick_image(self, key: str) -> None:
        with self.ctx.modal():
            path, _ = QFileDialog.getOpenFileName(self, "Choisir une image", str(Path.home() / "Pictures"),
                                                  "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        dest = paths.images_dir() / f"{key}{Path(path).suffix.lower()}"
        try:
            shutil.copyfile(path, dest)
        except OSError:
            return
        self.cfg.set(key, "")  # force la notification meme si le chemin ne change pas
        self.cfg.set(key, str(dest))

    # --------------------------------------------------------- Comportement
    def _page_behaviour(self):
        area, lay = page("Comportement")
        g = Group("Dynamic Island", "Repliée, la pilule laisse passer les clics. Laisse la souris dessus un "
                  "instant pour qu'elle devienne cliquable.")
        always = Switch(self.cfg.get("island_mode") == "visible")
        always.toggled.connect(lambda v: self.cfg.set("island_mode", "visible" if v else "hidden"))
        g.row("Toujours afficher la pilule", always, "Sinon : seulement avec Ctrl+Alt+N")
        g.row("Replier quand je clique ailleurs", self._switch("collapse_on_focus_loss"))
        g.row("Masquer en plein écran", self._switch("hide_in_fullscreen"), "Jeux, vidéos, présentations")
        g.row("Suivre l'écran de la souris", self._switch("island_follow_mouse"))
        lay.addWidget(g)
        g = Group("Boost", "Petits plus du quotidien.")
        g.row("Action sur le texte sélectionné", self._switch("selection_actions"),
              "Sélectionne un texte n'importe où puis Ctrl+Alt+X : expliquer, traduire, corriger…")
        g.row("Musique dans la pilule", self._switch("music_in_island"),
              "Laisse la souris sur la pilule : titre Spotify et contrôles")
        g.row("Animation à chaque nouveau titre", self._switch("music_popup"),
              "Pochette et titre façon iPhone, puis la pilule se replie toute seule")
        dur = Segmented([("3 s", 3), ("5 s", 5), ("8 s", 8)], self.cfg.get("music_popup_seconds") or 5)
        dur.changed.connect(lambda v: self.cfg.set("music_popup_seconds", v))
        g.row("Durée de l'animation", dur)
        lay.addWidget(g)
        g = Group("Briefing du matin", "Chaque jour à l'heure choisie (ou à ton premier démarrage après, avant "
                  "midi) : météo, missions du jour, révisions à faire et un petit rappel. Lu à voix haute si tu veux.")
        g.row("Activer", self._switch("briefing_enabled"))
        bt = QComboBox()
        for hh in range(5, 12):
            for mm in (0, 30):
                bt.addItem(f"{hh:02d}:{mm:02d}")
        bt.setCurrentText(self.cfg.get("briefing_time") or "08:00")
        bt.currentTextChanged.connect(lambda v: self.cfg.set("briefing_time", v))
        g.row("Heure", bt)
        city = QLineEdit(self.cfg.get("briefing_city") or "Paris")
        city.setMaximumWidth(200)
        city.editingFinished.connect(lambda: self.cfg.set("briefing_city", city.text().strip() or "Paris"))
        g.row("Ville (météo)", city)
        g.row("Lire à voix haute", self._switch("briefing_speak"))
        now_btn = QPushButton("Essayer maintenant")
        now_btn.setObjectName("Plain")
        now_btn.clicked.connect(lambda: self.ctx.action("briefing_now"))
        g.row("", now_btn)
        lay.addWidget(g)
        g = Group("Missions")
        g.row("Stop annule aussi la file d'attente", self._switch("stop_clears_queue"))
        g.row("Notifications Windows", self._switch("notifications"), "Réponse prête, autorisation, erreur")
        lay.addWidget(g)
        g = Group("Raccourcis", "Si une autre application utilise déjà un raccourci, Noor en prend un de secours.")
        self._hotkey_labels = {}
        for key, what, default in (("toggle", "Afficher / masquer Noor", "Ctrl+Alt+N"),
                                   ("stop", "Stop d'urgence", "Ctrl+Alt+Q"),
                                   ("voice", "Parler à Noor", "Ctrl+Alt+Espace"),
                                   ("screen", "Regarde mon écran", "Ctrl+Alt+S"),
                                   ("selection", "Action sur le texte sélectionné", "Ctrl+Alt+X")):
            lab = _muted(default.replace("+", " + "))
            self._hotkey_labels[key] = lab
            g.row(what, lab)
        g.row("Replier / envoyer", _muted("Échap · Entrée (Maj + Entrée : nouvelle ligne)"))
        QTimer.singleShot(0, self._refresh_hotkeys)
        lay.addWidget(g)
        return area, lay

    # --------------------------------------------------------------- Systeme
    def _page_system(self):
        area, lay = page("Système")
        g = Group("Démarrage")
        start = Switch(bool(self.cfg.get("start_with_windows")))
        start.toggled.connect(self._toggle_startup)
        g.row("Lancer Noor avec Windows", start)
        lay.addWidget(g)
        g = Group("Surveillance du PC", "Noor te prévient si la RAM reste au-dessus de 90 %, si le processeur est "
                  "à fond pendant 2 minutes ou si le disque système passe sous 5 Go libres. (La température n'est "
                  "pas lisible de façon fiable sous Windows sans droits administrateur.)")
        g.row("Surveiller", self._switch("monitor_enabled"))
        g.row("Libérer la RAM automatiquement", self._switch("monitor_auto_optimize"),
              "Sans fermer d'application ; une notification te dit ce qui a été gagné")
        lay.addWidget(g)
        g = Group("Mémoire vive", "Replié et inactif depuis 20 secondes, Noor libère sa mémoire (bulles du chat, "
                  "images, lecteur audio) et la rend à Windows. Tout revient instantanément à l'ouverture.")
        g.row("Économie de mémoire", self._switch("low_memory"))
        self.ram_label = _muted("")
        trim = QPushButton("Alléger maintenant")
        trim.setObjectName("Plain")
        trim.clicked.connect(self._trim_now)
        g.row("RAM utilisée par Noor", self.ram_label)
        g.row("", trim)
        lay.addWidget(g)
        self._update_ram()
        g = Group("Données")
        self.sys_state = _muted("")
        for text, fn in (("Dossier des données", lambda: self._open(paths.data_dir())),
                         ("Journaux", lambda: self._open(paths.logs_dir())),
                         ("Exporter les conversations", self._export)):
            b = QPushButton("Ouvrir" if "Exporter" not in text else "Exporter")
            b.setObjectName("Plain")
            b.clicked.connect(fn)
            g.row(text, b)
        g.add(Block(self.sys_state))
        lay.addWidget(g)
        from noor import __version__  # noqa: PLC0415
        g = Group("A propos")
        g.row("Version", _muted(f"NOOR {__version__}"))
        g.row("Données", _muted(str(paths.data_dir())))
        lay.addWidget(g)
        return area, lay

    def _wake_test(self) -> None:
        w = self.ctx.action("wake_obj")
        if w is None:
            return
        if not getattr(self, "_wake_connected", False):
            w.heard.connect(self._on_wake_heard)
            self._wake_connected = True
        self._wake_last = ""
        self.wake_use.hide()
        waiting = "J'écoute 15 secondes… dis « Hey Noor » (puis attends 1 seconde)."
        self.wake_heard.setText(waiting)
        w.start_test()
        QTimer.singleShot(16000, lambda: self.wake_heard.text() == waiting and self.wake_heard.setText(
            "Je n'ai rien entendu. Vérifie le micro choisi plus haut et l'accès au micro dans Paramètres Windows "
            "> Confidentialité > Microphone."))

    def _on_wake_heard(self, text: str) -> None:
        if text.startswith("✓"):
            self.wake_heard.setText(text + "  —  ça marche !")
            self.wake_use.hide()
            return
        self._wake_last = text
        self.wake_heard.setText(f"J'ai entendu : « {text} »")
        self.wake_use.show()

    def _wake_learn(self) -> None:
        phrase = getattr(self, "_wake_last", "")
        if not phrase:
            return
        learned = list(self.cfg.get("wake_custom") or [])
        if phrase not in learned:
            learned = (learned + [phrase])[-6:]
            self.cfg.set("wake_custom", learned)
        self.wake_use.hide()
        self.wake_heard.setText(f"Appris : « {phrase} » déclenchera Noor. Refais le test pour vérifier.")

    def _refresh_index_state(self) -> None:
        from noor.core import fileindex  # noqa: PLC0415
        idx = fileindex.INSTANCE
        if not hasattr(self, "index_state"):
            return
        if idx is None or not self.cfg.get("file_index"):
            self.index_state.setText("désactivé")
            return
        st = idx.state
        txt = "analyse en cours…" if st.get("running") else ""
        if st.get("files"):
            txt = f"{st['done']}/{st['files']} fichiers " + txt
        if st.get("error"):
            txt += f" (erreur : {st['error']})"
        self.index_state.setText(txt or "en attente de la première analyse")

    def _update_ram(self, extra: str = "") -> None:
        from noor.system import memory  # noqa: PLC0415
        self.ram_label.setText(f"{memory.ram_mb():.0f} Mo" + extra)

    def _trim_now(self) -> None:
        res = self.ctx.action("trim_memory")
        if res and res[0]:
            self._update_ram(f"  (avant : {res[0]:.0f} Mo)")
        else:
            self._update_ram()

    def _toggle_startup(self, on: bool) -> None:
        try:
            winapi.set_start_with_windows(on, winapi.launcher_command())
            self.cfg.set("start_with_windows", on)
            self.sys_state.setText("Démarrage automatique " + ("active." if on else "desactive."))
        except OSError as exc:
            self.sys_state.setText(f"Impossible de modifier le démarrage : {exc}")

    def _open(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _export(self) -> None:
        data = self.ctx.store.export_all()
        out = paths.exports_dir() / f"conversations_{datetime.now():%Y-%m-%d_%H%M}.json"
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.sys_state.setText(f"Export créé : {out}")
        if os.name == "nt":
            self._open(paths.exports_dir())

"""Reglages persistants (JSON, ecriture atomique, sauvegarde immediate)."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

from noor.system import log

_log = log.get("config")

DEFAULTS: dict[str, Any] = {
    # Apparence
    "accent": "#0A84FF",
    "island_opacity": 0.97,
    "island_mode": "visible",          # visible | hidden
    "island_follow_mouse": True,       # la pilule s'affiche sur l'ecran de la souris
    "collapse_on_focus_loss": True,
    "hide_in_fullscreen": True,
    "chat_background": "",             # vide = image fournie dans assets
    "chat_veil": 0.55,                 # voile sombre sur le fond du chat (0..0.85)
    "chat_blur": "light",              # flou du fond : none | light | strong
    "logo": "",                        # vide = logo fourni dans assets
    "animations": True,
    # Avatar
    "avatar_visible": True,
    "avatar_size": 84,
    "avatar_pos": None,                # [x, y] en coordonnees ecran logiques
    # IA
    "model_main": "",
    "model_eco": "",
    "auto_route": True,
    "models_cache": [],                # modeles accessibles avec la cle (rafraichi chaque jour)
    "models_cache_ts": 0.0,
    "custom_instructions": "",
    "context_chars": 48000,
    # Agent (phase 2)
    "agent_enabled": True,
    "fast_mode": True,                 # reponse directe en streaming ; bascule en agent seulement si besoin
    "reasoning_effort": "low",         # pour les modeles qui raisonnent (o*, gpt-5*) : minimal | low | medium | high
    "web_search_builtin": True,
    "tool_search": False,              # outils rares charges a la demande (gpt-5.4+) ; a activer apres verification
    "output_dir": "",                  # vide = Documents\\Noor Workspace
    "allowed_folders": [],             # vide = Documents, Telechargements, Bureau, Images, OneDrive
    "max_steps": 40,
    "perm_read": "always",             # always | ask | never
    "perm_internet": "always",
    "perm_write": "ask",
    "perm_scripts": "ask",
    "perm_apps": "ask",
    "perm_memory": "always",
    "perm_schedule": "always",
    "perm_optimize": "always",
    "perm_screen": "ask",
    "perm_study": "always",
    "file_index": False,               # recherche par le sens dans mes fichiers (envoie le texte a OpenAI)
    "focus_mode": "",                  # "" | revision | jeu
    "power_before": "",
    "pomodoro_work": 25,
    "pomodoro_break": 5,
    "selection_actions": True,         # raccourci texte selectionne -> action
    "music_in_island": True,
    "music_popup": True,               # nouveau titre : pochette + titre facon iPhone, puis la pilule se replie
    "music_popup_seconds": 5,
    "briefing_enabled": False,
    "briefing_time": "08:00",
    "briefing_city": "Paris",
    "briefing_speak": True,
    "briefing_last": "",
    "wake_word": False,
    "wake_custom": [],                 # phrases apprises au test (ce que le detecteur entend pour « Hey Noor »)                # « Hey Noor » : micro ouvert en permanence, detection locale
    "monitor_enabled": True,
    "monitor_auto_optimize": False,
    "local_model": "",                 # modele Ollama (ex. qwen3.5:4b) ; vide = desactive
    "local_math_model": "",            # modele Ollama pour les maths (ex. phi4-mini-reasoning) ; vide = generaliste
    "local_ctx": 4096,                 # contexte du modele local (jetons) : plus grand = plus de RAM
    "local_profile_done": False,       # reglages du mode local rapide appliques une fois
    "local_first": True,               # gratuit d'abord : le modele local repond, OpenAI seulement pour agir
    "control_model": "gpt-5.4-mini",
    "control_max_steps": 60,         # liberer la RAM, fermer proprement : sans demander (le reste confirme)
    # Voix
    "voice_reply": "spoken",           # never | spoken (quand je parle) | always
    "tts_voice": "nova",
    "voice_engine": "realtime",        # realtime (voix naturelle, temps reel) | classic (transcription + lecture)
    "realtime_model": "gpt-realtime-2.1-mini",
    "realtime_voice": "marin",
    "voice_barge_in": True,            # couper la parole a Noor en parlant (detecteur d'echo local)
    "tts_volume": 0.9,
    "mic_device": "",                  # vide = micro par defaut de Windows
    "auto_titles": True,               # titres de conversation generes par le modele economique
    # Couts
    "monthly_budget_eur": 15.0,
    "usd_to_eur": 0.92,
    "budget_alerts_sent": {},          # {"2026-12": [50, 75]}
    # Systeme
    "start_with_windows": False,
    "notifications": True,
    "stop_clears_queue": True,
    "low_memory": True,                # replie et inactif : Noor libere sa memoire
}


class Config:
    def __init__(self, path: Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._listeners: list[Callable[[str, Any], None]] = []
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            self.save()
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k in DEFAULTS:
                        self._data[k] = v
        except Exception as exc:  # fichier corrompu : on garde une copie et on repart des valeurs par defaut
            backup = self._path.with_suffix(".corrompu.json")
            try:
                self._path.replace(backup)
            except OSError:
                pass
            _log.error("Reglages illisibles (%s), copie gardee dans %s", exc, backup)
            self.save()

    def get(self, key: str) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, DEFAULTS.get(key)))

    def set(self, key: str, value: Any) -> None:
        if key not in DEFAULTS:
            raise KeyError(f"Reglage inconnu : {key}")
        with self._lock:
            if self._data.get(key) == value:
                return
            self._data[key] = copy.deepcopy(value)
        self.save()
        for cb in list(self._listeners):
            try:
                cb(key, value)
            except Exception:
                _log.exception("Erreur dans un ecouteur de reglage")

    def reset(self, keys: list[str] | None = None) -> None:
        for k in keys or list(DEFAULTS):
            self.set(k, copy.deepcopy(DEFAULTS[k]))

    def on_change(self, cb: Callable[[str, Any], None]) -> None:
        self._listeners.append(cb)

    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self._path)

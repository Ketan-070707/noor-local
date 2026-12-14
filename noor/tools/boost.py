"""Outils « boost » : fiches de revision (flashcards), recherche par le sens dans les fichiers,
modes revision / jeu avec minuteur Pomodoro."""
from __future__ import annotations

import subprocess
from typing import Callable

from noor.tools.base import OPTIMIZE, READ, STUDY, Tool, ToolContext, ToolError, clip, obj

# Appele (depuis le thread de la mission) pour demarrer/arreter le minuteur de la pilule :
# pomodoro_hook(minutes_travail, minutes_pause) ; (0, 0) = arret.
pomodoro_hook: Callable[[int, int], None] | None = None


# ------------------------------------------------------------------ flashcards
class CreateFlashcards(Tool):
    name = "create_flashcards"
    category = STUDY
    description = ("Crée des cartes de révision (question -> réponse) dans un paquet. Elles apparaissent dans "
                   "l'onglet Révisions, avec répétition espacée. Pour un cours : lis d'abord le fichier, puis "
                   "crée 10 à 30 cartes courtes et précises (définitions, formules, méthodes, pièges).")
    parameters = obj({
        "deck": {"type": "string", "description": "Nom du paquet (ex. « Ma211 - TD5 Taylor »)"},
        "cards": {"type": "array", "items": obj({"front": {"type": "string"}, "back": {"type": "string"}},
                                                ["front", "back"])},
    }, ["deck", "cards"])

    def summary(self, a):
        return f"Création de {len(a.get('cards') or [])} cartes de révision ({a.get('deck', '')})"

    def run(self, ctx: ToolContext, deck: str, cards: list) -> str:
        if ctx.store is None:
            raise ToolError("Base indisponible.")
        clean = [(str(c.get("front", "")).strip()[:600], str(c.get("back", "")).strip()[:1500])
                 for c in cards or [] if isinstance(c, dict)]
        clean = [(f, b) for f, b in clean if f and b][:200]
        if not clean:
            raise ToolError("Aucune carte valide.")
        n = ctx.store.add_cards(deck.strip()[:80] or "Révisions", clean)
        return f"{n} cartes ajoutées au paquet « {deck} ». Ketan peut réviser dans l'onglet Révisions."


class ListDecks(Tool):
    name = "list_decks"
    category = READ
    description = "Liste les paquets de révision avec le nombre de cartes à revoir aujourd'hui."
    parameters = obj({})

    def summary(self, a):
        return "Lecture des paquets de révision"

    def run(self, ctx: ToolContext) -> str:
        decks = ctx.store.decks() if ctx.store else []
        if not decks:
            return "Aucun paquet de révision."
        return "\n".join(f"- {d['deck']} : {d['total']} cartes, {d['due']} à revoir" for d in decks)


# --------------------------------------------------------- recherche par le sens
class SearchMyFiles(Tool):
    name = "search_my_files"
    category = READ
    description = ("Retrouve des fichiers de Ketan par leur CONTENU et leur sens (ex. « mon compte rendu sur la "
                   "cuve rhéographique », « le TD avec les extrema »), même sans connaître le nom. Renvoie les "
                   "fichiers les plus proches avec un extrait.")
    parameters = obj({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"])

    def summary(self, a):
        return f"Recherche dans tes fichiers : {a.get('query', '')}"

    def run(self, ctx: ToolContext, query: str, limit: int = 6) -> str:
        from noor.core import fileindex  # noqa: PLC0415
        idx = fileindex.INSTANCE
        if idx is None or not (ctx.cfg and ctx.cfg.get("file_index")):
            raise ToolError("La recherche intelligente est désactivée (Réglages > Agent > « Recherche dans mes "
                            "fichiers »). Utilise search_files (recherche par nom) en attendant.")
        hits = idx.search(query, max(1, min(15, int(limit or 6))))
        st = idx.state
        note = ""
        if st.get("files") and st.get("done", 0) < st["files"]:
            note = f"\n(Index en cours : {st['done']}/{st['files']} fichiers analysés.)"
        if not hits:
            return "Aucun fichier indexé pour l'instant." + note
        return clip("\n".join(f"- {h['path']}  (pertinence {h['score']:.2f})\n  « {h['text'][:220]}… »"
                              for h in hits) + note)


# ---------------------------------------------------------------- modes
DISTRACTIONS = ["discord", "steam", "epicgameslauncher", "riotclientservices", "leagueclient", "robloxplayerbeta",
                "whatsapp", "battle.net", "telegram", "instagram", "tiktok"]


class FocusMode(Tool):
    name = "focus_mode"
    category = OPTIMIZE
    description = ("Active un mode : 'revision' (ferme proprement les distractions comme Discord, Steam, les jeux, "
                   "coupe les notifications de Noor et lance un minuteur Pomodoro dans la pilule), 'jeu' (libère la "
                   "RAM, passe en mode performances, coupe les notifications de Noor) ou 'normal' (tout revient "
                   "comme avant).")
    parameters = obj({
        "mode": {"type": "string", "enum": ["revision", "jeu", "normal"]},
        "work_minutes": {"type": "integer", "description": "Durée d'une séance Pomodoro (25 par défaut)"},
        "break_minutes": {"type": "integer", "description": "Durée de la pause (5 par défaut)"},
    }, ["mode"])

    def summary(self, a):
        return f"Mode {a.get('mode', '')}"

    def run(self, ctx: ToolContext, mode: str, work_minutes: int = 25, break_minutes: int = 5) -> str:
        from noor.tools import optimize  # noqa: PLC0415
        cfg = ctx.cfg
        done = []
        if mode == "revision":
            closed = []
            for name in DISTRACTIONS:
                exe, matches = optimize._find_app(name)
                if matches and not matches[0]["protected"]:
                    try:
                        optimize.CloseApp().run(ctx, name=exe)
                        closed.append(matches[0]["name"])
                    except ToolError:
                        pass
            done.append("fermé : " + ", ".join(closed) if closed else "aucune distraction ouverte")
            w, b = max(5, min(90, int(work_minutes or 25))), max(1, min(30, int(break_minutes or 5)))
            if pomodoro_hook:
                pomodoro_hook(w, b)
            done.append(f"Pomodoro {w} min / {b} min lancé dans la pilule")
        elif mode == "jeu":
            try:
                done.append(optimize.FreeRam().run(ctx).split(".")[0])
            except ToolError as exc:
                done.append(str(exc))
            if cfg is not None and not cfg.get("power_before"):
                cfg.set("power_before", _active_scheme())
            try:
                done.append(optimize.PowerPlan().run(ctx, mode="performances"))
            except ToolError as exc:
                done.append(str(exc))
        elif mode == "normal":
            if pomodoro_hook:
                pomodoro_hook(0, 0)
            before = cfg.get("power_before") if cfg is not None else ""
            if before:
                subprocess.run(["powercfg", "/setactive", before], capture_output=True, timeout=10,
                               creationflags=optimize.NO_WINDOW)
                cfg.set("power_before", "")
                done.append("mode d'alimentation d'avant rétabli")
        else:
            raise ToolError("Mode inconnu : revision, jeu ou normal.")
        if cfg is not None:
            cfg.set("focus_mode", "" if mode == "normal" else mode)
        done.append("notifications de Noor " + ("rétablies" if mode == "normal" else "coupées"))
        return f"Mode {mode} : " + " ; ".join(done) + "."


def _active_scheme() -> str:
    from noor.tools import optimize  # noqa: PLC0415
    try:
        r = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=8,
                           creationflags=optimize.NO_WINDOW)
        return next((w for w in r.stdout.split() if w.count("-") == 4), "")
    except Exception:
        return ""


TOOLS = [CreateFlashcards(), ListDecks(), SearchMyFiles(), FocusMode()]

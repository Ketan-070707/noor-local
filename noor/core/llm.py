"""Accès aux modèles (OpenAI pour l'instant), independant de l'interface.

Le reste de NOOR ne parle qu'a ce module : changer de fournisseur plus tard
revient a écrire une autre implementation de `stream_chat` et `list_models`.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from noor.system import log

_log = log.get("llm")

FALLBACK_MODEL = "gpt-4o-mini"

_NON_CHAT = re.compile(r"(embedding|whisper|tts|dall-e|moderation|audio|realtime|transcribe|image|search|davinci|babbage)", re.I)
_CHAT = re.compile(r"^(gpt|o\d|chatgpt)", re.I)

SYSTEM_PROMPT = """Tu es Noor, l'assistant personnel de Ketan, étudiant ingénieur (IPSA) sous Windows 11.
Tu reponds en français, naturellement, de facon claire et structuree, sans remplissage.
Tu utilises le Markdown (titres courts, listes, tableaux, blocs de code) quand cela aide a la lecture.
Pour les formules, ecris-les en texte lisible ou en bloc de code LaTeX.
Tu n'affirmes jamais avoir effectue une action sur l'ordinateur : le mode agent (fichiers, Internet,
documents) est desactive dans les réglages de Noor. Si on te demande une action, dis-le simplement et
indique qu'il suffit de l'activer dans Réglages > Agent.
Date et heure actuelles : {now}."""


class LLMError(Exception):
    """Erreur avec un message destine a l'utilisateur."""

    def __init__(self, user_message: str, retryable: bool = False):
        super().__init__(user_message)
        self.user_message = user_message
        self.retryable = retryable


class Cancelled(Exception):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    exact: bool = False
    cached_tokens: int = 0         # part de input_tokens relue depuis le cache d'OpenAI (facturee ~10 %)
    cache_write_tokens: int = 0    # part de input_tokens ecrite dans le cache (facturee 1,25x, modeles recents)


_JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
_MOIS = ["janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout", "septembre", "octobre",
         "novembre", "decembre"]


def french_now(now: datetime | None = None) -> str:
    n = now or datetime.now()
    return f"{_JOURS[n.weekday()]} {n.day} {_MOIS[n.month - 1]} {n.year}, {n:%H:%M}"


def system_prompt(custom: str = "") -> str:
    text = SYSTEM_PROMPT.format(now=french_now())
    if custom.strip():
        text += "\n\nInstructions personnelles de l'utilisateur :\n" + custom.strip()
    return text


def _client(api_key: str, base_url: str | None = None):
    try:
        from openai import OpenAI  # noqa: PLC0415
    except Exception as exc:
        raise LLMError("Le module openai est absent. Lance le diagnostic.") from exc
    if base_url:   # modele local (Ollama) : API compatible, pas de nouvelle tentative
        return OpenAI(api_key=api_key or "local", base_url=base_url, timeout=_timeout(120.0), max_retries=0)
    return OpenAI(api_key=api_key, timeout=_timeout(60.0), max_retries=2)


CONNECT_TIMEOUT_S = 10.0


def _timeout(total: float):
    """Delai total, mais 10 s maximum pour etablir la connexion : sans Internet (ou Wi-Fi bloque
    sur un portail), l'erreur « Pas de connexion » arrive en ~30 s au pire au lieu de ~3 min."""
    try:
        import httpx  # noqa: PLC0415
        return httpx.Timeout(total, connect=CONNECT_TIMEOUT_S)
    except Exception:
        return total


def _map_error(exc: Exception) -> LLMError:
    try:
        import openai  # noqa: PLC0415
    except Exception:
        return LLMError(f"Erreur inattendue : {type(exc).__name__}")
    if isinstance(exc, openai.AuthenticationError):
        return LLMError("Clé API invalide ou révoquée. Vérifie-la dans Réglages.")
    if isinstance(exc, openai.PermissionDeniedError):
        return LLMError("Accès refusé à ce modèle pour ton compte API.")
    if isinstance(exc, openai.NotFoundError):
        return LLMError("Modèle introuvable pour ta clé. Choisis-en un autre dans Réglages.")
    if isinstance(exc, openai.RateLimitError):
        body = str(exc)
        if "insufficient_quota" in body or "quota" in body.lower():
            return LLMError("Crédit API épuisé sur ton compte OpenAI (l'abonnement ChatGPT ne compte pas).")
        return LLMError("Trop de requêtes, réessaie dans quelques secondes.", retryable=True)
    if isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError)):
        return LLMError("Pas de connexion au serveur. Vérifie Internet.", retryable=True)
    if isinstance(exc, openai.BadRequestError):
        return LLMError(f"Requête refusée par l'API : {getattr(exc, 'message', exc)}")
    if isinstance(exc, openai.APIStatusError):
        return LLMError(f"Erreur du serveur ({exc.status_code}), réessaie.", retryable=True)
    return LLMError(f"Erreur inattendue : {type(exc).__name__}")


def list_models(api_key: str) -> list[str]:
    client = _client(api_key)
    try:
        ids = [m.id for m in client.models.list()]
    except Exception as exc:
        raise _map_error(exc) from exc
    chat = [i for i in ids if _CHAT.search(i) and not _NON_CHAT.search(i)]
    return sorted(chat)


_REASONING = re.compile(r"^(o\d|gpt-5)", re.I)

FAST_RULE = """

MODE RÉPONSE RAPIDE : pour ce message, tu n'as PAS accès a tes outils.
- Reponds directement si la demande est une question de connaissance, une explication, du code, des maths,
  une rédaction ou une conversation.
- Si la demande exige une action sur l'ordinateur (fichier a lire, créer, ranger ; document Word/Excel/PDF/
  PowerPoint a produire ; application a ouvrir ou fermer ; cliquer ou taper dans une application ; fiches ou flashcards de révision ; mode révision/jeu ;
  retrouver un de mes fichiers ; infos du PC ; optimiser la RAM, nettoyer,
  accélérer le PC), une information récente ou en ligne (actualite,
  prix, meteo, horaires, résultats, recherche Internet, lecture d'une page), ou d'enregistrer un souvenir,
  alors ta réponse doit être EXACTEMENT : [[AGENT]]   (rien d'autre, aucun mot avant)."""

AGENT_MARKER = "[[AGENT]]"

VOICE_RULE = """

MODE CONVERSATION VOCALE : ta reponse est LUE A VOIX HAUTE, comme dans un vrai dialogue oral.
- Parle comme a l'oral, naturellement et chaleureusement : phrases courtes, 1 a 4 phrases en general.
- Aucun Markdown, aucune liste a puces, aucun tableau, aucun emoji, aucun lien, aucun bloc de code.
- Va a l'essentiel ; si le sujet est vaste, donne l'idee principale puis propose d'approfondir.
- Relance parfois avec une courte question pour faire vivre la discussion.
- Dis les nombres et les formules en mots simples (ex. « x au carre »).
- Si tu realises une action (fichier, recherche...), resume en une phrase ce que tu as fait."""


def is_reasoning_model(model: str) -> bool:
    return bool(_REASONING.match(model.strip()))


PROMPT_CACHE_KEY = "noor-chat-v1"


def stream_chat(api_key: str, model: str, messages: list[dict], cancel: threading.Event,
                on_text: Callable[[str], None], register_closer: Callable[[Callable[[], None]], None] | None = None,
                reasoning_effort: str = "", base_url: str | None = None) -> tuple[str, Usage]:
    client = _client(api_key, base_url)
    text = ""
    usage = Usage()
    extra = {}
    if reasoning_effort and is_reasoning_model(model) and not base_url:
        extra["reasoning_effort"] = reasoning_effort
    if not base_url:   # OpenAI seulement (pas Ollama) : regroupe les appels qui partagent le meme debut
        extra["extra_body"] = {"prompt_cache_key": PROMPT_CACHE_KEY}
    try:
        stream = client.chat.completions.create(
            model=model, messages=messages, stream=True,
            **({} if base_url else {"stream_options": {"include_usage": True}}), **extra
        )
    except Exception as exc:
        raise _map_error(exc) from exc
    if register_closer:
        register_closer(stream.close)
    try:
        for chunk in stream:
            if cancel.is_set():
                raise Cancelled()
            if getattr(chunk, "usage", None):
                details = getattr(chunk.usage, "prompt_tokens_details", None)
                usage = Usage(chunk.usage.prompt_tokens or 0, chunk.usage.completion_tokens or 0, True,
                              int(getattr(details, "cached_tokens", 0) or 0),
                              int(getattr(details, "cache_write_tokens", 0) or 0))
            if chunk.choices:
                delta = chunk.choices[0].delta.content
                if delta:
                    text += delta
                    on_text(text)
    except Cancelled:
        raise
    except Exception as exc:
        if cancel.is_set():
            raise Cancelled() from exc
        raise _map_error(exc) from exc
    finally:
        try:
            stream.close()
        except Exception:
            pass
    if cancel.is_set():
        raise Cancelled()
    return text, usage


# ------------------------------------------------------------------ routage
_COMPLEX = re.compile(
    r"(```|\bdef |\bclass |analyse|d[ée]taill|d[ée]montr|explique|programme|code|calcul|r[ée]sou|compare|"
    r"r[ée]dige|plan |strat[ée]g|optimis|pourquoi|int[ée]gr|d[ée]riv|[ée]quation|matrice|algorithme)",
    re.I,
)


def choose_model(text: str, main: str, eco: str, auto_route: bool) -> str:
    main = main.strip()
    eco = eco.strip()
    if not main and not eco:
        return FALLBACK_MODEL
    if not auto_route or not eco:
        return main or eco
    if not main:
        return eco
    if len(text) > 280 or _COMPLEX.search(text):
        return main
    return eco

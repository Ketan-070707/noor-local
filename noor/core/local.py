"""Modele local (Ollama) : gratuit, sur le PC.

Deux modeles :
- un generaliste (reglage `local_model`, qwen3.5:4b conseille), charge au demarrage de Noor et garde en memoire
  tant que Noor tourne (`warm`) : plus d'attente de chargement a chaque question ; libere a la fermeture ;
  jamais de reflexion (trop lente sur processeur) ;
- un modele maths FACULTATIF (reglage `local_math_model`, phi4-mini-reasoning conseille) : seulement pour les
  exercices, avec reflexion. Plus lent sans carte graphique. Vide = le generaliste fait aussi les maths,
  avec une consigne d'exercice. Un seul modele en memoire a la fois ;
- consignes FIXES en tete (Ollama les garde en cache) ; l'heure et les souvenirs vont dans la question ;
- 4 coeurs maximum (le PC reste fluide), reponse plafonnee, contexte de 4 096 jetons.
Les demandes qui exigent d'agir ou d'aller en ligne passent a OpenAI (marqueur [[AGENT]]).
"""
from __future__ import annotations

import json
import re
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable

from noor.system import log

_log = log.get("local")

BASE = "http://localhost:11434"
OPENAI_BASE = BASE + "/v1"

# Choix adaptes a un portable sans carte graphique dediee (16 Go de RAM partages) : 4 milliards de
# parametres maximum, quantifies en 4 bits. Les tailles sont celles du telechargement.
SUGGESTED = [("qwen3.5:4b", "recommandé · ~3,4 Go · bon en français"),
             ("gemma3:4b", "~3,3 Go · bon en français"),
             ("qwen3.5:2b", "~2,7 Go · plus léger"),
             ("llama3.2:3b", "~2 Go · très léger, moins bon")]

# Modele maths (facultatif) : il reflechit avant de repondre, donc plus juste mais plus lent sur processeur.
SUGGESTED_MATH = [("phi4-mini-reasoning", "recommandé · ~3,2 Go · raisonne, plus lent"),
                  ("qwen3.5:4b", "même modèle que le généraliste, réflexion activée · 0 Go en plus")]

DEFAULT_CTX = 4096
HISTORY_CHARS = 900           # historique tres court : ce processeur lit ~40 jetons/s (mesure)
HISTORY_TURNS = 3             # la question + le dernier echange
MAX_MEMORIES = 3              # seulement les souvenirs qui partagent des mots avec la question
THREADS = 4                   # sur 8 coeurs : le reste pour Windows et les applis
MAX_ANSWER = 900              # jetons max par reponse (aucune question ne monopolise le PC)
MATH_MAX_ANSWER = 3072        # modele maths : sa reflexion compte dans la limite
KEEP_FOREVER = -1             # garde en memoire tant que Noor tourne

_online = (0.0, True)


def online(timeout: float = 1.5) -> bool:
    """Internet joignable ? (resultat garde 30 s)"""
    global _online
    if time.monotonic() - _online[0] < 30:
        return _online[1]
    ok = True
    try:
        with socket.create_connection(("api.openai.com", 443), timeout=timeout):
            pass
    except OSError:
        ok = False
    _online = (time.monotonic(), ok)
    return ok


def models(timeout: float = 1.0) -> list[str] | None:
    """Modeles installes dans Ollama, ou None si Ollama ne tourne pas."""
    try:
        import httpx  # noqa: PLC0415
        r = httpx.get(BASE + "/api/tags", timeout=timeout)
        r.raise_for_status()
        return [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:
        return None


def _matches(name: str, found: list[str]) -> bool:
    base = name.split(":")[0]
    return name in found or any(m == name or m.split(":")[0] == base and ":" not in name for m in found)


def has_model(name: str) -> bool:
    found = models()
    if not found or not name:
        return False
    return _matches(name, found)


def pull(name: str, on_progress=None) -> None:
    """Telecharge un modele dans Ollama (peut prendre plusieurs minutes)."""
    import httpx  # noqa: PLC0415
    with httpx.stream("POST", BASE + "/api/pull", json={"name": name}, timeout=None) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("error"):
                raise RuntimeError(d["error"])
            if on_progress and d.get("total"):
                on_progress(int(100 * (d.get("completed") or 0) / d["total"]), d.get("status", ""))


# ------------------------------------------------------------------ capacites et memoire
_caps: dict[str, list[str]] = {}


def capabilities(name: str, timeout: float = 3.0) -> list[str]:
    """Capacites declarees par Ollama (completion, thinking, vision, tools...). Gardees en cache."""
    if name in _caps:
        return _caps[name]
    try:
        import httpx  # noqa: PLC0415
        r = httpx.post(BASE + "/api/show", json={"model": name}, timeout=timeout)
        r.raise_for_status()
        caps = [str(c) for c in (r.json().get("capabilities") or [])]
    except Exception:
        return []          # inconnu : on n'envoie aucune option de reflexion (et on reessaiera)
    _caps[name] = caps
    return caps


def loaded(timeout: float = 1.5) -> list[str]:
    """Modeles actuellement charges en memoire par Ollama (comme `ollama ps`)."""
    try:
        import httpx  # noqa: PLC0415
        r = httpx.get(BASE + "/api/ps", timeout=timeout)
        r.raise_for_status()
        return [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:
        return []


def unload(name: str, timeout: float = 5.0) -> bool:
    """Libere tout de suite la RAM occupee par un modele (keep_alive = 0)."""
    try:
        import httpx  # noqa: PLC0415
        r = httpx.post(BASE + "/api/generate", json={"model": name, "keep_alive": 0}, timeout=timeout)
        return r.status_code < 400
    except Exception:
        return False


def keep_only(target: str, managed: set[str]) -> list[str]:
    """Un seul modele de Noor en memoire : decharge ceux de `managed` qui ne sont pas `target`.

    Les modeles charges par d'autres programmes ne sont jamais touches."""
    freed = []
    for m in loaded():
        if not m or _matches(target, [m]):
            continue
        if any(_matches(x, [m]) for x in managed if x):
            if unload(m):
                freed.append(m)
    if freed:
        _log.info("RAM liberee : %s decharge(s) avant %s", ", ".join(freed), target)
    return freed


def keep_alive(cfg) -> int:
    """Le modele reste en memoire tant que Noor tourne (libere a la fermeture par `release`)."""
    return KEEP_FOREVER


def options(cfg) -> dict:
    """Memes options pour le prechargement et les questions (sinon Ollama recharge le modele)."""
    return {"num_ctx": int(cfg.get("local_ctx") or DEFAULT_CTX), "num_thread": THREADS,
            "num_predict": MAX_ANSWER}


# ------------------------------------------------------------------ routage
_MATH = re.compile(
    r"(int[ée]gr(?:al|er|ation)|primitive|d[ée]riv[ée]|d[ée]river|[ée]quation|in[ée]quation|matrice|"
    r"d[ée]terminant|vecteur|valeurs? propres?|diagonalis|tend vers|\blim\b|limite (?:de|en|quand|d'une)|"
    r"suite (?:g[ée]om|arithm|num[ée]r|r[ée]curr|\()|s[ée]rie (?:enti|de fourier|num[ée]r|g[ée]om|harmon)|"
    r"probabilit|esp[ée]rance|variance|[ée]cart[- ]type|loi (?:normale|binomiale|de poisson)|"
    r"d[ée]montre|d[ée]monstration|r[ée]currence|th[ée]or[èe]me|r[ée]sou(?:s|dre)|calcule|calculer|"
    r"factoris|d[ée]veloppe(?:r|ment limit)|simplifie|polyn[ôo]m|logarithm|exponentielle|trigonom|"
    r"nombres? complexes?|module et argument|racine carr|transform[ée]e de (?:laplace|fourier)|laplace|"
    r"[ée]quation diff[ée]rentielle|\bedo\b|fonction de transfert|torseur|moment d'inertie|"
    r"barycentre|produit (?:scalaire|vectoriel)|gradient|divergence|rotationnel|jacobien)",
    re.I,
)
_SYMBOLS = re.compile(r"(\d\s*[-+*/^×÷=]\s*\(?-?\d|[∫∑∏√∂∞≤≥≠πθλΔ]|\\(?:frac|int|sum|sqrt|lim|partial)\b|"
                      r"\b[xyz]\s*(?:\^|²|³)|\bd[xyt]\b|\bf\s*\(\s*x\s*\)|\bf'\s*\()")
# Ces demandes ne sont pas des exercices : actions sur le PC, Internet, code -> generaliste (ou agent)
_NOT_MATH = re.compile(
    r"(fichier|dossier|t[ée]l[ée]charg|\bouvre\b|\blance\b|\bferme\b|\bpc\b|\bram\b|ordinateur|internet|"
    r"en ligne|\bcherche|m[ée]t[ée]o|actualit|\bword\b|\bexcel\b|\bpdf\b|powerpoint|souviens|rappelle-moi|"
    r"python|\bcode\b|script|programme|```|\bdef |\bclass )",
    re.I,
)


def is_math(text: str) -> bool:
    """Exercice de maths / physique ? Dans le doute : non (le generaliste s'en sort tres bien)."""
    t = text or ""
    if _NOT_MATH.search(t):
        return False
    return bool(_MATH.search(t) or _SYMBOLS.search(t))


@dataclass
class Route:
    model: str
    kind: str             # "general" | "math" (consigne d'exercice en plus)
    dedicated: bool = False   # True : modele maths dedie, autorise a reflechir


def pick(cfg, text: str, installed: list[str] | None = None) -> Route | None:
    """Le modele local pour cette question, ou None si aucun n'est configure ET installe.
    Exercice + modele maths installe -> modele maths ; sinon le generaliste (maths comprises)."""
    general = (cfg.get("local_model") or "").strip()
    math = (cfg.get("local_math_model") or "").strip()
    if not general and not math:
        return None
    found = installed if installed is not None else models()
    if not found:
        return None
    has_general = bool(general) and _matches(general, found)
    has_math = bool(math) and _matches(math, found)
    if is_math(text):
        if has_math:
            return Route(math, "math", dedicated=True)
        return Route(general, "math") if has_general else None
    return Route(general, "general") if has_general else None


# ------------------------------------------------------------------ consignes
SYSTEM_PROMPT = """Tu es Noor, l'assistant personnel de Ketan, étudiant ingénieur en aéronautique (IPSA), sous Windows 11.
Réponds en français, naturellement, directement et sans remplissage. Markdown seulement si ça aide.
Tu n'as AUCUN outil : tu ne peux ni agir sur l'ordinateur ni aller sur Internet, et tu ne prétends jamais l'avoir fait.
Si la demande exige d'agir sur l'ordinateur (fichier, dossier, document, application, RAM, réglage), une information
récente ou en ligne (actualité, météo, prix, recherche) ou d'enregistrer un souvenir, réponds EXACTEMENT : [[AGENT]]"""

MATH_HINT = ("Exercice : étapes courtes et numérotées, notations et unités correctes, vérifie ton résultat, "
             "résultat final en **gras**. Formules en LaTeX entre $...$.")


def local_context(store, query: str, extra: str = "") -> str:
    """Contexte LEGER : heure + au plus 3 souvenirs vraiment lies a la question (jamais « les plus recents »)."""
    import re as _re  # noqa: PLC0415

    from noor.core import llm  # noqa: PLC0415
    lines = []
    if _re.search(r"\b(date|heure|jour|aujourd|demain|hier|semaine|mois|ann[ée]e|quand|combien de temps)", query or "", _re.I):
        lines.append(f"Nous sommes {llm.french_now()}.")
    words = {w for w in _re.findall(r"[\w']{4,}", (query or "").lower())}
    if store is not None and words:
        hits = []
        for m in store.memories():
            common = words & {w for w in _re.findall(r"[\w']{4,}", m.text.lower())}
            if common:
                hits.append((len(common), m.text))
        hits.sort(key=lambda h: -h[0])
        for _n, text in hits[:MAX_MEMORIES]:
            lines.append("Souvenir : " + text[:160])
    if extra:
        lines.append(extra.strip())
    return " ".join(lines)


def trim_history(history: list[dict]) -> list[dict]:
    """Garde la fin de la conversation : HISTORY_TURNS messages et HISTORY_CHARS caracteres au plus."""
    kept, total = [], 0
    for m in reversed([m for m in history if m.get("role") in ("user", "assistant")]):
        c = m.get("content") if isinstance(m.get("content"), str) else ""
        if kept and (len(kept) >= HISTORY_TURNS or total + len(c) > HISTORY_CHARS):
            break
        kept.append({"role": m["role"], "content": c[-HISTORY_CHARS:]})
        total += len(c)
    return list(reversed(kept))


def system_prompt(cfg) -> str:
    """Partie FIXE : identique d'une question a l'autre, donc gardee en cache par Ollama."""
    custom = (cfg.get("custom_instructions") or "").strip()
    return SYSTEM_PROMPT + ("\n\nInstructions personnelles de Ketan :\n" + custom if custom else "")


def build_messages(cfg, kind: str, history: list[dict], context: str) -> list[dict]:
    """Consignes fixes, historique, puis la derniere question precedee du contexte variable (heure, souvenirs)."""
    msgs = [{"role": "system", "content": system_prompt(cfg)}]
    turns = [{"role": m["role"], "content": m["content"]} for m in history
             if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    if turns and turns[-1]["role"] == "user":
        extra = [x for x in (context.strip(), MATH_HINT if kind == "math" else "") if x]
        if extra:
            turns[-1] = {"role": "user", "content": "\n".join(f"[{x}]" for x in extra) + "\n\n" + turns[-1]["content"]}
    return msgs + turns


def migrate(cfg) -> None:
    """Une seule fois : applique les reglages du mode local rapide (le modele maths est conserve)."""
    if cfg.get("local_profile_done"):
        return
    cfg.set("local_ctx", DEFAULT_CTX)
    if cfg.get("local_model"):
        cfg.set("local_first", True)
    cfg.set("local_profile_done", True)


def warm(cfg) -> bool:
    """Charge le modele et met les consignes en cache, pour que la 1re question reponde vite."""
    model = (cfg.get("local_model") or "").strip()
    if not model or not has_model(model):
        return False
    keep_only(model, {model, cfg.get("local_math_model") or ""})
    try:
        import httpx  # noqa: PLC0415
        payload = {"model": model, "stream": False, "keep_alive": keep_alive(cfg),
                   "options": dict(options(cfg), num_predict=1),
                   "messages": [{"role": "system", "content": system_prompt(cfg)}, {"role": "user", "content": "ok"}]}
        if "thinking" in capabilities(model):
            payload["think"] = False
        t0 = time.monotonic()
        r = httpx.post(BASE + "/api/chat", json=payload, timeout=180)
        _log.info("Modèle local %s prêt en %.1f s", model, time.monotonic() - t0)
        return r.status_code < 400
    except Exception as exc:
        _log.info("Préchargement du modèle local impossible : %s", exc)
        return False


def release(cfg) -> None:
    """Libere la RAM a la fermeture de Noor."""
    for m in {cfg.get("local_model") or "", cfg.get("local_math_model") or ""}:
        if m:
            unload(m, timeout=1.5)


# ------------------------------------------------------------------ reflexion cachee
_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.S)
_OPEN = "<think>"


def visible_text(raw: str) -> str:
    """Retire la reflexion (<think>...</think>) que certains modeles ecrivent dans la reponse."""
    text = raw
    if "</think>" in text and _OPEN not in text.split("</think>", 1)[0]:
        text = text.split("</think>", 1)[1]          # balise ouvrante ajoutee par le modele de conversation
    text = _THINK.sub("", text)
    for i in range(len(_OPEN) - 1, 0, -1):            # debut de balise en cours d'arrivee
        if text.endswith(_OPEN[:i]):
            text = text[:-i]
            break
    return text.lstrip()


# ------------------------------------------------------------------ appel
_CONNECT_WORDS = ("connect", "refused", "10061", "11434", "connexion", "refus")   # Windows traduit ses erreurs


def is_connect_error(exc) -> bool:
    """Ollama injoignable ? Par le TYPE d'erreur d'abord : le texte de Windows est traduit
    (« Aucune connexion n'a pu être établie... »), donc chercher « connect » ne suffit pas."""
    try:
        import httpx  # noqa: PLC0415
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            return True
    except Exception:
        pass
    if isinstance(exc, (ConnectionRefusedError, ConnectionResetError)):
        return True
    low = str(exc).lower()
    return any(w in low for w in _CONNECT_WORDS)


def _error(exc_or_text, model: str):
    from noor.core.llm import LLMError  # noqa: PLC0415
    msg = str(exc_or_text)
    low = msg.lower()
    if not isinstance(exc_or_text, str) and is_connect_error(exc_or_text) or \
            any(w in low for w in _CONNECT_WORDS):
        return LLMError("Ollama ne répond pas : lance Ollama (menu Démarrer) ou installe-le depuis "
                        "Réglages > Intelligence.", retryable=True)
    if "not found" in low or "pull" in low:
        return LLMError(f"Le modèle local « {model} » n'est pas téléchargé. Réglages > Intelligence > "
                        "Télécharger les modèles.")
    if "memory" in low or "mémoire" in low:
        return LLMError(f"Pas assez de RAM libre pour « {model} ». Ferme quelques applications ou choisis "
                        "un modèle plus léger dans Réglages > Intelligence.")
    return LLMError(f"Erreur du modèle local : {msg[:200]}", retryable=True)


def stream_chat(model: str, messages: list[dict], cancel, on_text: Callable[[str], None],
                register_closer: Callable[[Callable[[], None]], None] | None = None, *,
                think: bool | None = None, num_ctx: int = DEFAULT_CTX, keep_alive_s: int | str = KEEP_FOREVER,
                on_thinking: Callable[[int], None] | None = None, opts: dict | None = None):
    """Reponse en streaming depuis Ollama. Renvoie (texte visible, Usage exact)."""
    import httpx  # noqa: PLC0415

    from noor.core.llm import Cancelled, Usage  # noqa: PLC0415

    payload = {"model": model, "messages": messages, "stream": True, "keep_alive": keep_alive_s,
               "options": dict(opts) if opts else {"num_ctx": int(num_ctx)}}
    if think is not None:
        payload["think"] = think
    raw = ""
    thought = 0
    usage = Usage()
    client = httpx.Client(timeout=httpx.Timeout(600.0, connect=5.0))
    closed = threading.Event()

    def close() -> None:
        closed.set()
        try:
            client.close()
        except Exception:
            pass

    if register_closer:
        register_closer(close)
    try:
        with client.stream("POST", BASE + "/api/chat", json=payload) as r:
            if r.status_code >= 400:
                body = r.read().decode("utf-8", "replace")
                try:
                    body = json.loads(body).get("error", body)
                except ValueError:
                    pass
                raise _error(body, model)
            for line in r.iter_lines():
                if cancel.is_set():
                    raise Cancelled()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("error"):
                    raise _error(d["error"], model)
                msg = d.get("message") or {}
                if msg.get("thinking"):
                    thought += len(msg["thinking"])
                    if on_thinking:
                        on_thinking(thought)
                if msg.get("content"):
                    raw += msg["content"]
                    shown = visible_text(raw)
                    if shown:
                        on_text(shown)
                    elif on_thinking and "<think>" in raw:
                        on_thinking(len(raw))
                if d.get("done"):
                    usage = Usage(int(d.get("prompt_eval_count") or 0), int(d.get("eval_count") or 0), True)
                    break
    except Cancelled:
        raise
    except Exception as exc:
        if cancel.is_set() or closed.is_set():
            raise Cancelled() from exc
        from noor.core.llm import LLMError  # noqa: PLC0415
        if isinstance(exc, LLMError):
            raise
        raise _error(exc, model) from exc
    finally:
        close()
    if cancel.is_set():
        raise Cancelled()
    return visible_text(raw).strip(), usage

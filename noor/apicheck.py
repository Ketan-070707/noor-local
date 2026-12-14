"""Verification REELLE des pannes de l'API, sur ton PC (jamais lancee par l'installateur).

Lancer : Verifier_API_NOOR.bat  (ou  python -m noor.apicheck)

Cinq essais, sans couper ton Wi-Fi :
  1. ta vraie cle : liste des modeles (gratuit) + une reponse d'un mot (moins d'un dixieme de centime,
     compte dans le budget de Noor) ;
  2. une fausse cle : OpenAI doit la refuser et Noor doit dire « Cle API invalide » ;
  3. un serveur injoignable : Noor doit dire « Pas de connexion » rapidement, sans bloquer ;
  4. la mise en cache : deux appels avec les vraies consignes de Noor, le 2e doit etre relu depuis le cache ;
  5. les outils charges a la demande (tool_search) : OpenAI les accepte-t-il avec ton modele ?
  Essais 4 et 5 : environ un demi-centime au total, compte dans le budget.

Code de sortie 0 = tout est bon, 1 = au moins un echec. Rapport : %APPDATA%\\NOOR\\verif_api.txt
La cle n'est jamais affichee ni ecrite.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from noor.system import log, paths

FAKE_KEY = "sk-noor-test-cle-volontairement-invalide-0000000000"
REFUSED_URL = "http://127.0.0.1:9/v1"          # port ferme : refus immediat (Wi-Fi coupe, DNS en panne)
BLACKHOLE_URL = "http://10.255.255.1:81/v1"     # adresse qui ne repond jamais (reseau bloque, portail Wi-Fi)
CHEAP_MODELS = ("gpt-5.4-nano", "gpt-5-nano", "gpt-4.1-nano", "gpt-4o-mini", "gpt-5.4-mini")


def _pick_model(available: list[str], cfg) -> str:
    """Le modele le moins cher accessible (le test doit couter presque rien)."""
    for m in CHEAP_MODELS:
        if m in available:
            return m
    for m in (cfg.get("model_eco"), cfg.get("model_main")):
        if m and m in available:
            return m
    return available[0] if available else ""


def run() -> int:
    from noor.core import credentials, llm  # noqa: PLC0415
    from noor.core.costs import Pricing  # noqa: PLC0415
    from noor.system.config import Config  # noqa: PLC0415

    paths.ensure_dirs()
    log.setup()
    lines: list[str] = []
    failures = 0

    def report(status: str, label: str, detail: str = "") -> None:
        nonlocal failures
        if status == "ECHEC":
            failures += 1
        line = f"[{status}] {label}" + (f" - {detail}" if detail else "")
        lines.append(line)
        print(line, flush=True)

    print(f"Verification de l'API - {datetime.now():%Y-%m-%d %H:%M}\n", flush=True)
    lines.append(f"Verification de l'API - {datetime.now():%Y-%m-%d %H:%M}")
    cfg = Config(paths.config_file())

    # 1. vraie cle -------------------------------------------------------------
    key = credentials.get_api_key()
    models: list[str] = []
    if not key:
        report("SAUTE", "1. Vraie cle", "aucune cle enregistree (Reglages > Intelligence)")
    else:
        try:
            models = llm.list_models(key)
            report("OK", "1a. Vraie cle acceptee", f"{credentials.masked(key)}, {len(models)} modeles accessibles")
            model = _pick_model(models, cfg)
            t0 = time.monotonic()
            text, usage = llm.stream_chat(key, model, [{"role": "user", "content": "Reponds uniquement : OK"}],
                                          threading.Event(), lambda t: None)
            dt = time.monotonic() - t0
            pricing = Pricing(paths.asset("pricing.json"))
            cost, known = pricing.cost_usd(model, usage.input_tokens, usage.output_tokens)
            _record(model, usage, cost, known)
            report("OK" if text.strip() else "ECHEC", "1b. Vraie reponse",
                   f"{model} en {dt:.1f} s, reponse « {text.strip()[:30]} », cout ~{cost * 100:.4f} centime(s) $"
                   + ("" if known else " (prix absent de pricing.json : compte au plus cher)"))
        except llm.LLMError as exc:
            report("ECHEC", "1. Vraie cle", exc.user_message)
        except Exception as exc:
            report("ECHEC", "1. Vraie cle", f"erreur inattendue {type(exc).__name__}: {exc}")

    # 2. fausse cle ------------------------------------------------------------
    try:
        llm.list_models(FAKE_KEY)
        report("ECHEC", "2. Fausse cle", "OpenAI l'a acceptee ?!")
    except llm.LLMError as exc:
        if "Clé API invalide" in exc.user_message:
            report("OK", "2. Fausse cle refusee", f"message affiche : « {exc.user_message} »")
        elif "connexion" in exc.user_message.lower():
            report("SAUTE", "2. Fausse cle", "pas d'Internet : impossible de joindre OpenAI")
        else:
            report("ECHEC", "2. Fausse cle", f"message inattendu : « {exc.user_message} »")
    except Exception as exc:
        report("ECHEC", "2. Fausse cle", f"plantage {type(exc).__name__}: {exc}")

    # 3. coupure Internet (simulee) -------------------------------------------------
    for label, url, max_s in (("3a. Serveur qui refuse (Wi-Fi coupe)", REFUSED_URL, 5.0),
                              ("3b. Reseau qui ne repond pas", BLACKHOLE_URL, llm.CONNECT_TIMEOUT_S + 8)):
        t0 = time.monotonic()
        try:
            llm.stream_chat("sk-test", "gpt-5.4-mini", [{"role": "user", "content": "test"}],
                            threading.Event(), lambda t: None, base_url=url)
            report("ECHEC", label, "aucune erreur ?!")
        except llm.LLMError as exc:
            dt = time.monotonic() - t0
            ok = "connexion" in exc.user_message.lower() and dt <= max_s
            report("OK" if ok else "ECHEC", label,
                   f"« {exc.user_message} » apres {dt:.1f} s (maximum attendu {max_s:.0f} s)")
        except Exception as exc:
            report("ECHEC", label, f"plantage {type(exc).__name__}: {exc}")

    if key:
        _cache_and_tool_search(key, cfg, models, report)

    lines.append("")
    lines.append("Tout est bon." if failures == 0 else f"{failures} echec(s).")
    print("\n" + lines[-1], flush=True)
    try:
        (paths.data_dir() / "verif_api.txt").write_text("\n".join(lines), encoding="utf-8")
    except Exception as exc:
        print(f"(rapport non enregistre : {exc})")
    return 0 if failures == 0 else 1


def _responses_usage(resp):
    from noor.core import llm  # noqa: PLC0415
    u = getattr(resp, "usage", None)
    d = getattr(u, "input_tokens_details", None)
    return llm.Usage(int(getattr(u, "input_tokens", 0) or 0), int(getattr(u, "output_tokens", 0) or 0), True,
                     int(getattr(d, "cached_tokens", 0) or 0), int(getattr(d, "cache_write_tokens", 0) or 0))


def _cache_and_tool_search(key: str, cfg, models: list[str], report) -> None:
    """Essais 4 et 5 : les vraies consignes et les vrais outils de Noor, sur le modele le moins cher."""
    from pathlib import Path  # noqa: PLC0415

    from noor.core import agent, llm  # noqa: PLC0415
    from noor.core.costs import Pricing  # noqa: PLC0415
    from noor.tools import ALL_TOOLS  # noqa: PLC0415

    pricing = Pricing(paths.asset("pricing.json"))
    candidates = [m for m in CHEAP_MODELS if m in models and agent.supports_tool_search(m)]
    model = candidates[0] if candidates else _pick_model(models, cfg)
    if not model:
        report("SAUTE", "4-5. Cache et outils a la demande", "aucun modele accessible")
        return
    out = Path(cfg.get("output_dir") or agent.default_output_dir())
    allowed = [Path(p) for p in (cfg.get("allowed_folders") or agent.default_allowed_folders())]
    static = agent.build_static_prompt(cfg, out, allowed)
    tools = [t.schema() for t in ALL_TOOLS]
    question = [{"role": "user", "content": "Reponds uniquement : OK"}]

    def call(tool_list):
        client = llm._client(key)
        resp = client.responses.create(model=model, input=[{"role": "developer", "content": static}] + question,
                                       tools=tool_list, extra_body={"prompt_cache_key": agent.PROMPT_CACHE_KEY})
        u = _responses_usage(resp)
        cost, known = pricing.cost_usd(model, u.input_tokens, u.output_tokens, u.cached_tokens,
                                       u.cache_write_tokens)
        _record(model, u, cost, known, u.cached_tokens)
        return u

    # 4. cache
    full_tokens = 0
    try:
        full_tokens = call(tools).input_tokens
        time.sleep(1.0)
        u = call(tools)
        pct = 100 * u.cached_tokens / u.input_tokens if u.input_tokens else 0
        if u.cached_tokens:
            report("OK", "4. Mise en cache", f"{model} : 2e appel, {u.cached_tokens}/{u.input_tokens} tokens relus "
                                              f"depuis le cache ({pct:.0f} %, factures ~10 %)")
        else:
            report("INFO", "4. Mise en cache", f"{model} : pas de cache sur cet essai ({u.input_tokens} tokens). "
                                                "OpenAI ne le garantit pas ; relance dans une minute pour comparer.")
    except Exception as exc:
        msg = getattr(exc, "user_message", "") or f"{type(exc).__name__}: {exc}"
        report("ECHEC", "4. Mise en cache", msg[:200])

    # 5. outils a la demande
    if not agent.supports_tool_search(model):
        report("SAUTE", "5. Outils a la demande", f"{model} ne le permet pas (gpt-5.4 et suivants seulement)")
        return
    deferred = [dict(t, defer_loading=True) if t["name"] in agent.DEFERRED_TOOLS else t for t in tools]
    try:
        u = call(deferred + [{"type": "tool_search"}])
        gain = f"{u.input_tokens} tokens au lieu de {full_tokens}" if full_tokens else f"{u.input_tokens} tokens"
        report("OK", "5. Outils a la demande acceptes",
               f"{gain} : tu peux activer Reglages > Agent > « Outils charges a la demande »")
    except Exception as exc:
        msg = getattr(exc, "user_message", "") or f"{type(exc).__name__}: {exc}"
        report("INFO", "5. Outils a la demande refuses", f"laisse l'option coupee ({msg[:150]})")


def _record(model: str, usage, cost: float, known: bool, cached: int = 0) -> None:
    """Le petit essai est inscrit dans les depenses, comme tout le reste."""
    try:
        from noor.core.store import Store  # noqa: PLC0415
        store = Store(paths.db_file())
        try:
            store.add_usage(model, usage.input_tokens, usage.output_tokens, cost, known, None, cached)
        finally:
            store.close()
    except Exception as exc:  # Noor ouvert en meme temps, base occupee... : sans gravite
        print(f"(cout de l'essai non inscrit : {exc})")


if __name__ == "__main__":
    raise SystemExit(run())

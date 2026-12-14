"""Mesure de la RAM : qui consomme vraiment, NOOR lui-meme ou un modele d'IA local ?

Lancer : Mesure_RAM_NOOR.bat  (ou  python -m noor.ramcheck)
Lecture seule : ne change rien, n'appelle pas OpenAI, ne coute rien.
Rapport : %APPDATA%\\NOOR\\ram.txt (aucune donnee sensible : ni cle, ni conversation).

Rappel : l'IA principale (OpenAI) tourne dans le cloud et ne prend PAS de RAM sur le PC.
Ce qui peut en prendre : NOOR (Python + Qt), le mot d'eveil « Hey Noor » (Vosk, charge dans NOOR),
et surtout un modele local Ollama (mode hors ligne), qui vit dans un processus a part.
"""
from __future__ import annotations

from datetime import datetime

OLLAMA_PS = "http://localhost:11434/api/ps"
NOOR_MARKERS = ("noor_launcher.pyw", "-m noor", "noor\\app.py", "noor/app.py")
OLLAMA_NAMES = ("ollama", "llama-server", "ollama_llama_server")


def classify(name: str, cmdline: list[str]) -> str | None:
    """'noor', 'ollama' ou None. Logique pure (testee)."""
    n = (name or "").lower()
    cmd = " ".join(cmdline or []).lower()
    if any(m in cmd for m in NOOR_MARKERS) and "ramcheck" not in cmd and "apicheck" not in cmd:
        return "noor"
    if any(n.startswith(o) for o in OLLAMA_NAMES):
        return "ollama"
    return None


def _mb(b: float) -> str:
    return f"{b / 2**20:,.0f} Mo".replace(",", " ")


def _ollama_loaded(timeout: float = 1.5) -> list[dict] | None:
    """Modeles charges en memoire par Ollama (comme `ollama ps`), ou None si Ollama ne repond pas."""
    try:
        import httpx  # noqa: PLC0415
        r = httpx.get(OLLAMA_PS, timeout=timeout)
        r.raise_for_status()
        return r.json().get("models", [])
    except Exception:
        return None


def run() -> int:
    import psutil  # noqa: PLC0415

    from noor.system import paths  # noqa: PLC0415
    from noor.system.config import Config  # noqa: PLC0415

    lines: list[str] = []

    def out(s: str = "") -> None:
        lines.append(s)
        print(s, flush=True)

    vm = psutil.virtual_memory()
    out(f"Mesure RAM - {datetime.now():%Y-%m-%d %H:%M}")
    out(f"PC : {_mb(vm.used)} utilises sur {_mb(vm.total)} ({vm.percent:.0f} %)")
    out()

    groups: dict[str, list] = {"noor": [], "ollama": []}
    for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
        try:
            kind = classify(p.info["name"], p.info["cmdline"] or [])
            if kind:
                groups[kind].append(p)
        except Exception:
            continue

    total = {}
    for kind, label in (("noor", "NOOR (Python + Qt)"), ("ollama", "Ollama (IA locale)")):
        procs = groups[kind]
        rss = sum((p.info["memory_info"].rss if p.info["memory_info"] else 0) for p in procs)
        total[kind] = rss
        out(f"{label} : {_mb(rss)}" + ("" if procs else "  (ne tourne pas)"))

    loaded = _ollama_loaded()
    if loaded:
        for m in loaded:
            out(f"   modele charge : {m.get('name', '?')}, {_mb(m.get('size', 0))}, "
                f"dechargement prevu : {m.get('expires_at', '?')[:19]}")
    elif loaded == []:
        out("   aucun modele charge en ce moment")

    out()
    try:
        cfg = Config(paths.config_file())
        out("Reglages qui jouent sur la RAM :")
        out(f"   modele local (Ollama)     : {cfg.get('local_model') or 'aucun'}")
        out(f"   local d'abord             : {'oui' if cfg.get('local_first') else 'non'}")
        out(f"   « Hey Noor » (Vosk)       : {'oui' if cfg.get('wake_word') else 'non'}")
        out(f"   economie de memoire       : {'oui' if cfg.get('low_memory') else 'non'}")
    except Exception as exc:
        out(f"(reglages illisibles : {type(exc).__name__})")

    out()
    big = max(total, key=total.get) if any(total.values()) else None
    if big == "ollama" and total["ollama"] > total["noor"]:
        out("VERDICT : c'est le modele local Ollama qui prend la RAM, pas NOOR.")
    elif big == "noor":
        out("VERDICT : c'est NOOR lui-meme." + (" Normal sous 400 Mo (Qt)." if total["noor"] < 400 * 2**20 else ""))
    else:
        out("VERDICT : ni NOOR ni Ollama ne tournent. Lance NOOR, utilise-le, puis relance cette mesure.")

    try:
        (paths.data_dir() / "ram.txt").write_text("\n".join(lines), encoding="utf-8")
    except Exception as exc:
        print(f"(rapport non enregistre : {exc})")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())

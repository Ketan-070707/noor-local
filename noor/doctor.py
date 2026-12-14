"""Diagnostic de NOOR : verifie chaque composant et ecrit un rapport sans donnee sensible.

Lancer : Diagnostic_NOOR.bat  (ou  python -m noor.doctor)
Code de sortie 0 = tout est bon, 1 = au moins un probleme bloquant.
"""
from __future__ import annotations

import importlib
import platform
import sys
from datetime import datetime

from noor.system import paths

REQUIRED = [("PySide6", "interface"), ("openai", "IA"), ("keyring", "cle API securisee"),
            ("psutil", "informations systeme"), ("httpx", "Internet"), ("websockets", "conversation vocale naturelle"), ("docx", "documents Word"),
            ("openpyxl", "tableaux Excel"), ("pptx", "presentations PowerPoint"), ("pypdf", "lecture de PDF"),
            ("reportlab", "creation de PDF"), ("PySide6.QtMultimedia", "voix")]


OPTIONAL = [("vosk", "option Hey Noor")]


def run() -> int:
    lines: list[str] = []
    blocking = 0

    def check(ok: bool, label: str, detail: str = "", block: bool = True) -> None:
        nonlocal blocking
        mark = "OK " if ok else ("ERREUR" if block else "ATTENTION")
        lines.append(f"[{mark}] {label}" + (f" - {detail}" if detail else ""))
        if not ok and block:
            blocking += 1

    lines.append(f"Diagnostic NOOR - {datetime.now():%Y-%m-%d %H:%M}")
    lines.append(f"Python {sys.version.split()[0]} ({sys.executable})")
    lines.append(f"Systeme : {platform.platform()}")
    lines.append("")

    check(sys.version_info >= (3, 10), "Version de Python >= 3.10", sys.version.split()[0])
    for mod, role in REQUIRED:
        try:
            m = importlib.import_module(mod)
            check(True, f"Module {mod} ({role})", getattr(m, "__version__", ""))
        except Exception as exc:
            check(False, f"Module {mod} ({role})", f"{type(exc).__name__}: {exc}")
    for mod, role in OPTIONAL:   # facultatif : l'absence desactive seulement l'option
        try:
            m = importlib.import_module(mod)
            check(True, f"Module {mod} ({role})", getattr(m, "__version__", ""))
        except Exception:
            check(False, f"Module {mod} ({role})", "absent : seule cette option est indisponible", block=False)

    for name in ("noor_logo.png", "noor_face.png", "chat_background.jpg", "noor.ico", "pricing.json"):
        check(paths.asset(name).exists(), f"Ressource {name}")

    try:
        paths.ensure_dirs()
        probe = paths.data_dir() / ".ecriture_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        check(True, "Dossier de donnees accessible en ecriture", str(paths.data_dir()))
    except Exception as exc:
        check(False, "Dossier de donnees accessible en ecriture", str(exc))

    try:
        from noor.core.store import Store
        s = Store(paths.db_file())
        check(s.integrity_ok(), "Base de donnees (integrite SQLite)")
        n = len(s.conversations())
        s.close()
        lines.append(f"      {n} conversation(s) enregistree(s)")
    except Exception as exc:
        check(False, "Base de donnees", str(exc))

    try:
        from noor.core import credentials
        key = credentials.get_api_key()
        check(bool(key), "Cle API presente dans le Gestionnaire d'identifiants",
              "presente" if key else "absente : ajoute-la dans Reglages", block=False)
    except Exception as exc:
        check(False, "Acces au Gestionnaire d'identifiants", str(exc))

    try:
        from noor.core.agent import default_output_dir
        from noor.system.config import Config
        cfg = Config(paths.config_file())
        check(True, "Fichier de reglages lisible")
        out = paths.Path(cfg.get("output_dir") or default_output_dir())
        out.mkdir(parents=True, exist_ok=True)
        check(True, "Dossier des resultats de Noor", str(out))
        from noor.tools import ALL_TOOLS
        check(len(ALL_TOOLS) > 0, f"Outils de l'agent charges ({len(ALL_TOOLS)})")
    except Exception as exc:
        check(False, "Fichier de reglages", str(exc))

    try:   # modeles locaux : facultatifs
        from noor.core import local
        found = local.models()
        if found is None:
            check(False, "Ollama (modèles locaux)", "non installé ou arrêté : seule cette option est indisponible",
                  block=False)
        else:
            check(True, "Ollama (modèles locaux)", ", ".join(found) or "aucun modèle téléchargé")
            for key, label in (("local_model", "généraliste"), ("local_math_model", "maths")):
                name = cfg.get(key) or ""
                if name:
                    check(local._matches(name, found), f"Modèle local {label} {name}",
                          "" if local._matches(name, found) else "absent : Réglages > Intelligence > Télécharger",
                          block=False)
    except Exception as exc:
        check(False, "Ollama (modèles locaux)", str(exc), block=False)

    if sys.platform == "win32":
        try:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance() or QApplication(sys.argv)
            from noor.system import winapi
            hk = winapi.HotkeyManager()
            app.installNativeEventFilter(hk)
            for combo in ("Ctrl+Alt+N", "Ctrl+Alt+Q"):
                ok, why = hk.register(combo, lambda: None)
                check(ok, f"Raccourci {combo} disponible", why or "(si Noor est deja ouvert, c'est normal)",
                      block=False)
            hk.unregister_all()
        except Exception as exc:
            check(False, "Test des raccourcis", str(exc), block=False)

    lines.append("")
    lines.append("RESULTAT : " + ("tout est bon." if blocking == 0 else f"{blocking} probleme(s) bloquant(s)."))
    report = "\n".join(lines)
    print(report)
    try:
        (paths.data_dir() / "diagnostic.txt").write_text(report, encoding="utf-8")
    except Exception as exc:
        print(f"ATTENTION : rapport non enregistré ({type(exc).__name__}: {exc})")
    return 0 if blocking == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run())

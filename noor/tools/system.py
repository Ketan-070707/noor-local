"""Outils système : exécuter du Python, ouvrir un fichier ou une application, infos du PC, mémoire."""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from noor.tools.base import APPS, MEMORY, READ, SCRIPTS, Tool, ToolContext, ToolError, clip, obj

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

APP_ALIASES = {
    "word": "winword.exe", "excel": "excel.exe", "powerpoint": "powerpnt.exe", "outlook": "outlook.exe",
    "onenote": "onenote.exe", "bloc-notes": "notepad.exe", "notepad": "notepad.exe", "calculatrice": "calc.exe",
    "explorateur": "explorer.exe", "paint": "mspaint.exe", "terminal": "wt.exe", "invite de commandes": "cmd.exe",
    "vscode": "code", "visual studio code": "code", "edge": "msedge.exe", "chrome": "chrome.exe",
    "firefox": "firefox.exe", "gestionnaire des tâches": "taskmgr.exe", "paramètres": "ms-settings:",
}


class RunPython(Tool):
    name = "run_python"
    category = SCRIPTS
    description = ("Execute un script Python dans un processus separe (dossier de travail = dossier de sortie de Noor). "
                   "Disponibles : python-docx, openpyxl, python-pptx, pypdf, reportlab, psutil, httpx et la "
                   "bibliotheque standard. Utilise print() pour renvoyer des résultats. Delai max : timeout secondes.")
    parameters = obj({
        "code": {"type": "string"},
        "timeout": {"type": "integer", "description": "Secondes, défaut 60, max 600"},
    }, ["code"])

    def summary(self, a):
        first = next((ln.strip() for ln in a.get("code", "").splitlines() if ln.strip() and not ln.startswith("#")), "")
        return f"Exécution de Python : {first[:60]}"

    def run(self, ctx: ToolContext, code: str, timeout: int = 60) -> str:
        timeout = max(5, min(600, int(timeout or 60)))
        work = ctx.output_dir
        work.mkdir(parents=True, exist_ok=True)
        before = {p: p.stat().st_mtime for p in work.rglob("*") if p.is_file()}
        fd, script = tempfile.mkstemp(suffix=".py", prefix="noor_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(code)
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        proc = subprocess.Popen([ctx.python_exe or sys.executable, script], cwd=str(work), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env, creationflags=NO_WINDOW)
        start = time.monotonic()
        try:
            while True:
                try:
                    # communicate lit les sorties en continu : pas de blocage si le script affiche beaucoup
                    out, err = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    reason = ("Script arrêté (Stop)." if ctx.cancel.is_set() else
                              f"Script arrêté : delai de {timeout} s depasse."
                              if time.monotonic() - start > timeout else "")
                    if reason:
                        proc.kill()
                        proc.communicate()
                        raise ToolError(reason) from None
        finally:
            try:
                os.unlink(script)
            except OSError:
                pass
        new_files = [p for p in work.rglob("*") if p.is_file() and before.get(p) != p.stat().st_mtime]
        for p in new_files:
            ctx.produced_file(p)
        res = f"Code de sortie : {proc.returncode}\n"
        if out:
            res += "--- sortie ---\n" + out.decode("utf-8", "replace")
        if err:
            res += "\n--- erreurs ---\n" + err.decode("utf-8", "replace")
        if new_files:
            res += "\n--- fichiers créés/modifies ---\n" + "\n".join(str(p) for p in new_files[:30])
        return clip(res, 12_000)


class OpenPath(Tool):
    name = "open_path"
    category = APPS
    description = ("Ouvre un fichier ou un dossier avec son application par défaut (passe au premier plan). "
                   "A utiliser seulement si l'utilisateur veut voir le résultat tout de suite.")
    parameters = obj({"path": {"type": "string"}}, ["path"])

    def summary(self, a):
        return f"Ouverture de {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str) -> str:
        p = ctx.readable(path)
        if p.suffix.lower() in (".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".js", ".scr", ".lnk") and not ctx.ask(
                APPS, f"Exécuter le programme {p} ?"):
            raise ToolError("Exécution refusée par l'utilisateur.")
        if sys.platform != "win32":
            raise ToolError("Disponible uniquement sous Windows.")
        os.startfile(str(p))  # noqa: S606
        return f"Ouvert : {p}"


def _start_menu_shortcuts() -> list[Path]:
    roots = [Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
             Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "Microsoft/Windows/Start Menu/Programs"]
    out = []
    for r in roots:
        if r.exists():
            out += list(r.rglob("*.lnk"))
    return out


class LaunchApp(Tool):
    name = "launch_app"
    category = APPS
    description = ("Lance une application installee par son nom (ex. Word, Excel, CATIA, Spotify, VS Code). "
                   "Cherche dans le menu Démarrer si le nom n'est pas connu.")
    parameters = obj({"name": {"type": "string"}}, ["name"])

    def summary(self, a):
        return f"Lancement de {a.get('name', '')}"

    def run(self, ctx: ToolContext, name: str) -> str:
        if sys.platform != "win32":
            raise ToolError("Disponible uniquement sous Windows.")
        key = name.lower().strip()
        target = APP_ALIASES.get(key)
        if not target:
            words = key.split()
            matches = [s for s in _start_menu_shortcuts() if all(w in s.stem.lower() for w in words)
                       and "uninstall" not in s.stem.lower() and "desinstall" not in s.stem.lower()]
            if not matches:
                raise ToolError(f"Application introuvable dans le menu Démarrer : {name}")
            matches.sort(key=lambda s: len(s.stem))
            target = str(matches[0])
        try:
            os.startfile(target)  # noqa: S606
        except OSError as exc:
            raise ToolError(f"Lancement impossible ({target}) : {exc}") from exc
        return f"Application lancée : {name} ({Path(target).stem})"


class SystemInfo(Tool):
    name = "system_info"
    category = READ
    description = ("Informations reelles du PC : processeur, charge, RAM, disques, batterie, reseau, "
                   "Windows, temps depuis le démarrage, processus les plus gourmands.")
    parameters = obj({})

    def summary(self, a):
        return "Lecture des informations du PC"

    def run(self, ctx: ToolContext) -> str:
        import psutil  # noqa: PLC0415

        lines = [f"Système : {platform.platform()}", f"Processeur : {platform.processor() or 'inconnu'}"]
        lines.append(f"Coeurs : {psutil.cpu_count(logical=False)} physiques / {psutil.cpu_count()} logiques")
        lines.append(f"Charge CPU : {psutil.cpu_percent(interval=0.5):.0f} %")
        f = psutil.cpu_freq()
        if f:
            lines.append(f"Fréquence : {f.current:.0f} MHz (max {f.max:.0f})")
        vm = psutil.virtual_memory()
        lines.append(f"RAM : {vm.used / 2**30:.1f} / {vm.total / 2**30:.1f} Go utilises ({vm.percent:.0f} %), "
                     f"{vm.available / 2**30:.1f} Go disponibles")
        for part in psutil.disk_partitions(all=False):
            try:
                du = psutil.disk_usage(part.mountpoint)
                lines.append(f"Disque {part.mountpoint} : {du.free / 2**30:.0f} Go libres sur {du.total / 2**30:.0f} Go")
            except OSError:
                pass
        bat = psutil.sensors_battery()
        if bat:
            left = "" if bat.secsleft in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) else \
                f", environ {timedelta(seconds=bat.secsleft)} restantes"
            lines.append(f"Batterie : {bat.percent:.0f} % ({'en charge' if bat.power_plugged else 'sur batterie'}{left})")
        else:
            lines.append("Batterie : information non disponible")
        lines.append(f"Demarre depuis : {datetime.now() - datetime.fromtimestamp(psutil.boot_time())}".split(".")[0])
        procs = []
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                procs.append((p.info["memory_info"].rss, p.info["name"]))
            except Exception:
                continue
        procs.sort(reverse=True)
        lines.append("Processus les plus gourmands en RAM :")
        lines += [f"  {n} : {m / 2**20:.0f} Mo" for m, n in procs[:8]]
        lines.append("Temperature CPU : non disponible via Windows sans pilote dedie.")
        return "\n".join(lines)


class Remember(Tool):
    name = "remember"
    category = MEMORY
    description = ("Enregistre un souvenir durable sur l'utilisateur (préférence, etude, projet, dossier important, "
                   "méthode qui a marche). Une phrase courte et factuelle. Jamais de mot de passe ni de donnee bancaire.")
    parameters = obj({"fact": {"type": "string"}}, ["fact"])

    def summary(self, a):
        return "Mémorisation : " + a.get("fact", "")[:60]

    def run(self, ctx: ToolContext, fact: str) -> str:
        if ctx.store is None:
            raise ToolError("Mémoire indisponible.")
        fact = fact.strip()
        if len(fact) < 4:
            raise ToolError("Souvenir trop court.")
        for m in ctx.store.memories():
            if m.text.lower() == fact.lower():
                return f"Déjà mémorisé (#{m.id})."
        mid = ctx.store.add_memory(fact, source="agent")
        return f"Souvenir #{mid} enregistre."


class Forget(Tool):
    name = "forget"
    category = MEMORY
    description = "Supprime un souvenir par son numéro (#id indique dans la liste des souvenirs)."
    parameters = obj({"memory_id": {"type": "integer"}}, ["memory_id"])

    def summary(self, a):
        return f"Oubli du souvenir #{a.get('memory_id')}"

    def run(self, ctx: ToolContext, memory_id: int) -> str:
        if ctx.store is None or not ctx.store.delete_memory(int(memory_id)):
            raise ToolError("Souvenir introuvable.")
        return f"Souvenir #{memory_id} supprimé."


TOOLS = [RunPython(), OpenPath(), LaunchApp(), SystemInfo(), Remember(), Forget()]

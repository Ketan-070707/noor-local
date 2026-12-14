"""Outils d'optimisation du PC : etat de sante, liberer la RAM, fermer des applications, fichiers temporaires,
applications au demarrage, mode d'alimentation.

Tout est reel (psutil + API Windows) et mesure avant/apres : Noor annonce ce qui a vraiment ete gagne.
Garde-fous :
- jamais de processus systeme, ni Noor lui-meme, ni Python (scripts d'etudes de Ketan) ;
- fermer une application = lui demander poliment de se fermer (comme la croix) : si un document n'est pas
  enregistre, c'est l'application elle-meme qui propose d'enregistrer. Forcer la fermeture demande confirmation ;
- suppression definitive des fichiers temporaires et changements durables (demarrage) : confirmation.
"""
from __future__ import annotations

import logging

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from noor.tools.base import OPTIMIZE, READ, Tool, ToolContext, ToolError, clip, obj

IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

# Processus jamais touches (minuscules, sans .exe)
PROTECTED = {
    "system", "registry", "idle", "smss", "csrss", "wininit", "winlogon", "services", "lsass", "lsaiso", "svchost",
    "dwm", "explorer", "fontdrvhost", "sihost", "ctfmon", "taskhostw", "runtimebroker", "startmenuexperiencehost",
    "shellexperiencehost", "searchhost", "searchapp", "searchindexer", "textinputhost", "audiodg", "spoolsv",
    "msmpeng", "nissrv", "securityhealthservice", "securityhealthsystray", "memory compression", "conhost",
    "dllhost", "wudfhost", "lockapp", "applicationframehost", "systemsettings", "taskmgr", "mpdefendercoreservice",
    "python", "pythonw", "py", "pyw", "noor",
}

# Nom affiche -> executable, pour comprendre « ferme Chrome »
FRIENDLY = {
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge", "firefox": "firefox",
    "opera": "opera", "opera gx": "opera", "brave": "brave", "discord": "discord", "spotify": "spotify",
    "teams": "ms-teams", "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "outlook": "olk",
    "steam": "steam", "epic": "epicgameslauncher", "vscode": "code", "vs code": "code", "visual studio code": "code",
    "roblox studio": "robloxstudiobeta", "roblox": "robloxplayerbeta", "blender": "blender", "whatsapp": "whatsapp",
    "onedrive": "onedrive", "catia": "cnext", "matlab": "matlab", "obs": "obs64", "notion": "notion",
}


def _stem(name: str) -> str:
    n = (name or "").lower()
    return n[:-4] if n.endswith(".exe") else n


def _gb(n: float) -> str:
    return f"{n / 2**30:.1f} Go"


def _mb(n: float) -> str:
    return f"{n / 2**20:.0f} Mo"


def _own_tree() -> set[int]:
    """PID de Noor et de ses parents/enfants : jamais fermes."""
    import psutil  # noqa: PLC0415
    me = psutil.Process()
    pids = {me.pid}
    try:
        pids |= {p.pid for p in me.parents()}
        pids |= {p.pid for p in me.children(recursive=True)}
    except Exception:
        pass
    return pids


def is_protected(name: str) -> bool:
    s = _stem(name)
    return s in PROTECTED or s.startswith("python")


# ------------------------------------------------------------------ Windows
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _psapi = ctypes.windll.psapi
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _psapi.EmptyWorkingSet.argtypes = (wintypes.HANDLE,)

    def visible_windows() -> dict[int, list[int]]:
        """pid -> fenetres visibles avec titre (= applications que Ketan voit)."""
        out: dict[int, list[int]] = {}

        def cb(hwnd, _):
            if _user32.IsWindowVisible(hwnd) and _user32.GetWindowTextLengthW(hwnd) > 0 \
                    and not _user32.GetWindow(hwnd, 4):  # GW_OWNER : fenetres principales seulement
                pid = wintypes.DWORD()
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.setdefault(pid.value, []).append(hwnd)
            return True

        _user32.EnumWindows(_WNDENUMPROC(cb), 0)
        return out

    def foreground_pid() -> int:
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), ctypes.byref(pid))
        return pid.value

    def post_close(hwnd: int) -> None:
        _user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE : comme un clic sur la croix

    def empty_working_set(pid: int) -> bool:
        h = _kernel32.OpenProcess(0x0100 | 0x0400, False, pid)  # SET_QUOTA | QUERY_INFORMATION
        if not h:
            return False
        try:
            return bool(_psapi.EmptyWorkingSet(h))
        finally:
            _kernel32.CloseHandle(h)
else:  # pragma: no cover - tests hors Windows
    def visible_windows() -> dict[int, list[int]]:
        return {}

    def foreground_pid() -> int:
        return 0

    def post_close(hwnd: int) -> None:
        pass

    def empty_working_set(pid: int) -> bool:
        return False


def app_usage() -> list[dict]:
    """Applications regroupees par executable : RAM totale, nombre de processus, fenetre visible, premier plan."""
    import psutil  # noqa: PLC0415
    wins = visible_windows()
    fg = foreground_pid()
    own = _own_tree()
    apps: dict[str, dict] = {}
    for p in psutil.process_iter(["pid", "name", "memory_info", "ppid"]):
        try:
            name = p.info["name"] or ""
            mem = p.info["memory_info"].rss if p.info["memory_info"] else 0
        except Exception:
            continue
        key = _stem(name)
        if not key:
            continue
        a = apps.setdefault(key, {"name": name, "ram": 0, "count": 0, "pids": [], "window": False,
                                  "foreground": False, "protected": is_protected(name)})
        a["ram"] += mem
        a["count"] += 1
        a["pids"].append(p.info["pid"])
        if p.info["pid"] in wins:
            a["window"] = True
        if p.info["pid"] == fg:
            a["foreground"] = True
        if p.info["pid"] in own:
            a["protected"] = True
    return sorted(apps.values(), key=lambda a: a["ram"], reverse=True)


def temp_candidates(older_than_h: float = 24) -> tuple[list[Path], int]:
    """Fichiers de %TEMP% plus vieux que `older_than_h` heures (hors fichiers de Noor)."""
    root = Path(tempfile.gettempdir())
    limit = time.time() - older_than_h * 3600
    files, total = [], 0
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            p = Path(dirpath) / n
            if n.startswith("noor_"):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime < limit:
                files.append(p)
                total += st.st_size
    return files, total


# ------------------------------------------------------------------ outils
class PcHealth(Tool):
    name = "pc_health"
    category = READ
    description = ("Bilan d'optimisation du PC : RAM, CPU, disque, applications classées par RAM (avec fenêtre "
                   "visible ou en arrière-plan, au premier plan, protégée), taille des fichiers temporaires, "
                   "mode d'alimentation. A appeler AVANT d'optimiser pour savoir quoi faire.")
    parameters = obj({})

    def summary(self, a):
        return "Bilan du PC (RAM, applications, disque)"

    def run(self, ctx: ToolContext) -> str:
        import psutil  # noqa: PLC0415
        vm = psutil.virtual_memory()
        lines = [f"RAM : {_gb(vm.used)} utilisés sur {_gb(vm.total)} ({vm.percent:.0f} %), {_gb(vm.available)} disponibles",
                 f"CPU : {psutil.cpu_percent(interval=0.5):.0f} %"]
        try:
            du = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
            lines.append(f"Disque système : {_gb(du.free)} libres sur {_gb(du.total)}")
        except Exception:
            logging.getLogger("optimize").info("Bilan incomplet", exc_info=True)
        lines.append("Applications par RAM (nom : RAM, processus, état) :")
        for a in app_usage()[:18]:
            tags = []
            if a["protected"]:
                tags.append("protégé")
            elif a["window"]:
                tags.append("fenêtre ouverte")
            else:
                tags.append("arrière-plan")
            if a["foreground"]:
                tags.append("PREMIER PLAN (Ketan l'utilise)")
            lines.append(f"  {a['name']} : {_mb(a['ram'])}, {a['count']} proc., {', '.join(tags)}")
        try:
            _files, size = temp_candidates()
            lines.append(f"Fichiers temporaires de plus de 24 h : {_mb(size)}")
        except Exception:
            logging.getLogger("optimize").info("Bilan incomplet", exc_info=True)
        plan = current_power_plan()
        if plan:
            lines.append(f"Mode d'alimentation : {plan}")
        return clip("\n".join(lines))


class FreeRam(Tool):
    name = "free_ram"
    category = OPTIMIZE
    description = ("Libère la RAM sans rien fermer : demande à chaque application de rendre la mémoire qu'elle "
                   "n'utilise pas en ce moment (comme les outils de nettoyage mémoire). Mesure le gain réel. "
                   "Sans danger. Pour un gain durable, fermer les applications gourmandes inutiles reste plus efficace.")
    parameters = obj({})

    def summary(self, a):
        return "Libération de la RAM inutilisée"

    def run(self, ctx: ToolContext) -> str:
        if not IS_WINDOWS:
            raise ToolError("Disponible uniquement sous Windows.")
        import psutil  # noqa: PLC0415
        before = psutil.virtual_memory().available
        done = 0
        for p in psutil.process_iter(["pid", "name"]):
            ctx.check_cancel()
            if p.info["pid"] in (0, 4):
                continue
            if empty_working_set(p.info["pid"]):
                done += 1
        time.sleep(1.0)
        after = psutil.virtual_memory().available
        gain = after - before
        return (f"{done} processus ont rendu leur mémoire inutilisée. RAM disponible : {_gb(before)} -> {_gb(after)} "
                f"({'+' if gain >= 0 else ''}{_mb(gain)}). Note : Windows recharge au besoin les pages utiles, "
                "le gain se réduit un peu ensuite.")


def _find_app(name: str) -> tuple[str, list[dict]]:
    key = name.lower().strip()
    exe = _stem(FRIENDLY.get(key, key))
    apps = app_usage()
    matches = [a for a in apps if _stem(a["name"]) == exe]
    if not matches:
        matches = [a for a in apps if exe in _stem(a["name"])]
    return exe, matches


class CloseApp(Tool):
    name = "close_app"
    category = OPTIMIZE
    description = ("Ferme une application par son nom (ex. Chrome, Discord, Steam, Teams). Par défaut, fermeture "
                   "propre comme la croix : si un document n'est pas enregistré, l'application le proposera elle-même. "
                   "force=true termine les processus restants (confirmation demandée). Refuse les processus système, "
                   "Noor et Python. Mesure la RAM libérée.")
    parameters = obj({
        "name": {"type": "string", "description": "Nom de l'application ou de l'exécutable"},
        "force": {"type": "boolean", "description": "Forcer si elle ne se ferme pas (risque de perte non enregistrée)"},
    }, ["name"])

    def summary(self, a):
        return f"Fermeture de {a.get('name', '')}" + (" (forcée)" if a.get("force") else "")

    def run(self, ctx: ToolContext, name: str, force: bool = False) -> str:
        if not IS_WINDOWS:
            raise ToolError("Disponible uniquement sous Windows.")
        import psutil  # noqa: PLC0415
        exe, matches = _find_app(name)
        if not matches:
            raise ToolError(f"Aucune application « {name} » en cours d'exécution.")
        if len({_stem(a["name"]) for a in matches}) > 1:
            names = ", ".join(sorted({a["name"] for a in matches}))
            raise ToolError(f"Plusieurs applications correspondent ({names}) : précise laquelle.")
        app = matches[0]
        if app["protected"] or is_protected(app["name"]):
            raise ToolError(f"{app['name']} est protégé (système, Noor ou Python) : je ne le ferme pas.")
        before = psutil.virtual_memory().available
        pids = set(app["pids"])
        wins = visible_windows()
        posted = 0
        for pid in pids:
            for hwnd in wins.get(pid, []):
                post_close(hwnd)
                posted += 1
        if not posted:
            # application sans fenetre (icone de la barre des taches) : arret normal (pas force) des processus
            for pid in pids:
                try:
                    subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW,
                                   timeout=10)
                except Exception:
                    pass
        deadline = time.monotonic() + 6
        alive = pids
        while time.monotonic() < deadline:
            ctx.check_cancel()
            alive = {p for p in pids if psutil.pid_exists(p)}
            if not alive:
                break
            time.sleep(0.4)
        if alive and force:
            if not ctx.ask(OPTIMIZE, f"Forcer la fermeture de {app['name']} ? Ce qui n'est pas enregistré sera perdu."):
                raise ToolError("Fermeture forcée refusée par Ketan.")
            for pid in alive:
                try:
                    psutil.Process(pid).kill()
                except Exception:
                    pass
            time.sleep(1.0)
            alive = {p for p in pids if psutil.pid_exists(p)}
        gain = psutil.virtual_memory().available - before
        if not alive:
            return f"{app['name']} fermé ({len(pids)} processus). RAM libérée : environ {_mb(max(0, gain))}."
        if posted and len(alive) < len(pids):
            return (f"{app['name']} : fenêtres fermées, {len(alive)} processus encore actifs (souvent en arrière-plan "
                    f"dans la barre des tâches). RAM libérée : environ {_mb(max(0, gain))}. force=true pour tout arrêter.")
        return (f"{app['name']} ne s'est pas fermé : il attend peut-être une réponse (document à enregistrer ?). "
                "Ketan peut répondre dans sa fenêtre, ou utilise force=true.")


class CleanTemp(Tool):
    name = "clean_temp"
    category = OPTIMIZE
    description = ("Supprime les fichiers temporaires de Windows (%TEMP%) de plus de 24 h pour libérer de l'espace "
                   "disque. Les fichiers en cours d'utilisation sont ignorés. Confirmation demandée (suppression "
                   "définitive, ce sont des fichiers jetables).")
    parameters = obj({})

    def summary(self, a):
        return "Nettoyage des fichiers temporaires"

    def run(self, ctx: ToolContext) -> str:
        files, size = temp_candidates()
        if not files:
            return "Aucun fichier temporaire ancien à supprimer."
        if not ctx.ask(OPTIMIZE, f"Supprimer définitivement {len(files)} fichiers temporaires ({_mb(size)}) "
                                 f"de plus de 24 h dans {tempfile.gettempdir()} ?"):
            raise ToolError("Nettoyage refusé par Ketan.")
        freed, removed, busy = 0, 0, 0
        for p in files:
            ctx.check_cancel()
            try:
                s = p.stat().st_size
                p.unlink()
                freed += s
                removed += 1
            except OSError:
                busy += 1
        # dossiers vides restants
        for dirpath, dirs, names in os.walk(tempfile.gettempdir(), topdown=False):
            if not dirs and not names and Path(dirpath) != Path(tempfile.gettempdir()):
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass
        return f"{removed} fichiers supprimés, {_mb(freed)} libérés. {busy} ignorés (en cours d'utilisation)."


# ----------------------------------------------------------- demarrage
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def startup_entries() -> list[dict]:
    if not IS_WINDOWS:
        return []
    import winreg  # noqa: PLC0415
    out = []
    for hive, label in ((winreg.HKEY_CURRENT_USER, "utilisateur"), (winreg.HKEY_LOCAL_MACHINE, "tous (admin)")):
        try:
            with winreg.OpenKey(hive, _RUN) as k:
                i = 0
                while True:
                    try:
                        name, cmd, _t = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    i += 1
                    enabled = True
                    try:
                        with winreg.OpenKey(hive, _APPROVED) as ak:
                            data, _t = winreg.QueryValueEx(ak, name)
                            enabled = not (isinstance(data, bytes) and data and data[0] % 2 == 1)
                    except OSError:
                        pass
                    out.append({"name": name, "command": str(cmd), "scope": label, "enabled": enabled,
                                "user": hive == winreg.HKEY_CURRENT_USER})
        except OSError:
            continue
    return out


class StartupApps(Tool):
    name = "startup_apps"
    category = READ
    description = "Liste les applications lancées au démarrage de Windows (activées ou désactivées)."
    parameters = obj({})

    def summary(self, a):
        return "Lecture des applications au démarrage"

    def run(self, ctx: ToolContext) -> str:
        items = startup_entries()
        if not items:
            return "Aucune application au démarrage trouvée (ou hors Windows)."
        return "\n".join(f"- {e['name']} [{'activée' if e['enabled'] else 'désactivée'}, {e['scope']}] : "
                         f"{e['command'][:120]}" for e in items)


class SetStartupApp(Tool):
    name = "set_startup_app"
    category = OPTIMIZE
    description = ("Active ou désactive une application au démarrage de Windows, exactement comme le Gestionnaire "
                   "des tâches (réversible). Accélère le démarrage et libère de la RAM. Confirmation demandée.")
    parameters = obj({"name": {"type": "string"}, "enabled": {"type": "boolean"}}, ["name", "enabled"])

    def summary(self, a):
        return f"{'Activation' if a.get('enabled') else 'Désactivation'} de {a.get('name', '')} au démarrage"

    def run(self, ctx: ToolContext, name: str, enabled: bool) -> str:
        if not IS_WINDOWS:
            raise ToolError("Disponible uniquement sous Windows.")
        import winreg  # noqa: PLC0415
        items = [e for e in startup_entries() if name.lower() in e["name"].lower()]
        if not items:
            raise ToolError(f"« {name} » n'est pas dans les applications au démarrage.")
        e = items[0]
        if not e["user"]:
            raise ToolError(f"{e['name']} est configuré pour tous les utilisateurs : il faut les droits "
                            "administrateur. Ketan peut le faire dans Gestionnaire des tâches > Démarrage.")
        if e["enabled"] == bool(enabled):
            return f"{e['name']} est déjà {'activé' if enabled else 'désactivé'} au démarrage."
        if not ctx.ask(OPTIMIZE, f"{'Réactiver' if enabled else 'Désactiver'} {e['name']} au démarrage de Windows ?"):
            raise ToolError("Modification refusée par Ketan.")
        data = bytes([2 if enabled else 3]) + bytes(11)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _APPROVED) as k:
            winreg.SetValueEx(k, e["name"], 0, winreg.REG_BINARY, data)
        return f"{e['name']} {'réactivé' if enabled else 'désactivé'} au démarrage (effet au prochain démarrage)."


# ----------------------------------------------------------- alimentation
_PLANS = {
    "economie": "a1841308-3541-4fab-bc81-f71556f20b4a",
    "equilibre": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "performances": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
}


def current_power_plan() -> str:
    if not IS_WINDOWS:
        return ""
    try:
        r = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=8,
                           creationflags=NO_WINDOW)
        line = r.stdout.strip()
        return line.split("(", 1)[1].rstrip(")") if "(" in line else line
    except Exception:
        return ""


class PowerPlan(Tool):
    name = "power_plan"
    category = OPTIMIZE
    description = ("Change le mode d'alimentation de Windows : 'performances' (plus rapide, consomme plus), "
                   "'equilibre' (par défaut) ou 'economie' (batterie). Réversible.")
    parameters = obj({"mode": {"type": "string", "enum": list(_PLANS)}}, ["mode"])

    def summary(self, a):
        return f"Mode d'alimentation : {a.get('mode', '')}"

    def run(self, ctx: ToolContext, mode: str) -> str:
        if not IS_WINDOWS:
            raise ToolError("Disponible uniquement sous Windows.")
        guid = _PLANS.get(mode)
        if not guid:
            raise ToolError("Mode inconnu : performances, equilibre ou economie.")
        r = subprocess.run(["powercfg", "/setactive", guid], capture_output=True, text=True, timeout=10,
                           creationflags=NO_WINDOW)
        if r.returncode != 0 and mode == "performances":
            # souvent masque sur les portables : on le cree a partir du modele Windows
            dup = subprocess.run(["powercfg", "/duplicatescheme", guid], capture_output=True, text=True, timeout=10,
                                 creationflags=NO_WINDOW)
            new = next((w for w in dup.stdout.split() if w.count("-") == 4), "")
            if new:
                r = subprocess.run(["powercfg", "/setactive", new], capture_output=True, text=True, timeout=10,
                                   creationflags=NO_WINDOW)
        if r.returncode != 0:
            raise ToolError(f"Changement impossible : {(r.stderr or r.stdout).strip()[:200]}")
        return f"Mode d'alimentation actif : {current_power_plan() or mode}."


TOOLS = [PcHealth(), FreeRam(), CloseApp(), CleanTemp(), StartupApps(), SetStartupApp(), PowerPlan()]

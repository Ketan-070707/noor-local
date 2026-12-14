"""Informations materielles reelles (sans Qt). Ce qui n'est pas disponible est signale, jamais invente."""
from __future__ import annotations

import os
import platform
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field

import psutil

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
UNAVAILABLE = "non disponible"


def _run(cmd: list[str], timeout: float = 6.0) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        for enc in ("utf-8", "cp850", "cp1252"):
            try:
                return out.stdout.decode(enc)
            except UnicodeDecodeError:
                continue
    except Exception:
        pass
    return ""


def cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg  # noqa: PLC0415
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return " ".join(str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).split())
        except OSError:
            pass
    return platform.processor() or UNAVAILABLE


def windows_version() -> str:
    if sys.platform != "win32":
        return platform.platform()
    try:
        import winreg  # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            build = int(winreg.QueryValueEx(k, "CurrentBuildNumber")[0])
            try:
                disp = winreg.QueryValueEx(k, "DisplayVersion")[0]
            except OSError:
                disp = ""
            edition = winreg.QueryValueEx(k, "EditionID")[0]
        name = "Windows 11" if build >= 22000 else "Windows 10"
        return f"{name} {edition} {disp} (build {build})".replace("  ", " ")
    except OSError:
        return platform.platform()


def gpu_names() -> list[str]:
    if sys.platform != "win32":
        return []
    out = _run(["powershell", "-NoProfile", "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"])
    return [line.strip() for line in out.splitlines() if line.strip()]


def wifi_info() -> tuple[str, str]:
    """(nom du reseau, signal) via netsh ; ('', '') si non connecte en Wi-Fi."""
    if sys.platform != "win32":
        return "", ""
    out = _run(["netsh", "wlan", "show", "interfaces"], timeout=4)
    ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
    sig = re.search(r"^\s*(?:Signal)\s*:\s*(\d+\s*%)", out, re.M)
    return (ssid.group(1).strip() if ssid else "", sig.group(1).replace(" ", "") if sig else "")


@dataclass
class StaticInfo:
    cpu: str
    cores: int
    threads: int
    ram_total_gb: float
    gpus: list[str]
    windows: str
    hostname: str


def static_info() -> StaticInfo:
    return StaticInfo(cpu=cpu_name(), cores=psutil.cpu_count(logical=False) or 0, threads=psutil.cpu_count() or 0,
                      ram_total_gb=psutil.virtual_memory().total / 2**30, gpus=gpu_names(),
                      windows=windows_version(), hostname=socket.gethostname())


@dataclass
class Snapshot:
    cpu_percent: float
    cpu_freq_mhz: float
    ram_used_gb: float
    ram_total_gb: float
    ram_percent: float
    disks: list[tuple[str, float, float]]         # (lecteur, libre Go, total Go)
    battery_percent: float | None
    battery_plugged: bool | None
    battery_left_s: int | None
    net_down_bps: float
    net_up_bps: float
    wifi_ssid: str
    wifi_signal: str
    uptime_s: float
    top: list[tuple[str, float, float]] = field(default_factory=list)  # (nom, CPU %, RAM Mo)


class Collector:
    """Mesures dynamiques. Appeler sample() environ une fois par seconde (uniquement quand l'onglet est visible)."""

    def __init__(self):
        self._net = psutil.net_io_counters()
        self._t = time.monotonic()
        self._procs: dict[int, psutil.Process] = {}
        self._wifi = ("", "")
        self._wifi_t = 0.0
        self._ncpu = psutil.cpu_count() or 1
        psutil.cpu_percent(None)

    def _top_processes(self) -> list[tuple[str, float, float]]:
        seen = set()
        rows = []
        for p in psutil.process_iter(["name", "memory_info"]):
            seen.add(p.pid)
            proc = self._procs.setdefault(p.pid, p)
            try:
                cpu = proc.cpu_percent(None) / self._ncpu
                mem = p.info["memory_info"].rss / 2**20 if p.info["memory_info"] else 0
                name = p.info["name"] or "?"
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if name in ("System Idle Process", "Idle"):
                continue
            rows.append((name, cpu, mem))
        for pid in list(self._procs):
            if pid not in seen:
                self._procs.pop(pid, None)
        # regroupe les processus du meme nom (ex. chrome.exe x 30)
        merged: dict[str, list[float]] = {}
        for name, cpu, mem in rows:
            acc = merged.setdefault(name, [0.0, 0.0])
            acc[0] += cpu
            acc[1] += mem
        top = sorted(((n, v[0], v[1]) for n, v in merged.items()), key=lambda r: (r[1], r[2]), reverse=True)
        return top[:7]

    def sample(self) -> Snapshot:
        now = time.monotonic()
        dt = max(0.2, now - self._t)
        net = psutil.net_io_counters()
        down = (net.bytes_recv - self._net.bytes_recv) / dt
        up = (net.bytes_sent - self._net.bytes_sent) / dt
        self._net, self._t = net, now
        vm = psutil.virtual_memory()
        disks = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                du = psutil.disk_usage(part.mountpoint)
                if du.total < 2**30:
                    continue
                disks.append((part.mountpoint.rstrip("\\"), du.free / 2**30, du.total / 2**30))
            except OSError:
                pass
        bat = psutil.sensors_battery()
        left = None
        if bat and bat.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) and bat.secsleft > 0:
            left = int(bat.secsleft)
        if now - self._wifi_t > 10:
            self._wifi = wifi_info()
            self._wifi_t = now
        f = psutil.cpu_freq()
        return Snapshot(
            cpu_percent=psutil.cpu_percent(None), cpu_freq_mhz=f.current if f else 0.0,
            ram_used_gb=(vm.total - vm.available) / 2**30, ram_total_gb=vm.total / 2**30, ram_percent=vm.percent,
            disks=disks, battery_percent=bat.percent if bat else None, battery_plugged=bat.power_plugged if bat else None,
            battery_left_s=left, net_down_bps=max(0.0, down), net_up_bps=max(0.0, up), wifi_ssid=self._wifi[0],
            wifi_signal=self._wifi[1], uptime_s=time.time() - psutil.boot_time(), top=self._top_processes(),
        )


def human_rate(bps: float) -> str:
    bits = bps * 8
    for unit, div in (("Gb/s", 1e9), ("Mb/s", 1e6), ("kb/s", 1e3)):
        if bits >= div:
            return f"{bits / div:.1f} {unit}"
    return f"{bits:.0f} b/s"


def human_duration(s: float) -> str:
    s = int(s)
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return (f"{d} j " if d else "") + f"{h} h {m:02d}"


def summary_for_ai(st: StaticInfo, snap: Snapshot) -> str:
    """Resume chiffre envoye a Noor quand on lui demande d'analyser le PC."""
    lines = [f"Processeur : {st.cpu} ({st.cores} coeurs / {st.threads} threads), charge {snap.cpu_percent:.0f} %",
             f"RAM : {snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} Go ({snap.ram_percent:.0f} %)"]
    lines += [f"Disque {d} : {free:.0f} Go libres sur {tot:.0f} Go" for d, free, tot in snap.disks]
    if snap.battery_percent is not None:
        lines.append(f"Batterie : {snap.battery_percent:.0f} % ({'secteur' if snap.battery_plugged else 'batterie'})")
    lines.append("Processus les plus gourmands : " + ", ".join(f"{n} ({c:.0f} % CPU, {m:.0f} Mo)" for n, c, m in snap.top))
    lines.append(f"Allume depuis : {human_duration(snap.uptime_s)}")
    return "\n".join(lines)


if __name__ == "__main__":  # petit test manuel : python -m noor.system.hwinfo
    c = Collector()
    time.sleep(1)
    print(static_info())
    print(c.sample())
    print(os.getpid())

"""Surveillance du PC : previent (ou agit) quand la RAM, le processeur ou le disque s'emballent.

Logique pure (testable) : on lui donne des mesures, elle renvoie les alertes a lancer.
- RAM >= 90 % pendant 45 s  -> alerte (ou liberation automatique si l'option est active), 20 min de repos ;
- processeur >= 95 % pendant 2 min -> alerte avec le programme le plus gourmand, 30 min de repos ;
- disque systeme < 5 Go libres -> alerte, une fois par jour.
"""
from __future__ import annotations

RAM_LIMIT = 90.0
RAM_SUSTAIN = 45.0
CPU_LIMIT = 95.0
CPU_SUSTAIN = 120.0
DISK_MIN_GB = 5.0
COOLDOWN = {"ram": 20 * 60, "cpu": 30 * 60, "disk": 24 * 3600}


class Monitor:
    def __init__(self):
        self.ram_since: float | None = None
        self.cpu_since: float | None = None
        self.last: dict[str, float] = {}

    def _ready(self, kind: str, now: float) -> bool:
        return now - self.last.get(kind, -1e12) >= COOLDOWN[kind]

    def check(self, now: float, ram_pct: float, cpu_pct: float, disk_free_gb: float | None) -> list[str]:
        alerts: list[str] = []
        if ram_pct >= RAM_LIMIT:
            self.ram_since = self.ram_since if self.ram_since is not None else now
            if now - self.ram_since >= RAM_SUSTAIN and self._ready("ram", now):
                alerts.append("ram")
                self.last["ram"] = now
        else:
            self.ram_since = None
        if cpu_pct >= CPU_LIMIT:
            self.cpu_since = self.cpu_since if self.cpu_since is not None else now
            if now - self.cpu_since >= CPU_SUSTAIN and self._ready("cpu", now):
                alerts.append("cpu")
                self.last["cpu"] = now
        else:
            self.cpu_since = None
        if disk_free_gb is not None and disk_free_gb < DISK_MIN_GB and self._ready("disk", now):
            alerts.append("disk")
            self.last["disk"] = now
        return alerts

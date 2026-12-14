"""Calcul des prochaines executions des missions programmees (sans Qt, testable)."""
from __future__ import annotations

from datetime import datetime, timedelta

REPEATS = ("once", "hourly", "daily", "weekdays", "weekly")
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


class ScheduleError(ValueError):
    pass


def _hm(time_: str) -> tuple[int, int]:
    try:
        h, m = (int(x) for x in time_.strip().replace("h", ":").split(":")[:2])
    except (ValueError, AttributeError):
        raise ScheduleError(f"Heure invalide : '{time_}' (format attendu HH:MM)") from None
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ScheduleError(f"Heure invalide : '{time_}'")
    return h, m


def next_run(repeat: str, time_: str = "", weekday: int = 0, date: str = "", after: datetime | None = None) -> float:
    """Prochaine date d'execution strictement apres `after`. Renvoie 0 si une mission unique est passee."""
    now = after or datetime.now()
    if repeat not in REPEATS:
        raise ScheduleError(f"Répétition inconnue : {repeat}")
    if repeat == "hourly":
        m = _hm(time_)[1] if time_ else 0
        cand = now.replace(minute=m, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(hours=1)
        return cand.timestamp()
    h, m = _hm(time_ or "09:00")
    if repeat == "once":
        try:
            d = datetime.strptime(date, "%Y-%m-%d") if date else now
        except ValueError:
            raise ScheduleError(f"Date invalide : '{date}' (format attendu AAAA-MM-JJ)") from None
        cand = d.replace(hour=h, minute=m, second=0, microsecond=0)
        if not date and cand <= now:
            cand += timedelta(days=1)
        return cand.timestamp() if cand > now else 0.0
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
    for _ in range(8):
        ok = cand > now
        if repeat == "weekdays":
            ok = ok and cand.weekday() < 5
        elif repeat == "weekly":
            ok = ok and cand.weekday() == int(weekday) % 7
        if ok:
            return cand.timestamp()
        cand += timedelta(days=1)
    raise ScheduleError("Impossible de calculer la prochaine exécution.")


def describe(repeat: str, time_: str, weekday: int, date: str) -> str:
    if repeat == "hourly":
        return f"toutes les heures (à :{(time_ or '00:00')[-2:]})"
    if repeat == "daily":
        return f"tous les jours à {time_}"
    if repeat == "weekdays":
        return f"du lundi au vendredi à {time_}"
    if repeat == "weekly":
        return f"chaque {JOURS[int(weekday) % 7]} à {time_}"
    return f"le {date or 'jour même'} à {time_}"

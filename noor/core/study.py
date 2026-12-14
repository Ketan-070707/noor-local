"""Revisions : repetition espacee (facon Anki, simplifiee).

Notes : 0 = rate, 1 = difficile, 2 = facile. Une carte ratee revient dans 10 minutes ; une carte reussie
revient de plus en plus tard (1 jour, 3 jours, puis l'intervalle est multiplie par la facilite).
"""
from __future__ import annotations

import time

MISS, HARD, EASY = 0, 1, 2
DAY = 86400.0


def schedule(card: dict, grade: int, now: float | None = None) -> dict:
    """Nouvelles valeurs (due, interval_days, ease, reps, lapses) apres une reponse."""
    now = time.time() if now is None else now
    interval = float(card.get("interval_days") or 0)
    ease = float(card.get("ease") or 2.5)
    reps = int(card.get("reps") or 0)
    lapses = int(card.get("lapses") or 0)
    if grade <= MISS:
        return {"due": now + 600, "interval_days": 0.0, "ease": max(1.3, ease - 0.2), "reps": 0,
                "lapses": lapses + 1}
    if grade == HARD:
        ease = max(1.3, ease - 0.15)
        interval = 1.0 if reps == 0 else max(1.0, interval * 1.2)
    else:
        ease = min(3.0, ease + 0.1)
        interval = 1.0 if reps == 0 else (3.0 if reps == 1 else interval * ease)
    interval = round(min(interval, 180.0), 2)
    return {"due": now + interval * DAY, "interval_days": interval, "ease": round(ease, 2), "reps": reps + 1,
            "lapses": lapses}


def when(interval_days: float) -> str:
    if interval_days <= 0:
        return "dans 10 min"
    if interval_days < 1.5:
        return "demain"
    return f"dans {interval_days:.0f} jours"

"""Outils de planification : programmer, lister et annuler des missions récurrentes."""
from __future__ import annotations

from datetime import datetime

from noor.core import schedule as sc
from noor.tools.base import SCHEDULE, Tool, ToolContext, ToolError, obj


class ScheduleMission(Tool):
    name = "schedule_mission"
    category = SCHEDULE
    description = ("Programme une mission que Noor executera tout seul plus tard ou regulierement "
                   "(ex. 'chaque lundi a 8h, range mes téléchargements'). prompt = la consigne complete et autonome, "
                   "telle que Noor devra l'exécuter sans contexte. repeat : once | hourly | daily | weekdays | weekly. "
                   "time = HH:MM (24 h). weekday = 0 (lundi) a 6 (dimanche) pour weekly. date = AAAA-MM-JJ pour once.")
    parameters = obj({
        "title": {"type": "string", "description": "Titre court"},
        "prompt": {"type": "string"},
        "repeat": {"type": "string", "enum": list(sc.REPEATS)},
        "time": {"type": "string"},
        "weekday": {"type": "integer"},
        "date": {"type": "string"},
    }, ["title", "prompt", "repeat"])

    def summary(self, a):
        return f"Programmation : {a.get('title', '')}"

    def run(self, ctx: ToolContext, title: str, prompt: str, repeat: str, time: str = "09:00", weekday: int = 0,
            date: str = "") -> str:
        if ctx.store is None:
            raise ToolError("Planification indisponible.")
        try:
            nxt = sc.next_run(repeat, time, weekday, date)
        except sc.ScheduleError as exc:
            raise ToolError(str(exc)) from exc
        if not nxt:
            raise ToolError("Cette date est déjà passée.")
        sid = ctx.store.add_schedule(title.strip()[:80], prompt.strip(), repeat, time, int(weekday or 0), date, nxt)
        return (f"Mission #{sid} programmée : {sc.describe(repeat, time, weekday, date)}. "
                f"Prochaine exécution : {datetime.fromtimestamp(nxt):%d/%m/%Y à %H:%M}.")


class ListScheduled(Tool):
    name = "list_scheduled_missions"
    category = SCHEDULE
    description = "Liste les missions programmées (numéro, titre, fréquence, prochaine exécution, active ou non)."
    parameters = obj({})

    def summary(self, a):
        return "Lecture des missions programmées"

    def run(self, ctx: ToolContext) -> str:
        items = ctx.store.schedules() if ctx.store else []
        if not items:
            return "Aucune mission programmée."
        lines = []
        for s in items:
            nxt = f"{datetime.fromtimestamp(s.next_run):%d/%m %H:%M}" if s.next_run else "terminée"
            lines.append(f"#{s.id} {s.title} - {sc.describe(s.repeat, s.time, s.weekday, s.date)} - "
                         f"{'active' if s.enabled else 'en pause'} - prochaine : {nxt}")
        return "\n".join(lines)


class CancelScheduled(Tool):
    name = "cancel_scheduled_mission"
    category = SCHEDULE
    description = "Supprime une mission programmée par son numéro."
    parameters = obj({"mission_id": {"type": "integer"}}, ["mission_id"])

    def summary(self, a):
        return f"Annulation de la mission programmée #{a.get('mission_id')}"

    def run(self, ctx: ToolContext, mission_id: int) -> str:
        if ctx.store is None or not ctx.store.delete_schedule(int(mission_id)):
            raise ToolError("Mission programmée introuvable.")
        return f"Mission #{mission_id} supprimée."


TOOLS = [ScheduleMission(), ListScheduled(), CancelScheduled()]

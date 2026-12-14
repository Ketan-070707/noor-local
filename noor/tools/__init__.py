"""Registre des outils de l'agent."""
from __future__ import annotations

from noor.tools import boost, control, documents, files, optimize, planning, system, web
from noor.tools.base import CATEGORY_LABELS, Tool, ToolContext, ToolError

ALL_TOOLS: list[Tool] = [*files.TOOLS, *documents.TOOLS, *web.TOOLS, *system.TOOLS, *optimize.TOOLS, *control.TOOLS, *boost.TOOLS,
                          *planning.TOOLS]
BY_NAME: dict[str, Tool] = {t.name: t for t in ALL_TOOLS}

__all__ = ["ALL_TOOLS", "BY_NAME", "CATEGORY_LABELS", "Tool", "ToolContext", "ToolError"]

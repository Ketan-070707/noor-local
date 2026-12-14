"""Faux client OpenAI (API Responses en streaming) pour tester l'agent sans reseau ni cout."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace as NS


def text_turn(text: str):
    return {"text": text, "calls": []}


def call_turn(text: str, *calls: tuple[str, dict]):
    return {"text": text, "calls": list(calls)}


class FakeStream:
    def __init__(self, turn: dict, rid: str, delay: float):
        self.turn, self.rid, self.delay, self.closed = turn, rid, delay, False

    def close(self):
        self.closed = True

    def __iter__(self):
        for word in self.turn["text"].split(" "):
            if self.closed:
                return
            time.sleep(self.delay)
            yield NS(type="response.output_text.delta", delta=word + " ")
        output = []
        if self.turn.get("search"):
            output.append(NS(type="web_search_call", action=NS(query=self.turn["search"])))
            yield NS(type="response.web_search_call.searching")
        for i, (name, args) in enumerate(self.turn["calls"]):
            output.append(NS(type="function_call", name=name, arguments=json.dumps(args), call_id=f"{self.rid}_c{i}"))
        output.append(NS(type="message"))
        yield NS(type="response.completed",
                 response=NS(id=self.rid, output=output, usage=NS(
                     input_tokens=1000, output_tokens=200,
                     input_tokens_details=NS(cached_tokens=self.turn.get("cached", 0), cache_write_tokens=0))))


class FakeClient:
    def __init__(self, turns: list[dict], delay: float = 0.0, reject_builtin_search: bool = False,
                 reject_tool_search: bool = False):
        self.turns = list(turns)
        self.reject_tool_search = reject_tool_search
        self.requests: list[dict] = []
        self.delay = delay
        self.reject_builtin_search = reject_builtin_search
        self.responses = NS(create=self._create)

    def _create(self, **kw):
        self.requests.append(kw)
        if self.reject_builtin_search and any(t.get("type") in ("web_search", "web_search_preview")
                                              for t in kw.get("tools", [])):
            raise RuntimeError("Error code: 400 - tool web_search is not supported with this model")
        if self.reject_tool_search and any(t.get("type") == "tool_search" for t in kw.get("tools", [])):
            raise RuntimeError("Error code: 400 - Unknown parameter: 'tools[34].defer_loading'")
        turn = self.turns.pop(0) if self.turns else text_turn("Fin.")
        return FakeStream(turn, f"resp_{len(self.requests)}", self.delay)

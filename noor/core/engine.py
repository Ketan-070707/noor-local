"""Moteur de conversation : file d'attente, missions en arriere-plan, autorisations, Stop réel.

L'interface ne fait jamais d'appel reseau : elle appelle `send`, `stop`, `regenerate`, `answer_permission`
et écoute les signaux. Tout le travail lourd se fait dans un thread de travail.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from PySide6.QtCore import QObject, Signal, Slot

from noor.core import costs, credentials, llm
from noor.core.store import DEFAULT_TITLE, Store
from noor.system import log
from noor.system.config import Config

_log = log.get("engine")


@dataclass
class Job:
    conv_id: int
    msg_id: int
    prompt_text: str
    cancel: threading.Event = field(default_factory=threading.Event)
    closer: Callable[[], None] | None = None
    finished: bool = False
    # autorisation en attente
    perm_event: threading.Event = field(default_factory=threading.Event)
    perm_answer: str = ""
    voice: bool = False          # conversation vocale : reponse courte, style oral
    force_agent: bool = False    # action demandee par la conversation vocale : directement l'agent


class ChatEngine(QObject):
    message_added = Signal(int, int)          # conv_id, msg_id
    message_changed = Signal(int, int)        # conv_id, msg_id (contenu, etapes ou statut)
    conversations_changed = Signal()
    busy_changed = Signal(bool)
    activity = Signal(str)                    # texte court pour la Dynamic Island
    reply_done = Signal(int, int, str)        # conv_id, msg_id, statut final
    budget_alert = Signal(int, float, float)  # seuil %, depense EUR, budget EUR
    permission_requested = Signal(int, str, str, str)  # conv_id, kind (scope|action), categorie, detail
    permission_cleared = Signal()

    _sig_text = Signal(object, str)
    _sig_steps = Signal(object, object)
    _sig_perm = Signal(object, str, str, str)
    _sig_end = Signal(object, str, str, object)  # job, statut, erreur, extra
    _sig_title = Signal(int, str)

    def __init__(self, store: Store, cfg: Config, pricing: costs.Pricing):
        super().__init__()
        self.store = store
        self.cfg = cfg
        self.pricing = pricing
        self._queue: deque[Job] = deque()
        self._current: Job | None = None
        self.live_text: dict[int, str] = {}
        self.live_steps: dict[int, list] = {}
        self._last_flush: dict[int, float] = {}
        self.pending_permission: tuple | None = None
        self.spoken_replies: set[int] = set()   # reponses a lire a voix haute (message dicte)
        self._sig_text.connect(self._on_text)
        self._sig_steps.connect(self._on_steps)
        self._sig_perm.connect(self._on_perm)
        self._sig_end.connect(self._on_end)
        self._sig_title.connect(self._on_title)

    # ------------------------------------------------------------ etat public
    @property
    def busy(self) -> bool:
        return self._current is not None

    def queued_count(self) -> int:
        return len(self._queue)

    def text_of(self, msg_id: int) -> str | None:
        return self.live_text.get(msg_id)

    def steps_of(self, msg_id: int) -> list | None:
        return self.live_steps.get(msg_id)

    # --------------------------------------------------------------- actions
    def new_conversation(self) -> int:
        cid = self.store.create_conversation()
        self.conversations_changed.emit()
        return cid

    def send(self, conv_id: int, text: str, attachments: list[str] | None = None, spoken: bool = False,
             voice: bool = False, force_agent: bool = False) -> int | None:
        text = text.strip()
        attachments = [a for a in (attachments or []) if a]
        if not text and not attachments:
            return None
        if not text:
            text = "Regarde ce que je t'ai joint."
        # 1) Sauvegarde immediate, avant tout appel reseau.
        uid = self.store.add_message(conv_id, "user", text, "sent",
                                     attachments=json.dumps(attachments, ensure_ascii=False) if attachments else "")
        aid = self.store.add_message(conv_id, "assistant", "", "pending")
        conv = self.store.conversation(conv_id)
        if conv and conv.title == DEFAULT_TITLE:
            title = " ".join(text.split())[:48]
            self.store.rename_conversation(conv_id, title + ("..." if len(text) > 48 else ""))
        self.message_added.emit(conv_id, uid)
        self.message_added.emit(conv_id, aid)
        self.conversations_changed.emit()
        if spoken:
            self.spoken_replies.add(aid)
        self._enqueue(Job(conv_id, aid, text, voice=voice, force_agent=force_agent))
        return aid

    def regenerate(self, conv_id: int, assistant_msg_id: int) -> None:
        if self._current and self._current.msg_id == assistant_msg_id:
            return
        prompt = ""
        for m in self.store.messages(conv_id):
            if m.id >= assistant_msg_id:
                break
            if m.role == "user":
                prompt = m.content
        self.store.delete_messages_after(conv_id, assistant_msg_id)
        self.store.update_message(assistant_msg_id, content="", status="pending", error="", steps="", files="")
        self.live_text.pop(assistant_msg_id, None)
        self.live_steps.pop(assistant_msg_id, None)
        self.conversations_changed.emit()
        self.message_changed.emit(conv_id, assistant_msg_id)
        self._enqueue(Job(conv_id, assistant_msg_id, prompt))

    def edit_user_message(self, conv_id: int, user_msg_id: int, new_text: str) -> None:
        if self.busy and self._current and self._current.conv_id == conv_id:
            self.stop()
        self.store.delete_messages_after(conv_id, user_msg_id)
        self.store.update_message(user_msg_id, content=new_text.strip())
        aid = self.store.add_message(conv_id, "assistant", "", "pending")
        self.conversations_changed.emit()
        self.message_added.emit(conv_id, aid)
        self._enqueue(Job(conv_id, aid, new_text))

    def answer_permission(self, answer: str) -> None:
        """answer : 'mission' | 'always' | 'deny' (portee) ou 'yes' | 'no' (action ponctuelle)."""
        job = self._current
        if job is None or self.pending_permission is None:
            return
        _conv, kind, category, _detail = self.pending_permission
        if kind == "scope" and answer == "always":
            from noor.core.agent import PERM_KEYS  # noqa: PLC0415
            self.cfg.set(PERM_KEYS[category], "always")
        self.pending_permission = None
        self.permission_cleared.emit()
        job.perm_answer = answer
        job.perm_event.set()

    def stop(self) -> None:
        """Arret immediat : l'interface est liberee tout de suite, le thread se terminé seul."""
        job = self._current
        if self.cfg.get("stop_clears_queue"):
            while self._queue:
                q = self._queue.popleft()
                self.store.update_message(q.msg_id, status="stopped", error="Annule (Stop)")
                self.message_changed.emit(q.conv_id, q.msg_id)
        if job is None:
            return
        job.cancel.set()
        job.perm_event.set()
        if self.pending_permission is not None:
            self.pending_permission = None
            self.permission_cleared.emit()
        if job.closer:
            try:
                job.closer()
            except Exception:
                pass
        self._finish(job, "stopped", "Arrêté à ta demande.")

    def shutdown(self) -> None:
        self.stop()
        try:
            from noor.core import local  # noqa: PLC0415
            local.release(self.cfg)    # rend la RAM du modele local
        except Exception:
            pass

    # ------------------------------------------------------------- interne
    def _enqueue(self, job: Job) -> None:
        self._queue.append(job)
        if self._current is not None:
            self.activity.emit(f"En file : {len(self._queue)} message(s)")
        self._pump()

    def _pump(self) -> None:
        if self._current is not None or not self._queue:
            return
        job = self._queue.popleft()
        self._current = job
        self.busy_changed.emit(True)
        self.activity.emit("Noor réfléchit...")
        self.store.update_message(job.msg_id, status="streaming", error="")
        self.message_changed.emit(job.conv_id, job.msg_id)
        threading.Thread(target=self._work, args=(job,), daemon=True, name=f"noor-job-{job.msg_id}").start()

    def _budget_problem(self) -> str:
        st = costs.budget_status(self.store, self.cfg.get("monthly_budget_eur"), self.cfg.get("usd_to_eur"))
        if st.exhausted:
            return (f"Budget mensuel atteint ({st.month_eur:.2f} / {st.budget_eur:.2f} EUR). "
                    "Augmente-le dans Réglages pour continuer.")
        return ""

    def _wait_permission(self, job: Job, kind: str, category: str, detail: str) -> str:
        job.perm_event.clear()
        job.perm_answer = ""
        self._sig_perm.emit(job, kind, category, detail)
        while not job.perm_event.wait(0.1):
            if job.cancel.is_set():
                break
        if job.cancel.is_set():
            raise llm.Cancelled()
        return job.perm_answer

    def _work(self, job: Job) -> None:
        model = ""
        try:
            key = credentials.get_api_key()
            history = self.store.context_for(job.conv_id, job.msg_id, int(self.cfg.get("context_chars")))
            images = self._images_for(job)
            last_emit = [0.0]

            def on_text(text: str) -> None:
                now = time.monotonic()
                if now - last_emit[0] >= 0.05:
                    last_emit[0] = now
                    self._sig_text.emit(job, text)

            def register(closer: Callable[[], None]) -> None:
                job.closer = closer

            # modeles locaux (Ollama) : un generaliste + un modele maths, gratuits, sur le PC
            from noor.core import local  # noqa: PLC0415
            if (self.cfg.get("local_model") or self.cfg.get("local_math_model")) and not images \
                    and not job.force_agent and not self._has_files(job):
                offline = not local.online()
                route = local.pick(self.cfg, job.prompt_text) if (offline or self.cfg.get("local_first")
                                                                   or not key) else None
                if route is not None:
                    model = route.model
                    if self._local_answer(job, route, offline or not key, on_text, register):
                        return
                    if offline or not key:
                        raise llm.LLMError("Hors ligne : le modèle local répond aux questions, mais pour "
                                           "agir sur le PC ou chercher en ligne il faut Internet et la clé API.")
                    self._sig_text.emit(job, "")
            if not key:
                raise llm.LLMError("Aucune clé API enregistrée. Ouvre Réglages pour l'ajouter.")
            problem = self._budget_problem()
            if problem:
                raise llm.LLMError(problem)
            model = llm.choose_model(job.prompt_text, self.cfg.get("model_main"), self.cfg.get("model_eco"),
                                     self.cfg.get("auto_route"))
            effort = self.cfg.get("reasoning_effort") or ""
            if self.cfg.get("agent_enabled") and self.cfg.get("fast_mode") and not images and not self._has_files(job) \
                    and not job.force_agent:
                done = self._fast_answer(job, key, model, history, on_text, register, effort,
                                         llm.VOICE_RULE if job.voice else "")
                if done:
                    return
                self._sig_text.emit(job, "")
                self._sig_steps.emit(job, [{"label": "Passage en mode agent", "status": "done", "detail": ""}])

            if self.cfg.get("agent_enabled"):
                from noor.core.agent import Mission  # noqa: PLC0415

                def record(m: str, u: llm.Usage) -> None:
                    cost, known = self.pricing.cost_usd(m, u.input_tokens, u.output_tokens,
                                                        u.cached_tokens, u.cache_write_tokens)
                    self.store.add_usage(m, u.input_tokens, u.output_tokens, cost, known, job.conv_id,
                                         u.cached_tokens)

                def record_tool(tool: str, calls: int) -> None:
                    self.store.add_usage(f"recherche Web ({tool})", 0, 0, self.pricing.tool_cost_usd(tool, calls),
                                         True, job.conv_id)

                if images and history and history[-1]["role"] == "user":
                    parts = [{"type": "input_text", "text": history[-1]["content"]}]
                    parts += [{"type": "input_image", "image_url": url} for url in images]
                    history[-1] = {"role": "user", "content": parts}
                mission = Mission(
                    api_key=key, model=model, cfg=self.cfg, store=self.store, history=history, cancel=job.cancel,
                    on_text=on_text, on_steps=lambda steps: self._sig_steps.emit(job, steps),
                    ask_scope=lambda cat, det: self._wait_permission(job, "scope", cat, det),
                    ask_action=lambda cat, det: self._wait_permission(job, "action", cat, det) == "yes",
                    record_usage=record, budget_ok=self._budget_problem, register_closer=register,
                    extra_instructions=llm.VOICE_RULE if job.voice else "", record_tool=record_tool,
                )
                result = mission.run()
                self._sig_text.emit(job, result.text)
                self._sig_end.emit(job, "done", "", {"model": model, "usage": None, "steps": result.steps,
                                                     "files": result.files, "recorded": True})
            else:
                messages = [{"role": "system", "content": llm.system_prompt(self.cfg.get("custom_instructions"))}]
                messages += history
                text, usage = llm.stream_chat(key, model, messages, job.cancel, on_text, register, effort)
                self._sig_text.emit(job, text)
                if not usage.exact:
                    chars = sum(len(m["content"]) for m in messages)
                    usage = llm.Usage(costs.estimate_tokens(chars), costs.estimate_tokens(len(text)), False)
                self._sig_end.emit(job, "done", "", {"model": model, "usage": usage})
        except llm.Cancelled:
            self._sig_end.emit(job, "stopped", "Arrêté à ta demande.", {"model": model})
        except llm.LLMError as exc:
            self._sig_end.emit(job, "error", exc.user_message, {"model": model})
        except Exception as exc:  # garde-fou : jamais de thread mort en silence
            _log.exception("Erreur inattendue dans le travail %s", job.msg_id)
            self._sig_end.emit(job, "error", f"Erreur inattendue : {type(exc).__name__}: {exc}", {"model": model})

    IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")

    def _attachments_of(self, job: Job) -> list[str]:
        msg = self.store.last_user_message_before(job.conv_id, job.msg_id)
        if not msg or not msg.attachments:
            return []
        try:
            return [a for a in json.loads(msg.attachments) if isinstance(a, str)]
        except ValueError:
            return []

    def _has_files(self, job: Job) -> bool:
        return bool(self._attachments_of(job))

    def _images_for(self, job: Job) -> list[str]:
        """Images jointes au message, encodees pour le modele (deja reduites a l'ajout)."""
        import base64  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        out = []
        for a in self._attachments_of(job):
            p = Path(a)
            if p.suffix.lower() in self.IMAGE_EXT and p.exists() and p.stat().st_size < 8_000_000:
                mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
                out.append(f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode())
        return out[:6]

    def _fast_answer(self, job: Job, key: str, model: str, history: list, on_text, register, effort: str,
                     extra: str = "", base_url: str | None = None) -> bool:
        """Réponse directe en streaming (rapide, peu de tokens). Renvoie False si le modèle demande l'agent."""
        from noor.core.agent import (build_context, build_static_prompt, default_allowed_folders,  # noqa: PLC0415
                                     default_output_dir)
        from pathlib import Path  # noqa: PLC0415

        query = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        out = Path(self.cfg.get("output_dir") or default_output_dir())
        allowed = [Path(p) for p in (self.cfg.get("allowed_folders") or default_allowed_folders())]
        # Ordre favorable au cache d'OpenAI : consignes fixes en tete, partie variable (heure, souvenirs,
        # regle vocale) juste avant la derniere question. Le debut identique est facture ~10 %.
        static = build_static_prompt(self.cfg, out, allowed) + llm.FAST_RULE
        context = build_context(self.store, query, extra)
        past, last = (history[:-1], history[-1:]) if history else ([], [])
        messages = ([{"role": "system", "content": static}] + past
                    + [{"role": "system", "content": context}] + last)

        escalate = threading.Event()

        class _Either:  # arret si Stop OU si le modele demande l'agent
            def is_set(self_inner) -> bool:
                return job.cancel.is_set() or escalate.is_set()

        def guarded(text: str) -> None:
            head = text.lstrip()
            if head.startswith(llm.AGENT_MARKER[: max(1, min(len(head), len(llm.AGENT_MARKER)))]):
                if head.startswith(llm.AGENT_MARKER):
                    escalate.set()
                return  # on n'affiche rien tant qu'on ne sait pas si c'est le marqueur
            on_text(text)

        try:
            extra_kw = {"base_url": base_url} if base_url else {}
            text, usage = llm.stream_chat(key, model, messages, _Either(), guarded, register, effort, **extra_kw)
        except llm.Cancelled:
            if job.cancel.is_set():
                raise
            text, usage = llm.AGENT_MARKER, llm.Usage(costs.estimate_tokens(sum(len(m["content"]) for m in messages)),
                                                      3, False)
        if base_url:   # modele local : gratuit
            cost, known = 0.0, True
        else:
            cost, known = self.pricing.cost_usd(model, usage.input_tokens, usage.output_tokens)
        self.store.add_usage(model, usage.input_tokens, usage.output_tokens, cost, known, job.conv_id)
        if text.strip().startswith(llm.AGENT_MARKER):
            _log.info("Mode rapide -> bascule en mode agent")
            return False
        self._sig_text.emit(job, text)
        self._sig_end.emit(job, "done", "", {"model": model, "usage": None, "recorded": True})
        return True

    def _local_answer(self, job: Job, route, offline: bool, on_text, register) -> bool:
        """Réponse du modèle Ollama (gratuit). Renvoie False s'il demande l'agent et qu'on est en ligne."""
        from noor.core import local  # noqa: PLC0415

        history = self.store.context_for(job.conv_id, job.msg_id,
                                         min(int(self.cfg.get("context_chars")), local.HISTORY_CHARS))
        history = local.trim_history(history)
        query = next((m["content"] for m in reversed(history) if m["role"] == "user"), job.prompt_text)
        messages = local.build_messages(self.cfg, route.kind, history,
                                        local.local_context(self.store, query, llm.VOICE_RULE if job.voice else ""))
        local.keep_only(route.model, {self.cfg.get("local_model") or "", self.cfg.get("local_math_model") or ""})
        thinks = "thinking" in local.capabilities(route.model)
        if route.dedicated:     # modele maths : il reflechit (reflexion masquee a l'ecran)
            think = True if thinks else None
        else:                   # generaliste : jamais de reflexion (trop lent sur processeur)
            think = False if thinks else None
        opts = local.options(self.cfg)
        if route.dedicated:
            opts["num_predict"] = local.MATH_MAX_ANSWER

        escalate = threading.Event()

        class _Either:  # arret si Stop OU si le modele demande l'agent
            def is_set(self_inner) -> bool:
                return job.cancel.is_set() or escalate.is_set()

        def guarded(text: str) -> None:
            head = text.lstrip()
            if head.startswith(llm.AGENT_MARKER[: max(1, min(len(head), len(llm.AGENT_MARKER)))]):
                if head.startswith(llm.AGENT_MARKER):
                    escalate.set()
                return  # rien a l'ecran tant qu'on ne sait pas si c'est le marqueur
            on_text(text)

        try:
            text, usage = local.stream_chat(route.model, messages, _Either(), guarded, register, think=think,
                                            keep_alive_s=local.keep_alive(self.cfg), opts=opts)
        except llm.Cancelled:
            if job.cancel.is_set():
                raise
            text, usage = llm.AGENT_MARKER, llm.Usage()
        self.store.add_usage(route.model, usage.input_tokens, usage.output_tokens, 0.0, True, job.conv_id)
        if route.dedicated:     # exercice fini : on remet le generaliste en memoire pour la suite
            threading.Thread(target=local.warm, args=(self.cfg,), daemon=True, name="noor-local-rewarm").start()
        if text.strip().startswith(llm.AGENT_MARKER):
            if not offline:
                _log.info("Modèle local -> bascule en mode agent")
                return False
            raise llm.LLMError("Pour agir sur le PC ou chercher en ligne, il faut Internet et la clé API. "
                               "Le modèle local répond seulement aux questions.")
        if not text.strip():
            raise llm.LLMError(f"Le modèle local « {route.model} » n'a rien répondu. Réessaie.", retryable=True)
        self._sig_text.emit(job, text)
        self._sig_end.emit(job, "done", "", {"model": route.model, "usage": None, "recorded": True})
        return True

    def warm_local(self) -> None:
        """Précharge le modèle local en arrière-plan (démarrage, changement de modèle)."""
        from noor.core import local  # noqa: PLC0415
        local.migrate(self.cfg)
        if self.cfg.get("local_model"):
            threading.Thread(target=local.warm, args=(self.cfg,), daemon=True, name="noor-local-warm").start()

    @Slot(object, str)
    def _on_text(self, job: Job, text: str) -> None:
        if job.finished:
            return
        self.live_text[job.msg_id] = text
        now = time.monotonic()
        if now - self._last_flush.get(job.msg_id, 0) > 1.5:
            self._last_flush[job.msg_id] = now
            self.store.update_message(job.msg_id, content=text)
        self.message_changed.emit(job.conv_id, job.msg_id)

    @Slot(object, object)
    def _on_steps(self, job: Job, steps: list) -> None:
        if job.finished:
            return
        self.live_steps[job.msg_id] = steps
        self.store.update_message(job.msg_id, steps=json.dumps(steps, ensure_ascii=False))
        running = next((s for s in reversed(steps) if s.get("status") == "running"), None)
        if running:
            self.activity.emit(running["label"])
        self.message_changed.emit(job.conv_id, job.msg_id)

    @Slot(object, str, str, str)
    def _on_perm(self, job: Job, kind: str, category: str, detail: str) -> None:
        if job.finished or job.cancel.is_set():
            job.perm_event.set()
            return
        self.pending_permission = (job.conv_id, kind, category, detail)
        self.activity.emit("Autorisation requise")
        self.permission_requested.emit(job.conv_id, kind, category, detail)

    @Slot(object, str, str, object)
    def _on_end(self, job: Job, status: str, error: str, extra) -> None:
        extra = extra or {}
        model, usage = extra.get("model", ""), extra.get("usage")
        if usage is not None and model:
            cost, known = self.pricing.cost_usd(model, usage.input_tokens, usage.output_tokens)
            self.store.add_usage(model, usage.input_tokens, usage.output_tokens, cost, known, job.conv_id)
        if usage is not None or extra.get("recorded"):
            self._check_budget_alerts()
        if job.finished:
            return
        if model:
            self.store.update_message(job.msg_id, model=model)
        if "steps" in extra:
            self.live_steps[job.msg_id] = extra["steps"]
            self.store.update_message(job.msg_id, steps=json.dumps(extra["steps"], ensure_ascii=False),
                                      files=json.dumps(extra.get("files", []), ensure_ascii=False))
        self._finish(job, status, error)

    def _maybe_auto_title(self, job: Job) -> None:
        """Apres la 1re reponse, un titre court et parlant (modele economique, quelques centimes de centime)."""
        if not self.cfg.get("auto_titles"):
            return
        msgs = self.store.messages(job.conv_id)
        if len(msgs) != 2 or msgs[1].status != "done":
            return
        first = msgs[0].content
        conv = self.store.conversation(job.conv_id)
        if not conv or not conv.title.startswith(" ".join(first.split())[:20]):
            return  # titre deja choisi (renomme a la main, mission programmee...)
        model = (self.cfg.get("model_eco") or "").strip()
        if not model or "pro" in model.split("-"):
            model = llm.FALLBACK_MODEL

        def work():
            try:
                key = credentials.get_api_key()
                if not key:
                    return
                prompt = [{"role": "system", "content": "Donne un titre de 2 a 5 mots, en francais, sans guillemets "
                                                        "ni point final, pour cette conversation."},
                          {"role": "user", "content": f"{first[:600]}\n---\n{msgs[1].content[:600]}"}]
                text, usage = llm.stream_chat(key, model, prompt, threading.Event(), lambda t: None)
                cost, known = self.pricing.cost_usd(model, usage.input_tokens, usage.output_tokens)
                self.store.add_usage(model, usage.input_tokens, usage.output_tokens, cost, known, job.conv_id)
                title = text.strip().strip('"«»').rstrip(".")[:60]
                if 2 <= len(title):
                    self._sig_title.emit(job.conv_id, title)
            except Exception:
                _log.info("Titre automatique impossible", exc_info=True)

        threading.Thread(target=work, daemon=True).start()

    @Slot(int, str)
    def _on_title(self, conv_id: int, title: str) -> None:
        self.store.rename_conversation(conv_id, title)
        self.conversations_changed.emit()

    def _finish(self, job: Job, status: str, error: str) -> None:
        job.finished = True
        text = self.live_text.pop(job.msg_id, None)
        self.live_steps.pop(job.msg_id, None)
        self._last_flush.pop(job.msg_id, None)
        if text is not None:
            self.store.update_message(job.msg_id, content=text)
        self.store.update_message(job.msg_id, status=status, error=error)
        if self.pending_permission is not None and self.pending_permission[0] == job.conv_id:
            self.pending_permission = None
            self.permission_cleared.emit()
        self.message_changed.emit(job.conv_id, job.msg_id)
        self.reply_done.emit(job.conv_id, job.msg_id, status)
        if status == "done":
            self._maybe_auto_title(job)
        if self._current is job:
            self._current = None
        if self._current is None and not self._queue:
            self.busy_changed.emit(False)
            self.activity.emit({"done": "Terminé", "stopped": "Arrêté", "error": "Erreur"}.get(status, ""))
        self._pump()

    def _check_budget_alerts(self) -> None:
        st = costs.budget_status(self.store, self.cfg.get("monthly_budget_eur"), self.cfg.get("usd_to_eur"))
        month = datetime.now().strftime("%Y-%m")
        sent: dict = self.cfg.get("budget_alerts_sent") or {}
        already = sent.get(month, [])
        fresh = costs.new_alerts(st.percent, already)
        if fresh:
            self.cfg.set("budget_alerts_sent", {month: sorted(set(already) | set(fresh))})
            self.budget_alert.emit(max(fresh), st.month_eur, st.budget_eur)

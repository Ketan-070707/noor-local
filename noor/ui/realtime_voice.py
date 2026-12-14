"""Conversation vocale naturelle avec Noor (API Realtime) : micro -> modele audio -> haut-parleur, en continu.

- Une connexion WebSocket dans un thread ; les evenements reviennent au fil Qt par un signal.
- Le micro n'est ouvert que pendant la conversation. Pendant que Noor parle, il n'est JAMAIS envoye a OpenAI
  (sinon Noor s'entendrait dans les haut-parleurs et se couperait tout seul). Avec l'option « Couper la parole
  en parlant », un detecteur local (noor/core/bargein.py) compare le micro a l'echo attendu de la voix de Noor :
  si Ketan parle nettement plus fort que cet echo, Noor se tait et l'ecoute (haut-parleurs ou casque).
- Les actions (fichiers, Internet, RAM...) passent par l'agent habituel : memes outils, memes autorisations.
- Tout est ecrit dans la discussion (ce que Ketan dit, ce que Noor repond, les actions).
"""
from __future__ import annotations

import base64
import json
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

from noor.core import credentials, llm
from noor.core import realtime as rt
from noor.core.audio import rms_level
from noor.core.bargein import BargeInDetector, linear_rms
from noor.core.store import DEFAULT_TITLE
from noor.system import log

_log = log.get("realtime")

IDLE_END_S = 40        # personne ne parle depuis 40 s : la conversation se termine (micro ferme)
MUTE_TAIL_S = 0.45     # micro rouvert un peu apres la fin de la voix de Noor (echo de la piece)
PREROLL_BYTES = 14400  # 300 ms de micro (24 kHz, 16 bits) gardes pour ne pas perdre le debut de ta phrase


def available() -> bool:
    try:
        import websockets.sync.client  # noqa: F401, PLC0415
        return True
    except Exception:
        return False


class RealtimeVoice(QObject):
    state_changed = Signal(str)          # "" | listening | thinking | speaking
    listening_changed = Signal(bool)
    level = Signal(float)
    status = Signal(str)
    conversation_changed = Signal(bool)
    failed = Signal(str)                 # connexion impossible : le controleur bascule sur la voix classique

    _sig_event = Signal(object)
    _sig_ready = Signal()
    _sig_fail = Signal(str)
    _sig_closed = Signal()

    def __init__(self, ctx, engine, conversation_id):
        super().__init__()
        self.ctx = ctx
        self.engine = engine
        self.conversation_id = conversation_id      # callable -> id de la discussion ou ecrire
        self.conversation = False
        self.listening = False
        self.state = ""
        self._ws = None
        self._send_lock = threading.Lock()
        self._conv = None
        self._source = self._src_io = None
        self._sink = self._sink_io = None
        self._in_fmt = (rt.RATE, 1, False)
        self._out_fmt = (rt.RATE, 1, False)
        self._out_queue = bytearray()
        self._out_bpms = 48.0
        self._play_end = 0.0
        self._mic_buf = bytearray()
        self._muted_until = 0.0
        self._last_activity = 0.0
        self._barge = BargeInDetector()      # couper la parole sans que Noor s'entende lui-meme
        self._preroll = bytearray()
        self._model = ""
        self._noise_ok = True
        self._end_after_playback = False
        self._responding = False
        # transcription -> messages de la discussion
        self._user_msgs: dict[str, int] = {}
        # coupure de parole
        self._item_id = ""
        self._item_bytes = 0
        # actions en cours : msg_id agent -> call_id
        self._calls: dict[int, str] = {}
        self._sig_event.connect(self._on_event)
        self._sig_ready.connect(self._on_ready)
        self._sig_fail.connect(self._on_fail)
        self._sig_closed.connect(self._on_closed)
        engine.reply_done.connect(self._on_agent_done)
        self._pump = QTimer(self, interval=20)
        self._pump.timeout.connect(self._feed_speaker)
        self._watch = QTimer(self, interval=500)
        self._watch.timeout.connect(self._check_idle)

    # ------------------------------------------------------------- etat
    def _set_state(self, st: str) -> None:
        if st != self.state:
            self.state = st
            self.state_changed.emit(st)
        on = st == "listening"
        if on != self.listening:
            self.listening = on
            self.listening_changed.emit(on)

    def toggle(self) -> None:
        if not self.conversation:
            self.start_conversation()
        elif self._is_speaking() or self._responding or self.state == "thinking":
            self.interrupt()
        else:
            self.end_conversation()

    # -------------------------------------------------------- connexion
    def start_conversation(self) -> None:
        if self.conversation:
            return
        key = credentials.get_api_key()
        if not key:
            self.status.emit("Ajoute ta clé API dans Réglages pour parler à Noor.")
            return
        problem = self.engine._budget_problem()
        if problem:
            self.status.emit(problem)
            return
        self.conversation = True
        self.conversation_changed.emit(True)
        self._conv = self.conversation_id()
        self._model = self.ctx.cfg.get("realtime_model") or rt.MODELS[0][0]
        self._set_state("thinking")
        self.status.emit("Connexion…")
        threading.Thread(target=self._run, args=(key,), daemon=True, name="noor-realtime").start()

    def _instructions(self) -> str:
        store = self.ctx.store
        mems = [m.text for m in store.relevant_memories("", 12)] if self.ctx.cfg.get("perm_memory") != "never" else []
        recent = [(m.role, m.content) for m in store.messages(self._conv)[-6:] if m.content] if self._conv else []
        return rt.instructions(llm.french_now(), mems, self.ctx.cfg.get("custom_instructions") or "", recent)

    def _run(self, key: str) -> None:
        try:
            from websockets.sync.client import connect  # noqa: PLC0415
            ws = connect(rt.URL.format(model=self._model), additional_headers={"Authorization": f"Bearer {key}"},
                         open_timeout=12, max_size=None)
        except Exception as exc:
            _log.warning("Connexion Realtime impossible : %s", exc)
            self._sig_fail.emit(f"Connexion impossible ({type(exc).__name__}).")
            return
        self._ws = ws
        # interrupt_response=False : le micro n'est jamais envoye pendant que Noor parle, la coupure est locale
        self._send(rt.session_update(self._model, self.ctx.cfg.get("realtime_voice") or "marin", self._instructions(),
                                     False, self._noise_ok))
        self._sig_ready.emit()
        try:
            for raw in ws:
                try:
                    self._sig_event.emit(json.loads(raw))
                except ValueError:
                    continue
        except Exception as exc:
            _log.info("Fin de connexion Realtime : %s", type(exc).__name__)
        self._sig_closed.emit()

    def _send(self, event: dict) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            with self._send_lock:
                ws.send(json.dumps(event))
        except Exception as exc:
            _log.info("Envoi impossible : %s", type(exc).__name__)

    def _on_ready(self) -> None:
        if not self.conversation:
            return
        if not self._open_audio():
            self.end_conversation()
            return
        self._last_activity = time.monotonic()
        self._watch.start()
        self._set_state("listening")
        self.status.emit("")

    def _on_fail(self, msg: str) -> None:
        self.conversation = False
        self.conversation_changed.emit(False)
        self._set_state("")
        self.failed.emit(msg)

    def _on_closed(self) -> None:
        if self.conversation:
            self.status.emit("Conversation coupée (connexion perdue).")
            self.end_conversation()

    def end_conversation(self) -> None:
        if not self.conversation and self._ws is None:
            return
        self.conversation = False
        self._watch.stop()
        self._close_audio()
        ws, self._ws = self._ws, None
        if ws is not None:
            threading.Thread(target=lambda: _safe_close(ws), daemon=True).start()
        self._responding = False
        self._end_after_playback = False
        self._set_state("")
        self.conversation_changed.emit(False)

    def shutdown(self) -> None:
        self.end_conversation()

    # ------------------------------------------------------------- audio
    def _open_audio(self) -> bool:
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QAudioSource, QMediaDevices  # noqa: PLC0415
        except Exception:
            self.status.emit("Module audio de Qt indisponible : relance l'installateur.")
            return False
        dev_in = QMediaDevices.defaultAudioInput()
        wanted = self.ctx.cfg.get("mic_device") or ""
        for d in QMediaDevices.audioInputs():
            if wanted and d.description() == wanted:
                dev_in = d
        if dev_in.isNull():
            self.status.emit("Aucun micro trouvé (Paramètres Windows > Confidentialité > Microphone).")
            return False

        def pick(dev):
            f = QAudioFormat()
            f.setSampleRate(rt.RATE)
            f.setChannelCount(1)
            f.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if not dev.isFormatSupported(f):
                f = dev.preferredFormat()
            is_float = f.sampleFormat() == QAudioFormat.SampleFormat.Float
            if f.sampleFormat() not in (QAudioFormat.SampleFormat.Int16, QAudioFormat.SampleFormat.Float):
                f.setSampleFormat(QAudioFormat.SampleFormat.Int16)
                is_float = False
            return f, (f.sampleRate(), max(1, f.channelCount()), is_float)

        fin, self._in_fmt = pick(dev_in)
        self._source = QAudioSource(dev_in, fin, self)
        self._src_io = self._source.start()
        if self._src_io is None:
            self.status.emit("Impossible d'ouvrir le micro.")
            return False
        self._src_io.readyRead.connect(self._read_mic)

        dev_out = QMediaDevices.defaultAudioOutput()
        fout, self._out_fmt = pick(dev_out)
        rate, ch, is_float = self._out_fmt
        self._out_bpms = rate * ch * (4 if is_float else 2) / 1000.0
        self._sink = QAudioSink(dev_out, fout, self)
        self._sink.setBufferSize(int(self._out_bpms * 400))
        self._sink.setVolume(float(self.ctx.cfg.get("tts_volume") or 0.9))
        self._sink_io = self._sink.start()
        self._pump.start()
        return True

    def _close_audio(self) -> None:
        self._pump.stop()
        for dev in (self._source, self._sink):
            try:
                if dev is not None:
                    dev.stop()
            except Exception:
                pass
        self._source = self._src_io = self._sink = self._sink_io = None
        self._out_queue = bytearray()
        self._play_end = 0.0
        self._mic_buf = bytearray()
        self._preroll = bytearray()

    def _read_mic(self) -> None:
        if self._src_io is None or self._ws is None:
            return
        raw = bytes(self._src_io.readAll())
        pcm = rt.to_api(raw, *self._in_fmt)
        lvl = rms_level(pcm)
        now = time.monotonic()
        if self._is_speaking() or now < self._muted_until:
            # Noor parle : rien ne part vers OpenAI. On garde juste les 300 dernieres ms (debut de ta phrase)
            # et, si l'option est active, on regarde si tu parles plus fort que l'echo de sa voix.
            self._preroll.extend(pcm)
            del self._preroll[:max(0, len(self._preroll) - PREROLL_BYTES)]
            if self.ctx.cfg.get("voice_barge_in") and self._barge.mic(now, linear_rms(pcm)):
                _log.info("Coupure de parole detectee (gain d'echo appris %.2f)", self._barge.gain)
                pre, self._preroll = bytes(self._preroll), bytearray()
                self.interrupt()
                if pre:
                    self._send({"type": "input_audio_buffer.append",
                                "audio": base64.b64encode(pre).decode("ascii")})
            return
        if self.state == "listening":
            self.level.emit(lvl)
        self._mic_buf.extend(pcm)
        if len(self._mic_buf) >= 4800:                     # envoi par paquets de 100 ms
            data, self._mic_buf = bytes(self._mic_buf), bytearray()
            self._send({"type": "input_audio_buffer.append", "audio": base64.b64encode(data).decode("ascii")})

    def _feed_speaker(self) -> None:
        if self._sink is None or self._sink_io is None:
            return
        now = time.monotonic()
        if self._out_queue:
            free = self._sink.bytesFree()
            frame = (4 if self._out_fmt[2] else 2) * self._out_fmt[1]
            n = min(free, len(self._out_queue))
            n -= n % frame
            if n > 0:
                data = bytes(self._out_queue[:n])
                written = self._sink_io.write(data)
                if written > 0:
                    del self._out_queue[:written]
                    # horloge de lecture : on sait quand la voix se termine sans dependre du pilote audio
                    start = max(now, self._play_end)
                    duration = written / self._out_bpms / 1000.0
                    self._play_end = start + duration
                    # le detecteur de coupure sait quel volume sort des haut-parleurs, et quand
                    self._barge.played(start, duration, linear_rms(data[:written], self._out_fmt[2]))
                    self.level.emit(0.25 + (0.6 * rms_level(data) if not self._out_fmt[2] else 0.3))
        if self._is_speaking():
            self._muted_until = now + MUTE_TAIL_S
            self._last_activity = now
            if self.state != "speaking":
                self._set_state("speaking")
        elif self.state == "speaking":
            if self._end_after_playback:
                self.end_conversation()
                return
            self._set_state("thinking" if (self._responding or self._calls) else "listening")

    def _buffered_ms(self) -> float:
        return len(self._out_queue) / self._out_bpms + max(0.0, self._play_end - time.monotonic()) * 1000.0

    def _is_speaking(self) -> bool:
        return self._buffered_ms() > 15

    def interrupt(self) -> None:
        """Couper la parole a Noor : sa voix s'arrete et il t'ecoute."""
        played_ms = max(0, int(self._item_bytes / 48.0 - self._buffered_ms()))
        self._out_queue = bytearray()
        self._play_end = 0.0
        if self._sink is not None:
            self._sink.reset()
            self._sink_io = self._sink.start()
        if self._responding:
            self._send({"type": "response.cancel"})
        if self._item_id:
            self._send({"type": "conversation.item.truncate", "item_id": self._item_id, "content_index": 0,
                        "audio_end_ms": played_ms})
            self._item_id = ""
        self._muted_until = 0.0
        self._barge.reset_run()
        self._last_activity = time.monotonic()
        self._set_state("listening")

    def _check_idle(self) -> None:
        if not self.conversation:
            return
        busy = self._is_speaking() or self._responding or self._calls
        if busy:
            self._last_activity = time.monotonic()
        elif time.monotonic() - self._last_activity > IDLE_END_S:
            self.status.emit("Conversation terminée (silence).")
            self.end_conversation()

    # ---------------------------------------------------------- evenements
    def _on_event(self, ev: dict) -> None:
        t = ev.get("type", "")
        if t == "response.output_audio.delta":
            pcm = base64.b64decode(ev.get("delta") or "")
            if ev.get("item_id") != self._item_id:
                self._item_id, self._item_bytes = ev.get("item_id", ""), 0
            self._item_bytes += len(pcm)
            self._out_queue.extend(rt.from_api(pcm, *self._out_fmt))
        elif t == "input_audio_buffer.speech_started":
            self._last_activity = time.monotonic()
            if self._is_speaking():          # Noor venait de reprendre la parole quand Ketan a commence : il se tait
                self.interrupt()
            self._set_state("listening")
        elif t == "input_audio_buffer.speech_stopped":
            self._set_state("thinking")
        elif t == "input_audio_buffer.committed":
            if self._conv and ev.get("item_id"):
                self._user_msgs[ev["item_id"]] = self._log("user", "…")
        elif t == "conversation.item.input_audio_transcription.completed":
            mid = self._user_msgs.pop(ev.get("item_id", ""), None)
            text = (ev.get("transcript") or "").strip() or "(inaudible)"
            if mid:
                self._update(mid, text)
        elif t == "response.created":
            self._responding = True
        elif t == "response.output_audio_transcript.done":
            text = (ev.get("transcript") or "").strip()
            if text:
                self._log("assistant", text)
        elif t == "response.done":
            self._responding = False
            resp = ev.get("response") or {}
            i, o, cost, known = rt.usage_cost(self._model, resp.get("usage") or {})
            if i or o:
                self.ctx.store.add_usage(self._model, i, o, cost, known, self._conv)
            for call_id, name, args in rt.function_calls(resp):
                self._run_tool(call_id, name, args)
            if not self._is_speaking() and not self._calls and self.state == "thinking":
                self._set_state("listening")
        elif t == "error":
            err = ev.get("error") or {}
            msg = str(err.get("message") or err)
            _log.warning("Realtime : %s", msg)
            if "noise_reduction" in msg and self._noise_ok:      # option non prise en charge : on la retire
                self._noise_ok = False
                self._send(rt.session_update(self._model, self.ctx.cfg.get("realtime_voice") or "marin",
                                             self._instructions(), False, False))
            elif err.get("code") not in ("response_cancel_not_active", "item_truncate_invalid_item_id"):
                self.status.emit("Voix : " + msg[:120])

    # ------------------------------------------------------------- outils
    def _run_tool(self, call_id: str, name: str, args: dict) -> None:
        if name == "terminer_conversation":
            self._send({"type": "conversation.item.create",
                        "item": {"type": "function_call_output", "call_id": call_id, "output": "ok"}})
            if self._is_speaking():
                self._end_after_playback = True
            else:
                QTimer.singleShot(600, self.end_conversation)
            return
        if name != "agir_sur_le_pc" or not self._conv:
            self._send({"type": "conversation.item.create",
                        "item": {"type": "function_call_output", "call_id": call_id, "output": "Outil inconnu."}})
            self._send({"type": "response.create"})
            return
        demande = (args.get("demande") or "").strip()
        aid = self.engine.send(self._conv, demande, voice=True, force_agent=True) if demande else None
        if aid is None:
            self._send({"type": "conversation.item.create",
                        "item": {"type": "function_call_output", "call_id": call_id, "output": "Demande vide."}})
            self._send({"type": "response.create"})
            return
        self._calls[aid] = call_id
        self._set_state("thinking")

    def _on_agent_done(self, _conv: int, msg_id: int, status: str) -> None:
        call_id = self._calls.pop(msg_id, None)
        if call_id is None or self._ws is None:
            return
        msg = self.ctx.store.message(msg_id)
        if status == "done" and msg:
            out = msg.content or "Fait."
            try:
                files = json.loads(getattr(msg, "files", "") or "[]")
            except ValueError:
                files = []
            if files:
                out += "\nFichiers : " + ", ".join(str(f) for f in files[:5])
        elif status == "stopped":
            out = "Action arrêtée par Ketan."
        else:
            out = "Échec : " + ((msg.error if msg else "") or "erreur inconnue")
        self._send({"type": "conversation.item.create",
                    "item": {"type": "function_call_output", "call_id": call_id, "output": out[:6000]}})
        self._send({"type": "response.create"})

    # ------------------------------------------------- journal dans le chat
    def _log(self, role: str, text: str) -> int:
        mid = self.ctx.store.add_message(self._conv, role, text, "done" if role == "assistant" else "sent",
                                         model=self._model if role == "assistant" else "")
        self.engine.message_added.emit(self._conv, mid)
        self.engine.conversations_changed.emit()
        return mid

    def _update(self, mid: int, text: str) -> None:
        self.ctx.store.update_message(mid, content=text)
        conv = self.ctx.store.conversation(self._conv)
        if conv and conv.title == DEFAULT_TITLE and text != "(inaudible)":
            self.ctx.store.rename_conversation(self._conv, "Vocal : " + " ".join(text.split())[:40])
            self.engine.conversations_changed.emit()
        self.engine.message_changed.emit(self._conv, mid)


def _safe_close(ws) -> None:
    try:
        ws.close()
    except Exception:
        pass

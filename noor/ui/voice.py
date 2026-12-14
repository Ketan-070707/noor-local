"""Mode conversation vocale de Noor (facon mode vocal de ChatGPT).

Boucle : j'ecoute -> je transcris -> Noor repond (style oral) -> chaque phrase est lue DES qu'elle est prete
(pas besoin d'attendre la fin de la reponse) -> j'ecoute de nouveau -> ... jusqu'a « au revoir », un silence
prolonge, Stop ou Echap. On peut couper la parole a Noor (raccourci, clic sur la pilule ou sur le micro).

Le micro n'est ouvert QUE pendant l'ecoute : en dehors, aucun son n'est capte ni envoye.
Tout le reseau se fait dans des threads : l'interface ne gele jamais.
"""
from __future__ import annotations

import queue
import re
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal

from noor.core import audio, credentials, llm
from noor.system import log, paths

_log = log.get("voice")

MAX_SECONDS = 60          # securite : jamais plus d'une minute d'ecoute d'affilee
SILENCE_END_S = 1.3       # fin de phrase detectee apres 1,3 s de silence
SPEECH_LEVEL = 0.09       # niveau au-dessus duquel on considere que tu parles
IDLE_END_S = 9            # en conversation : 9 s sans parole -> la conversation se termine


class VoiceController(QObject):
    # etat : "" (inactif) | "listening" | "thinking" | "speaking"
    state_changed = Signal(str)
    listening_changed = Signal(bool)
    level = Signal(float)              # 0..1 pendant l'ecoute (onde de la pilule)
    status = Signal(str)               # messages courts (« Je n'ai rien entendu », erreurs...)
    utterance = Signal(str, bool)      # texte reconnu, en mode conversation ?
    conversation_changed = Signal(bool)

    _sig_text = Signal(str)
    _sig_error = Signal(str)
    _sig_clip = Signal(int, str)       # generation, chemin du MP3 pret

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.conversation = False
        self.state = ""
        self.listening = False
        self._source = None
        self._io = None
        self._buf = bytearray()
        self._rate = 16000
        self._float = False
        self._started = 0.0
        self._last_voice = 0.0
        self._heard = False
        # lecture en flux
        self._gen = 0                  # incremente a chaque interruption : les vieux morceaux sont ignores
        self._spoken_upto = 0
        self._reply_done = True
        self._clips: list[str] = []
        self._pending_tts = 0
        self._tts_queue: queue.Queue = queue.Queue()
        self._player = None
        self._out = None
        self._sapi = None
        self._sig_text.connect(self._on_text)
        self._sig_error.connect(self._on_error)
        self._sig_clip.connect(self._on_clip)
        self._tick = QTimer(self, interval=100)
        self._tick.timeout.connect(self._check_silence)
        threading.Thread(target=self._tts_worker, daemon=True, name="noor-tts").start()

    # ------------------------------------------------------------- etat global
    def _set_state(self, st: str) -> None:
        if st != self.state:
            self.state = st
            self.state_changed.emit(st)

    def toggle(self) -> None:
        """Raccourci / bouton micro : demarrer, envoyer ce que je dis, ou couper la parole a Noor."""
        if self.listening:
            self.stop_listening()
        elif self.state == "speaking" or (self.conversation and self.state == "thinking"):
            self.interrupt()
        elif self.conversation:
            self.start_listening()
        else:
            self.start_conversation()

    def start_conversation(self) -> None:
        self.conversation = True
        self.conversation_changed.emit(True)
        self.start_listening()

    def end_conversation(self, say_bye: bool = False) -> None:
        was = self.conversation
        self.conversation = False
        self.stop_listening(discard=True)
        if not say_bye:
            self.stop_speaking()
        self._set_state("speaking" if say_bye else "")
        if was:
            self.conversation_changed.emit(False)
            self.status.emit("Conversation terminée")
        if say_bye:
            self.speak("À plus tard !")

    def interrupt(self) -> None:
        """Couper la parole a Noor et l'ecouter tout de suite."""
        self.stop_speaking()
        self.ctx.action("stop_reply")
        if self.conversation:
            self.start_listening()

    # ------------------------------------------------------------------- ecoute
    def start_listening(self) -> None:
        if self.listening:
            return
        self.stop_speaking()
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices  # noqa: PLC0415
        except Exception:
            self._on_error("Module audio de Qt indisponible : relance l'installateur.")
            return
        dev = QMediaDevices.defaultAudioInput()
        wanted = self.ctx.cfg.get("mic_device") or ""
        for d in QMediaDevices.audioInputs():
            if wanted and d.description() == wanted:
                dev = d
        if dev.isNull():
            self._on_error("Aucun micro trouvé. Vérifie Paramètres Windows > Confidentialité > Microphone.")
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(16000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()
            fmt.setChannelCount(1)
        self._rate = fmt.sampleRate()
        self._float = fmt.sampleFormat() == QAudioFormat.SampleFormat.Float
        self._source = QAudioSource(dev, fmt, self)
        self._buf = bytearray()
        self._io = self._source.start()
        if self._io is None:
            self._on_error("Impossible d'ouvrir le micro (autorisé dans les paramètres Windows ?).")
            return
        self._io.readyRead.connect(self._read)
        self._started = time.monotonic()
        self._last_voice = self._started
        self._heard = False
        self.listening = True
        self._tick.start()
        self.listening_changed.emit(True)
        self._set_state("listening")

    def _read(self) -> None:
        if self._io is None:
            return
        data = bytes(self._io.readAll())
        if self._float:
            data = audio.float32_to_int16(data)
        self._buf.extend(data)
        lvl = audio.rms_level(data)
        self.level.emit(lvl)
        if lvl > SPEECH_LEVEL:
            self._heard = True
            self._last_voice = time.monotonic()

    def _check_silence(self) -> None:
        now = time.monotonic()
        if now - self._started > MAX_SECONDS:
            self.stop_listening()
        elif self._heard and now - self._last_voice > SILENCE_END_S:
            self.stop_listening()
        elif not self._heard and now - self._started > (IDLE_END_S if self.conversation else 8):
            self.stop_listening(discard=True)
            if self.conversation:
                self.end_conversation()
            else:
                self.status.emit("Je n'ai rien entendu.")

    def stop_listening(self, discard: bool = False) -> None:
        if not self.listening:
            return
        self.listening = False
        self._tick.stop()
        try:
            if self._source is not None:
                self._source.stop()
        except Exception:
            pass
        self._source = None
        self._io = None
        self.listening_changed.emit(False)
        pcm = bytes(self._buf)
        self._buf = bytearray()
        if discard or len(pcm) < self._rate * 2 * 0.4:   # moins de 0,4 s : rien a transcrire
            self._set_state("")
            return
        self._set_state("thinking")
        threading.Thread(target=self._transcribe, args=(pcm, self._rate), daemon=True).start()

    def _transcribe(self, pcm: bytes, rate: int) -> None:
        try:
            key = credentials.get_api_key()
            if not key:
                raise llm.LLMError("Ajoute ta clé API dans Réglages pour utiliser la voix.")
            folder = paths.data_dir() / "voice"
            folder.mkdir(parents=True, exist_ok=True)
            wav = folder / "derniere_ecoute.wav"
            audio.write_wav(wav, pcm, rate)
            text, model = audio.transcribe(key, wav)
            self.ctx.store.add_usage(model, 0, 0, audio.duration_s(wav) / 60 * audio.STT_USD_PER_MIN, True, None)
            self._sig_text.emit(text)
        except llm.LLMError as exc:
            self._sig_error.emit(exc.user_message)
        except Exception as exc:
            _log.exception("Transcription")
            self._sig_error.emit(f"Transcription impossible : {type(exc).__name__}")

    def _on_text(self, text: str) -> None:
        text = text.strip()
        if not text:
            if self.conversation:
                self.start_listening()          # rien compris : on reecoute sans casser la conversation
            else:
                self._set_state("")
                self.status.emit("Je n'ai pas compris.")
            return
        if self.conversation and audio.is_goodbye(text):
            self.end_conversation(say_bye=True)
            return
        # preparation de la lecture en flux de la reponse qui arrive
        self._gen += 1
        self._spoken_upto = 0
        self._reply_done = False
        self._set_state("thinking")
        self.utterance.emit(text, self.conversation)

    def _on_error(self, msg: str) -> None:
        self.status.emit(msg)
        _log.warning("Voix : %s", msg)
        self._set_state("")
        if self.conversation:
            self.conversation = False
            self.conversation_changed.emit(False)

    # ------------------------------------------- lecture en flux de la reponse
    def feed_reply(self, text: str, done: bool) -> None:
        """Texte (cumule) de la reponse en cours : les phrases completes partent a la synthese tout de suite,
        sans attendre la fin de la reponse (c'est ce qui rend la conversation fluide)."""
        if self._reply_done:
            return
        pending = text[self._spoken_upto:]
        cut = audio.ready_cut(pending, done)
        if cut:
            self._spoken_upto += cut
            self._queue_tts(pending[:cut])
        if done:
            self._reply_done = True
            self._maybe_listen_again()

    def _queue_tts(self, text: str) -> None:
        say = audio.speakable(text, limit=600)
        if not say or not re.search(r"\w", say):
            return
        self._pending_tts += 1
        self._set_state("speaking")
        self._tts_queue.put((self._gen, say))

    def _tts_worker(self) -> None:
        while True:
            gen, text = self._tts_queue.get()
            if gen != self._gen:
                self._sig_clip.emit(gen, "")
                continue
            path = "sapi:" + text            # sans cle ou sans Internet : voix de Windows
            try:
                key = credentials.get_api_key()
                if key:
                    out = Path(tempfile.gettempdir()) / f"noor_voix_{int(time.time() * 1000)}.mp3"
                    model = audio.synthesize(key, text, self.ctx.cfg.get("tts_voice") or "nova", out)
                    self.ctx.store.add_usage(model, 0, 0, len(text) / 1000 * audio.TTS_USD_PER_1K_CHARS, True, None)
                    path = str(out)
            except Exception as exc:
                _log.warning("Synthese en ligne impossible (%s)", type(exc).__name__)
                path = "sapi:" + text
            self._sig_clip.emit(gen, path)

    def _on_clip(self, gen: int, path: str) -> None:
        self._pending_tts = max(0, self._pending_tts - 1)
        if gen != self._gen or not path:
            self._maybe_listen_again()
            return
        self._clips.append(path)
        if not self._is_playing():
            self._play_next()

    def _is_playing(self) -> bool:
        if self._sapi is not None and self._sapi.poll() is None:
            return True
        if self._player is None:
            return False
        from PySide6.QtMultimedia import QMediaPlayer  # noqa: PLC0415
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _play_next(self) -> None:
        if not self._clips:
            self._maybe_listen_again()
            return
        path = self._clips.pop(0)
        self._set_state("speaking")
        if path.startswith("sapi:"):  # repli hors ligne : voix de Windows
            self._sapi = audio.speak_windows(path[5:])
            QTimer.singleShot(300, self._poll_sapi)
            return
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer  # noqa: PLC0415
        except Exception:
            return
        if self._player is None:
            self._player = QMediaPlayer(self)
            self._out = QAudioOutput(self)
            self._player.setAudioOutput(self._out)
            self._player.mediaStatusChanged.connect(self._on_media_status)
        self._out.setVolume(float(self.ctx.cfg.get("tts_volume") or 0.9))
        self._player.setSource(QUrl.fromLocalFile(path))
        self._player.play()

    def _poll_sapi(self) -> None:
        if self._sapi is not None and self._sapi.poll() is None:
            QTimer.singleShot(300, self._poll_sapi)
        else:
            self._sapi = None
            self._play_next()

    def _on_media_status(self, st) -> None:
        from PySide6.QtMultimedia import QMediaPlayer  # noqa: PLC0415
        if st in (QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.InvalidMedia):
            self._play_next()

    def _maybe_listen_again(self) -> None:
        """Quand Noor a fini de parler : en conversation, on reecoute tout de suite."""
        if self._reply_done and not self._clips and self._pending_tts == 0 and not self._is_playing():
            if self.conversation and not self.listening:
                QTimer.singleShot(250, self.start_listening)
            elif not self.listening:
                self._set_state("")

    def speak(self, text: str) -> None:
        """Lecture simple d'un texte complet (reponse tapee lue a voix haute, test de la voix)."""
        self.stop_speaking()
        self._gen += 1
        self._spoken_upto = 0
        self._reply_done = False
        self.feed_reply(text, done=True)

    def stop_speaking(self) -> None:
        self._gen += 1
        self._clips.clear()
        self._reply_done = True
        if self._player is not None:
            self._player.stop()
        if self._sapi is not None and self._sapi.poll() is None:
            self._sapi.kill()
        self._sapi = None
        if self.state == "speaking" and not self.listening:
            self._set_state("")

    def release_audio(self) -> None:
        """Libere le lecteur audio quand la voix ne sert pas (economie de memoire)."""
        if self._player is not None and not self._is_playing() and not self.listening:
            self._player.stop()
            self._player.setSource(QUrl())
            self._player.deleteLater()
            self._out.deleteLater()
            self._player = self._out = None

    def shutdown(self) -> None:
        self.conversation = False
        self.stop_listening(discard=True)
        self.stop_speaking()

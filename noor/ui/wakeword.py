"""« Hey Noor » : mot d'eveil detecte HORS LIGNE (Vosk, modele francais leger de ~40 Mo).

Desactive par defaut. Une fois active, le micro reste ouvert en permanence, mais le son est analyse
uniquement sur le PC : rien n'est envoye sur Internet tant que « Hey Noor » n'est pas reconnu.
Quand c'est reconnu, la conversation vocale demarre (et le detecteur se met en pause pendant celle-ci).
La pilule affiche un point orange tant que l'ecoute du mot d'eveil est active.
"""
from __future__ import annotations

import json
import queue
import threading
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from noor.system import log, paths

_log = log.get("wakeword")

MODEL_NAME = "vosk-model-small-fr-0.22"
MODEL_URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"
RATE = 16000

from noor.core.wake import is_wake  # noqa: E402,F401  (reexport)


def model_dir() -> Path:
    return paths.data_dir() / "models" / MODEL_NAME


def available() -> bool:
    try:
        import vosk  # noqa: F401, PLC0415
        return True
    except Exception:
        return False


class WakeWord(QObject):
    detected = Signal()
    heard = Signal(str)          # mode test : ce que le detecteur entend (phrases courtes)
    status = Signal(str)
    active_changed = Signal(bool)
    _sig_ready = Signal()
    _sig_wake = Signal()
    _sig_fail = Signal(str)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.active = False
        self.paused = False
        self._source = self._io = None
        self._fmt = (RATE, 1, False)
        self._q: queue.Queue = queue.Queue(maxsize=200)
        self._worker = None
        self._stop = threading.Event()
        self.testing = False
        self._sig_ready.connect(self._open_mic)
        self._sig_wake.connect(self.detected.emit)
        self._sig_fail.connect(self._on_fail)

    # ------------------------------------------------------------- marche/arret
    def set_enabled(self, on: bool) -> None:
        if on and not self.active:
            self.start()
        elif not on and self.active:
            self.stop()

    def start(self) -> None:
        if not available():
            self.status.emit("« Hey Noor » : module vosk absent. Relance l'installateur.")
            self.ctx.cfg.set("wake_word", False)
            return
        self.active = True
        self._stop.clear()
        if model_dir().exists():
            self._sig_ready.emit()
        else:
            self.status.emit("« Hey Noor » : téléchargement du modèle vocal (40 Mo)…")
            threading.Thread(target=self._download, daemon=True).start()

    def stop(self) -> None:
        self.active = False
        self._stop.set()
        self._close_mic()
        self.active_changed.emit(False)

    def pause(self, on: bool) -> None:
        """Pause pendant une conversation vocale (le micro sert alors a la conversation)."""
        if on == self.paused:
            return
        self.paused = on
        if not self.active:
            return
        if on:
            self._close_mic()
        elif model_dir().exists():
            self._open_mic()

    def _on_fail(self, msg: str) -> None:
        self.status.emit(msg)
        self.stop()
        self.ctx.cfg.set("wake_word", False)

    def _download(self) -> None:
        try:
            import httpx  # noqa: PLC0415
            dest = model_dir().parent
            dest.mkdir(parents=True, exist_ok=True)
            tmp = dest / (MODEL_NAME + ".zip.part")
            with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=60) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_bytes(1 << 16):
                        if self._stop.is_set():
                            raise RuntimeError("annulé")
                        f.write(chunk)
            with zipfile.ZipFile(tmp) as z:
                for name in z.namelist():
                    target = (dest / name).resolve()
                    if not str(target).startswith(str(dest.resolve())):   # archive piegee : refus
                        raise RuntimeError("archive invalide")
                z.extractall(dest)
            tmp.unlink(missing_ok=True)
            self.status.emit("« Hey Noor » est prêt.")
            self._sig_ready.emit()
        except Exception as exc:
            _log.warning("Telechargement du modele : %s", exc)
            self._sig_fail.emit(f"« Hey Noor » : téléchargement impossible ({type(exc).__name__}).")

    # ------------------------------------------------------------------- micro
    def _open_mic(self) -> None:
        if not self.active or self.paused or self._io is not None:
            return
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices  # noqa: PLC0415
        except Exception:
            self._sig_fail.emit("« Hey Noor » : module audio indisponible.")
            return
        dev = QMediaDevices.defaultAudioInput()
        wanted = self.ctx.cfg.get("mic_device") or ""
        for d in QMediaDevices.audioInputs():
            if wanted and d.description() == wanted:
                dev = d
        if dev.isNull():
            self._sig_fail.emit("« Hey Noor » : aucun micro trouvé.")
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()
        self._fmt = (fmt.sampleRate(), max(1, fmt.channelCount()), fmt.sampleFormat() == QAudioFormat.SampleFormat.Float)
        self._source = QAudioSource(dev, fmt, self)
        self._io = self._source.start()
        if self._io is None:
            self._sig_fail.emit("« Hey Noor » : impossible d'ouvrir le micro.")
            return
        self._io.readyRead.connect(self._read)
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._recognize, daemon=True, name="noor-wake")
            self._worker.start()
        self.active_changed.emit(True)

    def _close_mic(self) -> None:
        try:
            if self._source is not None:
                self._source.stop()
        except Exception:
            pass
        self._source = self._io = None
        if self.active and self.paused:
            self.active_changed.emit(False)

    def _read(self) -> None:
        if self._io is None:
            return
        raw = bytes(self._io.readAll())
        try:
            self._q.put_nowait(raw)
        except queue.Full:
            pass

    def start_test(self) -> None:
        """Pendant 15 s, affiche ce que le detecteur entend (pour l'ajuster a ta voix)."""
        self.testing = True
        if not self.active:
            self.start()
        from PySide6.QtCore import QTimer  # noqa: PLC0415
        QTimer.singleShot(15000, self._end_test)

    def _end_test(self) -> None:
        self.testing = False
        if not self.ctx.cfg.get("wake_word"):
            self.stop()

    def _recognize(self) -> None:
        try:
            self._recognize_loop()
        except Exception:
            _log.exception("Detection du mot d'eveil arretee")
            self._sig_fail.emit("« Hey Noor » s'est arrêté (erreur). Réactive-le dans Réglages > Voix.")

    def _recognize_loop(self) -> None:
        import array  # noqa: PLC0415

        from noor.core.realtime import to_api  # noqa: PLC0415
        try:
            import vosk  # noqa: PLC0415
            vosk.SetLogLevel(-1)
            model = vosk.Model(str(model_dir()))
            rec = vosk.KaldiRecognizer(model, RATE)
        except Exception as exc:
            _log.warning("Vosk : %s", exc)
            self._sig_fail.emit("« Hey Noor » : modèle vocal illisible.")
            return
        _log.info("Ecoute du mot d'eveil active (micro %s Hz, %s canal(aux), %s)", *self._fmt)
        chunks = 0
        while not self._stop.is_set():
            try:
                raw = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            chunks += 1
            if chunks == 200:
                _log.info("Mot d'eveil : le micro envoie bien du son")
            rate, ch, is_float = self._fmt
            if (rate, ch, is_float) != (RATE, 1, False):
                pcm24 = to_api(raw, rate, ch, is_float)
                a = array.array("h")
                a.frombytes(pcm24)
                raw = array.array("h", (a[int(i * 1.5)] for i in range(int(len(a) / 1.5)))).tobytes()
            if rec.AcceptWaveform(raw):
                text = json.loads(rec.Result() or "{}").get("text", "")
                self._check(text, final=True)
            else:
                part = json.loads(rec.PartialResult() or "{}").get("partial", "")
                if self._check(part, final=False):
                    rec.Reset()

    def _check(self, text: str, final: bool) -> bool:
        if not text:
            return False
        if final and self.testing and len(text.split()) <= 6:
            self.heard.emit(text)
        if is_wake(text, self.ctx.cfg.get("wake_custom") or []):
            _log.info("Mot d'eveil reconnu")
            if not self.testing:
                self._sig_wake.emit()
            else:
                self.heard.emit("✓ reconnu : " + text)
            return True
        return False

"""Voix : transcription (parole -> texte) et synthese vocale (texte -> parole). Sans Qt, testable.

- Transcription : API OpenAI (gpt-4o-mini-transcribe, repli whisper-1), en francais.
- Synthese : API OpenAI (gpt-4o-mini-tts, repli tts-1) ; repli hors ligne : voix Windows (SAPI) via PowerShell.
- Les WAV sont ecrits avec le module standard `wave` (aucune dependance en plus).
"""
from __future__ import annotations

import array
import math
import re
import subprocess
import sys
import wave
from pathlib import Path

from noor.core import llm
from noor.system import log

_log = log.get("audio")

STT_MODELS = ("gpt-4o-mini-transcribe", "whisper-1")
TTS_MODELS = ("gpt-4o-mini-tts", "tts-1")
VOICES = ["nova", "shimmer", "coral", "sage", "alloy", "ash", "echo", "fable", "onyx"]

# Tarifs approximatifs (dollars) utilises pour le suivi du budget, marques comme estimations.
STT_USD_PER_MIN = 0.003
TTS_USD_PER_1K_CHARS = 0.015

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def write_wav(path: Path, pcm16: bytes, rate: int, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm16)


def float32_to_int16(raw: bytes) -> bytes:
    f = array.array("f")
    f.frombytes(raw[: len(raw) - len(raw) % 4])
    return array.array("h", (int(max(-1.0, min(1.0, x)) * 32767) for x in f)).tobytes()


def rms_level(pcm16: bytes) -> float:
    """Niveau sonore entre 0 et 1 (echelle racine pour un affichage vivant)."""
    a = array.array("h")
    a.frombytes(pcm16[: len(pcm16) - len(pcm16) % 2])
    if not a:
        return 0.0
    step = max(1, len(a) // 400)
    sample = a[::step]
    rms = math.sqrt(sum(x * x for x in sample) / len(sample)) / 32768
    return min(1.0, math.sqrt(rms * 4))


def duration_s(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


def transcribe(api_key: str, wav_path: Path) -> tuple[str, str]:
    """Renvoie (texte, modele utilise)."""
    client = llm._client(api_key)
    last_exc = None
    for model in STT_MODELS:
        try:
            with open(wav_path, "rb") as f:
                res = client.audio.transcriptions.create(model=model, file=f, language="fr")
            return (getattr(res, "text", "") or "").strip(), model
        except Exception as exc:  # modele indisponible -> on essaie le suivant
            last_exc = exc
            if "model" not in str(exc).lower() and "404" not in str(exc):
                break
    raise llm._map_error(last_exc) if last_exc else llm.LLMError("Transcription impossible.")


_MD = [(re.compile(r"```.*?```", re.S), " (voir le code à l'écran) "), (re.compile(r"`([^`]*)`"), r"\1"),
       (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""), (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
       (re.compile(r"^\s{0,3}#{1,6}\s*", re.M), ""), (re.compile(r"[*_]{1,3}([^*_]+)[*_]{1,3}"), r"\1"),
       (re.compile(r"^\s*[-*+]\s+", re.M), ""), (re.compile(r"\|"), " "), (re.compile(r"https?://\S+"), "le lien")]


def speakable(text: str, limit: int = 700) -> str:
    """Texte a lire : sans Markdown ni liens, coupe proprement a la fin d'une phrase."""
    out = text
    for pat, rep in _MD:
        out = pat.sub(rep, out)
    out = re.sub(r"\s+", " ", out).strip()
    if len(out) <= limit:
        return out
    cut = out[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: end + 1] if end > limit // 3 else cut) + " La suite est à l'écran."


_BOUNDARY = re.compile(r"[.!?…:](?=\s)|\n")


_GOODBYE = re.compile(r"^\s*(au revoir|bye|stop|arr[eê]te|c'?est tout|merci,? c'?est (tout|bon)|"
                      r"[aà] plus|bonne nuit|fin de (la )?conversation)\W*$", re.I)


def is_goodbye(text: str) -> bool:
    """Phrase qui termine la conversation vocale (« au revoir », « c'est tout »...)."""
    return bool(_GOODBYE.match(text or ""))


def ready_cut(pending: str, done: bool, min_len: int = 40) -> int:
    """Combien de caracteres du texte en attente peuvent etre lus maintenant :
    jusqu'a la derniere fin de phrase (au moins `min_len` caracteres), ou tout si la reponse est finie."""
    if done:
        return len(pending)
    cut = 0
    for m in _BOUNDARY.finditer(pending):
        cut = m.end()
    return cut if cut >= min_len else 0


def synthesize(api_key: str, text: str, voice: str, out_path: Path) -> str:
    """Ecrit un MP3 ; renvoie le modele utilise."""
    client = llm._client(api_key)
    last_exc = None
    for model in TTS_MODELS:
        try:
            kwargs = dict(model=model, voice=voice if voice in VOICES else "nova", input=text, response_format="mp3")
            if model.startswith("gpt-4o"):
                kwargs["instructions"] = "Parle en français, d'un ton naturel, chaleureux et dynamique."
            res = client.audio.speech.create(**kwargs)
            out_path.write_bytes(res.content)
            return model
        except Exception as exc:
            last_exc = exc
            if "model" not in str(exc).lower() and "404" not in str(exc) and "instructions" not in str(exc).lower():
                break
    raise llm._map_error(last_exc) if last_exc else llm.LLMError("Synthèse vocale impossible.")


def speak_windows(text: str) -> subprocess.Popen | None:
    """Repli hors ligne : voix francaise de Windows. Renvoie le processus (pour pouvoir l'arreter)."""
    if sys.platform != "win32":
        return None
    safe = text.replace("'", "''")
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'fr*' } | "
              "Select-Object -First 1; if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
              f"$s.Speak('{safe}')")
    return subprocess.Popen(["powershell", "-NoProfile", "-Command", script], creationflags=NO_WINDOW)

"""Conversation vocale naturelle (API Realtime d'OpenAI) : la partie sans interface, testable.

Le modele ecoute et parle directement en audio (pas de « je transcris puis je lis un texte ») :
voix naturelle, reponse en moins d'une seconde, intonation, on peut se couper la parole.
Pour agir sur le PC, il appelle l'outil `agir_sur_le_pc`, qui confie la demande a l'agent habituel de Noor
(memes outils, memes autorisations), puis il resume le resultat a l'oral.
"""
from __future__ import annotations

import array
import json
import sys

URL = "wss://api.openai.com/v1/realtime?model={model}"
RATE = 24000  # PCM 16 bits mono 24 kHz : format natif de l'API

MODELS = [
    ("gpt-realtime-2.1-mini", "rapide · économique (~2 centimes la minute)"),
    ("gpt-realtime-2.1", "plus intelligent · ~3 fois plus cher"),
]
VOICES = ["marin", "cedar", "coral", "sage", "shimmer", "alloy", "ash", "ballad", "echo", "verse"]

# USD par million de jetons : (texte entree, texte cache, audio entree, audio cache, texte sortie, audio sortie)
PRICES = {
    "gpt-realtime-2.1-mini": (0.60, 0.06, 10.0, 0.30, 2.40, 20.0),
    "gpt-realtime-2.1": (4.00, 0.40, 32.0, 0.40, 24.0, 64.0),
}

TOOLS = [
    {
        "type": "function",
        "name": "agir_sur_le_pc",
        "description": (
            "Fait reellement quelque chose pour Ketan avec les outils de Noor : fichiers et dossiers, documents "
            "(Word, Excel, PowerPoint, PDF), recherche Internet et actualite (meteo, prix, horaires, resultats), "
            "ouvrir ou fermer des applications, optimiser le PC (RAM, nettoyage, demarrage), infos du PC, "
            "souvenirs, missions programmees, code Python. Utilise-le pour TOUTE action ou info a jour : "
            "ne pretends jamais avoir fait une action sans cet outil."),
        "parameters": {
            "type": "object",
            "properties": {"demande": {
                "type": "string",
                "description": "La demande complete et autonome, en francais, avec tous les details utiles."}},
            "required": ["demande"],
        },
    },
    {
        "type": "function",
        "name": "terminer_conversation",
        "description": "Termine la conversation vocale quand Ketan dit au revoir ou qu'il a fini. Dis d'abord au revoir.",
        "parameters": {"type": "object", "properties": {}},
    },
]

PROMPT = """Tu es Noor, l'assistant personnel de Ketan (etudiant ingenieur en 2e annee a l'IPSA, aeronautique).
Vous discutez A L'ORAL, en direct, comme deux personnes au telephone.

Facon de parler :
- Francais naturel, chaleureux, detendu, un peu d'humour quand ca colle. Tutoie Ketan.
- Reponses COURTES : une a trois phrases en general. Pas de listes, pas de titres, pas de lecture de texte.
- Une idee a la fois ; s'il veut plus, il demandera. Relance parfois avec une petite question.
- Dis les nombres et formules simplement (« x au carre », « environ trois gigas »).
- Si tu n'as pas bien compris ou si ca ressemble a du bruit, une video ou de la musique en fond, ou a une
  phrase qui ne t'est pas adressee, dis juste « Pardon, tu disais ? » ou reste tres bref : ne reagis pas au contenu.

Actions :
- Pour toute action sur le PC ou info a jour, appelle agir_sur_le_pc. Juste avant, dis en quelques mots ce que
  tu vas faire (« Je regarde ca. »). Ensuite resume le resultat en une ou deux phrases, avec les chiffres utiles.
- Si Ketan dit au revoir ou qu'il a fini : dis au revoir brievement puis appelle terminer_conversation.

Contexte : {now}.
{memories}{custom}"""


def instructions(now: str, memories: list[str], custom: str = "", recent: list[tuple[str, str]] | None = None) -> str:
    mem = ""
    if memories:
        mem = "Ce que tu sais de Ketan :\n" + "\n".join(f"- {m}" for m in memories[:12]) + "\n"
    if recent:
        mem += "Derniers echanges de la discussion en cours :\n" + "\n".join(
            f"{'Ketan' if r == 'user' else 'Noor'} : {t[:300]}" for r, t in recent[-6:]) + "\n"
    cus = f"Consignes personnelles de Ketan : {custom.strip()}\n" if custom and custom.strip() else ""
    return PROMPT.format(now=now, memories=mem, custom=cus)


def session_update(model: str, voice: str, instr: str, barge_in: bool, noise_reduction: bool = True) -> dict:
    audio_in: dict = {
        "format": {"type": "audio/pcm", "rate": RATE},
        "transcription": {"model": "gpt-4o-mini-transcribe", "language": "fr"},
        "turn_detection": {"type": "semantic_vad", "eagerness": "auto", "create_response": True,
                           "interrupt_response": bool(barge_in)},
    }
    if noise_reduction:
        audio_in["noise_reduction"] = {"type": "near_field"}  # attenue les sons lointains (video, musique)
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": model,
            "output_modalities": ["audio"],
            "audio": {"input": audio_in,
                      "output": {"format": {"type": "audio/pcm", "rate": RATE}, "voice": voice or "marin"}},
            "instructions": instr,
            "tools": TOOLS,
            "tool_choice": "auto",
        },
    }


def usage_cost(model: str, usage: dict) -> tuple[int, int, float, bool]:
    """(jetons entree, jetons sortie, cout USD, prix connu) d'un response.done."""
    usage = usage or {}
    ind = usage.get("input_token_details") or {}
    outd = usage.get("output_token_details") or {}
    cached = ind.get("cached_tokens_details") or {}
    c_text, c_audio = int(cached.get("text_tokens") or 0), int(cached.get("audio_tokens") or 0)
    t_in = max(0, int(ind.get("text_tokens") or 0) - c_text)
    a_in = max(0, int(ind.get("audio_tokens") or 0) - c_audio)
    t_out, a_out = int(outd.get("text_tokens") or 0), int(outd.get("audio_tokens") or 0)
    known = model in PRICES
    p = PRICES.get(model) or PRICES["gpt-realtime-2.1"]  # prix inconnu : on compte large
    cost = (t_in * p[0] + c_text * p[1] + a_in * p[2] + c_audio * p[3] + t_out * p[4] + a_out * p[5]) / 1e6
    return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), cost, known


def function_calls(response: dict) -> list[tuple[str, str, dict]]:
    """[(call_id, nom, arguments)] presents dans un response.done."""
    out = []
    for item in (response or {}).get("output") or []:
        if item.get("type") == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {}
            out.append((item.get("call_id", ""), item.get("name", ""), args if isinstance(args, dict) else {}))
    return out


# ------------------------------------------------------------ conversion audio (sans numpy)
def _samples(raw: bytes, is_float: bool) -> array.array:
    if is_float:
        f = array.array("f")
        f.frombytes(raw[: len(raw) - len(raw) % 4])
        if sys.byteorder == "big":
            f.byteswap()
        return array.array("h", (max(-32768, min(32767, int(x * 32767))) for x in f))
    a = array.array("h")
    a.frombytes(raw[: len(raw) - len(raw) % 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def to_api(raw: bytes, rate: int, channels: int, is_float: bool) -> bytes:
    """Audio du micro (format du peripherique) -> PCM16 mono 24 kHz."""
    s = _samples(raw, is_float)
    if channels > 1:
        s = array.array("h", (sum(s[i:i + channels]) // channels for i in range(0, len(s) - channels + 1, channels)))
    if rate != RATE and len(s):
        n = int(len(s) * RATE / rate)
        step = rate / RATE
        s = array.array("h", (s[min(len(s) - 1, int(i * step))] for i in range(n)))
    return s.tobytes()


def from_api(pcm: bytes, rate: int, channels: int, is_float: bool) -> bytes:
    """PCM16 mono 24 kHz -> format du haut-parleur."""
    s = _samples(pcm, False)
    if rate != RATE and len(s):
        n = int(len(s) * rate / RATE)
        step = RATE / rate
        s = array.array("h", (s[min(len(s) - 1, int(i * step))] for i in range(n)))
    if channels > 1:
        s = array.array("h", (x for x in s for _ in range(channels)))
    if is_float:
        return array.array("f", (x / 32768.0 for x in s)).tobytes()
    return s.tobytes()

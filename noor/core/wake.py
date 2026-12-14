"""Reconnaissance du mot d'eveil « Hey Noor » dans le texte produit par Vosk (logique pure)."""
from __future__ import annotations

import re

_PREFIX = r"(h[ée]|hey|eh|ok|okay|o\s?k|salut|dis|allez)"
_NAME = r"(noor|nour|noure|nours|noors|nourre)"                       # proche de « Noor » : suite permise
_NEAR = r"(nous|noue|noues|nouer|nord|nore|noir|nor|lourd|four|tour|amour)"  # mots courants : appel SEUL
_WAKE = re.compile(rf"^{_PREFIX}\s+{_NAME}\b")
_WAKE_ALONE = re.compile(rf"^{_PREFIX}\s+{_NEAR}$")


def normalize(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s']", " ", (text or "").lower()).split())


def is_wake(text: str, custom: list[str] | None = None) -> bool:
    """Phrase courte du type « hé Noor ». Vosk ne connait pas le mot « Noor » : il ecrit ce qui s'en
    rapproche (« hé nous », « eh nord »...). On exige une phrase de 4 mots au plus, qui COMMENCE par
    l'appel, pour eviter les declenchements en pleine discussion. `custom` : phrases apprises pendant le test
    (ce que Vosk entend vraiment quand Ketan dit « Hey Noor »)."""
    t = normalize(text)
    if not t or len(t.split()) > 4:
        return False
    for c in custom or []:
        c = normalize(c)
        if c and (t == c or t.startswith(c + " ")):
            return True
    return bool(_WAKE.match(t) or _WAKE_ALONE.match(t))

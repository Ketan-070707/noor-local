"""Couper la parole a Noor sans qu'il s'interrompe en s'entendant lui-meme (logique pure, testable).

Le probleme : avec des haut-parleurs, le micro capte la voix de Noor. Si ce son part vers OpenAI, la detection
de parole croit que Ketan parle, et Noor se coupe tout seul.

La solution, sans bibliotheque a installer :
- pendant que Noor parle, le micro n'est PAS envoye a OpenAI ;
- on compare localement le volume du micro au volume de ce que Noor est en train de jouer ;
- on apprend en continu quelle part de sa voix revient dans le micro (le « gain d'echo » de la piece) ;
- Ketan a la parole seulement si le micro depasse nettement cet echo attendu, pendant au moins 0,25 s
  (un claquement de porte ou une toux ne suffit pas).

Limite honnete : ce n'est pas une vraie annulation d'echo. Avec des haut-parleurs forts, il faut parler un peu
plus fort que Noor. Avec un casque, l'echo est quasi nul : la moindre phrase suffit.
"""
from __future__ import annotations

import array
import math
from collections import deque

FLOOR = 0.015          # niveau minimal d'une voix (bruit de fond de la piece en dessous), echelle 0..1
RATIO = 2.0            # la voix de Ketan doit depasser ~2x l'echo attendu (~ +6 dB), fenetre et duree comprises
HOLD_S = 0.25          # pendant au moins 250 ms d'affilee
WINDOW_S = 0.35        # l'echo arrive avec retard (pilote, piece) : on regarde ce qui a ete joue sur 350 ms
GAIN_START = 0.6       # depart prudent (on suppose un echo fort), puis on apprend
GAIN_MIN, GAIN_MAX = 0.02, 2.0
LEARN_LIMIT = 1.6      # au-dela, ce n'est plus de l'echo : pas d'apprentissage
LEARN_UP = 0.3         # vitesse d'apprentissage du gain d'echo quand il monte...
LEARN_DOWN = 0.03      # ... et quand il descend


def linear_rms(data: bytes, is_float: bool = False) -> float:
    """Volume RMS lineaire entre 0 et 1 (PCM16 ou float32)."""
    if is_float:
        a = array.array("f")
        a.frombytes(data[: len(data) - len(data) % 4])
        scale = 1.0
    else:
        a = array.array("h")
        a.frombytes(data[: len(data) - len(data) % 2])
        scale = 32768.0
    if not a:
        return 0.0
    step = max(1, len(a) // 480)
    s = a[::step]
    return min(1.0, math.sqrt(sum(x * x for x in s) / len(s)) / scale)


class BargeInDetector:
    def __init__(self, floor: float = FLOOR, ratio: float = RATIO, hold_s: float = HOLD_S,
                 window_s: float = WINDOW_S):
        self.floor, self.ratio, self.hold_s, self.window_s = floor, ratio, hold_s, window_s
        self.gain = GAIN_START
        self._played: deque[tuple[float, float, float]] = deque()   # (debut, fin, volume) des sons joues
        self._since: float | None = None

    # ------------------------------------------------------------------ ce que Noor joue
    def played(self, start: float, duration: float, rms: float) -> None:
        self._played.append((start, start + max(0.0, duration), max(0.0, rms)))
        while len(self._played) > 400:
            self._played.popleft()

    def reference(self, t: float) -> float:
        """Volume le plus fort joue entre t - fenetre et t : c'est ce que l'echo peut contenir maintenant."""
        lo = t - self.window_s
        while self._played and self._played[0][1] < lo - 1.0:
            self._played.popleft()
        return max((r for s, e, r in self._played if e >= lo and s <= t), default=0.0)

    def threshold(self, t: float) -> float:
        return max(self.floor, self.ratio * self.gain * self.reference(t))

    # ------------------------------------------------------------------ ce que le micro entend
    def mic(self, t: float, rms: float) -> bool:
        """True quand Ketan coupe la parole (a appeler pour chaque paquet du micro pendant que Noor parle)."""
        ref = self.reference(t)
        thr = max(self.floor, self.ratio * self.gain * ref)
        if rms > thr:
            if self._since is None:
                self._since = t
            if t - self._since >= self.hold_s:
                self._since = None
                return True
            return False
        self._since = None
        if ref > self.floor and rms <= LEARN_LIMIT * self.gain * ref:
            # (au-dessus de LEARN_LIMIT x l'echo attendu, c'est sans doute Ketan qui parle doucement :
            #  on ne l'apprend pas comme de l'echo, sinon le seuil monterait et il ne pourrait plus couper)
            # seulement de l'echo : on affine le gain de la piece (borne, pour rester stable)
            # monte vite (un echo fort ne doit jamais declencher), redescend lentement : on suit le haut
            # de l'enveloppe de l'echo plutot que sa moyenne
            measured = min(GAIN_MAX, max(GAIN_MIN, rms / ref))
            rate = LEARN_UP if measured > self.gain else LEARN_DOWN
            self.gain += rate * (measured - self.gain)
        return False

    def reset_run(self) -> None:
        """Nouvelle prise de parole de Noor : on oublie le debut de phrase en cours (le gain appris reste)."""
        self._since = None

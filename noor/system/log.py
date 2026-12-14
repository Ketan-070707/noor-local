"""Journalisation avec rotation et masquage automatique des secrets."""
from __future__ import annotations

import faulthandler
import logging
import re
import sys
import threading
from logging.handlers import RotatingFileHandler

from noor.system import paths

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key\s*[=:]\s*)\S+"),
    re.compile(r"(?i)(authorization:\s*bearer\s+)\S+"),
]


def mask_secrets(text: str) -> str:
    out = _SECRET_PATTERNS[0].sub("sk-***masque***", text)
    out = _SECRET_PATTERNS[1].sub(r"\1***masque***", out)
    out = _SECRET_PATTERNS[2].sub(r"\1***masque***", out)
    return out


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg = mask_secrets(msg)
        record.args = ()
        return True


_configured = False


def setup(level: int = logging.INFO) -> None:
    global _configured
    if _configured:
        return
    paths.logs_dir().mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        paths.logs_dir() / "noor.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    handler.addFilter(SecretFilter())
    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(handler)
    # Les bibliotheques HTTP peuvent journaliser des en-tetes : on les garde silencieuses.
    for noisy in ("httpx", "httpcore", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


def get(name: str) -> logging.Logger:
    return logging.getLogger(name)


# ------------------------------------------------------------------ filet de securite global
# Noor tourne avec pythonw.exe, donc SANS console : une erreur Python non rattrapee (dans un clic,
# un minuteur Qt ou un fil d'arriere-plan) etait ecrite sur une sortie qui n'existe pas, et disparaissait.
# Ces crochets l'envoient dans noor.log. Un plantage dur (segfault de Qt) va dans logs/crash.log.

_crash_file = None          # garde le fichier de faulthandler ouvert pendant toute la vie du programme


def _log_uncaught(exc_type, exc, tb) -> None:
    """Remplace sys.excepthook : journalise au lieu d'ecrire sur une console absente."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    logging.getLogger("crash").error("Erreur non rattrapee", exc_info=(exc_type, exc, tb))


def _log_thread_crash(args) -> None:
    """Remplace threading.excepthook : un fil qui meurt laisse une trace."""
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "?"
    logging.getLogger("crash").error("Erreur non rattrapee dans le fil %s", name,
                                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def install_crash_handlers() -> None:
    """A appeler une fois, juste apres setup(). Ne leve jamais d'exception."""
    global _crash_file
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_thread_crash
    if _crash_file is None:
        try:
            _crash_file = open(paths.logs_dir() / "crash.log", "a", encoding="utf-8")  # noqa: SIM115
            faulthandler.enable(file=_crash_file, all_threads=True)
        except Exception as exc:  # disque plein, droits... : le reste continue
            logging.getLogger("crash").warning("crash.log indisponible : %s", exc)

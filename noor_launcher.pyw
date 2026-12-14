"""Lanceur sans fenetre de console (utilise par les raccourcis et le demarrage Windows)."""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

import logging  # noqa: E402

from noor.app import main  # noqa: E402

code = main()
logging.shutdown()
# sortie immediate : evite un plantage a la fermeture des threads audio de Qt (sans effet sur les donnees,
# deja enregistrees et fermees proprement par main())
os._exit(code)

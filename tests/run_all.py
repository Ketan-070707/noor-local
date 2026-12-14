"""Lance tous les tests puis quitte immediatement avec le bon code.

On sort avec os._exit : la fermeture normale de Python peut planter APRES des tests reussis
(threads audio de Qt), ce que l'installateur prenait a tort pour un echec.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover("tests", top_level_dir=ROOT))
sys.stdout.flush()
sys.stderr.flush()
os._exit(0 if result.wasSuccessful() else 1)

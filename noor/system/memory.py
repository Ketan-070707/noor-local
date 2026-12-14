"""Memoire vive de Noor lui-meme : mesure et allegement quand il ne sert pas.

Quand Noor est replie et inactif, on libere ce qui se reconstruit vite (bulles du chat, images en cache),
on vide le ramasse-miettes Python, puis on rend a Windows les pages inutilisees (EmptyWorkingSet).
Le compteur « Memoire » du Gestionnaire des taches baisse fortement ; ce qui resservira revient a la demande.
"""
from __future__ import annotations

import gc
import sys

IS_WINDOWS = sys.platform == "win32"


def ram_mb() -> float:
    """RAM physique utilisee par Noor (jeu de travail), en Mo."""
    try:
        import psutil  # noqa: PLC0415
        return psutil.Process().memory_info().rss / 2**20
    except Exception:
        return 0.0


def trim() -> tuple[float, float]:
    """Allege Noor : ramasse-miettes, tas compactes, pages rendues a Windows. Renvoie (avant, apres) en Mo."""
    before = ram_mb()
    gc.collect()
    if IS_WINDOWS:
        try:
            import ctypes  # noqa: PLC0415
            k32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.HeapCompact.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
            psapi.EmptyWorkingSet.argtypes = (ctypes.c_void_p,)
            heaps = (ctypes.c_void_p * 64)()
            n = k32.GetProcessHeaps(64, heaps)
            for i in range(min(n, 64)):
                k32.HeapCompact(ctypes.c_void_p(heaps[i]), 0)
            psapi.EmptyWorkingSet(k32.GetCurrentProcess())
        except Exception:
            pass
    return before, ram_mb()

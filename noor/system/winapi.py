"""Fonctions Windows natives (ctypes) : raccourcis globaux, plein ecran, demarrage auto.

Sur un autre systeme que Windows, tout se desactive proprement (utile pour les tests).
"""
from __future__ import annotations

import ctypes
import os
import sys
from typing import Callable

from noor.system import log

_log = log.get("winapi")

IS_WINDOWS = sys.platform == "win32"

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

VK = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    "SPACE": 0x20, "PAUSE": 0x13, "BACKSPACE": 0x08, "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
}


def parse_hotkey(text: str) -> tuple[int, int]:
    """'Ctrl+Alt+N' -> (modificateurs, code de touche)."""
    mods = 0
    key = None
    for part in [p.strip().upper() for p in text.split("+") if p.strip()]:
        if part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "ALT":
            mods |= MOD_ALT
        elif part in ("SHIFT", "MAJ"):
            mods |= MOD_SHIFT
        elif part in ("ESPACE",):
            key = VK["SPACE"]
        elif part in VK:
            key = VK[part]
        else:
            raise ValueError(f"Touche inconnue : {part}")
    if key is None or mods == 0:
        raise ValueError("Un raccourci doit avoir au moins un modificateur et une touche.")
    return mods, key


if IS_WINDOWS:
    from ctypes import wintypes

    from PySide6.QtCore import QAbstractNativeEventFilter, QTimer

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    _user32.RegisterHotKey.restype = wintypes.BOOL
    _user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetShellWindow.restype = wintypes.HWND
    _user32.GetDesktopWindow.restype = wintypes.HWND
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = wintypes.HMONITOR
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    class HotkeyManager(QAbstractNativeEventFilter):
        """RegisterHotKey natif : fonctionne meme quand Noor est en arriere-plan."""

        def __init__(self):
            super().__init__()
            self._callbacks: dict[int, Callable[[], None]] = {}
            self._next_id = 0xB000

        def register(self, combo: str, callback: Callable[[], None]) -> tuple[bool, str]:
            try:
                mods, vk = parse_hotkey(combo)
            except ValueError as exc:
                return False, str(exc)
            hid = self._next_id
            self._next_id += 1
            if not _user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                err = ctypes.get_last_error()
                _log.warning("Raccourci %s indisponible (erreur %s)", combo, err)
                return False, f"{combo} est deja utilise par une autre application."
            self._callbacks[hid] = callback
            _log.info("Raccourci %s enregistre", combo)
            return True, ""

        def unregister_all(self) -> None:
            for hid in list(self._callbacks):
                _user32.UnregisterHotKey(None, hid)
            self._callbacks.clear()

        def nativeEventFilter(self, event_type, message):  # noqa: N802 (API Qt)
            try:
                if bytes(event_type) == b"windows_generic_MSG":
                    msg = wintypes.MSG.from_address(int(message))
                    if msg.message == WM_HOTKEY:
                        cb = self._callbacks.get(int(msg.wParam))
                        if cb:
                            QTimer.singleShot(0, cb)
                            return True, 0
            except Exception:
                _log.exception("Filtre d'evenements natif")
            return False, 0

    def foreground_is_fullscreen() -> bool:
        """Vrai si la fenetre au premier plan (hors Noor et bureau) couvre tout son ecran."""
        hwnd = _user32.GetForegroundWindow()
        if not hwnd or hwnd in (_user32.GetShellWindow(), _user32.GetDesktopWindow()):
            return False
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == os.getpid():
            return False
        cls = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, cls, 256)
        if cls.value in ("WorkerW", "Progman", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return False
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        mon = _user32.MonitorFromWindow(hwnd, 2)
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not _user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            return False
        m = info.rcMonitor
        return rect.left <= m.left and rect.top <= m.top and rect.right >= m.right and rect.bottom >= m.bottom

    def set_start_with_windows(enabled: bool, command: str) -> None:
        import winreg  # noqa: PLC0415

        path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, "NOOR", 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, "NOOR")
                except FileNotFoundError:
                    pass

    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_LAYERED = 0x00080000
    _get_long = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
    _set_long = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    _get_long.restype = ctypes.c_ssize_t
    _set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _set_long.restype = ctypes.c_ssize_t
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short

    _warned = [False]

    def set_click_through(hwnd: int, enabled: bool) -> None:
        """Rend une fenetre 'transparente aux clics' : les clics passent a la fenetre situee derriere."""
        if not hwnd:
            return
        style = _get_long(hwnd, GWL_EXSTYLE)
        new = (style | WS_EX_TRANSPARENT | WS_EX_LAYERED) if enabled else (style & ~WS_EX_TRANSPARENT)
        if new != style:
            _set_long(hwnd, GWL_EXSTYLE, new)
            if bool(_get_long(hwnd, GWL_EXSTYLE) & WS_EX_TRANSPARENT) != enabled and not _warned[0]:
                _warned[0] = True   # une seule fois (en test hors ecran, la fenetre n'est pas une vraie fenetre)
                _log.info("Clics traversants : Windows n'a pas applique le style %#x", new)

    def is_click_through(hwnd: int) -> bool:
        return bool(hwnd) and bool(_get_long(hwnd, GWL_EXSTYLE) & WS_EX_TRANSPARENT)

    def window_rect(hwnd: int):
        r = wintypes.RECT()
        if hwnd and _user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return (r.left, r.top, r.right - r.left, r.bottom - r.top)
        return None

    def mouse_button_down() -> bool:
        return bool((_user32.GetAsyncKeyState(0x01) & 0x8000) or (_user32.GetAsyncKeyState(0x02) & 0x8000))

    def set_app_user_model_id() -> None:
        """Icone correcte dans la barre des taches et nom propre dans les notifications."""
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Ketan.NOOR.V4")
        except Exception:
            pass

else:  # ----------------------------------------------------------- hors Windows
    class HotkeyManager:  # type: ignore[no-redef]
        def register(self, combo: str, callback: Callable[[], None]) -> tuple[bool, str]:
            return False, "Raccourcis globaux disponibles uniquement sous Windows."

        def unregister_all(self) -> None:
            pass

    def foreground_is_fullscreen() -> bool:  # type: ignore[no-redef]
        return False

    def set_start_with_windows(enabled: bool, command: str) -> None:  # type: ignore[no-redef]
        pass

    def set_app_user_model_id() -> None:  # type: ignore[no-redef]
        pass

    def set_click_through(hwnd: int, enabled: bool) -> None:  # type: ignore[no-redef]
        pass

    def is_click_through(hwnd: int) -> bool:  # type: ignore[no-redef]
        return False

    def mouse_button_down() -> bool:  # type: ignore[no-redef]
        return False

    def window_rect(hwnd: int):  # type: ignore[no-redef]
        return None


def launcher_command() -> str:
    """Commande de lancement sans console, utilisee pour le demarrage avec Windows."""
    from noor.system import paths  # noqa: PLC0415

    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        candidate = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(candidate):
            exe = candidate
    return f'"{exe}" "{paths.app_root() / "noor_launcher.pyw"}"'

"""Souris, clavier et capture d'ecran sous Windows (ctypes, sans dependance).

Utilise par l'outil de controle de l'ecran. Fonctionne depuis n'importe quel thread :
la capture passe par GDI (pas par Qt), les entrees par SendInput.
Les coordonnees sont celles de l'ecran principal en pixels physiques.
"""
from __future__ import annotations

import logging

import sys
import time

IS_WINDOWS = sys.platform == "win32"

VK = {
    "ENTER": 0x0D, "RETURN": 0x0D, "ESC": 0x1B, "ESCAPE": 0x1B, "TAB": 0x09, "SPACE": 0x20, "BACKSPACE": 0x08,
    "DELETE": 0x2E, "DEL": 0x2E, "INSERT": 0x2D, "CTRL": 0x11, "CONTROL": 0x11, "SHIFT": 0x10, "ALT": 0x12,
    "OPTION": 0x12, "WIN": 0x5B, "WINDOWS": 0x5B, "META": 0x5B, "SUPER": 0x5B, "CMD": 0x5B, "COMMAND": 0x5B,
    "UP": 0x26, "ARROWUP": 0x26, "DOWN": 0x28, "ARROWDOWN": 0x28, "LEFT": 0x25, "ARROWLEFT": 0x25, "RIGHT": 0x27,
    "ARROWRIGHT": 0x27, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGE_UP": 0x21, "PAGEDOWN": 0x22,
    "PAGE_DOWN": 0x22, "CAPSLOCK": 0x14, "PRINTSCREEN": 0x2C, "MENU": 0x5D,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
}
EXTENDED = {0x2E, 0x2D, 0x26, 0x28, 0x25, 0x27, 0x24, 0x23, 0x21, 0x22, 0x5B, 0x5D}


def key_code(name: str) -> int | None:
    """Nom de touche (« CTRL », « enter », « a », « F5 ») -> code virtuel Windows, sinon None."""
    n = (name or "").strip().upper().replace(" ", "")
    if n in VK:
        return VK[n]
    if len(n) == 1 and ("A" <= n <= "Z" or "0" <= n <= "9"):
        return ord(n)
    return None


if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    ULONG_PTR = ctypes.c_size_t

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)

    def _send(*inputs) -> None:
        arr = (_INPUT * len(inputs))(*inputs)
        _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))

    def _mouse(flags: int, data: int = 0) -> _INPUT:
        return _INPUT(0, _U(mi=_MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))

    def _key(vk: int, up: bool = False, scan: int = 0, unicode: bool = False) -> _INPUT:
        flags = (0x0002 if up else 0) | (0x0004 if unicode else 0) | (0x0001 if vk in EXTENDED and not unicode else 0)
        return _INPUT(1, _U(ki=_KEYBDINPUT(0 if unicode else vk, scan, flags, 0, 0)))

    BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040),
               "wheel": (0x0020, 0x0040)}

    def screen_size() -> tuple[int, int]:
        return _user32.GetSystemMetrics(0), _user32.GetSystemMetrics(1)

    def cursor_pos() -> tuple[int, int]:
        pt = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def move(x: int, y: int) -> None:
        _user32.SetCursorPos(int(x), int(y))

    def click(x: int, y: int, button: str = "left", count: int = 1) -> None:
        move(x, y)
        time.sleep(0.04)
        down, up = BUTTONS.get(button, BUTTONS["left"])
        for i in range(count):
            _send(_mouse(down), _mouse(up))
            if i + 1 < count:
                time.sleep(0.06)

    def scroll(x: int, y: int, dx: int, dy: int) -> None:
        move(x, y)
        if dy:
            _send(_mouse(0x0800, -int(dy)))       # WHEEL : positif = vers le haut, l'API donne positif = bas
        if dx:
            _send(_mouse(0x1000, int(dx)))        # HWHEEL

    def drag(points: list[tuple[int, int]]) -> None:
        if not points:
            return
        move(*points[0])
        time.sleep(0.05)
        _send(_mouse(0x0002))
        for p in points[1:]:
            time.sleep(0.03)
            move(*p)
        time.sleep(0.05)
        _send(_mouse(0x0004))

    def type_text(text: str) -> None:
        for ch in text:
            if ch == "\n":
                _send(_key(0x0D), _key(0x0D, up=True))
                continue
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                code = int.from_bytes(units[i:i + 2], "little")
                _send(_key(0, scan=code, unicode=True), _key(0, up=True, scan=code, unicode=True))
            time.sleep(0.004)

    def press(keys: list[str]) -> None:
        codes = []
        for k in keys:
            c = key_code(k)
            if c is None:
                if len(k) == 1:
                    type_text(k)
                    continue
                raise ValueError(f"touche inconnue : {k}")
            codes.append(c)
        if codes:
            _send(*[_key(c) for c in codes])
            time.sleep(0.03)
            _send(*[_key(c, up=True) for c in reversed(codes)])

    class _BIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    def grab() -> tuple[bytes, int, int]:
        """Capture de l'ecran principal : (BGRA, largeur, hauteur). Les fenetres de Noor exclues de la capture
        (SetWindowDisplayAffinity) n'y apparaissent pas."""
        w, h = screen_size()
        sdc = _user32.GetDC(0)
        mdc = _gdi32.CreateCompatibleDC(sdc)
        bmp = _gdi32.CreateCompatibleBitmap(sdc, w, h)
        old = _gdi32.SelectObject(mdc, bmp)
        try:
            _gdi32.BitBlt(mdc, 0, 0, w, h, sdc, 0, 0, 0x00CC0020 | 0x40000000)  # SRCCOPY | CAPTUREBLT
            bih = _BIH(ctypes.sizeof(_BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(w * h * 4)
            _gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
            return buf.raw, w, h
        finally:
            _gdi32.SelectObject(mdc, old)
            _gdi32.DeleteObject(bmp)
            _gdi32.DeleteDC(mdc)
            _user32.ReleaseDC(0, sdc)

    def exclude_from_capture(hwnd: int, on: bool) -> None:
        try:
            _user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), 0x11 if on else 0)  # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            # sans cela, Noor peut apparaitre sur les captures qu'il analyse pendant le controle de l'ecran
            logging.getLogger("control").warning("Exclusion des captures impossible", exc_info=True)
else:  # pragma: no cover - hors Windows
    def _unavailable(*_a, **_k):
        raise OSError("Contrôle de l'écran disponible uniquement sous Windows.")

    screen_size = cursor_pos = move = click = scroll = drag = type_text = press = grab = _unavailable

    def exclude_from_capture(hwnd: int, on: bool) -> None:
        pass

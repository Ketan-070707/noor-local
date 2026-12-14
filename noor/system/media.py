"""Musique en cours (Spotify) et touches multimedia (lecture/pause, suivant, precedent).

Deux sources, de la meilleure a la plus simple :
1. L'API media de Windows (celle du panneau de volume / ecran de verrouillage) : titre, artiste,
   lecture/pause ET pochette, meme si Spotify est reduit dans la zone de notification.
   Elle demande les paquets facultatifs « winrt-* » (installes par Installer_NOOR.bat).
2. Sinon, le titre de la fenetre de Spotify (« Artiste - Titre » pendant la lecture), sans pochette.

Les touches multimedia marchent avec n'importe quel lecteur (Spotify, navigateur, Deezer...).
"""
from __future__ import annotations

import sys
import threading
import time

IS_WINDOWS = sys.platform == "win32"
PLAYERS = {"spotify.exe": "Spotify"}
KEYS = {"playpause": 0xB3, "next": 0xB0, "prev": 0xB1}
WATCH_EVERY_S = 0.8       # frequence de lecture de l'API Windows (dans un fil a part, jamais dans l'interface)
STALE_AFTER_S = 5.0       # au-dela, on considere que le fil de lecture est bloque et on repasse au titre de fenetre
MAX_COVERS = 8            # pochettes gardees en memoire
MAX_COVER_TRIES = 5       # lectures de pochette vides tolerees avant d'abandonner pour ce morceau
MAX_ERRORS = 5            # erreurs d'affilee avant de repasser au titre de la fenetre
IDLE_AFTER_S = 10.0       # sans demande depuis ce delai, le fil ralentit...
IDLE_SLEEP_S = 2.0        # ... et ne se reveille que toutes les 2 s (doit rester < STALE_AFTER_S)

_pids: dict[int, str] = {}
_pids_at = 0.0
_last_track: dict | None = None

# --- etat partage avec le fil de l'API Windows
_lock = threading.Lock()
_wr: dict = {"ok": None, "track": None, "ts": 0.0}   # ok : None = pas encore lance, False = indisponible
_covers: dict[tuple[str, str], bytes] = {}
_cover_tries: dict[tuple[str, str], int] = {}
_thread: threading.Thread | None = None
_last_request = 0.0       # derniere demande de now_playing() (pour la mise en veille du fil)


def parse_title(title: str) -> dict | None:
    """« Artiste - Titre » -> {artist, title}. Les titres de repos (« Spotify Premium »...) -> None."""
    t = (title or "").strip()
    if not t or t.lower().startswith("spotify") or " - " not in t:
        return None
    artist, _, song = t.partition(" - ")
    return {"artist": artist.strip(), "title": song.strip()}


# ------------------------------------------------------------------ API media de Windows
def _log():
    from noor.system import log  # noqa: PLC0415
    return log.get("media")


def _start_watcher() -> None:
    """Lance (une seule fois) le fil qui lit l'API media de Windows."""
    global _thread
    if _thread is not None or not IS_WINDOWS:
        return
    try:
        import winrt.windows.media.control  # noqa: F401, PLC0415
    except Exception:
        _wr["ok"] = False          # paquets absents : on reste sur le titre de la fenetre
        _thread = threading.Thread()   # marqueur « deja essaye »
        return
    _thread = threading.Thread(target=_watch_loop, daemon=True, name="noor-media")
    _thread.start()


def _watch_loop() -> None:
    import asyncio  # noqa: PLC0415
    try:
        asyncio.run(_watch())
    except Exception as exc:
        _log().warning("API media Windows indisponible (%s) : titre de fenetre utilise a la place", exc)
        with _lock:
            _wr["ok"] = False


def _pick_session(manager):
    """La session Spotify parmi les lecteurs ouverts (navigateur, Deezer... sont ignores)."""
    for s in manager.get_sessions():
        if "spotify" in (s.source_app_user_model_id or "").lower():
            return s
    return None


async def _read_cover(ref) -> bytes | None:
    """Lit la pochette (image PNG/JPEG) fournie par Spotify."""
    from winrt.windows.storage.streams import DataReader  # noqa: PLC0415
    stream = await ref.open_read_async()
    size = int(stream.size)
    if not 0 < size < 8_000_000:
        return None
    reader = DataReader(stream.get_input_stream_at(0))
    await reader.load_async(size)
    try:
        data = bytearray(size)
        reader.read_bytes(data)
        return bytes(data)
    except Exception:
        return bytes(reader.read_buffer(size))


async def _watch() -> None:
    import asyncio  # noqa: PLC0415
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager  # noqa: PLC0415
    manager = await Manager.request_async()
    with _lock:
        _wr["ok"] = True
    errors = 0
    stable_key = None
    while True:
        if time.monotonic() - _last_request > IDLE_AFTER_S:
            # personne ne demande la musique (reglages coupes, Noor ouvert, plein ecran) :
            # on ralentit au lieu d'interroger Windows en continu
            with _lock:
                _wr["ts"] = time.monotonic()
            await asyncio.sleep(IDLE_SLEEP_S)
            continue
        track = None
        try:
            session = _pick_session(manager)
            if session is not None:
                props = await session.try_get_media_properties_async()
                status = int(session.get_playback_info().playback_status)   # 4 = lecture, 5 = pause
                title, artist = (props.title or "").strip(), (props.artist or "").strip()
                track = {"app": "Spotify", "artist": artist, "title": title, "playing": status == 4}
                key = (title, artist)
                # pochette lue seulement quand le titre est stable depuis un tour : juste apres un
                # changement de morceau, Windows peut encore fournir l'image du morceau precedent
                if title and key == stable_key and props.thumbnail is not None and _cover_needed(key):
                    try:
                        data = await _read_cover(props.thumbnail)
                    except Exception:
                        data = None
                    _remember_cover(key, data)
                stable_key = key
            errors = 0
        except Exception as exc:
            errors += 1
            if errors == 1:
                _log().debug("Lecture de la musique impossible : %s", exc)
            # Erreur passagere : on garde le morceau precedent. Avant, il devenait « aucun » pendant
            # un tour, et son retour declenchait une fausse animation « nouveau titre ».
            # Erreurs en serie : on n'actualise plus ts, donc now_playing() repasse au titre de fenetre.
            if errors < MAX_ERRORS:
                with _lock:
                    _wr["ts"] = time.monotonic()
            await asyncio.sleep(WATCH_EVERY_S)
            continue
        with _lock:
            _wr["track"] = track
            _wr["ts"] = time.monotonic()
        await asyncio.sleep(WATCH_EVERY_S)


def _cover_needed(key: tuple[str, str]) -> bool:
    """Vrai si la pochette n'est pas encore connue et qu'il reste des essais."""
    with _lock:
        return key not in _covers and _cover_tries.get(key, 0) < MAX_COVER_TRIES


def _remember_cover(key: tuple[str, str], data: bytes | None) -> None:
    """Garde la pochette lue. Une lecture vide n'est plus gravee pour toujours : on reessaie."""
    with _lock:
        if data:
            _covers[key] = data
            _cover_tries.pop(key, None)
            while len(_covers) > MAX_COVERS:
                _covers.pop(next(iter(_covers)))
        else:
            _cover_tries[key] = _cover_tries.get(key, 0) + 1
            while len(_cover_tries) > 4 * MAX_COVERS:
                _cover_tries.pop(next(iter(_cover_tries)))


def cover(title: str, artist: str) -> bytes | None:
    """Pochette du morceau (octets d'image) si elle est connue, sinon None."""
    with _lock:
        return _covers.get((title or "", artist or "")) or None


# ------------------------------------------------------------------ titre de la fenetre
def _player_pids() -> dict[int, str]:
    global _pids, _pids_at
    if time.monotonic() - _pids_at > 15:
        try:
            import psutil  # noqa: PLC0415
            _pids = {p.info["pid"]: PLAYERS[p.info["name"].lower()] for p in psutil.process_iter(["pid", "name"])
                     if (p.info["name"] or "").lower() in PLAYERS}
        except Exception:
            _pids = {}
        _pids_at = time.monotonic()
    return _pids


def _from_window_title() -> dict | None:
    global _last_track
    pids = _player_pids()
    if not pids:
        _last_track = None
        return None
    from noor.tools.optimize import visible_windows  # noqa: PLC0415
    import ctypes  # noqa: PLC0415
    user32 = ctypes.windll.user32
    found_app = ""
    for pid, hwnds in visible_windows().items():
        if pid not in pids:
            continue
        found_app = pids[pid]
        for h in hwnds:
            n = user32.GetWindowTextLengthW(h)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            info = parse_title(buf.value)
            if info:
                _last_track = dict(info, app=found_app)
                return dict(_last_track, playing=True)
    if not found_app:
        # Spotify reduit dans la zone de notification : pas de fenetre, on ne sait rien
        return None
    if _last_track:
        return dict(_last_track, playing=False)
    return {"app": found_app, "artist": "", "title": "", "playing": False}


def now_playing() -> dict | None:
    """{app, artist, title, playing} ou None si Spotify n'est pas ouvert."""
    global _last_request
    if not IS_WINDOWS:
        return None
    _last_request = time.monotonic()
    _start_watcher()
    with _lock:
        ok, track, ts = _wr["ok"], _wr["track"], _wr["ts"]
    if ok and time.monotonic() - ts < STALE_AFTER_S:
        return dict(track) if track else None
    return _from_window_title()


def press(action: str) -> None:
    vk = KEYS.get(action)
    if not vk or not IS_WINDOWS:
        return
    import ctypes  # noqa: PLC0415
    k = ctypes.windll.user32.keybd_event
    k(vk, 0, 0x0001, 0)          # KEYEVENTF_EXTENDEDKEY
    k(vk, 0, 0x0001 | 0x0002, 0)  # + KEYUP

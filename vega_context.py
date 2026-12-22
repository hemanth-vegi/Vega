"""Foreground-window and on-demand media/screen context for Vega."""

import asyncio
import ctypes
import io
import importlib
import logging
import ntpath
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Dict, Optional

logger = logging.getLogger("vega.context")
IS_WINDOWS = os.name == "nt"
_POLL_SECONDS = 0.5
_CONTEXT_LOCK = threading.RLock()
_ACTIVE_WINDOW: Dict[str, Any] = {
    "title": "",
    "process_name": "",
    "hwnd": None,
    "updated_at": None,
}
_VEGA_HWND_SET = set()
_VEGA_WINDOW_DETECTOR = None
_WATCHER_THREAD = None
_WATCHER_STOP = threading.Event()


def _user32():
    return ctypes.WinDLL("user32", use_last_error=True)


def register_vega_window(hwnd: Optional[int]) -> None:
    if hwnd:
        with _CONTEXT_LOCK:
            _VEGA_HWND_SET.add(int(hwnd))


def set_vega_window_detector(detector) -> None:
    global _VEGA_WINDOW_DETECTOR
    _VEGA_WINDOW_DETECTOR = detector


def update_active_window(hwnd, title, process_name, process_id=None, own_pid=None):
    """Cache a foreground window unless it belongs to Vega itself."""
    try:
        numeric_hwnd = int(hwnd)
    except (TypeError, ValueError):
        return False
    title = str(title or "").strip()
    process_name = ntpath.basename(str(process_name or "")).strip()
    current_pid = os.getpid() if own_pid is None else own_pid
    with _CONTEXT_LOCK:
        detector = _VEGA_WINDOW_DETECTOR
        if (numeric_hwnd in _VEGA_HWND_SET or (process_id and process_id == current_pid)
                or (detector and detector(title, process_id or 0))):
            return False
        if not title:
            return False
        _ACTIVE_WINDOW.update(
            title=title,
            process_name=process_name,
            hwnd=numeric_hwnd,
            updated_at=time.time(),
        )
    return True


def get_active_window():
    with _CONTEXT_LOCK:
        return dict(_ACTIVE_WINDOW)


def _window_details(user32, hwnd):
    handle = wintypes.HWND(hwnd)
    title_length = user32.GetWindowTextLengthW(handle)
    if title_length <= 0:
        return None
    title = ctypes.create_unicode_buffer(title_length + 1)
    user32.GetWindowTextW(handle, title, len(title))
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
    pid = int(process_id.value)
    return {
        "title": title.value.strip(),
        "process_name": _process_name(pid),
        "hwnd": int(hwnd),
        "process_id": pid,
    }


def _is_vega_window(context):
    with _CONTEXT_LOCK:
        detector = _VEGA_WINDOW_DETECTOR
        is_registered = context["hwnd"] in _VEGA_HWND_SET
    return (
        is_registered
        or context["process_id"] == os.getpid()
        or bool(detector and detector(context["title"], context["process_id"]))
    )


def _is_file_explorer_window(hwnd):
    """True for a folder window (CabinetWClass), False for the taskbar, desktop and other shell parts."""
    if not hwnd or not IS_WINDOWS:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.restype = ctypes.c_int
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(wintypes.HWND(int(hwnd)), name, 64)
        return name.value in ("CabinetWClass", "ExploreWClass")
    except (OSError, TypeError, ValueError, ctypes.ArgumentError):
        return False


def _usable_external_window(context):
    if not context or not context.get("title") or _is_vega_window(context):
        return False
    title = context["title"].strip().lower()
    if title in {
        "program manager", "windows shell experience host",
        "windows input experience", "microsoft text input application",
    }:
        return False
    process_name = ntpath.basename(context.get("process_name", "")).lower()
    if process_name == "explorer.exe" and _is_file_explorer_window(context.get("hwnd")):
        return True  # a real folder window; the taskbar and desktop belong to explorer.exe too
    return process_name not in {
        "explorer.exe", "searchhost.exe", "searchapp.exe",
        "startmenuexperiencehost.exe", "shellexperiencehost.exe",
        "textinputhost.exe",
    }


def get_fresh_active_window():
    """Return a live non-Vega window title, refreshing the tracked HWND on demand."""
    if not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1":
        return get_active_window()

    user32 = _user32()
    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = (
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
        wintypes.LPARAM,
    )
    user32.EnumWindows.restype = wintypes.BOOL

    foreground = user32.GetForegroundWindow()
    foreground_hwnd = int(foreground or 0)
    foreground_info = _window_details(user32, foreground_hwnd) if foreground_hwnd else None
    vega_focused = bool(foreground_info and _is_vega_window(foreground_info))
    if _usable_external_window(foreground_info):
        update_active_window(
            foreground_info["hwnd"], foreground_info["title"],
            foreground_info["process_name"], foreground_info["process_id"],
        )
        return dict(get_active_window(), vega_focused=False)

    if vega_focused:
        with _CONTEXT_LOCK:
            tracked_hwnd = _ACTIVE_WINDOW.get("hwnd")
        if (tracked_hwnd and user32.IsWindow(wintypes.HWND(tracked_hwnd))
                and user32.IsWindowVisible(wintypes.HWND(tracked_hwnd))):
            tracked = _window_details(user32, tracked_hwnd)
            if _usable_external_window(tracked):
                update_active_window(
                    tracked["hwnd"], tracked["title"], tracked["process_name"],
                    tracked["process_id"],
                )

        candidates = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def find_top_external(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            info = _window_details(user32, int(hwnd))
            if _usable_external_window(info):
                candidates.append(info)
                return False
            return True

        user32.EnumWindows(find_top_external, 0)
        if candidates:
            context = candidates[0]
            update_active_window(
                context["hwnd"], context["title"], context["process_name"],
                context["process_id"],
            )
        return dict(get_active_window(), vega_focused=True)

    return dict(get_active_window(), vega_focused=False)


def clear_active_window():
    with _CONTEXT_LOCK:
        _ACTIVE_WINDOW.update(title="", process_name="", hwnd=None, updated_at=None)


def _process_name(process_id):
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            return psutil.Process(process_id).name()
        except psutil.Error:
            pass

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    process = kernel32.OpenProcess(0x1000, False, process_id)
    if not process:
        return ""
    try:
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return ntpath.basename(path.value)
        return ""
    finally:
        kernel32.CloseHandle(process)


def refresh_active_window():
    """Read the foreground HWND and update the cached non-Vega window."""
    if not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1":
        return get_active_window()

    user32 = _user32()
    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return get_active_window()
    handle = wintypes.HWND(hwnd)
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
    title_length = user32.GetWindowTextLengthW(handle)
    if title_length <= 0:
        return get_active_window()
    title = ctypes.create_unicode_buffer(title_length + 1)
    user32.GetWindowTextW(handle, title, len(title))
    pid = int(process_id.value)
    update_active_window(int(hwnd), title.value, _process_name(pid), process_id=pid)
    return get_active_window()


def _watch_foreground():
    while not _WATCHER_STOP.wait(_POLL_SECONDS):
        try:
            refresh_active_window()
        except (OSError, ctypes.ArgumentError):
            logger.debug("Could not read the current foreground window.", exc_info=True)


def start_foreground_watcher():
    """Start the low-frequency HWND watcher; it is deliberately inert in CI."""
    global _WATCHER_THREAD
    if not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1":
        return False
    with _CONTEXT_LOCK:
        if _WATCHER_THREAD and _WATCHER_THREAD.is_alive():
            return True
        _WATCHER_STOP.clear()
        _WATCHER_THREAD = threading.Thread(
            target=_watch_foreground, daemon=True, name="VegaForegroundTracker",
        )
        _WATCHER_THREAD.start()
    return True


def clean_app_name(process_name):
    name = ntpath.basename(str(process_name or "")).lower()
    return {
        "brave.exe": "Brave",
        "chrome.exe": "Chrome",
        "msedge.exe": "Edge",
        "firefox.exe": "Firefox",
        "code.exe": "Visual Studio Code",
        "spotify.exe": "Spotify",
        "vlc.exe": "VLC",
        "wmplayer.exe": "Windows Media Player",
    }.get(name, ntpath.splitext(name)[0].replace("_", " ").title() or "an app")


def clean_window_title(title, process_name=""):
    """Remove browser chrome suffixes while retaining the useful tab title."""
    value = re.sub(r"\s+", " ", str(title or "")).strip()
    value = re.sub(r"^\(\d+\)\s*", "", value)
    app_suffixes = (
        "Brave", "Google Chrome", "Chrome", "Microsoft Edge", "Edge", "Firefox",
        "VLC media player", "VLC", "Spotify", "Windows Media Player",
    )
    for suffix in app_suffixes:
        value = re.sub(r"\s+-\s+" + re.escape(suffix) + r"\s*$", "", value, flags=re.I)
    app = clean_app_name(process_name)
    if app.lower() not in ("brave", "chrome", "edge", "firefox"):
        value = re.sub(r"\s+-\s+" + re.escape(app) + r"\s*$", "", value, flags=re.I)
    value = re.sub(r"\s+-\s+Visual Studio Code\s*$", "", value, flags=re.I)
    value = re.sub(r"\s+\((?:official\s+)?video\)\s*$", "", value, flags=re.I)
    value = re.sub(r"\s+\[(?:official\s+)?video\]\s*$", "", value, flags=re.I)
    return value.strip(" -")


def describe_active_window(context=None):
    context = context or get_fresh_active_window()
    title = clean_window_title(context.get("title"), context.get("process_name"))
    if not title:
        return "I couldn't identify the last active app or tab."
    app = clean_app_name(context.get("process_name"))
    return f"You're using {app}. The open window or tab is “{title}”."


def _is_browser(process_name):
    return ntpath.basename(str(process_name or "")).lower() in {
        "brave.exe", "chrome.exe", "msedge.exe", "firefox.exe",
    }


def clean_media_title(title, process_name=""):
    value = clean_window_title(title, process_name)
    value = re.sub(r"\s+-\s+YouTube\s*$", "", value, flags=re.I)
    value = re.sub(r"\s+\((?:official\s+)?video\)\s*$", "", value, flags=re.I)
    return value.strip(" -")


def _is_media_window(context):
    if not context or not context.get("title"):
        return False
    title = str(context["title"]).lower()
    app = clean_app_name(context.get("process_name"))
    media_services = ("youtube", "spotify", "vlc", "soundcloud", "apple music")
    if app in ("Spotify", "VLC", "Windows Media Player"):
        return True
    return (_is_browser(context.get("process_name"))
            and any(service in title for service in media_services))


def _find_media_window_in_z_order():
    """Find a visible media window even when a Vega window is foreground."""
    if not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1":
        return None

    user32 = _user32()
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = (
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
        wintypes.LPARAM,
    )
    user32.EnumWindows.restype = wintypes.BOOL
    candidates = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def find_media(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        context = _window_details(user32, int(hwnd))
        if _usable_external_window(context) and _is_media_window(context):
            candidates.append(context)
            return False
        return True

    user32.EnumWindows(find_media, 0)
    return candidates[0] if candidates else None


async def _read_smtc():
    try:
        try:
            module = importlib.import_module("winsdk.windows.media.control")
        except ImportError:
            module = importlib.import_module("winrt.windows.media.control")
        SessionManager = module.GlobalSystemMediaTransportControlsSessionManager
        manager = await SessionManager.request_async()
        sessions = list(manager.get_sessions())
        for session in sessions:
            playback = session.get_playback_info()
            status = str(playback.playback_status).lower()
            if "playing" not in status and playback.playback_status != 4:
                continue
            properties = await session.try_get_media_properties_async()
            title = str(properties.title or "").strip()
            if title:
                return {
                    "title": title,
                    "artist": str(properties.artist or "").strip(),
                    "app": str(session.source_app_user_model_id or "").strip(),
                }
    except (ImportError, OSError, RuntimeError, AttributeError):
        return None
    return None


def get_smtc_media():
    """Query Windows' current media session without requiring WinRT at install time."""
    if not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1":
        return None
    try:
        return asyncio.run(asyncio.wait_for(_read_smtc(), timeout=1.5))
    except (RuntimeError, asyncio.TimeoutError, OSError):
        return None


def get_now_playing():
    media = get_smtc_media()
    if media and media.get("title"):
        media = dict(media)
        media["title"] = clean_media_title(media["title"])
        if media.get("app"):
            app_id = str(media["app"]).split("!", 1)[0].split("_", 1)[0]
            media["app"] = clean_app_name(app_id)
        return media

    context = get_fresh_active_window()
    if not _is_media_window(context):
        context = _find_media_window_in_z_order() or context
    if not _is_media_window(context):
        return None

    process_name = context.get("process_name", "")
    title = context.get("title", "")
    app = clean_app_name(process_name)
    clean_title = clean_media_title(title, process_name)
    if not clean_title:
        return None
    return {
        "title": clean_title,
        "artist": "",
        "app": app,
    }


def _normalize_awareness_query(text):
    value = str(text or "").lower().replace("’", "'")
    value = re.sub(r"[?!,.]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    fillers = (
        "can you tell me", "hey vega", "tell me", "actually", "please",
        "wait", "hey", "vega", "bro", "um", "uh",
    )
    filler_pattern = re.compile(r"^(?:" + "|".join(map(re.escape, fillers)) + r")(?:\s+|$)")
    while value:
        stripped = filler_pattern.sub("", value, count=1).strip()
        if stripped == value:
            break
        value = stripped
    return value


_BARE_MEDIA_REFERENTS = {
    "video", "videos", "song", "songs", "music", "track", "tracks", "audio", "tune",
    "it", "that", "this",
}
_MEDIA_REFERENT_WORDS = r"(?:video|song|music|track|audio|tune|it|that|this)"


def is_bare_media_referent(query):
    """True for 'the video', 'that song', 'it'...: a reference to what is already playing, never a title."""
    value = re.sub(r"[^\w\s']", " ", str(query or "").lower().replace("’", "'"))
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"\s+(?:again|now|please|pls)$", "", value)
    value = re.sub(r"^(?:the|that|this|a|an|some|my|our)\s+", "", value)
    return value in _BARE_MEDIA_REFERENTS


# Forgiving screen-vision matching: a question verb near the word screen/display ("whats on them screen"),
# unless the sentence is clearly about a screen setting or a screen-related topic.
_SCREEN_ASK_FORGIVING = re.compile(
    r"\b(?:what'?s|whats|what is|what are|explain|read|see|look|describe|show|check)\b.{0,60}\b(?:screens?|display)\b")
_SCREEN_NOT_VISION = re.compile(
    r"\b(?:brightness|bright|dim|lock|saver|timeout|time out|record|recording|share|sharing|resolution|"
    r"mirror|cast|screenshot|capture|rotate|orientation|refresh|reader|keyboard|size|inch|"
    r"oled|lcd|amoled|flicker|sleep|turn\s+(?:on|off)|shut\s*down|power\s+off)\b|"
    r"\bhow\s+(?:do|does|did)\s+.{0,30}\b(?:screens?|display)\b.{0,20}\bwork")
_SCREEN_TENGLISH = re.compile(
    r"\b(?:screen\s*lo\s*(?:em|emi|enti)\s*(?:undi|undhi|vundi|vundhi|emundi)|screen\s*lo\s*emundi|"
    r"screen\s*chudu|screen\s*chusi\s*cheppu|idi\s*explain\s*chey|ee\s*error\s*enti|screen\s*enti|"
    r"nen\s*em\s*chestunna)\b")


def _is_screen_vision_request(value):
    if _SCREEN_TENGLISH.search(value):
        return True
    return bool(
        len(value.split()) <= 14
        and _SCREEN_ASK_FORGIVING.search(value)
        and not _SCREEN_NOT_VISION.search(value)
    )


def classify_awareness_intent(text):
    try:
        from voice.friend_voice import normalize_telugu_script_command
        text = normalize_telugu_script_command(text)
    except Exception:
        pass
    value = _normalize_awareness_query(text)
    if re.fullmatch(
        r"(?:"
        r"what(?:'s|s| is) (?:the )?song(?: that)? is playing|"
        r"what(?:'s|s| is) the song|what song is this|what song is playing|"
        r"which song is this|which song is playing|what is this song|"
        r"song name|name this song|guess the song|guess the movie and song|"
        r"which movie is this(?: song from)?|what video is this|which video is this|"
        r"what am i watching|what am i listening to|what is playing|what's playing|"
        r"em song idhi|em song idi|idi em song|idhi em song|ee song enti|"
        r"ee paata enti|em movie idhi|ee movie enti|em video idhi|em chustunna"
        r")(?: again)?",
        value,
    ):
        return "now_playing"
    if re.search(
        r"\b(?:what app am i using|which app am i using|what app is open|"
        r"which app is open|which tab is open|what tab is open|"
        r"nen em open chesanu|nen em open chesina)\b", value,
    ):
        return "active_window"
    if re.fullmatch(r"(?:please )?(?:pause|pause song|pause the song|pause video|pause the video|"
                    r"stop|stop song|stop the song|stop video|stop the video|"
                    r"song pause chey|song pause cheyyi|video pause chey)", value) or re.fullmatch(
            r"(?:please )?(?:(?:pause|stop)(?: (?:the|that|this))? (?:music|track|audio)|pause (?:it|that|this))", value):
        return "media_play_pause"
    if re.fullmatch(
        r"(?:please )?(?:resume|resume song|resume the song|resume video|resume the video|"
        r"continue|unpause|play|play song|play the song|play video|play the video|"
        r"play music|play the music|play it|play that|play this|play that song|play this song|"
        r"press the song|press song|play chey|play cheyyi|song play chey|brave lo play chey|"
        r"one song is paused in the brave play that)",
        value,
    ) or re.fullmatch(
        r"(?:please )?(?:play|resume|continue|unpause)(?: (?:the|that|this|a|some|my))? "
        + _MEDIA_REFERENT_WORDS + r"(?: (?:again|now))?|press(?: the)? (?:song|track|video|music)",
        value,
    ):
        return "media_play_pause"
    if re.fullmatch(r"(?:please )?(?:next|next song|next track|next video|skip song|play the next song|"
                    r"play next song|song marchu|song marchandi|track marchu)", value):
        return "media_next"
    if re.fullmatch(r"(?:please )?(?:previous|previous song|prev song|previous track|previous video|last song|"
                    r"song back)", value):
        return "media_previous"
    if re.search(
        r"\b(?:what(?:'s|s| is) on (?:my |the )?screen|explain what(?:'s|s| is) "
        r"(?:on|in) (?:my |the )?screen|look at (?:my |the )?screen|see my screen|"
        r"read (?:my |the )?screen|check my screen|explain (?:this|the) error|"
        r"what am i looking at|what am i doing|what i am doing|what i'm doing|"
        r"screen lo em undi|screen chudu|nen em chestunna|idi explain chey|ee error enti)\b",
        value,
    ) or _is_screen_vision_request(value):
        return "screen_ask"
    return None


def capture_screen_jpeg_bytes(max_width=1280, quality=78):
    """Capture a single explicitly requested desktop image in memory only."""
    if (not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1"
            or os.environ.get("HEADLESS") == "1" or os.environ.get("VEGA_HEADLESS") == "1"
            or "--headless" in sys.argv):
        return None
    try:
        from PIL import ImageGrab
        image = ImageGrab.grab()
        if max_width and int(max_width) > 0 and image.width > int(max_width):
            height = max(1, round(image.height * int(max_width) / image.width))
            image = image.resize((int(max_width), height))
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=max(1, min(95, int(quality))))
        data = output.getvalue()
        return data or None
    except (ImportError, OSError, RuntimeError, ValueError):
        return None

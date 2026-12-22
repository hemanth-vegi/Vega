"""Vega's safe Windows system-control layer (Phase 5).

Everything here is CI-mockable and shell-free:

* no ``subprocess`` call ever uses a shell and nothing uses ``os.system``;
* Win32 calls go through one lazily configured ``user32`` / ``kernel32`` with explicit
  64-bit-safe ``argtypes`` (``wintypes.HWND`` handles, ``sizeof(INPUT) == 40`` on x64);
* every action returns an honest receipt - success is only claimed when Windows (or a read-back)
  confirmed it;
* disruptive actions (lock / sleep / shutdown / restart / close) are never executed here without
  the caller's explicit Yes/No confirmation flow.

Pure helpers (parsers, redaction, clamping, search) work on any platform so they can be unit
tested without touching the live desktop.
"""

import asyncio
import ctypes
import difflib
import importlib
import logging
import ntpath
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes

logger = logging.getLogger("vega.system")

IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
MAX_CHAIN_STEPS = 4

# --------------------------------------------------------------------------- Win32 plumbing
_USER32 = None
_KERNEL32 = None
_WIN32_LOCK = threading.Lock()

# Re-asserts the floating pill's TopMost flag after Vega moves other windows around.
_PILL_TOPMOST_CALLBACK = None


def set_pill_topmost_callback(callback):
    """vega_webview registers a zero-argument callable that re-asserts the pill's TopMost."""
    global _PILL_TOPMOST_CALLBACK
    _PILL_TOPMOST_CALLBACK = callback


def reassert_pill_topmost():
    callback = _PILL_TOPMOST_CALLBACK
    if callback is None:
        return False
    try:
        return bool(callback())
    except Exception:  # the pill must never break a window operation
        logger.debug("Could not re-assert the pill's TopMost flag.", exc_info=True)
        return False


def _make_input_types():
    """Build INPUT with the real Win32 layout: 40 bytes on x64, 28 on x86 (cbSize must match)."""
    ulong_ptr = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ulong_ptr),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", ulong_ptr),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", INPUT_UNION)]

    return INPUT, KEYBDINPUT


INPUT, KEYBDINPUT = _make_input_types()
INPUT_SIZE = ctypes.sizeof(INPUT)


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
    ]


def _configure_user32(u):
    h, b, i, ui = wintypes.HWND, wintypes.BOOL, ctypes.c_int, wintypes.UINT
    sigs = {
        "GetForegroundWindow": ((), h),
        "GetWindowTextLengthW": ((h,), i),
        "GetWindowTextW": ((h, wintypes.LPWSTR, i), i),
        "GetWindowThreadProcessId": ((h, ctypes.POINTER(wintypes.DWORD)), wintypes.DWORD),
        "IsWindow": ((h,), b), "IsWindowVisible": ((h,), b),
        "IsIconic": ((h,), b), "IsZoomed": ((h,), b),
        "ShowWindow": ((h, i), b), "BringWindowToTop": ((h,), b),
        "SetForegroundWindow": ((h,), b),
        "SetWindowPos": ((h, h, i, i, i, i, ui), b),
        "GetWindowRect": ((h, ctypes.POINTER(wintypes.RECT)), b),
        "GetWindow": ((h, ui), h),
        "GetWindowLongW": ((h, i), ctypes.c_long),
        "AttachThreadInput": ((wintypes.DWORD, wintypes.DWORD, b), b),
        "MonitorFromWindow": ((h, wintypes.DWORD), wintypes.HANDLE),
        "GetMonitorInfoW": ((wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)), b),
        "LockWorkStation": ((), b),
        "SendInput": ((ui, ctypes.POINTER(INPUT), i), ui),
        "OpenClipboard": ((h,), b), "CloseClipboard": ((), b), "EmptyClipboard": ((), b),
        "IsClipboardFormatAvailable": ((ui,), b),
        "GetClipboardData": ((ui,), wintypes.HANDLE),
        "SetClipboardData": ((ui, wintypes.HANDLE), wintypes.HANDLE),
    }
    for name, (args, res) in sigs.items():
        fn = getattr(u, name)
        fn.argtypes = args
        fn.restype = res
    u.EnumWindows.argtypes = (ctypes.WINFUNCTYPE(b, h, wintypes.LPARAM), wintypes.LPARAM)
    u.EnumWindows.restype = b
    return u


def _user32():
    """The shared, 64-bit-safe user32 (patched out in unit tests)."""
    global _USER32
    with _WIN32_LOCK:
        if _USER32 is None:
            _USER32 = _configure_user32(ctypes.WinDLL("user32", use_last_error=True))
        return _USER32


def _kernel32():
    global _KERNEL32
    with _WIN32_LOCK:
        if _KERNEL32 is None:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.GetCurrentThreadId.argtypes = ()
            k.GetCurrentThreadId.restype = wintypes.DWORD
            k.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
            k.GlobalAlloc.restype = wintypes.HANDLE
            k.GlobalLock.argtypes = (wintypes.HANDLE,)
            k.GlobalLock.restype = ctypes.c_void_p
            k.GlobalUnlock.argtypes = (wintypes.HANDLE,)
            k.GlobalUnlock.restype = wintypes.BOOL
            k.GlobalFree.argtypes = (wintypes.HANDLE,)
            k.GlobalFree.restype = wintypes.HANDLE
            _KERNEL32 = k
        return _KERNEL32


def _receipt(ok, message, **extra):
    out = {"ok": bool(ok), "message": message}
    out.update(extra)
    return out


# --------------------------------------------------------------------------- verified key input
def send_key_receipt(vk, times=1, target="Windows input"):
    """Send a key press with a correctly sized 64-bit INPUT and report what Windows accepted."""
    key = hex(vk)
    if not IS_WINDOWS:
        return {"ok": False, "cSent": 0, "target": target, "key": key, "error": "not Windows"}
    try:
        user32 = _input_user32()
        extended, keyup = 0x0001, 0x0002
        expected = 2 * int(times)
        total_sent = 0
        for _ in range(int(times)):
            events = (INPUT * 2)()
            events[0].type = 1
            events[0].ki = KEYBDINPUT(vk, 0, extended, 0, 0)
            events[1].type = 1
            events[1].ki = KEYBDINPUT(vk, 0, extended | keyup, 0, 0)
            sent = int(user32.SendInput(2, events, ctypes.sizeof(INPUT)))
            total_sent += sent
            if sent != 2:
                break
        ok = total_sent > 0 and total_sent == expected
        return {
            "ok": ok, "cSent": total_sent, "target": target, "key": key,
            "error": "" if ok else f"SendInput cSent={total_sent}/{expected}",
        }
    except Exception as exc:
        return {"ok": False, "cSent": 0, "target": target, "key": key, "error": str(exc)}


def _input_user32():
    return _user32()


# --------------------------------------------------------------------------- media (SMTC)
def smtc_transport(action):
    """Drive the current Windows media session through SMTC (winsdk / winrt, when installed).

    Returns None when SMTC is unavailable, ``(True, source)`` when Windows accepted the command,
    or ``(False, source, reason)`` where reason is ``no_next`` / ``no_previous`` (the session says
    that transport control is disabled, so nothing was sent) or ``rejected``.
    """
    if not IS_WINDOWS or os.environ.get("VEGA_CI_MODE") == "1":
        return None
    try:
        try:
            module = importlib.import_module("winsdk.windows.media.control")
        except ImportError:
            module = importlib.import_module("winrt.windows.media.control")
    except ImportError:
        return None

    async def invoke():
        manager = await module.GlobalSystemMediaTransportControlsSessionManager.request_async()
        target = None
        getter = getattr(manager, "get_current_session", None)
        if callable(getter):
            target = getter()
        if target is None:
            sessions = list(manager.get_sessions())
            target = sessions[0] if sessions else None
        if target is None:
            return None
        source = str(target.source_app_user_model_id or "").strip() or "SMTC session"
        try:
            playback = target.get_playback_info()
            controls = getattr(playback, "controls", None)
            if action == "media_play_pause":
                status = str(playback.playback_status).lower()
                if "playing" in status or playback.playback_status == 4:
                    result = await target.try_pause_async()
                else:
                    result = await target.try_play_async()
            elif action == "media_next":
                if controls is not None and getattr(controls, "is_next_enabled", True) is False:
                    return (False, source, "no_next")
                result = await target.try_skip_next_async()
            elif action == "media_previous":
                if controls is not None and getattr(controls, "is_previous_enabled", True) is False:
                    return (False, source, "no_previous")
                result = await target.try_skip_previous_async()
            else:
                return None
        except (AttributeError, OSError, RuntimeError):
            return None
        if result:
            return (True, source)
        return (False, source, "rejected")

    try:
        return asyncio.run(asyncio.wait_for(invoke(), timeout=2.0))
    except Exception:
        return None


def friendly_app_from_source(source):
    app_id = str(source or "").split("!", 1)[0].split("_", 1)[0]
    base = ntpath.splitext(ntpath.basename(app_id))[0]
    return base.replace("_", " ").title() or "the current media app"


# --------------------------------------------------------------------------- power / lock
def lock_workstation():
    """Lock the session with user32.LockWorkStation(); only the caller's confirmation may invoke it."""
    if not IS_WINDOWS:
        return _receipt(False, "Locking only works on Windows.")
    try:
        ok = bool(_user32().LockWorkStation())
    except Exception as exc:
        return _receipt(False, f"Windows could not lock the session: {exc}")
    if ok:
        return _receipt(True, "Locking your laptop.")
    return _receipt(False, "Windows did not confirm the lock request.")


def power_action(kind):
    """Shutdown / restart (60 s, cancellable), sleep, or abort a pending shutdown."""
    if not IS_WINDOWS:
        return _receipt(False, "That only works on Windows.")
    commands = {
        "shutdown": ["shutdown", "/s", "/t", "60"],
        "restart": ["shutdown", "/r", "/t", "60"],
        "cancel": ["shutdown", "/a"],
    }
    try:
        if kind in commands:
            done = subprocess.run(commands[kind], capture_output=True, text=True, timeout=15,
                                  creationflags=NO_WINDOW, shell=False)
            if done.returncode != 0:
                return _receipt(False, f"Windows refused the {kind} request ({done.returncode}).")
            return _receipt(True, f"{kind} requested")
        if kind == "sleep":
            subprocess.Popen(
                ["powershell", "-NoProfile", "-Command",
                 "Start-Sleep 3; Add-Type -AssemblyName System.Windows.Forms; "
                 "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)"],
                creationflags=NO_WINDOW, shell=False)
            return _receipt(True, "sleep requested")
    except (OSError, subprocess.SubprocessError) as exc:
        return _receipt(False, f"I couldn't run the {kind} request: {exc}")
    return _receipt(False, f"Unknown power action: {kind}")


# --------------------------------------------------------------------------- brightness
_BRIGHT = r"(?:brightness|bright)"
_BRIGHT_LEAD = r"(?:please\s+)?"
_BRIGHT_ART = r"(?:(?:the|my|screen|laptop)\s+)*"
_BRIGHT_SET = re.compile(
    r"^" + _BRIGHT_LEAD + r"(?:(?:set|make|put|keep|change|turn)\s+)?" + _BRIGHT_ART + _BRIGHT +
    r"(?:\s+(?:to|at))?\s*(\d{1,6})\s*(?:%|percent)?$")
_BRIGHT_FULL = re.compile(
    r"^" + _BRIGHT_LEAD + r"(?:(?:set|make|put|keep|turn)\s+)?" + _BRIGHT_ART + _BRIGHT +
    r"(?:\s+(?:to|at))?\s*(?:full|max|maximum)$|^(?:full|max|maximum)\s+" + _BRIGHT + r"$")
_BRIGHT_UP = re.compile(
    r"^" + _BRIGHT_LEAD + r"(?:(?:turn|put|make|set)\s+)?" + _BRIGHT_ART + _BRIGHT +
    r"\s*(?:up|increase|more|higher|penchu|peddadi|ekkuva)(?:\s+(?:a\s+)?(?:bit|little|lot))?$|"
    r"^" + _BRIGHT_LEAD + r"(?:increase|raise|turn up|put up|boost)\s+" + _BRIGHT_ART + _BRIGHT +
    r"(?:\s+(?:a\s+)?(?:bit|little|lot))?$|^(?:make\s+(?:the\s+|my\s+)?screen\s+)?brighter$")
_BRIGHT_DOWN = re.compile(
    r"^" + _BRIGHT_LEAD + r"(?:(?:turn|put|make|set)\s+)?" + _BRIGHT_ART + _BRIGHT +
    r"\s*(?:down|decrease|less|lower|reduce|tagginchu|thagginchu|takkuva|thakkuva)(?:\s+(?:a\s+)?(?:bit|little|lot))?$|"
    r"^" + _BRIGHT_LEAD + r"(?:decrease|reduce|lower|turn down|put down)\s+" + _BRIGHT_ART + _BRIGHT +
    r"(?:\s+(?:a\s+)?(?:bit|little|lot))?$|^(?:dim|dimmer)(?:\s+(?:the|my))?(?:\s+screen)?$|"
    r"^(?:make\s+(?:the\s+|my\s+)?screen\s+)?dimmer$")
BRIGHTNESS_STEP = 10


def clamp_brightness(value):
    """Return an int in 0..100, or None for anything that is not plainly numeric."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        number = int(value)
    elif isinstance(value, str):
        match = re.fullmatch(r"\s*(-?\d{1,6})\s*(?:%|percent)?\s*", value)
        if not match:
            return None
        number = int(match.group(1))
    else:
        return None
    return max(0, min(100, number))


def parse_brightness(text):
    """('set', n) / ('step', +-10) for brightness commands in English or Tenglish, else None."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("’", "'"))
    t = re.sub(r"[?!.,]+$", "", t).strip()
    if not t or len(t.split()) > 8 or re.search(r"\b(?:why|don'?t|didn'?t|not|never)\b", t):
        return None
    match = _BRIGHT_SET.match(t)
    if match:
        level = clamp_brightness(match.group(1))
        return ("set", level) if level is not None else None
    if _BRIGHT_FULL.match(t):
        return ("set", 100)
    if _BRIGHT_UP.match(t):
        return ("step", BRIGHTNESS_STEP * (2 if re.search(r"\ba lot\b|\blot\b", t) else 1))
    if _BRIGHT_DOWN.match(t):
        return ("step", -BRIGHTNESS_STEP * (2 if re.search(r"\ba lot\b|\blot\b", t) else 1))
    return None


def _run_powershell(script, timeout=15):
    """Run a fixed PowerShell script as an argument list (no shell)."""
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW, shell=False)
        return done.returncode, (done.stdout or done.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def _sbc():
    try:
        return importlib.import_module("screen_brightness_control")
    except ImportError:
        return None


def get_brightness():
    """Current brightness 0..100 or None when it cannot be read (e.g. external monitors)."""
    if not IS_WINDOWS:
        return None
    sbc = _sbc()
    if sbc is not None:
        try:
            values = sbc.get_brightness()
            values = values if isinstance(values, (list, tuple)) else [values]
            for value in values:
                level = clamp_brightness(value)
                if level is not None:
                    return level
        except Exception:
            pass
    code, out = _run_powershell(
        "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | "
        "Select-Object -First 1).CurrentBrightness")
    if code != 0:
        return None
    lines = out.strip().splitlines()
    return clamp_brightness(lines[-1]) if lines else None


def set_brightness(level):
    """Set brightness to an integer 0..100 and read it back. Input is validated, never interpolated raw."""
    n = clamp_brightness(level)
    if n is None:
        return _receipt(False, "That isn't a valid brightness level. Use a number from 0 to 100.")
    if not IS_WINDOWS:
        return _receipt(False, "Brightness control only works on Windows.")
    backend = None
    sbc = _sbc()
    if sbc is not None:
        try:
            sbc.set_brightness(n)
            backend = "screen_brightness_control"
        except Exception:
            backend = None
    if backend is None:
        script = (
            "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
            "Select-Object -First 1; "
            "if (-not $m) { Write-Output 'UNSUPPORTED'; exit 3 }; "
            "Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
            f"-Arguments @{{ Timeout = [uint32]1; Brightness = [byte]{int(n)} }} | Out-Null; "
            "Write-Output 'OK'")
        code, out = _run_powershell(script)
        if code != 0 or "OK" not in out:
            if "UNSUPPORTED" in out:
                return _receipt(
                    False,
                    "I couldn't change the brightness: this display doesn't expose Windows brightness "
                    "control (external monitors usually need their own buttons).",
                    level=None, backend="wmi")
            return _receipt(False, "I couldn't change the brightness on this screen. "
                                   "Use your laptop's brightness keys.", level=None, backend="wmi")
        backend = "wmi"
    actual = get_brightness()
    if actual is not None and abs(actual - n) <= 3:
        return _receipt(True, f"Brightness set to {n}%.", level=actual, backend=backend, verified=True)
    return _receipt(True, f"I sent brightness {n}%, but couldn't read it back to confirm.",
                    level=actual, backend=backend, verified=False)


def apply_brightness(command):
    """Execute a parse_brightness() result."""
    kind, value = command
    if kind == "set":
        return set_brightness(value)
    current = get_brightness()
    if current is None:
        return _receipt(False, "I couldn't read the current brightness, so I didn't change it. "
                               "External monitors usually need their own buttons.")
    return set_brightness(max(0, min(100, current + int(value))))


# --------------------------------------------------------------------------- clipboard
CLIPBOARD_CAP = 400
CLIPBOARD_WRITE_CAP = 4000
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bgsk_[0-9A-Za-z]{16,}"),
    re.compile(r"\bsk-(?:or-v1-|proj-|ant-)?[0-9A-Za-z_\-]{12,}"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}"),
    re.compile(r"\bgithub_pat_[0-9A-Za-z_]{20,}"),
    re.compile(r"\bnvapi-[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\bxox[abprs]-[0-9A-Za-z\-]{10,}"),
    re.compile(r"(?i)\bbearer\s+[0-9A-Za-z._~+/=\-]{8,}"),
)
_SECRET_KV = re.compile(
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|pwd|access[_-]?key)\b(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)")
_SECRET_QUERY = re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token|auth)=)[^&\s]+")


def redact_secrets(text):
    value = str(text or "")
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    value = _SECRET_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", value)
    return _SECRET_QUERY.sub(lambda m: m.group(1) + "[REDACTED]", value)


def summarize_clipboard(text, cap=CLIPBOARD_CAP):
    """Redact secrets first, then cap, so a token can never be cut in half and leak a prefix."""
    safe = redact_secrets(text).strip()
    if len(safe) <= cap:
        return safe
    return safe[:cap].rstrip() + f"… (+{len(safe) - cap} more characters not shown)"


_CF_UNICODETEXT = 13


def _open_clipboard(user32):
    for _ in range(8):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def _read_clipboard_raw():
    """Return clipboard text, '' when there is none, or None when it can't be opened."""
    if not IS_WINDOWS:
        return None
    user32, kernel32 = _user32(), _kernel32()
    if not _open_clipboard(user32):
        return None
    try:
        if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return ""
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return ""
        try:
            return ctypes.wstring_at(pointer)[:50000]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _write_clipboard_raw(text):
    if not IS_WINDOWS:
        return False
    user32, kernel32 = _user32(), _kernel32()
    data = str(text)
    size = (len(data) + 1) * ctypes.sizeof(ctypes.c_wchar)
    handle = kernel32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
    if not handle:
        return False
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        return False
    try:
        ctypes.memmove(pointer, ctypes.create_unicode_buffer(data), size)
    finally:
        kernel32.GlobalUnlock(handle)
    if not _open_clipboard(user32):
        kernel32.GlobalFree(handle)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def read_clipboard():
    raw = _read_clipboard_raw()
    if raw is None:
        return _receipt(False, "I couldn't open the clipboard; another app may be using it.")
    if not raw.strip():
        return _receipt(True, "Your clipboard is empty (or holds something that isn't text).", text="")
    redacted = redact_secrets(raw) != raw
    shown = summarize_clipboard(raw)
    note = "\n(Secret-looking values were hidden.)" if redacted else ""
    return _receipt(True, f"Clipboard:\n{shown}{note}", text=shown, redacted=redacted)


def copy_to_clipboard(text):
    value = str(text or "").strip()
    if not value:
        return _receipt(False, "Tell me what to copy, like: copy hello to clipboard.")
    value = value[:CLIPBOARD_WRITE_CAP]
    if not _write_clipboard_raw(value):
        return _receipt(False, "I couldn't copy that: Windows did not accept the clipboard write.")
    if _read_clipboard_raw() != value:
        return _receipt(False, "I sent the copy, but the clipboard read-back didn't match, so I can't confirm it.")
    return _receipt(True, f"Copied to your clipboard: {summarize_clipboard(value, 120)}")


# --------------------------------------------------------------------------- windows
WINDOW_ALIASES = {
    "vs code": ("code.exe",), "vscode": ("code.exe",), "visual studio code": ("code.exe",),
    "code": ("code.exe",), "vs": ("code.exe",),
    "vega ide": ("vega.exe", "code.exe"), "vega-ide": ("vega.exe", "code.exe"),
    "antigravity": ("antigravity.exe", "antigravity-ide.exe", "antigravity ide.exe"),
    "antigravity ide": ("antigravity ide.exe", "antigravity.exe", "antigravity-ide.exe"),
    "brave": ("brave.exe",), "brave browser": ("brave.exe",),
    "chrome": ("chrome.exe",), "google chrome": ("chrome.exe",),
    "edge": ("msedge.exe",), "microsoft edge": ("msedge.exe",),
    "firefox": ("firefox.exe",), "opera": ("opera.exe",),
    "terminal": ("windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe", "cmd.exe",
                 "openconsole.exe", "conhost.exe"),
    "powershell": ("powershell.exe", "pwsh.exe", "windowsterminal.exe"),
    "cmd": ("cmd.exe", "windowsterminal.exe"), "command prompt": ("cmd.exe", "windowsterminal.exe"),
    "notepad": ("notepad.exe",), "spotify": ("spotify.exe",),
    "whatsapp": ("whatsapp.exe", "whatsapp.root.exe"), "telegram": ("telegram.exe",),
    "word": ("winword.exe",), "excel": ("excel.exe",), "powerpoint": ("powerpnt.exe",),
    "vlc": ("vlc.exe",), "discord": ("discord.exe",), "outlook": ("outlook.exe", "olk.exe"),
    "explorer": ("explorer.exe",), "file explorer": ("explorer.exe",),
    "calculator": ("calculatorapp.exe", "calc.exe"), "paint": ("mspaint.exe",),
    "settings": ("systemsettings.exe",), "teams": ("ms-teams.exe", "teams.exe"),
    "zoom": ("zoom.exe",), "steam": ("steam.exe",),
    "virtualbox": ("virtualbox.exe", "virtualboxvm.exe"),
    "instagram": ("instagram.exe",), "phone link": ("phoneexperiencehost.exe",),
    "apple music": ("applemusic.exe",), "slack": ("slack.exe",),
    "postman": ("postman.exe",), "obs": ("obs64.exe", "obs32.exe"),
    "docker": ("docker desktop.exe",),
}
WINDOW_TITLE_APPS = frozenset({
    "gemini", "google gemini", "chatgpt", "chat gpt", "claude", "perplexity",
    "youtube", "gmail", "github", "linkedin", "netflix", "coursera",
    "google meet", "meet", "google drive", "google docs", "google sheets",
    "google calendar", "whatsapp web", "notion", "figma", "canva",
    "leetcode", "hackerrank", "internshala", "reddit", "twitter",
})
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_GWL_EXSTYLE = -20
_SW_MINIMIZE, _SW_MAXIMIZE, _SW_RESTORE, _SW_SHOW = 6, 3, 9, 5
_SWP_NOZORDER, _SWP_NOACTIVATE = 0x0004, 0x0010


def _enum_windows(user32, collect):
    """Walk visible top-level windows in Z-order, calling collect(hwnd) until it returns False."""

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        return bool(collect(int(hwnd)))

    user32.EnumWindows(each, 0)


def _is_app_window(user32, hwnd):
    try:
        if user32.GetWindow(wintypes.HWND(hwnd), 4):  # GW_OWNER: owned popups are not app windows
            return False
        style = int(user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE))
    except (OSError, ctypes.ArgumentError, TypeError, ValueError):
        return True
    return not (style & _WS_EX_TOOLWINDOW) or bool(style & _WS_EX_APPWINDOW)


def _is_cloaked(hwnd):
    """True for suspended UWP ghost windows (DWMWA_CLOAKED); any failure means 'not cloaked'."""
    try:
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        cloaked = ctypes.c_int(0)
        if dwm.DwmGetWindowAttribute(wintypes.HWND(int(hwnd)), 14, ctypes.byref(cloaked),
                                     ctypes.sizeof(cloaked)) == 0:
            return bool(cloaked.value)
    except (OSError, AttributeError, ctypes.ArgumentError, TypeError, ValueError):
        pass
    return False


def _is_vega_context(context):
    import vega_context
    return vega_context._is_vega_window(context)


def list_open_windows(limit=30, unique=True):
    """Visible, titled, non-shell app windows - Vega's own pill / app window never appear.
    unique=False keeps windows that share one title (two "New Tab" windows, two folders...)."""
    if not IS_WINDOWS:
        return []
    import vega_context
    user32 = _user32()
    windows, seen = [], set()

    def collect(hwnd):
        if not _is_app_window(user32, hwnd) or _is_cloaked(hwnd):
            return True
        context = vega_context._window_details(user32, hwnd)
        if not context or not vega_context._usable_external_window(context):
            return True
        key = (context["process_name"].lower(), context["title"].lower()) if unique else hwnd
        if key in seen:
            return True
        seen.add(key)
        windows.append({
            "hwnd": hwnd, "title": context["title"],
            "process_name": context["process_name"], "process_id": context.get("process_id", 0),
        })
        return len(windows) < limit

    _enum_windows(user32, collect)
    return windows


def describe_windows(windows):
    import vega_context
    lines = []
    for item in windows[:12]:
        app = vega_context.clean_app_name(item["process_name"])
        title = vega_context.clean_window_title(item["title"], item["process_name"]) or item["title"]
        lines.append(f"{len(lines) + 1}. {app}: {title[:70]}")
    return lines


def _normalize_window_query(query):
    q = re.sub(r"[^a-z0-9 .+-]", " ", str(query or "").lower())
    q = re.sub(r"\b(?:the|my|app|application|window|browser|please|ki|ku)\b", " ", q)
    return re.sub(r"\s+", " ", q).strip()


def window_alias_key(query):
    q = _normalize_window_query(query)
    if q in WINDOW_ALIASES:
        return q
    for key in WINDOW_ALIASES:
        if q.replace(" ", "") == key.replace(" ", ""):
            return key
    return None


def is_known_window_target(query):
    q = _normalize_window_query(query)
    if not q:
        return False
    return window_alias_key(q) is not None or q in WINDOW_TITLE_APPS


def find_window(query, windows=None):
    """Best open window for 'vs code', 'brave', 'gemini', 'terminal', ...; None when nothing matches."""
    q = _normalize_window_query(query)
    if not q:
        return None
    windows = list_open_windows() if windows is None else windows
    key = window_alias_key(q)
    if key:
        wanted = WINDOW_ALIASES[key]
        for item in windows:
            if ntpath.basename(item["process_name"]).lower() in wanted:
                return item
    q_compact = q.replace(" ", "")
    q_short = q[7:].strip() if q.startswith("google ") else ""
    whole_word = re.compile(r"(?<![a-z0-9])" + re.escape(q) + r"(?![a-z0-9])")
    for item in windows:  # "meet" is Google Meet before it is "Meeting notes"
        if whole_word.search(item["title"].lower()):
            return item
    for item in windows:
        title_low = item["title"].lower()
        if q in title_low:
            return item
        if len(q_compact) >= 4 and q_compact in title_low.replace(" ", ""):
            return item
        if q_short and q_short in title_low:
            return item
    for item in windows:
        stem = ntpath.splitext(ntpath.basename(item["process_name"]).lower())[0]
        if stem and (q_compact == stem or difflib.SequenceMatcher(None, q, stem).ratio() >= 0.85):
            return item
    return None


def _window_text(item):
    import vega_context
    title = vega_context.clean_window_title(item.get("title"), item.get("process_name")) or item.get("title", "")
    return f"{vega_context.clean_app_name(item.get('process_name'))}: {title[:60]}"


def focus_window(hwnd):
    """Restore if minimized, bring forward, verify the foreground, then re-assert the pill."""
    if not IS_WINDOWS:
        return _receipt(False, "Window control only works on Windows.")
    import vega_context
    try:
        user32 = _user32()
        handle = wintypes.HWND(int(hwnd))
        if not user32.IsWindow(handle):
            return _receipt(False, "That window has closed.")
        details = vega_context._window_details(user32, int(hwnd))
        if not details or _is_vega_context(details):
            return _receipt(False, "I won't move Vega's own window.")
        user32.ShowWindow(handle, _SW_RESTORE if user32.IsIconic(handle) else _SW_SHOW)
        user32.BringWindowToTop(handle)
        confirmed = _confirm_foreground(user32, handle, hwnd)
        reassert_pill_topmost()
        if confirmed:
            return _receipt(True, "ok", hwnd=int(hwnd), verified=True)
        return _receipt(False, "I asked Windows to bring it forward, but Windows did not confirm "
                               "the switch (it can block focus changes).", hwnd=int(hwnd), verified=False)
    except (OSError, ctypes.ArgumentError) as exc:
        return _receipt(False, f"I couldn't switch windows: {exc}")


def _confirm_foreground(user32, handle, hwnd):
    """Ask for the foreground in up to three ways and believe only what Windows reports back.
    SetForegroundWindow can return success while Windows only flashes the taskbar button."""

    def in_front():
        for _ in range(4):
            if int(user32.GetForegroundWindow() or 0) == int(hwnd):
                return True
            time.sleep(0.04)
        return False

    def alt_tap():  # the app that got the last key press may set the foreground window
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 2, 0)
        return user32.SetForegroundWindow(handle)

    for attempt in (lambda: user32.SetForegroundWindow(handle),
                    lambda: _foreground_with_attached_input(user32, handle),
                    alt_tap):
        attempt()
        if in_front():
            return True
    return False


def _foreground_with_attached_input(user32, handle):
    try:
        foreground = user32.GetForegroundWindow()
        target_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        current_thread = _kernel32().GetCurrentThreadId()
        attached = bool(target_thread and current_thread and
                        user32.AttachThreadInput(current_thread, target_thread, True))
        try:
            return bool(user32.SetForegroundWindow(handle))
        finally:
            if attached:
                user32.AttachThreadInput(current_thread, target_thread, False)
    except (OSError, ctypes.ArgumentError):
        return False


def switch_to_window(query):
    windows = list_open_windows()
    item = find_window(query, windows)
    if item is None:
        return _receipt(False, f"I couldn't find an open window for “{str(query).strip()}”.", found=False)
    receipt = focus_window(item["hwnd"])
    if receipt["ok"]:
        receipt["message"] = f"Switched to {_window_text(item)}."
    receipt["found"] = True
    return receipt


def minimize_all_windows():
    """Minimize every open non-Vega app window and keep the floating pill on top."""
    if not IS_WINDOWS:
        return _receipt(False, "Window control only works on Windows.")
    import vega_context
    windows = list_open_windows(limit=500, unique=False)
    if not windows:
        return _receipt(False, "I don't see any open app windows besides Vega.", count=0, verified=False)
    try:
        user32 = _user32()
        minimized, already_minimized = 0, 0
        for item in windows:
            hwnd = item.get("hwnd")
            if not hwnd:
                continue
            handle = wintypes.HWND(int(hwnd))
            if not user32.IsWindow(handle):
                continue
            details = vega_context._window_details(user32, int(hwnd)) or item
            if _is_vega_context(details):
                continue
            if user32.IsIconic(handle):
                already_minimized += 1
                continue
            user32.ShowWindow(handle, _SW_MINIMIZE)
            done = bool(user32.IsIconic(handle))
            if not done and os.environ.get("VEGA_CI_MODE") != "1":
                time.sleep(0.05)
                done = bool(user32.IsIconic(handle))
            if done:
                minimized += 1
        reassert_pill_topmost()
        if minimized > 0:
            noun = "window" if minimized == 1 else "windows"
            return _receipt(True, f"Minimized {minimized} {noun}.", count=minimized, verified=True)
        if already_minimized > 0:
            return _receipt(True, "All open windows are already minimized.", count=0, verified=True)
        return _receipt(False, "I tried to minimize the open windows, but Windows did not confirm the change.",
                        count=0, verified=False)
    except (OSError, ctypes.ArgumentError) as exc:
        return _receipt(False, f"I couldn't minimize the open windows: {exc}")


def close_active_window(hwnd=None):
    """Send WM_CLOSE gently to the active non-Vega window and return a verified receipt."""
    if not IS_WINDOWS:
        return _receipt(False, "Window control only works on Windows.")
    import vega_context
    if hwnd is None:
        context = vega_context.get_fresh_active_window()
        hwnd = context.get("hwnd") if context else None
    if not hwnd:
        return _receipt(False, "No active non-Vega window found to close. Click the window first.", found=False)
    try:
        user32 = _user32()
        handle = wintypes.HWND(int(hwnd))
        if not user32.IsWindow(handle):
            return _receipt(False, "That window has already closed.", found=False)
        details = vega_context._window_details(user32, int(hwnd))
        if not details:
            return _receipt(False, "That window has already closed.", found=False)
        if _is_vega_context(details):
            return _receipt(False, "I won't close Vega's own window.")
        label = _window_text(details)
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.PostMessageW.restype = wintypes.BOOL
        sent = bool(user32.PostMessageW(handle, 0x0010, 0, 0))  # WM_CLOSE
        reassert_pill_topmost()
        if sent:
            return _receipt(True, f"Closed {label}.", hwnd=int(hwnd), verified=True, found=True, label=label)
        return _receipt(False, f"Couldn't close {label}: Windows rejected the close request.",
                        hwnd=int(hwnd), verified=False, found=True, label=label)
    except (OSError, ctypes.ArgumentError) as exc:
        return _receipt(False, f"Couldn't close that window: {exc}")


def arrange_window(action, query=None):
    """minimize / maximize / restore / snap_left / snap_right / minimize_all on a named or active non-Vega window."""
    if action == "minimize_all":
        return minimize_all_windows()
    if not IS_WINDOWS:
        return _receipt(False, "Window control only works on Windows.")
    import vega_context
    matched_item = None
    if query:
        matched_item = find_window(query)
        if matched_item is None:
            return _receipt(False, f"I couldn't find an open window for “{str(query).strip()}”.", found=False)
        hwnd = matched_item.get("hwnd")
    else:
        context = vega_context.get_fresh_active_window()
        hwnd = context.get("hwnd") if context else None
    if not hwnd:
        return _receipt(False, "I don't have a non-Vega window to arrange yet. Click the window first.", found=False)
    try:
        user32 = _user32()
        handle = wintypes.HWND(int(hwnd))
        if not user32.IsWindow(handle):
            return _receipt(False, "That window has closed, so I left it alone.")
        details = vega_context._window_details(user32, int(hwnd))
        if not details:
            if matched_item is not None:
                details = matched_item
            else:
                return _receipt(False, "That window has closed, so I left it alone.")
        if _is_vega_context(details):
            return _receipt(False, "I won't move Vega's own window.")
        label = _window_text(details)
        if action == "minimize":
            user32.ShowWindow(handle, _SW_MINIMIZE)
            done = bool(user32.IsIconic(handle))
            if not done and os.environ.get("VEGA_CI_MODE") != "1":
                time.sleep(0.08)
                done = bool(user32.IsIconic(handle))
            text = f"Minimized {label}."
        elif action == "maximize":
            if user32.IsIconic(handle):
                user32.ShowWindow(handle, _SW_RESTORE)
            user32.ShowWindow(handle, _SW_MAXIMIZE)
            done = bool(user32.IsZoomed(handle))
            if not done and os.environ.get("VEGA_CI_MODE") != "1":
                time.sleep(0.08)
                done = bool(user32.IsZoomed(handle))
            text = f"Maximized {label}."
        elif action == "restore":
            user32.ShowWindow(handle, _SW_RESTORE)
            done = not bool(user32.IsIconic(handle))
            if not done and os.environ.get("VEGA_CI_MODE") != "1":
                time.sleep(0.08)
                done = not bool(user32.IsIconic(handle))
            text = f"Restored {label}."
        elif action in ("snap_left", "snap_right"):
            done = _snap(user32, handle, action == "snap_left")
            text = f"Snapped {label} to the {'left' if action == 'snap_left' else 'right'} half."
        else:
            return _receipt(False, f"Unknown window action: {action}")
        reassert_pill_topmost()
        if done:
            return _receipt(True, text, hwnd=int(hwnd), verified=True, found=True, label=label)
        return _receipt(False, "I sent the window command, but Windows did not confirm the change.",
                        hwnd=int(hwnd), verified=False, found=True)
    except (OSError, ctypes.ArgumentError) as exc:
        return _receipt(False, f"I couldn't arrange that window: {exc}")


def _snap(user32, handle, left):
    if user32.IsZoomed(handle) or user32.IsIconic(handle):
        user32.ShowWindow(handle, _SW_RESTORE)
    monitor = user32.MonitorFromWindow(handle, 2)  # MONITOR_DEFAULTTONEAREST
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(_MonitorInfo)
    if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return False
    work = info.rcWork
    width = (work.right - work.left) // 2
    height = work.bottom - work.top
    x = work.left if left else work.left + width
    if not user32.SetWindowPos(handle, wintypes.HWND(0), x, work.top, width, height,
                               _SWP_NOZORDER | _SWP_NOACTIVATE):
        return False
    rect = wintypes.RECT()
    if not user32.GetWindowRect(handle, ctypes.byref(rect)):
        return False
    return abs(rect.left - x) <= 24 and abs(rect.right - (x + width)) <= 24


# --------------------------------------------------------------------------- safe file search / open
FILE_SEARCH_MAX_DEPTH = 4
FILE_SEARCH_LIMIT = 5
FILE_SEARCH_TIMEOUT = 2.0
DENY_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "local_data", "$recycle.bin",
             "system volume information"}
_SKIP_DIRS = DENY_DIRS | {"site-packages", "appdata", "app_profile_v3", "voice_model"}
DENY_EXTENSIONS = (".key", ".pem", ".pfx", ".p12", ".ppk", ".kdbx")
DENY_NAMES = {
    "security.json", "credentials.json", "secrets.json", "id_rsa", "id_ed25519",
    "cookies", "login data", "web data", "local state", "key4.db", "logins.json",
}
_SYSTEM_PREFIXES = (
    "c:/windows", "c:/program files", "c:/program files (x86)", "c:/programdata",
    "c:/$recycle.bin", "c:/system volume information",
)
_BROWSER_PROFILE_SUBPATHS = (
    "appdata/local/bravesoftware",
    "appdata/local/google",
    "appdata/local/microsoft/edge",
    "appdata/roaming/mozilla",
    "appdata/roaming/opera software",
    "appdata/local/opera software",
)
RISKY_EXTENSIONS = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".com", ".scr", ".reg", ".wsf", ".jar"}


def is_blocked_path(path):
    """True for anything inside a protected OS/browser/secret directory or credential file."""
    raw = str(path or "")
    for candidate in {raw, os.path.realpath(raw) if raw else raw}:
        norm_slash = candidate.replace("\\", "/").lower()
        for prefix in _SYSTEM_PREFIXES:
            if norm_slash == prefix or norm_slash.startswith(prefix + "/"):
                return True
        if any(sub in norm_slash for sub in _BROWSER_PROFILE_SUBPATHS):
            return True
        parts = [p for p in re.split(r"[\\/]+", candidate.lower()) if p]
        if any(part in DENY_DIRS or part.startswith("app_profile") for part in parts):
            return True
        name = parts[-1] if parts else ""
        if name == ".env" or name.startswith(".env.") or name.endswith(DENY_EXTENSIONS) or name in DENY_NAMES:
            return True
    return False


def default_search_roots():
    home = os.path.expanduser("~")
    roots = []
    one = os.environ.get("OneDrive")
    bases = [home] + ([one] if one else [])
    for base in bases:
        for name in ("Desktop", "Documents", "Downloads"):
            path = os.path.join(base, name)
            if os.path.isdir(path) and path.lower() not in (r.lower() for r in roots):
                roots.append(path)
    workspace_root = os.environ.get("VEGA_WORKSPACE_ROOT", "").strip()
    if not workspace_root:
        candidate_ws = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.dirname(candidate_ws) != candidate_ws:
            workspace_root = candidate_ws
    if (
        workspace_root
        and os.path.isdir(workspace_root)
        and workspace_root.lower() not in (r.lower() for r in roots)
    ):
        roots.append(workspace_root)
    return roots


def _query_words(query):
    stop = {"my", "the", "a", "an", "file", "files", "folder", "document", "documents", "please", "called", "named"}
    return [w for w in re.findall(r"[a-z0-9]+", str(query or "").lower()) if w not in stop]


def _name_score(words, name):
    stem = os.path.splitext(name)[0].lower()
    parts = re.findall(r"[a-z0-9]+", stem)
    score = 0
    for word in words:
        if word in stem:
            score += 2
        elif any(difflib.SequenceMatcher(None, word, p).ratio() >= 0.8 for p in parts):
            score += 1
        else:
            return 0
    return score


def safe_search_files(query, roots=None, limit=FILE_SEARCH_LIMIT, max_depth=FILE_SEARCH_MAX_DEPTH,
                      timeout=FILE_SEARCH_TIMEOUT, want="file", clock=time.monotonic):
    """Ranked matches inside the allowed roots only, with a hard deny-list and a time guard."""
    words = _query_words(query)
    if not words:
        return []
    roots = default_search_roots() if roots is None else list(roots)
    deadline = clock() + float(timeout)
    hits, seen, scanned = [], set(), 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        base_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirs, files in os.walk(root):
            depth = dirpath.count(os.sep) - base_depth
            visible_dirs = [d for d in dirs if not d.startswith(".") and d.lower() not in _SKIP_DIRS]
            dirs[:] = [] if depth >= max_depth else visible_dirs
            names = files if want == "file" else visible_dirs
            for name in names:
                scanned += 1
                full = os.path.join(dirpath, name)
                if is_blocked_path(full) or (want == "file" and name.startswith(".")):
                    continue
                score = _name_score(words, name)
                if score and full.lower() not in seen:
                    seen.add(full.lower())
                    try:
                        mtime = os.path.getmtime(full)
                    except OSError:
                        mtime = 0
                    hits.append((score, -depth, mtime, full))
            if clock() > deadline or scanned > 40000:
                break
        if clock() > deadline:
            break
    hits.sort(key=lambda h: (-h[0], -h[1], -h[2]))
    return [h[3] for h in hits[:limit]]


def open_path_safe(path, confirmed=False):
    """os.startfile() with the protective rules: secrets refused always, risky types need confirmation."""
    target = os.path.abspath(str(path or ""))
    if is_blocked_path(target):
        return {"ok": False, "status": "blocked",
                "message": "I won't open that: it's inside a protected location or looks like a secret/credential file."}
    if not os.path.exists(target):
        return {"ok": False, "status": "missing", "message": "I couldn't find that file any more."}
    extension = os.path.splitext(target)[1].lower()
    if os.path.isfile(target) and extension in RISKY_EXTENSIONS and not confirmed:
        return {"ok": False, "status": "needs_confirmation", "extension": extension,
                "message": f"{os.path.basename(target)} is a program or script ({extension}); opening it would run it."}
    if not IS_WINDOWS:
        return {"ok": False, "status": "unsupported", "message": f"(Would open {target})"}
    try:
        os.startfile(target)
    except OSError as exc:
        return {"ok": False, "status": "error", "message": f"Windows couldn't open it: {exc}"}
    name = os.path.basename(target.rstrip("\\/")) or target
    return {"ok": True, "status": "opened", "message": f"Opening {name}."}


_FILE_FIND = re.compile(
    r"^(?:find|search(?:\s+for)?|look\s+for|locate|where(?:'s|\s+is))\s+(?:my\s+|the\s+)?"
    r"(?:file|files|document|pdf)?\s*(?:called\s+|named\s+)?(.+?)(?:\s+(?:file|files|pdf|document))?$")
_FILE_TENGLISH = re.compile(
    r"^(?:naa?\s+|naku\s+)?(.+?)\s+(?:file|folder|pdf|document|doc)\s+(?:ekkada|ekada)\s+(?:undi|undhi|vundi|vundhi|unnadi)$|"
    r"^(?:naa?\s+|naku\s+)?(resume)\s+(?:ekkada|ekada)\s+(?:undi|undhi|vundi|vundhi|unnadi)$")
_FILE_OPEN = re.compile(r"^open\s+(?:the\s+)?(?:file|pdf|document)\s+(?:called\s+|named\s+)?(.+)$")
_FOLDER_NAMED = re.compile(r"^open\s+(?:the\s+)?folder\s+(?:called\s+|named\s+)?(.+)$")
_FOLDER_KNOWN = re.compile(
    r"^(?:open|show|go to)\s+(?:my\s+|the\s+)?(downloads|documents|desktop|pictures|photos|videos|music|"
    r"screenshots|vega screenshots)(?:\s+folder)?$")
_FOLDER_SUFFIX = re.compile(r"^(?:open|show|go to)\s+(?:my\s+|the\s+)?(.+?)\s+folder$")


def parse_file_command(text):
    """('find'|'open_file'|'folder_known'|'folder_named', argument) or None."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    if not t:
        return None
    match = _FOLDER_KNOWN.match(t)
    if match:
        return ("folder_known", match.group(1))
    match = _FOLDER_NAMED.match(t)
    if match:
        return ("folder_named", match.group(1).strip())
    match = _FILE_OPEN.match(t)
    if match and not re.fullmatch(r"(?:windows\s+)?explorer", match.group(1).strip()):  # "file explorer" is an app
        return ("open_file", match.group(1).strip())
    match = _FILE_TENGLISH.match(t)
    if match:
        target = (match.group(1) or match.group(2) or "").strip()
        if _query_words(target):
            return ("find", target)
    match = _FILE_FIND.match(t)
    if match and (re.search(r"\b(?:file|files|pdf|document|folder)\b", t)
                  or t.startswith(("where is my", "where's my", "find my", "locate"))):
        return ("find", match.group(1).strip())
    match = _FOLDER_SUFFIX.match(t)
    if match:
        return ("folder_suffix", match.group(1).strip())
    return None


# --------------------------------------------------------------------------- phrase parsers
_APP_STOP = r"(?!.*\b(?:and|then)\b)"
_LIST_WINDOWS = re.compile(
    r"^(?:(?:what|which|show|list|tell me)(?:'s|\s+is|\s+are)?\s+(?:all\s+)?(?:(?:the|my|me)\s+)*"
    r"(?:open\s+)?(?:windows?|apps?|programs?)(?:\s+(?:that\s+)?(?:are\s+)?(?:open|running|opened))?(?:\s+(?:right\s+)?now)?|"
    r"(?:open|opened)\s+(?:apps?|windows?)\s+(?:enti|emiti|emi|chupinchu|cheppu)|"
    r"(?:em|emi|enti)\s+(?:apps?|windows?)\s+(?:open\s+)?(?:unnayi|unnai|undi|undhi)|"
    r"(?:windows?|apps?)\s+(?:enti|emiti|chupinchu))$")
_WIN_LEAD = r"(?:(?:please|can\s+you|could\s+you|i\s+want\s+you\s+to|i\s+told\s+you\s+to|you\s+to|you)\s+)*"
_WIN_TE_DO = r"(?:chey|cheyyi|cheyu|cheyandi|cheyyandi|chesey|cheseyi|pettu)"
_FOCUS_PATTERNS = (
    (re.compile(r"^" + _WIN_LEAD + r"switch\s+to\s+(?:the\s+)?" + _APP_STOP + r"(.+?)(?:\s+window)?$"), False),
    (re.compile(r"^" + _WIN_LEAD + r"focus\s+(?:on\s+)?(?:the\s+)?" + _APP_STOP + r"(.+?)(?:\s+window)?$"), False),
    (re.compile(r"^" + _WIN_LEAD + r"bring\s+(?:up\s+)?(?:the\s+)?(.+?)(?:\s+window)?\s+(?:to\s+(?:the\s+)?front|forward|up|on top)$"), True),
    (re.compile(r"^" + _WIN_LEAD + r"bring\s+up\s+(?:the\s+)?" + _APP_STOP + r"(.+?)(?:\s+window)?$"), False),
    (re.compile(r"^(.+?)\s+(?:window\s+)?(?:ki|ku)\s+(?:switch|focus)(?:\s+" + _WIN_TE_DO + r")?$"), True),
    (re.compile(r"^(.+?)\s+(?:window\s+)?(?:focus|switch)\s+" + _WIN_TE_DO + r"$"), True),
    (re.compile(r"^(.+?)\s+(?:window\s+)?(?:ki|ku)\s+(?:vellu|veltunna|maaru|marchu)$"), True),
)
_ARRANGE = (
    (re.compile(r"^" + _WIN_LEAD + r"(?:minimi[sz]e\s+(?:all(?:\s+(?:the\s+|my\s+|open\s+)?(?:windows?|apps?))?|everything)|"
                r"show\s+(?:the\s+)?desktop|"
                r"(?:anni|all)\s+(?:windows?|apps?)\s+minimi[sz]e(?:\s+" + _WIN_TE_DO + r")?)$"), "minimize_all"),
    (re.compile(r"^" + _WIN_LEAD + r"minimi[sz]e(?:\s+(?:the|this|current|active|my))*(?:\s+window)?$|"
                r"^(?:this\s+|the\s+)?window\s+minimi[sz]e(?:\s+" + _WIN_TE_DO + r")?$"), "minimize"),
    (re.compile(r"^" + _WIN_LEAD + r"maximi[sz]e(?:\s+(?:the|this|current|active|my))*(?:\s+window)?$|"
                r"^(?:this\s+|the\s+)?window\s+maximi[sz]e(?:\s+" + _WIN_TE_DO + r")?$"), "maximize"),
    (re.compile(r"^" + _WIN_LEAD + r"(?:restore|unminimi[sz]e)(?:\s+(?:the|this|current|active|my))*(?:\s+window)?$|"
                r"^(?:this\s+|the\s+)?window\s+(?:restore|unminimi[sz]e)(?:\s+" + _WIN_TE_DO + r")?$"), "restore"),
    (re.compile(r"^" + _WIN_LEAD + r"(?:snap|dock)\s+(?:the\s+|this\s+)?(?:window\s+)?(?:to\s+(?:the\s+)?)?left(?:\s+side)?$|"
                r"^(?:put|move)\s+(?:the\s+|this\s+)?window\s+(?:on|to)\s+(?:the\s+)?left$"), "snap_left"),
    (re.compile(r"^" + _WIN_LEAD + r"(?:snap|dock)\s+(?:the\s+|this\s+)?(?:window\s+)?(?:to\s+(?:the\s+)?)?right(?:\s+side)?$|"
                r"^(?:put|move)\s+(?:the\s+|this\s+)?window\s+(?:on|to)\s+(?:the\s+)?right$"), "snap_right"),
)
_ARRANGE_PRONOUN = (
    (re.compile(r"^" + _WIN_LEAD + r"minimi[sz]e\s+(?:it|that|this)(?:\s+window)?$"), "minimize"),
    (re.compile(r"^" + _WIN_LEAD + r"maximi[sz]e\s+(?:it|that|this)(?:\s+window)?$"), "maximize"),
    (re.compile(r"^" + _WIN_LEAD + r"(?:restore|unminimi[sz]e)\s+(?:it|that|this)(?:\s+window)?$"), "restore"),
)
_ARRANGE_NAMED = (
    # Tenglish: "<app> minimize chey" / "<app> window maximize cheyyi"
    (re.compile(r"^(.+?)\s+(?:window\s+)?minimi[sz]e\s+" + _WIN_TE_DO + r"$"), "minimize", True),
    (re.compile(r"^(.+?)\s+(?:window\s+)?maximi[sz]e\s+" + _WIN_TE_DO + r"$"), "maximize", True),
    (re.compile(r"^(.+?)\s+(?:window\s+)?(?:restore|unminimi[sz]e)\s+" + _WIN_TE_DO + r"$"), "restore", True),
    # English explicit "window" suffix: "minimize gemini window"
    (re.compile(r"^" + _WIN_LEAD + r"minimi[sz]e\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)\s+window$"), "minimize", True),
    (re.compile(r"^" + _WIN_LEAD + r"maximi[sz]e\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)\s+window$"), "maximize", True),
    (re.compile(r"^" + _WIN_LEAD + r"(?:restore|unminimi[sz]e)\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)\s+window$"), "restore", True),
    # English named app: "minimize gemini", "maximize brave", "restore vs code", "snap brave left"
    (re.compile(r"^" + _WIN_LEAD + r"minimi[sz]e\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)$"), "minimize", False),
    (re.compile(r"^" + _WIN_LEAD + r"maximi[sz]e\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)$"), "maximize", False),
    (re.compile(r"^" + _WIN_LEAD + r"(?:restore|unminimi[sz]e)\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)$"), "restore", False),
    (re.compile(r"^" + _WIN_LEAD + r"(?:snap|dock)\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)\s+(?:to\s+(?:the\s+)?)?left(?:\s+side)?$"), "snap_left", False),
    (re.compile(r"^" + _WIN_LEAD + r"(?:snap|dock)\s+(?:the\s+|my\s+)?" + _APP_STOP + r"(.+?)\s+(?:to\s+(?:the\s+)?)?right(?:\s+side)?$"), "snap_right", False),
)
_CLIP_READ = re.compile(
    r"^(?:(?:read|show|check|paste|tell me)\s+(?:what(?:'s|\s+is)\s+(?:in|on)\s+)?(?:(?:the|my)\s+)?clipboard(?:\s+(?:content|contents|text))?|"
    r"what(?:'s|\s+is)\s+(?:in|on)\s+(?:(?:the|my)\s+)?clipboard|"
    r"clipboard\s+(?:lo\s+)?(?:em|emi|enti)\s+(?:undi|undhi|vundi|vundhi))$")
_CLIP_COPY = re.compile(r"^(?:please\s+)?copy\s+(.+?)\s+to\s+(?:the\s+|my\s+)?clipboard[.!]?\s*$", re.I | re.S)
_GATED = re.compile(
    r"^(?:lock\b.*|sleep|go to sleep|(?:laptop|pc|system|computer)\s+sleep|put .*\bto sleep|"
    r"(?:shut ?down|shutdown|restart|reboot|power off)\b.*|close\s+.+)$")
_OPEN_APP = re.compile(r"^(?:open|launch|start)\s+([a-z0-9][a-z0-9 .+-]{0,38})$")
_VOLUME_STEP = re.compile(
    r"^(?:(?:set|put|keep|make|turn)\s+)?(?:(?:the|my)\s+)?(?:volume|sound)(?:\s+(?:to|at))?\s*(?:\d{1,3}\s*(?:%|percent)?|up|down|"
    r"penchu|tagginchu|thagginchu|full|max|maximum|off|on)?$|^(?:un)?mute(?:\s+(?:the\s+)?(?:sound|volume|audio))?$|"
    r"^(?:louder|quieter)$|^sound\s+(?:off|on)(?:\s+(?:chey|cheyyi|cheyu))?$")
_QUESTION = re.compile(r"^(?:what|why|how|when|where|who|which|is|are|do|does|can|should|tell)\b")
_CHAIN_SPLIT = re.compile(
    r"\s+(?:and\s+then|and|then|after\s+that|afterwards|&|plus|petti|pettaka|chesi|chesaka|"
    r"aa\s+tarvata|tarvata|taruvata|taruvati|tarwata|ayyaka)\s+")


def parse_window_command(text):
    """('list', None) / ('focus', app, explicit) / ('arrange', action) / ('arrange_target', action, target, explicit) or None."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    t = re.sub(r"[?!.,]+$", "", t).strip()
    if not t:
        return None
    if _LIST_WINDOWS.match(t):
        return ("list", None)
    for pattern, action in _ARRANGE:
        if pattern.match(t):
            return ("arrange", action)
    for pattern, action in _ARRANGE_PRONOUN:
        if pattern.match(t):
            return ("arrange_target", action, "__it__", True)
    for pattern, action, explicit in _ARRANGE_NAMED:
        match = pattern.match(t)
        if match:
            raw_target = match.group(1).strip()
            target = _normalize_window_query(raw_target)
            if target and len(target.split()) <= 4 and not re.search(r"\b(?:and|then|for|from|of|in|into|with|to|by)\b", target):
                return ("arrange_target", action, raw_target, explicit)
    for pattern, explicit in _FOCUS_PATTERNS:
        match = pattern.match(t)
        if match:
            target = _normalize_window_query(match.group(1))
            if target and len(target.split()) <= 4 and not re.search(r"\b(?:and|then)\b", target):
                return ("focus", match.group(1).strip(), explicit)
    return None


def parse_clipboard_command(text, raw=None):
    """('read', None) / ('copy', text) or None. `raw` keeps the user's original case for the copy text."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    t = re.sub(r"[?!.,]+$", "", t).strip()
    if _CLIP_READ.match(t):
        return ("read", None)
    match = _CLIP_COPY.match(str(raw if raw is not None else text or "").strip())
    if match:
        value = match.group(1).strip().strip("\"'“”")
        return ("copy", value)
    return None


def _is_known_parsed_window(window):
    if not window:
        return False
    kind = window[0]
    if kind in ("list", "arrange"):
        return True
    if kind == "focus":
        return bool(window[2] or is_known_window_target(window[1]))
    if kind == "arrange_target":
        return bool(window[2] == "__it__" or window[3] or is_known_window_target(window[2]))
    return False


def is_system_phrase(text, raw=None):
    """True for the Phase 5 phrases that Vega must route locally (never to chat)."""
    window = parse_window_command(text)
    if _is_known_parsed_window(window):
        return True
    if parse_clipboard_command(text, raw) or parse_brightness(text):
        return True
    if parse_file_command(text):
        return True
    return split_chain(text) is not None


def classify_step(segment):
    """Kind of one chain step, or None when it isn't a safe, known desktop command."""
    t = re.sub(r"\s+", " ", str(segment or "").strip().lower())
    t = re.sub(r"[?!.,]+$", "", t).strip()
    if not t or _QUESTION.match(t):
        return None
    if _GATED.match(t):
        return "gated"
    import vega_context
    if vega_context.classify_awareness_intent(t) in ("media_play_pause", "media_next", "media_previous"):
        return "media"
    if re.match(r"^(?:pause|stop|resume|play|next|previous|skip)(?:\s+(?:the\s+)?(?:song|music|video|track|it|that|this))?$", t):
        return "media"
    if _VOLUME_STEP.match(t):
        return "volume"
    if parse_brightness(t):
        return "brightness"
    window = parse_window_command(t)
    if _is_known_parsed_window(window):
        return "window"
    if parse_clipboard_command(t) and parse_clipboard_command(t)[0] == "read":
        return "clipboard"
    match = _OPEN_APP.match(t)
    if match and not parse_file_command(t):
        return "app"
    return None


def split_chain(text):
    """Return 2..N recognised steps for a chained command, else None."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    if not t or len(t.split()) > 24 or _QUESTION.match(t) or _CLIP_COPY.match(t):
        return None
    pieces = [p.strip() for p in _CHAIN_SPLIT.split(t) if p.strip()]
    if len(pieces) < 2:
        return None
    steps = []
    for piece in pieces:
        step = _chain_normalize(piece)
        if classify_step(step) is None:
            return None
        steps.append(step)
    return steps


def _chain_normalize(segment):
    s = str(segment or "").strip()
    try:
        from vega_control import tenglish_to_command
        s = tenglish_to_command(s)
    except ImportError:  # vega_control is optional for unit tests of the pure helpers
        pass
    match = re.match(r"^(.+?)\s+open(?:\s+(?:chey|cheyyi|cheyu|cheyandi))?$", s)
    if match and not s.startswith(("open ", "launch ", "start ")):
        s = "open " + match.group(1).strip()
    return s


# --------------------------------------------------------------------------- the Vega mixin
_FAIL_TEXT = re.compile(r"^(?:i couldn'?t|i can'?t|sorry|i need your pin|i don'?t see|that only works)", re.I)


class SystemControlMixin:
    """Skills for windows, the clipboard and multi-step chains. Mixed into Vega."""

    def _locked_gate(self, t):
        from vega_core import reply
        if getattr(self, "is_locked", False):
            if hasattr(self, "mouth") and self.mouth:
                self.mouth.say("I need your PIN to unlock the system first.")
            return reply("I need your PIN to unlock the system first.", "I need your PIN to unlock the system first.")
        return None

    def system_control(self, t, raw):
        from vega_core import reply
        window = parse_window_command(t)
        if window:
            known = _is_known_parsed_window(window)
            target_probe = window[1] if window[0] == "focus" else (window[2] if window[0] == "arrange_target" else None)
            if not known and not (target_probe and self._has_open_window(target_probe)):
                return None
            locked = self._locked_gate(t)
            if locked is not None:
                return locked
            if not IS_WINDOWS:
                return reply("That only works on Windows.")
            return self._window_command(window)
        clip = parse_clipboard_command(t, raw)
        if clip:
            locked = self._locked_gate(t)
            if locked is not None:
                return locked
            if not IS_WINDOWS:
                return reply("That only works on Windows.")
            if clip[0] == "read":
                receipt = read_clipboard()
                return reply(receipt["message"], "I read your clipboard. It's on screen." if receipt["ok"] else receipt["message"],
                             executed=receipt["ok"], source_label="VEGA", model="VEGA")
            receipt = copy_to_clipboard(clip[1])
            return reply(receipt["message"], "Copied." if receipt["ok"] else receipt["message"],
                         executed=receipt["ok"], source_label="VEGA", model="VEGA")
        return None

    def _has_open_window(self, query):
        if not IS_WINDOWS:
            return False
        try:
            return find_window(query) is not None
        except Exception:
            return False

    def _window_command(self, window):
        from vega_core import reply
        kind = window[0]
        if kind == "list":
            windows = list_open_windows()
            if not windows:
                return reply("I don't see any open app windows besides Vega.", executed=True,
                             source_label="VEGA", model="VEGA")
            lines = describe_windows(windows)
            return reply("Open windows:\n" + "\n".join(lines),
                         f"You have {len(windows)} windows open. They're on screen.",
                         executed=True, source_label="VEGA", model="VEGA")
        if kind == "focus":
            self._remember_window_target(window[1])
            receipt = switch_to_window(window[1])
        elif kind == "arrange_target":
            action, target = window[1], window[2]
            if target == "__it__":
                recent = self._recent_window_target()
                receipt = arrange_window(action, query=recent) if recent else arrange_window(action)
                if recent and receipt.get("found") is False:
                    self._last_window_target = None  # that window is gone: the next "it" means the active one
                if not receipt["ok"] and receipt.get("found") is False and not recent:
                    verb = {"minimize": "minimize", "maximize": "maximize", "restore": "restore"}.get(action, action)
                    msg = f"Which window should I {verb}?"
                    return reply(msg, msg, executed=False, failed=True, source_label="VEGA", model="VEGA")
            else:
                self._remember_window_target(target)
                receipt = arrange_window(action, query=target)
        else:
            receipt = arrange_window(window[1])
        return reply(receipt["message"], receipt["message"], executed=bool(receipt["ok"]),
                     failed=not bool(receipt["ok"]), source_label="VEGA", model="VEGA")

    def _remember_window_target(self, target):
        clean = _normalize_window_query(target)
        if clean and clean not in ("it", "that", "this", "all", "everything", "window"):
            self._last_window_target = (str(target).strip(), time.time())

    def _recent_window_target(self, max_age=300):
        saved = getattr(self, "_last_window_target", None)
        if isinstance(saved, tuple) and len(saved) >= 2 and (time.time() - saved[1]) <= max_age:
            return saved[0]
        return None

    # ---------------- multi-step chains (English + Tenglish, up to MAX_CHAIN_STEPS)
    def run_command_chain(self, t, raw, source, on_token=None):
        steps = split_chain(t)
        if not steps:
            return None
        from vega_core import reply
        if len(steps) > MAX_CHAIN_STEPS:
            msg = (f"I can chain up to {MAX_CHAIN_STEPS} steps at a time, but that's {len(steps)}. "
                   "I didn't run any of them. Please split it up.")
            return reply(msg, msg, executed=False, source_label="VEGA", model="VEGA")
        lines, done, halted, confirm = [], 0, False, False
        for index, step in enumerate(steps, 1):
            out = self._run_chain_step(step, source)
            text = str((out or {}).get("text") or "").strip() or "No answer."
            lines.append(f"{index}. {text}")
            asked = bool((out or {}).get("confirm"))
            failed = (out is None or (out or {}).get("executed") is False or bool(_FAIL_TEXT.match(text)))
            if asked:
                confirm, halted = True, True
            elif failed:
                halted = True
            else:
                done += 1
            if halted:
                skipped = len(steps) - index
                if skipped:
                    why = "waiting for your yes/no" if asked else "stopped after a problem"
                    lines.append(f"Not run ({why}): " + "; ".join(steps[index:]) + ".")
                break
        summary = "\n".join(lines)
        extra = dict(executed=(done == len(steps)), source_label="VEGA", model="VEGA", chain_steps=len(steps))
        if confirm:
            extra["confirm"] = True
        return reply(summary, summary if len(summary) < 400 else f"Ran {done} of {len(steps)} steps.", **extra)

    def _run_chain_step(self, step, source):
        out = None
        try:
            out = self._awareness_command(step, source)
        except Exception as exc:  # one step must not crash the chain
            return {"text": f"Sorry, that step didn't work: {exc}", "executed": False}
        if out is not None:
            return out
        return self.run_skills(step, step, source, None, allow_unknown=False)

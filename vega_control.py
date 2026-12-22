"""
Vega's laptop controls and language helpers.

Laptop:  volume, media keys, brightness, Wi-Fi / Bluetooth, screenshots, finding and opening files,
         folders, closing apps, sleep / restart / shut down.
         Anything that could lose work (closing apps, power) asks "Are you sure?" first.
Language: common Telugu / Tenglish phrases turned into commands, plus words user teaches her
         ("when I say mama I mean Ravi"), saved in my_words.json on this laptop.
"""

import base64
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime

import vega_system

try:
    import winreg
except ImportError:
    winreg = None

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

YES = re.compile(r"^(yes|yeah|yep|yup|ya|haa+n?|ha|han|avunu|avnu|ok|okay|okk|sure|do it|go ahead|confirm|cheyyi|chey|"
                 r"yes please|yes do it|of course|correct|right|"
                 r"i am telling you to close|i want you to close|close cheyyi|close it|close them|do what i said|"
                 r"i told you to close|close the tabs|close them all)\b", re.I)
# shutting down / restarting said in a normal sentence ("please shutdown the system now")
POWER_SAID = {
    "shutdown": re.compile(r"\b(?:shut ?down|shutdown|power off|switch off|turn off)\s+(?:the\s+|my\s+|this\s+|your\s+)?"
                           r"(?:laptop|computer|pc|system|machine)\b|\b(?:shut ?down|shutdown)(?:\s+(?:it|now|please))*$"),
    "restart": re.compile(r"\b(?:restart|reboot)\s+(?:the\s+|my\s+|this\s+|your\s+)?"
                          r"(?:laptop|computer|pc|system|machine)\b|"
                          r"\b(?:restart|reboot)(?:\s+(?:it|now|please))*$"),
}
NO = re.compile(r"^(no|nope|nah|na|vaddu|vadhu|cancel|stop|don'?t|do not|leave it|wait|not now)\b")

PROTECTED = {"explorer.exe", "svchost.exe", "csrss.exe", "winlogon.exe", "wininit.exe", "services.exe", "lsass.exe",
             "system", "smss.exe", "dwm.exe", "python.exe", "pythonw.exe", "ollama.exe", "ollama app.exe",
             "ollama_llama_server.exe", "powershell.exe", "conhost.exe", "taskmgr.exe", "sihost.exe",
             "antigravity.exe", "antigravity-ide.exe", "code.exe", "cmd.exe", "windowsterminal.exe",
             "applicationframehost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
             "searchhost.exe", "textinputhost.exe", "systemsettings.exe"}

_media_cache = [0.0, False]
_media_cache_lock = threading.Lock()
_media_com = {}
_media_com_lock = threading.Lock()
_media_com_thread = threading.local()


def _media_classes():
    """The Windows audio-meter interfaces, built once (building them every half second slowly used up memory)."""
    if _media_com:
        return _media_com
    with _media_com_lock:
        if not _media_com:
            _build_media_classes()
    return _media_com


def _build_media_classes():
    """Define the COM interfaces once, even when multiple Vega threads start together."""
    from comtypes import GUID, COMMETHOD, HRESULT, IUnknown
    import ctypes
    from ctypes import POINTER, c_float, c_uint

    class IAudioMeterInformation(IUnknown):
        _iid_ = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
        _methods_ = [COMMETHOD([], HRESULT, "GetPeakValue", (['out'], POINTER(c_float), 'pfPeak'))]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], HRESULT, "Activate",
                               (['in'], POINTER(GUID), 'iid'),
                               (['in'], c_uint, 'dwClsCtx'),
                               (['in'], ctypes.c_void_p, 'pActivationParams'),
                               (['out'], POINTER(POINTER(IUnknown)), 'ppInterface'))]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [COMMETHOD([], HRESULT, "EnumAudioEndpoints"),
                     COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint",
                               (['in'], c_uint, 'dataFlow'),
                               (['in'], c_uint, 'role'),
                               (['out'], POINTER(POINTER(IMMDevice)), 'ppDevice'))]

    _media_com.update(meter=IAudioMeterInformation, enum=IMMDeviceEnumerator,
                      clsid=GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"))
    return _media_com


def is_media_playing():
    """True if something (YouTube, Spotify, a video) is playing sound on the speakers right now.
    Checked at most once a second, from any thread."""
    if not IS_WINDOWS or winreg is None:
        return False
    with _media_cache_lock:
        now = time.monotonic()
        if now - _media_cache[0] < 1.0:
            return _media_cache[1]
        playing = False
        try:
            import ctypes
            import comtypes
            if not getattr(_media_com_thread, "initialized", False):
                try:  # COM is per-thread; initialize once instead of leaking a reference on every poll.
                    comtypes.CoInitialize()
                except Exception:
                    pass
                _media_com_thread.initialized = True
            com = _media_classes()
            enumerator = comtypes.CoCreateInstance(com["clsid"], interface=com["enum"], clsctx=comtypes.CLSCTX_INPROC_SERVER)
            device = enumerator.GetDefaultAudioEndpoint(0, 1)  # 0 = speakers, 1 = multimedia
            meter = device.Activate(ctypes.byref(com["meter"]._iid_), comtypes.CLSCTX_INPROC_SERVER, None)
            playing = meter.QueryInterface(com["meter"]).GetPeakValue() > 0.008
        except Exception:
            playing = False
        _media_cache[0], _media_cache[1] = now, playing
        return playing


def gentle_close(proc_name_or_pid):
    """Gently close an application window (like clicking X) so it can prompt to save. Never force-kill."""
    if not IS_WINDOWS:
        return
    try:
        if isinstance(proc_name_or_pid, int):
            cmd = f"(Get-Process -Id {proc_name_or_pid} -ErrorAction SilentlyContinue).CloseMainWindow()"
            subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, creationflags=NO_WINDOW)
            subprocess.run(["taskkill", "/PID", str(proc_name_or_pid)], capture_output=True, creationflags=NO_WINDOW)
        else:
            name = str(proc_name_or_pid).lower()
            stem = name[:-4] if name.endswith(".exe") else name
            cmd = f"(Get-Process -Name '{stem}' -ErrorAction SilentlyContinue).CloseMainWindow()"
            subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, creationflags=NO_WINDOW)
            subprocess.run(["taskkill", "/IM", f"{stem}.exe"], capture_output=True, creationflags=NO_WINDOW)
    except Exception:
        pass

APP_PROCESSES = {
    "chrome": ["chrome.exe"], "google chrome": ["chrome.exe"], "brave": ["brave.exe"], "brave browser": ["brave.exe"],
    "edge": ["msedge.exe"], "microsoft edge": ["msedge.exe"], "firefox": ["firefox.exe"], "opera": ["opera.exe"],
    "whatsapp": ["WhatsApp.exe", "WhatsApp.Root.exe"], "telegram": ["Telegram.exe"], "spotify": ["Spotify.exe"],
    "vs code": ["Code.exe"], "vscode": ["Code.exe"], "visual studio code": ["Code.exe"], "code": ["Code.exe"],
    "word": ["WINWORD.EXE"], "excel": ["EXCEL.EXE"], "powerpoint": ["POWERPNT.EXE"], "notepad": ["notepad.exe"],
    "virtualbox": ["VirtualBox.exe"], "vlc": ["vlc.exe"], "discord": ["Discord.exe"], "steam": ["steam.exe"],
    "zoom": ["Zoom.exe"], "teams": ["ms-teams.exe", "Teams.exe"], "outlook": ["OUTLOOK.EXE", "olk.exe"],
    "calculator": ["CalculatorApp.exe"], "paint": ["mspaint.exe"], "apple music": ["AppleMusic.exe"],
    "phone link": ["PhoneExperienceHost.exe"], "instagram": ["Instagram.exe"],
}

# ---------------------------------------------------------------- Telugu / Tenglish -> command
_END = r"(?:\s+(?:ra|raa|re|andi|bro|da|please|pls|plz|ippudu|now))*$"
_DO = r"(?:\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|cheyyava|cheyyi ra|chesi pettu|chesey|cheseyi|pettu|kottu))?"
TENGLISH_RULES = [
    # volume and sound
    (r"^(?:volume|sound)\s+(?:to\s+|at\s+)?(\d{1,3})\s*(?:%|percent)?\s*(?:pettu|pettandi|cheyyi|chey|cheyu|set)" + _DO, r"set volume to \1"),
    (r"^(?:brightness|light)\s+(?:to\s+|at\s+)?(\d{1,3})\s*(?:%|percent)?\s*(?:pettu|pettandi|cheyyi|chey|cheyu|set)" + _DO, r"set brightness to \1"),
    (r"^(?:sound|volume|voice|sownd)\s*(?:penchu|peddadi|ekkuva|increase|perugu|pencu|penchandi|up)" + _DO, "volume up"),
    (r"^(?:sound|volume|voice|sownd)\s*(?:tagginchu|thagginchu|takkuva|thakkuva|reduce|tagginchandi|down)" + _DO, "volume down"),
    (r"^(?:sound|volume|voice)\s*(?:aapu|aapey|aapu cheyyi|off|mute|band)" + _DO, "mute"),
    (r"^(?:brightness|light|screen)\s*(?:penchu|ekkuva|increase|up)" + _DO, "brightness up"),
    (r"^(?:brightness|light|screen)\s*(?:tagginchu|thagginchu|takkuva|thakkuva|reduce|down)" + _DO, "brightness down"),
    (r"^(?:song|paata|pata|music|video)\s*(?:aapu|aapey|aapandi|pause|stop)" + _DO, "pause"),
    (r"^(?:next|taruvati|tharuvathi)\s*(?:song|paata|pata)" + _DO, "next song"),
    # wifi, bluetooth, screenshot
    (r"^(wifi|wi-fi|bluetooth|net|internet)\s*(on|off)" + _DO, r"turn \2 \1"),
    (r"^screen ?shot\s*(?:teeyi|teesuko|tiyyi|teeyu|teesko|kottu|cheyyi|chey|teeyandi)?", "take a screenshot"),
    # power
    (r"^(?:shut ?down|shutdown)" + _DO, "shut down my laptop"),
    (r"^(?:laptop|system|computer|pc)\s*(?:off|shutdown|shut down|band|aapu|aapey)" + _DO, "shut down my laptop"),
    (r"^(?:laptop|system|computer|pc)?\s*restart" + _DO, "restart my laptop"),
    (r"^(?:laptop|system|computer|pc)\s*(?:sleep|nidra)\s*(?:lo)?" + _DO, "put my laptop to sleep"),
    (r"^(?:pc|laptop|screen|system)\s*lock" + _DO, "lock pc"),
    (r"^lock\s*(?:pc|laptop|screen|system)\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi)$", "lock pc"),
    # alarms: "repu podduna 6 ki alarm pettu" -> "wake me up at 6 am tomorrow"
    (r"^(repu\s+|tomorrow\s+)?(podduna\s+|poddunna\s+|morning\s+|sayantram\s+|saayantram\s+|evening\s+|ratri\s+|raatri\s+|night\s+)?"
     r"(\d{1,2}(?::\d{2})?)\s*(?:ki|ku|gantalaki|gantaki|ganta ki)?\s*(?:alarm|alaram|alarm clock)\s*(?:pettu|set|pettandi)" + _DO,
     lambda m: "wake me up at " + m.group(3) +
     (" am" if (m.group(2) or "").strip() in ("podduna", "poddunna", "morning") else
      " pm" if (m.group(2) or "").strip() else "") + (" tomorrow" if m.group(1) else "")),
    # time, weather, tasks
    (r"^(?:time|samayam|tym)\s*(?:entha|enti|yentha|cheppu|chepu)", "what time is it"),
    (r"^(?:repu|tomorrow)\s*(?:weather|vatavaranam)\s*(?:ela undi|enti|cheppu|chupinchu)?", "weather tomorrow"),
    (r"^(?:weather|vatavaranam)\s*(?:ela undi|enti|cheppu|chupinchu|ela undhi)", "weather"),
    (r"^(?:ivala|ivvala|eeroju|ee roju|today)\s*(?:task|pani|work)\s*(?:enti|emiti|cheppu|chupinchu)?", "what's my task today"),
    (r"^(?:na|naa|naaku|my)?\s*tasks?\s*(?:enti|emiti|cheppu|chupinchu)", "my tasks"),
    (r"^(?:news|varthalu|vaartalu)\s*(?:cheppu|chupinchu|enti)", "news"),
    # multi-step YouTube play (deterministic): "Brave lo YouTube open chesi oka Telugu song play chey",
    # "YouTube open chesi oka Telugu song play chey", "YouTube lo oka Telugu song play chey"
    (r"^(.+?)\s+lo\s+youtube\s+open\s*(?:chesi|chesey|cheseyi|ches)(?:\s+pettu)?\s+(?:oka\s+|okka\s+)?(.+?)\s+play\s*"
     r"(?:cheyyi|cheyu|chey|cheyyandi|chesey|cheseyi|pettu|veyyi)" + _DO,
     lambda m: "open youtube in " + m.group(1).strip() + " and play " + m.group(2).strip()),
    (r"^youtube\s+open\s*(?:chesi|chesey|cheseyi|ches)(?:\s+pettu)?\s+(?:oka\s+|okka\s+)?(.+?)\s+play\s*"
     r"(?:cheyyi|cheyu|chey|cheyyandi|chesey|cheseyi|pettu|veyyi)" + _DO,
     lambda m: "open youtube and play " + m.group(1).strip()),
    (r"^youtube\s+lo\s+(?:oka\s+|okka\s+)?(.+?)\s+play\s*(?:cheyyi|cheyu|chey|cheyyandi|chesey|cheseyi|pettu|veyyi)" + _DO,
     r"search youtube for \1"),
    # "X ki call cheyyi", "X open cheyyi", "X moosey", "X vinipinchu", "X vetuku": a Telugu word must be there,
    # so normal English sentences ("let's play", "the shop is open") are left alone
    (r"^(.+?)\s*(?:ki|ku|tho)?\s+(?:whatsapp\s+)?(?:call|phone|kal)\s*(?:cheyyi|chey|cheyu|kottu|cheyyandi|chesi pettu)$", r"call \1"),
    (r"^(.+?)\s+(?:(?:open|opn|oppen)\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesi pettu|chesey|cheseyi|kottu)|teruvu|terichu|teravu)$", r"open \1"),
    (r"^(.+?)\s+tappa\s+(?:migilina\s+)?anni\s+(?:close\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi)|moosey|mooseyi|moosei|musey|museyi|bandh)" + _DO, r"close all except \1"),
    (r"^(?:migilina\s+)?anni\s+(?:close\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi)|moosey|mooseyi|moosei|musey|museyi)\s+(.+?)\s+tappa" + _DO, r"close all except \1"),
    (r"^(.+?)\s+(?:close\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi)|moosey|mooseyi|moosei|musey|museyi|kattu|kattey|aapu|aapey)"
     r"(?:\s*(?:cheyyi|chey))?$", r"close \1"),
    (r"^(?:anni|all)\s+(?:windows?|apps?)\s+minimi[sz]e\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", "minimize all"),
    (r"^(?:this\s+|the\s+)?window\s+minimi[sz]e\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", "minimize this window"),
    (r"^(?:this\s+|the\s+)?window\s+maximi[sz]e\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", "maximize this window"),
    (r"^(?:this\s+|the\s+)?window\s+(?:restore|unminimi[sz]e)\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", "restore this window"),
    (r"^(.+?)\s+(?:window\s+)?minimi[sz]e\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", r"minimize \1"),
    (r"^(.+?)\s+(?:window\s+)?maximi[sz]e\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", r"maximize \1"),
    (r"^(.+?)\s+(?:window\s+)?(?:restore|unminimi[sz]e)\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", r"restore \1"),
    (r"^(.+?)\s+(?:window\s+)?(?:focus|switch)\s*(?:cheyyi|cheyu|chey|cheyyandi|cheyandi|chesey|cheseyi|pettu)$", r"switch to \1"),
    (r"^(.+?)\s+(?:play\s*(?:cheyyi|cheyu|chey|cheyyandi)|vinipinchu|pettu|veyyi|vey)$", r"play \1"),
    (r"^(.+?)\s+(?:(?:search|google)\s*(?:cheyyi|cheyu|chey|cheyyandi|kottu)|vetuku|vethuku|vetakandi|vetuku ra)$", r"search google for \1"),
    (r"^(.+?)\s+(?:gurinchi|gurunchi)\s*(?:cheppu|chepu|explain)" + _DO, r"tell me about \1"),
]
TENGLISH_WORDS = [(r"\brepu\b", "tomorrow"), (r"\b(?:ivala|ivvala|eeroju|ee roju)\b", "today"), (r"\bninna\b", "yesterday"),
                  (r"\b(?:podduna|poddunna)\b", "morning"), (r"\b(?:sayantram|saayantram)\b", "evening"),
                  (r"\b(?:ratri|raatri)\b", "night"), (r"\b(?:nimishalu|nimishaalu|nimushalu)\b", "minutes"),
                  (r"\b(?:gantalu|gantalaki|ganta)\b", "hours")]


def tenglish_to_command(t):
    """Turn Telugu-English mixed commands into Vega's English ones. Returns the new text (or the same text)."""
    try:
        from voice.friend_voice import TELUGU_SCRIPT_RE, normalize_telugu_script_command
        if TELUGU_SCRIPT_RE.search(t or ""):
            normalized = normalize_telugu_script_command(t)
            if normalized != t:
                t = normalized
    except Exception:
        pass
    s = re.sub(_END, "", t.strip()).strip()
    s = re.sub(r"^(?:konchem|oka saari|okasari|please|ra)\s+", "", s)
    for pattern, repl in TENGLISH_RULES:
        m = re.match(pattern + r"\s*$", s)
        if m:
            out = repl(m) if callable(repl) else (m.expand(repl) if "\\" in repl else repl)
            for w, e in TENGLISH_WORDS:
                out = re.sub(w, e, out)
            return re.sub(r"\s+", " ", out).strip()
    out = s
    for w, e in TENGLISH_WORDS:
        out = re.sub(w, e, out)
    return out


# ---------------------------------------------------------------- structured compound-action planner
# Compound English/Tenglish desktop commands ("chat gpt open chesi andhulo new chat",
# "codex open chesi andhulo new chat open cheyyi", "brave lo youtube open chesi oka telugu song
# play chey") parse into ONE structured plan — which browser, which app/site, and one sub-action
# (play <clean query> or a fresh chat) — so the single-app `open <target>` matcher never sees the
# whole sentence as a literal app name.
PLANNER_BROWSERS = ("brave", "chrome", "edge", "firefox", "opera")
_PLANNER_BROWSER_TOKENS = {"google chrome": "chrome", "microsoft edge": "edge", "prior": "brave",
                           "brev": "brave", "breve": "brave", "bray": "brave", "imperial": "brave"}
_PLANNER_BROWSER_RE = r"(?:google chrome|microsoft edge|brave|chrome|edge|firefox|opera|prior|brev|breve|bray|imperial)"
PLANNER_APP_URLS = {
    "youtube": "https://www.youtube.com/",
    "chatgpt": "https://chatgpt.com/",
    "codex": "https://chatgpt.com/codex",
    "gmail": "https://mail.google.com/",
    "gemini": "https://gemini.google.com/app",
    "claude": "https://claude.ai/new",
    "whatsapp": "https://web.whatsapp.com/",
}
PLANNER_FRESH_CHAT_URLS = {
    "chatgpt": "https://chatgpt.com/",
    "codex": "https://chatgpt.com/codex",
    "claude": "https://claude.ai/new",
    "gemini": "https://gemini.google.com/app",
}
PLANNER_APP_NAMES = {"youtube": "YouTube", "chatgpt": "ChatGPT", "codex": "Codex", "gmail": "Gmail",
                     "gemini": "Gemini", "claude": "Claude", "whatsapp": "WhatsApp"}
_PLANNER_VERB_SUFFIX = re.compile(
    r"\s*(?:cheyyi|cheyyandi|cheyandi|cheyu|chesey|cheseyi|chesi|chey|pettu|veyyi|kottu|cheyyava|paadu|"
    r"please|pls|plz|ra|raa|re|andi|bro|da|ippudu|now)+$", re.I)
_PLANNER_CONNECTOR = re.compile(
    r"\s*\b(?:chesi|chesey|cheseyi|andhulo|andulo|taruvata|taruvati|tarvata|appudu|and|then)\b\s*", re.I)
_PLANNER_LEAD_FILLER = re.compile(r"^(?:please|pls|plz|oka|okka|okasari|oka sari|okaati)\s+", re.I)
_PLANNER_TRAIL_FILLER = re.compile(
    r"\s*(?:cheyyi|cheyyandi|cheyandi|cheyu|chesey|cheseyi|chesi|chey|pettu|veyyi|kottu|paadu|play|please|pls|plz|"
    r"ra|raa|re|andi|bro|da|ippudu|now|andhulo|andulo|and|then)+$", re.I)
_PLANNER_MID_NOISE = re.compile(
    r"\b(?:chesi|chesey|cheseyi|cheyyi|cheyyandi|cheyandi|cheyu|chey|pettu|veyyi|kottu|paadu|andhulo|andulo|"
    r"taruvata|taruvati|tarvata|appudu|lone|loki|oka|okka|okasari|open|launch|start)\b|\blo\b(?!\s*-)", re.I)
_PLANNER_EDGE_LEAD = re.compile(
    r"^(?:play|search|open|youtube|brave|chrome|edge|firefox|opera|google|and|then|lo|lone|loki)\s+", re.I)
PLANNER_QUESTION_RE = re.compile(
    r"^(?:what|what'?s|whats|when|where|which|how|why|is|are|will|do|does|did|can|could|should|shall|who|"
    r"whom|whose)\b", re.I)
COMPOUND_TENGLISH_MARKS = re.compile(r"\b(?:chesi|chesey|cheseyi|andhulo|andulo|taruvata|taruvati|tarvata|appudu)\b", re.I)
COMPOUND_STEP_WORDS = re.compile(r"\b(?:open|play|new\s*chat|search)\b", re.I)


def compound_action_shape(t):
    """True for multi-step sentences (a Tenglish connector, or two action verbs joined by and/then)
    that the single-app `open <target>` matcher must never treat as one literal app name."""
    s = str(t or "").strip()
    if not s:
        return False
    if COMPOUND_TENGLISH_MARKS.search(s):
        return True
    return len(COMPOUND_STEP_WORDS.findall(s)) >= 2 and bool(re.search(r"\b(?:and|then)\b", s, re.I))


def clean_play_query(query):
    """Search text only: strip filler / Tenglish action words ("brave lo youtube open chesi oka
    telugu song play chey" searches just "telugu song"), never the song words themselves."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return ""
    prev = None
    while prev != q:
        prev = q
        q = _PLANNER_LEAD_FILLER.sub("", q).strip()
        q = _PLANNER_EDGE_LEAD.sub("", q).strip()
        q = _PLANNER_TRAIL_FILLER.sub("", q).strip()
        if len(q.split()) > 2:  # a whole sentence landed in the query: drop every action word
            q = _PLANNER_MID_NOISE.sub(" ", q)
        q = re.sub(r"\s+", " ", q).strip()
    return q.strip(" ,.!?")


def _plan_segment(seg):
    """Classify one planner segment: ("browser", key) | ("open", target) | ("play", query) |
    ("new_chat", None) | ("query", text) | (None, None). Never invents an action."""
    s = re.sub(r"\s+", " ", str(seg or "")).strip(" ,.!")
    if not s:
        return None, None
    prev = None
    while prev != s:
        prev = s
        s = _PLANNER_LEAD_FILLER.sub("", s).strip()
        s = _PLANNER_VERB_SUFFIX.sub("", s).strip()
    if not s:
        return None, None
    # a fresh / new chat sub-step: "new chat", "new chat open cheyyi", "open a new chat", "kotha chat"
    if re.match(r"^(?:(?:open|start|veyyi|pettu|ivvu|please)\s+)*(?:a\s+)?(?:new|kotha|kottha)\s+chat"
                r"(?:\s+(?:open|start)(?:\s*chey[yv]?[iu]?)?)?$", s, re.I):
        return "new_chat", None
    # "play <query>" / "<query> play" ("oka telugu song play chey" trims to "telugu song play")
    m = re.match(r"^(?:play|search(?:\s+youtube)?(?:\s+for)?)\s+(.+)$", s, re.I)
    if m:
        return "play", m.group(1).strip()
    m = re.match(r"^(.+?)\s+play$", s, re.I)
    if m and m.group(1).strip():
        return "play", m.group(1).strip()
    # "open <target>" — and a dangling "open" after a connector ("codex open")
    m = re.match(r"^(?:open|launch|start|run|tera?vu|terichu|teravu)\s+(.+)$", s, re.I)
    if m:
        target = re.sub(r"\s+open$", "", m.group(1).strip(), flags=re.I).strip()
        return "open", target
    m = re.match(r"^(.+?)\s+open$", s, re.I)
    if m and m.group(1).strip():
        return "open", m.group(1).strip()
    # bare words with no action verb at all: only usable as a play query for a known app
    if not re.search(r"\b(?:open|launch|start|run|play|search|close|new|chat)\b", s, re.I):
        return "query", s
    return None, None


def plan_compound_action(t):
    """Deterministic fast-path parser for compound English/Tenglish desktop commands.
    Returns {"browser": key|None, "app_or_site": name, "sub_action": {...}|None} or None when the
    sentence isn't a compound action, is a question/complaint, or no confident app/site comes out."""
    s = re.sub(r"\s+", " ", str(t or "")).strip()
    if not s or not compound_action_shape(s):
        return None
    s = re.sub(r"^(?:hey\s+vega\s*[,!]*\s*|vega\s*[,!]*\s*|please\s+|can\s+you\s+|could\s+you\s+|"
                r"will\s+you\s+|would\s+you\s+)+", "", s, flags=re.I).strip()
    if not s or not compound_action_shape(s) or PLANNER_QUESTION_RE.match(s):
        return None
    s = s.replace("chat gpt", "chatgpt").replace("whats app", "whatsapp")
    browser = None
    m = re.match(r"^(" + _PLANNER_BROWSER_RE + r")\s*(?:browser|lo|lone|loki|lo pettu)?\s+(.+)$", s, flags=re.I)
    if m:
        key = _PLANNER_BROWSER_TOKENS.get(m.group(1).lower(), m.group(1).lower())
        if key in PLANNER_BROWSERS:
            browser = key
            s = m.group(2).strip()
    # connectors become commas first, so "... chesi andhulo ..." splits cleanly even back to back
    parts = [p.strip(" ,.!?") for p in _PLANNER_CONNECTOR.sub(",", s).split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    app, sub = None, None
    for part in parts:
        if not app and not browser:
            mb = re.match(r"^(" + _PLANNER_BROWSER_RE + r")\s*(?:browser|lo|lone|loki)?\s+(.+)$", part, flags=re.I)
            if mb:
                key = _PLANNER_BROWSER_TOKENS.get(mb.group(1).lower(), mb.group(1).lower())
                if key in PLANNER_BROWSERS:
                    browser = key
                    part = mb.group(2).strip()
        kind, val = _plan_segment(part)
        if kind == "open":
            target = str(val or "").strip()
            mb = re.match(r"^(.+?)\s+(?:in|on|with|using)\s+(.+)$", target, re.I)
            if mb:  # "open youtube in brave" keeps the browser with the plan
                bkey = _PLANNER_BROWSER_TOKENS.get(mb.group(2).lower(), mb.group(2).lower())
                if bkey in PLANNER_BROWSERS and not browser:
                    browser = bkey
                    target = mb.group(1).strip()
            target = target.strip().lower()
            if app and app != target:
                return None  # two different open targets: outside the plan schema, route normally
            app = target
        elif kind == "new_chat":
            sub = {"kind": "new_chat"}
        elif kind == "play":
            q = clean_play_query(val)
            if q:
                sub = {"kind": "play", "query": q}
        elif kind == "query":
            if app and not sub:  # "open youtube" + "telugu song" -> play it on youtube
                q = clean_play_query(val)
                if q:
                    sub = {"kind": "play", "query": q}
            else:
                return None
    if not app:
        return None
    return {"browser": browser, "app_or_site": app, "sub_action": sub}


def validate_action_plan(data):
    """Validate an LLM-proposed action plan against the planner schema. Returns the canonical plan
    dict, or None when anything is off — an unvalidated plan never executes."""
    if not isinstance(data, dict):
        return None
    app = re.sub(r"\s+", " ", str(data.get("app_or_site") or "")).strip().lower()
    if not re.fullmatch(r"[a-z0-9 .+-]{1,40}", app or ""):
        return None
    browser = str(data.get("browser") or "").strip().lower()
    browser = _PLANNER_BROWSER_TOKENS.get(browser, browser)
    if browser not in PLANNER_BROWSERS:
        browser = None
    sub = data.get("sub_action") if isinstance(data.get("sub_action"), dict) else {}
    kind = str(sub.get("kind") or "").strip().lower()
    query = clean_play_query(sub.get("query"))
    if kind in ("play", "search", "youtube"):
        if not app or (app == "youtube" and not query):
            return None
        sub = {"kind": "play", "query": query}
    elif kind in ("new_chat", "new chat", "newchat", "chat"):
        sub = {"kind": "new_chat"}
    elif kind in ("", "open", "none", "null", "empty"):
        sub = None
    else:
        return None  # an unknown action kind never runs
    return {"browser": browser, "app_or_site": app, "sub_action": sub}


def find_browser_executable(key):
    """Full Windows lookup for an installed browser executable: the standard install roots
    (%ProgramFiles%, %ProgramFiles(x86)%, %LOCALAPPDATA%), the Registry App Paths key the browser's
    own installer writes, then shutil.which. Read-only — nothing is launched, no shell is used."""
    key = str(key or "").strip().lower()
    exe = {"brave": "brave.exe", "chrome": "chrome.exe", "edge": "msedge.exe",
           "firefox": "firefox.exe", "opera": "opera.exe"}.get(key)
    if not exe:
        return None
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    rel_paths = {
        "brave": [r"BraveSoftware\\Brave-Browser\\Application\\brave.exe"],
        "chrome": [r"Google\\Chrome\\Application\\chrome.exe"],
        "edge": [r"Microsoft\\Edge\\Application\\msedge.exe"],
        "firefox": [r"Mozilla Firefox\\firefox.exe"],
        "opera": [r"Programs\\Opera\\opera.exe", r"Programs\\Opera GX\\opera.exe", r"Opera\\opera.exe"],
    }.get(key, [])
    for root in roots:
        if root:
            for rel in rel_paths:
                cand = os.path.join(root, rel)
                if os.path.isfile(cand):
                    return cand
    if winreg:  # Registry App Paths\brave.exe — its (Default) value, machine hive first
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe) as hk:
                    val, _ = winreg.QueryValueEx(hk, None)
                    val = os.path.expandvars(str(val).strip().strip('"'))
                    if val and os.path.isfile(val):
                        return val
            except OSError:
                continue
    try:
        return shutil.which(exe)
    except Exception:
        return None


def resolve_youtube_watch_url(query, timeout=3.0):
    """Resolve the top YouTube result for a clean query to a direct watch?v=<videoId> URL.
    3 s timeout by default; any failure returns None so the caller falls back to
    results?search_query=. Plain HTTP GET only — no shell, no browser automation."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return None
    try:
        import urllib.parse as _up
        import urllib.request as _ur
        url = "https://www.youtube.com/results?search_query=" + _up.quote(q)
        req = _ur.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                                        "Accept-Language": "en-US,en;q=0.9"})
        with _ur.urlopen(req, timeout=timeout) as resp:
            html = resp.read(500000).decode("utf-8", "replace")
        vid = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html) or re.search(r"/watch\?v=([A-Za-z0-9_-]{11})", html)
        if vid:
            return "https://www.youtube.com/watch?v=" + vid.group(1)
    except Exception:
        return None
    return None


# ---------------------------------------------------------------- Windows helpers
def _ps(script, wait=20):
    """Run a PowerShell script hidden and return (ok, output)."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                           capture_output=True, text=True, timeout=wait, creationflags=NO_WINDOW)
        return r.returncode == 0, (r.stdout or r.stderr or "").strip()
    except Exception as e:
        return False, str(e)


def _send_key(vk, times=1, target="Windows input"):
    """Send key presses through the verified 64-bit SendInput layer and return its receipt."""
    return vega_system.send_key_receipt(vk, times=times, target=target)


def _key(vk, times=1):
    receipt = _send_key(vk, times=times)
    return receipt["ok"]


VK_VOL_MUTE, VK_VOL_DOWN, VK_VOL_UP = 0xAD, 0xAE, 0xAF
VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK, VK_MEDIA_STOP, VK_MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB2, 0xB3
VK_NEXT, VK_PREV, VK_STOP, VK_PLAY = (
    VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK, VK_MEDIA_STOP, VK_MEDIA_PLAY_PAUSE,
)


def normalize_volume_command(t):
    """Normalize punctuation and common volume filler words for deterministic matching."""
    text = clean_command(t) if callable(globals().get("clean_command")) else str(t or "").strip().lower()
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"[?!,.]+$", "", text)
    text = re.sub(r"\b(?:please|could you|can you|would you|will you)\b", " ", text)
    text = re.sub(r"\b(?:the|my)\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    m = re.search(r"^(?:keep|put|set|make)\s+(?:volume|sound)\s+(?:to|at)\s+(\d{1,3})\s*(?:%|percent)?$", text)
    if m:
        return f"set volume to {int(m.group(1))}"
    m = re.search(r"^(?:volume|sound)\s+(?:to|at)\s+(\d{1,3})\s*(?:%|percent)?$", text)
    if m:
        return f"set volume to {int(m.group(1))}"
    m = re.search(r"^(?:volume|sound)\s+(\d{1,3})\s*(?:%|percent)?$", text)
    if m:
        return f"set volume to {int(m.group(1))}"
    m = re.search(r"^set\s+(?:volume|sound)\s+to\s+(\d{1,3})\s*(?:%|percent)?$", text)
    if m:
        return f"set volume to {int(m.group(1))}"
    return text


def get_system_volume():
    """Read the verified Windows endpoint master volume, or return None."""
    if not IS_WINDOWS:
        return None
    try:
        import comtypes
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        devices = AudioUtilities.GetSpeakers()
        endpoint = getattr(devices, "EndpointVolume", None)
        if endpoint is None:
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = cast(interface, POINTER(IAudioEndpointVolume))
        value = endpoint.GetMasterVolumeLevelScalar()
        return max(0.0, min(1.0, float(value)))
    except Exception:
        return None


def set_system_volume(percent):
    """Set and verify the Windows master volume. Returns (executed, verified, detail)."""
    if not IS_WINDOWS:
        return False, False, "The volume backend is Windows-only."
    try:
        n = max(0, min(100, int(percent)))
    except (TypeError, ValueError):
        return False, False, "The requested volume was not a valid percentage."
    try:
        import comtypes
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        devices = AudioUtilities.GetSpeakers()
        endpoint = getattr(devices, "EndpointVolume", None)
        if endpoint is None:
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = cast(interface, POINTER(IAudioEndpointVolume))
        endpoint.SetMasterVolumeLevelScalar(n / 100.0, None)
        actual = endpoint.GetMasterVolumeLevelScalar()
        if abs(float(actual) * 100.0 - n) <= 2.0:
            return True, True, f"verified at {round(float(actual) * 100)}%"
        return True, False, f"backend responded, but verification read {round(float(actual) * 100)}%"
    except Exception as exc:
        sent = _key(VK_VOL_DOWN, 50) and _key(VK_VOL_UP, round(n / 2))
        if sent:
            return True, False, "only fallback volume keys ran; exact percentage could not be verified"
        return False, False, f"volume backend unavailable: {exc}"


_LAST_MEDIA_RECEIPT = {}


def send_media_key(action):
    """Send one verified media transport command and return only the success receipt."""
    receipt = send_media_key_receipt(action)
    _LAST_MEDIA_RECEIPT.clear()
    _LAST_MEDIA_RECEIPT.update(receipt, action=action, at=time.monotonic())
    return receipt["ok"]


def pop_media_receipt(action):
    """The receipt behind the latest send_media_key(action) call (fresh and one-shot), or None."""
    receipt = dict(_LAST_MEDIA_RECEIPT)
    _LAST_MEDIA_RECEIPT.clear()
    if receipt.get("action") == action and time.monotonic() - receipt.get("at", 0) < 5:
        return receipt
    return None


def _try_smtc_media(action):
    """Try the optional Windows SMTC session path (winsdk / winrt); None means unavailable."""
    return vega_system.smtc_transport(action)


_NO_TRACK_MESSAGES = {
    "no_next": "There's no next track queued in {app}, so I didn't skip. A standalone video has nothing after it.",
    "no_previous": "There's no previous track in {app}, so I didn't go back.",
}


def send_media_key_receipt(action):
    """Verify SMTC or native-key transport and never claim success without a positive receipt."""
    virtual_keys = {
        "media_play_pause": VK_MEDIA_PLAY_PAUSE,
        "media_next": VK_MEDIA_NEXT_TRACK,
        "media_previous": VK_MEDIA_PREV_TRACK,
    }
    if action not in virtual_keys:
        raise ValueError(f"Unknown media action: {action}")
    log_problem = globals().get("log_problem")
    if not IS_WINDOWS:
        receipt = {"ok": False, "cSent": 0, "target": "Windows media transport", "key": hex(virtual_keys[action]), "error": "not Windows"}
        if callable(log_problem):
            log_problem("media transport: key=%s target=%s cSent=%s error=%s" % (
                receipt["key"], receipt["target"], receipt["cSent"], receipt["error"]))
        return receipt

    smtc = _try_smtc_media(action)
    if smtc and smtc[0]:
        receipt = {"ok": True, "cSent": 1, "target": smtc[1], "key": hex(virtual_keys[action]), "error": "", "transport": "smtc"}
        if callable(log_problem):
            log_problem("media transport receipt: transport=SMTC key=%s target=%s accepted=true" % (
                receipt["key"], receipt["target"]))
        return receipt
    if smtc and len(smtc) > 2 and smtc[2] in _NO_TRACK_MESSAGES:
        # SMTC itself says that transport control is disabled: report it, do not fake a skip.
        app = vega_system.friendly_app_from_source(smtc[1])
        return {"ok": False, "cSent": 0, "target": smtc[1], "key": hex(virtual_keys[action]),
                "error": smtc[2], "transport": "smtc", "reason": smtc[2],
                "message": _NO_TRACK_MESSAGES[smtc[2]].format(app=app)}

    target = smtc[1] if smtc else "foreground/Windows media session"
    receipt = _send_key(virtual_keys[action], times=1, target=target)
    receipt["transport"] = "SendInput"
    if callable(log_problem):
        log_problem("media transport receipt: transport=SendInput key=%s target=%s cSent=%s ok=%s error=%s" % (
            receipt["key"], receipt["target"], receipt["cSent"], receipt["ok"], receipt["error"]))
    return receipt


RADIO_SCRIPT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
Function Await($t, $type) { $n = $asTask.MakeGenericMethod($type).Invoke($null, @($t)); $n.Wait(-1) | Out-Null; $n.Result }
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$r = $radios | ? { $_.Kind -eq '__KIND__' } | Select-Object -First 1
if (-not $r) { Write-Output 'none'; exit 0 }
$res = Await ($r.SetStateAsync('__STATE__')) ([Windows.Devices.Radios.RadioAccessStatus])
Write-Output $res
"""

def take_screenshot():
    """Capture one explicitly requested desktop image in memory as a Gemini-ready JPEG."""
    if not IS_WINDOWS:
        raise RuntimeError("Screen capture is only available on Windows.")
    from vega_context import capture_screen_jpeg_bytes
    image = capture_screen_jpeg_bytes()
    if not image:
        raise RuntimeError("The screen could not be captured.")
    return {"data": base64.b64encode(image).decode("ascii"), "mime_type": "image/jpeg"}


def normalize_app_name(raw_name: str) -> str:
    """Normalize spoken or typed app names by stripping filler words and punctuation."""
    if not raw_name:
        return ""
    n = raw_name.lower().strip()
    n = re.sub(r"[,._/\\-]+", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    n = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|hey\s+vega\s+)+", "", n).strip()
    # Only strip leading "vega " when it acts as a wake prefix before a command verb, not part of an app name like "vega ide"
    if re.match(r"^vega\s+(?:please|can\s+you|could\s+you|open|launch|start|run|close|call|show|find|what|set|mute|unmute)\b", n):
        n = re.sub(r"^vega\s+", "", n).strip()
    n = re.sub(r"^(?:open|launch|start|run)\s+(?:up\s+)?", "", n).strip()
    n = re.sub(r"\s+(?:please|for\s+me|thanks?|thank\s+you)$", "", n).strip()
    n = re.sub(r"^(?:the\s+|my\s+|our\s+|this\s+)", "", n).strip()
    if n not in ("browser", "app", "application", "exe", "program"):
        n = re.sub(r"\s+(?:browser|app|application|software|program|exe)$", "", n).strip()
        n = re.sub(r"^(?:browser|app|application)\s+", "", n).strip()
    return n


def _is_mybot_path(path: str) -> bool:
    """Return True if path points inside the mybot repo itself."""
    if not path:
        return False
    base = os.path.dirname(os.path.abspath(__file__)).lower().replace("/", "\\")
    norm = os.path.abspath(str(path)).lower().replace("/", "\\")
    return norm == base or norm.startswith(base + "\\")


def _resolve_vega_ide_executable():
    """Explicitly locate the Vega-IDE launcher/executable without fuzzy matching other IDEs like Rider."""
    try:
        import vega_ide
        found = vega_ide.discover_ide("vega-ide")
        if found and not _is_mybot_path(found):
            return {"name": "Vega IDE", "type": "exe", "target": found}
    except Exception:
        pass
    base_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(base_dir)

    candidates = []
    env_exe = os.environ.get("VEGA_IDE_EXE", "").strip()
    if env_exe:
        candidates.append(env_exe)

    candidates.extend([
        os.path.join(parent_dir, "Vega-IDE-Build", "vscode-win32-x64", "vega.exe"),
        os.path.join(parent_dir, "Vega-IDE-Build", "vscode-win32-x64", "Code.exe"),
    ])

    for env_var in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env_var, "")
        if root:
            candidates.extend([
                os.path.join(root, "Programs", "Vega IDE", "vega.exe"),
                os.path.join(root, "Vega IDE", "vega.exe"),
                os.path.join(root, "Vega-IDE", "vega.exe"),
            ])

    for cand in candidates:
        if cand and os.path.isfile(cand) and not _is_mybot_path(cand):
            return {"name": "Vega IDE", "type": "exe", "target": cand}

    # Check apps_index.json strictly for Vega IDE (never fuzzy-matching Rider or mybot)
    try:
        index_path = os.path.join(base_dir, "apps_index.json")
        if os.path.isfile(index_path):
            with open(index_path, "r", encoding="utf-8") as f:
                apps = json.load(f)
            for a in apps:
                aname = str(a.get("name", "")).strip()
                aid = str(a.get("id", "")).strip()
                norm_a = re.sub(r"[-_\s]+", " ", aname.lower()).strip()
                if norm_a in ("vega ide", "vegaide") and aid and not _is_mybot_path(aid):
                    target_type = "exe" if os.path.isfile(aid) else "app_id"
                    return {"name": aname, "type": target_type, "target": aid}
    except Exception:
        pass

    # Check Desktop / Start Menu shortcuts for Vega IDE.lnk
    shortcut_roots = [
        os.path.join(os.path.expanduser("~"), "Desktop"),
        os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
    ]
    for sroot in shortcut_roots:
        if not sroot or not os.path.isdir(sroot):
            continue
        for fname in ("Vega IDE.lnk", "Vega-IDE.lnk"):
            lnk = os.path.join(sroot, fname)
            if os.path.isfile(lnk) and not _is_mybot_path(lnk):
                return {"name": "Vega IDE", "type": "protocol", "target": lnk}

    return None


def resolve_app_executable(app_name: str):
    """
    Deterministically resolves an app to an executable path, UWP AppID, or protocol.
    Returns dict: {'name': display_name, 'type': 'exe'|'protocol'|'app_id', 'target': str} or None.
    Zero shell invocation.
    """
    clean = normalize_app_name(app_name)
    if not clean:
        return None

    # 0. Dedicated Vega IDE & Antigravity resolution before generic alias/fuzzy lookup
    if clean in ("vega ide", "vegaide"):
        return _resolve_vega_ide_executable()
    if clean in ("antigravity", "antigravity ide", "anti gravity"):
        try:
            import vega_ide
            ag_exe = vega_ide.discover_ide("antigravity")
            if ag_exe:
                return {"name": "Antigravity", "type": "exe", "target": ag_exe}
        except Exception:
            pass
        return None

    # Common aliases & standard install locations on Windows
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "APPDATA")]
    roots = [r for r in roots if r and os.path.isdir(r)]

    alias_map = {
        "brave": {"name": "Brave", "rel": [r"BraveSoftware\Brave-Browser\Application\brave.exe"]},
        "chrome": {"name": "Google Chrome", "rel": [r"Google\Chrome\Application\chrome.exe"]},
        "edge": {"name": "Microsoft Edge", "rel": [r"Microsoft\Edge\Application\msedge.exe"]},
        "firefox": {"name": "Mozilla Firefox", "rel": [r"Mozilla Firefox\firefox.exe"]},
        "opera": {"name": "Opera", "rel": [r"Programs\Opera\opera.exe", r"Programs\Opera GX\opera.exe", r"Opera\opera.exe"]},
        "vscode": {"name": "Visual Studio Code", "rel": [r"Programs\Microsoft VS Code\Code.exe", r"Microsoft VS Code\Code.exe"], "exe": "code"},
        "vs code": {"name": "Visual Studio Code", "rel": [r"Programs\Microsoft VS Code\Code.exe", r"Microsoft VS Code\Code.exe"], "exe": "code"},
        "code": {"name": "Visual Studio Code", "rel": [r"Programs\Microsoft VS Code\Code.exe", r"Microsoft VS Code\Code.exe"], "exe": "code"},
        "visual studio code": {"name": "Visual Studio Code", "rel": [r"Programs\Microsoft VS Code\Code.exe", r"Microsoft VS Code\Code.exe"], "exe": "code"},
        "virtualbox": {"name": "VirtualBox", "rel": [r"Oracle\VirtualBox\VirtualBox.exe"]},
        "notepad": {"name": "Notepad", "sys_exe": "notepad.exe"},
        "calculator": {"name": "Calculator", "sys_exe": "calc.exe", "protocol": "calculator:"},
        "calc": {"name": "Calculator", "sys_exe": "calc.exe", "protocol": "calculator:"},
        "paint": {"name": "Paint", "sys_exe": "mspaint.exe"},
        "terminal": {"name": "Windows Terminal", "sys_exe": "wt.exe", "app_id": "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"},
        "windows terminal": {"name": "Windows Terminal", "sys_exe": "wt.exe", "app_id": "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"},
        "powershell": {"name": "PowerShell", "sys_exe": "powershell.exe"},
        "cmd": {"name": "Command Prompt", "sys_exe": "cmd.exe"},
        "command prompt": {"name": "Command Prompt", "sys_exe": "cmd.exe"},
        "task manager": {"name": "Task Manager", "sys_exe": "taskmgr.exe"},
        "taskmgr": {"name": "Task Manager", "sys_exe": "taskmgr.exe"},
        "explorer": {"name": "File Explorer", "sys_exe": "explorer.exe"},
        "file explorer": {"name": "File Explorer", "sys_exe": "explorer.exe"},
        "files": {"name": "File Explorer", "sys_exe": "explorer.exe"},
        "whatsapp": {"name": "WhatsApp", "protocol": "whatsapp:", "app_id": "WhatsApp"},
        "settings": {"name": "Settings", "protocol": "ms-settings:"},
        "spotify": {"name": "Spotify", "protocol": "spotify:", "rel": [r"Spotify\Spotify.exe"]},
        "camera": {"name": "Camera", "protocol": "microsoft.windows.camera:"},
    }

    # 1. Check known alias map
    entry = alias_map.get(clean)
    if entry:
        display_name = entry["name"]
        for rel in entry.get("rel", []):
            for r in roots:
                cand = os.path.join(r, rel)
                if os.path.isfile(cand):
                    return {"name": display_name, "type": "exe", "target": cand}
        if "protocol" in entry:
            return {"name": display_name, "type": "protocol", "target": entry["protocol"]}
        if "sys_exe" in entry:
            return {"name": display_name, "type": "exe", "target": entry["sys_exe"]}
        if "app_id" in entry:
            return {"name": display_name, "type": "app_id", "target": entry["app_id"]}

    # 2. Check apps_index.json exact or prefix match
    try:
        from vega_core import here
        index_path = here("apps_index.json")
        if os.path.isfile(index_path):
            with open(index_path, "r", encoding="utf-8") as f:
                apps = json.load(f)
            for a in apps:
                aname = str(a.get("name", "")).strip()
                aid = str(a.get("id", "")).strip()
                if aname.lower() == clean:
                    kind = "exe" if os.path.isfile(aid) else "app_id"
                    return {"name": aname, "type": kind, "target": aid}
            for a in apps:
                aname = str(a.get("name", "")).strip()
                aid = str(a.get("id", "")).strip()
                if aname.lower().startswith(clean + " ") or aname.lower().replace(" ", "") == clean.replace(" ", ""):
                    kind = "exe" if os.path.isfile(aid) else "app_id"
                    return {"name": aname, "type": kind, "target": aid}
    except Exception:
        pass

    return None


def launch_resolved_app(info: dict) -> bool:
    """Launch an application from resolved info dictionary safely without shell invocation."""
    if not info or not isinstance(info, dict) or not IS_WINDOWS:
        return False
    target = info.get("target")
    kind = info.get("type", "exe")
    if not target:
        return False

    if kind == "protocol":
        try:
            os.startfile(target)
            return True
        except (OSError, AttributeError):
            pass

    if kind == "app_id":
        try:
            subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + target], creationflags=NO_WINDOW)
            return True
        except OSError:
            pass

    if kind == "exe":
        try:
            subprocess.Popen([target], creationflags=NO_WINDOW)
            return True
        except OSError:
            pass

    return False


def launch_url_in_browser(url: str, exe_path: str) -> bool:
    """Open a URL with an explicit browser executable. Argument list only (no shell), so the URL
    and path can never be interpreted by a shell. Returns False when the executable won't start."""
    if not url or not exe_path or not IS_WINDOWS:
        return False
    try:
        subprocess.Popen([exe_path, url], creationflags=NO_WINDOW)
        return True
    except OSError:
        return False


_START_TARGET_ALIASES = {
    "brave", "chrome", "edge", "firefox", "opera", "notepad", "vs code", "vscode",
    "code", "visual studio code", "virtualbox", "calculator", "calc", "paint",
    "terminal", "windows terminal", "powershell", "cmd", "command prompt",
    "task manager", "taskmgr", "explorer", "file explorer", "files", "whatsapp",
    "settings", "spotify", "camera", "gmail", "youtube", "chatgpt", "codex",
    "gemini", "claude",
}
# Verbs that also begin ordinary sentences ("run me through ...", "close the deal with ...").
_TARGET_VERB = re.compile(r"^(open|launch|run|start|close|quit|exit|kill)\s+(.+)$")
_PROSE_LEAD = {
    "me", "us", "up", "over", "again", "fresh", "from", "to", "with", "by", "through", "about", "into",
    "of", "on", "for", "out", "off", "as", "against", "after", "before", "two",
}
_PROSE_NOUN = (
    r"discussion|conversation|debate|dialogue|draft|e?mail|letter|essay|story|poem|blog|business|start ?up|"
    r"company|career|job|habit|routine|project|plan|bank account|marathon|race|deal|gap|time|strategy|"
    r"numbers|risk|meeting|relationship|campaign|experiment|thread"
)
_PROSE_HEAD = re.compile(r"^(?:(?:an?|the|my|our|this|new|quick|short|small)\s+)*(?:" + _PROSE_NOUN + r")\b")
_PROSE_TARGET = re.compile(r"\b(?:about|through|how|why|because|explained|versus|vs\.?)\b")
# "sleep is important ...", "sound waves are ...", "text formatting in ...": a noun, not an order.
# "play", "text" and "message" take free words (song titles, message texts), so their rules are narrow.
_PROSE_SENTENCE = re.compile(
    r"^(?:"
    r"(?:sleep|sound|volume|brightness|restart|lock|resume)\s+(?:\w+\s+)?(?:is|are|was|were|means?)\b"
    r"|(?:sleep|sound)\s+(?:waves?|schedules?|hygiene)\b"
    r"|(?:restart|lock|resume|pause|stop)\s+(?:in\s+)?(?:my\s+)?(?:\w+\s+)?(?:career|life|study|studies|habits?|routine)\b"
    r"|stop\s+(?:worrying|thinking|procrastinating|overthinking|wasting|being|doing|comparing)\b"
    r"|play\s+an?\s+(?:\w+\s+)?role\s+in\b"
    r"|text\s+formatting\b|message\s+(?:queues?|brokers?)\b|call\s+(?:stacks?|by\s+(?:value|reference))\b"
    r"|move\s+from\s|(?:make|create)\s+a\s+folder\s+structure\b"
    r")"
)
_REAL_OBJECT = re.compile(
    r"^(?:(?:an?|the|my|our|this|that|new|all|current|other)\s+)*(?:browser|tabs?|windows?|apps?|applications?|"
    r"files?|folders?|terminal|notepad|document|chat|incognito|private)\b"
)


def _resolves_to_target(target: str) -> bool:
    """True when the words after the verb are the name of a known app, window or site."""
    return vega_system.is_known_window_target(target) or _is_known_start_target(target)


def _plain_request(t: str) -> str:
    text = re.sub(r"\s+", " ", str(t or "").strip().lower()).rstrip("?!.,")
    return re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|hey\s+vega\s+|vega\s+)+", "", text)


def is_prose_sentence(t: str) -> bool:
    """True when the whole wording is a statement or topic, whatever app names it contains."""
    return bool(_PROSE_SENTENCE.match(_plain_request(t)))


def is_prose_request(t: str) -> bool:
    """True for sentences that only start like a command: "start writing a mail", "run me through DNS".

    Short unknown names ("open foobar") stay commands, so Vega can still say she couldn't find them.
    """
    text = _plain_request(t)
    if _PROSE_SENTENCE.match(text):
        return True
    match = _TARGET_VERB.match(text)
    if not match:
        return False
    verb, target = match.group(1), match.group(2).strip()
    words = target.split()
    if _REAL_OBJECT.match(target) or re.search(r"\s(?:app|window|tab|folder|file|website|site)$", target):
        return False
    bare = [word for word in words if word not in ("the", "my", "our", "this", "new")]
    if len(bare) == 1 and bare[0] not in _PROSE_LEAD and (
            verb in ("open", "launch") or bare[0] in ("email", "mail", "calendar")):
        return False  # "open email", "open drawing": one name is something to look up
    prose = (
        (words[0] in _PROSE_LEAD and not (words[0] == "up" and len(words) <= 3))
        or (len(words[0]) > 4 and words[0].endswith("ing") and not words[0].endswith("thing"))
        or bool(_PROSE_HEAD.match(target))
        or (len(words) >= 3 and bool(_PROSE_TARGET.search(target)))
        or (words[0] in ("a", "an") and len(words) >= 4)
    )
    return prose and not _resolves_to_target(target)


def _is_known_start_target(target: str) -> bool:
    """Only treat 'start <target>' as a local command when it resolves to an app or site."""
    target = target.strip().lower()
    if target in _START_TARGET_ALIASES:
        return True
    try:
        return bool(resolve_app_executable(target))
    except (OSError, ValueError):
        return False


def _is_start_app_command(text: str) -> bool:
    match = re.match(r"^start\s+(.+)$", text)
    if not match:
        return False
    target = match.group(1).strip()
    words = target.split()
    if not words:
        return False
    if words[0].lower() in {"a", "an", "the", "my"}:
        target = " ".join(words[1:])
        words = target.split()
    if not words:
        return False
    # Long prose should not reach the application resolver's fuzzy app-index lookup.
    if len(words) > 4:
        return target.lower() in _START_TARGET_ALIASES
    return _is_known_start_target(target)


def is_system_command(t: str) -> bool:
    """Detects if input is a PC control or app launch command."""
    if not t:
        return False
    t_clean = normalize_volume_command(t)
    t_clean = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|hey\s+vega\s+|vega\s+)+", "", t_clean).strip()
    if is_prose_request(t_clean):
        return False
    patterns = [
        r"^(?:open|launch|run|close|quit|exit|kill)\s+.+",
        r"^(?:set|put|make|turn|switch)?\s*(?:the\s+)?(?:volume|sound|brightness|wifi|bluetooth|radios?).*",
        r"^(?:mute|unmute|louder|quieter|max volume|full volume|min volume).*",
        r"^(?:volume|sound)\s+(?:penchu|tagginchu|thagginchu|down|up)\b.*",
        r"^(?:take|capture)?\s*(?:a\s+)?(?:screenshot|screen grab|screen capture).*",
        r"^(?:shut ?down|restart|reboot|sleep|hibernate|lock)\s*(?:the|my|this)?\s*(?:laptop|pc|computer|system)?.*",
        r"^(?:play|pause|stop|resume|next|previous)\s*(?:the\s+)?(?:track|song|music|media|video)?.*",
        r"^press\s+(?:the\s+)?(?:song|track|music|video)$",
        r"^play\s+(?:the\s+)?next\s+(?:track|song|music|media|video)$",
        r"^(?:(?:whatsapp|video|voice|phone)\s+)?call\s+.+",
        r"^(?:make\s+a\s+)?(?:whatsapp\s+|video\s+|voice\s+)?call\s+to\s+.+",
        r"^(?:message|text|whatsapp)\s+.+",
        r"^(?:(?:open|launch|start|go to)\s+whatsapp|on\s+whatsapp|in\s+whatsapp)\s+(?:and\s+|then\s+)?(?:call|message|text|chat)\b.+",
        r"^(?:(?:add|save|new)\s+(?:a\s+)?contact|(?:remove|delete|forget)\s+contact)\b.+",
        r"^(?:(?:show|list)\s+)?(?:my\s+|all\s+)?contacts$",
        r"^(?:open\s+)?(?:my\s+)?(?:whatsapp\s+)?chat\s+with\s+.+",
        r"^(?:(?:give|make|get)\s+me\s+|set\s+(?:me\s+)?|create\s+(?:me\s+)?|add\s+(?:me\s+)?|put\s+(?:me\s+)?|schedule\s+(?:me\s+)?)?(?:a\s+|an\s+|my\s+)?(?:timer|alarm|reminder)\b.*",
        r"^remind(?:\s+me|\s+(?:at|for|in|tomorrow|today|tonight|\d))\b.*",
        r"^(?:cancel|stop|delete|clear|show|list)\s+(?:all\s+)?(?:timers?|alarms?|reminders?).*",
        r"^(?:start|launch|connect)\s+(?:the\s+)?(?:automation\s+)?browser\b.*",
        r"^(?:open\s+gmail\s+and\s+|draft\s+(?:a|an)\s+(?:e?mail|mail)\b).*",
        r"^(?:open\s+gemini\s+and\s+|ask\s+gemini\b).*",
        r"^(?:list|show)\s+(?:all\s+)?(?:the\s+)?files\s+(?:in|inside|under)\s+.+",
        r"^what\s+files\s+are\s+(?:in|inside|under)\s+.+",
        r"^(?:create|make|new)\s+(?:a\s+)?(?:folder|directory|dir|file|text\s+file)\s+.+",
        r"^(?:rename|move)\s+(?:the\s+)?(?:file|folder)?\s*.+\s+to\s+.+",
        r"^(?:delete|remove|trash)\s+(?:the\s+)?(?:file|folder)\s+.+",
        r"^(?:check\s+|show\s+)?git\s+(?:status|diff|log)\s+(?:in|for|on)\s+.+",
        r"^run\s+(?:unit\s+)?tests?\b.*",
        r"^(?:ask|tell)\s+(?:antigravity|vs\s*code|vscode|vega[-\s]?ide)\s+to\s+.+",
        r"^send\s+(?:this\s+)?prompt\s+to\s+(?:antigravity|vs\s*code|vscode|vega[-\s]?ide)\b.*",
    ]
    return (
        any(re.match(p, t_clean) for p in patterns)
        or _is_start_app_command(t_clean)
        or vega_system.is_system_phrase(t_clean)
    )


class ControlMixin:
    """Laptop control skills. Mixed into the Vega class in vega_core.py."""

    # ---------------- "Are you sure?"
    def ask_confirm(self, question, action, spoken_question=None, again=None):
        """Ask 'Are you sure?'. again: a regex; saying the same order again also counts as yes."""
        self.pending_action = (action, time.time() + 30)
        self.pending_source = getattr(self, "_source", None)
        self.pending_again = again
        self.pending_question = question
        self.pending_attempts = 0
        from vega_core import reply
        return reply(f"{question}\nSay “yes” to go ahead, or “no” to cancel.", spoken_question or f"{question} Say yes or no.",
                     confirm=True)

    def has_pending_confirm(self, t):
        """Read-only check: True if check_confirm(t) would handle a pending confirmation or recent last_action re-run."""
        pending = getattr(self, "pending_action", None)
        if isinstance(pending, tuple) and len(pending) >= 2 and time.time() <= pending[1]:
            return True
        if re.search(
            r"\b(?:do it|i am telling you to close|close cheyyi|i want you to close|close the tabs|close them|do what i said|close it)\b",
            t,
            re.I,
        ):
            last = getattr(self, "last_action", None)
            if last and time.time() - last[1] < 120:
                return True
        return False

    def check_confirm(self, t):
        """If Vega asked 'Are you sure?', handle the yes/no answer. Returns a reply or None."""
        from vega_core import reply
        pending = getattr(self, "pending_action", None)
        again = getattr(self, "pending_again", None)
        is_repeat_confirm = bool(again is not None and again.search(t))
        is_yes_followup = bool(
            re.search(
                r"\b(?:do it|i am telling you to close|close cheyyi|i want you to close|close the tabs|close them|do what i said|close it)\b",
                t,
                re.I,
            )
        )
        new_command = bool(
            re.match(
                r"^(?:open|launch|start|run|play|pause|resume|stop|search|call|message|text|"
                r"what|when|where|why|how|who|tell|show|set|turn|switch|focus|bring|"
                r"minimi[sz]e|maximi[sz]e|snap|find|read|copy|volume|brightness|mute|unmute|"
                r"remind|reminder|give|make|get|add|create|schedule|check|list|explain|define|write|note|diary|weather|news)\b",
                t,
            )
            or (is_system_command(t) and not is_repeat_confirm and not is_yes_followup)
        )
        cancel_confirmation = re.match(r"^(?:cancel|never mind|nevermind|leave it|not now)\b", t)
        if not pending:
            # Check for follow-up confirmations or re-run requests ("do it", "I am telling you to close", "close cheyyi")
            if re.search(r"\b(?:do it|i am telling you to close|close cheyyi|i want you to close|close the tabs|close them|do what i said|close it)\b", t, re.I):
                last = getattr(self, "last_action", None)
                if last and time.time() - last[1] < 120:
                    action_fn = last[0]
                    try:
                        return action_fn()
                    except Exception as e:
                        return reply(f"Sorry, that didn't work: {e}")
            return None

        action, until = pending
        self.pending_action = None
        if time.time() > until:
            self.pending_attempts = 0
            return None if new_command else reply("That confirmation expired, so I cancelled it.")
        if getattr(self, "pending_source", None) not in (None, getattr(self, "_source", None)):
            self.pending_action = pending  # the question was asked on the other device (laptop / phone): not this answer
            return None

        if cancel_confirmation:
            self.pending_attempts = 0
            return reply("Okay, cancelled.")
        if new_command:
            self.pending_attempts = 0
            return None

        def go():
            self.pending_attempts = 0
            try:
                return action()
            except Exception as e:
                return reply(f"Sorry, that didn't work: {e}")
        refuse = re.search(r"\b(?:don'?t|do not|never|cancel|stop|wait|not now|later|leave it|vaddu|vadhu)\b", t)
        # "no problem", "no issues", "no worries" mean YES in Indian English
        if re.match(r"^(?:no problem|no problems|no issue|no issues|not a problem|no worries)\b", t) and not refuse:
            return go()
        # saying the same order again ("shutdown the system") = yes, I really mean it
        again = getattr(self, "pending_again", None)
        if again is not None and again.search(t) and not refuse and not NO.match(t):
            return go()
        if refuse or NO.match(t) or re.search(r"\b(?:no|not|don'?t|wait|later)\b", t):
            self.pending_attempts = 0
            return reply("Okay, cancelled.")
        # Follow-ups like "do it", "I am telling you to close", "close cheyyi" count as YES
        if (YES.match(t) or re.search(r"\b(?:do it|i am telling you to close|close cheyyi|i want you to close|close the tabs|close them|do what i said)\b", t, re.I)) and not re.match(r"^(?:ha\s*){2,}$|^haha", t):
            return go()
        if getattr(self, "pending_attempts", 0) < 1:
            self.pending_attempts = 1
            self.pending_action = (action, until)
            q = getattr(self, "pending_question", "Are you sure?")
            return reply(f"Sorry, I didn't catch that. {q}\nSay “yes” to go ahead, or “no” to cancel.",
                         f"Sorry, I didn't catch that. {q} Say yes or no.", confirm=True)
        self.pending_attempts = 0
        return reply("I still didn't catch that, so I cancelled the pending action.")

    # ---------------- my words (slang he teaches)
    COMMON_WORDS = {"like", "i", "you", "me", "the", "a", "an", "is", "it", "to", "and", "of", "in", "on", "my", "we", "he", "she",
                    "they", "said", "say", "mean", "not", "no", "yes", "what", "why", "how", "this", "that", "was", "are", "be",
                    "do", "did", "have", "has", "can", "will", "so", "but", "or", "for", "at", "hey", "vega", "open", "call", "play"}

    def my_words(self):
        """His word fixes. Bad ones saved by mistake (a common word like "like", or a whole sentence) are removed."""
        from vega_core import read_json, write_json
        w = read_json("my_words.json", {})
        if not isinstance(w, dict):
            return {}
        good = {k: v for k, v in w.items() if isinstance(k, str) and isinstance(v, str) and k.strip()
                and k.strip().lower() not in self.COMMON_WORDS and len(v.split()) <= 6 and len(k.split()) <= 4}
        if len(good) != len(w):
            write_json("my_words.json", good)
        return good

    def apply_my_words(self, t):
        words = self.my_words()
        if not words:
            return t
        out = t
        for k in sorted(words, key=len, reverse=True):
            out = re.sub(r"(?<![\w])" + re.escape(k) + r"(?![\w])", words[k], out)
        return out

    def words_command(self, t, raw):
        from vega_core import reply, write_json
        m = re.match(r"^(?:learn|remember|note)?\s*(?:that\s+)?when i say\s+[\"“']?(.+?)[\"”']?,?\s+i mean\s+[\"“']?(.+?)[\"”']?$", t) or \
            re.match(r"^(?:learn|remember|note)(?:\s+that)?\s+[\"“']?(.+?)[\"”']?\s+(?:means|=)\s+[\"“']?(.+?)[\"”']?$", t) or \
            re.match(r"^[\"“']?(.+?)[\"”']?\s+ante\s+[\"“']?(.+?)[\"”']?\s*(?:ani\s+)?(?:gurthu pettuko|gurtu pettuko|nerchuko|learn)$", t)
        if m:
            key, val = m.group(1).strip(" .,"), m.group(2).strip(" .,")
            if not key or not val or key == val or len(key) > 40 or len(val) > 80:
                return reply("Say it like this: when I say mama I mean Ravi")
            words = self.my_words()
            words[key.lower()] = val.lower()
            write_json("my_words.json", words)
            return reply(f"Got it. When you say “{key}”, I'll understand “{val}”.")
        m = re.match(r"^(?:forget|remove|delete)\s+(?:the\s+)?(?:word|slang)\s+[\"“']?(.+?)[\"”']?$", t)
        if m:
            words = self.my_words()
            if words.pop(m.group(1).strip().lower(), None) is None:
                return reply(f"I don't have a word “{m.group(1)}” saved.")
            write_json("my_words.json", words)
            return reply(f"Forgot “{m.group(1)}”.")
        if re.match(r"^(?:show |list |what are )?(?:my |your )?(?:words|slang|slangs|my words)$|^what words do you know$", t):
            words = self.my_words()
            if not words:
                return reply("You haven't taught me any words yet. Try: when I say mama I mean Ravi")
            return reply("Your words:\n" + "\n".join(f"• {k} → {v}" for k, v in sorted(words.items())),
                         f"You've taught me {len(words)} words. They're on screen.")
        return None

    # ---------------- laptop controls
    def laptop_control(self, t, raw):
        from vega_core import reply
        if getattr(self, "is_locked", False):
            if is_system_command(t):
                if hasattr(self, "mouth") and self.mouth:
                    self.mouth.say("I need your PIN to unlock the system first.")
                return reply("I need your PIN to unlock the system first.", "I need your PIN to unlock the system first.")
        for fn in (self._volume_media, self._brightness, self._radios, self._screenshot, self._power, self._close_app,
                   self._folders_and_files):
            out = fn(t, raw)
            if out is not None:
                return out
        return None

    def _need_windows(self):
        from vega_core import reply
        return None if IS_WINDOWS else reply("That only works on Windows.")

    def _volume_media(self, t, raw):
        from vega_core import reply
        is_tenglish_or_te = False
        try:
            from voice.friend_voice import detect_conversation_language
            is_tenglish_or_te = detect_conversation_language(raw) in ("tenglish", "telugu_script")
        except Exception:
            pass
        t = normalize_volume_command(t)
        m = re.match(r"^set\s+(?:the\s+)?(?:volume|sound)\s+to\s+(\d{1,3})\s*(?:%|percent)?$", t) or \
            re.match(r"^(?:volume|sound)\s+(\d{1,3})\s*(?:%|percent)?$", t)
        full = re.match(r"^(?:full|max|maximum)\s+(?:volume|sound)$|^(?:volume|sound)\s+(?:full|max|maximum)$", t)
        if m or full:
            if self._need_windows():
                return self._need_windows()
            n = 100 if full else max(0, min(100, int(m.group(1))))
            executed, verified, detail = set_system_volume(n)
            if verified:
                msg = f"Done, volume {n}% ki pettesa." if is_tenglish_or_te else f"System volume is set to {n}%."
                return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
            if executed:
                return reply(f"I sent the volume change for {n}%, but it could not be verified exactly.",
                             "I sent the volume change, but could not verify the exact percentage.",
                             executed=False, source_label="VEGA", model="VEGA", volume_detail=detail)
            return reply("I couldn't change the system volume because no verified audio backend was available.",
                         "I couldn't change the system volume.",
                         executed=False, source_label="VEGA", model="VEGA", volume_detail=detail)
        up = re.match(r"^(?:turn\s+(?:the\s+)?volume\s+up|volume\s+(?:up|penchu|peddadi|ekkuva|increase)|increase\s+(?:the\s+)?(?:volume|sound)|louder|"
                      r"(?:sound|volume)\s+(?:up|increase|more)|raise\s+(?:the\s+)?volume|turn\s+it\s+up)(?:\s+(?:a\s+lot|more|little|bit|a\s+bit))?$", t)
        down = re.match(r"^(?:turn\s+(?:the\s+)?volume\s+down|volume\s+(?:down|tagginchu|thagginchu|takkuva|decrease|less)|decrease\s+(?:the\s+)?(?:volume|sound)|lower\s+(?:the\s+)?(?:volume|sound)|"
                        r"quieter|reduce\s+(?:the\s+)?(?:volume|sound)|(?:sound|volume)\s+(?:down|less|decrease)|turn\s+it\s+down)(?:\s+(?:a\s+lot|more|little|bit|a\s+bit))?$", t)
        if up or down:
            if self._need_windows():
                return self._need_windows()
            steps = 10 if "a lot" in t else 5
            sent = _key(VK_VOL_UP if up else VK_VOL_DOWN, steps)
            if sent:
                if is_tenglish_or_te:
                    msg = "Done, volume pencha." if up else "Done, volume taggincha."
                else:
                    msg = f"Volume {'up' if up else 'down'} command sent."
                return reply(msg, "" if not is_tenglish_or_te else msg,
                             executed=True, source_label="VEGA", model="VEGA")
            return reply("I couldn't send the volume adjustment.", "",
                         executed=False, source_label="VEGA", model="VEGA")
        if re.match(r"^(?:mute|mute (?:the )?(?:sound|volume|laptop|audio)|silent|silence|sound off(?:\s+(?:chey|cheyyi|cheyu))?)$", t):
            if self._need_windows():
                return self._need_windows()
            sent = _key(VK_VOL_MUTE)
            if sent:
                msg = "Done, mute chesesa." if is_tenglish_or_te else "Mute command sent."
                return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
            return reply("I couldn't send the mute command.", "I couldn't send the mute command.",
                         executed=False, source_label="VEGA", model="VEGA")
        if re.match(r"^(?:unmute|unmute (?:the )?(?:sound|volume|laptop|audio)|sound on(?:\s+(?:chey|cheyyi|cheyu))?)$", t):
            if self._need_windows():
                return self._need_windows()
            sent_up = _key(VK_VOL_UP)
            sent_down = _key(VK_VOL_DOWN)
            if sent_up and sent_down:
                msg = "Done, unmute chesesa." if is_tenglish_or_te else "Unmute command sent."
                return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
            return reply("I couldn't send the unmute command.", "I couldn't send the unmute command.",
                         executed=False, source_label="VEGA", model="VEGA")
        if re.match(r"^(?:pause|pause (?:the |that |this )?(?:music|song|video|track|audio|it|that|this)|stop(?: (?:the |that |this )?(?:music|song|video|track))?)$", t):
            if self._need_windows():
                return self._need_windows()
            if not send_media_key("media_play_pause"):
                return reply("I couldn't pause playback: Windows did not confirm the transport command.",
                             executed=False, source_label="VEGA", model="VEGA")
            msg = "Done, song pause chesa." if is_tenglish_or_te else "Paused."
            return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
        if re.match(r"^(?:resume|continue|play|unpause|resume (?:the |that |this )?(?:music|song|video|track|it|that|this)|"
                    r"press (?:the )?(?:song|track|video|music)|play (?:the |that |this )?(?:music|song|video|track|it|that|this)(?: again)?)$", t):
            if self._need_windows():
                return self._need_windows()
            if not send_media_key("media_play_pause"):
                return reply("I couldn't resume playback: Windows did not confirm the transport command.",
                             executed=False, source_label="VEGA", model="VEGA")
            msg = "Done, play chesa." if is_tenglish_or_te else "Playing."
            return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
        if re.match(r"^(?:next|skip)(?:\s+(?:the\s+|this\s+)?(?:song|track|video|one))?$|^play (?:the )?next (?:song|track|video)$", t):
            if self._need_windows():
                return self._need_windows()
            if not send_media_key("media_next"):
                receipt = pop_media_receipt("media_next")
                msg = (receipt or {}).get("message") or "I couldn't skip to the next track: Windows did not confirm the transport command."
                return reply(msg, msg, executed=False, source_label="VEGA", model="VEGA")
            msg = "Done, next song ki marchanu." if is_tenglish_or_te else "Next one."
            return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
        if re.match(r"^(?:previous|prev|last|go back)(?:\s+(?:song|track|video))$|^play (?:the )?previous (?:song|track|video)$", t):
            if self._need_windows():
                return self._need_windows()
            if not send_media_key("media_previous"):
                receipt = pop_media_receipt("media_previous")
                msg = (receipt or {}).get("message") or "I couldn't go to the previous track: Windows did not confirm the transport command."
                return reply(msg, msg, executed=False, source_label="VEGA", model="VEGA")
            msg = "Done, previous song ki vella." if is_tenglish_or_te else "Previous one."
            return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")
        return None

    def _brightness(self, t, raw):
        from vega_core import reply
        cmd = vega_system.parse_brightness(t)
        if not cmd:
            return None
        if self._need_windows():
            return self._need_windows()
        receipt = vega_system.apply_brightness(cmd)
        msg = receipt["message"]
        return reply(msg, msg if not receipt["ok"] else "", executed=receipt["ok"],
                     source_label="VEGA", model="VEGA")

    def _radios(self, t, raw):
        from vega_core import reply
        m = re.match(r"^(?:turn|switch|put)\s+(on|off)\s+(?:the\s+|my\s+)?(wi-?fi|wifi|bluetooth|internet|net)$", t) or \
            re.match(r"^(?:turn|switch|put)\s+(?:the\s+|my\s+)?(wi-?fi|wifi|bluetooth|internet|net)\s+(on|off)$", t) or \
            re.match(r"^(wi-?fi|wifi|bluetooth)\s+(on|off)$", t) or \
            re.match(r"^(enable|disable|connect|disconnect)\s+(?:the\s+|my\s+)?(wi-?fi|wifi|bluetooth|internet)$", t)
        if not m:
            return None
        a, b = m.group(1), m.group(2)
        if a in ("on", "off", "enable", "disable", "connect", "disconnect"):
            state, thing = a, b
        else:
            thing, state = a, b
        on = state in ("on", "enable", "connect")
        kind = "Bluetooth" if thing == "bluetooth" else "WiFi"
        nice = "Bluetooth" if kind == "Bluetooth" else "Wi-Fi"
        if self._need_windows():
            return self._need_windows()

        def do():
            ok, out = _ps(RADIO_SCRIPT.replace("__KIND__", kind).replace("__STATE__", "On" if on else "Off"), wait=25)
            if ok and "Allowed" in out:
                return reply(f"{nice} is {'on' if on else 'off'}.")
            os.startfile("ms-settings:bluetooth" if kind == "Bluetooth" else "ms-settings:network-wifi")
            return reply(f"Windows didn't let me switch {nice} myself, so I opened the {nice} settings. Flip the switch there.")

        if kind == "WiFi" and not on:
            return self.ask_confirm("Turn off Wi-Fi? Your phone link and web answers will stop until it's back on"
                                    + (", and you won't be able to turn it back on from your phone." if getattr(self, "_source", "") == "phone" else "."), do)
        return do()

    def _screenshot(self, t, raw):
        from vega_core import reply
        # only a real order: "take a screenshot", "screenshot", "capture my screen" - not "I'll share you a screenshot"
        if not re.match(r"^(?:please\s+|can you\s+|could you\s+)?(?:take|capture|grab|get|snap|make)\s+(?:a\s+|the\s+|my\s+|one\s+)?"
                        r"(?:screen ?shot|screen capture|picture of (?:my |the )?screen)(?:\s+(?:now|please|of (?:my |the )?screen))?$|"
                        r"^screen ?shot(?:\s+(?:now|please))?$|^(?:capture|snap) (?:my |the )?screen$|^screen capture$", t):
            return None
        if self._need_windows():
            return self._need_windows()
        try:
            image = take_screenshot()
        except (OSError, RuntimeError, ImportError):
            return reply("I couldn't take a screenshot. Press Windows + Shift + S to take one yourself.")
        image.clear()
        return reply("Screenshot captured in memory only; it wasn't saved to disk.", "Screenshot captured in memory only.")

    def _power(self, t, raw):
        from vega_core import reply
        if re.match(r"^(?:cancel|abort|stop|don'?t)\s+(?:the\s+)?(?:shut ?down|shutdown|restart|reboot)$", t):
            if self._need_windows():
                return self._need_windows()
            receipt = vega_system.power_action("cancel")
            if receipt["ok"]:
                return reply("Cancelled. Your laptop stays on.", executed=True, source_label="VEGA", model="VEGA")
            return reply(receipt["message"], executed=False, source_label="VEGA", model="VEGA")
        what = None
        question = re.match(r"^(?:how|what|why|when|where|which|should|shall|can i|could i|is it|does|do i|do you|explain|tell me)\b", t)
        if re.match(r"^(?:shut ?down|shutdown|power off|switch off|turn off)(?:\s+(?:my|the)\s+|\s+)?(?:laptop|computer|pc|system)?(?:\s+now)?$", t) \
                and not re.match(r"^(?:switch|turn) off$", t):
            what = "shutdown"
        elif re.match(r"^(?:restart|reboot)(?:\s+(?:my|the)\s+|\s+)?(?:laptop|computer|pc|system)?(?:\s+now)?$", t):
            what = "restart"
        elif not question and POWER_SAID["shutdown"].search(t):  # said naturally: "no problem, shutdown the system"
            what = "shutdown"
        elif not question and POWER_SAID["restart"].search(t):
            what = "restart"
        elif re.match(r"^(?:sleep|go to sleep|put (?:my |the )?(?:laptop|computer|pc|system) (?:to|in) sleep|"
                      r"(?:laptop|computer|pc|system) sleep|sleep (?:my |the )?(?:laptop|computer|pc|system))$", t):
            what = "sleep"
        if not what:
            return None
        if self._need_windows():
            return self._need_windows()

        def do():
            receipt = vega_system.power_action(what)
            if not receipt["ok"]:
                return reply(receipt["message"], receipt["message"], executed=False, source_label="VEGA", model="VEGA")
            if what == "shutdown":
                return reply("Shutting down in 1 minute. Save your work.\nSay “cancel shutdown” to stop it.",
                             "Shutting down in one minute. Say cancel shutdown to stop it.",
                             executed=True, source_label="VEGA", model="VEGA")
            if what == "restart":
                return reply("Restarting in 1 minute. Save your work.\nSay “cancel restart” to stop it.",
                             "Restarting in one minute. Say cancel restart to stop it.",
                             executed=True, source_label="VEGA", model="VEGA")
            msg = "Going to sleep in a few seconds. Good night!" if datetime.now().hour >= 21 else "Going to sleep in a few seconds."
            return reply(msg, msg, executed=True, source_label="VEGA", model="VEGA")

        words = {"shutdown": "Shut down your laptop", "restart": "Restart your laptop", "sleep": "Put your laptop to sleep"}
        return self.ask_confirm(f"{words[what]}?" + ("" if what == "sleep" else " Unsaved work may be lost."), do,
                                again=POWER_SAID.get(what) or re.compile(r"\bsleep\b"))

    def running_matches(self, name):
        import psutil
        name = name.lower().strip()
        want = [p.lower() for p in APP_PROCESSES.get(name, [])]
        found = {}
        for p in psutil.process_iter(["name"]):
            n = (p.info.get("name") or "")
            low = n.lower()
            if not low or low in PROTECTED:
                continue
            stem = low[:-4] if low.endswith(".exe") else low
            if low in want or stem == name.replace(" ", "") or (len(name) >= 4 and name.replace(" ", "") in stem) or \
                    difflib.SequenceMatcher(None, stem, name.replace(" ", "")).ratio() >= 0.85:
                found.setdefault(n, 0)
                found[n] += 1
        return found

    def _close_app(self, t, raw):
        from vega_core import reply
        import psutil

        CANONICAL_APP_NAMES = {
            "chrome.exe": "Chrome", "brave.exe": "Brave", "msedge.exe": "Edge", "firefox.exe": "Firefox", "opera.exe": "Opera",
            "whatsapp.exe": "WhatsApp", "whatsapp.root.exe": "WhatsApp", "telegram.exe": "Telegram", "spotify.exe": "Spotify",
            "code.exe": "VS Code", "winword.exe": "Word", "excel.exe": "Excel", "powerpnt.exe": "PowerPoint", "notepad.exe": "Notepad",
            "virtualbox.exe": "VirtualBox", "vlc.exe": "VLC", "discord.exe": "Discord", "steam.exe": "Steam", "zoom.exe": "Zoom",
            "ms-teams.exe": "Teams", "teams.exe": "Teams", "outlook.exe": "Outlook", "olk.exe": "Outlook",
            "calculatorapp.exe": "Calculator", "mspaint.exe": "Paint", "applemusic.exe": "Apple Music",
            "phoneexperiencehost.exe": "Phone Link", "instagram.exe": "Instagram",
        }

        # --- 1. Close single tab / current tab (Ctrl+W) ---
        if re.match(r"^(?:close|shut)\s+(?:this\s+|the\s+|current\s+)?tab$", t):
            if self._need_windows():
                return self._need_windows()
            cmd = "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('^w')"
            res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, creationflags=NO_WINDOW)
            if res.returncode != 0:
                msg = "Couldn't close the browser tab: Windows rejected the key command."
                return reply(msg, msg, executed=False, failed=True, source_label="VEGA", model="VEGA")
            return reply("Closed the current tab.", executed=True, source_label="VEGA", model="VEGA")

        # --- 2. Close active non-Vega window (WM_CLOSE via active-window helper) ---
        if re.match(r"^(?:close|shut)\s+(?:(?:this|the|current|active)(?:\s+window)?|window|it|that)$", t):
            if self._need_windows():
                return self._need_windows()
            receipt = vega_system.close_active_window()
            return reply(receipt["message"], receipt["message"], executed=bool(receipt["ok"]),
                         failed=not bool(receipt["ok"]), source_label="VEGA", model="VEGA")

        # --- 3. Close other browser tabs in Brave / Chrome / Edge ---
        if re.match(r"^(?:close|shut)\s+all\s+(?:brave\s+|chrome\s+|edge\s+)?tabs\s+(?:except|other than|but)\s+(?:this\s+one|current\s+one|this)$", t):
            if self._need_windows():
                return self._need_windows()
            cmd = "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('^{F4}')"
            res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, creationflags=NO_WINDOW)
            if res.returncode != 0:
                msg = "Couldn't close the browser tab: Windows rejected the key command."
                return reply(msg, msg, executed=False, failed=True, source_label="VEGA", model="VEGA")
            return reply("Closed other tabs in your browser.", executed=True, source_label="VEGA", model="VEGA")

        # --- 4. Close all / everything / tabs / apps EXCEPT / OTHER THAN / BUT <app> ---
        m_except = re.match(
            r"^(?:close|quit|exit|shut(?:\s+down)?|kill)\s+(?:all\s+)?(?:the\s+|my\s+)?(?:other\s+)?(?:open\s+)?(?:browser\s+)?"
            r"(?:apps|applications|windows|tabs|programs|stuff|everything|them)?\s*"
            r"(?:except|other\s+than|but|apart\s+from)\s+(.+?)(?:\s+(?:app|application|window|tab|browser|only))?$",
            t, re.I
        )
        if m_except:
            if self._need_windows():
                return self._need_windows()
            except_target = m_except.group(1).lower().strip()
            running_procs = {p.info.get("name", "").lower() for p in psutil.process_iter(["name"]) if p.info.get("name")}
            open_other_apps = []
            for app_name, exes in APP_PROCESSES.items():
                if except_target in app_name or any(except_target in e.lower() for e in exes):
                    continue  # Keep the named app open!
                for exe in exes:
                    if exe.lower() in running_procs and exe.lower() not in PROTECTED:
                        open_other_apps.append((app_name.title(), exe))

            if not open_other_apps:
                return reply(f"No apps other than {except_target.title()} are open right now.")

            names_list = sorted(list(dict.fromkeys([CANONICAL_APP_NAMES.get(a[1].lower(), a[0]) for a in open_other_apps])))
            exes_to_close = list(dict.fromkeys([a[1] for a in open_other_apps]))

            def do_close_except():
                for exe in exes_to_close:
                    gentle_close(exe)
                return reply(f"Gently closed {', '.join(names_list)} (kept {except_target.title()} open).")

            self.last_action = (do_close_except, time.time(), f"close all apps except {except_target.title()}")

            # If more than 3 apps: list them and ask before closing!
            if len(names_list) > 3:
                return self.ask_confirm(
                    f"I found {len(names_list)} open apps: {', '.join(names_list)}. Close all of them and keep {except_target.title()} open? Unsaved work can be saved.",
                    do_close_except,
                    spoken_question=f"I found {len(names_list)} open apps: {', '.join(names_list)}. Close them all and keep {except_target.title()} open? Say yes or no."
                )
            else:
                return do_close_except()

        # --- 5. Close all tabs / open browser tabs ---
        if re.match(r"^(?:close|quit|exit|kill|shut(?:\s+down)?)\s+(?:all\s+)?(?:the\s+|my\s+)?(?:open\s+)?(?:browser\s+)?tabs?$", t):
            if self._need_windows():
                return self._need_windows()
            running_procs = {p.info.get("name", "").lower() for p in psutil.process_iter(["name"]) if p.info.get("name")}
            open_browsers = []
            for b in ("brave", "chrome", "edge", "firefox", "opera"):
                for exe in APP_PROCESSES.get(b, []):
                    if exe.lower() in running_procs and exe.lower() not in PROTECTED:
                        open_browsers.append((b.title(), exe))
            if not open_browsers:
                return reply("No browser tabs or windows are open right now.")
            b_names = sorted(list(dict.fromkeys([CANONICAL_APP_NAMES.get(a[1].lower(), a[0]) for a in open_browsers])))
            b_exes = list(dict.fromkeys([a[1] for a in open_browsers]))

            def do_close_tabs():
                for exe in b_exes:
                    gentle_close(exe)
                return reply(f"Gently closed all tabs in {', '.join(b_names)}.")

            self.last_action = (do_close_tabs, time.time(), f"close tabs in {', '.join(b_names)}")
            return self.ask_confirm(f"Close all open tabs in {', '.join(b_names)}? Unsaved pages can prompt to save.", do_close_tabs)

        # --- 6. Close them all / close all apps / close everything ---
        if re.match(r"^(?:close|quit|exit|kill|shut(?:\s+down)?)\s+(?:them\s+(?:all|on|in)|dem\s+all|all(?:\s+(?:of\s+them|the\s+apps|the\s+windows|apps|windows))?|everything|them)$", t):
            if self._need_windows():
                return self._need_windows()
            running_procs = {p.info.get("name", "").lower() for p in psutil.process_iter(["name"]) if p.info.get("name")}
            open_user_apps = []
            for app_name, exes in APP_PROCESSES.items():
                for exe in exes:
                    if exe.lower() in running_procs and exe.lower() not in PROTECTED:
                        open_user_apps.append((app_name.title(), exe))
            if not open_user_apps:
                return reply("No user apps are open right now.")
            names_list = sorted(list(dict.fromkeys([CANONICAL_APP_NAMES.get(a[1].lower(), a[0]) for a in open_user_apps])))
            procs_to_close = list(dict.fromkeys([a[1] for a in open_user_apps]))

            def do_close_all():
                for exe in procs_to_close:
                    gentle_close(exe)
                return reply(f"Gently closed {', '.join(names_list)}.")

            self.last_action = (do_close_all, time.time(), f"close {', '.join(names_list)}")
            return self.ask_confirm(f"Close open apps ({', '.join(names_list)})? Unsaved work can be saved.", do_close_all)

        # --- 7. Close specific named app ---
        m = re.match(r"^(?:close|quit|exit|kill|shut)\s+(?:down\s+)?(?:the\s+|my\s+)?(.+?)(?:\s+(?:app|application|window|browser))?$", t)
        if not m:
            return None
        name = m.group(1).strip()
        if re.search(r"\b(diary|journal|document|doc|file|pdf|vega|yourself|laptop|computer|pc|system|them|all|everything|nothing)\b", name):
            return None
        if self._need_windows():
            return self._need_windows()
        found = self.running_matches(name)
        if not found:
            return reply(f"{name.title()} isn't open right now.")
        procs = sorted(found)
        nice = name.title()

        def do():
            for p in procs:
                gentle_close(p)
            return reply(f"Gently closed {nice}.")

        self.last_action = (do, time.time(), f"close {nice}")
        return self.ask_confirm(f"Close {nice}? Anything unsaved in it can be saved.", do)

    def known_folders(self):
        home = os.path.expanduser("~")
        one = os.environ.get("OneDrive") or os.path.join(home, "OneDrive")

        def pick(*names):
            for n in names:
                if n and os.path.isdir(n):
                    return n
            return names[-1]

        from vega_core import here
        return {
            "downloads": pick(os.path.join(home, "Downloads")),
            "documents": pick(os.path.join(one, "Documents"), os.path.join(home, "Documents")),
            "desktop": pick(os.path.join(one, "Desktop"), os.path.join(home, "Desktop")),
            "pictures": pick(os.path.join(one, "Pictures"), os.path.join(home, "Pictures")),
            "photos": pick(os.path.join(one, "Pictures"), os.path.join(home, "Pictures")),
            "videos": pick(os.path.join(home, "Videos")),
            "music": pick(os.path.join(home, "Music")),
            "screenshots": pick(os.path.join(one, "Pictures", "Screenshots"), os.path.join(home, "Pictures", "Screenshots")),
            "vega screenshots": os.path.join(home, "Pictures", "Vega Screenshots"),
            "workspace": os.environ.get("VEGA_WORKSPACE_ROOT", os.path.dirname(here())),
            "mybot": here(),
            "vega": here(),
        }

    def search_files(self, query, limit=vega_system.FILE_SEARCH_LIMIT, roots=None, want="file"):
        """Scoped local file/folder search with hard deny-list, max depth 4, top 5, and timeout guard."""
        return vega_system.safe_search_files(query, roots=roots, limit=limit, want=want)

    def open_path(self, path, confirmed=False):
        from vega_core import reply
        receipt = vega_system.open_path_safe(path, confirmed=confirmed)
        status = receipt.get("status")
        if status == "blocked":
            return reply(receipt["message"], receipt["message"], executed=False, source_label="VEGA", model="VEGA")
        if status == "needs_confirmation":
            return self.ask_confirm(
                f"{receipt['message']} Open and run it anyway?",
                lambda: self.open_path(path, confirmed=True),
            )
        return reply(receipt["message"], receipt["message"], executed=bool(receipt.get("ok")),
                     source_label="VEGA", model="VEGA")

    def _folders_and_files(self, t, raw):
        from vega_core import reply
        folders = self.known_folders()
        # "open 2" / "open the second one" after a file/folder search
        last = getattr(self, "last_files", None)
        if last:
            order = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "last": len(last)}
            m = re.match(r"^(?:open|show)\s+(?:number\s+|no\.?\s*|the\s+)?(\d+|first|second|third|fourth|fifth|sixth|last)(?:\s+one|\s+file|\s+folder)?$", t)
            if m:
                n = int(m.group(1)) if m.group(1).isdigit() else order[m.group(1)]
                if 1 <= n <= len(last):
                    return self.open_path(last[n - 1])
        parsed = vega_system.parse_file_command(t)
        if not parsed:
            return None
        kind, arg = parsed
        if kind == "folder_known":
            p = folders.get(arg)
            if not p or not os.path.isdir(p):
                return reply(f"I couldn't find your {arg} folder.", executed=False, source_label="VEGA", model="VEGA")
            return self.open_path(p)
        if kind in ("folder_named", "folder_suffix"):
            if arg in folders:
                p = folders[arg]
                if not os.path.isdir(p):
                    return reply(f"I couldn't find your {arg} folder.", executed=False, source_label="VEGA", model="VEGA")
                return self.open_path(p)
            if vega_system.is_blocked_path(arg):
                return reply("I won't access protected or secret folders like .env or local_data.",
                             executed=False, source_label="VEGA", model="VEGA")
            return self.show_file_results(arg, open_single=True, want="dir")
        if kind == "find":
            return self.show_file_results(arg, open_single=False, want="file")
        if kind == "open_file":
            return self.show_file_results(arg, open_single=True, want="file")
        return None

    def show_file_results(self, query, open_single=True, want="file"):
        from vega_core import reply
        if vega_system.is_blocked_path(query):
            msg = "I won't search or open .env, local_data, or secret/credential files."
            return reply(msg, msg, executed=False, source_label="VEGA", model="VEGA")
        hits = self.search_files(query, want=want)
        noun = "folder" if want == "dir" else "file"
        if not hits:
            return reply(
                f"I couldn't find a {noun} matching “{query}” in Desktop, Documents, Downloads, or your configured workspace folders.",
                executed=False, source_label="VEGA", model="VEGA",
            )
        self.last_files = hits
        if len(hits) == 1 and open_single:
            return self.open_path(hits[0])
        home = os.path.expanduser("~")
        lines = [f"{i}. {os.path.basename(p)}   ({os.path.dirname(p).replace(home, '~')})" for i, p in enumerate(hits, 1)]
        return reply(
            f"I found {len(hits)} {noun}{'s' if len(hits) > 1 else ''}:\n" + "\n".join(lines) +
            "\nSay “open 1” (or 2, 3...) to open one.",
            f"I found {len(hits)} {noun}{'s' if len(hits) > 1 else ''}. Say open 1, or another number.",
            executed=True, source_label="VEGA", model="VEGA",
        )

    # ---------------- structured compound-action plans
    def run_action_plan(self, plan, raw=None):
        """Execute one structured compound-action plan (browser / app_or_site / sub_action).
        Returns a reply dict, or None when the target can't be executed confidently — the caller
        then routes the command through the normal skills instead of guessing."""
        from vega_core import reply
        if not isinstance(plan, dict):
            return None
        app = str(plan.get("app_or_site") or "").strip().lower()
        if not app or not re.fullmatch(r"[a-z0-9 .+-]{1,40}", app):
            return None
        browser = plan.get("browser")
        if browser not in PLANNER_BROWSERS:
            browser = None
        sub = plan.get("sub_action") if isinstance(plan.get("sub_action"), dict) else None
        kind = str(sub.get("kind") or "").strip().lower() if sub else ""
        query = re.sub(r"\s+", " ", str(sub.get("query") or "")).strip() if sub else ""
        nice = PLANNER_APP_NAMES.get(app, app.title())

        # YouTube keeps its deterministic play flow: clean query -> watch?v=<videoId> -> brave.exe
        if app == "youtube" and kind == "play" and query:
            return self._play_youtube(query, browser)
        if app in PLANNER_APP_URLS:
            url = PLANNER_FRESH_CHAT_URLS.get(app, PLANNER_APP_URLS[app]) if kind == "new_chat" else PLANNER_APP_URLS[app]
            say = f"Opening {nice} with a fresh chat." if kind == "new_chat" else f"Opening {nice}."
            if browser and self.open_in_browser(browser, url):
                return reply(f"Opening {nice} in {browser.title()}.", say)
            if webbrowser.open(url):
                return reply(say, say)
            return None
        # user-configured sites / apps keep their stored target
        sites = self.cfg.get("sites", {}) if isinstance(self.cfg, dict) else {}
        apps_cfg = self.cfg.get("apps", {}) if isinstance(self.cfg, dict) else {}
        if app in sites:
            url = sites[app]
            if browser and self.open_in_browser(browser, url):
                return reply(f"Opening {nice} in {browser.title()}.", f"Opening {nice} in {browser.title()}.")
            if webbrowser.open(url):
                return reply(f"Opening {nice}.", f"Opening {nice}.")
            return None
        if app in apps_cfg:
            if self.launch_app_target(app, apps_cfg[app]):
                return reply(f"Opening {nice}.", f"Opening {nice}.")
            return None
        info = resolve_app_executable(app)
        if info and launch_resolved_app(info):
            if kind == "new_chat" and IS_WINDOWS and info.get("type") == "exe":
                time.sleep(1.0)  # let the window come up before its shortcut lands
                self._send_new_chat_shortcut()
            return reply(f"Opening {nice}.", f"Opening {nice}.")
        return None

    def _send_new_chat_shortcut(self):
        """Send the foreground app's safe new-document shortcut (Ctrl+N) via keybd_event."""
        try:
            import ctypes
            ctrl, n = 0x11, 0x4E
            ctypes.windll.user32.keybd_event(ctrl, 0, 0, 0)
            ctypes.windll.user32.keybd_event(n, 0, 0, 0)
            ctypes.windll.user32.keybd_event(n, 0, 2, 0)
            ctypes.windll.user32.keybd_event(ctrl, 0, 2, 0)
        except Exception:
            pass

    def plan_compound_action_llm(self, raw):
        """Lightweight JSON tool-intent fallback for compound commands whose phrasing the
        deterministic parser doesn't cover. The active LLM proposes a plan; validate_action_plan
        then decides whether ANY of it may run. Returns a validated plan dict or None."""
        prompt = (
            'You convert one spoken command into a JSON action plan. The user says things like '
            '"chat gpt open chesi andhulo new chat" (Tenglish: "open chatgpt and in it a new chat").\n'
            'Reply with ONLY this JSON, no other words:\n'
            '{"browser": "<brave|chrome|edge|firefox|opera|>", '
            '"app_or_site": "<youtube|chatgpt|codex|gmail|gemini|claude|whatsapp|vscode|<app name>>", '
            '"sub_action": {"kind": "<play|new_chat|>", "query": "<clean search words or empty>"}}\n'
            'Rules: strip filler and Tenglish action words (lo, oka, open, chesi, andhulo, chey, cheyyi, '
            'and play when it is the instruction) from query. Never invent apps. Unknown parts stay empty.'
        )
        try:
            out = self.chat(str(raw or ""), getattr(self, "_source", "laptop"), None, save=False,
                            instruction=prompt)
            txt = out.get("text", "") if isinstance(out, dict) else str(out)
            m = re.search(r"\{.*\}", txt or "", re.S)
            if not m:
                return None
            data = json.loads(m.group(0))
        except Exception:
            return None
        return validate_action_plan(data)


# ---------------------------------------------------------------- is another app using the microphone? (calls)
_mic_cache = [0.0, False]
BROWSERS_EXE = ("brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe")


def other_app_using_mic():
    """True while another app (WhatsApp, Meet in Brave, Zoom, Teams, ChatGPT...) is using the microphone.
    Windows keeps this in the registry for the privacy icon. Checked at most every 3 seconds."""
    if not IS_WINDOWS:
        return False
    now = time.time()
    if now - _mic_cache[0] < 3:
        return _mic_cache[1]
    busy = False
    try:
        base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"

        def in_use(key):
            try:
                start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
                stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
                return stop == 0 and start != 0
            except OSError:
                return False

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                name = winreg.EnumKey(root, i)
                if name == "NonPackaged":
                    with winreg.OpenKey(root, name) as np_key:
                        for j in range(winreg.QueryInfoKey(np_key)[0]):
                            app = winreg.EnumKey(np_key, j)
                            low = app.lower()
                            if "python" in low:
                                continue  # Vega herself: keep listening (browser tabs like Meet/Zoom count as mic in use)
                            if any(browser in low for browser in ("brave", "chrome", "msedge", "edge", "firefox", "opera")):
                                continue  # Vega's standalone browser HUD uses the mic too
                            with winreg.OpenKey(np_key, app) as k:
                                if in_use(k):
                                    busy = True
                else:
                    with winreg.OpenKey(root, name) as k:
                        if in_use(k):
                            busy = True
                if busy:
                    break
    except Exception:
        busy = False
    _mic_cache[0], _mic_cache[1] = now, busy
    return busy

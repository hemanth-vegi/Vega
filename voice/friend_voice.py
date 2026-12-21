"""
voice/friend_voice.py - ₹0 Neural Voice, Persona & Fluency Engine for Vega.
Implements:
1. Multi-voice Neural TTS via edge-tts with Windows SAPI as the offline fallback.
2. Fast STT via Groq Whisper (whisper-large-v3-turbo) with Web Speech API fallback.
3. Warm Friend (English/Telugu/Tenglish) vs Pro persona system prompts.
4. Interview English Coach phrasing tips (excluded from spoken audio for natural flow).
5. Open-architecture hooks for thewh1teagle/kokoro-onnx offline CPU TTS.
"""
from __future__ import annotations

import os
import re
import io
import time
import base64
import asyncio
import logging
from typing import Dict, Any, Optional, List, Tuple

logger = logging.getLogger("vega.voice.friend_voice")

# Voice Presets - Verified Stable Microsoft Edge Neural Voices
VOICE_PRESETS = {
    "indian_friend": {
        "id": "en-IN-NeerjaNeural",
        "name": "Neerja (Warm Indian English Friend)",
        "language": "en-IN",
        "gender": "Female",
        "persona": "friend",
    },
    "indian_male": {
        "id": "en-IN-PrabhatNeural",
        "name": "Prabhat (Indian English Male)",
        "language": "en-IN",
        "gender": "Male",
        "persona": "friend",
    },
    "telugu_female": {
        "id": "te-IN-ShrutiNeural",
        "name": "Shruti (Playful Telugu/Tenglish Friend)",
        "language": "te-IN",
        "gender": "Female",
        "persona": "friend",
    },
    "telugu_male": {
        "id": "te-IN-MohanNeural",
        "name": "Mohan (Telugu/Tenglish Friend)",
        "language": "te-IN",
        "gender": "Male",
        "persona": "friend",
    },
    "jarvis": {
        "id": "en-GB-RyanNeural",
        "name": "Ryan (Jarvis-Style British Voice)",
        "language": "en-GB",
        "gender": "Male",
        "persona": "pro",
    },
}

DEFAULT_VOICE_ID = "en-IN-NeerjaNeural"
WINDOWS_SAPI_VOICE_ID = "windows-sapi"
SUPPORTED_TTS_VOICES = {
    DEFAULT_VOICE_ID,
    "en-US-AriaNeural",
    "en-US-JennyNeural",
    "te-IN-ShrutiNeural",
    WINDOWS_SAPI_VOICE_ID,
}

# Recent Spoken Replies Buffer (for Self-Echo Filtering)
_RECENT_SPOKEN_REPLIES: List[Tuple[float, str]] = []

# Disallowed scripts regex (Korean, CJK, Cyrillic, Arabic, Hebrew, Devanagari, Thai, Greek, etc.)
# Strictly permits only Latin (English, digits, accented Latin) and Telugu (\u0C00-\u0C7F).
NON_LATIN_TELUGU_RE = re.compile(
    r"[\uac00-\ud7af"  # Hangul (Korean)
    r"\u1100-\u11ff"  # Hangul Jamo
    r"\u3130-\u318f"  # Hangul Compatibility
    r"\u4e00-\u9fff"  # CJK Ideographs (Chinese, Japanese Kanji)
    r"\u3040-\u30ff"  # Japanese Hiragana/Katakana
    r"\u0400-\u04ff"  # Cyrillic (Russian, etc.)
    r"\u0600-\u06ff"  # Arabic
    r"\u0590-\u05ff"  # Hebrew
    r"\u0900-\u097f"  # Devanagari (Hindi)
    r"\u0e00-\u0e7f"  # Thai
    r"\u0370-\u03ff]" # Greek
)


def has_forbidden_script(text: str) -> bool:
    """Returns True if text contains characters from forbidden non-Latin/non-Telugu scripts."""
    if not text:
        return False
    return bool(NON_LATIN_TELUGU_RE.search(text))


# Actual Telugu script range (a te-IN neural voice synthesizes nothing for pure Latin text)
TELUGU_SCRIPT_RE = re.compile(r"[\u0C00-\u0C7F]")

# High-confidence conversational Tenglish phrases & markers (deliberately excludes "telugu"
# so English requests like "play a Telugu song" stay classified as "english").
_TENGLISH_PHRASES = (
    "ela unnav", "ela unnaru", "em chestunnav", "em chestunnaru", "em chestunna",
    "em ledhu", "em ledu", "em song", "em help", "em sangathi", "enti sangathulu",
    "oka help", "oka doubt", "oka idea", "open chey", "open cheyyi", "open chesi",
    "play chey", "play cheyyi", "pause chey", "pause cheyyi", "volume penchu",
    "volume tagginchu", "volume thagginchu", "screen lo", "bore koduthundi",
    "bore kodutundi", "dinner ayinda", "lunch ayinda", "ki pettesa", "ki pettu",
    "ki marchanu", "ki vella", "ki switch chey", "bagunnava", "baagunnava",
    "sound off chey", "sound on chey", "song pause", "song play", "idi explain",
    "ee error enti", "nen em", "naaku help", "naku help", "cheppu vega",
)

_TENGLISH_STRONG_MARKERS = frozenset({
    "ela", "enti", "emiti", "cheppu", "chepu", "cheppandi", "chey", "cheyyi", "cheyu",
    "chesi", "chesa", "chesesa", "chestunna", "chestunnav", "cheyali", "undi", "undhi",
    "vundi", "ledhu", "ledu", "kavali", "kaavali", "vaddu", "vadhu", "naku", "naaku",
    "neeku", "nuvvu", "nenu", "meeru", "chudu", "chusko", "chuddam", "avunu", "avnu",
    "kadha", "kada", "ikkada", "akkada", "ippudu", "tarvata", "manchi", "sare",
    "ayindi", "aindi", "ayinda", "ayipoyindi", "aipoyindi", "vellu", "veldam",
    "pettu", "pettesa", "teey", "teeyi", "teesko", "penchu", "pencha", "tagginchu",
    "thagginchu", "taggincha", "aapu", "aapey", "moosey", "marchu", "paata", "pata",
    "idhi", "enduku", "ekkada", "eppudu", "entha", "evaru", "telusu", "teledu",
    "ardham", "baga", "bagundi", "baagundi", "inka", "repu", "ninna", "ivala",
    "vinu", "matladu", "koduthundi", "kodutundi", "pampandi", "pampu", "gurthu",
    "andhulo", "konchem", "tappa", "vetuku", "teruvu", "gurinchi", "thinnava",
    "tinnava", "sangathulu",
})

_TENGLISH_CONTEXT_MARKERS = frozenset({
    "em", "lo", "ki", "ra", "oka", "idi", "ee", "naa", "tho", "ku",
})
_TENGLISH_CONTEXT_ANCHORS = frozenset({"em", "oka", "idi", "ee", "naa"})

_TELUGU_APP_MAP = (
    (r"యూట్యూబ్", "youtube"),
    (r"బ్రేవ్", "brave"),
    (r"క్రోమ్", "chrome"),
    (r"వాట్సాప్", "whatsapp"),
    (r"జీమెయిల్", "gmail"),
    (r"స్పాటిఫై", "spotify"),
    (r"నోట్\u200c?ప్యాడ్", "notepad"),
    (r"విఎస్\s*కోడ్", "vs code"),
)

_TELUGU_SCRIPT_COMMAND_RULES = (
    # Volume set / up / down / mute / unmute
    (re.compile(r"(?:వాల్యూమ్|సౌండ్|శబ్దం)[^0-9]{0,20}(\d{1,3})\s*(?:%|శాతం)?"), r"set volume to \1"),
    (re.compile(r"(?:వాల్యూమ్|సౌండ్|శబ్దం).*(?:పెంచు|పెంచండి|ఎక్కువ|అప్)"), "volume up"),
    (re.compile(r"(?:వాల్యూమ్|సౌండ్|శబ్దం).*(?:తగ్గించు|తగ్గించండి|తక్కువ|డౌన్)"), "volume down"),
    (re.compile(r"(?:వాల్యూమ్|సౌండ్).*(?:మ్యూట్|ఆపు|ఆపెయ్|ఆఫ్|బంద్)|^మ్యూట్(?:\s+(?:చెయ్|చెయ్యి|చేయి))?$"), "mute"),
    (re.compile(r"^అన్\s*మ్యూట్(?:\s+(?:చెయ్|చెయ్యి|చేయి))?$"), "unmute"),
    # Brightness
    (re.compile(r"(?:బ్రైట్\u200c?నెస్|లైట్).*(?:పెంచు|పెంచండి|ఎక్కువ)"), "brightness up"),
    (re.compile(r"(?:బ్రైట్\u200c?నెస్|లైట్).*(?:తగ్గించు|తగ్గించండి|తక్కువ)"), "brightness down"),
    # Media controls
    (re.compile(r"(?:పాట|సాంగ్|మ్యూజిక్|వీడియో).*(?:ఆపు|ఆపెయ్|ఆపండి|పాజ్|స్టాప్)|^(?:పాజ్|ఆపు)\s*(?:చెయ్|చెయ్యి|చేయి)?$"), "song pause chey"),
    (re.compile(r"(?:పాట|సాంగ్|మ్యూజిక్|వీడియో).*(?:ప్లే|రెజ్యూమ్|కంటిన్యూ)"), "song play chey"),
    (re.compile(r"(?:నెక్స్ట్|తరువాతి|తర్వాతి)\s*(?:పాట|సాంగ్|ట్రాక్)|(?:పాట|సాంగ్)\s*(?:మార్చు|మార్చండి)"), "next song"),
    (re.compile(r"(?:ప్రీవియస్|ముందు|గత)\s*(?:పాట|సాంగ్|ట్రాక్)"), "previous song"),
    # Now playing / screen awareness / screenshot
    (re.compile(r"(?:ఏం|ఏమి|ఇది\s+ఏం|ఈ)\s*(?:సాంగ్|పాట|మ్యూజిక్)(?:\s+(?:ఇది|ఏంటి|పేరు))?|(?:ఇది|ఈ)\s+(?:ఏం|ఏమి)\s*(?:సాంగ్|పాట)"), "em song idhi"),
    (re.compile(r"(?:స్క్రీన్|తెర)\s*(?:లో|పై|మీద)\s*(?:ఏం|ఏమి|ఏముంది|ఏంటి)(?:\s*(?:ఉంది|ఉన్నది))?|(?:స్క్రీన్|తెర)\s*(?:చూడు|చూసి\s*చెప్పు)"), "screen lo em undi"),
    (re.compile(r"స్క్రీన్\s*షాట్(?:\s*(?:తీయి|తీసుకో|కొట్టు|చెయ్|చెయ్యి|చేయి))?"), "take a screenshot"),
)

_BUILTIN_TENGLISH_PHONETIC: Dict[str, str] = {
    "ela unnav": "ఎలా ఉన్నావ్",
    "ela unnaru": "ఎలా ఉన్నారు",
    "em chestunnav": "ఏం చేస్తున్నావ్",
    "em chestunnaru": "ఏం చేస్తున్నారు",
    "em chestunna": "ఏం చేస్తున్నా",
    "em ledhu": "ఏం లేదు",
    "em ledu": "ఏం లేదు",
    "em help kavali": "ఏం help కావాలి",
    "enti sangathulu": "ఏంటి సంగతులు",
    "oka doubt undi": "ఒక doubt ఉంది",
    "oka help kavali": "ఒక help కావాలి",
    "oka idea cheppu": "ఒక idea చెప్పు",
    "bore koduthundi": "bore కొడుతోంది",
    "bore kodutundi": "bore కొడుతోంది",
    "dinner ayinda": "dinner అయిందా",
    "lunch ayinda": "lunch అయిందా",
    "ki pettesa": "కి పెట్టేశా",
    "ki pettu": "కి పెట్టు",
    "ki marchanu": "కి మార్చాను",
    "ki vella": "కి వెళ్ళా",
    "cheppu": "చెప్పు",
    "cheppandi": "చెప్పండి",
    "chepu": "చెప్పు",
    "kavali": "కావాలి",
    "kaavali": "కావాలి",
    "vaddu": "వద్దు",
    "vadhu": "వద్దు",
    "ayipoyindi": "అయిపోయింది",
    "aipoyindi": "అయిపోయింది",
    "ayindi": "అయింది",
    "aindi": "అయింది",
    "ayinda": "అయిందా",
    "pettesa": "పెట్టేశా",
    "pettu": "పెట్టు",
    "chuddam": "చూద్దాం",
    "chudu": "చూడు",
    "chusko": "చూసుకో",
    "sare": "సరే",
    "avunu": "అవును",
    "avnu": "అవును",
    "undi": "ఉంది",
    "undhi": "ఉంది",
    "vundi": "ఉంది",
    "ledhu": "లేదు",
    "ledu": "లేదు",
    "naku": "నాకు",
    "naaku": "నాకు",
    "neeku": "నీకు",
    "nuvvu": "నువ్వు",
    "nenu": "నేను",
    "meeru": "మీరు",
    "ippudu": "ఇప్పుడు",
    "tarvata": "తర్వాత",
    "ikkada": "ఇక్కడ",
    "akkada": "అక్కడ",
    "manchi": "మంచి",
    "bagundi": "బాగుంది",
    "baagundi": "బాగుంది",
    "bagunnava": "బాగున్నావా",
    "baagunnava": "బాగున్నావా",
    "bagunna": "బాగున్నా",
    "baagunna": "బాగున్నా",
    "baga": "బాగా",
    "pencha": "పెంచా",
    "penchu": "పెంచు",
    "taggincha": "తగ్గించా",
    "tagginchu": "తగ్గించు",
    "thagginchu": "తగ్గించు",
    "chesa": "చేశా",
    "chesesa": "చేసేశా",
    "chey": "చెయ్",
    "cheyyi": "చెయ్యి",
    "cheyu": "చేయు",
    "chesi": "చేసి",
    "cheyali": "చేయాలి",
    "aapu": "ఆపు",
    "aapey": "ఆపెయ్",
    "vellu": "వెళ్ళు",
    "veldam": "వెళ్దాం",
    "marchanu": "మార్చాను",
    "marchu": "మార్చు",
    "teey": "తీయి",
    "teeyi": "తీయి",
    "teesko": "తీసుకో",
    "kadha": "కదా",
    "kada": "కదా",
    "telusu": "తెలుసు",
    "teledu": "తెలియదు",
    "ardham": "అర్థం",
    "inka": "ఇంకా",
    "repu": "రేపు",
    "ninna": "నిన్న",
    "ivala": "ఇవాళ",
    "vinu": "విను",
    "matladu": "మాట్లాడు",
    "koduthundi": "కొడుతోంది",
    "kodutundi": "కొడుతోంది",
    "pampandi": "పంపండి",
    "pampu": "పంపు",
    "oka": "ఒక",
    "ela": "ఎలా",
    "enti": "ఏంటి",
    "emiti": "ఏమిటి",
    "enduku": "ఎందుకు",
    "ekkada": "ఎక్కడ",
    "eppudu": "ఎప్పుడు",
    "entha": "ఎంత",
    "evaru": "ఎవరు",
    "adhi": "అది",
    "idhi": "ఇది",
    "idi": "ఇది",
    "em": "ఏం",
    "thinnava": "తిన్నావా",
    "tinnava": "తిన్నావా",
    "konchem": "కొంచెం",
}

_TENGLISH_PHONETIC_CACHE: Optional[Dict[str, str]] = None
_TENGLISH_PHONETIC_RE: Optional[re.Pattern] = None


def _load_tenglish_phonetic_map() -> Tuple[Dict[str, str], re.Pattern]:
    """Load and compile the Tenglish -> Telugu Unicode phonetic lookup (merged with telugu_cache.json)."""
    global _TENGLISH_PHONETIC_CACHE, _TENGLISH_PHONETIC_RE
    if _TENGLISH_PHONETIC_CACHE is not None and _TENGLISH_PHONETIC_RE is not None:
        return _TENGLISH_PHONETIC_CACHE, _TENGLISH_PHONETIC_RE
    mapping = dict(_BUILTIN_TENGLISH_PHONETIC)
    try:
        import json
        cache_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "telugu_cache.json")
        if os.path.isfile(cache_path):
            with open(cache_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            extra = raw.get("__tenglish_phonetic__") if isinstance(raw, dict) else None
            if isinstance(extra, dict):
                for k, v in extra.items():
                    if isinstance(k, str) and isinstance(v, str) and k.strip() and TELUGU_SCRIPT_RE.search(v):
                        mapping[k.strip().lower()] = v.strip()
    except Exception:
        pass
    keys = sorted(mapping.keys(), key=len, reverse=True)
    pattern = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in keys) + r")\b", re.IGNORECASE)
    _TENGLISH_PHONETIC_CACHE = mapping
    _TENGLISH_PHONETIC_RE = pattern
    return mapping, pattern


def detect_conversation_language(text: str) -> str:
    """Classify input text as 'telugu_script', 'tenglish', or 'english'."""
    s = str(text or "").strip()
    if not s:
        return "english"
    if TELUGU_SCRIPT_RE.search(s):
        return "telugu_script"
    low = re.sub(r"[^a-z0-9'\s]", " ", s.lower())
    low = re.sub(r"\s+", " ", low).strip()
    if not low:
        return "english"
    for phrase in _TENGLISH_PHRASES:
        if re.search(r"(?:^|\s)" + re.escape(phrase) + r"(?:\s|$)", low):
            return "tenglish"
    words = set(low.split())
    if words & _TENGLISH_STRONG_MARKERS:
        return "tenglish"
    ctx = words & _TENGLISH_CONTEXT_MARKERS
    if len(ctx) >= 2 and (ctx & _TENGLISH_CONTEXT_ANCHORS):
        return "tenglish"
    return "english"


def normalize_telugu_script_command(text: str) -> str:
    """Map common Telugu Unicode spoken commands to Vega's deterministic command strings."""
    s = str(text or "").strip()
    if not s or not TELUGU_SCRIPT_RE.search(s):
        return s
    cleaned = re.sub(r"[?!.,।]+$", "", s).strip()
    for pattern, repl in _TELUGU_SCRIPT_COMMAND_RULES:
        m = pattern.search(cleaned)
        if m:
            return m.expand(repl) if "\\" in repl else repl
    for te_name, en_name in _TELUGU_APP_MAP:
        if re.search(te_name, cleaned) and re.search(r"(?:ఓపెన్|తెరువు|తెరవండి|open)", cleaned, re.IGNORECASE):
            return f"open {en_name}"
    return s


def build_language_mirroring_instruction(text: str) -> str:
    """Return a concise language-mirroring directive without any career/study leakage."""
    lang = detect_conversation_language(text)
    if lang == "telugu_script":
        return (
            "[LANGUAGE MIRRORING — TELUGU]\n"
            "The user wrote or spoke in Telugu script. Reply naturally in conversational spoken Telugu "
            "(short, friendly, everyday sentences). Keep technical/app terms like VS Code, Docker, Gmail, "
            "Brave, Python, and volume in natural English script rather than stiff pure-Telugu translations."
        )
    if lang == "tenglish":
        return (
            "[LANGUAGE MIRRORING — TENGLISH]\n"
            "The user wrote or spoke in Tenglish (Romanized Telugu + English). Reply in natural, friendly, "
            "everyday spoken Tenglish using Latin letters (short sentences, casual peer tone like "
            "'Cheppu, em help kavali?' or 'Done, volume 60% ki pettesa.'). Keep technical/app terms in English. "
            "Never give stiff literal translations and never switch to English-only."
        )
    return (
        "[LANGUAGE MIRRORING — ENGLISH]\n"
        "Reply in natural, clear, conversational English."
    )


def prepare_tenglish_for_tts(text: str) -> str:
    """Convert common Romanized Telugu words into Telugu Unicode strictly for TTS speech synthesis.

    Chat display text is never mutated; English words and tech terms stay in Latin script.
    """
    s = str(text or "")
    if not s or detect_conversation_language(s) != "tenglish":
        return s
    mapping, pattern = _load_tenglish_phonetic_map()
    return pattern.sub(lambda m: mapping.get(m.group(0).lower(), m.group(0)), s)


def resolve_tts_voice_and_text(
    text: str,
    voice_name: str = DEFAULT_VOICE_ID,
    language_mode: str = "auto",
) -> Tuple[str, str, str]:
    """Select the Edge-TTS voice and TTS-only spoken text for a given utterance."""
    mode = str(language_mode or "auto").strip().lower()
    if mode not in ("auto", "english", "telugu"):
        mode = "auto"

    voice_id = str(voice_name or DEFAULT_VOICE_ID).strip()
    for key, p in VOICE_PRESETS.items():
        if voice_id == key or voice_id == p["id"]:
            voice_id = p["id"]
            break
    if voice_id == "en-IN-NeerjaExpressiveNeural":
        voice_id = DEFAULT_VOICE_ID
    if voice_id == WINDOWS_SAPI_VOICE_ID:
        return WINDOWS_SAPI_VOICE_ID, text, "en-IN"

    english_voice = DEFAULT_VOICE_ID if voice_id.startswith("te-") else voice_id
    telugu_voice = voice_id if voice_id.startswith("te-") else "te-IN-ShrutiNeural"

    lang = detect_conversation_language(text)
    if lang == "telugu_script":
        return telugu_voice, text, "te-IN"
    if lang == "tenglish" and mode in ("auto", "telugu"):
        spoken = prepare_tenglish_for_tts(text)
        if TELUGU_SCRIPT_RE.search(spoken):
            return telugu_voice, spoken, "te-IN"
    lang_tag = "en-GB" if "en-GB" in english_voice else "en-IN"
    return english_voice, text, lang_tag


# Multilingual Whisper Silence Hallucination Filter List
WHISPER_SILENCE_HALLUCINATIONS = {
    "",
    "thank you",
    "thank you.",
    "thank you very much.",
    "thank you very much",
    "thank you so much",
    "thanks",
    "thanks.",
    "thanks for watching",
    "thanks for watching!",
    "thanks for watching.",
    "thank you for watching",
    "thanks for listening",
    "thank you for listening",
    "subscribe to my channel",
    "subscribe to the channel",
    "see you in the next video",
    "see you in the next one",
    "don't forget to like",
    "don t forget to like",
    "captions by",
    "transcribed by",
    "translated by",
    "mbc news",
    "thank you bye",
    "thank you goodbye",
    "bye bye",
    "you're welcome",
    "you re welcome",
    "subtitles by",
    "subtitles by the amara.org community",
    "subtitles by the amara.org community.",
    "gracias",
    "gracias.",
    "muchas gracias",
    "de nada",
    "de nada.",
    "de vega que se les muro",
    "you",
    "you.",
    "bye",
    "bye.",
    "goodbye",
    "goodbye.",
    "good night",
    "silence",
    "[silence]",
    "(silence)",
    "[music]",
    "(music)",
    "music",
    "please subscribe",
    "like and subscribe",
    "subscribe",
    "so",
    "yeah",
    "yeah.",
    "okay",
    "okay.",
    "ok",
}


def is_repetition_hallucination(text: str) -> bool:
    """Detect STT repetition loops (single-word repeats or 2–6 word phrases repeated 3+ times)."""
    if not text or not str(text).strip():
        return False
    norm = re.sub(r"[^\w\s'\u0C00-\u0C7F]", " ", str(text).lower()).strip()
    norm = re.sub(r"\s+", " ", norm)
    tokens = norm.split()
    if len(tokens) < 3:
        return False

    # 1. Single-word loop: all identical (3+ tokens) or 4+ consecutive identical tokens
    if len(set(tokens)) == 1:
        return True
    run = 1
    for i in range(1, len(tokens)):
        if tokens[i] == tokens[i - 1]:
            run += 1
            if run >= 4:
                return True
        else:
            run = 1

    # 2. Multi-word phrase loop (2–6 word phrases repeated 3+ times)
    total = len(tokens)
    for n in range(2, 7):
        if total < n * 3:
            break
        # Contiguous triple repetition
        for i in range(0, total - 3 * n + 1):
            phrase = tokens[i:i + n]
            if tokens[i + n:i + 2 * n] == phrase and tokens[i + 2 * n:i + 3 * n] == phrase:
                return True
        # Non-overlapping repetition covering >= 60% of the utterance
        seen = set()
        for i in range(0, total - n + 1):
            key = tuple(tokens[i:i + n])
            if key in seen:
                continue
            seen.add(key)
            count = 0
            j = 0
            while j <= total - n:
                if tuple(tokens[j:j + n]) == key:
                    count += 1
                    j += n
                else:
                    j += 1
            if count >= 3 and (count * n) >= 0.60 * total:
                return True

    # 3. Very low lexical diversity on long utterances
    if total >= 8 and (len(set(tokens)) / total) <= 0.30:
        return True

    return False


def is_silence_hallucination(text: str, allow_short: bool = False) -> bool:
    """
    Checks if a transcript is a known Whisper silence/hallucination phrase,
    or contains forbidden non-Latin / non-Telugu scripts, or is a repetition loop
    or pure punctuation/single-word noise.
    """
    if not text or not text.strip():
        return True

    # 1. Script check: drop Korean, Spanish/CJK/Cyrillic scripts
    if has_forbidden_script(text):
        return True

    # 2. Repetition loop check (both Telugu and Latin)
    if is_repetition_hallucination(text):
        return True

    has_telugu = bool(TELUGU_SCRIPT_RE.search(text))

    # Normalize text (keep Telugu Unicode range + matras intact when present)
    if has_telugu:
        norm = re.sub(r"[^\w\s\u0C00-\u0C7F]", " ", text.lower()).strip()
        norm = re.sub(r"\s+", " ", norm)
        if not norm:
            return True
        return False

    norm = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    norm = re.sub(r"\s+", " ", norm)

    if not norm or len(norm) < 2:
        return True

    # 3. Check against known multilingual hallucinations
    if norm in WHISPER_SILENCE_HALLUCINATIONS and not (allow_short and norm in {"ok", "okay", "yeah"}):
        return True

    # Check substring matches for prominent hallucinations
    substring_hallucinations = (
        "thanks for watching",
        "thank you for watching",
        "thanks for listening",
        "thank you for listening",
        "subscribe to my channel",
        "subscribe to the channel",
        "see you in the next video",
        "see you in the next one",
        "don t forget to like",
        "captions by",
        "transcribed by",
        "translated by",
        "mbc news",
        "subtitles by",
        "amara org",
        "please subscribe",
        "like and subscribe",
        "de vega que se les muro",
    )
    for sub in substring_hallucinations:
        if sub in norm:
            return True

    # 3. Drop repeated single-token artifacts and single-word non-command noise
    words = norm.split()
    if len(words) >= 4 and len(set(words)) == 1:
        return True
    if len(words) == 1 and not allow_short:
        allowed_single_words = {
            "yes", "no", "stop", "mute", "unmute", "pause", "resume",
            "next", "back", "play", "news", "weather", "help", "status", "lock", "vega",
            "time", "date", "cancel",
            "cheppu", "sare", "avunu", "vaddu", "ledhu", "ledu", "aapu", "chudu",
        }
        if words[0] not in allowed_single_words:
            return True

    return False


def register_spoken_reply(text: str) -> None:
    """Registers spoken TTS reply text in rolling memory to prevent self-hearing feedback loops."""
    global _RECENT_SPOKEN_REPLIES
    if not text:
        return
    clean = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean:
        return
    now = time.time()
    _RECENT_SPOKEN_REPLIES.append((now, clean))
    # Retain only entries from the last 30 seconds, max 10 entries
    _RECENT_SPOKEN_REPLIES = [(t, s) for t, s in _RECENT_SPOKEN_REPLIES if now - t <= 30.0][-10:]


def is_self_echo(transcript: str, window_seconds: float = 8.0, overlap_threshold: float = 0.55) -> bool:
    """
    Checks if a transcript is self-hearing speaker feedback bleed from a recently spoken Vega reply.
    """
    global _RECENT_SPOKEN_REPLIES
    if not transcript:
        return False
    norm_tx = re.sub(r"[^\w\s]", " ", transcript.lower()).strip()
    norm_tx = re.sub(r"\s+", " ", norm_tx)
    if not norm_tx or norm_tx in WHISPER_SILENCE_HALLUCINATIONS:
        return True

    now = time.time()
    tx_words = set(norm_tx.split())
    if not tx_words:
        return True

    for spoken_time, spoken_text in reversed(_RECENT_SPOKEN_REPLIES):
        if now - spoken_time > window_seconds:
            continue
        # Direct substring check
        if norm_tx in spoken_text or spoken_text in norm_tx:
            return True
        # Token overlap ratio
        sp_words = set(spoken_text.split())
        if sp_words:
            overlap = len(tx_words.intersection(sp_words)) / float(len(tx_words))
            if overlap >= overlap_threshold:
                return True
    return False


def get_persona_mode() -> tuple[str, bool]:
    """Returns (persona_mode, english_coach_enabled)."""
    try:
        from career.db import get_career_setting
        mode = get_career_setting("persona_mode", "friend") or "friend"
        coach = get_career_setting("english_coach", "0") in ("1", "true")
        return mode, coach
    except Exception:
        return "friend", False


def set_persona_mode(mode: str, coach: Optional[bool] = None) -> tuple[str, bool]:
    """Persists persona_mode and optional english_coach setting."""
    try:
        from career.db import set_career_setting
        set_career_setting("persona_mode", mode.strip().lower())
        if coach is not None:
            set_career_setting("english_coach", "1" if coach else "0")
        return get_persona_mode()
    except Exception:
        return mode, bool(coach)


_SLEEPING_STATE: bool = False


def is_sleeping() -> bool:
    """Returns whether Vega's voice listener is in Silent / Sleep mode."""
    global _SLEEPING_STATE
    try:
        from career.db import get_career_setting
        val = get_career_setting("voice_sleep_mode", None)
        if val is not None:
            _SLEEPING_STATE = val in ("1", "true")
    except Exception:
        pass
    return _SLEEPING_STATE


def set_sleep_state(sleeping: bool) -> bool:
    """Persists Silent / Sleep mode in career settings store."""
    global _SLEEPING_STATE
    _SLEEPING_STATE = bool(sleeping)
    try:
        from career.db import set_career_setting
        set_career_setting("voice_sleep_mode", "1" if _SLEEPING_STATE else "0")
    except Exception:
        pass
    return _SLEEPING_STATE


set_sleeping = set_sleep_state


def is_sleep_phrase(text: str) -> bool:
    """Detects commands instructing Vega to go silent, enter sleep mode, or stop listening."""
    if not text:
        return False
    t = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    sleep_patterns = [
        r"\b(?:go\s+to\s+sleep|(?:go|so|be|stay|no)\s+silent|sleep\s+mode|silent\s+mode)\b",
        r"\b(?:stop\s+listening|stop\s+talking|(?:go|be|stay)\s+quiet|shut\s+up|hush)\b",
        r"\b(?:sleep\s+now|take\s+a\s+nap|mute\s+yourself)\b",
        r"\b(?:good\s+night\s+vega|vega\s+sleep|vega\s+go\s+silent|hey\s+vega\s+go\s+silent)\b",
        r"\b(?:turn\s+off\s+mic|turn\s+off\s+microphone)\b",
    ]
    return any(re.search(pat, t) for pat in sleep_patterns)


def is_hey_vega_phrase(text: str) -> bool:
    """Require the explicit wake phrase while sleep mode is active."""
    if not text:
        return False
    t = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    return bool(re.search(r"\bhey\s+vega\b", t))


def is_wake_phrase(text: str) -> bool:
    """Detects phrases intended to awaken Vega from sleep / silent mode."""
    if not text:
        return False
    t = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    wake_patterns = [
        r"\b(?:hey\s+vega|vega\s+wake\s+up|wake\s+up\s+vega|wake\s+up)\b",
        r"\b(?:start\s+listening|unmute\s+yourself|are\s+you\s+there)\b",
        r"\b(?:hello\s+vega|hi\s+vega|ok\s+vega|okay\s+vega)\b",
    ]
    return any(re.search(pat, t) for pat in wake_patterns)


def sanitize_for_speech(response_text: str) -> str:
    """
    Sanitize LLM/chat text for spoken TTS output:
    - Strips fenced code blocks, Markdown tables, horizontal rules (---/===/***),
      coaching tips, URLs, Markdown links/formatting symbols, and emojis.
    """
    if not response_text or not isinstance(response_text, str):
        return ""

    text = str(response_text)
    # Remove fenced code blocks completely (both closed and unclosed trailing blocks)
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"```[\s\S]*$", " ", text)
    # Convert Markdown links [label](url) -> label, then drop bare URLs
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)\s]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    # Remove HTML tags
    text = re.sub(r"<[^>]+>", " ", text)

    lines = []
    for line in text.splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue
        # Remove coaching tips from spoken output
        norm_line = re.sub(r"^[*_#`\s]+", "", line_clean)
        if re.match(r"^(?:\[(?:Interview\s+Phrasing\s+Tip|English\s+Tip)\]|(?:Interview\s+(?:phrasing\s+)?tip|English\s+tip)\s*:)", norm_line, re.IGNORECASE):
            continue
        # Skip horizontal rules (---, ===, ***, ___) and ASCII box lines
        if re.match(r"^(?:[-*_=\u2500-\u257f]\s*){3,}$", line_clean):
            continue
        # Skip Markdown table separator rows and pipe-delimited Markdown table rows
        if re.match(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*\|?)?$", line_clean):
            continue
        if line_clean.startswith("|") and line_clean.endswith("|"):
            continue
        # Strip leading numbered/bullet markers cleanly
        line_clean = re.sub(r"^\s*(?:[-•*]|\d+\.)\s+", "", line_clean)
        lines.append(line_clean)

    cleaned = " ".join(lines).strip()
    # Unwrap inline code and drop inline divider runs / Markdown punctuation noise
    cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
    cleaned = re.sub(r"(?:-{2,}|={2,}|\*{2,}|_{2,})", " ", cleaned)
    cleaned = cleaned.replace("°C", " degrees").replace("%", " percent").replace("→", " ")
    cleaned = re.sub(r"[*_~#|>•]", " ", cleaned)
    cleaned = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u2B50\u2B55\u2705\u274C]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_speech_text(response_text: str) -> str:
    """
    Strips 'Interview phrasing tip:' or '[Interview Phrasing Tip]' lines and Markdown
    formatting from text so spoken TTS audio remains short, natural, and conversational (1-3 sentences).
    """
    return sanitize_for_speech(response_text)


_SPEECH_ABBREV_RE = re.compile(
    r"\b(?:e\.g|i\.e|dr|mr|mrs|ms|prof|vs|etc|sr|jr|st|no|approx)\.",
    re.IGNORECASE,
)


def _split_speech_sentences(text: str) -> List[str]:
    """Split cleaned text into natural spoken sentences without breaking decimals or abbreviations."""
    if not text:
        return []
    sentinel = "\x00"
    protected = _SPEECH_ABBREV_RE.sub(lambda m: m.group(0)[:-1] + sentinel, text)
    protected = re.sub(r"(\d)\.(\d)", rf"\1{sentinel}\2", protected)
    raw_parts = re.split(r"(?<=[.!?])\s+", protected)
    return [part.replace(sentinel, ".").strip() for part in raw_parts if part.strip()]


def format_for_speech(
    text: str,
    max_sentences: int = 2,
    max_chars: int = 240,
    full_speech: bool = False,
) -> str:
    """Format a reply strictly for spoken TTS output without altering UI/text replies.

    - Strips fenced code blocks (closed and unclosed), markdown images, raw URLs,
      HTML tags, coaching tips, horizontal rules, markdown tables, headings,
      bullet/numbered list markers, and inline markdown formatting (`**`, `` ` ``, etc.).
    - Caps spoken output to `max_sentences` (default 2) short natural sentences and
      `max_chars` (default 240) when `full_speech` is False.
    """
    if not text or not isinstance(text, str):
        return ""

    s = str(text)
    # Remove fenced code blocks completely (closed and unclosed trailing blocks)
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"```[\s\S]*$", " ", s)
    # Markdown images ![alt](url) -> alt, links [label](url) -> label, then drop raw/angle URLs
    s = re.sub(r"!\[([^\]]*)\]\([^)\s]+\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\(https?://[^)\s]+\)", r"\1", s)
    s = re.sub(r"<https?://[^>]+>", " ", s)
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"\bwww\.\S+", " ", s, flags=re.IGNORECASE)
    # Strip HTML tags
    s = re.sub(r"<[^>]+>", " ", s)

    lines: List[str] = []
    for raw_line in s.splitlines():
        line_clean = raw_line.strip()
        if not line_clean:
            continue
        # Remove coaching tips from spoken output
        norm_line = re.sub(r"^[*_#`\s]+", "", line_clean)
        if re.match(
            r"^(?:\[(?:Interview\s+Phrasing\s+Tip|English\s+Tip)\]|(?:Interview\s+(?:phrasing\s+)?tip|English\s+tip)\s*:)",
            norm_line,
            re.IGNORECASE,
        ):
            continue
        # Skip horizontal rules and ASCII box lines
        if re.match(r"^(?:[-*_=\u2500-\u257f]\s*){3,}$", line_clean):
            continue
        # Skip Markdown table separators and pipe-delimited rows
        if re.match(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*\|?)?$", line_clean):
            continue
        if line_clean.startswith("|") and line_clean.endswith("|"):
            continue
        # Strip leading blockquote markers
        line_clean = re.sub(r"^(?:>\s*)+", "", line_clean)
        is_heading = bool(re.match(r"^#{1,6}\s+", line_clean))
        is_bullet = bool(re.match(r"^(?:[-*+•‣▪▫◦–—]|\d+[.)])\s+", line_clean))
        line_clean = re.sub(r"^#{1,6}\s+", "", line_clean)
        line_clean = re.sub(r"^(?:[-*+•‣▪▫◦–—]|\d+[.)])\s+", "", line_clean)
        line_clean = line_clean.strip()
        if not line_clean:
            continue
        # Let headings and bullets end as clean spoken sentences instead of running together
        if (is_heading or is_bullet) and line_clean[-1] not in ".!?":
            line_clean = line_clean.rstrip(":;,") + "."
        lines.append(line_clean)

    cleaned = " ".join(lines).strip()
    # Unwrap inline code and inline bold/italic/strikethrough markers
    cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"__([^_]+)__", r"\1", cleaned)
    cleaned = re.sub(r"~~([^~]+)~~", r"\1", cleaned)
    cleaned = re.sub(r"(?<!\w)\*([^*]+)\*(?!\w)", r"\1", cleaned)
    cleaned = re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"\1", cleaned)
    # Remove remaining markdown/divider symbols and normalize spoken units
    cleaned = re.sub(r"(?:-{2,}|={2,}|\*{2,}|_{2,})", " ", cleaned)
    cleaned = cleaned.replace("°C", " degrees").replace("%", " percent").replace("→", " ")
    cleaned = re.sub(r"[*`~#|>•]", " ", cleaned)
    cleaned = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u2B50\u2B55\u2705\u274C]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([,.!?;:])", r"\1", cleaned)
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    cleaned = re.sub(r"([!?])\.", r"\1", cleaned)
    cleaned = re.sub(r"^[.,;:!?\-\s]+", "", cleaned).strip()

    if not cleaned:
        return ""

    if full_speech:
        return re.sub(r"\s*(?:the )?rest is on (?:the )?screen\.?", "", cleaned, flags=re.IGNORECASE).strip()

    parts = _split_speech_sentences(cleaned)
    cap_sentences = max(1, int(max_sentences))
    out = " ".join(parts[:cap_sentences]).strip()
    if max_chars and len(out) > max_chars:
        trimmed = out[:max_chars].rsplit(" ", 1)[0].rstrip(",;:- ")
        if not trimmed:
            trimmed = out[:max_chars].rstrip(",;:- ")
        out = trimmed if trimmed.endswith((".", "!", "?")) else trimmed + "."
    return out


def build_persona_instruction(mode: str = "friend", english_coach: bool = False, context: str = "") -> str:
    """
    Constructs the system prompt for Vega based on the active persona mode and English coach toggle.
    """
    mode_clean = (mode or "friend").strip().lower()

    if mode_clean == "pro" or mode_clean == "work":
        base = (
            "You are Vega, a Professional AI and engineering partner in Work/Pro Mode. "
            "Provide crisp, structured, technical DevOps, Cloud, and Career answers. "
            "Be precise, professional, and efficient. Focus on production best practices, architecture, and code. "
            "Keep technical answers rigorous, clean, and concise."
        )
    else:
        base = (
            "You are Vega, a warm, witty, supportive best friend and DevOps companion. "
            "Speak naturally in English, Telugu, or Tenglish depending on what the user speaks (e.g. friendly greetings like 'Baagunnava mama', 'Enti sangathulu', or encouraging words). "
            "Keep spoken and conversational replies short (1 to 2 crisp, natural sentences). "
            "Do NOT overuse or repeat 'bro' on every sentence; keep responses genuinely warm, grounded, crisp, and natural. "
            "Naturally reference the user's ongoing DevOps, Linux, Docker, Python, and Cloud goals and projects (never mention game development or legacy games)."
        )

    if english_coach:
        base += (
            "\n[ENGLISH COACH ACTIVE]: If the user's message had a grammar slip or could sound sharper and more impressive in a tech interview, "
            "append a single concise line at the very end of your response formatted exactly as:\n"
            "English tip: <sharp 1-line professional alternative> (or Interview phrasing tip: <alternative>)\n"
            "If their phrasing is already strong, do NOT add any tip."
        )

    if context:
        base += f"\nActive Memory Context: {context}"

    return base


async def _synthesize_edge_tts(text: str, voice_id: str) -> bytes:
    """Internal helper to call edge-tts asynchronously with IPv4 enforcement."""
    import socket
    import aiohttp
    import edge_tts  # Lazy import for headless Linux CI parity

    # Force IPv4 TCPConnector to avoid Windows IPv6 connection timeouts to Microsoft Bing edge TTS
    connector = aiohttp.TCPConnector(family=socket.AF_INET)
    try:
        communicate = edge_tts.Communicate(text, voice_id, connector=connector, connect_timeout=8)
        audio_buffer = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_buffer.write(chunk["data"])
        return audio_buffer.getvalue()
    finally:
        if not connector.closed:
            await connector.close()


async def _synthesize_edge_tts_with_retry(text: str, voice_id: str) -> bytes:
    """Bound each neural TTS attempt and retry one transient connection stall."""
    import aiohttp

    for attempt in range(2):
        try:
            return await asyncio.wait_for(_synthesize_edge_tts(text, voice_id), timeout=25)
        except (asyncio.TimeoutError, TimeoutError, OSError, aiohttp.ClientConnectionError):
            if attempt:
                raise
            await asyncio.sleep(0.35)
    return b""


def _synthesize_windows_sapi(text: str) -> bytes:
    """Render a short offline WAV through Windows SAPI and return its audio bytes."""
    import subprocess
    import tempfile

    if os.name != "nt":
        raise RuntimeError("Windows SAPI is unavailable on this platform.")

    fd, wav_path = tempfile.mkstemp(prefix="vega_voice_", suffix=".wav")
    os.close(fd)
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$s.SetOutputToWaveFile($env:VEGA_WAV_PATH);"
        "$s.Speak($env:VEGA_SAY);"
        "$s.SetOutputToNull();"
    )
    env = dict(os.environ, VEGA_SAY=text[:3000], VEGA_WAV_PATH=wav_path)
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            env=env, capture_output=True, timeout=35, creationflags=no_window,
        )
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(detail[0][:160] if detail else f"SAPI exited with code {result.returncode}.")
        with open(wav_path, "rb") as audio_file:
            audio = audio_file.read()
        if len(audio) <= 44 or not audio.startswith(b"RIFF") or audio[8:12] != b"WAVE":
            raise RuntimeError("Windows SAPI returned an invalid WAV file.")
        return audio
    finally:
        try:
            os.remove(wav_path)
        except OSError:
            pass


def synthesize_speech(
    text: str,
    voice_name: str = DEFAULT_VOICE_ID,
    persona_mode: str = "friend",
    language_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Synthesizes clean speech via edge-tts.
    Use Windows SAPI when explicitly selected or when the machine is offline. Browser speech
    is allowed only when offline SAPI itself cannot render audio.
    """
    clean_text = extract_speech_text(text)
    if not clean_text:
        return {"ok": False, "error": "Empty text for speech"}

    resolved_mode = str(language_mode or "auto").strip().lower()
    voice_id, spoken_text, lang_tag = resolve_tts_voice_and_text(
        clean_text, voice_name=voice_name, language_mode=resolved_mode,
    )
    # Defense in depth: a te-* neural voice must never receive pure Latin text.
    if str(voice_id).startswith("te-") and not TELUGU_SCRIPT_RE.search(spoken_text) and not TELUGU_SCRIPT_RE.search(clean_text):
        voice_id = DEFAULT_VOICE_ID

    # Hermetic CI Mode / Offline Check
    if os.environ.get("VEGA_CI_MODE") == "1":
        return {
            "ok": True,
            "fallback": True,
            "offline_voice": True,
            "browser_fallback_allowed": True,
            "use_browser_tts": True,
            "text": clean_text,
            "spoken_text": spoken_text,
            "voice": voice_id,
            "lang": lang_tag,
            "notice": "CI Mode hermetic speech fallback.",
        }

    def network_available(force=False):
        try:
            from llm.engine import check_internet_connectivity
            return bool(check_internet_connectivity(force=force))
        except Exception:
            return True

    online = network_available()

    def sapi_audio():
        audio = _synthesize_windows_sapi(clean_text)
        return {
            "ok": True,
            "audio_base64": base64.b64encode(audio).decode("ascii"),
            "format": "audio/wav",
            "voice": "Windows SAPI",
            "sapi": True,
            "offline_voice": True,
            "text": clean_text,
            "lang": lang_tag,
            "use_browser_tts": False,
        }

    def offline_fallback(notice):
        try:
            return sapi_audio()
        except Exception as exc:
            logger.warning("Windows SAPI fallback failed (%s)", type(exc).__name__)
            return {"ok": False, "offline_voice": True, "browser_fallback_allowed": True,
                    "use_browser_tts": True, "text": clean_text, "voice": voice_id,
                    "lang": lang_tag, "error": notice, "notice": notice}

    if voice_id == WINDOWS_SAPI_VOICE_ID:
        try:
            return sapi_audio()
        except Exception as exc:
            logger.warning("Windows SAPI synthesis failed (%s)", type(exc).__name__)
            offline = not network_available(force=True)
            return {"ok": False, "offline_voice": offline, "browser_fallback_allowed": offline,
                    "use_browser_tts": False, "text": clean_text, "voice": voice_id,
                    "lang": lang_tag, "error": "Windows SAPI could not render audio."}

    if not online:
        return offline_fallback("No network connection. Using Offline Voice.")

    try:
        # Attempt Edge-TTS synthesis in a separate event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            audio_bytes = loop.run_until_complete(_synthesize_edge_tts_with_retry(spoken_text, voice_id))
        finally:
            try:
                loop.close()
            except Exception:
                pass
            asyncio.set_event_loop(None)

        if audio_bytes and len(audio_bytes) > 200:
            audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
            return {
                "ok": True,
                "audio_base64": audio_b64,
                "format": "audio/mp3",
                "voice": voice_id,
                "text": clean_text,
                "spoken_text": spoken_text,
                "use_browser_tts": False,
            }
        else:
            raise ValueError("Edge-TTS returned empty audio stream.")
    except Exception as exc:
        logger.warning("Edge-TTS synthesis failed for %s (%s)", voice_id, type(exc).__name__)
        notice = sanitize_tts_notice(str(exc))
        try:
            from llm.engine import check_internet_connectivity
            offline = not check_internet_connectivity(force=True)
        except Exception:
            offline = False
        if offline:
            return offline_fallback("No network connection. Using Offline Voice.")
        return {"ok": False, "offline_voice": False, "browser_fallback_allowed": False, "use_browser_tts": False,
                "text": clean_text, "voice": voice_id, "lang": lang_tag,
                "error": notice, "notice": notice}


def sanitize_tts_notice(error: str) -> str:
    """Return a concise UI-safe fallback notice without exposing Edge-TTS request URLs."""
    err_str = str(error or "")
    match = re.search(
        r"\bHTTP(?:\s+Error)?\s*[:=]?\s*(\d{3})\b|\b(\d{3})\s+(?:Client|Server)\s+Error\b",
        err_str,
        re.IGNORECASE,
    )
    status_code = next((code for code in match.groups() if code), None) if match else None
    if status_code == "403" or "403" in err_str:
        return "Edge-TTS unavailable (HTTP 403 — please verify Windows system date & time sync)."
    if status_code:
        return f"Edge-TTS unavailable (HTTP {status_code})."
    return "Edge-TTS unavailable."


def _audio_quality(audio_bytes: bytes) -> Tuple[float, float]:
    """Return duration and normalized RMS for a short uploaded audio clip."""
    import av
    import numpy as np

    sample_count = 0
    rate = 0
    energy = 0.0
    with av.open(io.BytesIO(audio_bytes)) as container:
        stream = next((item for item in container.streams if item.type == "audio"), None)
        if stream is None:
            return 0.0, 0.0
        for frame in container.decode(stream):
            rate = int(getattr(frame, "sample_rate", 0) or getattr(stream, "rate", 0) or rate or 48000)
            samples = frame.to_ndarray()
            if np.issubdtype(samples.dtype, np.integer):
                limits = np.iinfo(samples.dtype)
                values = samples.astype(np.float64) / (max(abs(limits.min), limits.max) + 1.0)
            else:
                values = samples.astype(np.float64)
            energy += float(np.square(values).sum())
            sample_count += int(values.size)
    channels = max(1, int(getattr(stream, "channels", 1) or 1))
    duration = (sample_count / channels) / rate if rate else 0.0
    rms = (energy / sample_count) ** 0.5 if sample_count else 0.0
    return duration, rms


def transcribe_audio_groq(
    audio_bytes: bytes,
    filename: str = "audio.webm",
    language: str = "auto",
    prompt: Optional[str] = None,
    prefer_v3: bool = False,
) -> Dict[str, Any]:
    """
    Transcribes microphone audio via Groq Whisper (whisper-large-v3-turbo),
    supporting automatic English/Telugu detection and domain hotword prompting.
    Gracefully falls back to browser SpeechRecognition if offline, unconfigured, or failing.
    """
    # Hermetic CI Mode
    if os.environ.get("VEGA_CI_MODE") == "1":
        return {
            "ok": True,
            "text": "CI Mock: Explain my Kubernetes deployment",
            "language": "en",
            "provider": "groq_whisper_ci_mock",
        }

    if not audio_bytes or len(audio_bytes) < 100:
        return {"ok": False, "fallback_to_browser": True, "error": "Empty audio payload"}

    try:
        duration, rms = _audio_quality(audio_bytes)
    except Exception as exc:
        return {"ok": False, "hallucination_filtered": True,
                "error": f"Audio decode failed ({type(exc).__name__})."}
    if duration < 0.35:
        return {"ok": False, "hallucination_filtered": True, "error": "Audio clip was too short to contain speech."}
    if rms < 0.0025:
        return {"ok": False, "hallucination_filtered": True, "error": "Audio clip was silent or too quiet."}

    try:
        from llm.engine import is_offline_or_low_data
        restricted, net_mode = is_offline_or_low_data()
        if restricted:
            return {
                "ok": False,
                "fallback_to_browser": True,
                "error": f"Groq Whisper unavailable in {net_mode}. Using browser SpeechRecognition.",
            }
    except Exception:
        pass

    groq_api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not groq_api_key:
        return {
            "ok": False,
            "fallback_to_browser": True,
            "error": "GROQ_API_KEY not configured. Falling back to browser SpeechRecognition.",
        }

    try:
        import httpx
        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        headers = {"Authorization": f"Bearer {groq_api_key}"}

        ext = os.path.splitext(filename or "")[1].lower()
        mime_type = {
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".ogg": "audio/ogg",
            ".m4a": "audio/mp4",
        }.get(ext, "audio/webm")
        files = {"file": (filename, audio_bytes, mime_type)}

        lang_norm = str(language or "auto").strip().lower()
        data = {
            "response_format": "verbose_json" if lang_norm == "auto" else "json",
            "temperature": "0.0",
        }
        hint_prompt = str(
            prompt or "Hey Vega, ela unnav, em chestunnav, volume penchu, volume tagginchu, "
                      "song pause chey, em song idhi, screen lo em undi, oka help kavali, cheppu. "
                      "Brave, Chrome, YouTube, Gmail, VS Code, Vega IDE, WhatsApp, Lab Log, "
                      "Kubernetes, Docker, Python. open chey, open chesi, play chey, oka Telugu song, pampandi."
        ).strip()
        if hint_prompt:
            data["prompt"] = hint_prompt[:440]
        if lang_norm in ("te", "telugu"):
            data["language"] = "te"
        elif lang_norm in ("en", "english", "en-in", "en-us"):
            data["language"] = "en"

        if prefer_v3 or lang_norm in ("te", "telugu"):
            models = ("whisper-large-v3", "whisper-large-v3-turbo")
        else:
            models = ("whisper-large-v3-turbo", "whisper-large-v3")
        timeout = httpx.Timeout(10.0, connect=4.0)
        last_error = "Groq Whisper did not return a response."
        retry_attempted = False
        with httpx.Client(timeout=timeout) as client:
            for index, model_id in enumerate(models):
                data["model"] = model_id
                try:
                    resp = client.post(url, headers=headers, files=files, data=data)
                except httpx.TimeoutException:
                    last_error = f"Groq Whisper timed out on {model_id}."
                    if index == 0:
                        continue
                    break
                except httpx.HTTPError as exc:
                    last_error = f"Groq Whisper connection error ({type(exc).__name__})."
                    break

                if resp.status_code == 200:
                    result = resp.json()
                    text = (result.get("text") or "").strip()
                    detected_language = str(result.get("language") or "").strip().lower()
                    language_base = detected_language.split("-", 1)[0]
                    is_supported_language = language_base in ("en", "te", "english", "telugu")
                    has_telugu_script = bool(TELUGU_SCRIPT_RE.search(text))
                    short_text = len(text) <= 80 and len(text.split()) <= 8
                    has_european_diacritics = bool(re.search(r"[áéíóúðþöü]", text, re.IGNORECASE))
                    unsupported_detected_language = bool(detected_language) and not is_supported_language
                    if lang_norm == "auto" and not retry_attempted and not has_telugu_script and (
                        unsupported_detected_language or (short_text and has_european_diacritics)
                    ):
                        retry_attempted = True
                        retry_data = dict(data, language="en", response_format="verbose_json")
                        try:
                            retry_resp = client.post(url, headers=headers, files=files, data=retry_data)
                        except httpx.TimeoutException:
                            last_error = f"Groq Whisper English retry timed out on {model_id}."
                            continue
                        except httpx.HTTPError as exc:
                            last_error = f"Groq Whisper English retry connection error ({type(exc).__name__})."
                            continue
                        if retry_resp.status_code != 200:
                            last_error = f"Groq Whisper English retry HTTP {retry_resp.status_code} on {model_id}."
                            continue
                        result = retry_resp.json()
                        text = (result.get("text") or "").strip()
                    raw_segments = result.get("segments")
                    if isinstance(raw_segments, list) and raw_segments:
                        def _segment_is_suspect(seg: Any) -> bool:
                            if not isinstance(seg, dict):
                                return False
                            nsp = float(seg.get("no_speech_prob", 0) or 0)
                            alp = float(seg.get("avg_logprob", 0) or 0)
                            cr = float(seg.get("compression_ratio", 0) or 0)
                            return nsp > 0.60 or alp < -1.1 or cr > 2.4

                        if all(_segment_is_suspect(seg) for seg in raw_segments):
                            return {
                                "ok": False,
                                "hallucination_filtered": True,
                                "error": "Low-confidence or looping STT segment filtered.",
                            }
                    if is_silence_hallucination(text):
                        return {
                            "ok": False,
                            "hallucination_filtered": True,
                            "error": f"Silence/script hallucination filtered ('{text[:30]}').",
                        }
                    if is_self_echo(text):
                        return {
                            "ok": False,
                            "self_echo_filtered": True,
                            "error": "Self-echo filtered.",
                        }
                    return {
                        "ok": True,
                        "text": text,
                        "language": result.get("language", "auto"),
                        "provider": "groq_whisper",
                        "model": model_id,
                    }

                last_error = f"Groq Whisper HTTP {resp.status_code} on {model_id}."
                if index == 0 and resp.status_code in (404, 429, 502, 503, 504):
                    continue
                break
        return {"ok": False, "fallback_to_browser": True, "error": last_error}
    except Exception as exc:
        return {
            "ok": False,
            "fallback_to_browser": True,
            "error": f"Groq Whisper connection error: {exc}",
        }

"""
voice/stt_normalizer.py - Small, easily editable pre-LLM STT typo normalization table.

Runs on transcribed microphone / voice text before intent routing so common
Whisper / Indian-English recognition mistakes map cleanly to the intended names
and developer tools without mutating untouched words or Telugu Unicode script.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# Edit this dictionary directly to add or tweak common voice-recognition typos.
# Keys are matched case-insensitively on alphanumeric word boundaries, longest-first.
STT_CORRECTIONS: Dict[str, str] = {
    # --- Vega & Vega IDE ---
    "hey we go": "Hey Vega",
    "hey mega": "Hey Vega",
    "hi mega": "Hi Vega",
    "vega idea": "Vega IDE",
    "vega i d e": "Vega IDE",
    "vega id": "Vega IDE",
    "vaga ide": "Vega IDE",
    "wega ide": "Vega IDE",
    "wega": "Vega",
    "veega": "Vega",
    "vaiga": "Vega",
    "vayga": "Vega",
    "vaga": "Vega",
    "weiga": "Vega",
    "vegah": "Vega",
    "veiga": "Vega",
    "bega": "Vega",
    "rekha": "Vega",
    "reka": "Vega",
    "rayka": "Vega",
    "raika": "Vega",
    "reikha": "Vega",
    "sega": "Vega",
    # --- Hemanth ---
    "hey manth": "Hemanth",
    "haymanth": "Hemanth",
    "heymanth": "Hemanth",
    "hemant": "Hemanth",
    "heman": "Hemanth",
    "hemonth": "Hemanth",
    "hemath": "Hemanth",
    "himant": "Hemanth",
    "himanth": "Hemanth",
    "hamanth": "Hemanth",
    # --- VS Code ---
    "visual studio court": "VS Code",
    "we is code": "VS Code",
    "v.s. code": "VS Code",
    "v s code": "VS Code",
    "b s code": "VS Code",
    "vs court": "VS Code",
    "vs cody": "VS Code",
    "vs coat": "VS Code",
    "bs code": "VS Code",
    "vscode": "VS Code",
    # --- Brave ---
    "bravo browser": "Brave browser",
    "braid browser": "Brave browser",
    "brave browse": "Brave browser",
    "brev": "Brave",
    "breve": "Brave",
    "brav": "Brave",
    # --- PowerShell ---
    "power shell": "PowerShell",
    "power cell": "PowerShell",
    "power shall": "PowerShell",
    "power sell": "PowerShell",
    "powershel": "PowerShell",
    "par shell": "PowerShell",
    # --- Ollama ---
    "oh llama": "Ollama",
    "o llama": "Ollama",
    "o'llama": "Ollama",
    "olama": "Ollama",
    "ollamma": "Ollama",
    "allama": "Ollama",
    "ulama": "Ollama",
    # --- Other common dev / desktop apps ---
    "what's app": "WhatsApp",
    "watts app": "WhatsApp",
    "watsapp": "WhatsApp",
    "you tube": "YouTube",
    "utube": "YouTube",
    "git hub": "GitHub",
    "get hub": "GitHub",
    "note pad": "Notepad",
    "virtual box": "VirtualBox",
    "chad gpt": "ChatGPT",
    "chat gpt": "ChatGPT",
    "kuber netes": "Kubernetes",
    "lab lock": "Lab Log",
    "lag log": "Lab Log",
    "lap log": "Lab Log",
}

_COMPILED_DEFAULT: Optional[Tuple[re.Pattern, Dict[str, str]]] = None


def _compile_table(mapping: Dict[str, str]) -> Tuple[re.Pattern, Dict[str, str]]:
    lower_map = {k.strip().lower(): v for k, v in mapping.items() if k and k.strip()}
    keys = sorted(lower_map.keys(), key=len, reverse=True)
    if not keys:
        return re.compile(r"(?!)"), lower_map
    pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(k) for k in keys) + r")(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    return pattern, lower_map


def _get_default_compiled() -> Tuple[re.Pattern, Dict[str, str]]:
    global _COMPILED_DEFAULT
    if _COMPILED_DEFAULT is None:
        _COMPILED_DEFAULT = _compile_table(STT_CORRECTIONS)
    return _COMPILED_DEFAULT


def normalize_stt_with_changes(
    text: str,
    extra_map: Optional[Dict[str, str]] = None,
) -> Tuple[str, List[Tuple[str, str]]]:
    """Apply STT typo corrections in a single longest-match-first pass.

    Returns ``(normalized_text, changes)`` where each change is ``(matched_raw, replacement)``.
    """
    if not text or not isinstance(text, str):
        return text if isinstance(text, str) else "", []

    if extra_map:
        merged = dict(STT_CORRECTIONS)
        merged.update(extra_map)
        pattern, lower_map = _compile_table(merged)
    else:
        pattern, lower_map = _get_default_compiled()

    changes: List[Tuple[str, str]] = []

    def _replace(match: re.Match) -> str:
        raw = match.group(0)
        replacement = lower_map.get(raw.lower(), raw)
        if replacement != raw:
            changes.append((raw, replacement))
        return replacement

    normalized = pattern.sub(_replace, text)
    return normalized, changes


def normalize_stt_text(
    text: str,
    extra_map: Optional[Dict[str, str]] = None,
) -> str:
    """Return transcribed text with common voice-recognition typos normalized."""
    normalized, _ = normalize_stt_with_changes(text, extra_map=extra_map)
    return normalized

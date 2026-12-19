"""Vega's safe IDE control layer for VS Code, Vega-IDE, and Antigravity (Phase 8).

Zero shell invocation, explicit uninstaller filtering, allowlisted workspace dev
commands, and lazy ``pywinauto`` UIA focus/prompt handoff with floating pill
TopMost re-assertion.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("vega.ide")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

IDE_LABELS = {
    "vscode": "VS Code",
    "vega-ide": "Vega-IDE",
    "antigravity": "Antigravity",
}

IDE_WINDOW_HINTS = {
    "vscode": ("visual studio code", "code.exe", "vs code"),
    "vega-ide": ("vega ide", "vega-ide", "vega.exe"),
    "antigravity": ("antigravity", "antigravity ide", "antigravity.exe", "antigravity-ide.exe"),
}

ALLOWLISTED_DEV_COMMANDS: Dict[str, List[str]] = {
    "git_status": ["git", "status", "--short"],
    "git_diff": ["git", "diff", "--stat"],
    "git_log": ["git", "log", "-5", "--oneline"],
    "run_tests": [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py", "-q"],
}

_SKIP_SCAN_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "continue", "continue_bak", ".exvisit"}


def _receipt(ok: bool, message: str, executed: Optional[bool] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": bool(ok),
        "executed": bool(ok) if executed is None else bool(executed),
        "message": message,
        "detail": extra.pop("detail", message),
    }
    out.update(extra)
    return out


def _reassert_pill() -> None:
    try:
        import vega_system
        vega_system.reassert_pill_topmost()
    except Exception:
        pass


def is_uninstaller_path(path: str) -> bool:
    """True for uninstallers, updaters, backups, or test stub executables."""
    base = os.path.basename(str(path or "")).lower()
    if not base:
        return True
    if any(tok in base for tok in ("uninstall", "unins000", "uninst", "inno_updater")):
        return True
    if base.startswith(("old_", "test_", "new_")):
        return True
    return False


def normalize_ide_key(name: str) -> Optional[str]:
    low = re.sub(r"[-_\s]+", " ", str(name or "").strip().lower()).strip()
    if low in ("vscode", "vs code", "visual studio code", "code"):
        return "vscode"
    if low in ("vega ide", "vegaide"):
        return "vega-ide"
    if low in ("antigravity", "antigravity ide", "anti gravity"):
        return "antigravity"
    return None


def _pick_valid(candidates: List[str]) -> Optional[str]:
    for cand in candidates:
        if not cand:
            continue
        if is_uninstaller_path(cand):
            continue
        if os.path.isfile(cand):
            return cand
    return None


def discover_ide(ide_key: str) -> Optional[str]:
    """Deterministically discover an installed IDE executable, skipping uninstallers."""
    key = normalize_ide_key(ide_key)
    if not key:
        return None
    localappdata = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", "")
    parent_dir = os.path.dirname(BASE_DIR)

    if key == "vscode":
        candidates = [shutil.which("code") or ""]
        if localappdata:
            candidates.extend([
                os.path.join(localappdata, "Programs", "Microsoft VS Code", "bin", "code.cmd"),
                os.path.join(localappdata, "Programs", "Microsoft VS Code", "Code.exe"),
            ])
        if program_files:
            candidates.extend([
                os.path.join(program_files, "Microsoft VS Code", "bin", "code.cmd"),
                os.path.join(program_files, "Microsoft VS Code", "Code.exe"),
            ])
        return _pick_valid(candidates)

    if key == "vega-ide":
        env_exe = os.environ.get("VEGA_IDE_EXE", "").strip()
        roots = []
        env_ide_dir = os.environ.get("VEGA_IDE_DIR", "").strip()
        if env_ide_dir:
            roots.append(env_ide_dir)
        sibling = os.path.join(parent_dir, "Vega-IDE-Build")
        if sibling.lower() not in {r.lower() for r in roots}:
            roots.append(sibling)

        candidates = [env_exe] if env_exe else []
        for root in roots:
            candidates.extend([
                os.path.join(root, "vscode-win32-x64", "vega.exe"),
                os.path.join(root, "Vega-IDE.exe"),
                os.path.join(root, "vscode-win32-x64", "Vega-IDE.exe"),
                os.path.join(root, "vscode-win32-x64", "Code.exe"),
                os.path.join(root, "vscode-win32-x64", "bin", "vega.cmd"),
                os.path.join(root, "vscode-win32-x64", "bin", "code.cmd"),
                os.path.join(root, "vscode", "scripts", "code.bat"),
                os.path.join(root, "scripts", "code.bat"),
            ])
        found = _pick_valid(candidates)
        if found:
            return found

        for root in roots:
            if not os.path.isdir(root):
                continue
            base_depth = root.rstrip("\\/").count(os.sep)
            for dirpath, dirs, files in os.walk(root):
                depth = dirpath.count(os.sep) - base_depth
                dirs[:] = [] if depth >= 2 else [d for d in dirs if d.lower() not in _SKIP_SCAN_DIRS]
                for fname in sorted(files):
                    if not fname.lower().endswith(".exe"):
                        continue
                    full = os.path.join(dirpath, fname)
                    if not is_uninstaller_path(full):
                        return full
        return None

    if key == "antigravity":
        # Exact priority order: Antigravity IDE.exe -> Antigravity.exe -> PATH
        candidates = []
        if localappdata:
            candidates.extend([
                os.path.join(localappdata, "Programs", "Antigravity IDE", "Antigravity IDE.exe"),
                os.path.join(localappdata, "Programs", "antigravity", "Antigravity.exe"),
            ])
        which_ag = shutil.which("antigravity")
        if which_ag:
            candidates.append(which_ag)
        return _pick_valid(candidates)

    return None


def discover_all_ides() -> Dict[str, Optional[str]]:
    return {key: discover_ide(key) for key in ("vscode", "vega-ide", "antigravity")}


def known_projects() -> Dict[str, str]:
    parent_dir = os.path.dirname(BASE_DIR)
    workspace_root = os.environ.get("VEGA_WORKSPACE_ROOT", "").strip() or parent_dir
    env_ide_dir = os.environ.get("VEGA_IDE_DIR", "").strip()
    vega_ide_build = env_ide_dir or os.path.join(workspace_root, "Vega-IDE-Build")
    if not os.path.isdir(vega_ide_build):
        sibling = os.path.join(parent_dir, "Vega-IDE-Build")
        if os.path.isdir(sibling):
            vega_ide_build = sibling
    return {
        "mybot": BASE_DIR,
        "vega": BASE_DIR,
        "vega-ide": vega_ide_build,
        "vega ide": vega_ide_build,
        "vega-ide-build": vega_ide_build,
        "workspace": workspace_root,
    }


def resolve_project_or_file(target: str) -> Optional[str]:
    """Resolve a known project alias, explicit path, repo-relative file, or user file match."""
    import vega_files

    raw = str(target or "").strip().strip("\"'“”")
    if not raw:
        return None
    if vega_files.is_path_blocked(raw):
        return None

    projects = known_projects()
    low = raw.lower()
    if low in projects:
        candidate = projects[low]
        return candidate if (os.path.exists(candidate) and not vega_files.is_path_blocked(candidate)) else None

    expanded = os.path.expanduser(os.path.expandvars(raw))
    if os.path.isabs(expanded):
        abs_p = os.path.abspath(expanded)
        if vega_files.is_path_blocked(abs_p):
            return None
        return abs_p if os.path.exists(abs_p) else None

    # Repo-relative check inside mybot and Vega-IDE-Build
    for base in (BASE_DIR, projects.get("vega-ide", "")):
        if not base:
            continue
        rel = os.path.abspath(os.path.join(base, raw))
        if os.path.exists(rel) and not vega_files.is_path_blocked(rel):
            return rel

    # Fallback bounded search inside user roots
    hits = vega_files.search_user_files(raw, limit=1, max_depth=4, timeout=2.0)
    if hits and not vega_files.is_path_blocked(hits[0]):
        return hits[0]
    return None


def open_in_ide(
    ide_key: str,
    target: Optional[str] = None,
    line: Optional[int] = None,
) -> Dict[str, Any]:
    """Launch VS Code, Vega-IDE, or Antigravity with optional project/file and --goto line."""
    import vega_files

    key = normalize_ide_key(ide_key)
    if not key:
        return _receipt(False, f"I don't recognize '{ide_key}' as a supported IDE (VS Code, Vega-IDE, or Antigravity).")
    label = IDE_LABELS[key]
    exe = discover_ide(key)
    if not exe:
        return _receipt(False, f"I couldn't find {label} installed on this PC.", ide=key, status="missing_ide")

    cmd = [exe]
    resolved_target = None
    safe_line: Optional[int] = None
    if target:
        raw_target = str(target).strip().strip("\"'“”")
        if vega_files.is_path_blocked(raw_target):
            return _receipt(
                False,
                "I won't open that path in the IDE because it's inside a protected or secret location.",
                ide=key,
                status="blocked",
            )
        resolved_target = resolve_project_or_file(raw_target)
        if not resolved_target:
            return _receipt(
                False,
                f"I couldn't find '{raw_target}' to open in {label}.",
                ide=key,
                status="missing_target",
            )
        if line is not None:
            try:
                parsed_line = int(line)
                if parsed_line > 0:
                    safe_line = parsed_line
            except (TypeError, ValueError):
                safe_line = None
        if safe_line:
            cmd.extend(["--goto", f"{resolved_target}:{safe_line}"])
        else:
            cmd.append(resolved_target)

    try:
        subprocess.Popen(cmd, shell=False, creationflags=NO_WINDOW)
    except OSError as exc:
        return _receipt(False, f"I couldn't launch {label}: {exc}", ide=key, executable=exe, status="error")

    _reassert_pill()
    if resolved_target and safe_line:
        msg = f"Opened {os.path.basename(resolved_target)} at line {safe_line} in {label}."
    elif resolved_target:
        msg = f"Opened {os.path.basename(resolved_target) or resolved_target} in {label}."
    else:
        msg = f"Opening {label}."
    return _receipt(
        True,
        msg,
        ide=key,
        executable=exe,
        args=cmd,
        target=resolved_target,
        line=safe_line,
    )


def run_workspace_dev_command(
    action: str,
    project: str = "mybot",
    timeout: int = 60,
) -> Dict[str, Any]:
    """Run strictly allowlisted dev commands via subprocess.run(..., shell=False)."""
    import vega_files
    import vega_system

    act = str(action or "").strip().lower()
    if act not in ALLOWLISTED_DEV_COMMANDS:
        return _receipt(
            False,
            f"'{act}' isn't in the safe workspace command allowlist.",
            status="blocked",
            action=act,
        )
    cwd = resolve_project_or_file(project)
    if not cwd or not os.path.isdir(cwd):
        return _receipt(False, f"I couldn't find project folder '{project}'.", status="missing_project", action=act)
    if vega_files.is_path_blocked(cwd):
        return _receipt(False, "I won't run commands inside a protected directory.", status="blocked", action=act)

    argv = list(ALLOWLISTED_DEV_COMMANDS[act])
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return _receipt(False, f"'{act}' in {os.path.basename(cwd)} timed out after {timeout}s.",
                        status="timeout", action=act, cwd=cwd)
    except OSError as exc:
        return _receipt(False, f"I couldn't run '{act}': {exc}", status="error", action=act, cwd=cwd)

    combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    safe_out = vega_system.redact_secrets(combined)[:3000]
    ok = proc.returncode == 0
    proj_name = os.path.basename(cwd.rstrip("\\/")) or cwd
    if not safe_out:
        summary = f"Ran {act.replace('_', ' ')} in {proj_name} (clean output, exit {proc.returncode})."
    else:
        summary = f"{act.replace('_', ' ').title()} in {proj_name} (exit {proc.returncode}):\n{safe_out}"
    return _receipt(
        ok,
        summary,
        executed=True,
        action=act,
        cwd=cwd,
        returncode=proc.returncode,
        output=safe_out,
    )


def _focus_ide_via_pywinauto(ide_key: str) -> Dict[str, Any]:
    """Focus an open IDE window via lazy-imported pywinauto UIA, falling back to Win32."""
    key = normalize_ide_key(ide_key) or ide_key
    label = IDE_LABELS.get(key, str(ide_key))
    hints = IDE_WINDOW_HINTS.get(key, (str(ide_key).lower(),))

    try:
        from pywinauto import Desktop
        desktop = Desktop(backend="uia")
        for win in desktop.windows():
            title = str(win.window_text() or "").strip()
            low_title = title.lower()
            if not low_title or "vega pill" in low_title:
                continue
            if any(hint in low_title for hint in hints):
                win.set_focus()
                _reassert_pill()
                return _receipt(True, f"Focused {label} ({title[:60]}).", ide=key, backend="pywinauto")
    except Exception as exc:
        logger.debug("pywinauto IDE focus fallback triggered: %s", exc)

    try:
        import vega_system
        res = vega_system.switch_to_window(label)
        _reassert_pill()
        if res.get("ok"):
            return _receipt(True, res.get("message", f"Focused {label}."), ide=key, backend="win32")
        return _receipt(False, res.get("message", f"I couldn't find an open {label} window."), ide=key, backend="win32")
    except Exception as exc:
        _reassert_pill()
        return _receipt(False, f"I couldn't focus {label}: {exc}", ide=key, backend="none")


def focus_ide(ide_key: str) -> Dict[str, Any]:
    res = _focus_ide_via_pywinauto(ide_key)
    _reassert_pill()
    return res


def handoff_prompt_to_ide(ide_key: str, prompt: str, paste: bool = False) -> Dict[str, Any]:
    """Copy a prompt to clipboard, focus/open the IDE, optionally paste it, and keep pill TopMost."""
    import vega_system

    key = normalize_ide_key(ide_key)
    if not key:
        return _receipt(False, f"I don't recognize '{ide_key}' as a supported IDE.")
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        return _receipt(False, f"Tell me what prompt you'd like to send to {IDE_LABELS[key]}.")
    label = IDE_LABELS[key]

    copied_receipt = vega_system.copy_to_clipboard(clean_prompt)
    copied = bool(copied_receipt.get("ok"))

    focused = focus_ide(key)
    opened_fresh = False
    if not focused.get("ok"):
        opened = open_in_ide(key)
        opened_fresh = bool(opened.get("ok"))
        if opened_fresh:
            time.sleep(0.2)
            focused = focus_ide(key)

    pasted = False
    if paste and focused.get("ok"):
        try:
            from pywinauto import keyboard as pwa_keyboard
            pwa_keyboard.send_keys("^v")
            pasted = True
        except Exception as exc:
            logger.debug("Optional IDE paste skipped: %s", exc)

    _reassert_pill()
    ok = copied or focused.get("ok") or opened_fresh
    if pasted:
        msg = f"Brought {label} to the front and pasted your prompt — hit Enter when you're ready."
    elif copied and (focused.get("ok") or opened_fresh):
        msg = f"Brought {label} to the front and copied your prompt to the clipboard — press Ctrl+V in its chat box."
    elif copied:
        msg = f"Copied your prompt to the clipboard, though I couldn't focus {label} automatically."
    else:
        msg = f"I couldn't copy the prompt or focus {label}."
    return _receipt(
        ok,
        msg,
        executed=ok,
        ide=key,
        copied=copied,
        focused=bool(focused.get("ok")),
        opened=opened_fresh,
        pasted=pasted,
    )


# --------------------------------------------------------------------------- phrase parser
_IDE_NAMES_RE = r"(?:vs\s*code|vscode|visual\s+studio\s+code|vega[-\s]?ide|vegaide|antigravity(?:\s+ide)?)"


def parse_ide_command(t: str, raw: str = "") -> Optional[Dict[str, Any]]:
    """Parse English & Tenglish IDE launch, file/line, dev command, and prompt handoff phrases."""
    orig = re.sub(r"\s+", " ", str(raw if raw else t or "").strip()).strip()
    low = orig.lower()
    if not orig:
        return None

    # Prompt handoff: "ask antigravity to ...", "send this prompt to vs code: ..."
    m = re.match(
        r"^(?:ask|tell)\s+(" + _IDE_NAMES_RE + r")\s+to\s+(.+)$",
        orig, re.I,
    ) or re.match(
        r"^send\s+(?:this\s+)?prompt\s+to\s+(" + _IDE_NAMES_RE + r")\s*[:,-]?\s*(.+)$",
        orig, re.I,
    )
    if m:
        ide_key = normalize_ide_key(m.group(1))
        prompt = m.group(2).strip()
        if ide_key and prompt:
            return {"kind": "handoff", "ide": ide_key, "prompt": prompt}

    # Dev commands: "check git status in mybot", "show git diff in vega-ide", "run tests in mybot"
    m = re.match(
        r"^(?:check\s+|show\s+|run\s+)?(git\s+status|git\s+diff|git\s+log|tests?|unit\s+tests?)"
        r"(?:\s+(?:in|for|on)\s+([a-z0-9_.\\/: -]+?))?[?!.]*$",
        orig, re.I,
    )
    if m:
        cmd_raw = re.sub(r"\s+", " ", m.group(1).strip().lower())
        action_map = {
            "git status": "git_status",
            "git diff": "git_diff",
            "git log": "git_log",
            "test": "run_tests",
            "tests": "run_tests",
            "unit test": "run_tests",
            "unit tests": "run_tests",
        }
        action = action_map.get(cmd_raw)
        project = (m.group(2) or "mybot").strip()
        if action and (m.group(2) or action == "run_tests"):
            return {"kind": "dev_cmd", "action": action, "project": project}

    m = re.match(r"^([a-z0-9_-]+)\s+lo\s+git\s+(status|diff|log)\s*(?:chudu|cheppu|chupinchu)?[?!.]*$", low)
    if m:
        return {"kind": "dev_cmd", "action": f"git_{m.group(2)}", "project": m.group(1).strip()}

    # Open target / file / line in IDE: "open vega_system.py line 120 in antigravity"
    m = re.match(
        r"^(?:open|launch)\s+(.+?)\s+(?:at\s+|on\s+)?line\s+(\d+)\s+(?:in|with|using)\s+(" + _IDE_NAMES_RE + r")[.!]?$",
        orig, re.I,
    )
    if m:
        ide_key = normalize_ide_key(m.group(3))
        if ide_key:
            return {"kind": "open", "ide": ide_key, "target": m.group(1).strip(), "line": int(m.group(2))}

    m = re.match(
        r"^(?:open|launch)\s+(.+?)\s+(?:in|with|using)\s+(" + _IDE_NAMES_RE + r")[.!]?$",
        orig, re.I,
    )
    if m:
        ide_key = normalize_ide_key(m.group(2))
        target = m.group(1).strip()
        line = None
        colon = re.match(r"^(.+?):(\d+)$", target)
        if colon and not re.fullmatch(r"[a-zA-Z]", colon.group(1)):
            target, line = colon.group(1).strip(), int(colon.group(2))
        if ide_key and target:
            return {"kind": "open", "ide": ide_key, "target": target, "line": line}

    # Tenglish: "mybot ni vs code lo open chey"
    m = re.match(
        r"^(.+?)\s+(?:ni|nu)?\s*(" + _IDE_NAMES_RE + r")\s+lo\s+open(?:\s+(?:chey|cheyyi|cheyu|cheyandi))?[.!]?$",
        orig, re.I,
    )
    if m:
        ide_key = normalize_ide_key(m.group(2))
        target = m.group(1).strip()
        if ide_key and target:
            return {"kind": "open", "ide": ide_key, "target": target, "line": None}

    # Plain "open vega ide" / "open antigravity" stays routed via open_thing() -> resolve_app_executable()
    return None

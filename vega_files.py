"""Vega's full safe user-space file access layer (Phase 8).

Expands file browsing/search/reading/creation/organization across user space
(``C:\\Users\\<user>``, configured workspace root, accessible non-system local drives)
while unconditionally blocking OS directories, browser cookie/login profiles,
``.env*``, ``local_data/``, and key/certificate files.

Safety rules:
* Zero shell invocation, zero permanent unlink: delete uses Win32
  ``SHFileOperationW`` with ``FO_DELETE | FOF_ALLOWUNDO`` (Recycle Bin).
* Overwriting an existing file, creating executable scripts, moving/renaming,
  and deleting are all strictly confirmation-gated.
"""

from __future__ import annotations

import ctypes
import difflib
import logging
import os
import re
import shutil
import tempfile
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("vega.files")

IS_WINDOWS = os.name == "nt"

BLOCKED_SYSTEM_PREFIXES = (
    "c:/windows",
    "c:/program files",
    "c:/program files (x86)",
    "c:/programdata",
    "c:/system volume information",
    "c:/$recycle.bin",
)

BLOCKED_BROWSER_SUBPATHS = (
    "appdata/local/bravesoftware",
    "appdata/local/google",
    "appdata/local/microsoft/edge",
    "appdata/roaming/mozilla",
    "appdata/roaming/opera software",
    "appdata/local/opera software",
)

BLOCKED_DIR_NAMES = {
    ".git",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "local_data",
    "voice_model",
    "$recycle.bin",
    "system volume information",
}

BLOCKED_EXTENSIONS = (".key", ".pem", ".pfx", ".p12", ".ppk", ".kdbx")

BLOCKED_FILENAMES = {
    "security.json",
    "credentials.json",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
    "cookies",
    "login data",
    "web data",
    "local state",
    "key4.db",
    "logins.json",
}

RISKY_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".com", ".scr", ".reg", ".wsf", ".jar",
}

DEFAULT_READ_CAP = 12000


def _receipt(ok: bool, message: str, executed: Optional[bool] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": bool(ok),
        "executed": bool(ok) if executed is None else bool(executed),
        "message": message,
        "detail": extra.pop("detail", message),
    }
    out.update(extra)
    return out


def _norm_slash(path: str) -> str:
    return os.path.normpath(str(path or "")).replace("\\", "/").lower()


def _candidates_for_check(path: str) -> List[str]:
    raw = str(path or "").strip()
    if not raw:
        return []
    expanded = os.path.expanduser(os.path.expandvars(raw))
    candidates = [expanded]
    try:
        candidates.append(os.path.abspath(expanded))
    except Exception:
        pass
    try:
        candidates.append(os.path.realpath(expanded))
    except Exception:
        pass
    seen = set()
    unique = []
    for item in candidates:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def is_path_blocked(path: str) -> bool:
    """True for OS dirs, browser profiles/cookie DBs, .env*, local_data/, and secret files."""
    if not str(path or "").strip():
        return True
    for candidate in _candidates_for_check(path):
        slash = candidate.replace("\\", "/").lower()
        for prefix in BLOCKED_SYSTEM_PREFIXES:
            if slash == prefix or slash.startswith(prefix + "/"):
                return True
        if any(sub in slash for sub in BLOCKED_BROWSER_SUBPATHS):
            return True
        parts = [p for p in re.split(r"[\\/]+", candidate.lower()) if p]
        if any(part in BLOCKED_DIR_NAMES or part.startswith("app_profile") for part in parts):
            return True
        name = parts[-1] if parts else ""
        if name == ".env" or name.startswith(".env."):
            return True
        if name.endswith(BLOCKED_EXTENSIONS) or name in BLOCKED_FILENAMES:
            return True
    return False


def _accessible_non_system_drives() -> List[str]:
    if not IS_WINDOWS:
        return []
    drives: List[str] = []
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_drive_type = kernel32.GetDriveTypeW
        get_drive_type.argtypes = (wintypes.LPCWSTR,)
        get_drive_type.restype = wintypes.UINT
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            if os.path.isdir(root) and int(get_drive_type(root)) == 3:  # DRIVE_FIXED
                drives.append(root)
    except Exception:
        pass
    return drives


def _allowed_roots(extra_roots: Optional[List[str]] = None) -> List[str]:
    roots = [
        os.path.expanduser("~"),
        tempfile.gettempdir(),
    ]
    workspace_root = os.environ.get("VEGA_WORKSPACE_ROOT", "").strip()
    if not workspace_root:
        candidate_ws = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.dirname(candidate_ws) != candidate_ws:
            workspace_root = candidate_ws
    if workspace_root and os.path.isdir(workspace_root):
        roots.append(workspace_root)
    roots.extend(_accessible_non_system_drives())
    if extra_roots:
        roots.extend(extra_roots)
    normed = []
    for root in roots:
        if not root:
            continue
        try:
            abs_root = os.path.realpath(os.path.abspath(str(root)))
        except Exception:
            abs_root = os.path.abspath(str(root))
        if abs_root.lower() not in {r.lower() for r in normed}:
            normed.append(abs_root)
    return normed


def is_path_allowed(path: str, extra_roots: Optional[List[str]] = None) -> bool:
    """True only when path is NOT blocked and sits inside user space / non-system drives."""
    raw = str(path or "").strip()
    if not raw or is_path_blocked(raw):
        return False
    expanded = os.path.expanduser(os.path.expandvars(raw))
    try:
        resolved = os.path.realpath(os.path.abspath(expanded))
    except Exception:
        resolved = os.path.abspath(expanded)
    if is_path_blocked(resolved):
        return False
    norm_res = resolved.replace("\\", "/").rstrip("/").lower()
    for root in _allowed_roots(extra_roots):
        norm_root = root.replace("\\", "/").rstrip("/").lower()
        if norm_res == norm_root or norm_res.startswith(norm_root + "/"):
            return True
    return False


def validate_user_path(path: str, extra_roots: Optional[List[str]] = None) -> Tuple[bool, str, str]:
    """Return (ok, abs_path, error_message)."""
    raw = str(path or "").strip().strip("\"'“”")
    if not raw:
        return False, "", "Please tell me which file or folder path to use."
    expanded = os.path.expanduser(os.path.expandvars(raw))
    abs_path = os.path.abspath(expanded)
    if is_path_blocked(raw) or is_path_blocked(abs_path):
        return (
            False,
            abs_path,
            "I won't access that path — it's inside a protected Windows, browser profile, or secret location.",
        )
    if not is_path_allowed(abs_path, extra_roots=extra_roots):
        return (
            False,
            abs_path,
            "That path is outside your user folders and allowed drives, so I left it alone.",
        )
    return True, abs_path, ""


def default_user_roots() -> List[str]:
    home = os.path.expanduser("~")
    roots: List[str] = []
    one = os.environ.get("OneDrive")
    for base in [home] + ([one] if one else []):
        for name in ("Desktop", "Documents", "Downloads"):
            candidate = os.path.join(base, name)
            if os.path.isdir(candidate) and candidate.lower() not in {r.lower() for r in roots}:
                roots.append(candidate)
    workspace_root = os.environ.get("VEGA_WORKSPACE_ROOT", "").strip()
    if not workspace_root:
        candidate_ws = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.dirname(candidate_ws) != candidate_ws:
            workspace_root = candidate_ws
    for extra in (workspace_root, home):
        if extra and os.path.isdir(extra) and extra.lower() not in {r.lower() for r in roots}:
            roots.append(extra)
    for drive in _accessible_non_system_drives():
        if drive.lower() not in {r.lower() for r in roots}:
            roots.append(drive)
    return roots


def resolve_folder_alias(name_or_path: str) -> str:
    raw = str(name_or_path or "").strip().strip("\"'“”")
    low = raw.lower()
    home = os.path.expanduser("~")
    base_dir = os.path.dirname(os.path.abspath(__file__))
    one = os.environ.get("OneDrive") or os.path.join(home, "OneDrive")

    def pick(*paths: str) -> str:
        for p in paths:
            if p and os.path.isdir(p):
                return p
        return paths[-1]

    aliases = {
        "home": home,
        "~": home,
        "desktop": pick(os.path.join(one, "Desktop"), os.path.join(home, "Desktop")),
        "documents": pick(os.path.join(one, "Documents"), os.path.join(home, "Documents")),
        "downloads": pick(os.path.join(home, "Downloads")),
        "pictures": pick(os.path.join(one, "Pictures"), os.path.join(home, "Pictures")),
        "photos": pick(os.path.join(one, "Pictures"), os.path.join(home, "Pictures")),
        "videos": pick(os.path.join(home, "Videos")),
        "music": pick(os.path.join(home, "Music")),
        "mybot": base_dir,
        "vega": base_dir,
        "workspace": os.environ.get("VEGA_WORKSPACE_ROOT", "").strip() or os.path.dirname(base_dir),
        "vega-ide": os.environ.get("VEGA_IDE_DIR", "").strip() or os.path.join(os.environ.get("VEGA_WORKSPACE_ROOT", "").strip() or os.path.dirname(base_dir), "Vega-IDE-Build"),
        "vega ide": os.environ.get("VEGA_IDE_DIR", "").strip() or os.path.join(os.environ.get("VEGA_WORKSPACE_ROOT", "").strip() or os.path.dirname(base_dir), "Vega-IDE-Build"),
    }
    return aliases.get(low, os.path.expanduser(os.path.expandvars(raw)))


# --------------------------------------------------------------------------- browse & search
def list_directory(
    path: str,
    limit: int = 60,
    include_hidden: bool = False,
    extra_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """List safe entries in an allowed user directory."""
    resolved = resolve_folder_alias(path)
    ok, abs_path, err = validate_user_path(resolved, extra_roots=extra_roots)
    if not ok:
        return _receipt(False, err, status="blocked", path=abs_path)
    if not os.path.isdir(abs_path):
        return _receipt(False, f"I couldn't find the folder '{abs_path}'.", status="missing", path=abs_path)
    entries: List[Dict[str, Any]] = []
    try:
        with os.scandir(abs_path) as it:
            for item in it:
                if not include_hidden and item.name.startswith("."):
                    continue
                if is_path_blocked(item.path):
                    continue
                try:
                    is_dir = item.is_dir(follow_symlinks=False)
                    size = 0 if is_dir else int(item.stat(follow_symlinks=False).st_size)
                except OSError:
                    continue
                entries.append({
                    "name": item.name,
                    "path": item.path,
                    "kind": "folder" if is_dir else "file",
                    "size": size,
                })
    except OSError as exc:
        return _receipt(False, f"I couldn't list '{abs_path}': {exc}", status="error", path=abs_path)

    entries.sort(key=lambda e: (0 if e["kind"] == "folder" else 1, e["name"].lower()))
    truncated = len(entries) > int(limit)
    shown = entries[:int(limit)]
    if not shown:
        msg = f"'{abs_path}' is empty (or only holds hidden/protected items)."
    else:
        lines = [f"{'[dir] ' if e['kind'] == 'folder' else '      '}{e['name']}" for e in shown[:25]]
        extra = f"\n… (+{len(entries) - 25} more)" if len(entries) > 25 else ""
        msg = f"Files in {abs_path} ({len(entries)} items):\n" + "\n".join(lines) + extra
    return _receipt(
        True,
        msg,
        path=abs_path,
        entries=shown,
        total=len(entries),
        truncated=truncated,
    )


def _query_words(query: str) -> List[str]:
    stop = {"my", "the", "a", "an", "file", "files", "folder", "document", "documents", "please", "called", "named"}
    return [w for w in re.findall(r"[a-z0-9]+", str(query or "").lower()) if w not in stop]


def _name_score(words: List[str], name: str) -> int:
    stem = os.path.splitext(name)[0].lower()
    parts = re.findall(r"[a-z0-9]+", stem)
    score = 0
    for word in words:
        if word in stem:
            score += 2
        elif any(difflib.SequenceMatcher(None, word, part).ratio() >= 0.8 for part in parts):
            score += 1
        else:
            return 0
    return score


def search_user_files(
    query: str,
    roots: Optional[List[str]] = None,
    limit: int = 10,
    max_depth: int = 5,
    timeout: float = 3.0,
    want: str = "file",
    clock: Callable[[], float] = time.monotonic,
) -> List[str]:
    """Bounded depth/timeout search across allowed user roots with hard deny-list."""
    if is_path_blocked(query):
        return []
    words = _query_words(query)
    if not words:
        return []
    search_roots = default_user_roots() if roots is None else list(roots)
    deadline = clock() + float(timeout)
    hits: List[Tuple[int, int, float, str]] = []
    seen = set()
    scanned = 0
    for root in search_roots:
        if not root or not os.path.isdir(root) or is_path_blocked(root):
            continue
        base_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirs, files in os.walk(root):
            if is_path_blocked(dirpath):
                dirs[:] = []
                continue
            depth = dirpath.count(os.sep) - base_depth
            safe_dirs = [
                d for d in dirs
                if not d.startswith(".")
                and d.lower() not in BLOCKED_DIR_NAMES
                and not d.lower().startswith("app_profile")
                and not is_path_blocked(os.path.join(dirpath, d))
            ]
            dirs[:] = [] if depth >= max_depth else safe_dirs
            names = files if want == "file" else safe_dirs
            for name in names:
                scanned += 1
                full = os.path.join(dirpath, name)
                if is_path_blocked(full) or (want == "file" and name.startswith(".")):
                    continue
                score = _name_score(words, name)
                if score and full.lower() not in seen:
                    seen.add(full.lower())
                    try:
                        mtime = os.path.getmtime(full)
                    except OSError:
                        mtime = 0.0
                    hits.append((score, -depth, mtime, full))
                if clock() > deadline or scanned > 50000:
                    break
            if clock() > deadline or scanned > 50000:
                break
        if clock() > deadline:
            break
    hits.sort(key=lambda item: (-item[0], -item[1], -item[2]))
    return [item[3] for item in hits[:limit]]


# --------------------------------------------------------------------------- read
def read_user_file(
    path: str,
    max_chars: int = DEFAULT_READ_CAP,
    extra_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Safely read text, code, JSON, Markdown, CSV, DOCX, or PDF (capped and secret-redacted)."""
    ok, abs_path, err = validate_user_path(path, extra_roots=extra_roots)
    if not ok:
        return _receipt(False, err, status="blocked", path=abs_path)
    if not os.path.isfile(abs_path):
        return _receipt(False, f"I couldn't find the file '{abs_path}'.", status="missing", path=abs_path)

    cap = max(200, int(max_chars or DEFAULT_READ_CAP))
    low = abs_path.lower()
    truncated = False
    raw_text = ""

    try:
        if low.endswith(".pdf"):
            from tools.pdf_reader import extract_pdf
            pdf = extract_pdf(abs_path, max_chars=cap)
            if pdf.get("error"):
                return _receipt(False, f"I couldn't read PDF '{os.path.basename(abs_path)}': {pdf['error']}",
                                status="error", path=abs_path)
            raw_text = str(pdf.get("text") or "")
            truncated = bool(pdf.get("truncated"))
        elif low.endswith(".docx"):
            import docx
            doc = docx.Document(abs_path)
            parts = [p.text for p in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
            raw_text = "\n".join(parts)
            truncated = len(raw_text) > cap
            raw_text = raw_text[:cap]
        else:
            with open(abs_path, "r", encoding="utf-8", errors="replace") as handle:
                chunk = handle.read(cap + 1)
            truncated = len(chunk) > cap
            raw_text = chunk[:cap]
    except Exception as exc:
        return _receipt(False, f"I couldn't read '{os.path.basename(abs_path)}': {exc}", status="error", path=abs_path)

    try:
        import vega_system
        safe_text = vega_system.redact_secrets(raw_text)
    except Exception:
        safe_text = raw_text
    name = os.path.basename(abs_path)
    return _receipt(
        True,
        f"Read {name} ({len(safe_text)} characters{' - truncated' if truncated else ''}).",
        status="read",
        path=abs_path,
        name=name,
        text=safe_text,
        char_count=len(safe_text),
        truncated=truncated,
    )


# --------------------------------------------------------------------------- create / write / move / delete
def create_folder(path: str, extra_roots: Optional[List[str]] = None) -> Dict[str, Any]:
    """Create a folder inside allowed user space immediately."""
    ok, abs_path, err = validate_user_path(path, extra_roots=extra_roots)
    if not ok:
        return _receipt(False, err, status="blocked", path=abs_path)
    try:
        os.makedirs(abs_path, exist_ok=True)
    except OSError as exc:
        return _receipt(False, f"I couldn't create folder '{abs_path}': {exc}", status="error", path=abs_path)
    return _receipt(
        True,
        f"Created folder '{abs_path}'.",
        status="created",
        path=abs_path,
    )


def create_or_write_file(
    path: str,
    content: str = "",
    confirmed: bool = False,
    extra_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Create a new non-executable file immediately; gate overwrites and risky scripts."""
    ok, abs_path, err = validate_user_path(path, extra_roots=extra_roots)
    if not ok:
        return _receipt(False, err, status="blocked", path=abs_path)
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in RISKY_EXTENSIONS and not confirmed:
        return _receipt(
            False,
            f"'{os.path.basename(abs_path)}' is an executable or script ({ext}). Create it anyway?",
            executed=False,
            status="needs_confirmation",
            action="create_risky_file",
            path=abs_path,
        )
    existed = os.path.exists(abs_path)
    if existed and not confirmed:
        return _receipt(
            False,
            f"'{os.path.basename(abs_path)}' already exists. Overwrite it?",
            executed=False,
            status="needs_confirmation",
            action="overwrite",
            path=abs_path,
        )
    parent = os.path.dirname(abs_path)
    text_data = str(content if content is not None else "")
    try:
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".vega_write_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text_data)
                handle.flush()
            os.replace(tmp, abs_path)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        return _receipt(False, f"I couldn't write '{abs_path}': {exc}", status="error", path=abs_path)
    verb = "Updated" if existed else "Created"
    return _receipt(
        True,
        f"{verb} '{os.path.basename(abs_path)}' ({len(text_data.encode('utf-8'))} bytes).",
        status="overwritten" if existed else "created",
        path=abs_path,
        bytes_written=len(text_data.encode("utf-8")),
    )


def rename_or_move_path(
    src: str,
    dst: str,
    confirmed: bool = False,
    extra_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Strictly confirmation-gated move/rename inside allowed user space."""
    ok_src, abs_src, err_src = validate_user_path(src, extra_roots=extra_roots)
    if not ok_src:
        return _receipt(False, err_src, status="blocked", src=abs_src)
    ok_dst, abs_dst, err_dst = validate_user_path(dst, extra_roots=extra_roots)
    if not ok_dst:
        return _receipt(False, err_dst, status="blocked", src=abs_src, dst=abs_dst)
    if not os.path.exists(abs_src):
        return _receipt(False, f"I couldn't find '{abs_src}'.", status="missing", src=abs_src, dst=abs_dst)
    if not confirmed:
        return _receipt(
            False,
            f"Move/rename '{os.path.basename(abs_src)}' to '{abs_dst}'?",
            executed=False,
            status="needs_confirmation",
            action="move",
            src=abs_src,
            dst=abs_dst,
        )
    try:
        os.makedirs(os.path.dirname(abs_dst) or ".", exist_ok=True)
        shutil.move(abs_src, abs_dst)
    except OSError as exc:
        return _receipt(False, f"I couldn't move '{abs_src}': {exc}", status="error", src=abs_src, dst=abs_dst)
    return _receipt(
        True,
        f"Moved '{os.path.basename(abs_src)}' to '{abs_dst}'.",
        status="moved",
        src=abs_src,
        dst=abs_dst,
    )


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _win32_recycle_bin(abs_path: str) -> Tuple[bool, str]:
    """Send a file or folder to the Windows Recycle Bin using SHFileOperationW (FO_DELETE + FOF_ALLOWUNDO)."""
    if not IS_WINDOWS:
        return False, "Recycle Bin delete is only available on Windows."
    fo_delete = 0x0003
    fof_silent = 0x0004
    fof_noconfirmation = 0x0010
    fof_allowundo = 0x0040
    fof_noerrorui = 0x0400
    try:
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = fo_delete
        op.pFrom = str(abs_path) + "\0\0"
        op.pTo = None
        op.fFlags = fof_allowundo | fof_noconfirmation | fof_silent | fof_noerrorui
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHFileOperationW.argtypes = (ctypes.POINTER(_SHFILEOPSTRUCTW),)
        shell32.SHFileOperationW.restype = ctypes.c_int
        code = int(shell32.SHFileOperationW(ctypes.byref(op)))
        if code == 0 and not op.fAnyOperationsAborted:
            return True, "moved to Recycle Bin"
        return False, f"SHFileOperationW returned {code} (aborted={bool(op.fAnyOperationsAborted)})"
    except Exception as exc:
        return False, str(exc)


def _is_protected_root(abs_path: str) -> bool:
    norm = os.path.normpath(abs_path).rstrip("\\/").lower()
    protected = {
        os.path.normpath(os.path.expanduser("~")).rstrip("\\/").lower(),
    }
    _ws_root = (
        os.environ.get("VEGA_WORKSPACE_ROOT", "").strip()
        or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    _norm_ws = os.path.normpath(_ws_root).rstrip("\\/").lower()
    if _norm_ws and not re.fullmatch(r"[a-z]:", _norm_ws):
        protected.add(_norm_ws)
    if re.fullmatch(r"[a-z]:", norm) or norm in ("", "/"):
        return True
    return norm in protected


def delete_to_recycle_bin(
    path: str,
    confirmed: bool = False,
    extra_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Strictly confirmation-gated delete that moves items to the Recycle Bin (never permanent unlink)."""
    ok, abs_path, err = validate_user_path(path, extra_roots=extra_roots)
    if not ok:
        return _receipt(False, err, status="blocked", path=abs_path)
    if _is_protected_root(abs_path):
        return _receipt(
            False,
            f"I won't delete the root folder '{abs_path}'.",
            status="blocked",
            path=abs_path,
        )
    if not os.path.exists(abs_path):
        return _receipt(False, f"I couldn't find '{abs_path}'.", status="missing", path=abs_path)
    if not confirmed:
        return _receipt(
            False,
            f"Move '{os.path.basename(abs_path)}' to the Recycle Bin?",
            executed=False,
            status="needs_confirmation",
            action="delete",
            path=abs_path,
        )
    recycled, detail = _win32_recycle_bin(abs_path)
    if recycled:
        return _receipt(
            True,
            f"Moved '{os.path.basename(abs_path)}' to the Recycle Bin.",
            status="recycled",
            path=abs_path,
            detail=detail,
        )
    return _receipt(
        False,
        f"I couldn't move '{os.path.basename(abs_path)}' to the Recycle Bin: {detail}",
        status="error",
        path=abs_path,
        detail=detail,
    )


# --------------------------------------------------------------------------- phrase parser
_NON_FILE_DELETE = re.compile(
    r"\b(?:reminder|reminders|alarm|alarms|timer|timers|task|tasks|to-?do|todo|contact|contacts|word|slang|chat|history|memory)\b",
    re.I,
)


def parse_extended_file_command(t: str, raw: str = "") -> Optional[Tuple[Any, ...]]:
    """Parse English & Tenglish file management commands without touching non-file skills."""
    low = re.sub(r"\s+", " ", str(t or "").strip().lower()).strip()
    orig = re.sub(r"\s+", " ", str(raw if raw else t or "").strip()).strip()
    if not low:
        return None

    # List files in <folder/path>
    m = re.match(
        r"^(?:list|show)\s+(?:all\s+)?(?:the\s+)?files\s+(?:in|inside|under)\s+(.+?)[?!.]*$",
        orig, re.I,
    ) or re.match(
        r"^what\s+files\s+are\s+(?:in|inside|under)\s+(.+?)[?!.]*$",
        orig, re.I,
    ) or re.match(
        r"^(.+?)\s+lo\s+(?:em|emi|enti)\s+files?\s+(?:unnayi|unnai|undi|undhi)[?!.]*$",
        orig, re.I,
    )
    if m:
        return ("list", m.group(1).strip().strip("\"'“”"))

    # Create folder <path>
    m = re.match(r"^(?:create|make|new)\s+(?:a\s+)?(?:folder|directory|dir)\s+(.+?)[.!]?$", orig, re.I)
    if m:
        return ("create_folder", m.group(1).strip().strip("\"'“”"))

    # Create / write file <path> with <content>
    m = re.match(
        r"^(?:create|write|make)\s+(?:a\s+)?(?:file|text\s+file)\s+(.+?)\s+(?:with|containing)\s+(.+)$",
        orig, re.I,
    )
    if m:
        return ("create_file", m.group(1).strip().strip("\"'“”"), m.group(2))

    # Rename / move <src> to <dst>
    m = re.match(r"^(?:rename|move)\s+(?:the\s+)?(?:file|folder)?\s*(.+?)\s+to\s+(.+?)[.!]?$", orig, re.I)
    if m:
        src = m.group(1).strip().strip("\"'“”")
        dst = m.group(2).strip().strip("\"'“”")
        if src and dst and "recycle bin" not in dst.lower() and not _NON_FILE_DELETE.search(src):
            return ("move", src, dst)

    # Delete file / folder / move <path> to recycle bin
    m = re.match(r"^move\s+(?:the\s+)?(?:file|folder)?\s*(.+?)\s+to\s+(?:the\s+)?recycle\s+bin[.!]?$", orig, re.I)
    if m:
        target = m.group(1).strip().strip("\"'“”")
        if target and not _NON_FILE_DELETE.search(target):
            return ("delete", target)
    m = re.match(r"^(?:delete|remove|trash)\s+(?:the\s+)?(file|folder)\s+(.+?)[.!]?$", orig, re.I)
    if m:
        target = m.group(2).strip().strip("\"'“”")
        if target and not _NON_FILE_DELETE.search(target):
            return ("delete", target)

    # Read / summarize explicit file or path
    m = re.match(r"^(read|summari[sz]e)\s+(?:the\s+|my\s+)?(file|pdf|document|doc)?\s*(.+?)[?!.]?$", orig, re.I)
    if m:
        verb = "summarize" if m.group(1).lower().startswith("summari") else "read"
        noun = (m.group(2) or "").strip()
        target = m.group(3).strip().strip("\"'“”")
        if not target:
            return None
        low_target = target.lower()
        if low_target in ("clipboard", "my clipboard", "the clipboard", "diary", "my diary", "my day", "the news", "news", "weather", "the weather", "my tasks", "tasks"):
            return None
        if noun or re.search(r"[\\/]|^[a-zA-Z]:|\.[a-zA-Z0-9]{1,8}$", target) or low_target in ("resume", "my resume"):
            return (verb, target)

    return None

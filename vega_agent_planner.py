"""Vega's friendly multi-step desktop agent planner (Phase 8).

Unifies ``vega_browser``, ``vega_files``, ``vega_ide``, and ``vega_system``
behind a structured, validated tool planner (``max_steps=6``) with:

* Honest step receipts (``executed=True/False``, ``detail``) — never pretends
  an action succeeded if it failed.
* Strict human-in-the-loop confirmation gating (existing 30s Yes/No flow) for
  sending emails, overwriting existing files, creating executable scripts,
  moving/renaming, and Recycle Bin deletion.
* Warm, concise teammate tone with zero unsolicited RHCSA/study/resume leakage.
* Zero shell invocation and strict loopback-only browser CDP.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import vega_browser
import vega_files
import vega_ide
import vega_system

logger = logging.getLogger("vega.planner")

MAX_PLANNER_STEPS = 6

ALLOWED_PLANNER_TOOLS = frozenset((
    "browser_launch_cdp",
    "browser_open",
    "browser_draft_gmail",
    "browser_ask_gemini",
    "browser_interact",
    "file_list",
    "file_search",
    "file_read",
    "file_create_folder",
    "file_create",
    "file_move",
    "file_delete",
    "ide_open",
    "ide_dev_cmd",
    "ide_handoff_prompt",
))

_CLAUSE_SPLIT_RE = re.compile(
    r"\s+(?:and\s+then|then|after\s+that|and|chesi|aa\s+tarvata|tarvata)\s+",
    re.I,
)


def _register_pc_agent_tools() -> None:
    """Register Phase 8 tools in tools.registry without overwriting existing entries."""
    try:
        from tools.registry import tools as registry
    except Exception:
        return

    specs = [
        (
            "browser_draft_gmail",
            "Draft an email in Gmail (stops at Draft; never clicks Send).",
            {
                "type": "object",
                "properties": {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["to", "subject", "body"],
            },
            False,
        ),
        (
            "browser_ask_gemini",
            "Open Gemini and submit a user-requested prompt over loopback CDP (with fallback).",
            {
                "type": "object",
                "properties": {"prompt": {"type": "string"}},
                "required": ["prompt"],
            },
            False,
        ),
        (
            "ide_open",
            "Open VS Code, Vega-IDE, or Antigravity at an optional project/file and line number.",
            {
                "type": "object",
                "properties": {
                    "ide": {"type": "string", "enum": ["vscode", "vega-ide", "antigravity"]},
                    "target": {"type": "string"},
                    "line": {"type": "integer"},
                },
                "required": ["ide"],
            },
            False,
        ),
        (
            "file_read_safe",
            "Safely read a user-space file (blocks OS dirs, browser profiles, .env*, local_data/, and keys).",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_chars": {"type": "integer"},
                },
                "required": ["path"],
            },
            False,
        ),
        (
            "file_delete_recycle_bin",
            "Move a user file or folder to the Windows Recycle Bin (strictly confirmation-gated).",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            True,
        ),
    ]

    if registry.get_tool("browser_draft_gmail") is None:
        registry.register(*specs[0])(
            lambda to="", subject="", body="": vega_browser.browser_draft_gmail(to=to, subject=subject, body=body)
        )
    if registry.get_tool("browser_ask_gemini") is None:
        registry.register(*specs[1])(
            lambda prompt="": vega_browser.browser_ask_gemini(prompt=prompt)
        )
    if registry.get_tool("ide_open") is None:
        registry.register(*specs[2])(
            lambda ide="vscode", target=None, line=None: vega_ide.open_in_ide(ide, target=target, line=line)
        )
    if registry.get_tool("file_read_safe") is None:
        registry.register(*specs[3])(
            lambda path="", max_chars=12000: vega_files.read_user_file(path=path, max_chars=max_chars)
        )
    if registry.get_tool("file_delete_recycle_bin") is None:
        registry.register(*specs[4])(
            lambda path="", confirmed=False: vega_files.delete_to_recycle_bin(path=path, confirmed=confirmed)
        )


_register_pc_agent_tools()


def _resolve_recipient(vega: Any, recipient: str) -> str:
    """Resolve a contact name to an email if contacts store one, else keep literal recipient."""
    raw = str(recipient or "").strip().strip(".,!?\"'")
    if not raw or "@" in raw:
        return raw
    if vega is not None and hasattr(vega, "load_contacts"):
        try:
            contacts = vega.load_contacts() or {}
            low = raw.lower()
            for entry in contacts.values():
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip().lower()
                email = str(entry.get("email") or "").strip()
                if email and (name == low or low in name):
                    return email
        except Exception:
            pass
    return raw


def _make_draft_llm_callable(vega: Any) -> Optional[Callable[[str, str], str]]:
    if vega is None or not callable(getattr(vega, "chat", None)):
        return None

    def _call(user_prompt: str, system_prompt: str) -> str:
        out = vega.chat(
            user_prompt,
            getattr(vega, "_source", "laptop"),
            None,
            save=False,
            instruction=system_prompt,
        )
        return out.get("text", "") if isinstance(out, dict) else str(out or "")

    return _call


def _parse_gmail_draft(raw: str) -> Optional[Tuple[str, str]]:
    """Return (to, topic) for Gmail draft commands in English or Tenglish."""
    orig = re.sub(r"\s+", " ", str(raw or "").strip()).strip()
    if not orig:
        return None
    patterns = (
        re.compile(
            r"^(?:open\s+gmail\s+(?:and|then)\s+)?(?:draft|compose|write|prepare)\s+(?:a|an)?\s*(?:e?mail|mail|message)\s+"
            r"(?:to\s+(.+?)\s+)?(?:about|regarding|for|on|subject)\s+(.+?)[.!]?$",
            re.I,
        ),
        re.compile(
            r"^(?:open\s+gmail\s+(?:and|then)\s+)?(?:draft|compose|write|prepare)\s+(?:a|an)?\s*(?:e?mail|mail)\s+to\s+(.+?)[.!]?$",
            re.I,
        ),
        re.compile(
            r"^gmail\s+lo\s+(.+?)\s+ki\s+(.+?)\s+gurinchi\s+(?:e?mail|mail)\s+(?:draft|compose|write)(?:\s+(?:chey|cheyyi|cheyu|cheyandi))?[.!]?$",
            re.I,
        ),
    )
    for idx, pat in enumerate(patterns):
        m = pat.match(orig)
        if m:
            if idx == 0:
                return (m.group(1) or "").strip(), (m.group(2) or "").strip()
            if idx == 1:
                return (m.group(1) or "").strip(), "Quick note"
            return (m.group(1) or "").strip(), (m.group(2) or "").strip()
    return None


def _parse_gemini_prompt(raw: str) -> Optional[str]:
    """Return prompt string for Gemini commands in English or Tenglish."""
    orig = re.sub(r"\s+", " ", str(raw or "").strip()).strip()
    if not orig:
        return None
    patterns = (
        re.compile(r"^open\s+gemini\s+(?:and|then)\s+(?:ask|prompt|search(?:\s+for)?)\s+(?:it\s+|for\s+|about\s+)?(.+?)[?!.]*$", re.I),
        re.compile(r"^(?:ask|prompt)\s+gemini\s+(?:to\s+|for\s+|about\s+)?(.+?)[?!.]*$", re.I),
        re.compile(r"^gemini\s+lo\s+(.+?)\s+(?:adugu|ask|aduugandi|search)(?:\s+(?:chey|cheyyi|cheyu))?[?!.]*$", re.I),
    )
    for pat in patterns:
        m = pat.match(orig)
        if m:
            prompt = m.group(1).strip().strip("\"'“”")
            if prompt:
                return prompt
    return None


def _parse_automation_browser(raw: str) -> bool:
    orig = re.sub(r"\s+", " ", str(raw or "").strip().lower()).strip()
    return bool(re.match(
        r"^(?:please\s+)?(?:start|launch|open|connect)\s+(?:the\s+|my\s+)?(?:automation|cdp|debug|connected)\s+browser$"
        r"|^(?:please\s+)?connect\s+(?:the\s+|my\s+)?browser(?:\s+cdp)?$",
        orig,
    ))


def _resolve_file_target(target: str) -> Tuple[Optional[str], str]:
    """Resolve explicit path, alias, or search hit while unconditionally honoring blocklist."""
    raw = str(target or "").strip().strip("\"'“”")
    if not raw:
        return None, "Please tell me which file you mean."
    if vega_files.is_path_blocked(raw):
        return None, "I won't access that path — it's inside a protected Windows, browser profile, or secret location."

    aliased = vega_files.resolve_folder_alias(raw)
    if os.path.isabs(aliased) or re.match(r"^[a-zA-Z]:[\\/]", aliased):
        ok, abs_p, err = vega_files.validate_user_path(aliased)
        if not ok:
            return None, err
        return abs_p, ""

    # Relative path inside mybot repo first
    repo_rel = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), raw))
    if os.path.exists(repo_rel):
        ok, abs_p, err = vega_files.validate_user_path(repo_rel)
        if not ok:
            return None, err
        return abs_p, ""

    hits = vega_files.search_user_files(raw, limit=1, max_depth=5, timeout=2.5)
    if hits:
        return hits[0], ""
    return None, f"I couldn't find a file matching '{raw}'."


def _parse_single_clause_to_step(clause: str) -> Optional[Dict[str, Any]]:
    """Map one natural English/Tenglish clause into a validated planner tool step."""
    clean = re.sub(r"\s+", " ", str(clause or "").strip()).strip(" .,")
    if not clean:
        return None

    if _parse_automation_browser(clean):
        return {"tool": "browser_launch_cdp", "args": {}}

    gmail = _parse_gmail_draft(clean)
    if gmail:
        to, topic = gmail
        return {"tool": "browser_draft_gmail", "args": {"to": to, "topic": topic}}

    gemini = _parse_gemini_prompt(clean)
    if gemini:
        return {"tool": "browser_ask_gemini", "args": {"prompt": gemini}}

    ide = vega_ide.parse_ide_command(clean.lower(), clean)
    if ide:
        if ide["kind"] == "open":
            return {"tool": "ide_open", "args": {"ide": ide["ide"], "target": ide.get("target"), "line": ide.get("line")}}
        if ide["kind"] == "dev_cmd":
            return {"tool": "ide_dev_cmd", "args": {"action": ide["action"], "project": ide.get("project", "mybot")}}
        if ide["kind"] == "handoff":
            return {"tool": "ide_handoff_prompt", "args": {"ide": ide["ide"], "prompt": ide["prompt"]}}

    file_cmd = vega_files.parse_extended_file_command(clean.lower(), clean)
    if file_cmd:
        kind = file_cmd[0]
        if kind == "list":
            return {"tool": "file_list", "args": {"path": file_cmd[1]}}
        if kind in ("read", "summarize"):
            return {"tool": "file_read", "args": {"path": file_cmd[1], "summarize": kind == "summarize"}}
        if kind == "create_folder":
            return {"tool": "file_create_folder", "args": {"path": file_cmd[1]}}
        if kind == "create_file":
            return {"tool": "file_create", "args": {"path": file_cmd[1], "content": file_cmd[2]}}
        if kind == "move":
            return {"tool": "file_move", "args": {"src": file_cmd[1], "dst": file_cmd[2]}}
        if kind == "delete":
            return {"tool": "file_delete", "args": {"path": file_cmd[1]}}

    # Plain web app open inside a multi-step sentence
    m_web = re.match(r"^(?:open|launch)\s+(gmail|gemini|github|youtube|chatgpt|claude)$", clean, re.I)
    if m_web:
        return {"tool": "browser_open", "args": {"target": m_web.group(1).lower()}}

    # Plain IDE open inside a multi-step sentence
    m_ide = re.match(r"^(?:open|launch)\s+(vs\s*code|vscode|vega[-\s]?ide|antigravity(?:\s+ide)?)$", clean, re.I)
    if m_ide:
        ide_key = vega_ide.normalize_ide_key(m_ide.group(1))
        if ide_key:
            return {"tool": "ide_open", "args": {"ide": ide_key}}

    return None


class DesktopAgentPlanner:
    """Friendly multi-step planner across browser, files, IDEs, and safe system actions."""

    @staticmethod
    def needs_planner(t: str, raw: str = "") -> bool:
        """True when a natural request chains actions across Gmail, Gemini, files, or IDEs."""
        text = str(raw if raw else t or "").strip()
        if not text:
            return False
        if _parse_gmail_draft(text) or _parse_gemini_prompt(text) or _parse_automation_browser(text):
            return True
        if vega_ide.parse_ide_command(text.lower(), text):
            return True
        parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(text) if p.strip()]
        if len(parts) < 2:
            return False
        hits = sum(1 for part in parts if _parse_single_clause_to_step(part) is not None)
        return hits >= 2

    def handle_request(self, vega: Any, t: str, raw: str) -> Optional[Dict[str, Any]]:
        """Handle a single Phase 8 command or multi-step chain; return None if unrelated."""
        orig = str(raw if raw else t or "").strip()
        if not orig:
            return None

        # Multi-step check first (so "read notes.txt and draft a mail..." doesn't get swallowed by Gmail alone)
        parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(orig) if p.strip()]
        if len(parts) >= 2 and not _parse_gmail_draft(orig) and not _parse_gemini_prompt(orig):
            steps = self.build_plan(vega, orig, max_steps=MAX_PLANNER_STEPS)
            if steps and len(steps) >= 2:
                return self.execute_plan(vega, steps, orig)

        return self.handle_direct(vega, t, orig)

    def handle_direct(self, vega: Any, t: str, raw: str) -> Optional[Dict[str, Any]]:
        """Execute a single Phase 8 browser, file, or IDE action directly."""
        from vega_core import reply

        orig = str(raw if raw else t or "").strip()
        preferred_browser = str((getattr(vega, "cfg", None) or {}).get("browser") or "brave").lower()

        if _parse_automation_browser(orig):
            res = vega_browser.launch_automation_browser(preferred=preferred_browser)
            return reply(res["message"], res["message"], executed=res["executed"],
                         source_label="VEGA", model="VEGA", receipt=res)

        gmail = _parse_gmail_draft(orig)
        if gmail:
            to_raw, topic = gmail
            to_addr = _resolve_recipient(vega, to_raw)
            subject, body = vega_browser.generate_email_draft(
                topic=topic,
                to=to_addr,
                llm_callable=_make_draft_llm_callable(vega),
            )
            res = vega_browser.browser_draft_gmail(
                to=to_addr, subject=subject, body=body, preferred=preferred_browser
            )
            msg = res["message"]
            if res.get("executed"):
                msg = f"{msg}\n\nSubject: {subject}\nTo: {to_addr or '(choose recipient)'}"
            return reply(msg, res["message"], executed=res["executed"], sent=False,
                         source_label="VEGA", model="VEGA", receipt=res)

        gemini_prompt = _parse_gemini_prompt(orig)
        if gemini_prompt:
            res = vega_browser.browser_ask_gemini(gemini_prompt, preferred=preferred_browser)
            return reply(res["message"], res["message"], executed=res["executed"],
                         source_label="VEGA", model="VEGA", receipt=res)

        ide_cmd = vega_ide.parse_ide_command(t, orig)
        if ide_cmd:
            return self._run_ide_cmd(ide_cmd)

        file_cmd = vega_files.parse_extended_file_command(t, orig)
        if file_cmd:
            return self._run_file_cmd(vega, file_cmd)

        return None

    def _run_ide_cmd(self, ide_cmd: Dict[str, Any]) -> Dict[str, Any]:
        from vega_core import reply
        kind = ide_cmd["kind"]
        if kind == "open":
            res = vega_ide.open_in_ide(ide_cmd["ide"], target=ide_cmd.get("target"), line=ide_cmd.get("line"))
        elif kind == "dev_cmd":
            res = vega_ide.run_workspace_dev_command(ide_cmd["action"], project=ide_cmd.get("project", "mybot"))
        else:
            res = vega_ide.handoff_prompt_to_ide(ide_cmd["ide"], ide_cmd["prompt"])
        return reply(res["message"], res["message"], executed=res["executed"],
                     source_label="VEGA", model="VEGA", receipt=res)

    def _run_file_cmd(self, vega: Any, file_cmd: Tuple[Any, ...]) -> Optional[Dict[str, Any]]:
        from vega_core import reply
        kind = file_cmd[0]

        if kind == "list":
            res = vega_files.list_directory(file_cmd[1])
            return reply(res["message"], f"Listed {file_cmd[1]}." if res["ok"] else res["message"],
                         executed=res["executed"], source_label="VEGA", model="VEGA", receipt=res)

        if kind in ("read", "summarize"):
            target = file_cmd[1]
            abs_path, err = _resolve_file_target(target)
            if not abs_path:
                # Let Vega's documents skill handle doc-folder matches unless path was explicitly blocked
                if "won't access" in err.lower():
                    return reply(err, err, executed=False, source_label="VEGA", model="VEGA")
                return None
            res = vega_files.read_user_file(abs_path)
            if not res["ok"]:
                return reply(res["message"], res["message"], executed=False,
                             source_label="VEGA", model="VEGA", receipt=res)
            if kind == "summarize" and vega is not None and callable(getattr(vega, "chat", None)):
                instr = (
                    f"Summarize the file '{res['name']}' concisely in 3 to 5 bullet points. "
                    "Do not bring up unrelated goals, certifications, or schedules."
                )
                out = vega.chat(
                    res["text"],
                    getattr(vega, "_source", "laptop"),
                    None,
                    save=False,
                    instruction=instr,
                )
                summary = out.get("text", "") if isinstance(out, dict) else str(out or "")
                if summary.strip():
                    return reply(summary, summary, executed=True, source_label="VEGA", model="VEGA", receipt=res)
            preview = res["text"][:1500]
            more = "\n… (truncated)" if len(res["text"]) > 1500 or res.get("truncated") else ""
            msg = f"{res['message']}\n\n{preview}{more}" if preview else res["message"]
            return reply(msg, res["message"], executed=True, source_label="VEGA", model="VEGA", receipt=res)

        if kind == "create_folder":
            path = vega_files.resolve_folder_alias(file_cmd[1])
            res = vega_files.create_folder(path)
            return reply(res["message"], res["message"], executed=res["executed"],
                         source_label="VEGA", model="VEGA", receipt=res)

        if kind == "create_file":
            path = vega_files.resolve_folder_alias(file_cmd[1])
            content = file_cmd[2]
            res = vega_files.create_or_write_file(path, content, confirmed=False)
            if res.get("status") == "needs_confirmation":
                return vega.ask_confirm(
                    res["message"],
                    lambda: self._confirm_write_file(path, content),
                )
            return reply(res["message"], res["message"], executed=res["executed"],
                         source_label="VEGA", model="VEGA", receipt=res)

        if kind == "move":
            src = vega_files.resolve_folder_alias(file_cmd[1])
            dst = vega_files.resolve_folder_alias(file_cmd[2])
            if not os.path.isabs(dst) and os.path.isabs(src):
                dst = os.path.join(os.path.dirname(src), dst)
            res = vega_files.rename_or_move_path(src, dst, confirmed=False)
            if res.get("status") == "needs_confirmation":
                return vega.ask_confirm(
                    res["message"],
                    lambda: self._confirm_move(src, dst),
                )
            return reply(res["message"], res["message"], executed=res["executed"],
                         source_label="VEGA", model="VEGA", receipt=res)

        if kind == "delete":
            target = vega_files.resolve_folder_alias(file_cmd[1])
            if not os.path.isabs(target):
                resolved, err = _resolve_file_target(target)
                if not resolved:
                    return reply(err, err, executed=False, source_label="VEGA", model="VEGA")
                target = resolved
            res = vega_files.delete_to_recycle_bin(target, confirmed=False)
            if res.get("status") == "needs_confirmation":
                return vega.ask_confirm(
                    res["message"],
                    lambda: self._confirm_delete(target),
                )
            return reply(res["message"], res["message"], executed=res["executed"],
                         source_label="VEGA", model="VEGA", receipt=res)

        return None

    @staticmethod
    def _confirm_write_file(path: str, content: str) -> Dict[str, Any]:
        from vega_core import reply
        res = vega_files.create_or_write_file(path, content, confirmed=True)
        return reply(res["message"], res["message"], executed=res["executed"],
                     source_label="VEGA", model="VEGA", receipt=res)

    @staticmethod
    def _confirm_move(src: str, dst: str) -> Dict[str, Any]:
        from vega_core import reply
        res = vega_files.rename_or_move_path(src, dst, confirmed=True)
        return reply(res["message"], res["message"], executed=res["executed"],
                     source_label="VEGA", model="VEGA", receipt=res)

    @staticmethod
    def _confirm_delete(path: str) -> Dict[str, Any]:
        from vega_core import reply
        res = vega_files.delete_to_recycle_bin(path, confirmed=True)
        return reply(res["message"], res["message"], executed=res["executed"],
                     source_label="VEGA", model="VEGA", receipt=res)

    # ----------------------------------------------------------------------- multi-step planner
    def build_plan(self, vega: Any, raw: str, max_steps: int = MAX_PLANNER_STEPS) -> List[Dict[str, Any]]:
        """Build up to max_steps validated tool steps deterministically or via JSON LLM plan."""
        cap = max(1, min(MAX_PLANNER_STEPS, int(max_steps)))
        parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(str(raw or "").strip()) if p.strip()]
        if len(parts) >= 2:
            parsed_steps: List[Dict[str, Any]] = []
            for part in parts:
                step = _parse_single_clause_to_step(part)
                if step is None:
                    parsed_steps = []
                    break
                parsed_steps.append(step)
            if parsed_steps:
                return parsed_steps[:cap]

        if vega is None or not callable(getattr(vega, "chat", None)):
            return []

        planner_prompt = (
            "Convert the user's request into a JSON multi-step desktop plan. "
            "Reply with ONLY JSON: {\"steps\": [{\"tool\": \"...\", \"args\": {...}}]}. "
            f"Max {cap} steps. Allowed tools: {', '.join(sorted(ALLOWED_PLANNER_TOOLS))}. "
            "Never mention certifications, study plans, or unrelated goals."
        )
        try:
            out = vega.chat(str(raw or ""), getattr(vega, "_source", "laptop"), None,
                            save=False, instruction=planner_prompt)
            txt = out.get("text", "") if isinstance(out, dict) else str(out or "")
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip(), flags=re.I).strip()
            match = re.search(r"\{.*\}", cleaned, re.S)
            data = json.loads(match.group(0) if match else cleaned)
            raw_steps = data.get("steps") if isinstance(data, dict) else None
            if not isinstance(raw_steps, list):
                return []
            validated: List[Dict[str, Any]] = []
            for item in raw_steps[:cap]:
                if not isinstance(item, dict):
                    continue
                tool = str(item.get("tool") or "").strip()
                args = item.get("args") if isinstance(item.get("args"), dict) else {}
                if tool in ALLOWED_PLANNER_TOOLS:
                    validated.append({"tool": tool, "args": args})
            return validated
        except Exception as exc:
            logger.debug("LLM planner fallback skipped: %s", exc)
            return []

    def execute_plan(
        self,
        vega: Any,
        steps: List[Dict[str, Any]],
        raw: str = "",
        max_steps: int = MAX_PLANNER_STEPS,
    ) -> Dict[str, Any]:
        """Run up to max_steps validated tool calls with honest receipts and confirmation halting."""
        from vega_core import reply

        cap = max(1, min(MAX_PLANNER_STEPS, int(max_steps)))
        if len(steps) > cap:
            msg = f"That takes {len(steps)} steps, and I run up to {cap} at a time. Let's split it up."
            return reply(msg, msg, executed=False, receipts=[], source_label="VEGA", model="VEGA")

        preferred_browser = str((getattr(vega, "cfg", None) or {}).get("browser") or "brave").lower()
        context: Dict[str, Any] = {"last_file_text": "", "last_file_path": ""}
        receipts: List[Dict[str, Any]] = []
        lines: List[str] = []
        all_ok = True

        for idx, step in enumerate(steps, 1):
            tool = str(step.get("tool") or "").strip()
            args = dict(step.get("args") or {})
            if tool not in ALLOWED_PLANNER_TOOLS:
                res = {"ok": False, "executed": False, "message": f"Tool '{tool}' isn't allowed."}
            else:
                try:
                    res = self._dispatch_step(vega, tool, args, context, preferred_browser)
                except Exception as exc:
                    res = {"ok": False, "executed": False, "message": f"Step failed: {exc}"}

            if res.get("status") == "needs_confirmation":
                skipped = len(steps) - idx
                skip_note = f" ({skipped} remaining step(s) paused until you confirm.)" if skipped else ""
                receipts.append({
                    "step": idx, "tool": tool, "ok": False, "executed": False,
                    "detail": res.get("message", "Confirmation required."),
                })
                lines.append(f"{idx}. {res['message']}{skip_note}")
                confirm_action = self._build_step_confirm_closure(tool, res, args)
                if vega is not None and callable(getattr(vega, "ask_confirm", None)) and confirm_action:
                    return vega.ask_confirm("\n".join(lines), confirm_action)
                return reply("\n".join(lines), res["message"], executed=False, confirm=True,
                             receipts=receipts, source_label="VEGA", model="VEGA")

            step_ok = bool(res.get("ok")) and bool(res.get("executed", res.get("ok")))
            detail = str(res.get("message") or res.get("detail") or ("Done." if step_ok else "Failed."))
            receipts.append({
                "step": idx, "tool": tool, "ok": step_ok,
                "executed": bool(res.get("executed", False)), "detail": detail,
            })
            lines.append(f"{idx}. {detail}")
            if not step_ok:
                all_ok = False
                if idx < len(steps):
                    lines.append("Stopped here so nothing runs out of order.")
                break

        summary = "\n".join(lines) if lines else "Nothing ran."
        spoken = summary if len(summary) < 350 else f"Completed {sum(1 for r in receipts if r['ok'])} of {len(steps)} steps."
        return reply(summary, spoken, executed=all_ok, receipts=receipts,
                     source_label="VEGA", model="VEGA")

    def _dispatch_step(
        self,
        vega: Any,
        tool: str,
        args: Dict[str, Any],
        context: Dict[str, Any],
        preferred_browser: str,
    ) -> Dict[str, Any]:
        if tool == "browser_launch_cdp":
            return vega_browser.launch_automation_browser(preferred=preferred_browser)
        if tool == "browser_open":
            return vega_browser.open_web_app(str(args.get("target") or args.get("url") or ""), preferred=preferred_browser)
        if tool == "browser_draft_gmail":
            to_addr = _resolve_recipient(vega, str(args.get("to") or ""))
            topic = str(args.get("topic") or args.get("subject") or "Quick note")
            body_arg = str(args.get("body") or "").strip()
            subject_arg = str(args.get("subject") or "").strip()
            if subject_arg and body_arg:
                subject, body = subject_arg, body_arg
            else:
                subject, body = vega_browser.generate_email_draft(
                    topic=topic,
                    to=to_addr,
                    context_text=context.get("last_file_text", ""),
                    llm_callable=_make_draft_llm_callable(vega),
                )
            return vega_browser.browser_draft_gmail(
                to=to_addr, subject=subject, body=body, preferred=preferred_browser
            )
        if tool == "browser_ask_gemini":
            prompt = str(args.get("prompt") or "").strip()
            if context.get("last_file_text") and "about it" in prompt.lower():
                prompt = f"{prompt}\n\nContext:\n{context['last_file_text'][:2000]}"
            return vega_browser.browser_ask_gemini(prompt, preferred=preferred_browser)
        if tool == "browser_interact":
            return vega_browser.browser_open_and_interact(
                url=str(args.get("url") or ""),
                action=str(args.get("action") or "open"),
                text=str(args.get("text") or ""),
                selector=str(args.get("selector") or ""),
                label=str(args.get("label") or ""),
                preferred=preferred_browser,
            )
        if tool == "file_list":
            return vega_files.list_directory(str(args.get("path") or "~"))
        if tool == "file_search":
            hits = vega_files.search_user_files(str(args.get("query") or ""), limit=5)
            if not hits:
                return {"ok": False, "executed": True, "message": f"I couldn't find '{args.get('query')}'."}
            context["last_file_path"] = hits[0]
            return {"ok": True, "executed": True, "hits": hits,
                    "message": f"Found {len(hits)} match(es): {os.path.basename(hits[0])}."}
        if tool == "file_read":
            target = str(args.get("path") or context.get("last_file_path") or "")
            abs_path, err = _resolve_file_target(target)
            if not abs_path:
                return {"ok": False, "executed": False, "message": err}
            res = vega_files.read_user_file(abs_path)
            if res.get("ok"):
                context["last_file_path"] = res["path"]
                context["last_file_text"] = res.get("text", "")
            return res
        if tool == "file_create_folder":
            return vega_files.create_folder(vega_files.resolve_folder_alias(str(args.get("path") or "")))
        if tool == "file_create":
            return vega_files.create_or_write_file(
                vega_files.resolve_folder_alias(str(args.get("path") or "")),
                str(args.get("content") or ""),
                confirmed=False,
            )
        if tool == "file_move":
            src = vega_files.resolve_folder_alias(str(args.get("src") or ""))
            dst = vega_files.resolve_folder_alias(str(args.get("dst") or ""))
            return vega_files.rename_or_move_path(src, dst, confirmed=False)
        if tool == "file_delete":
            target = vega_files.resolve_folder_alias(str(args.get("path") or ""))
            return vega_files.delete_to_recycle_bin(target, confirmed=False)
        if tool == "ide_open":
            return vega_ide.open_in_ide(
                str(args.get("ide") or "vscode"),
                target=args.get("target"),
                line=args.get("line"),
            )
        if tool == "ide_dev_cmd":
            return vega_ide.run_workspace_dev_command(
                str(args.get("action") or "git_status"),
                project=str(args.get("project") or "mybot"),
            )
        if tool == "ide_handoff_prompt":
            return vega_ide.handoff_prompt_to_ide(
                str(args.get("ide") or "antigravity"),
                str(args.get("prompt") or ""),
            )
        return {"ok": False, "executed": False, "message": f"Unknown tool: {tool}"}

    def _build_step_confirm_closure(self, tool: str, res: Dict[str, Any], args: Dict[str, Any]):
        if tool == "file_create":
            return lambda: self._confirm_write_file(res.get("path", args.get("path", "")), str(args.get("content") or ""))
        if tool == "file_move":
            return lambda: self._confirm_move(res.get("src", args.get("src", "")), res.get("dst", args.get("dst", "")))
        if tool == "file_delete":
            return lambda: self._confirm_delete(res.get("path", args.get("path", "")))
        return None

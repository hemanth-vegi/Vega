"""Vega's safe browser automation layer (Phase 8).

Supports two tiers with zero shell invocation and strict loopback-only CDP:

* Tier A (instant deep-link fallback): opens Gmail compose URLs (never sends),
  Gemini, GitHub, YouTube, and localhost URLs in Brave / Edge / Chrome or the
  default browser. Always works even when CDP port 9222 is closed.
* Tier B (live Playwright CDP): attaches to a user-started Brave / Edge / Chrome
  instance strictly on ``http://127.0.0.1:9222`` using a dedicated profile under
  ``%LOCALAPPDATA%\\Vega\\cdp_profile`` (never touches ``app_profile*`` or
  ``.env``). Never downloads Playwright's bundled Chromium and never clicks Send
  on an email without explicit confirmation.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger("vega.browser")

IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

CDP_HOST = "127.0.0.1"
CDP_PORT = 9222
CDP_URL = f"http://{CDP_HOST}:{CDP_PORT}"

QUICK_WEB_APPS: Dict[str, str] = {
    "gmail": "https://mail.google.com/",
    "gemini": "https://gemini.google.com/app",
    "github": "https://github.com/",
    "youtube": "https://www.youtube.com/",
    "chatgpt": "https://chatgpt.com/",
    "claude": "https://claude.ai/new",
}

_BLOCKED_SCHEMES = ("file:", "javascript:", "data:", "chrome:", "edge:", "brave:", "about:", "vbscript:")
_RISKY_CLICK_WORDS = re.compile(
    r"\b(?:send|delete|remove|trash|purchase|buy\s+now|pay(?:\s+now)?|submit\s+order|checkout|confirm\s+payment)\b",
    re.I,
)


def _receipt(ok: bool, message: str, executed: Optional[bool] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": bool(ok),
        "executed": bool(ok) if executed is None else bool(executed),
        "message": message,
        "detail": extra.pop("detail", message),
    }
    out.update(extra)
    return out


def get_cdp_profile_dir() -> str:
    """Dedicated CDP browser profile path outside git and outside app_profile*."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Vega", "cdp_profile")


def is_safe_url(url: str) -> bool:
    """Allow only http/https web URLs (including loopback localhost URLs)."""
    raw = str(url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        return False
    low = raw.lower()
    if low.startswith(_BLOCKED_SCHEMES):
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return bool(parsed.netloc)


def _normalize_target_url(app_or_url: str) -> Optional[str]:
    raw = str(app_or_url or "").strip()
    if not raw:
        return None
    key = raw.lower()
    if key in QUICK_WEB_APPS:
        return QUICK_WEB_APPS[key]
    if re.match(r"^(?:localhost|127\.0\.0\.1)(?::\d{1,5})?(?:/.*)?$", key):
        candidate = "http://" + raw
        return candidate if is_safe_url(candidate) else None
    if re.match(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/.*)?$", key):
        candidate = "https://" + raw
        return candidate if is_safe_url(candidate) else None
    return raw if is_safe_url(raw) else None


def find_cdp_browser_executable(preferred: str = "brave") -> Tuple[Optional[str], Optional[str]]:
    """Locate an installed Brave / Edge / Chrome executable without spawning a shell."""
    try:
        from vega_control import find_browser_executable
    except ImportError:
        return None, None
    order = []
    for candidate in (preferred, "brave", "edge", "chrome"):
        name = str(candidate or "").strip().lower()
        if name and name not in order:
            order.append(name)
    for name in order:
        exe = find_browser_executable(name)
        if exe:
            return name, exe
    return None, None


def is_cdp_available(port: int = CDP_PORT, timeout: float = 0.6) -> bool:
    """True when loopback CDP endpoint responds with HTTP 200 JSON on 127.0.0.1."""
    url = f"http://{CDP_HOST}:{int(port)}/json/version"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(url, method="GET")
        with opener.open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return False
            data = json.loads(resp.read(65536).decode("utf-8", "replace"))
            return isinstance(data, dict)
    except Exception:
        return False


def _get_sync_playwright():
    """Lazy import so CI tests can mock Playwright without launching a browser."""
    from playwright.sync_api import sync_playwright
    return sync_playwright


def _connect_cdp(pw: Any, cdp_url: str = CDP_URL):
    """Attach strictly to loopback CDP and reuse the existing default context."""
    target = str(cdp_url or "").strip()
    if not target.startswith(f"http://{CDP_HOST}:"):
        raise ValueError(f"Refusing non-loopback CDP endpoint: {target}")
    browser = pw.chromium.connect_over_cdp(target)
    contexts = getattr(browser, "contexts", None) or []
    context = contexts[0] if contexts else browser.new_context()
    return browser, context


def _reuse_or_open_page(context: Any, url_match: str, open_url: str):
    pages = list(getattr(context, "pages", None) or [])
    for page in pages:
        current = str(getattr(page, "url", "") or "").lower()
        if url_match.lower() in current:
            return page, False
    page = context.new_page()
    page.goto(open_url, wait_until="domcontentloaded", timeout=20000)
    return page, True


# --------------------------------------------------------------------------- Tier A helpers
def build_gmail_compose_url(to: str = "", subject: str = "", body: str = "") -> str:
    """Build Gmail's official compose deep-link URL (never auto-sends)."""
    params = [("view", "cm"), ("fs", "1")]
    if to:
        params.append(("to", str(to).strip()))
    if subject:
        params.append(("su", str(subject).strip()))
    if body:
        params.append(("body", str(body).strip()))
    return "https://mail.google.com/mail/?" + urllib.parse.urlencode(
        params, quote_via=urllib.parse.quote
    )


def open_url_in_preferred_browser(url: str, preferred: str = "brave") -> Dict[str, Any]:
    """Open a validated URL in Brave/Edge/Chrome or the default browser (shell=False)."""
    if not is_safe_url(url):
        return _receipt(
            False,
            "I won't open that URL because only http/https web links are allowed.",
            status="blocked",
            url=url,
        )
    browser_name, exe = find_cdp_browser_executable(preferred)
    if IS_WINDOWS and exe:
        try:
            subprocess.Popen([exe, url], shell=False, creationflags=NO_WINDOW)
            label = browser_name.title() if browser_name else "browser"
            return _receipt(
                True,
                f"Opened {url} in {label}.",
                url=url,
                browser=browser_name,
                mode="deep_link",
            )
        except OSError as exc:
            logger.debug("Browser launch failed, falling back to webbrowser: %s", exc)
    try:
        opened = bool(webbrowser.open(url))
    except Exception as exc:
        return _receipt(False, f"I couldn't open the browser: {exc}", url=url, browser=browser_name)
    if opened:
        return _receipt(
            True,
            f"Opened {url} in your browser.",
            url=url,
            browser=browser_name or "default",
            mode="deep_link",
        )
    return _receipt(False, f"I couldn't open {url}.", url=url, browser=browser_name)


def open_web_app(app_or_url: str, preferred: str = "brave") -> Dict[str, Any]:
    """Open Gmail, Gemini, GitHub, YouTube, or any safe localhost/https URL."""
    url = _normalize_target_url(app_or_url)
    if not url:
        return _receipt(
            False,
            f"I couldn't open '{app_or_url}' because it isn't a known web app or safe http/https URL.",
            status="invalid_url",
        )
    receipt = open_url_in_preferred_browser(url, preferred=preferred)
    if receipt["ok"] and str(app_or_url or "").strip().lower() in QUICK_WEB_APPS:
        nice = str(app_or_url).strip().title()
        receipt["message"] = f"Opened {nice} in {str(receipt.get('browser') or 'your browser').title()}."
        receipt["detail"] = receipt["message"]
    return receipt


def generate_email_draft(
    topic: str,
    to: str = "",
    context_text: str = "",
    llm_callable: Optional[Callable[[str, str], str]] = None,
) -> Tuple[str, str]:
    """Generate a friendly (subject, body) draft via LLM with deterministic template fallback."""
    clean_topic = re.sub(r"\s+", " ", str(topic or "").strip()) or "Quick note"
    recipient = str(to or "").strip()
    greeting_name = recipient.split("@", 1)[0].replace(".", " ").replace("_", " ").strip().title() if "@" in recipient else recipient
    greeting = f"Hi {greeting_name}," if greeting_name else "Hi,"
    context_snippet = str(context_text or "").strip()[:3000]

    if callable(llm_callable):
        system_prompt = (
            "Write a clear, warm, concise email draft. "
            "Reply with ONLY valid JSON: {\"subject\": \"...\", \"body\": \"...\"}. "
            "Never add unrelated background goals, certifications, or unsolicited details."
        )
        user_prompt = f"Recipient: {recipient or 'unspecified'}\nTopic: {clean_topic}"
        if context_snippet:
            user_prompt += f"\n\nReference context:\n{context_snippet}"
        try:
            raw = str(llm_callable(user_prompt, system_prompt) or "")
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I).strip()
            match = re.search(r"\{.*\}", cleaned, re.S)
            data = json.loads(match.group(0) if match else cleaned)
            subj = str(data.get("subject") or "").strip()
            body = str(data.get("body") or "").strip()
            if subj and body:
                return subj[:160], body[:4000]
        except Exception as exc:
            logger.debug("Email draft LLM fallback triggered: %s", exc)

    subject = clean_topic[:1].upper() + clean_topic[1:]
    if len(subject) > 100:
        subject = subject[:97].rstrip() + "..."
    body_lines = [
        greeting,
        "",
        f"I'm reaching out regarding {clean_topic}.",
    ]
    if context_snippet:
        excerpt = re.sub(r"\s+", " ", context_snippet)[:500]
        body_lines.extend(["", f"Here are the key details: {excerpt}"])
    body_lines.extend(["", "Please let me know if you need anything else from my side.", "", "Best regards,"])
    return subject, "\n".join(body_lines)


# --------------------------------------------------------------------------- Tier B CDP actions
def launch_automation_browser(
    preferred: str = "brave",
    port: int = CDP_PORT,
    start_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Launch Brave (or Edge/Chrome) bound strictly to 127.0.0.1:<port> with a dedicated profile."""
    browser_name, exe = find_cdp_browser_executable(preferred)
    if not exe:
        return _receipt(
            False,
            "I couldn't find Brave, Edge, or Chrome installed to start the automation browser.",
            status="missing_browser",
        )
    profile_dir = get_cdp_profile_dir()
    if "app_profile" in profile_dir.lower():
        return _receipt(
            False,
            "Refusing to launch automation browser with an app_profile directory.",
            status="blocked",
        )
    try:
        os.makedirs(profile_dir, exist_ok=True)
    except OSError as exc:
        return _receipt(False, f"I couldn't prepare the CDP browser profile folder: {exc}", status="error")

    safe_start = start_url if (start_url and is_safe_url(start_url)) else None
    cmd = [
        exe,
        f"--remote-debugging-port={int(port)}",
        f"--remote-debugging-address={CDP_HOST}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
    ]
    if safe_start:
        cmd.append(safe_start)
    try:
        subprocess.Popen(cmd, shell=False, creationflags=NO_WINDOW)
    except OSError as exc:
        return _receipt(False, f"I couldn't start the automation browser: {exc}", status="error")

    label = (browser_name or "browser").title()
    msg = (
        f"Started {label} for automation on http://{CDP_HOST}:{int(port)} "
        f"using its own profile ({profile_dir}). Sign in once there and I can drive Gmail and Gemini tabs for you."
    )
    return _receipt(
        True,
        msg,
        browser=browser_name,
        cdp_url=f"http://{CDP_HOST}:{int(port)}",
        profile_dir=profile_dir,
        command=cmd,
    )


def browser_draft_gmail(
    to: str = "",
    subject: str = "",
    body: str = "",
    preferred: str = "brave",
    port: int = CDP_PORT,
) -> Dict[str, Any]:
    """Draft an email in Gmail via CDP if available, else Tier A deep link. NEVER clicks Send."""
    clean_to = str(to or "").strip()
    clean_subject = str(subject or "").strip()
    clean_body = str(body or "").strip()
    cdp_url = f"http://{CDP_HOST}:{int(port)}"

    if is_cdp_available(port=port):
        try:
            sync_playwright = _get_sync_playwright()
            with sync_playwright() as pw:
                _browser, context = _connect_cdp(pw, cdp_url=cdp_url)
                page, _created = _reuse_or_open_page(
                    context, "mail.google.com", "https://mail.google.com/mail/u/0/#inbox"
                )
                page.bring_to_front()
                compose = page.locator('div[gh="cm"], [role="button"][gh="cm"], [aria-label*="Compose"]').first
                compose.click(timeout=10000)
                if clean_to:
                    to_box = page.locator(
                        'input[aria-label*="To" i], input[peoplekit-id], textarea[name="to"]'
                    ).first
                    to_box.click(timeout=8000)
                    to_box.fill(clean_to)
                    try:
                        to_box.press("Enter")
                    except Exception:
                        pass
                if clean_subject:
                    subj_box = page.locator('input[name="subjectbox"], input[aria-label*="Subject" i]').first
                    subj_box.fill(clean_subject, timeout=8000)
                if clean_body:
                    body_box = page.locator(
                        'div[aria-label*="Message Body" i], div[role="textbox"][g_editable="true"], div[contenteditable="true"][aria-label*="Body" i]'
                    ).first
                    body_box.click(timeout=8000)
                    body_box.fill(clean_body)
            return _receipt(
                True,
                "Drafted that email and opened it in Gmail — give it a quick look before hitting send.",
                mode="cdp",
                sent=False,
                to=clean_to,
                subject=clean_subject,
                body=clean_body,
                cdp_url=cdp_url,
            )
        except Exception as exc:
            logger.debug("CDP Gmail draft failed, falling back to deep link: %s", exc)

    compose_url = build_gmail_compose_url(to=clean_to, subject=clean_subject, body=clean_body)
    opened = open_url_in_preferred_browser(compose_url, preferred=preferred)
    if opened["ok"]:
        msg = (
            "Drafted that email and opened it in Gmail — give it a quick look before hitting send. "
            f"(Tip: say 'start automation browser' if you want me to automate Gmail tabs directly on {CDP_HOST}:{int(port)}.)"
        )
        return _receipt(
            True,
            msg,
            mode="deep_link",
            sent=False,
            url=compose_url,
            to=clean_to,
            subject=clean_subject,
            body=clean_body,
            browser=opened.get("browser"),
            cdp_hint=True,
        )
    return _receipt(
        False,
        f"I prepared the draft for '{clean_to or 'recipient'}' but couldn't open your browser: {opened['message']}",
        mode="deep_link",
        sent=False,
        url=compose_url,
        to=clean_to,
        subject=clean_subject,
        body=clean_body,
    )


def browser_send_gmail_draft(confirmed: bool = False, port: int = CDP_PORT) -> Dict[str, Any]:
    """Strictly confirmation-gated send of the currently open Gmail draft."""
    if not confirmed:
        return _receipt(
            False,
            "Send the current Gmail draft?",
            executed=False,
            status="needs_confirmation",
            action="send_gmail",
            sent=False,
        )
    if not is_cdp_available(port=port):
        return _receipt(
            False,
            f"I can't send the draft because the automation browser isn't connected on {CDP_HOST}:{int(port)}. "
            "Say 'start automation browser' first, or click Send directly in Gmail.",
            status="cdp_unavailable",
            sent=False,
        )
    cdp_url = f"http://{CDP_HOST}:{int(port)}"
    try:
        sync_playwright = _get_sync_playwright()
        with sync_playwright() as pw:
            _browser, context = _connect_cdp(pw, cdp_url=cdp_url)
            page, created = _reuse_or_open_page(
                context, "mail.google.com", "https://mail.google.com/mail/u/0/#drafts"
            )
            if created:
                return _receipt(
                    False,
                    "No open Gmail draft tab was found, so I didn't send anything.",
                    status="no_draft",
                    sent=False,
                )
            send_btn = page.locator(
                'div[role="button"][data-tooltip^="Send"], button[aria-label^="Send"], [aria-label^="Send "]'
            ).first
            send_btn.click(timeout=8000)
        return _receipt(True, "Sent your Gmail draft.", mode="cdp", sent=True, cdp_url=cdp_url)
    except Exception as exc:
        return _receipt(False, f"I couldn't click Send in Gmail: {exc}", status="error", sent=False)


def browser_ask_gemini(
    prompt: str,
    preferred: str = "brave",
    port: int = CDP_PORT,
) -> Dict[str, Any]:
    """Submit a user-requested prompt to Gemini via CDP, or fall back cleanly when port 9222 is closed."""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        return _receipt(False, "Tell me what you'd like me to ask Gemini.", status="empty_prompt")

    gemini_url = QUICK_WEB_APPS["gemini"]
    cdp_url = f"http://{CDP_HOST}:{int(port)}"
    if is_cdp_available(port=port):
        try:
            sync_playwright = _get_sync_playwright()
            with sync_playwright() as pw:
                _browser, context = _connect_cdp(pw, cdp_url=cdp_url)
                page, _created = _reuse_or_open_page(context, "gemini.google.com", gemini_url)
                page.bring_to_front()
                box = page.locator(
                    'div.ql-editor, rich-textarea [contenteditable="true"], [aria-label*="prompt" i], textarea'
                ).first
                box.click(timeout=10000)
                box.fill(clean_prompt)
                try:
                    send_btn = page.locator(
                        'button[aria-label*="Send" i], button[aria-label*="Submit" i], button.send-button'
                    ).first
                    if send_btn.count() > 0:
                        send_btn.click(timeout=4000)
                    else:
                        box.press("Enter")
                except Exception:
                    box.press("Enter")
            return _receipt(
                True,
                "Opened Gemini and submitted your prompt — check the Gemini tab for the response.",
                mode="cdp",
                url=gemini_url,
                prompt=clean_prompt,
                cdp_url=cdp_url,
            )
        except Exception as exc:
            logger.debug("CDP Gemini submit failed, falling back to browser open: %s", exc)

    copied = False
    try:
        import vega_system
        copied = bool(vega_system.copy_to_clipboard(clean_prompt).get("ok"))
    except Exception:
        copied = False
    opened = open_url_in_preferred_browser(gemini_url, preferred=preferred)
    hint = f"Say 'start automation browser' and I can type and submit prompts directly on {CDP_HOST}:{int(port)}."
    if opened["ok"]:
        copy_note = " and copied your prompt to the clipboard" if copied else ""
        msg = f"Opened Gemini in your browser{copy_note} (automation port {int(port)} isn't open). {hint}"
        return _receipt(
            True,
            msg,
            mode="fallback",
            url=gemini_url,
            prompt=clean_prompt,
            copied=copied,
            cdp_hint=True,
            browser=opened.get("browser"),
        )
    return _receipt(
        False,
        f"I couldn't reach {CDP_HOST}:{int(port)} or open Gemini: {opened['message']}",
        mode="fallback",
        url=gemini_url,
        prompt=clean_prompt,
        copied=copied,
        cdp_hint=True,
    )


def browser_open_and_interact(
    url: str,
    action: str = "open",
    text: str = "",
    selector: str = "",
    label: str = "",
    preferred: str = "brave",
    port: int = CDP_PORT,
    confirmed: bool = False,
) -> Dict[str, Any]:
    """Open a safe URL and optionally read visible text, fill an input, or click a labeled control."""
    target_url = _normalize_target_url(url)
    if not target_url:
        return _receipt(
            False,
            f"I won't open '{url}' because only http/https web URLs are allowed.",
            status="blocked",
        )
    act = str(action or "open").strip().lower()
    if act not in ("open", "read", "fill", "click"):
        return _receipt(False, f"Unsupported browser action: '{act}'.", status="invalid_action")

    if act == "click" and not confirmed:
        check_target = f"{label} {selector}".strip()
        if _RISKY_CLICK_WORDS.search(check_target):
            return _receipt(
                False,
                f"Clicking '{label or selector}' looks like a sensitive action. Go ahead?",
                executed=False,
                status="needs_confirmation",
                action="browser_click",
                url=target_url,
                label=label,
            )

    if act == "open" and not is_cdp_available(port=port):
        return open_url_in_preferred_browser(target_url, preferred=preferred)

    if not is_cdp_available(port=port):
        opened = open_url_in_preferred_browser(target_url, preferred=preferred)
        return _receipt(
            False,
            f"I opened {target_url}, but '{act}' needs the automation browser on {CDP_HOST}:{int(port)}. "
            "Say 'start automation browser' to connect it.",
            executed=False,
            status="cdp_unavailable",
            mode="fallback",
            url=target_url,
            browser_opened=opened.get("ok", False),
            cdp_hint=True,
        )

    cdp_url = f"http://{CDP_HOST}:{int(port)}"
    try:
        import vega_system
        sync_playwright = _get_sync_playwright()
        with sync_playwright() as pw:
            _browser, context = _connect_cdp(pw, cdp_url=cdp_url)
            host_part = urllib.parse.urlparse(target_url).netloc or target_url
            page, _created = _reuse_or_open_page(context, host_part, target_url)
            page.bring_to_front()
            title = str(page.title() or "").strip()
            if act == "open":
                return _receipt(True, f"Opened {title or target_url}.", mode="cdp", url=target_url, title=title)
            if act == "read":
                raw_text = str(page.locator("body").inner_text(timeout=8000) or "")
                safe_text = vega_system.redact_secrets(raw_text).strip()[:4000]
                return _receipt(
                    True,
                    f"Read '{title or target_url}' ({len(safe_text)} characters).",
                    mode="cdp",
                    url=target_url,
                    title=title,
                    text=safe_text,
                )
            if act == "fill":
                loc = page.locator(selector).first if selector else page.get_by_label(label).first
                loc.fill(str(text or ""), timeout=8000)
                return _receipt(
                    True,
                    f"Filled '{label or selector}' on {title or target_url}.",
                    mode="cdp",
                    url=target_url,
                    title=title,
                )
            if act == "click":
                loc = page.locator(selector).first if selector else page.get_by_role("button", name=label).first
                loc.click(timeout=8000)
                return _receipt(
                    True,
                    f"Clicked '{label or selector}' on {title or target_url}.",
                    mode="cdp",
                    url=target_url,
                    title=title,
                )
    except Exception as exc:
        return _receipt(False, f"Browser interaction failed on {target_url}: {exc}", status="error", url=target_url)

    return _receipt(False, "No browser action ran.", status="error", url=target_url)

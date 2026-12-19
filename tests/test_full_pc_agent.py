"""Deterministic, fully mocked unit tests for Phase 8 — Full PC Agent.

Zero live browser launches, zero live OS/file mutations outside TemporaryDirectory(),
and zero secret/profile reads.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import vega_agent_planner
import vega_agents
import vega_browser
import vega_control
import vega_files
import vega_ide
import vega_system
from tools import workspace_bridge
from vega_core import Vega


def _make_brain():
    brain = Vega.__new__(Vega)
    brain.cfg = {"apps": {}, "sites": {"gmail": "https://mail.google.com", "gemini": "https://gemini.google.com/app"}, "browser": "brave", "smart_commands": False}
    brain.diary_mode = False
    brain.is_locked = False
    brain.active_doc = None
    brain.pending_action = None
    brain.pending_attempts = 0
    brain.pending_source = None
    brain.pending_again = None
    brain.pending_question = None
    brain.last_action = None
    brain.last_files = None
    brain._source = "laptop"
    brain._last_raw = ""
    brain.my_words = mock.Mock(return_value={})
    brain.load_contacts = mock.Mock(return_value={})
    brain.list_docs = mock.Mock(return_value=[])
    brain.chat = mock.Mock(return_value={"text": "Mocked friendly reply."})
    return brain


def _make_fake_playwright(existing_url="https://mail.google.com/mail/u/0/#inbox"):
    """Build a minimal Playwright sync_playwright() mock reusing browser.contexts[0]."""
    page = mock.MagicMock()
    page.url = existing_url
    page.title.return_value = "Gmail"
    locator = mock.MagicMock()
    locator.first = locator
    locator.count.return_value = 1
    locator.inner_text.return_value = "Visible page text"
    page.locator.return_value = locator
    page.get_by_label.return_value = locator
    page.get_by_role.return_value = locator

    context = mock.MagicMock()
    context.pages = [page]
    context.new_page.return_value = page

    browser = mock.MagicMock()
    browser.contexts = [context]

    pw = mock.MagicMock()
    pw.chromium.connect_over_cdp.return_value = browser

    cm = mock.MagicMock()
    cm.__enter__.return_value = pw
    cm.__exit__.return_value = False

    sync_pw = mock.Mock(return_value=cm)
    return sync_pw, pw, browser, context, page, locator


class TestBrowserAutomation(unittest.TestCase):
    def test_gmail_compose_url_builder_and_url_safety(self):
        url = vega_browser.build_gmail_compose_url(
            to="prof@uni.edu",
            subject="NOC Request",
            body="Hi Professor,\nPlease share the NOC.",
        )
        parsed = urllib.parse.urlparse(url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "mail.google.com")
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["view"], ["cm"])
        self.assertEqual(qs["fs"], ["1"])
        self.assertEqual(qs["to"], ["prof@uni.edu"])
        self.assertEqual(qs["su"], ["NOC Request"])
        self.assertIn("Please share the NOC.", qs["body"][0])

        self.assertTrue(vega_browser.is_safe_url("https://gemini.google.com/app"))
        self.assertTrue(vega_browser.is_safe_url("http://127.0.0.1:47632"))
        self.assertTrue(vega_browser.is_safe_url("http://localhost:3000/test"))
        self.assertFalse(vega_browser.is_safe_url("file:///C:/Windows/win.ini"))
        self.assertFalse(vega_browser.is_safe_url("javascript:alert(1)"))

    def test_cdp_gmail_draft_attaches_loopback_and_never_sends(self):
        sync_pw, pw, _browser, _context, page, locator = _make_fake_playwright(
            "https://mail.google.com/mail/u/0/#inbox"
        )
        with mock.patch.object(vega_browser, "is_cdp_available", return_value=True), \
             mock.patch.object(vega_browser, "_get_sync_playwright", return_value=sync_pw):
            res = vega_browser.browser_draft_gmail(
                to="prof@uni.edu",
                subject="NOC update",
                body="Hello Professor, checking on my NOC.",
            )
        self.assertTrue(res["ok"])
        self.assertTrue(res["executed"])
        self.assertEqual(res["mode"], "cdp")
        self.assertFalse(res["sent"])
        pw.chromium.connect_over_cdp.assert_called_once_with("http://127.0.0.1:9222")
        pw.chromium.launch.assert_not_called()
        page.bring_to_front.assert_called_once()
        # Ensure Send selector was never queried
        queried = " ".join(str(c) for c in page.locator.call_args_list).lower()
        self.assertNotIn('data-tooltip^="send"', queried)
        self.assertNotIn('aria-label^="send"', queried)
        self.assertTrue(locator.fill.called)

    def test_send_gmail_draft_is_strictly_confirmation_gated(self):
        with mock.patch.object(vega_browser, "is_cdp_available", return_value=True):
            res = vega_browser.browser_send_gmail_draft(confirmed=False)
        self.assertFalse(res["ok"])
        self.assertFalse(res["executed"])
        self.assertFalse(res["sent"])
        self.assertEqual(res["status"], "needs_confirmation")

    def test_launch_automation_browser_uses_loopback_dedicated_profile_no_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = os.path.join(tmp, "Vega", "cdp_profile")
            with mock.patch.object(vega_browser, "find_cdp_browser_executable", return_value=("brave", r"C:\Brave\brave.exe")), \
                 mock.patch.object(vega_browser, "get_cdp_profile_dir", return_value=profile), \
                 mock.patch("subprocess.Popen") as popen:
                res = vega_browser.launch_automation_browser()
        self.assertTrue(res["ok"])
        self.assertTrue(res["executed"])
        args, kwargs = popen.call_args
        cmd = args[0]
        self.assertIs(kwargs.get("shell"), False)
        self.assertIn("--remote-debugging-port=9222", cmd)
        self.assertIn("--remote-debugging-address=127.0.0.1", cmd)
        self.assertNotIn("0.0.0.0", " ".join(cmd))
        self.assertIn(f"--user-data-dir={profile}", cmd)
        self.assertNotIn("app_profile", " ".join(cmd).lower())

    def test_gemini_prompt_cdp_and_closed_port_fallback(self):
        sync_pw, pw, _browser, _context, page, locator = _make_fake_playwright("https://gemini.google.com/app")
        with mock.patch.object(vega_browser, "is_cdp_available", return_value=True), \
             mock.patch.object(vega_browser, "_get_sync_playwright", return_value=sync_pw):
            res = vega_browser.browser_ask_gemini("Write a Kubernetes Deployment YAML")
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "cdp")
        pw.chromium.connect_over_cdp.assert_called_once_with("http://127.0.0.1:9222")
        locator.fill.assert_called_once_with("Write a Kubernetes Deployment YAML")
        page.bring_to_front.assert_called_once()

        # Closed port 9222 -> clean Tier A fallback with 1-line CDP hint
        with mock.patch.object(vega_browser, "is_cdp_available", return_value=False), \
             mock.patch.object(vega_browser, "open_url_in_preferred_browser",
                               return_value={"ok": True, "executed": True, "browser": "brave", "message": "Opened"}) as opener, \
             mock.patch.object(vega_system, "copy_to_clipboard", return_value={"ok": True, "message": "Copied"}):
            fallback = vega_browser.browser_ask_gemini("Explain PodDisruptionBudget")
        self.assertTrue(fallback["ok"])
        self.assertEqual(fallback["mode"], "fallback")
        self.assertTrue(fallback.get("cdp_hint"))
        self.assertIn("start automation browser", fallback["message"].lower())
        opener.assert_called_once_with("https://gemini.google.com/app", preferred="brave")

    def test_vega_handle_routes_gmail_gemini_and_start_browser(self):
        brain = _make_brain()
        with mock.patch.object(vega_browser, "browser_draft_gmail",
                               return_value={"ok": True, "executed": True, "mode": "deep_link", "sent": False,
                                             "message": "Drafted that email and opened it in Gmail."}) as draft_fn, \
             mock.patch.object(vega_browser, "browser_ask_gemini",
                               return_value={"ok": True, "executed": True, "mode": "fallback",
                                             "message": "Opened Gemini in your browser."}) as gemini_fn, \
             mock.patch.object(vega_browser, "launch_automation_browser",
                               return_value={"ok": True, "executed": True,
                                             "message": "Started Brave for automation on http://127.0.0.1:9222."}) as launch_fn:
            r_gmail = brain.handle("open gmail and draft a mail to prof@uni.edu about my NOC")
            r_gemini = brain.handle("open gemini and ask for a Kubernetes deployment prompt")
            r_cdp = brain.handle("start automation browser")

        self.assertTrue(r_gmail["executed"])
        self.assertFalse(r_gmail["sent"])
        draft_fn.assert_called_once()
        self.assertTrue(r_gemini["executed"])
        gemini_fn.assert_called_once()
        self.assertTrue(r_cdp["executed"])
        launch_fn.assert_called_once()


class TestFullSafeFileAccess(unittest.TestCase):
    def test_hard_denylist_blocks_secrets_os_dirs_and_browser_profiles(self):
        blocked_samples = [
            r"C:\Users\demo\workspace\.env",
            r"C:\Users\demo\workspace\.env.local",
            r"C:\Users\demo\workspace\local_data\personal.json",
            r"C:\Windows\System32\drivers\etc\hosts",
            r"C:\Program Files\SomeApp\config.txt",
            r"C:\Program Files (x86)\Other\file.txt",
            r"C:\ProgramData\Secret\data.ini",
            r"C:\Users\demo\workspace\app_profile\Cookies",
            r"C:\Users\demo\workspace\app_profile_v3\Login Data",
            r"C:\Users\demo\AppData\Local\BraveSoftware\Brave-Browser\User Data\Default\Cookies",
            r"C:\Users\demo\AppData\Local\Google\Chrome\User Data\Default\Login Data",
            r"C:\Users\demo\AppData\Local\Microsoft\Edge\User Data\Default\Web Data",
            r"C:\Users\demo\server.pem",
            r"C:\Users\demo\private.key",
            r"C:\Users\demo\cert.pfx",
            r"C:\Users\demo\keystore.p12",
        ]
        for path in blocked_samples:
            with self.subTest(path=path):
                self.assertTrue(vega_files.is_path_blocked(path), f"vega_files must block {path}")
                self.assertFalse(vega_files.is_path_allowed(path), f"vega_files must disallow {path}")
                self.assertTrue(vega_system.is_blocked_path(path), f"vega_system must block {path}")
                read_res = vega_files.read_user_file(path)
                self.assertFalse(read_res["ok"])
                self.assertEqual(read_res["status"], "blocked")

    def test_list_read_text_and_pdf_and_create_new_file_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "notes_dir")
            folder_res = vega_files.create_folder(sub)
            self.assertTrue(folder_res["ok"])
            self.assertTrue(os.path.isdir(sub))

            note_path = os.path.join(sub, "hello.txt")
            write_res = vega_files.create_or_write_file(note_path, "Hello Phase 8!")
            self.assertTrue(write_res["ok"])
            self.assertEqual(write_res["status"], "created")

            list_res = vega_files.list_directory(sub)
            self.assertTrue(list_res["ok"])
            self.assertEqual([e["name"] for e in list_res["entries"]], ["hello.txt"])

            read_res = vega_files.read_user_file(note_path)
            self.assertTrue(read_res["ok"])
            self.assertEqual(read_res["text"], "Hello Phase 8!")

            pdf_path = os.path.join(sub, "sample.pdf")
            with open(pdf_path, "wb") as f:
                f.write(b"%PDF-1.4")
            with mock.patch("tools.pdf_reader.extract_pdf",
                            return_value={"text": "Extracted PDF body", "truncated": False, "error": None}):
                pdf_res = vega_files.read_user_file(pdf_path)
            self.assertTrue(pdf_res["ok"])
            self.assertIn("Extracted PDF body", pdf_res["text"])

    def test_overwrite_move_and_recycle_bin_delete_are_confirmation_gated(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "draft.txt")
            moved = os.path.join(tmp, "renamed.txt")
            vega_files.create_or_write_file(target, "original")

            # Overwrite gated
            brain = _make_brain()
            ask_ow = brain.handle(f"create file {target} with updated content")
            self.assertTrue(ask_ow.get("confirm"))
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "original")
            brain.handle("no")
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "original")

            brain.handle(f"create file {target} with updated content")
            done_ow = brain.handle("yes")
            self.assertTrue(done_ow["executed"])
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "updated content")

            # Move/rename gated
            ask_mv = brain.handle(f"rename {target} to {moved}")
            self.assertTrue(ask_mv.get("confirm"))
            self.assertTrue(os.path.exists(target))
            done_mv = brain.handle("yes")
            self.assertTrue(done_mv["executed"])
            self.assertTrue(os.path.exists(moved))

            # Delete gated and routed through Win32 Recycle Bin (never permanent unlink)
            with mock.patch.object(vega_files, "_win32_recycle_bin", return_value=(True, "moved to Recycle Bin")) as recycle:
                ask_del = brain.handle(f"delete file {moved}")
                self.assertTrue(ask_del.get("confirm"))
                recycle.assert_not_called()
                done_del = brain.handle("yes")
                self.assertTrue(done_del["executed"])
                recycle.assert_called_once_with(moved)


class TestIDEControl(unittest.TestCase):
    def test_antigravity_skips_uninstaller_and_respects_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag_dir = os.path.join(tmp, "Programs", "antigravity")
            os.makedirs(ag_dir, exist_ok=True)
            uninstaller = os.path.join(ag_dir, "Uninstall Antigravity.exe")
            with open(uninstaller, "w", encoding="utf-8") as f:
                f.write("stub")

            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), \
                 mock.patch("shutil.which", return_value=None):
                self.assertIsNone(vega_ide.discover_ide("antigravity"))
                self.assertTrue(vega_ide.is_uninstaller_path(uninstaller))

            # Priority 2: Antigravity.exe
            ag_exe = os.path.join(ag_dir, "Antigravity.exe")
            with open(ag_exe, "w", encoding="utf-8") as f:
                f.write("stub")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), \
                 mock.patch("shutil.which", return_value=None):
                self.assertEqual(vega_ide.discover_ide("antigravity"), ag_exe)

            # Priority 1: Antigravity IDE.exe wins over Antigravity.exe
            ag_ide_dir = os.path.join(tmp, "Programs", "Antigravity IDE")
            os.makedirs(ag_ide_dir, exist_ok=True)
            ag_ide_exe = os.path.join(ag_ide_dir, "Antigravity IDE.exe")
            with open(ag_ide_exe, "w", encoding="utf-8") as f:
                f.write("stub")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), \
                 mock.patch("shutil.which", return_value=None):
                self.assertEqual(vega_ide.discover_ide("antigravity"), ag_ide_exe)

    def test_open_ide_goto_line_no_shell_and_pill_topmost(self):
        topmost = mock.Mock(return_value=True)
        prev_cb = vega_system._PILL_TOPMOST_CALLBACK
        vega_system.set_pill_topmost_callback(topmost)
        try:
            with mock.patch.object(vega_ide, "discover_ide", return_value=r"C:\AG\Antigravity IDE.exe"), \
                 mock.patch("subprocess.Popen") as popen:
                res = vega_ide.open_in_ide("antigravity", target="vega_system.py", line=120)
        finally:
            vega_system.set_pill_topmost_callback(prev_cb)

        self.assertTrue(res["ok"])
        self.assertTrue(res["executed"])
        args, kwargs = popen.call_args
        self.assertIs(kwargs.get("shell"), False)
        self.assertEqual(args[0][0], r"C:\AG\Antigravity IDE.exe")
        self.assertEqual(args[0][1], "--goto")
        self.assertTrue(args[0][2].endswith("vega_system.py:120"))
        topmost.assert_called_once()

    def test_allowlisted_dev_commands_and_prompt_handoff(self):
        fake_proc = mock.Mock(returncode=0, stdout=" M vega_core.py", stderr="")
        with mock.patch("subprocess.run", return_value=fake_proc) as run_fn:
            ok = vega_ide.run_workspace_dev_command("git_status", "mybot")
            blocked = vega_ide.run_workspace_dev_command("format_c_drive", "mybot")

        self.assertTrue(ok["ok"])
        self.assertIs(run_fn.call_args.kwargs.get("shell"), False)
        self.assertEqual(run_fn.call_args.args[0], ["git", "status", "--short"])
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "blocked")

        topmost = mock.Mock(return_value=True)
        prev_cb = vega_system._PILL_TOPMOST_CALLBACK
        vega_system.set_pill_topmost_callback(topmost)
        try:
            with mock.patch.object(vega_system, "copy_to_clipboard", return_value={"ok": True, "message": "Copied"}), \
                 mock.patch.object(vega_ide, "_focus_ide_via_pywinauto",
                                   return_value={"ok": True, "executed": True, "message": "Focused Antigravity."}):
                handoff = vega_ide.handoff_prompt_to_ide("antigravity", "Refactor this helper cleanly")
        finally:
            vega_system.set_pill_topmost_callback(prev_cb)
        self.assertTrue(handoff["ok"])
        self.assertTrue(handoff["copied"])
        self.assertTrue(handoff["focused"])
        topmost.assert_called()

    def test_workspace_bridge_supports_phase8_ide_actions(self):
        with mock.patch.object(vega_ide, "discover_ide", return_value=r"C:\VSCode\code.cmd"), \
             mock.patch("subprocess.Popen") as popen:
            vs = workspace_bridge.execute_workspace_action("open_vscode", {"path": "."})
        self.assertTrue(vs["ok"])
        self.assertIs(popen.call_args.kwargs.get("shell"), False)

        with mock.patch.object(vega_ide, "open_in_ide", return_value={"ok": True, "executed": True, "message": "Opened"}) as open_fn:
            ag = workspace_bridge.execute_workspace_action("open_antigravity", {"path": "."})
            vi = workspace_bridge.execute_workspace_action("open_vega_ide", {"path": "."})
        self.assertTrue(ag["ok"])
        self.assertTrue(vi["ok"])
        self.assertEqual(open_fn.call_count, 2)


class TestFriendlyPlanner(unittest.TestCase):
    def test_agents_module_reexports_desktop_planner(self):
        self.assertIs(vega_agents.DesktopAgentPlanner, vega_agent_planner.DesktopAgentPlanner)
        self.assertEqual(vega_agents.MAX_PLANNER_STEPS, 6)

    def test_multistep_read_file_then_draft_gmail_passes_context(self):
        brain = _make_brain()
        planner = vega_agent_planner.DesktopAgentPlanner()
        with tempfile.TemporaryDirectory() as tmp:
            notes = os.path.join(tmp, "noc_notes.txt")
            with open(notes, "w", encoding="utf-8") as f:
                f.write("Student ID 12345 requesting NOC for summer internship.")
            with mock.patch.object(vega_browser, "browser_draft_gmail",
                                   return_value={"ok": True, "executed": True, "mode": "deep_link",
                                                 "sent": False, "message": "Drafted in Gmail."}) as draft_fn:
                res = planner.execute_plan(
                    brain,
                    [
                        {"tool": "file_read", "args": {"path": notes}},
                        {"tool": "browser_draft_gmail", "args": {"to": "prof@uni.edu", "topic": "NOC request"}},
                    ],
                )
        self.assertTrue(res["executed"])
        self.assertEqual(len(res["receipts"]), 2)
        self.assertTrue(all(r["executed"] for r in res["receipts"]))
        self.assertIn("12345", draft_fn.call_args.kwargs["body"])
        self.assertNotIn("rhcsa", res["text"].lower())

    def test_multistep_read_file_and_open_ide_honest_failure_receipt(self):
        brain = _make_brain()
        planner = vega_agent_planner.DesktopAgentPlanner()
        with mock.patch.object(vega_ide, "open_in_ide",
                               return_value={"ok": False, "executed": False, "message": "I couldn't find VS Code."}):
            res = planner.execute_plan(
                brain,
                [
                    {"tool": "file_read", "args": {"path": os.path.abspath("vega_core.py")}},
                    {"tool": "ide_open", "args": {"ide": "vscode", "target": "vega_core.py"}},
                ],
            )
        self.assertFalse(res["executed"])
        self.assertEqual(len(res["receipts"]), 2)
        self.assertTrue(res["receipts"][0]["ok"])
        self.assertFalse(res["receipts"][1]["ok"])
        self.assertIn("couldn't find vs code", res["text"].lower())

    def test_multistep_confirmation_halt_and_no_rhcsa_leakage(self):
        brain = _make_brain()
        planner = vega_agent_planner.DesktopAgentPlanner()
        with tempfile.TemporaryDirectory() as tmp:
            existing = os.path.join(tmp, "keep.txt")
            with open(existing, "w", encoding="utf-8") as f:
                f.write("safe")
            res = planner.execute_plan(
                brain,
                [
                    {"tool": "file_delete", "args": {"path": existing}},
                    {"tool": "ide_open", "args": {"ide": "vscode", "target": "vega_core.py"}},
                ],
            )
        self.assertTrue(res.get("confirm"))
        self.assertIn("paused until you confirm", res["text"].lower())
        self.assertNotIn("rhcsa", res["text"].lower())

    def test_zero_unsafe_shell_or_wildcard_bind_in_phase8_modules(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        bad_shell = "shell=" + "True"
        bad_os = "os." + "system("
        for rel in (
            "vega_browser.py",
            "vega_files.py",
            "vega_ide.py",
            "vega_agent_planner.py",
            "vega_system.py",
            "vega_control.py",
            os.path.join("tools", "workspace_bridge.py"),
        ):
            with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn(bad_shell, src, rel)
            self.assertNotIn(bad_os, src, rel)
            self.assertNotIn("0.0.0.0", src, rel)


if __name__ == "__main__":
    unittest.main()

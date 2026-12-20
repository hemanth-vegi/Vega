"""Deterministic CI-safe unit tests for Vega's Phase 5 Safe System Control Layer."""

import ctypes
import os
import sys
import tempfile
import types
import unittest
from ctypes import wintypes
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import vega_context
import vega_control
import vega_system
from vega_core import Vega


def _make_brain():
    brain = Vega.__new__(Vega)
    brain.cfg = {"apps": {}, "sites": {}, "browser": "brave", "smart_commands": False}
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
    brain.my_words = mock.Mock(return_value={})
    brain.load_contacts = mock.Mock(return_value={})
    brain.list_docs = mock.Mock(return_value=[])
    brain.chat = mock.Mock(side_effect=AssertionError("chat must not run for system commands"))
    return brain


class TestSendInputAndSMTC(unittest.TestCase):
    def test_win64_input_struct_is_40_bytes(self):
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(vega_system.INPUT), 40)
            self.assertEqual(vega_system.INPUT_SIZE, 40)
        else:
            self.assertEqual(ctypes.sizeof(vega_system.INPUT), 28)

    def test_send_key_receipt_reports_honest_failure_when_csent_is_zero(self):
        fake_user32 = mock.Mock()
        fake_user32.SendInput.return_value = 0
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_input_user32", return_value=fake_user32):
            receipt = vega_system.send_key_receipt(vega_control.VK_MEDIA_PLAY_PAUSE, times=1)
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["cSent"], 0)
        self.assertIn("cSent=0/2", receipt["error"])
        self.assertEqual(fake_user32.SendInput.call_args.args[2], ctypes.sizeof(vega_system.INPUT))

    def test_send_key_receipt_succeeds_when_csent_matches(self):
        fake_user32 = mock.Mock()
        fake_user32.SendInput.return_value = 2
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_input_user32", return_value=fake_user32):
            receipt = vega_system.send_key_receipt(vega_control.VK_MEDIA_PLAY_PAUSE, times=1)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["cSent"], 2)

    def test_smtc_next_disabled_reports_honest_non_skip_without_sendinput(self):
        class FakeControls:
            is_next_enabled = False
            is_previous_enabled = False

        class FakePlayback:
            playback_status = 4
            controls = FakeControls()

        class FakeSession:
            source_app_user_model_id = "Brave.exe"

            def get_playback_info(self):
                return FakePlayback()

            async def try_skip_next_async(self):
                raise AssertionError("try_skip_next_async must not be called when is_next_enabled is False")

        class FakeManager:
            def get_current_session(self):
                return FakeSession()

            def get_sessions(self):
                return [FakeSession()]

        class FakeSMTC:
            @staticmethod
            async def request_async():
                return FakeManager()

        fake_mod = types.SimpleNamespace(GlobalSystemMediaTransportControlsSessionManager=FakeSMTC)
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0"}), \
             mock.patch.object(vega_system.importlib, "import_module", return_value=fake_mod), \
             mock.patch.object(vega_control, "_send_key") as send_key:
            receipt = vega_control.send_media_key_receipt("media_next")
            self.assertFalse(receipt["ok"])
            self.assertEqual(receipt["reason"], "no_next")
            self.assertIn("no next track", receipt["message"].lower())
            send_key.assert_not_called()

            brain = _make_brain()
            out = brain.handle("next song", source="laptop")
            self.assertIn("no next track", out["text"].lower())
            self.assertNotIn("Skipped to the next track.", out["text"])
            self.assertFalse(out.get("executed"))
            send_key.assert_not_called()


class TestVolumeAndBrightness(unittest.TestCase):
    def test_volume_english_and_tenglish_receipts(self):
        brain = _make_brain()
        with mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "set_system_volume", return_value=(True, True, "verified at 65%")) as setter, \
             mock.patch.object(vega_control, "_key", return_value=True) as key_fn:
            for phrase in ("volume 65", "keep the volume to 65", "set volume to 65%", "volume 65 pettu"):
                out = brain.handle(phrase, source="laptop")
                self.assertIn("65%", out["text"])
                self.assertTrue(out.get("executed"))
                self.assertEqual(out.get("source_label"), "VEGA")
            self.assertEqual(setter.call_count, 4)

            for phrase in ("volume up", "volume down", "volume penchu", "volume tagginchu", "mute", "unmute", "sound off chey"):
                out = brain.handle(phrase, source="laptop")
                self.assertTrue(out.get("executed"), phrase)
                self.assertEqual(out.get("source_label"), "VEGA", phrase)
            self.assertGreaterEqual(key_fn.call_count, 7)

    def test_brightness_clamping_and_injection_rejection(self):
        self.assertEqual(vega_system.clamp_brightness(0), 0)
        self.assertEqual(vega_system.clamp_brightness(100), 100)
        self.assertEqual(vega_system.clamp_brightness(150), 100)
        self.assertEqual(vega_system.clamp_brightness(-25), 0)
        self.assertEqual(vega_system.clamp_brightness("80%"), 80)
        self.assertIsNone(vega_system.clamp_brightness("50; calc.exe"))
        self.assertIsNone(vega_system.clamp_brightness("$(whoami)"))
        self.assertIsNone(vega_system.clamp_brightness("abc"))
        self.assertIsNone(vega_system.clamp_brightness(True))

        self.assertEqual(vega_system.parse_brightness("brightness 150"), ("set", 100))
        self.assertEqual(vega_system.parse_brightness("set brightness to 45"), ("set", 45))
        self.assertEqual(vega_system.parse_brightness("brightness penchu"), ("step", 10))
        self.assertEqual(vega_system.parse_brightness("brightness tagginchu"), ("step", -10))
        self.assertIsNone(vega_system.parse_brightness("brightness 50; rm -rf /"))

    def test_brightness_wmi_no_shell_and_external_monitor_message(self):
        brain = _make_brain()
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_sbc", return_value=None), \
             mock.patch.object(vega_system, "_run_powershell", side_effect=[(0, "OK"), (0, "80")]) as ps:
            out = brain.handle("set brightness to 80", source="laptop")
        self.assertTrue(out.get("executed"))
        self.assertIn("80%", out["text"])
        self.assertEqual(out.get("source_label"), "VEGA")
        self.assertIn("WmiMonitorBrightnessMethods", ps.call_args_list[0].args[0])

        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_sbc", return_value=None), \
             mock.patch.object(vega_system, "_run_powershell", return_value=(3, "UNSUPPORTED")):
            out = brain.handle("brightness 60", source="laptop")
        self.assertFalse(out.get("executed"))
        self.assertIn("external monitors", out["text"].lower())


class TestClipboardRedaction(unittest.TestCase):
    def test_clipboard_redacts_secrets_and_caps_400_chars(self):
        secret_blob = (
            "key1=" + "AIza" + "SyDummySecretValue1234567890abcd "
            "key2=" + "gsk_" + "abcdefghijklmnopqrstuvwxyz1234 "
            "key3=" + "sk-" + "proj-abcdefghijklmnopqrstuvwxyz1234 "
            "key4=" + "ghp_" + "1234567890abcdefghijklmnopqrstuvwx "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
            + ("hello " * 100)
        )
        brain = _make_brain()
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_read_clipboard_raw", return_value=secret_blob):
            for phrase in ("read clipboard", "clipboard lo em undi"):
                out = brain.handle(phrase, source="laptop")
                self.assertTrue(out.get("executed"))
                for leak in ("AIzaSy", "gsk_", "sk-proj-", "ghp_", "eyJhbGci"):
                    self.assertNotIn(leak, out["text"])
                self.assertIn("[REDACTED]", out["text"])
                self.assertIn("more characters not shown", out["text"])

    def test_copy_to_clipboard_preserves_case_and_verifies_readback(self):
        brain = _make_brain()
        stored = {"val": ""}

        def fake_write(val):
            stored["val"] = val
            return True

        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_write_clipboard_raw", side_effect=fake_write), \
             mock.patch.object(vega_system, "_read_clipboard_raw", side_effect=lambda: stored["val"]):
            out = brain.handle("copy Hello Vega 123 to clipboard", source="laptop")
        self.assertTrue(out.get("executed"))
        self.assertEqual(stored["val"], "Hello Vega 123")
        self.assertIn("Hello Vega 123", out["text"])


class TestPowerAndLockConfirmationGate(unittest.TestCase):
    def test_lock_sleep_shutdown_restart_all_require_yes_no_confirmation(self):
        for phrase in ("lock pc", "lock screen", "sleep", "shutdown", "restart"):
            with self.subTest(phrase=phrase):
                brain = _make_brain()
                with mock.patch.object(vega_control, "IS_WINDOWS", True), \
                     mock.patch.object(vega_system, "IS_WINDOWS", True), \
                     mock.patch.object(vega_system, "lock_workstation",
                                       return_value={"ok": True, "message": "Locking your laptop."}) as lock_fn, \
                     mock.patch.object(vega_system, "power_action",
                                       return_value={"ok": True, "message": "ok"}) as power_fn:
                    ask = brain.handle(phrase, source="laptop")
                    self.assertTrue(ask.get("confirm"), f"{phrase} must require confirmation")
                    lock_fn.assert_not_called()
                    power_fn.assert_not_called()

                    cancel = brain.handle("no", source="laptop")
                    self.assertIn("cancelled", cancel["text"].lower())
                    lock_fn.assert_not_called()
                    power_fn.assert_not_called()

                    ask2 = brain.handle(phrase, source="laptop")
                    self.assertTrue(ask2.get("confirm"))
                    confirm = brain.handle("yes", source="laptop")
                    self.assertTrue(confirm.get("executed"))
                    if "lock" in phrase:
                        lock_fn.assert_called_once_with()
                    else:
                        power_fn.assert_called_once()


class TestWindowManagementAndPillTopMost(unittest.TestCase):
    def _fake_user32(self, foreground_hwnd=202, iconic=False, zoomed=False):
        u = mock.Mock()
        u.IsWindow.return_value = True
        u.IsWindowVisible.return_value = True
        u.IsIconic.return_value = iconic
        u.IsZoomed.return_value = zoomed
        u.GetWindow.return_value = 0
        u.GetWindowLongW.return_value = 0
        u.ShowWindow.return_value = True
        u.BringWindowToTop.return_value = True
        u.SetForegroundWindow.return_value = True
        u.GetForegroundWindow.return_value = foreground_hwnd
        u.MonitorFromWindow.return_value = 1

        def fill_monitor(_mon, info_ptr):
            info = ctypes.cast(info_ptr, ctypes.POINTER(vega_system._MonitorInfo)).contents
            info.rcWork = wintypes.RECT(0, 0, 1920, 1040)
            return True

        def fill_rect(_hwnd, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 0, 0, 960, 1040
            return True

        u.GetMonitorInfoW.side_effect = fill_monitor
        u.SetWindowPos.return_value = True
        u.GetWindowRect.side_effect = fill_rect
        return u

    def test_list_open_windows_english_and_tenglish(self):
        brain = _make_brain()
        fake_windows = [
            {"hwnd": 201, "title": "main.py - Visual Studio Code", "process_name": "Code.exe", "process_id": 1001},
            {"hwnd": 202, "title": "Docs - Brave", "process_name": "brave.exe", "process_id": 1002},
        ]
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "list_open_windows", return_value=fake_windows):
            for phrase in ("what windows are open?", "open apps enti?"):
                out = brain.handle(phrase, source="laptop")
                self.assertTrue(out.get("executed"))
                self.assertIn("Visual Studio Code", out["text"])
                self.assertIn("Brave", out["text"])

    def test_switch_to_window_restores_minimized_and_reasserts_pill_topmost(self):
        brain = _make_brain()
        fake_windows = [
            {"hwnd": 301, "title": "app.py - Visual Studio Code", "process_name": "Code.exe", "process_id": 99999},
        ]
        u = self._fake_user32(foreground_hwnd=301, iconic=True)
        topmost = mock.Mock(return_value=True)
        prev_cb = vega_system._PILL_TOPMOST_CALLBACK
        vega_system.set_pill_topmost_callback(topmost)
        try:
            with mock.patch.object(vega_system, "IS_WINDOWS", True), \
                 mock.patch.object(vega_system, "_user32", return_value=u), \
                 mock.patch.object(vega_system, "list_open_windows", return_value=fake_windows), \
                 mock.patch.object(vega_context, "_window_details", return_value=fake_windows[0]), \
                 mock.patch.object(vega_system.time, "sleep"):
                out = brain.handle("vs code ki switch chey", source="laptop")
            self.assertTrue(out.get("executed"))
            self.assertIn("Visual Studio Code", out["text"])
            # SW_RESTORE = 9 for minimized window
            self.assertEqual(u.ShowWindow.call_args.args[1], 9)
            topmost.assert_called_once_with()
        finally:
            vega_system.set_pill_topmost_callback(prev_cb)

    def test_snap_left_targets_fresh_active_window_and_preserves_pill_topmost(self):
        brain = _make_brain()
        active = {"hwnd": 401, "title": "Docs - Brave", "process_name": "brave.exe", "process_id": 88888}
        u = self._fake_user32(foreground_hwnd=401)
        topmost = mock.Mock(return_value=True)
        prev_cb = vega_system._PILL_TOPMOST_CALLBACK
        vega_system.set_pill_topmost_callback(topmost)
        try:
            with mock.patch.object(vega_system, "IS_WINDOWS", True), \
                 mock.patch.object(vega_system, "_user32", return_value=u), \
                 mock.patch.object(vega_context, "get_fresh_active_window", return_value=active), \
                 mock.patch.object(vega_context, "_window_details", return_value=active):
                out = brain.handle("snap left", source="laptop")
            self.assertTrue(out.get("executed"))
            self.assertIn("left half", out["text"].lower())
            topmost.assert_called_once_with()
        finally:
            vega_system.set_pill_topmost_callback(prev_cb)

    def test_arrange_window_refuses_vega_own_window(self):
        own_ctx = {"hwnd": 501, "title": "Vega Pill", "process_name": "python.exe", "process_id": os.getpid()}
        u = self._fake_user32(foreground_hwnd=501)
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32", return_value=u), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value=own_ctx), \
             mock.patch.object(vega_context, "_window_details", return_value=own_ctx):
            receipt = vega_system.arrange_window("minimize")
        self.assertFalse(receipt["ok"])
        u.ShowWindow.assert_not_called()

    def test_minimize_named_window_gemini_and_tenglish_and_pronoun_followup(self):
        brain = _make_brain()
        gemini_win = {"hwnd": 601, "title": "Gemini - Brave", "process_name": "brave.exe", "process_id": 77777}
        u = self._fake_user32(foreground_hwnd=601, iconic=True)
        topmost = mock.Mock(return_value=True)
        prev_cb = vega_system._PILL_TOPMOST_CALLBACK
        vega_system.set_pill_topmost_callback(topmost)
        try:
            with mock.patch.object(vega_system, "IS_WINDOWS", True), \
                 mock.patch.object(vega_system, "_user32", return_value=u), \
                 mock.patch.object(vega_system, "list_open_windows", return_value=[gemini_win]), \
                 mock.patch.object(vega_context, "_window_details", return_value=gemini_win):
                for phrase in ("Minimize Gemini", "gemini minimize chey", "You to minimize it"):
                    out = brain.handle(phrase, source="laptop")
                    self.assertTrue(out.get("executed"), phrase)
                    self.assertIn("Minimized", out["text"], phrase)
                    self.assertIn("Gemini", out["text"], phrase)
                    self.assertEqual(u.ShowWindow.call_args.args[1], 6)
            self.assertEqual(topmost.call_count, 3)
        finally:
            vega_system.set_pill_topmost_callback(prev_cb)

    def test_maximize_restore_and_minimize_all_windows(self):
        brain = _make_brain()
        brave_win = {"hwnd": 701, "title": "Docs - Brave", "process_name": "brave.exe", "process_id": 7010}
        code_win = {"hwnd": 702, "title": "main.py - Visual Studio Code", "process_name": "Code.exe", "process_id": 7020}

        # Maximize Brave
        u_max = self._fake_user32(foreground_hwnd=701, iconic=False, zoomed=True)
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32", return_value=u_max), \
             mock.patch.object(vega_system, "list_open_windows", return_value=[brave_win, code_win]), \
             mock.patch.object(vega_context, "_window_details", return_value=brave_win):
            out_max = brain.handle("maximize brave", source="laptop")
        self.assertTrue(out_max.get("executed"))
        self.assertIn("Maximized", out_max["text"])
        self.assertEqual(u_max.ShowWindow.call_args.args[1], 3)

        # Restore VS Code
        u_res = self._fake_user32(foreground_hwnd=702, iconic=False, zoomed=False)
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32", return_value=u_res), \
             mock.patch.object(vega_system, "list_open_windows", return_value=[brave_win, code_win]), \
             mock.patch.object(vega_context, "_window_details", return_value=code_win):
            out_res = brain.handle("restore vs code", source="laptop")
        self.assertTrue(out_res.get("executed"))
        self.assertIn("Restored", out_res["text"])
        self.assertEqual(u_res.ShowWindow.call_args.args[1], 9)

        # Minimize all
        iconic_state = {701: False, 702: False}
        u_all = self._fake_user32(foreground_hwnd=701)
        u_all.IsIconic.side_effect = lambda h: iconic_state.get(h.value, False)
        def fake_show(h, cmd):
            if cmd == 6:
                iconic_state[h.value] = True
            return True
        u_all.ShowWindow.side_effect = fake_show
        details_map = {701: brave_win, 702: code_win}
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32", return_value=u_all), \
             mock.patch.object(vega_system, "list_open_windows", return_value=[brave_win, code_win]), \
             mock.patch.object(vega_context, "_window_details", side_effect=lambda _u, hwnd: details_map.get(hwnd)):
            out_all = brain.handle("minimize all", source="laptop")
        self.assertTrue(out_all.get("executed"))
        self.assertIn("Minimized 2 windows", out_all["text"])

    def test_pronoun_minimize_asks_clarification_when_no_target_window(self):
        brain = _make_brain()
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value=None):
            out = brain.handle("You to minimize it", source="laptop")
        self.assertFalse(out.get("executed"))
        self.assertIn("Which window should I minimize?", out["text"])

    def test_non_window_minimize_phrases_do_not_hijack_chat(self):
        for phrase in ("minimize latency", "maximize profit for my startup", "restore database backup"):
            self.assertFalse(vega_system.is_system_phrase(phrase), phrase)
            self.assertFalse(vega_control.is_system_command(phrase), phrase)


class TestSafeFileSearchAndOpen(unittest.TestCase):
    def test_file_search_denylist_depth_limit_and_tenglish(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Safe files
            resume = os.path.join(tmp, "Demo_Resume.pdf")
            with open(resume, "w", encoding="utf-8") as f:
                f.write("resume")
            # Blocked directories and secret files
            for rel in (
                ".env",
                ".env.local",
                "server.pem",
                "private.key",
                "cert.pfx",
                "keystore.p12",
                os.path.join("local_data", "resume_secret.txt"),
                os.path.join(".git", "resume_config"),
                os.path.join("node_modules", "resume_pkg.js"),
                os.path.join(".venv", "resume_env.py"),
                os.path.join("__pycache__", "resume.pyc"),
            ):
                p = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    f.write("secret")
            # Beyond max_depth=4
            deep = os.path.join(tmp, "a", "b", "c", "d", "e", "deep_resume.pdf")
            os.makedirs(os.path.dirname(deep), exist_ok=True)
            with open(deep, "w", encoding="utf-8") as f:
                f.write("deep")

            hits = vega_system.safe_search_files("resume", roots=[tmp])
            self.assertEqual(hits, [resume])

            self.assertEqual(vega_system.safe_search_files("env", roots=[tmp]), [])
            self.assertEqual(vega_system.safe_search_files("server", roots=[tmp]), [])
            self.assertEqual(vega_system.safe_search_files("private", roots=[tmp]), [])

            brain = _make_brain()
            with mock.patch.object(vega_system, "default_search_roots", return_value=[tmp]):
                out_en = brain.handle("find my resume", source="laptop")
                out_te = brain.handle("resume file ekkada undi?", source="laptop")
            self.assertIn("Demo_Resume.pdf", out_en["text"])
            self.assertIn("Demo_Resume.pdf", out_te["text"])

    def test_blocked_secret_unconditionally_refused_and_executables_require_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = os.path.join(tmp, ".env")
            ps1_file = os.path.join(tmp, "deploy_helper.ps1")
            bat_file = os.path.join(tmp, "runner.bat")
            exe_file = os.path.join(tmp, "installer.exe")
            txt_file = os.path.join(tmp, "notes_demo.txt")
            for p in (env_file, ps1_file, bat_file, exe_file, txt_file):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("data")

            with mock.patch.object(vega_system, "IS_WINDOWS", True), \
                 mock.patch("os.startfile", create=True) as startfile:
                blocked = vega_system.open_path_safe(env_file, confirmed=True)
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["status"], "blocked")

                for risky in (ps1_file, bat_file, exe_file):
                    r = vega_system.open_path_safe(risky, confirmed=False)
                    self.assertFalse(r["ok"])
                    self.assertEqual(r["status"], "needs_confirmation")
                startfile.assert_not_called()

                brain = _make_brain()
                with mock.patch.object(vega_system, "default_search_roots", return_value=[tmp]):
                    refused = brain.handle("open file .env", source="laptop")
                    self.assertFalse(refused.get("executed"))
                    self.assertIn("won't", refused["text"].lower())

                    ask = brain.handle("open file deploy_helper", source="laptop")
                    self.assertTrue(ask.get("confirm"))
                    startfile.assert_not_called()

                    ok = brain.handle("yes", source="laptop")
                    self.assertTrue(ok.get("executed"))
                    startfile.assert_called_once_with(ps1_file)


class TestMultiStepChainingAndSafety(unittest.TestCase):
    def test_english_and_tenglish_multistep_chaining(self):
        brain = _make_brain()
        with mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "send_media_key", return_value=True) as media_fn, \
             mock.patch.object(vega_system, "switch_to_window",
                               return_value={"ok": True, "message": "Switched to Visual Studio Code."}) as switch_fn:
            out = brain.handle("pause song and switch to vs code", source="laptop")
        self.assertTrue(out.get("executed"))
        media_fn.assert_called_once_with("media_play_pause")
        switch_fn.assert_called_once_with("vs code")

        with mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "set_system_volume", return_value=(True, True, "verified at 50%")) as vol_fn, \
             mock.patch.object(brain, "open_thing", return_value={"text": "Opening Brave.", "say": "Opening Brave."}) as open_fn:
            out_te = brain.handle("volume 50 petti brave open chey", source="laptop")
        self.assertTrue(out_te.get("executed"))
        vol_fn.assert_called_once_with(50)
        open_fn.assert_called_once()

    def test_chain_halts_safely_before_confirmation_gated_action(self):
        brain = _make_brain()
        with mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "set_system_volume", return_value=(True, True, "verified at 50%")) as vol_fn, \
             mock.patch.object(vega_system, "lock_workstation") as lock_fn, \
             mock.patch.object(brain, "open_thing") as open_fn:
            out = brain.handle("volume 50 petti lock pc and open brave", source="laptop")
        self.assertTrue(out.get("confirm"))
        self.assertFalse(out.get("executed"))
        vol_fn.assert_called_once_with(50)
        lock_fn.assert_not_called()
        open_fn.assert_not_called()
        self.assertIn("Not run (waiting for your yes/no)", out["text"])

    def test_chain_rejects_more_than_four_steps(self):
        brain = _make_brain()
        with mock.patch.object(vega_control, "_key") as key_fn:
            out = brain.handle("mute and unmute and mute and unmute and mute", source="laptop")
        self.assertFalse(out.get("executed"))
        self.assertIn("up to 4 steps", out["text"])
        key_fn.assert_not_called()

    def test_zero_unsafe_shell_primitives_in_system_modules(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("vega_system.py", "vega_control.py", "vega_context.py"):
            with open(os.path.join(root, name), "r", encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("shell=" + "True", src, name)
            self.assertNotIn("os." + "system(", src, name)


if __name__ == "__main__":
    unittest.main()

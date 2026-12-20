"""Focused unit tests for targeted P0/P1 wiring and safety fixes."""

import importlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import bottle

import vega_core
from vega_core import Vega
from vega_practice_lab import PracticeLab
from voice import friend_voice


class _FakeDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 20, 10, 0, 0)


class TestSkillPrecedenceAndHijackGuards(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name

        def _fake_here(*parts):
            return os.path.join(self.tmpdir, *parts)

        self._here_patch = patch.object(vega_core, "here", side_effect=_fake_here)
        self._dt_patch = patch.object(vega_core, "datetime", _FakeDatetime)
        self._here_patch.start()
        self._dt_patch.start()
        self.vega = Vega()

    def tearDown(self):
        self._dt_patch.stop()
        self._here_patch.stop()
        self._tmp.cleanup()

    def test_skill_names_precedence_order(self):
        names = list(Vega.SKILL_NAMES)
        for earlier in ("reminders", "todo", "notebook", "diary_command"):
            for later in ("internships", "projects_command", "time_and_date", "tracking"):
                with self.subTest(earlier=earlier, later=later):
                    self.assertLess(names.index(earlier), names.index(later))

    def test_reminder_beats_internships_projects_and_tracking(self):
        with patch.object(self.vega, "internship_links", side_effect=AssertionError("internships must not run")), \
                patch.object(self.vega, "fresh_internship_news", side_effect=AssertionError("internships must not run")), \
                patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            out = self.vega.handle("remind me at 5 pm to apply for devops internship and finish today's task")

        self.assertIn("5:00 PM", out["text"])
        self.assertIn("apply for devops internship", out["text"].lower())

        # Direct skill guards also reject reminder phrases
        self.assertIsNone(self.vega.internships("remind me to check internships", "remind me to check internships"))
        self.assertIsNone(self.vega.tracking("remind me about today's task", "remind me about today's task"))

    def test_internships_requires_explicit_intent(self):
        self.assertIsNone(self.vega.internships("how do i prepare for devops internships", "how do i prepare for devops internships"))
        self.assertIsNone(self.vega.internships("tips for fresher jobs", "tips for fresher jobs"))
        with patch.object(self.vega, "internship_links", return_value=[("Test", "https://example.com")]), \
                patch.object(self.vega, "fresh_internship_news", return_value=[]):
            self.vega._source = "phone"
            out = self.vega.internships("show devops internships", "show devops internships")
        self.assertIsNotNone(out)
        self.assertIn("Live internship searches", out["text"])

    def test_tech_questions_not_hijacked_by_weather_laptop_or_lablog(self):
        # Weather
        self.assertIsNone(self.vega.weather("what is llm temperature", "what is LLM temperature"))
        self.assertIsNone(self.vega.weather("revenue forecast for q4", "revenue forecast for Q4"))
        self.assertIsNone(self.vega.weather("explain softmax temperature", "explain softmax temperature"))

        # Laptop status
        self.assertIsNone(self.vega.laptop_status("what is cpu scheduling", "what is CPU scheduling"))
        self.assertIsNone(self.vega.laptop_status("ram vs rom", "RAM vs ROM"))
        self.assertIsNone(self.vega.laptop_status("explain virtual memory", "explain virtual memory"))

        # Lab Log
        with patch.object(self.vega, "load_plan", return_value={"weeks": [{"days": []}]}), \
                patch.object(self.vega, "today_index", return_value=0), \
                patch.object(self.vega, "learn_text", side_effect=AssertionError("lablog must not hijack Docker question")):
            self.assertIsNone(self.vega.lablog_command("how do i learn docker", "how do I learn Docker"))


class TestPendingStateAndOllamaFastPath(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name

        def _fake_here(*parts):
            return os.path.join(self.tmpdir, *parts)

        self._here_patch = patch.object(vega_core, "here", side_effect=_fake_here)
        self._dt_patch = patch.object(vega_core, "datetime", _FakeDatetime)
        self._here_patch.start()
        self._dt_patch.start()
        self.vega = Vega()

    def tearDown(self):
        self._dt_patch.stop()
        self._here_patch.stop()
        self._tmp.cleanup()

    def test_pending_reminder_cleared_by_command_alarm_list_and_question(self):
        cases = [
            "open notepad",
            "set an alarm for 6 am",
            "show my reminders",
            "what is python?",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.vega.pending_reminder = {
                    "when": _FakeDatetime(2026, 12, 20, 14, 0, 0),
                    "expires": time.time() + 180,
                    "source": "laptop",
                }
                self.vega._source = "laptop"
                res = self.vega.check_pending_reminder(text.lower(), text)
                self.assertIsNone(res)
                self.assertIsNone(self.vega.pending_reminder)

        # Short noun label like "gym" is still accepted as the reminder text
        self.vega.pending_reminder = {
            "when": _FakeDatetime(2026, 12, 20, 14, 0, 0),
            "expires": time.time() + 180,
            "source": "laptop",
        }
        self.vega._source = "laptop"
        res = self.vega.check_pending_reminder("gym", "gym")
        self.assertIsNotNone(res)
        self.assertIn("gym", res["text"].lower())
        self.assertIsNone(self.vega.pending_reminder)

    def test_pending_learn_define_cleared_by_reminder_or_question(self):
        for text in ("remind me at 6 pm to read", "how does docker networking work?"):
            with self.subTest(text=text):
                self.vega.pending_learn_skill = {
                    "stage": "define",
                    "request": "turbo mode",
                    "trigger": "turbo mode",
                    "source": "laptop",
                    "expires": time.time() + 300,
                }
                self.vega._source = "laptop"
                res = self.vega.check_pending_learn_skill(text.lower(), text)
                self.assertIsNone(res)
                self.assertIsNone(self.vega.pending_learn_skill)

    def test_check_confirm_clears_pending_action_on_broadened_new_command(self):
        called = []
        self.vega.pending_action = (lambda: called.append(True), time.time() + 30)
        self.vega._source = "laptop"
        res = self.vega.check_confirm("remind me at 6 pm to eat")
        self.assertIsNone(res)
        self.assertIsNone(self.vega.pending_action)
        self.assertEqual(called, [])

    def test_ollama_fast_path_does_not_double_execute_last_action(self):
        calls = []

        def fake_last_action():
            calls.append(1)
            return {"text": "Closed it.", "say": "Closed it."}

        self.vega.last_action = (fake_last_action, time.time(), "close notepad")
        with patch.object(self.vega, "chat", side_effect=AssertionError("chat must not run for last_action follow-up")):
            out = self.vega.handle("do it", preferred_provider="ollama", mode="chat")

        self.assertEqual(len(calls), 1, "last_action must execute exactly once")
        self.assertEqual(out["text"], "Closed it.")

    def test_has_active_pending_state_includes_pending_memory(self):
        self.assertFalse(self.vega._has_active_pending_state())
        self.vega.pending_memory = ("likes dark theme", time.time() + 300)
        self.assertTrue(self.vega._has_active_pending_state())

    def test_ollama_fast_path_respects_learned_macro(self):
        self.vega._save_learned_macro("morning check", "what time is it", "morning check")
        with patch.object(self.vega, "chat", side_effect=AssertionError("Ollama fast-path must not bypass learned macro")):
            out = self.vega.handle("morning check", preferred_provider="ollama", mode="chat")
        self.assertIn("10:00 AM", out["text"])


class TestLockSafetyVoiceBypassAndModeSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")

    def test_locked_reset_data_and_mutating_routes_return_423(self):
        saved_locked = self.webview.S["locked"]
        try:
            self.webview.S["locked"] = True
            blocked = [
                ("POST", "/api/settings/reset_data"),
                ("POST", "/api/settings/lock_on_start"),
                ("POST", "/api/career/github/sync"),
                ("POST", "/api/career/resume/analyze-jd"),
                ("POST", "/api/settings/persona"),
            ]
            for method, path in blocked:
                with self.subTest(method=method, path=path):
                    mock_req = MagicMock()
                    mock_req.method = method
                    mock_req.path = path
                    with patch.object(self.webview, "request", mock_req):
                        with self.assertRaises(bottle.HTTPResponse) as ctx:
                            self.webview.protect_locked_api()
                        self.assertEqual(ctx.exception.status_code, 423)
                        payload = json.loads(ctx.exception.body)
                        self.assertTrue(payload["locked"])
        finally:
            self.webview.S["locked"] = saved_locked

    def test_reset_data_error_sets_status_500_without_type_error(self):
        mock_req = MagicMock()
        mock_req.method = "POST"
        mock_resp = MagicMock()
        with patch.object(self.webview, "request", mock_req), \
                patch.object(self.webview, "response", mock_resp), \
                patch("scripts.reset_vega_data.reset_all_data", side_effect=RuntimeError("boom")):
            raw = self.webview.settings_reset_data_endpoint()
        self.assertEqual(mock_resp.status, 500)
        data = json.loads(raw)
        self.assertEqual(data["status"], "error")
        self.assertIn("boom", data["message"])

    def test_silence_hallucination_allow_short_and_new_single_words(self):
        self.assertTrue(friend_voice.is_silence_hallucination("yeah"))
        self.assertTrue(friend_voice.is_silence_hallucination("gym"))
        self.assertFalse(friend_voice.is_silence_hallucination("yeah", allow_short=True))
        self.assertFalse(friend_voice.is_silence_hallucination("okay", allow_short=True))
        self.assertFalse(friend_voice.is_silence_hallucination("ok", allow_short=True))
        self.assertFalse(friend_voice.is_silence_hallucination("gym", allow_short=True))
        for w in ("time", "date", "cancel"):
            self.assertFalse(friend_voice.is_silence_hallucination(w))

    def test_settings_mode_persists_offline_private_online(self):
        saved_cfg = dict(self.webview.cfg)
        try:
            with patch.object(self.webview, "save_config_value") as mock_save:
                for mode, expected_private in (("offline", True), ("private", True), ("online", False)):
                    with patch.object(self.webview, "body", return_value={"mode": mode}):
                        res = json.loads(self.webview.set_mode())
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["brain_mode_setting"], mode)
                    self.assertEqual(res["private_mode"], expected_private)
                    self.assertEqual(self.webview.cfg["brain_mode"], mode)
                self.assertTrue(mock_save.called)
        finally:
            self.webview.cfg.clear()
            self.webview.cfg.update(saved_cfg)

    def test_quick_submit_forwards_configured_chat_model(self):
        saved_cfg = dict(self.webview.cfg)
        saved_locked = self.webview.S["locked"]
        saved_busy = self.webview.S["busy"]
        try:
            self.webview.S["locked"] = False
            self.webview.S["busy"] = False
            self.webview.cfg["chat_model"] = {
                "id": "gemini:gemini-3.5-flash",
                "provider": "gemini",
                "model": "gemini-3.5-flash",
            }
            fake_chat = {"id": "c1", "messages": []}
            with patch.object(self.webview.vega, "handle", return_value={"text": "Hi"}) as mock_handle, \
                    patch.object(self.webview, "add_to_chat", return_value=fake_chat), \
                    patch.object(self.webview.store, "add"), \
                    patch.object(self.webview, "broadcast_event"), \
                    patch.object(self.webview, "speak"), \
                    patch.object(self.webview, "after_answer"), \
                    patch.object(self.webview, "popups", MagicMock()), \
                    patch.object(self.webview, "touch"), \
                    patch.object(self.webview, "status"):
                self.webview.quick_submit("hello there", request_surface="pill")
            mock_handle.assert_called_once_with(
                "hello there",
                source="laptop",
                request_surface="pill",
                preferred_provider="gemini",
                preferred_model="gemini-3.5-flash",
                mode="chat",
            )
        finally:
            self.webview.cfg.clear()
            self.webview.cfg.update(saved_cfg)
            self.webview.S["locked"] = saved_locked
            self.webview.S["busy"] = saved_busy

    def test_practice_lab_reset_command(self):
        lab = PracticeLab()
        lab.command("mkdir demo")
        lab.command("cd demo")
        self.assertEqual(lab.state()["cwd"], "/home/student/demo")
        out = lab.command("reset")
        self.assertIn("/home/student", out)
        self.assertEqual(lab.state()["cwd"], "/home/student")


if __name__ == "__main__":
    unittest.main()

"""
Unit tests for Deterministic PC Control Router, User Fallback Elimination,
and Telemetry Auto Cloud Brain Display.
"""

import json
import os
import unittest
from unittest.mock import MagicMock, patch

from vega_control import is_system_command, normalize_app_name, resolve_app_executable
from vega_core import Vega, get_user_name
import tools.telemetry as telemetry


class TestPCActionRouter(unittest.TestCase):
    """Test deterministic local PC action execution before any LLM call."""

    def setUp(self):
        self.vega = Vega()

    def test_normalize_app_name(self):
        self.assertEqual(normalize_app_name("brave browser"), "brave")
        self.assertEqual(normalize_app_name("open brave browser please"), "brave")
        self.assertEqual(normalize_app_name("the whatsapp app"), "whatsapp")
        self.assertEqual(normalize_app_name("vs code"), "vs code")
        self.assertEqual(normalize_app_name("visual studio code application"), "visual studio code")

    def test_is_system_command(self):
        self.assertTrue(is_system_command("open brave"))
        self.assertTrue(is_system_command("open brave browser"))
        self.assertTrue(is_system_command("open whatsapp"))
        self.assertTrue(is_system_command("launch vs code"))
        self.assertTrue(is_system_command("close chrome"))
        self.assertTrue(is_system_command("call mom"))
        self.assertTrue(is_system_command("whatsapp call alex"))
        self.assertTrue(is_system_command("volume 50"))
        self.assertTrue(is_system_command("set brightness 80"))
        self.assertTrue(is_system_command("take a screenshot"))
        self.assertTrue(is_system_command("remind me at 5pm to study"))
        # Non-system chat questions
        self.assertFalse(is_system_command("what is kubernetes"))
        self.assertFalse(is_system_command("explain docker networking"))

    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_brave_resolves_locally_zero_llm(self, mock_startfile, mock_popen):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open brave")
            self.assertIn("Opening", res["text"])
            self.assertIn("rave", res["text"])
            mock_chat.assert_not_called()

    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_brave_browser_resolves_locally_zero_llm(self, mock_startfile, mock_popen):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open brave browser")
            self.assertIn("Opening", res["text"])
            self.assertIn("rave", res["text"])
            mock_chat.assert_not_called()

    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_whatsapp_resolves_locally_zero_llm(self, mock_startfile, mock_popen):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open whatsapp")
            self.assertIn("Opening", res["text"])
            self.assertIn("hatsApp", res["text"])
            mock_chat.assert_not_called()

    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_vscode_resolves_locally_zero_llm(self, mock_startfile, mock_popen):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open vs code")
            self.assertIn("Opening", res["text"])
            mock_chat.assert_not_called()

    def test_nonexistent_app_does_not_fall_through_to_llm(self):
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open definitely_nonexistent_app_9999")
            self.assertIn("couldn't find", res["text"].lower())
            self.assertFalse(res.get("unknown", False))
            mock_chat.assert_not_called()


class TestUserPersonaAndFallback(unittest.TestCase):
    """Test clean elimination of hardcoded 'User' fallback."""

    def test_get_user_name_when_unset_returns_empty(self):
        with patch("vega_core.read_personal_json", return_value={}):
            with patch.dict(os.environ, {}, clear=True):
                name = get_user_name("")
                self.assertEqual(name, "")
                # Default "User" must also be sanitized to empty
                name_def = get_user_name("User")
                self.assertEqual(name_def, "")

    def test_personality_without_user_name_never_outputs_user(self):
        with patch("vega_core.read_personal_json", return_value={}):
            with patch.dict(os.environ, {}, clear=True):
                vega = Vega()
                prompt = vega.personality()
                self.assertNotIn("I can't do that yet, User", prompt)
                self.assertIn("I can't do that yet. Want me to learn it?", prompt)
                self.assertNotIn("User's personal AI partner", prompt)
                self.assertIn("personal AI partner", prompt)

    def test_personality_with_saved_name_uses_name_correctly(self):
        with patch("vega_core.read_personal_json", return_value={"name": "Alice"}):
            with patch.dict(os.environ, {}, clear=True):
                vega = Vega()
                prompt = vega.personality()
                self.assertIn("I can't do that yet, Alice. Want me to learn it?", prompt)
                self.assertIn("Alice's personal AI partner", prompt)


class TestTelemetryAutoBrainMode(unittest.TestCase):
    """Test telemetry reporting when Ollama is unloaded."""

    @patch("urllib.request.urlopen")
    def test_telemetry_unloaded_ollama_does_not_report_qwen(self, mock_urlopen):
        # Mock empty active models in VRAM (Ollama unloaded)
        mock_resp_ps = MagicMock()
        mock_resp_ps.read.return_value = json.dumps({"models": []}).encode("utf-8")
        mock_resp_ps.__enter__.return_value = mock_resp_ps

        mock_resp_tags = MagicMock()
        mock_resp_tags.read.return_value = json.dumps({"models": []}).encode("utf-8")
        mock_resp_tags.__enter__.return_value = mock_resp_tags

        mock_urlopen.side_effect = [mock_resp_ps, mock_resp_tags]

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_mock"}, clear=False):
            telemetry._poll_hardware_and_model()
            vitals = telemetry.get_hardware_vitals()
            model_info = vitals.get("model", {})
            self.assertNotEqual(model_info.get("name"), "qwen2.5:3b")
            self.assertEqual(model_info.get("name"), "Groq")
            self.assertEqual(model_info.get("status"), "UNLOADED")
            self.assertEqual(model_info.get("vram_mb"), 0)


if __name__ == "__main__":
    unittest.main()

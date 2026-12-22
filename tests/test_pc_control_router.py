"""
Unit tests for Deterministic PC Control Router, User Fallback Elimination,
and Telemetry Auto Cloud Brain Display.
"""

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from vega_control import is_system_command, normalize_app_name, resolve_app_executable
from vega_core import Vega, ensure_local_data_initialized, get_user_name
from vega_voice import clean_for_speech
from voice.friend_voice import extract_speech_text, sanitize_for_speech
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
        self.assertTrue(is_system_command("Minimize Gemini"))
        self.assertTrue(is_system_command("maximize brave"))
        self.assertTrue(is_system_command("gemini minimize chey"))
        self.assertTrue(is_system_command("minimize all"))
        self.assertTrue(is_system_command("You to minimize it"))
        self.assertTrue(is_system_command("start chrome"))
        self.assertTrue(is_system_command("open gmail"))
        # Non-system chat questions
        self.assertFalse(is_system_command("what is kubernetes"))
        self.assertFalse(is_system_command("explain docker networking"))
        self.assertFalse(is_system_command("minimize latency in docker"))
        self.assertFalse(is_system_command("start writing mail"))
        self.assertFalse(is_system_command("start a draft in email in the web you are in"))

    def test_volume_phrases_route_deterministically_without_llm(self):
        phrases = ("keep the volume to 70", "put volume at 70%", "set volume to 70",
                   "volume 70", "volume at 70", "volume to 70", "volume 70%",
                   "volume penchu", "volume tagginchu", "mute", "unmute")
        for phrase in phrases:
            self.assertTrue(is_system_command(phrase), phrase)

        with patch("vega_control.set_system_volume", return_value=(True, True, "verified at 70%")) as setter, \
             patch.object(self.vega, "chat") as mock_chat:
            for phrase in ("keep the volume to 70", "put volume at 70%"):
                res = self.vega.handle(phrase)
                self.assertIn("70%", res["text"])
                self.assertTrue(res.get("executed"))
                self.assertEqual(res.get("source_label"), "VEGA")
                mock_chat.assert_not_called()
            self.assertGreaterEqual(setter.call_count, 2)

    def test_failed_volume_backend_does_not_claim_exact_success(self):
        with patch("vega_control.set_system_volume", return_value=(True, False, "only fallback volume keys ran")), \
             patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("keep the volume to 70")
            self.assertIn("could not be verified exactly", res["text"])
            self.assertNotIn("I have set your system volume", res["text"])
            self.assertFalse(res.get("executed"))
            mock_chat.assert_not_called()

    @patch("webbrowser.open", return_value=True)
    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_brave_resolves_locally_zero_llm(self, mock_startfile, mock_popen, mock_wb):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open brave")
            self.assertIn("Opening", res["text"])
            self.assertIn("rave", res["text"])
            mock_chat.assert_not_called()

    @patch("webbrowser.open", return_value=True)
    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_brave_browser_resolves_locally_zero_llm(self, mock_startfile, mock_popen, mock_wb):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open brave browser")
            self.assertIn("Opening", res["text"])
            self.assertIn("rave", res["text"])
            mock_chat.assert_not_called()

    @patch("webbrowser.open", return_value=True)
    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_whatsapp_resolves_locally_zero_llm(self, mock_startfile, mock_popen, mock_wb):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open whatsapp")
            self.assertIn("Opening", res["text"])
            self.assertIn("hatsApp", res["text"])
            mock_chat.assert_not_called()

    @patch("webbrowser.open", return_value=True)
    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_vscode_resolves_locally_zero_llm(self, mock_startfile, mock_popen, mock_wb):
        mock_popen.return_value = MagicMock()
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open vs code")
            self.assertIn("Opening", res["text"])
            mock_chat.assert_not_called()

    @patch("webbrowser.open", return_value=True)
    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_nonexistent_app_does_not_fall_through_to_llm(self, mock_startfile, mock_popen, mock_wb):
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open definitely_nonexistent_app_9999")
            self.assertIn("couldn't find", res["text"].lower())
            self.assertFalse(res.get("unknown", False))
            mock_chat.assert_not_called()

    @patch("webbrowser.open", return_value=True)
    @patch("subprocess.Popen")
    @patch("os.startfile", create=True)
    def test_open_vega_ide_never_opens_rider(self, mock_startfile, mock_popen, mock_wb):
        mock_popen.return_value = MagicMock()
        self.assertEqual(normalize_app_name("vega ide"), "vega ide")
        self.assertEqual(normalize_app_name("vega-ide"), "vega ide")
        resolved = resolve_app_executable("vega ide")
        with patch.object(self.vega, "chat") as mock_chat:
            res = self.vega.handle("open vega ide")
            self.assertNotIn("Rider", res["text"])
            self.assertNotIn("rider64", str(mock_popen.call_args_list).lower())
            if resolved:
                self.assertIn("Vega IDE", res["text"])
            mock_chat.assert_not_called()

        # Even if Vega IDE is absent on a test machine, it must never fuzzy-match Rider
        with patch("vega_control.resolve_app_executable", return_value=None), \
             patch.object(self.vega, "chat") as mock_chat:
            res_missing = self.vega.handle("open vega ide")
            self.assertNotIn("Rider", res_missing["text"])
            self.assertIn("Vega IDE", res_missing["text"])
            mock_chat.assert_not_called()

    def test_window_control_routes_locally_without_llm(self):
        import vega_system
        with patch.object(vega_system, "IS_WINDOWS", True), \
             patch.object(vega_system, "arrange_window",
                          side_effect=lambda action, query=None: {
                              "ok": True,
                              "message": f"{action}:{query or 'active'}",
                              "found": True,
                          }) as arrange_fn, \
             patch.object(self.vega, "chat") as mock_chat:
            for phrase, expected in (
                ("Minimize Gemini", "minimize:gemini"),
                ("maximize brave", "maximize:brave"),
                ("gemini minimize chey", "minimize:gemini"),
                ("minimize all", "minimize_all:active"),
                ("You to minimize it", "minimize:gemini"),
            ):
                res = self.vega.handle(phrase)
                self.assertEqual(res["text"], expected, phrase)
                self.assertTrue(res.get("executed"), phrase)
                self.assertEqual(res.get("source_label"), "VEGA", phrase)
                mock_chat.assert_not_called()
            self.assertEqual(arrange_fn.call_count, 5)


class TestLocalDataPersistence(unittest.TestCase):
    """Test local_data/ creation and empty defaults without overwriting user data or .env."""

    def test_local_data_init_creates_clean_defaults_and_preserves_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = os.path.join(tmp, ".env")
            with open(env_path, "w", encoding="utf-8") as f:
                f.write("GEMINI_API_KEY=keep_me_untouched\n")

            local_dir = ensure_local_data_initialized(tmp)
            self.assertTrue(os.path.isdir(local_dir))
            personal_path = os.path.join(local_dir, "personal.json")
            contacts_path = os.path.join(local_dir, "contacts.json")
            self.assertTrue(os.path.isfile(personal_path))
            self.assertTrue(os.path.isfile(contacts_path))

            with open(personal_path, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"name": "", "about": "", "style": ""})
            with open(contacts_path, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {})
            # Voiceprint stays absent until enrolled
            self.assertFalse(os.path.exists(os.path.join(local_dir, "voiceprint.npy")))

            # Modify saved profile and verify second init preserves it + preserves .env
            with open(personal_path, "w", encoding="utf-8") as f:
                json.dump({"name": "Alice", "about": "DevOps", "style": "Concise"}, f)
            ensure_local_data_initialized(tmp)
            with open(personal_path, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f)["name"], "Alice")
            with open(env_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "GEMINI_API_KEY=keep_me_untouched\n")


class TestSpeechSanitization(unittest.TestCase):
    """Test Markdown table, horizontal rule, and code block stripping before TTS."""

    def test_sanitize_for_speech_strips_tables_rules_and_code(self):
        raw = (
            "Here is the system report.\n\n"
            "| Metric | Value |\n"
            "| --- | --- |\n"
            "| CPU | 12% |\n\n"
            "---\n"
            "```python\n"
            "print('hello world')\n"
            "```\n"
            "See [the docs](https://example.com/docs) for **more** details.\n"
            "**Interview phrasing tip:** Emphasize latency metrics."
        )
        cleaned = sanitize_for_speech(raw)
        self.assertIn("Here is the system report.", cleaned)
        self.assertIn("See the docs for more details.", cleaned)
        self.assertNotIn("---", cleaned)
        self.assertNotIn("|", cleaned)
        self.assertNotIn("*", cleaned)
        self.assertNotIn("print", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("Interview phrasing tip", cleaned)
        self.assertEqual(extract_speech_text(raw), cleaned)
        self.assertEqual(clean_for_speech(raw), cleaned)


class TestProactiveAndSQLitePersistence(unittest.TestCase):
    """Test empty SQLite table safety and /api/proactive/check contract."""

    def test_empty_db_tables_and_proactive_route_present(self):
        from storage.db import get_db, init_db
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test_vega.db")
            init_db(db_path)
            with get_db(db_path) as conn:
                rems = conn.execute("SELECT id, text FROM reminders WHERE status = 'pending'").fetchall()
                cnt = conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
            self.assertEqual(len(rems), 0)
            self.assertEqual(cnt, 0)

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "vega_webview.py"), "r", encoding="utf-8") as f:
            wv = f.read()
        self.assertIn('@route("/api/proactive/check"', wv)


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

        mock_urlopen.return_value = mock_resp_ps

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

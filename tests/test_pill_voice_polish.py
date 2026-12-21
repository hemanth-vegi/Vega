"""Targeted deterministic tests for feat/pill-voice-polish:
1. Separate TTS formatting (format_for_speech) vs untouched text/Telegram replies.
2. Pre-LLM STT typo normalization + honest deterministic error receipts & active window close.
3. Floating pill status states (Listening / Thinking Local / Thinking Cloud / Running / Done / Failed)
   and quick-hit controls (Copy / Stop / Retry Cloud).
"""

import ctypes
import importlib
import io
import json
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import vega_context  # noqa: E402
import vega_control  # noqa: E402
import vega_system  # noqa: E402
import vega_telegram  # noqa: E402
import vega_voice  # noqa: E402
from vega_core import Vega  # noqa: E402
from voice import friend_voice  # noqa: E402
from voice.stt_normalizer import STT_CORRECTIONS, normalize_stt_text, normalize_stt_with_changes  # noqa: E402

WEB_DIR = PROJECT_ROOT / "web"
PILL_HOST = "127.0.0.1:47632"


def read_web(name: str) -> str:
    return (WEB_DIR / name).read_text(encoding="utf-8")


def _make_brain() -> Vega:
    brain = Vega.__new__(Vega)
    brain.cfg = {"apps": {}, "sites": {}, "browser": "brave", "smart_commands": False, "model": "qwen2.5:3b"}
    brain.diary_mode = False
    brain.is_locked = False
    brain.active_doc = None
    brain.pending_action = None
    brain.pending_attempts = 0
    brain.pending_source = None
    brain.pending_again = None
    brain.pending_question = None
    brain.pending_reminder = None
    brain.pending_learn_skill = None
    brain.last_action = None
    brain.last_files = None
    brain.history = []
    brain.stop_flag = mock.Mock()
    brain.stop_flag.is_set.return_value = False
    brain.stop_flag.clear = mock.Mock()
    import threading
    brain.lock = threading.RLock()
    brain.my_words = mock.Mock(return_value={})
    brain.load_contacts = mock.Mock(return_value={})
    brain.list_docs = mock.Mock(return_value=[])
    brain.facts = mock.Mock(return_value=[])
    brain.personality = mock.Mock(return_value="You are Vega.")
    brain.pick_model = mock.Mock(return_value="qwen2.5:3b")
    brain.question_kind = mock.Mock(return_value="chat")
    brain._save_history = mock.Mock()
    brain._maybe_capture_pending_learn_offer = mock.Mock()
    return brain


class FormatForSpeechTests(unittest.TestCase):
    def test_strips_markdown_code_blocks_tables_bullets_headings_and_urls(self):
        raw = (
            "## Deployment Steps\n"
            "- Run `docker compose up -d` in **PowerShell**\n"
            "* Check logs at https://example.com/status\n"
            "1. Open [the dashboard](https://dash.example.com) and <https://other.example.com>\n"
            "Visit www.example.org for more.\n"
            "```bash\n"
            "kubectl get pods -A\n"
            "```\n"
            "| Pod | State |\n"
            "| --- | --- |\n"
            "| api | Running |\n"
            "---\n"
            "English tip: Say deployed cleanly to production.\n"
        )
        spoken = friend_voice.format_for_speech(raw)
        self.assertNotIn("##", spoken)
        self.assertNotIn("**", spoken)
        self.assertNotIn("`", spoken)
        self.assertNotIn("```", spoken)
        self.assertNotIn("kubectl", spoken)
        self.assertNotIn("https://", spoken)
        self.assertNotIn("www.example.org", spoken)
        self.assertNotIn("|", spoken)
        self.assertNotIn("---", spoken)
        self.assertNotIn("English tip", spoken)
        self.assertIn("Deployment Steps.", spoken)
        self.assertIn("Run docker compose up -d in PowerShell.", spoken)
        self.assertEqual(vega_voice.format_for_speech(raw), spoken)

    def test_strips_unclosed_code_block_and_caps_to_two_short_sentences(self):
        raw = (
            "First sentence is clear. "
            "Second sentence mentions version 3.5 cleanly! "
            "Third sentence should not be spoken. "
            "Fourth sentence is definitely extra.\n"
            "```python\nprint('unclosed block')"
        )
        spoken = friend_voice.format_for_speech(raw)
        self.assertEqual(spoken, "First sentence is clear. Second sentence mentions version 3.5 cleanly!")
        self.assertNotIn("Third sentence", spoken)
        self.assertNotIn("unclosed block", spoken)
        self.assertNotIn("rest is on screen", spoken.lower())

        long_raw = "This is a deliberately long sentence " * 15 + "."
        capped = friend_voice.format_for_speech(long_raw, max_sentences=2, max_chars=120)
        self.assertLessEqual(len(capped), 121)
        self.assertTrue(capped.endswith("."))

    def test_full_speech_preserves_all_sentences_after_stripping(self):
        raw = (
            "First sentence. Second sentence. Third sentence. "
            "```python\nprint(1)\n``` "
            "The rest is on screen."
        )
        spoken = friend_voice.format_for_speech(raw, full_speech=True)
        self.assertIn("First sentence.", spoken)
        self.assertIn("Second sentence.", spoken)
        self.assertIn("Third sentence.", spoken)
        self.assertNotIn("print(1)", spoken)
        self.assertNotIn("rest is on screen", spoken.lower())

    def test_text_and_telegram_replies_remain_untouched(self):
        rich = (
            "## Steps\n"
            "- Run `docker ps`\n"
            "See [Docs](https://example.com/docs)\n"
            "```bash\necho hi\n```"
        )
        brain = _make_brain()
        with mock.patch.object(brain, "cloud_chat", return_value=(rich, "gemini-test")):
            out = brain.chat("how do I check containers?", save=False)
        self.assertEqual(out["text"], rich)
        self.assertIn("```bash", out["text"])
        self.assertIn("https://example.com/docs", out["text"])
        self.assertIn("**" if "**" in rich else "`docker ps`", out["text"])

        sent_payloads = []
        bridge = vega_telegram.TelegramBridge.__new__(vega_telegram.TelegramBridge)
        bridge.token = "dummy"
        bridge.chat_id = "123"
        bridge.api = lambda method, wait=40, **params: sent_payloads.append(params) or {}
        bridge.send(rich)
        self.assertEqual(len(sent_payloads), 1)
        self.assertIn("https://example.com/docs", sent_payloads[0]["text"])
        self.assertIn("```bash", sent_payloads[0]["text"])
        self.assertIn("`docker ps`", sent_payloads[0]["text"])


class STTNormalizationTests(unittest.TestCase):
    def test_dictionary_normalizes_core_terms(self):
        cases = (
            ("hey we go", "Hey Vega"),
            ("open wega", "open Vega"),
            ("hi hemant", "hi Hemanth"),
            ("ask hey manth", "ask Hemanth"),
            ("open vs court", "open VS Code"),
            ("launch v.s. code", "launch VS Code"),
            ("switch to brev", "switch to Brave"),
            ("open power shell", "open PowerShell"),
            ("run power cell", "run PowerShell"),
            ("check o llama", "check Ollama"),
            ("restart olama", "restart Ollama"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_stt_text(raw), expected)

        self.assertIn("vs court", STT_CORRECTIONS)
        self.assertIn("olama", STT_CORRECTIONS)
        self.assertIn("power shell", STT_CORRECTIONS)

    def test_preserves_substrings_and_telugu_script(self):
        self.assertEqual(normalize_stt_text("megabyte bravo!"), "megabyte bravo!")
        self.assertEqual(normalize_stt_text("హలో వేగా open power shell"), "హలో వేగా open PowerShell")
        norm, changes = normalize_stt_with_changes("open vs court in power shell")
        self.assertEqual(norm, "open VS Code in PowerShell")
        self.assertEqual(len(changes), 2)

    def test_vega_handle_normalizes_spoken_input_before_routing(self):
        brain = _make_brain()
        seen = {}

        def fake_run_skills(t, raw, source, on_token, allow_unknown=True):
            seen["t"] = t
            seen["raw"] = raw
            return {"text": "Opening PowerShell.", "say": "Opening PowerShell.", "executed": True}

        with mock.patch.object(brain, "run_skills", side_effect=fake_run_skills), \
             mock.patch.object(brain, "run_command_chain", return_value=None):
            out = brain.handle("open power shell", source="laptop", spoken=True)
        self.assertTrue(out.get("executed"))
        self.assertEqual(seen["t"], "open powershell")
        self.assertIn("PowerShell", seen["raw"])


class HonestErrorAndActiveWindowTests(unittest.TestCase):
    def test_ollama_timeout_returns_deterministic_one_line_error_without_saving_history(self):
        brain = _make_brain()
        fake_ollama = types.SimpleNamespace(chat=mock.Mock(side_effect=TimeoutError("read timed out")))
        with mock.patch.dict(sys.modules, {"ollama": fake_ollama}), \
             mock.patch.object(brain, "cloud_chat", return_value=None):
            out = brain.chat("hello there", preferred_provider="ollama", save=True)
        self.assertEqual(out["source_label"], "Local Error")
        self.assertTrue(out["failed"])
        self.assertFalse(out["executed"])
        self.assertNotIn("\n", out["text"])
        self.assertIn("timed out", out["text"].lower())
        self.assertIn("Retry Cloud", out["text"])
        self.assertEqual(brain.history, [])

    def test_cloud_failover_never_falls_back_to_local_on_failure(self):
        brain = _make_brain()
        brain.__dict__["_last_gemini_error"] = "Gemini rate limit reached (HTTP 429)."
        routes = []
        brain.on_route = routes.append
        with mock.patch.object(brain, "cloud_chat", return_value=None), \
             mock.patch.object(brain, "ollama_chat", side_effect=AssertionError("cloud_failover must not use Ollama")):
            out = brain.chat("explain kubernetes", preferred_provider="cloud_failover", save=True)
        self.assertEqual(routes, ["cloud"])
        self.assertEqual(out["source_label"], "Cloud Error")
        self.assertTrue(out["failed"])
        self.assertFalse(out["executed"])
        self.assertNotIn("\n", out["text"])
        self.assertIn("Cloud retry failed:", out["text"])
        self.assertEqual(brain.history, [])

        with mock.patch.object(brain, "cloud_chat", return_value=("Cloud answer.", "gemini-3.8-flash")):
            ok_out = brain.chat("explain kubernetes", preferred_provider="cloud_failover", save=False)
        self.assertEqual(ok_out["source_label"], "Online")
        self.assertFalse(ok_out["failed"])
        self.assertTrue(ok_out["executed"])
        self.assertEqual(ok_out["text"], "Cloud answer.")

    def test_no_fake_actions_blocks_hallucinated_window_success(self):
        brain = _make_brain()
        reply = brain.no_fake_actions("Done, I minimized the window for you.")
        self.assertIn("didn't perform that window action", reply.lower())
        self.assertNotIn("done, i minimized", reply.lower())

    def test_llm_engine_ollama_timeout_returns_408_receipt(self):
        import requests
        import llm.engine as engine

        with mock.patch.object(engine, "_call_via_litellm", return_value=None), \
             mock.patch.object(engine.requests, "post", side_effect=requests.exceptions.Timeout("boom")):
            res = engine._complete_with_provider(
                provider="ollama",
                model="qwen2.5:3b",
                api_key="",
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2,
                max_tokens=256,
            )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["status_code"], 408)
        self.assertIn("timed out", res["error"].lower())

    def test_close_this_and_minimize_this_use_active_non_vega_window(self):
        brain = _make_brain()
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run for window actions"))
        external = {"hwnd": 777, "title": "notes.txt - Notepad", "process_name": "notepad.exe", "process_id": 99999}
        vega_own = {"hwnd": 888, "title": "Vega Pill", "process_name": "python.exe", "process_id": os.getpid()}

        user32 = mock.Mock()
        user32.IsWindow.return_value = True
        user32.PostMessageW.return_value = 1
        user32.ShowWindow.return_value = True
        user32.IsIconic.return_value = True

        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32", return_value=user32), \
             mock.patch.object(vega_system, "reassert_pill_topmost"), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value=external), \
             mock.patch.object(vega_context, "_window_details", return_value=external):
            closed = brain.handle("close this", source="laptop")
            self.assertTrue(closed["executed"])
            self.assertIn("Closed", closed["text"])
            self.assertEqual(user32.PostMessageW.call_args.args[1], 0x0010)

            minimized = brain.handle("minimize this", source="laptop")
            self.assertTrue(minimized["executed"])
            self.assertIn("Minimized", minimized["text"])

        # Refuses Vega's own window and surfaces deterministic failure receipt
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32", return_value=user32), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_own), \
             mock.patch.object(vega_context, "_window_details", return_value=vega_own):
            refused = brain.handle("close this window", source="laptop")
        self.assertFalse(refused["executed"])
        self.assertTrue(refused["failed"])
        self.assertIn("won't close Vega's own window", refused["text"])

        # Tab close subprocess failure returns honest receipt instead of claiming success
        fake_fail = types.SimpleNamespace(returncode=1)
        with mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_control.subprocess, "run", return_value=fake_fail):
            tab_fail = brain.handle("close this tab", source="laptop")
        self.assertFalse(tab_fail["executed"])
        self.assertTrue(tab_fail["failed"])
        self.assertIn("rejected", tab_fail["text"].lower())


class PillStatesAndQuickControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")

    def call(self, path, method="GET", body_bytes=b""):
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": "",
            "SERVER_NAME": "127.0.0.1",
            "SERVER_PORT": "47632",
            "HTTP_HOST": PILL_HOST,
            "SERVER_PROTOCOL": "HTTP/1.1",
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(body_bytes),
            "wsgi.errors": io.StringIO(),
            "CONTENT_LENGTH": str(len(body_bytes)),
        }
        if body_bytes:
            environ["CONTENT_TYPE"] = "application/json"
        captured = []

        def start_response(status, headers, exc_info=None):
            captured.append((status, headers))

        chunks = self.webview.bottle.default_app()(environ, start_response)
        try:
            body = b"".join(
                chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8")
                for chunk in chunks
            )
        finally:
            close = getattr(chunks, "close", None)
            if callable(close):
                close()
        status, headers = captured[0] if captured else ("500 Internal Server Error", [])
        return status, dict(headers), body

    def setUp(self):
        self.was_locked = self.webview.S["locked"]
        self.webview.S["locked"] = False
        self.webview.pill_state.update({
            "last_prompt": "", "last_reply": "", "last_route": "", "last_failed": False,
        })

    def tearDown(self):
        self.webview.S["locked"] = self.was_locked
        self.webview.pill_state.update({
            "last_prompt": "", "last_reply": "", "last_route": "", "last_failed": False,
        })

    def test_pill_assets_include_status_chip_quick_controls_and_cache_busters(self):
        html = read_web("pill.html")
        css = read_web("pill.css")
        js = read_web("pill.js")

        self.assertIn('/pill.css?v=2026-12-21-v29', html)
        self.assertIn('/pill.js?v=2026-12-21-v29', html)
        for dom_id in ("pill-status-chip", "pill-quick-controls", "pill-copy-btn",
                       "pill-stop-btn", "pill-retry-cloud-btn", "pill-copy-status"):
            self.assertIn(f'id="{dom_id}"', html, f"missing #{dom_id}")

        for token in (
            'data-status-kind="listening"',
            'data-status-kind="thinking-local"',
            'data-status-kind="thinking-cloud"',
            'data-status-kind="executing"',
            'data-status-kind="done"',
            'data-status-kind="failed"',
            '.pill[data-state="failed"]',
            "#pill-copy-btn[data-copied]",
        ):
            self.assertIn(token, css, f"pill.css missing {token}")

        for token in (
            '"/api/pill/copy"',
            '"/api/pill/retry_cloud"',
            '"Thinking (Local)"',
            '"Thinking (Cloud)"',
            '"Listening"',
            '"Running"',
            '"Done"',
            '"Failed"',
            "onCopyClick",
            "onStopClick",
            "onRetryCloudClick",
        ):
            self.assertIn(token, js, f"pill.js missing {token}")

    def test_pill_copy_endpoint_handles_empty_locked_and_ci_copy(self):
        status, _h, body = self.call("/api/pill/copy", method="POST", body_bytes=b"{}")
        self.assertTrue(status.startswith("200"))
        self.assertFalse(json.loads(body.decode("utf-8"))["ok"])

        self.webview.pill_state["last_reply"] = "Test reply"
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _h, body = self.call("/api/pill/copy", method="POST", body_bytes=b"{}")
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(status.startswith("200"))
        self.assertTrue(data["ok"])
        self.assertTrue(data["copied"])

        self.webview.S["locked"] = True
        status, _h, body = self.call("/api/pill/copy", method="POST", body_bytes=b"{}")
        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["locked"])

    def test_pill_retry_cloud_endpoint_validation_and_queueing(self):
        # Empty prompt rejected cleanly
        status, _h, body = self.call("/api/pill/retry_cloud", method="POST", body_bytes=b"{}")
        self.assertTrue(status.startswith("200"))
        self.assertFalse(json.loads(body.decode("utf-8"))["ok"])

        # Locked state refused cleanly
        self.webview.S["locked"] = True
        status, _h, body = self.call(
            "/api/pill/retry_cloud", method="POST", body_bytes=b'{"text":"hello"}',
        )
        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["locked"])
        self.webview.S["locked"] = False

        # No configured cloud key surfaces deterministic error
        with mock.patch.object(self.webview.vega, "_provider_key", return_value=""), \
             mock.patch.object(self.webview.vega, "extra_keys", return_value=[]):
            status, _h, body = self.call(
                "/api/pill/retry_cloud", method="POST", body_bytes=b'{"text":"hello"}',
            )
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(status.startswith("200"))
        self.assertFalse(data["ok"])
        self.assertIn("cloud api key", data["error"].lower())

        # Configured cloud key queues retry_cloud_submit off-thread
        self.webview.pill_state["last_prompt"] = "explain docker volumes"
        with mock.patch.object(self.webview.vega, "_provider_key", return_value="fake-key"), \
             mock.patch.object(self.webview, "retry_cloud_submit") as submit_mock, \
             mock.patch.object(self.webview.threading, "Thread") as thread_cls:
            status, _h, body = self.call("/api/pill/retry_cloud", method="POST", body_bytes=b"{}")
            data = json.loads(body.decode("utf-8"))
            self.assertTrue(status.startswith("200"))
            self.assertTrue(data["ok"])
            self.assertTrue(data["queued"])
            self.assertEqual(data["route"], "cloud")
            self.assertEqual(data["prompt"], "explain docker volumes")
            thread_cls.assert_called_once()
            thread_cls.call_args.kwargs["target"]()
            submit_mock.assert_called_once_with("explain docker volumes", request_surface="pill")

    def test_stop_endpoint_and_pill_state_expose_last_metadata(self):
        self.webview.pill_state.update({
            "last_prompt": "hi", "last_reply": "hello", "last_route": "local", "last_failed": False,
        })
        status, _h, body = self.call("/api/pill/state")
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(status.startswith("200"))
        self.assertEqual(data["last_prompt"], "hi")
        self.assertEqual(data["last_reply"], "hello")
        self.assertEqual(data["last_route"], "local")
        self.assertFalse(data["last_failed"])

        # Locked state blanks sensitive prompt/reply
        self.webview.S["locked"] = True
        status, _h, body = self.call("/api/pill/state")
        locked_data = json.loads(body.decode("utf-8"))
        self.assertEqual(locked_data["last_prompt"], "")
        self.assertEqual(locked_data["last_reply"], "")
        self.webview.S["locked"] = False

        fake_stop_event = mock.Mock()
        self.webview.S["mic_stop"] = fake_stop_event
        try:
            with mock.patch.object(self.webview.vega, "stop") as v_stop, \
                 mock.patch.object(self.webview.mouth, "stop") as m_stop, \
                 mock.patch.object(self.webview, "broadcast_event") as b_ev:
                status, _h, body = self.call("/api/stop", method="POST", body_bytes=b"{}")
        finally:
            self.webview.S["mic_stop"] = None
        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["stopped"])
        v_stop.assert_called_once_with()
        m_stop.assert_called_once_with()
        fake_stop_event.set.assert_called_once_with()
        b_ev.assert_any_call("speech_state", {"speaking": False})

    def test_is_vega_app_window_recognizes_pill_titles(self):
        self.assertTrue(self.webview.is_vega_app_window("Vega Pill"))
        self.assertTrue(self.webview.is_vega_app_window("Vega Floating Pill"))
        self.assertFalse(self.webview.is_vega_app_window("notes.txt - Notepad"))


if __name__ == "__main__":
    unittest.main()

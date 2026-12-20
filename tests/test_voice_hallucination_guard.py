"""Focused unit tests for STT repetition/hallucination guards and /api/status cloud-key detection.

All network, audio device, and environment access is mocked so tests stay deterministic and hermetic.
"""

from __future__ import annotations

import importlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import vega_voice  # noqa: E402
from voice import friend_voice  # noqa: E402


class RepetitionAndHallucinationGuardTests(unittest.TestCase):
    def test_rejects_repeated_2_to_6_word_phrase_loops(self):
        loops = [
            # 2-word phrase repeated 3+ times
            "thank you thank you thank you",
            "Thank you, thank you, thank you!",
            # 3-word phrase repeated 3+ times
            "what do you what do you what do you",
            # 4-word phrase repeated 3+ times
            "check the docker logs check the docker logs check the docker logs",
            # 6-word phrase repeated 3+ times
            "i will be right back now i will be right back now i will be right back now",
            # Non-contiguous 2-word phrase dominating utterance
            "open chrome yeah open chrome um open chrome",
            # Single-word loops
            "hello hello hello",
            "okay okay okay okay okay",
            # Telugu script loop
            "పాట ఆపు పాట ఆపు పాట ఆపు",
            # Common Whisper silence / outro artifacts
            "Thanks for listening.",
            "Subscribe to my channel",
            "See you in the next video",
            "Captions by someone",
            "Bye bye",
            "You're welcome",
        ]
        for phrase in loops:
            with self.subTest(phrase=phrase):
                self.assertTrue(friend_voice.is_silence_hallucination(phrase), f"Expected rejection: {phrase!r}")

    def test_direct_repetition_detector_accepts_normal_queries(self):
        legit = [
            "Explain my Kubernetes deployment",
            "Check docker container status and logs",
            "Can you compare docker compose and docker swarm for me",
            "Baagunnava mama",
            "హలో వేగా ఎలా ఉన్నావు",
            "స్క్రీన్ లో ఏం ఉంది",
            "Open VS Code and check git status",
        ]
        for phrase in legit:
            with self.subTest(phrase=phrase):
                self.assertFalse(friend_voice.is_repetition_hallucination(phrase), f"False positive loop: {phrase!r}")
                self.assertFalse(friend_voice.is_silence_hallucination(phrase), f"False positive filter: {phrase!r}")

    def test_direct_command_rejects_repetition_loop_and_low_rms_ambient_noise(self):
        ears = mock.MagicMock()
        ears.cloud_ready.return_value = False
        received = []
        wake = vega_voice.WakeListener(
            ears=ears,
            on_wake=lambda *a: None,
            on_command=lambda text, audio=None: received.append(text),
            is_busy=lambda: False,
        )

        # Low-RMS ambient murmur must be ignored before touching Whisper
        faint_audio = np.ones(16000, dtype=np.float32) * 0.006
        with mock.patch("vega_control.is_media_playing", return_value=False), \
             mock.patch("vega_control.other_app_using_mic", return_value=False), \
             mock.patch("voice.friend_voice.is_sleeping", return_value=False):
            wake.direct_command(faint_audio, loud_secs=0.8)
        self.assertEqual(received, [])
        ears.transcribe.assert_not_called()

        # Clear audio carrying a 3-word Whisper repetition loop must be dropped
        loud_audio = np.ones(16000, dtype=np.float32) * 0.05
        ears.transcribe.return_value = "thank you so much"
        ears.transcribe_command.return_value = "thank you very thank you very thank you very"
        with mock.patch("vega_control.is_media_playing", return_value=False), \
             mock.patch("vega_control.other_app_using_mic", return_value=False), \
             mock.patch("voice.friend_voice.is_sleeping", return_value=False):
            wake.direct_command(loud_audio, loud_secs=0.8)
        self.assertEqual(received, [])

        # Clear uncorrelated ambient transcript (quick vs full disagree) must be dropped
        ears.transcribe.return_value = "something totally unrelated"
        ears.transcribe_command.return_value = "explain kubernetes ingress rules"
        with mock.patch("vega_control.is_media_playing", return_value=False), \
             mock.patch("vega_control.other_app_using_mic", return_value=False), \
             mock.patch("voice.friend_voice.is_sleeping", return_value=False):
            wake.direct_command(loud_audio, loud_secs=0.8)
        self.assertEqual(received, [])

    def test_on_voice_command_drops_repetition_hallucination(self):
        webview = importlib.import_module("vega_webview")
        with mock.patch.object(webview, "run_command") as mock_run, \
             mock.patch.object(webview, "status"):
            webview.on_voice_command("open the door open the door open the door")
        mock_run.assert_not_called()

    def test_groq_whisper_rejects_low_confidence_or_high_compression_segments(self):
        class FakeResp:
            status_code = 200

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, files=None, data=None):
                return FakeResp({
                    "text": "check the status now",
                    "language": "english",
                    "segments": [
                        {"no_speech_prob": 0.85, "avg_logprob": -1.4, "compression_ratio": 2.9}
                    ],
                })

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "gsk_dummy"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            res = friend_voice.transcribe_audio_groq(b"x" * 1024, filename="voice.webm", language="auto")

        self.assertFalse(res.get("ok"))
        self.assertTrue(res.get("hallucination_filtered"))


class StatusCloudKeyDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")

    def _call_status(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/status",
            "QUERY_STRING": "",
            "SERVER_NAME": "127.0.0.1",
            "SERVER_PORT": "47632",
            "HTTP_HOST": "127.0.0.1:47632",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(b""),
            "wsgi.errors": io.StringIO(),
            "CONTENT_LENGTH": "0",
        }
        captured = []

        def start_response(status, headers, exc_info=None):
            captured.append((status, headers))

        chunks = self.webview.bottle.default_app()(environ, start_response)
        body = b"".join(c if isinstance(c, bytes) else str(c).encode("utf-8") for c in chunks)
        return captured[0][0], json.loads(body.decode("utf-8"))

    def _empty_env_keys(self):
        return {
            "gemini": "",
            "groq": "",
            "nvidia": "",
            "cohere": "",
            "cloudflare": "",
            "cloudflare_account_id": "",
            "zai": "",
            "openrouter": "",
            "cerebras": "",
            "mistral": "",
        }

    def test_status_detects_env_gemini_key_and_marks_auto_configured(self):
        was_locked = self.webview.S["locked"]
        self.webview.S["locked"] = False
        try:
            env_keys = self._empty_env_keys()
            env_keys["gemini"] = "AIza_dummy_env_key"
            clean_cfg = {}
            with mock.patch.object(self.webview, "cfg", clean_cfg), \
                 mock.patch.object(self.webview.vega, "cfg", clean_cfg), \
                 mock.patch("llm.engine.load_env_keys", return_value=env_keys), \
                 mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIza_dummy_env_key"}, clear=False):
                status, data = self._call_status()
            self.assertTrue(status.startswith("200"))
            self.assertTrue(data["has_cloud_key"])
            self.assertIn("gemini", data["configured_providers"])
            self.assertEqual(data["provider_states"]["auto"], "configured")
            self.assertEqual(data["provider_states"]["ollama"], "local")
            self.assertTrue(data["keys"]["gemini"])
        finally:
            self.webview.S["locked"] = was_locked

    def test_status_detects_config_key_without_env(self):
        was_locked = self.webview.S["locked"]
        self.webview.S["locked"] = False
        try:
            cfg_with_key = {"groq_api_key": "gsk_dummy_cfg_key"}
            env_override = {k: "" for k in (
                "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY",
                "COHERE_API_KEY", "CLOUDFLARE_API_KEY", "CLOUDFLARE_API_TOKEN",
                "CLOUDFLARE_ACCOUNT_ID", "ZAI_API_KEY", "GLM_API_KEY",
                "OPENROUTER_API_KEY", "CEREBRAS_API_KEY", "MISTRAL_API_KEY",
            )}
            with mock.patch.object(self.webview, "cfg", cfg_with_key), \
                 mock.patch.object(self.webview.vega, "cfg", cfg_with_key), \
                 mock.patch("llm.engine.load_env_keys", return_value=self._empty_env_keys()), \
                 mock.patch.dict(os.environ, env_override, clear=False):
                status, data = self._call_status()
            self.assertTrue(status.startswith("200"))
            self.assertTrue(data["has_cloud_key"])
            self.assertIn("groq", data["configured_providers"])
            self.assertEqual(data["provider_states"]["auto"], "configured")
            self.assertTrue(data["keys"]["groq"])
        finally:
            self.webview.S["locked"] = was_locked

    def test_status_reports_nokey_only_when_zero_cloud_providers_configured(self):
        was_locked = self.webview.S["locked"]
        self.webview.S["locked"] = False
        try:
            empty_cfg = {}
            env_override = {k: "" for k in (
                "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY",
                "COHERE_API_KEY", "CLOUDFLARE_API_KEY", "CLOUDFLARE_API_TOKEN",
                "CLOUDFLARE_ACCOUNT_ID", "ZAI_API_KEY", "GLM_API_KEY",
                "OPENROUTER_API_KEY", "CEREBRAS_API_KEY", "MISTRAL_API_KEY",
            )}
            with mock.patch.object(self.webview, "cfg", empty_cfg), \
                 mock.patch.object(self.webview.vega, "cfg", empty_cfg), \
                 mock.patch("llm.engine.load_env_keys", return_value=self._empty_env_keys()), \
                 mock.patch.dict(os.environ, env_override, clear=False):
                status, data = self._call_status()
            self.assertTrue(status.startswith("200"))
            self.assertFalse(data["has_cloud_key"])
            self.assertEqual(data["configured_providers"], [])
            self.assertEqual(data["provider_states"]["auto"], "nokey")
            self.assertEqual(data["provider_states"]["ollama"], "local")
        finally:
            self.webview.S["locked"] = was_locked


if __name__ == "__main__":
    unittest.main()

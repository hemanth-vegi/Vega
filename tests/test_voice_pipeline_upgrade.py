"""Offline unit tests for Vega's upgraded voice pipeline (capture, barge-in, TTS recovery, openWakeWord hook)."""

from __future__ import annotations

import ast
import os
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import vega_core  # noqa: E402
import vega_voice  # noqa: E402
from voice import friend_voice  # noqa: E402


class VoiceTranscriptNormalizationTests(unittest.TestCase):
    def test_spoken_app_names_preserved_and_mishearings_fixed(self):
        vocab = {"vega ide", "brave", "whatsapp", "vs code", "chrome"}
        cleaned = vega_core.clean_command("Hey Vega, open Vega IDE!")
        fixed, _ = vega_core.autocorrect_speech(cleaned, known_vocab=vocab)
        self.assertEqual(fixed, "open vega ide")

        idea_cleaned = vega_core.clean_command("Hey Vega open vega idea")
        idea_fixed, fixes = vega_core.autocorrect_speech(idea_cleaned, known_vocab=vocab)
        self.assertEqual(idea_fixed, "open vega ide")
        self.assertTrue(any(right == "vega ide" for _, right in fixes))

        for raw, expected in (
            ("open brave browser", "open brave browser"),
            ("open what's app", "open whatsapp"),
            ("launch vs court", "launch vs code"),
        ):
            out, _ = vega_core.autocorrect_speech(vega_core.clean_command(raw), known_vocab=vocab)
            self.assertEqual(out, expected)

    def test_speech_hint_and_hotwords_include_core_apps(self):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            vega = vega_core.Vega()
            hint = vega.speech_hint()
            hotwords = vega.speech_hotwords()
        self.assertIn("Vega IDE", hint)
        self.assertIn("WhatsApp", hint)
        self.assertIn("Vega IDE", hotwords)


class VoiceCaptureAndWakeTests(unittest.TestCase):
    def test_ears_auto_mode_does_not_force_english_language(self):
        ears = vega_voice.Ears()
        ears.set_language_mode("auto")
        captured = {}

        def fake_run_model(name, source, task="transcribe", language=None, prompt=None):
            captured["language"] = language
            captured["prompt"] = prompt
            seg = types.SimpleNamespace(text="హలో వేగా")
            info = types.SimpleNamespace(language="te")
            return [seg], info

        with mock.patch.object(ears, "cloud_ready", return_value=False), \
             mock.patch.object(ears, "_run_model", side_effect=fake_run_model):
            out = ears._words(np.ones(16000, dtype=np.float32) * 0.05)

        self.assertIsNone(captured["language"])
        self.assertEqual(ears.last_lang, "te")
        self.assertEqual(out, "హలో వేగా")

    def test_direct_command_accepts_short_utterance_and_single_word_commands(self):
        ears = mock.MagicMock()
        ears.transcribe.return_value = "mute"
        ears.cloud_ready.return_value = False
        ears.transcribe_command.return_value = "mute"
        received = []
        wake = vega_voice.WakeListener(
            ears=ears,
            on_wake=lambda *a: None,
            on_command=lambda text, audio=None: received.append(text),
            is_busy=lambda: False,
        )
        audio = np.ones(16000, dtype=np.float32) * 0.05

        with mock.patch("vega_control.is_media_playing", return_value=False), \
             mock.patch("vega_control.other_app_using_mic", return_value=False), \
             mock.patch("voice.friend_voice.is_sleeping", return_value=False):
            # tiny click (<0.35s) still ignored
            wake.direct_command(audio, loud_secs=0.2)
            self.assertEqual(received, [])

            # short command (>=0.35s) + single-word allowlisted command succeeds
            wake.direct_command(audio, loud_secs=0.5)
            self.assertEqual(received, ["mute"])

    def test_openwakeword_hook_degrades_gracefully_when_absent_and_works_when_mocked(self):
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertFalse(vega_voice.openwakeword_available())
            detector = vega_voice.OpenWakeWordDetector()
            self.assertFalse(detector.available)
            self.assertFalse(detector.detect(np.ones(1600, dtype=np.float32)))

        fake_model_instance = mock.MagicMock()
        fake_model_instance.predict.return_value = {"hey_vega": 0.85}
        fake_oww_model_mod = types.ModuleType("openwakeword.model")
        fake_oww_model_mod.Model = lambda: fake_model_instance
        fake_oww_pkg = types.ModuleType("openwakeword")
        fake_oww_pkg.model = fake_oww_model_mod

        with mock.patch("importlib.util.find_spec", return_value=object()), \
             mock.patch.dict(sys.modules, {"openwakeword": fake_oww_pkg, "openwakeword.model": fake_oww_model_mod}):
            self.assertTrue(vega_voice.openwakeword_available())
            detector = vega_voice.OpenWakeWordDetector(threshold=0.5)
            self.assertTrue(detector.available)
            self.assertTrue(detector.detect(np.ones(1600, dtype=np.float32) * 0.2))


class TtsRecoveryAndGroqSttTests(unittest.TestCase):
    def test_mouth_retries_edge_tts_without_online_sapi_fallback_after_transient_error(self):
        mouth = vega_voice.Mouth()
        mouth.use_local_sapi = False
        engines = []
        mouth.on_engine_change = engines.append

        with mock.patch.object(mouth, "_network_available", return_value=True), \
             mock.patch.object(mouth, "_speak_windows") as mock_sapi, \
             mock.patch.object(mouth, "_play") as mock_play, \
             mock.patch.object(
                 mouth,
                 "_edge_to_wav",
                 side_effect=[RuntimeError("transient 503"), ("fake.wav", 0.5)],
             ):
            # An online Edge-TTS failure must not switch to the robotic local Windows voice.
            mouth._speak_english("First reply")
            mock_sapi.assert_not_called()
            self.assertIn("Voice unavailable", engines)
            self.assertFalse(mouth.use_local_sapi)

            # The next reply still retries Edge-TTS and succeeds.
            mouth._speak_english("Second reply")
            self.assertEqual(mock_play.call_count, 1)
            self.assertIn(f"Edge-TTS ({mouth.english_voice})", engines)

    def test_transcribe_audio_groq_uses_auto_detection_and_domain_prompt(self):
        posted = {}

        class FakeResp:
            status_code = 200

            @staticmethod
            def json():
                return {"text": "open vega ide", "language": "english"}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, files=None, data=None):
                posted["url"] = url
                posted["data"] = dict(data or {})
                return FakeResp()

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "gsk_test_dummy"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            res = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm", language="auto")

        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("text"), "open vega ide")
        self.assertEqual(posted["data"].get("response_format"), "verbose_json")
        self.assertNotIn("language", posted["data"])
        self.assertIn("Vega IDE", posted["data"].get("prompt", ""))


class GroqServerSideSttTests(unittest.TestCase):
    """Server-side captured (mono 16 kHz PCM) utterances routed through Groq whisper-large-v3-turbo
    with automatic local/offline fallback, plus truthful backend labeling."""

    def setUp(self):
        self.ears = vega_voice.Ears()
        self.audio = np.ones(16000, dtype=np.float32) * 0.05

    def test_pcm_to_wav_bytes_encodes_mono_16k_16bit(self):
        stereo = np.stack([self.audio, self.audio], axis=1)
        wav_bytes = vega_voice.pcm_to_wav_bytes(stereo)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav_bytes[:12])
        self.assertIn(b"fmt ", wav_bytes[:24])
        # 44-byte canonical header + 16000 samples x 2 bytes, folded to mono
        self.assertEqual(len(wav_bytes), 44 + 2 * 16000)
        # loud captures are clipped safely instead of wrapping
        loud = vega_voice.pcm_to_wav_bytes(np.full(1600, 4.0, dtype=np.float32))
        self.assertEqual(len(loud), 44 + 2 * 1600)

    def test_transcribe_command_prefers_groq_tenglish_and_labels_backend(self):
        tenglish = "YouTube open chesi oka Telugu song play chey"
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch.object(friend_voice, "transcribe_audio_groq",
                               return_value={"ok": True, "text": tenglish, "language": "telugu"}) as groq_call, \
             mock.patch.object(self.ears, "_words", side_effect=AssertionError("local model must not run")):
            out = self.ears.transcribe_command(self.audio)
        self.assertEqual(out, tenglish)
        self.assertEqual(self.ears.last_backend, "groq_whisper_turbo")
        self.assertEqual(self.ears.last_lang, "te")
        self.assertEqual(groq_call.call_args.kwargs.get("filename"), "vega-utterance.wav")
        wav_payload = groq_call.call_args.args[0]
        self.assertTrue(wav_payload.startswith(b"RIFF"))

    def test_transcribe_groq_language_mapping_follows_mode(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch.object(friend_voice, "transcribe_audio_groq",
                               return_value={"ok": True, "text": "open brave"}) as groq_call:
            self.ears.set_language_mode("telugu")
            self.ears.transcribe_groq(self.audio)
            self.assertEqual(groq_call.call_args.kwargs.get("language"), "te")
            self.ears.set_language_mode("english")
            self.ears.transcribe_groq(self.audio)
            self.assertEqual(groq_call.call_args.kwargs.get("language"), "en")
            self.ears.set_language_mode("auto")
            self.ears.transcribe_groq(self.audio)
            self.assertEqual(groq_call.call_args.kwargs.get("language"), "auto")

    def test_groq_failure_429_503_and_offline_fall_back_to_local_whisper(self):
        for broken in (
            {"ok": False, "fallback_to_browser": True, "error": "Groq Whisper HTTP 429 on whisper-large-v3-turbo."},
            {"ok": False, "fallback_to_browser": True, "error": "Groq Whisper HTTP 503 on whisper-large-v3-turbo."},
        ):
            with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
                 mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
                 mock.patch.object(friend_voice, "transcribe_audio_groq", return_value=broken), \
                 mock.patch.object(self.ears, "_words", return_value="open brave") as local_call:
                out = self.ears.transcribe_command(self.audio)
            self.assertEqual(out, "open brave")
            self.assertEqual(self.ears.last_backend, "local_whisper")
            local_call.assert_called_once()

        # offline / low-data mode: Groq is skipped entirely
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(True, "offline")), \
             mock.patch.object(friend_voice, "transcribe_audio_groq",
                               side_effect=AssertionError("offline must not call Groq")), \
             mock.patch.object(self.ears, "_words", return_value="open brave"):
            self.assertIsNone(self.ears.transcribe_groq(self.audio))
            self.assertEqual(self.ears.transcribe_command(self.audio), "open brave")

        # unconfigured key: Groq is skipped entirely
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": ""}, clear=False), \
             mock.patch.object(friend_voice, "transcribe_audio_groq",
                               side_effect=AssertionError("missing key must not call Groq")), \
             mock.patch.object(self.ears, "_words", return_value="open brave"):
            self.assertIsNone(self.ears.transcribe_groq(self.audio))

    def test_groq_hung_request_is_bounded_and_falls_back(self):
        def hung_call(*args, **kwargs):
            time.sleep(1.5)
            return {"ok": True, "text": "too late"}

        t0 = time.time()
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch.object(friend_voice, "transcribe_audio_groq", side_effect=hung_call), \
             mock.patch.object(self.ears, "_words", return_value="open brave"):
            out = self.ears.transcribe_command(self.audio, groq_timeout=0.3)
        self.assertLess(time.time() - t0, 1.0)  # bounded, not stuck on the hung request
        self.assertEqual(out, "open brave")
        self.assertEqual(self.ears.last_backend, "local_whisper")

    def test_wake_word_checks_never_reach_groq(self):
        with mock.patch.object(vega_voice.Ears, "transcribe_groq",
                               side_effect=AssertionError("wake checks must stay local")) as _:
            with mock.patch.object(self.ears, "_words", return_value="hey vega"):
                self.assertEqual(self.ears.transcribe(self.audio, fast=True), "hey vega")


class PythonMicLockCleanupContractTests(unittest.TestCase):
    """AST contract: every mouth.stop() inside the mic endpoints runs inside the try whose
    finally resets S["listening"], so no error can strand the mic lock."""

    @staticmethod
    def _function_node(tree, name):
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                return node
        return None

    @staticmethod
    def _listening_guarded_ranges(fn):
        ranges = []
        for node in ast.walk(fn):
            if not isinstance(node, ast.Try):
                continue
            resets = any(
                isinstance(st, ast.Assign)
                and any(isinstance(t, ast.Subscript) and getattr(t.value, "id", "") == "S" for t in st.targets)
                and isinstance(st.value, ast.Constant) and st.value.value is False
                for st in node.finalbody
            )
            if resets:
                end = max((st.end_lineno or st.lineno) for st in node.finalbody)
                ranges.append((node.lineno, end))
        return ranges

    @staticmethod
    def _mouth_stop_lines(fn):
        lines = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "stop" and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id == "mouth":
                lines.add(node.lineno)
        return lines

    def test_mic_endpoints_mouth_stop_inside_listening_finally_guard(self):
        tree = ast.parse((PROJECT_ROOT / "vega_webview.py").read_text(encoding="utf-8"))
        for endpoint in ("record_and_transcribe", "voice_listen_local_endpoint"):
            fn = self._function_node(tree, endpoint)
            self.assertIsNotNone(fn, f"{endpoint} missing from vega_webview.py")
            guarded = self._listening_guarded_ranges(fn)
            self.assertTrue(guarded, f"{endpoint} has no finally block resetting S['listening']")
            for line in self._mouth_stop_lines(fn):
                self.assertTrue(any(lo <= line <= hi for lo, hi in guarded),
                                f"{endpoint}: mouth.stop() at line {line} sits outside the listening lock guard")


class GroqFriendVoiceFallbackTests(unittest.TestCase):
    """friend_voice.transcribe_audio_groq degrades gracefully to browser SpeechRecognition."""

    def test_missing_key_returns_browser_fallback_without_network(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": ""}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("httpx.Client", side_effect=AssertionError("no key: no HTTP client allowed")):
            res = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm")
        self.assertFalse(res.get("ok"))
        self.assertTrue(res.get("fallback_to_browser"))
        self.assertIn("GROQ_API_KEY", res.get("error", ""))

    def test_offline_mode_returns_browser_fallback_without_network(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(True, "offline")), \
             mock.patch("httpx.Client", side_effect=AssertionError("offline: no HTTP client allowed")):
            res = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm")
        self.assertFalse(res.get("ok"))
        self.assertTrue(res.get("fallback_to_browser"))

    def test_429_on_turbo_falls_back_to_whisper_large_v3(self):
        posted_models = []

        class FakeResp:
            def __init__(self, status_code):
                self.status_code = status_code

            @staticmethod
            def json():
                return {"text": "హలో వేగా open brave"}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, files=None, data=None):
                posted_models.append(data.get("model"))
                return FakeResp(429 if data.get("model") == "whisper-large-v3-turbo" else 200)

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            res = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm")
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("model"), "whisper-large-v3")
        self.assertEqual(posted_models, ["whisper-large-v3-turbo", "whisper-large-v3"])

    def test_persistent_5xx_returns_browser_fallback(self):
        class FakeResp:
            status_code = 503

            @staticmethod
            def json():
                return {}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, files=None, data=None):
                return FakeResp()

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "[redacted:secret]"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            res = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm")
        self.assertFalse(res.get("ok"))
        self.assertTrue(res.get("fallback_to_browser"))
        self.assertIn("503", res.get("error", ""))


class FrontendVoiceBargeInContractTests(unittest.TestCase):
    def test_shared_audio_manager_and_chat_barge_in_contracts(self):
        app_js = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        audio_js = (PROJECT_ROOT / "web" / "audio.js").read_text(encoding="utf-8")

        mic_flow = app_js.split("function startRecording()", 1)[1].split("function stopRecording()", 1)[0]
        self.assertIn("VegaAudioManager.stopAllSpeech(false)", mic_flow)
        self.assertIn('fetch("/api/voice/stop"', mic_flow)
        self.assertIn("promptInput.value = res.text", mic_flow)
        self.assertIn("window.VegaAudioManager = window.VegaAudioManager || new VegaAudioManager()", audio_js)
        self.assertIn("cancelAudio()", audio_js)
        self.assertIn("acquireStream(consumerId)", audio_js)
        self.assertIn("releaseStream(consumerId)", audio_js)
        self.assertIn("shouldPlaySpeech(text", audio_js)
        self.assertIn("VegaAudioManager.stopAllSpeech(true)", app_js)


if __name__ == "__main__":
    unittest.main()

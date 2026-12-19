"""Deterministic unit tests for the live voice-test bug fixes:
1. wake-listener vs manual mic handoff (no "still in use by Vega's listener"),
2. Telugu Edge-TTS routing (te-IN voice only for Telugu-script text),
3. Tenglish Groq Whisper vocabulary hints + wake-phrase stripping,
4. deterministic multi-step YouTube / Brave play commands,
5. compound Tenglish action planner + Brave Windows lookup + clean YouTube watch?v= queries
   + silent English failover (no "Couldn't speak Telugu" banner on English replies).

Everything is mocked: no microphone, network, audio device, browser or shell is touched.
"""

import os
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import vega_control  # noqa: E402
import vega_core  # noqa: E402
import vega_voice  # noqa: E402
from voice import friend_voice  # noqa: E402


class PendingConfirmationTests(unittest.TestCase):
    class Subject(vega_control.ControlMixin):
        pass

    def setUp(self):
        self.subject = self.Subject()
        self.subject._source = "laptop"

    def test_pending_confirmation_expires_after_thirty_seconds(self):
        action = mock.Mock()
        with mock.patch("vega_control.time.time", return_value=100):
            self.subject.ask_confirm("Close Brave?", action)
        with mock.patch("vega_control.time.time", return_value=131):
            result = self.subject.check_confirm("maybe")
        self.assertIn("expired", result["text"].lower())
        self.assertIsNone(self.subject.pending_action)
        action.assert_not_called()

    def test_second_unclear_confirmation_attempt_cancels(self):
        with mock.patch("vega_control.time.time", return_value=100):
            self.subject.ask_confirm("Close Brave?", mock.Mock())
            first = self.subject.check_confirm("maybe")
            second = self.subject.check_confirm("still not sure")
        self.assertIn("Sorry, I didn't catch that", first["text"])
        self.assertIn("cancelled", second["text"].lower())
        self.assertNotIn("Sorry, I didn't catch that", second["text"])
        self.assertIsNone(self.subject.pending_action)

    def test_new_open_command_discards_pending_confirmation(self):
        action = mock.Mock()
        with mock.patch("vega_control.time.time", return_value=100):
            self.subject.ask_confirm("Close Brave?", action)
            result = self.subject.check_confirm("open gmail")
        self.assertIsNone(result)
        self.assertIsNone(self.subject.pending_action)
        self.assertTrue(vega_control.is_system_command("open gmail"))
        action.assert_not_called()


class SpeechStateCleanupTests(unittest.TestCase):
    def _mouth(self):
        return vega_voice.Mouth()

    def test_tts_error_always_broadcasts_speech_stop(self):
        mouth = self._mouth()
        events = []
        mouth.on_speech_stop = lambda: events.append("stop")
        with mock.patch.object(vega_voice, "IS_WINDOWS", True), \
             mock.patch.object(mouth, "_speak_english", side_effect=RuntimeError("TTS failed")), \
             mock.patch.object(mouth, "_network_available", return_value=True), \
             mock.patch.object(mouth, "_warn_once"), \
             mock.patch.object(vega_voice, "log_problem"):
            mouth.speak_item("test utterance", lang="en")
        self.assertEqual(events, ["stop"])
        self.assertFalse(mouth.speaking.is_set())

    def test_interrupting_tts_broadcasts_speech_stop(self):
        mouth = self._mouth()
        events = []
        mouth.on_speech_stop = lambda: events.append("stop")
        mouth.speaking.set()
        mouth.q.put(("test utterance", "en"))
        mouth.stop()
        self.assertEqual(events, ["stop"])
        self.assertFalse(mouth.speaking.is_set())
        self.assertTrue(mouth.q.empty())

    def test_echo_guard_expires_after_short_cooldown(self):
        mouth = self._mouth()
        mouth.last_spoke = 9.7
        with mock.patch("vega_voice.time.time", return_value=10.0):
            self.assertTrue(mouth.busy())
        mouth.last_spoke = 9.5
        with mock.patch("vega_voice.time.time", return_value=10.0):
            self.assertFalse(mouth.busy())


class RestoredVoicePreferenceTests(unittest.TestCase):
    def test_edge_neerja_is_the_default_voice(self):
        self.assertEqual(friend_voice.DEFAULT_VOICE_ID, "en-IN-NeerjaNeural")
        self.assertEqual(vega_voice.Mouth().english_voice, "en-IN-NeerjaNeural")

    def test_online_edge_tts_failure_does_not_fall_back_to_windows_sapi(self):
        mouth = vega_voice.Mouth()
        mouth.use_local_sapi = False
        engine_changes = []
        mouth.on_engine_change = engine_changes.append
        with mock.patch.object(mouth, "_edge_to_wav", side_effect=RuntimeError("temporary network issue")), \
             mock.patch.object(mouth, "_network_available", return_value=True), \
             mock.patch.object(mouth, "_speak_windows") as speak_windows, \
             mock.patch.object(mouth, "_warn_once"):
            result = mouth._speak_english("A spoken response")
        self.assertIsNone(result)
        speak_windows.assert_not_called()
        self.assertEqual(engine_changes, ["Voice unavailable"])


class MicHandoffTests(unittest.TestCase):
    """BUG 1: clicking the manual mic never fails with "still in use by Vega's listener"."""

    def _listener(self, **kw):
        ears = mock.MagicMock()
        ears.transcribe.return_value = ""
        ears.transcribe_command.return_value = ""
        return vega_voice.WakeListener(
            ears=ears, on_wake=lambda *a: None, on_command=lambda *a, **k: None,
            is_busy=lambda: False, **kw)

    def test_abortable_call_drops_result_when_manual_mic_pauses_listener(self):
        wake = self._listener()
        started = threading.Event()
        release = threading.Event()

        def slow_transcribe(*args, **kwargs):
            started.set()
            release.wait(5.0)  # a long Groq / local Whisper transcription
            return "hey vega open brave"

        t0 = time.time()
        with mock.patch.object(wake, "paused") as paused:
            paused.is_set.return_value = False
            result_holder = {}
            done = threading.Event()

            def run():
                result_holder["value"] = wake._abortable_call(slow_transcribe)
                done.set()

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            started.wait(2.0)
            # the manual mic clicks: pause must release the listener within ~1.5 s
            paused.is_set.return_value = True
            done.wait(1.5)
            self.assertTrue(done.is_set(), "listener did not yield the mic within the pause window")
            self.assertIsNone(result_holder["value"])
            release.set()
        self.assertLess(time.time() - t0, 3.0)
        release.set()

    def test_pause_for_capture_waits_for_stream_close_within_1_5s(self):
        wake = self._listener()
        wake._stream_open = True
        wake._stream_closed.clear()
        results = {}
        thread = threading.Thread(
            target=lambda: results.update(ok=wake.pause_for_capture(1.5)), daemon=True)
        thread.start()
        time.sleep(0.2)
        # the listener loop finally closes its InputStream (as run()'s finally block does)
        with wake._stream_lock:
            wake._stream_open = False
            wake._stream_closed.set()
        thread.join(2.0)
        self.assertTrue(results.get("ok"), "pause_for_capture must return once the stream closes")

    def test_busy_listener_yields_mic_and_never_dispatches_abandoned_turn(self):
        """The real contention path: the wake listener is mid-transcription when the manual mic starts."""
        wake = self._listener()
        wake.enabled.set()
        release = threading.Event()
        started = threading.Event()

        def slow_transcribe(audio, prompt=None, **kwargs):
            started.set()
            release.wait(5.0)
            return "what's the weather"

        wake.ears.transcribe_command.side_effect = slow_transcribe
        received = []
        wake.on_command = lambda text, audio=None: received.append(text)

        # "Hey Vega, what's the weather" heard quickly by the fast model, then the slow model runs
        wake.ears.transcribe.return_value = "hey vega what's the weather"
        # settle the adaptive noise floor with silence, then speech, then a pause (0.1 s blocks)
        blocks = [np.zeros(2400, dtype=np.float32)] * 8 \
            + [np.ones(2400, dtype=np.float32) * 0.5] * 10 \
            + [np.zeros(2400, dtype=np.float32)] * 12

        received = []
        wake.on_command = lambda text, audio=None: received.append(text)

        with mock.patch.object(vega_voice, "beep"), \
             mock.patch.object(vega_voice.WakeListener, "notify_wake", lambda self, audio: None):
            import queue as _queue
            q = _queue.Queue()
            for b in blocks:
                q.put(b)
            loop_thread = threading.Thread(target=lambda: wake._loop(q), daemon=True)
            loop_thread.start()
            try:
                self.assertTrue(started.wait(4.0), "listener never reached its transcription step")
                self.assertTrue(wake.pause_for_capture(1.5),
                                "manual mic could not take the mic from Vega's listener")
                self.assertEqual(received, [], "an abandoned wake turn must not run as a command")
            finally:
                release.set()
                wake.paused.set()
                wake._stream_closed.set()

    def test_record_and_transcribe_pauses_with_bounded_1_5s_window(self):
        """The manual-mic endpoint path pauses the wake listener with the clean ~1.5 s event/lock."""
        tree_root = PROJECT_ROOT / "vega_webview.py"
        source = tree_root.read_text(encoding="utf-8")
        self.assertIn("wake.pause_for_capture(1.5)", source,
                      "record_and_transcribe must use the bounded clean pause")
        self.assertNotIn("wake.pause_for_capture()", source)


class TeluguTtsRoutingTests(unittest.TestCase):
    """BUG 2: te-IN-ShrutiNeural only for Telugu-script text; silent en-IN-NeerjaNeural failover."""

    def _mouth(self):
        mouth = vega_voice.Mouth()
        mouth.use_local_sapi = False
        mouth.telugu = False
        mouth.telugu_voice = "te-IN-ShrutiNeural"
        mouth.english_voice = "en-IN-NeerjaNeural"
        return mouth

    _WAV = ("fake.wav", 0.5)  # a mocked Edge-TTS synth result, so the happy path always proceeds

    def test_english_reply_after_telugu_song_prompt_stays_on_english_voice(self):
        mouth = self._mouth()
        with mock.patch.object(mouth, "_edge_to_wav", return_value=self._WAV) as edge, \
             mock.patch.object(mouth, "_play"), \
             mock.patch.object(mouth, "to_telugu", side_effect=AssertionError("no translation allowed")) as tr:
            mouth.speak_item("I can't do that yet.", lang="te")  # prompt said "play a Telugu song"
        self.assertEqual(edge.call_args.args, ("I can't do that yet.", "en-IN-NeerjaNeural"))
        tr.assert_not_called()

    def test_telugu_script_text_uses_shruti_voice(self):
        mouth = self._mouth()
        telugu_text = "\u0C12\u0C15 \u0C24\u0C46\u0C32\u0C41\u0C17\u0C41 \u0C2A\u0C3E\u0C1F \u0C35\u0C3F\u0C28\u0C3E\u0C32\u0C3F"  # "oka telugu paata vinaali"
        with mock.patch.object(mouth, "_edge_to_wav", return_value=self._WAV) as edge, \
             mock.patch.object(mouth, "_play"), \
             mock.patch.object(mouth, "to_telugu", side_effect=AssertionError("Telugu text needs no translation")):
            mouth.speak_item(telugu_text, lang="te")
        self.assertEqual(edge.call_args.args, (telugu_text, "te-IN-ShrutiNeural"))

    def test_explicit_telugu_output_translates_latin_reply(self):
        mouth = self._mouth()
        mouth.telugu = True  # "voice_language: telugu" explicitly switched on
        with mock.patch.object(mouth, "_edge_to_wav", return_value=self._WAV) as edge, \
             mock.patch.object(mouth, "_play"), \
             mock.patch.object(mouth, "to_telugu", return_value="\u0C28\u0C47\u0C28\u0C41 \u0C05\u0C30\u0C4D\u0C25\u0C2E\u0C3E\u0C2F\u0C3F\u0C02\u0C26\u0C3F") as tr:
            mouth.speak_item("Okay, I understood.", lang="te")
        tr.assert_called_once()
        self.assertEqual(edge.call_args.args, ("\u0C28\u0C47\u0C28\u0C41 \u0C05\u0C30\u0C4D\u0C25\u0C2E\u0C3E\u0C2F\u0C3F\u0C02\u0C26\u0C3F", "te-IN-ShrutiNeural"))

    def test_te_voice_with_latin_text_silently_falls_back_to_english_voice(self):
        # A te-* voice selected as TTS voice must still read Latin replies (defense in depth)
        mouth = self._mouth()
        mouth.english_voice = "te-IN-ShrutiNeural"
        with mock.patch.object(mouth, "_edge_to_wav", return_value=self._WAV) as edge, \
             mock.patch.object(mouth, "_play"):
            mouth._speak_english("Just talking to you.")
        self.assertEqual(edge.call_args.args, ("Just talking to you.", "en-IN-NeerjaNeural"))

    def test_shruti_communicate_params_are_valid(self):
        """edge_tts.Communicate gets (Telugu text, te-IN-ShrutiNeural) with no malformed rate/pitch."""
        mouth = self._mouth()
        fake_edge = types.ModuleType("edge_tts")

        comm_calls = {}

        class FakeCommunicate:
            def __init__(self, *args, **kwargs):
                comm_calls["args"] = args
                comm_calls["kwargs"] = kwargs

            async def stream(self):
                return
                yield  # pragma: no cover

        fake_edge.Communicate = FakeCommunicate
        fake_av = types.ModuleType("av")

        class _Empty:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def decode(self, audio=0):
                return iter(())

        fake_av.open = lambda *a, **k: _Empty()
        fake_av.AudioResampler = lambda **k: types.SimpleNamespace(resample=lambda x: iter(()))
        telugu_text = "\u0C12\u0C15 \u0C24\u0C46\u0C32\u0C41\u0C17\u0C41 \u0C2A\u0C3E\u0C1F"
        with mock.patch.dict(sys.modules, {"edge_tts": fake_edge, "av": fake_av}):
            with self.assertRaises(Exception):  # no audio comes out of the fake stream on purpose
                mouth._edge_to_wav(telugu_text, "te-IN-ShrutiNeural")
        self.assertEqual(comm_calls["args"], (telugu_text, "te-IN-ShrutiNeural"))
        self.assertNotIn("rate", comm_calls["kwargs"], "no malformed rate string may reach Communicate")
        self.assertNotIn("pitch", comm_calls["kwargs"], "no malformed pitch string may reach Communicate")


class TenglishWhisperHintTests(unittest.TestCase):
    """BUG 3: Groq Whisper gets Tenglish vocabulary hints; wake phrases are stripped before routing."""

    def test_auto_language_hallucination_retries_groq_in_english(self):
        requests = []

        class FakeResp:
            status_code = 200

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, files=None, data=None):
                requests.append(dict(data or {}))
                if data and data.get("language") == "en":
                    return FakeResp({"text": "Hey Vega, open Brave", "language": "english"})
                return FakeResp({"text": "Hef ég að?", "language": "icelandic"})

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "x"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            result = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm")

        self.assertTrue(result["ok"])
        self.assertEqual(result["text"], "Hey Vega, open Brave")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["response_format"], "verbose_json")
        self.assertNotIn("language", requests[0])
        self.assertEqual(requests[1]["language"], "en")
        self.assertIn("open chesi", requests[1]["prompt"])

    def test_groq_stt_default_prompt_carries_tenglish_vocabulary(self):
        posted = {}

        class FakeResp:
            status_code = 200

            @staticmethod
            def json():
                return {"text": "open brave", "language": "english"}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, files=None, data=None):
                posted["data"] = dict(data or {})
                return FakeResp()

        with mock.patch.dict(__import__("os").environ, {"VEGA_CI_MODE": "0"}, clear=False), \
             mock.patch.dict(__import__("os").environ, {"GROQ_API_KEY": "x"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm")
        prompt = posted["data"].get("prompt", "")
        for phrase in ("open chey", "open chesi", "play chey", "oka Telugu song", "em song idhi", "pampandi"):
            self.assertIn(phrase, prompt, f"missing Tenglish hint {phrase!r}")

    def test_local_whisper_hint_includes_tenglish_phrases(self):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            vega = vega_core.Vega()
        hint = vega.speech_hint()
        for phrase in ("open chey", "open chesi", "play chey", "oka Telugu song", "em song idhi", "pampandi"):
            self.assertIn(phrase, hint)
        hotwords = vega.speech_hotwords()
        self.assertIn("open chesi", hotwords)

    def test_wake_phrases_stripped_before_command_routing(self):
        cases = [
            ("hey vega open brave", "open brave"),
            ("Vega, Brave, open YouTube, play a Telugu song", "Brave, open YouTube, play a Telugu song"),
            ("open brave hey vega", "open brave"),
            ("vega, what's the weather", "what's the weather"),
            ("hey vega", ""),
            ("open vega ide", "open vega ide"),  # app name is not a wake phrase
            ("play a telugu song", "play a telugu song"),
        ]
        for raw, want in cases:
            self.assertEqual(vega_voice.strip_wake_phrases(raw), want)

    def test_clean_command_strips_trailing_wake_phrase(self):
        self.assertEqual(vega_core.clean_command("open brave hey vega"), "open brave")
        self.assertEqual(vega_core.clean_command("what's the weather vega?"), "what's the weather")
        # leading strip still intact
        self.assertEqual(vega_core.clean_command("Hey Vega, open Vega IDE!"), "open vega ide")

    def test_whisper_comma_punctuation_is_normalized_before_command_and_confirmation_matching(self):
        command = vega_core.clean_command("Close, Chrome")
        self.assertEqual(command, "close chrome")
        self.assertTrue(vega_control.is_system_command(command))

        subject = PendingConfirmationTests.Subject()
        action = mock.Mock()
        subject._source = "laptop"
        subject.ask_confirm("Close Chrome?", action)
        confirmation = vega_core.clean_command("Yes, please")
        subject.check_confirm(confirmation)
        action.assert_called_once_with()

    def test_on_voice_command_strips_wake_phrases(self):
        source = (PROJECT_ROOT / "vega_webview.py").read_text(encoding="utf-8")
        self.assertIn("vega_voice.strip_wake_phrases(text)", source)


class YoutubePlayRoutingTests(unittest.TestCase):
    """BUG 4: multi-step YouTube / Brave play commands route deterministically."""

    @classmethod
    def setUpClass(cls):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            cls.vega = vega_core.Vega()

    def test_tenglish_multi_step_rules_normalize(self):
        cases = [
            ("brave lo youtube open chesi oka telugu song play chey",
             "open youtube in brave and play telugu song"),
            ("youtube open chesi nadaka nadaka play chey",
             "open youtube and play nadaka nadaka"),
            ("youtube lo em song idhi play chey", "search youtube for em song idhi"),
            ("brave lo youtube open chesi oka telugu song play chey ra",
             "open youtube in brave and play telugu song"),
        ]
        for raw, want in cases:
            self.assertEqual(vega_control.tenglish_to_command(raw), want)

    def test_existing_tenglish_rules_unchanged(self):
        self.assertEqual(vega_control.tenglish_to_command("sound penchu"), "volume up")
        self.assertEqual(vega_control.tenglish_to_command("whatsapp ki call cheyyi"), "call whatsapp")

    def test_example_command_matches_with_brave(self):
        # the real pipeline order: clean_command -> tenglish_to_command -> skills
        t1 = vega_control.tenglish_to_command(vega_core.clean_command(
            "Vega, Brave, open YouTube, play a Telugu song"))
        got = self.vega._youtube_play_steps(t1)
        self.assertEqual(got, ("a telugu song", "brave"))
        t2 = vega_control.tenglish_to_command(vega_core.clean_command(
            "Brave lo YouTube open chesi oka Telugu song play chey"))
        got = self.vega._youtube_play_steps(t2)
        self.assertEqual(got, ("telugu song", "brave"))

    def test_simple_open_play_commands_match_without_browser(self):
        self.assertEqual(self.vega._youtube_play_steps(vega_core.clean_command("open YouTube and play butta bomma")),
                         ("butta bomma", None))
        self.assertEqual(self.vega._youtube_play_steps(vega_core.clean_command("open YouTube play a telugu song")),
                         ("a telugu song", None))

    def test_non_play_and_plain_play_commands_are_left_alone(self):
        self.assertIsNone(self.vega._youtube_play_steps(vega_core.clean_command("open YouTube")))
        self.assertIsNone(self.vega._youtube_play_steps(vega_core.clean_command("open Chrome and play nadaka nadaka")))

    def test_handle_routes_examples_without_falling_to_chat(self):
        with mock.patch("vega_control.resolve_youtube_watch_url", return_value=None), \
             mock.patch("vega_control.launch_url_in_browser", return_value=True) as launch, \
             mock.patch("vega_core.webbrowser.open", side_effect=AssertionError("never spawn real browser")), \
             mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"), \
             mock.patch.object(vega_core.Vega, "chat", side_effect=AssertionError("must stay deterministic")):
            r1 = self.vega.handle("Vega, Brave, open YouTube, play a Telugu song", source="laptop")
            r2 = self.vega.handle("Brave lo YouTube open chesi oka Telugu song play chey", source="laptop")
        self.assertEqual(r1["text"], "Opening YouTube in Brave to play a telugu song.")
        self.assertEqual(r2["text"], "Opening YouTube in Brave to play telugu song.")
        urls = [c.args[0] for c in launch.call_args_list]
        for url in urls:
            self.assertTrue(url.startswith("https://www.youtube.com/results?search_query="))

    def test_play_youtube_uses_explicit_executable_without_shell(self):
        import inspect
        src = inspect.getsource(vega_control.launch_url_in_browser)
        self.assertIn("subprocess.Popen([exe_path, url]", src)
        # guard tokens are split so this test file itself stays free of unsafe literals
        self.assertNotIn("shell=" + "True", src)
        self.assertNotIn("os." + "system", src)
        with mock.patch("vega_control.resolve_youtube_watch_url", return_value=None), \
             mock.patch("vega_control.launch_url_in_browser", return_value=True) as launch, \
             mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"), \
             mock.patch("vega_core.webbrowser.open", side_effect=AssertionError("Brave was installed")) as wb:
            res = self.vega._play_youtube("a Telugu song", "brave")
        self.assertEqual(res["text"], "Opening YouTube in Brave to play a Telugu song.")
        url = launch.call_args.args[0]
        self.assertEqual(url, "https://www.youtube.com/results?search_query=a%20Telugu%20song")
        wb.assert_not_called()

    def test_missing_brave_falls_back_to_default_browser(self):
        with mock.patch("vega_control.resolve_youtube_watch_url", return_value=None), \
             mock.patch.object(vega_core.Vega, "browser_exe", return_value=None), \
             mock.patch("vega_core.webbrowser.open", return_value=True) as wb:
            res = self.vega._play_youtube("a Telugu song", "brave")
        self.assertEqual(res["text"], "Opening YouTube to play a Telugu song.")
        wb.assert_called_once()

    def test_chat_fast_path_keeps_youtube_routing_deterministic(self):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            vega = vega_core.Vega()
        with mock.patch.object(vega, "chat", side_effect=AssertionError("fell to chat")) as chat, \
             mock.patch("vega_control.resolve_youtube_watch_url", return_value=None), \
             mock.patch("vega_control.launch_url_in_browser", return_value=True), \
             mock.patch("vega_core.webbrowser.open", return_value=True), \
             mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"):
            res = vega.handle("open youtube and play nadaka nadaka", source="laptop",
                              preferred_provider="local", mode="chat")
        chat.assert_not_called()
        self.assertIn("Opening YouTube", res["text"])


class CompoundActionPlannerTests(unittest.TestCase):
    """BUG 5: compound Tenglish commands route to the structured action planner, Brave resolves
    from every standard Windows location, YouTube search text is clean, and watch?v= resolves."""

    @classmethod
    def setUpClass(cls):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            cls.vega = vega_core.Vega()

    def test_compound_tenglish_plans(self):
        cases = [
            ("chat gpt open chesi andhulo new chat",
             {"browser": None, "app_or_site": "chatgpt", "sub_action": {"kind": "new_chat"}}),
            ("codex open chesi andhulo new chat open cheyyi",
             {"browser": None, "app_or_site": "codex", "sub_action": {"kind": "new_chat"}}),
            ("brave lo youtube open chesi oka telugu song play chey",
             {"browser": "brave", "app_or_site": "youtube", "sub_action": {"kind": "play", "query": "telugu song"}}),
            ("open youtube in brave and play telugu song",
             {"browser": "brave", "app_or_site": "youtube", "sub_action": {"kind": "play", "query": "telugu song"}}),
            ("open chatgpt and start a new chat",
             {"browser": None, "app_or_site": "chatgpt", "sub_action": {"kind": "new_chat"}}),
        ]
        for text, want in cases:
            self.assertEqual(vega_control.plan_compound_action(text), want, text)

    def test_planner_ignores_single_apps_questions_and_talk(self):
        self.assertIsNone(vega_control.plan_compound_action("open brave"))
        self.assertIsNone(vega_control.plan_compound_action("how do i open chatgpt and start a new chat"))
        self.assertIsNone(vega_control.plan_compound_action("why did you open chatgpt and play songs"))
        self.assertIsNone(vega_control.plan_compound_action(""))

    def test_compound_commands_never_report_couldnt_find_an_app(self):
        for text in ("chat gpt open chesi andhulo new chat",
                     "codex open chesi andhulo new chat open cheyyi",
                     "brave lo youtube open chesi oka telugu song play chey"):
            with mock.patch("vega_control.resolve_youtube_watch_url", return_value=None), \
                 mock.patch("vega_control.launch_url_in_browser", return_value=True), \
                 mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"), \
                 mock.patch("vega_core.webbrowser.open", return_value=True), \
                 mock.patch.object(vega_core.Vega, "chat", side_effect=AssertionError("must stay deterministic")):
                out = self.vega.handle(text, source="laptop")
            self.assertNotIn("couldn't find an app", str(out.get("text", "")), text)

    def test_compound_new_chat_opens_the_fresh_chat_url(self):
        with mock.patch("vega_core.webbrowser.open", return_value=True) as wb, \
             mock.patch.object(vega_core.Vega, "chat", side_effect=AssertionError("must stay deterministic")):
            out = self.vega.handle("chat gpt open chesi andhulo new chat", source="laptop")
        self.assertEqual(out["text"], "Opening ChatGPT with a fresh chat.")
        self.assertEqual(wb.call_args.args[0], "https://chatgpt.com/")

    def test_compound_open_matcher_guard_in_open_thing(self):
        # the corrupted tenglish rewrite of "codex ... open cheyyi" never becomes a literal app name
        with mock.patch("vega_core.webbrowser.open", return_value=True) as wb, \
             mock.patch.object(vega_core.Vega, "chat", side_effect=AssertionError("must stay deterministic")):
            out = self.vega.handle("open codex open chesi andhulo new chat", source="laptop")
        self.assertEqual(out["text"], "Opening Codex with a fresh chat.")
        self.assertEqual(wb.call_args.args[0], "https://chatgpt.com/codex")

    def test_chat_fast_path_keeps_compound_commands_deterministic(self):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            vega = vega_core.Vega()
        with mock.patch.object(vega, "chat", side_effect=AssertionError("compound must not go to chat")) as chat, \
             mock.patch("vega_core.webbrowser.open", return_value=True):
            out = vega.handle("chat gpt open chesi andhulo new chat", source="laptop",
                              preferred_provider="local", mode="chat")
        chat.assert_not_called()
        self.assertEqual(out["text"], "Opening ChatGPT with a fresh chat.")

    def test_compound_youtube_play_launches_brave_with_watch_url(self):
        with mock.patch("vega_control.resolve_youtube_watch_url",
                        return_value="https://www.youtube.com/watch?v=t3suA2x0ab1"), \
             mock.patch("vega_control.launch_url_in_browser", return_value=True) as launch, \
             mock.patch("vega_core.webbrowser.open", side_effect=AssertionError("never spawn real browser")), \
             mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"), \
             mock.patch.object(vega_core.Vega, "chat", side_effect=AssertionError("must stay deterministic")):
            out = self.vega.handle("brave lo youtube open chesi oka telugu song play chey", source="laptop")
        self.assertEqual(out["text"], "Opening YouTube in Brave to play telugu song.")
        self.assertEqual(launch.call_args.args[0], "https://www.youtube.com/watch?v=t3suA2x0ab1")

    def test_play_youtube_falls_back_to_the_search_page(self):
        with mock.patch("vega_control.resolve_youtube_watch_url", return_value=None), \
             mock.patch("vega_control.launch_url_in_browser", return_value=True) as launch, \
             mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"):
            self.vega._play_youtube("telugu song", "brave")
        self.assertEqual(launch.call_args.args[0],
                         "https://www.youtube.com/results?search_query=telugu%20song")

    def test_watch_url_resolution_and_failures(self):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b'{"videoId":"dQw4w9WgXcQ"}'

        with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
            self.assertEqual(vega_control.resolve_youtube_watch_url("telugu song"),
                             "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertIsNone(vega_control.resolve_youtube_watch_url("telugu song"))
        self.assertIsNone(vega_control.resolve_youtube_watch_url(""))

    def test_clean_play_query_strips_tenglish_action_words(self):
        self.assertEqual(vega_control.clean_play_query(
            "brave lo youtube open chesi oka telugu song play chey"), "telugu song")
        self.assertEqual(vega_control.clean_play_query("oka telugu song"), "telugu song")
        self.assertEqual(vega_control.clean_play_query("play butta bomma"), "butta bomma")
        self.assertEqual(vega_control.clean_play_query("telugu song"), "telugu song")

    def test_brave_lookup_checks_all_standard_windows_paths(self):
        target = r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
        with mock.patch.dict(os.environ, {"ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": "",
                                          "LOCALAPPDATA": ""}, clear=False), \
             mock.patch.object(vega_control.os.path, "isfile",
                               side_effect=lambda p: os.path.normcase(str(p)) == os.path.normcase(target)):
            self.assertEqual(vega_control.find_browser_executable("brave"), target)

    def test_brave_lookup_registry_and_which_fallbacks(self):
        reg_val = r"C:\BraveReg\brave.exe"
        which_val = r"C:\BraveBin\brave.exe"

        class FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class FakeWinreg:
            HKEY_LOCAL_MACHINE = 1
            HKEY_CURRENT_USER = 2

            @staticmethod
            def OpenKey(hive, path):
                return FakeKey()

            @staticmethod
            def QueryValueEx(key, name):
                return reg_val, 1

        # nothing under the standard roots: the Registry App Paths\brave.exe value wins
        with mock.patch.dict(os.environ, {"ProgramFiles": "", "ProgramFiles(x86)": "", "LOCALAPPDATA": ""}), \
             mock.patch.object(vega_control, "winreg", FakeWinreg), \
             mock.patch.object(vega_control.os.path, "isfile",
                               side_effect=lambda p: str(p).lower() == reg_val.lower()), \
             mock.patch("shutil.which", side_effect=AssertionError("which must not run before the registry")):
            self.assertEqual(vega_control.find_browser_executable("brave"), reg_val)

        # no registry either: shutil.which is the last resort
        with mock.patch.dict(os.environ, {"ProgramFiles": "", "ProgramFiles(x86)": "", "LOCALAPPDATA": ""}), \
             mock.patch.object(vega_control, "winreg", None), \
             mock.patch.object(vega_control.os.path, "isfile",
                               side_effect=lambda p: str(p).lower() == which_val.lower()), \
             mock.patch("shutil.which", return_value=which_val):
            self.assertEqual(vega_control.find_browser_executable("brave"), which_val)

    def test_brave_lookup_never_uses_a_shell_or_launches(self):
        with mock.patch("vega_control.subprocess.Popen", side_effect=AssertionError("never launch")), \
             mock.patch("vega_control.subprocess.run", side_effect=AssertionError("no shell")), \
             mock.patch.object(vega_control.os.path, "isfile", return_value=False), \
             mock.patch.dict(os.environ, {"ProgramFiles": "", "ProgramFiles(x86)": "", "LOCALAPPDATA": ""}), \
             mock.patch.object(vega_control, "winreg", None), \
             mock.patch("shutil.which", return_value=None):
            self.assertIsNone(vega_control.find_browser_executable("brave"))

    def test_browser_exe_delegates_to_the_full_lookup(self):
        found = r"C:\BraveReg\brave.exe"
        with mock.patch("vega_control.find_browser_executable", return_value=found) as fb:
            self.assertEqual(self.vega.browser_exe("brave"), found)
        fb.assert_called_once_with("brave")

    def test_run_action_plan_launches_brave_without_shell(self):
        import inspect
        with mock.patch.object(vega_core.Vega, "browser_exe", return_value=r"C:\fake\brave.exe"), \
             mock.patch("vega_control.resolve_youtube_watch_url",
                        return_value="https://www.youtube.com/watch?v=t3suA2x0ab1"), \
             mock.patch("vega_control.launch_url_in_browser", return_value=True) as launch:
            out = self.vega.run_action_plan({"browser": "brave", "app_or_site": "youtube",
                                             "sub_action": {"kind": "play", "query": "telugu song"}})
        self.assertEqual(out["text"], "Opening YouTube in Brave to play telugu song.")
        self.assertEqual(launch.call_args.args[0], "https://www.youtube.com/watch?v=t3suA2x0ab1")
        self.assertNotIn("shell=" + "True", inspect.getsource(vega_control.launch_url_in_browser))

    def test_run_action_plan_returns_none_for_unknown_targets(self):
        self.assertIsNone(self.vega.run_action_plan({"browser": None, "app_or_site": "my diary",
                                                     "sub_action": None}))

    def test_validate_action_plan_never_runs_unknown_kinds(self):
        self.assertIsNone(vega_control.validate_action_plan({"browser": "brave", "app_or_site": "youtube",
                                                             "sub_action": {"kind": "format_c_drive"}}))
        self.assertIsNone(vega_control.validate_action_plan({"app_or_site": ""}))
        self.assertIsNone(vega_control.validate_action_plan("not a dict"))
        self.assertIsNone(vega_control.validate_action_plan({"browser": "brave", "app_or_site": "youtube",
                                                             "sub_action": {"kind": "play", "query": ""}}))
        plan = vega_control.validate_action_plan({"browser": "safari", "app_or_site": "YouTube",
                                                  "sub_action": {"kind": "play", "query": "oka telugu song play chey"}})
        self.assertEqual(plan, {"browser": None, "app_or_site": "youtube",
                                "sub_action": {"kind": "play", "query": "telugu song"}})

    def test_llm_planner_fallback_validates_before_running(self):
        with mock.patch.object(vega_core.Vega, "chat",
                               return_value={"text": '{"browser": "", "app_or_site": "chatgpt", '
                                                      '"sub_action": {"kind": "new_chat", "query": ""}}'}):
            plan = self.vega.plan_compound_action_llm("chat gpt open chesi andhulo new chat lo")
        self.assertEqual(plan, {"browser": None, "app_or_site": "chatgpt", "sub_action": {"kind": "new_chat"}})
        with mock.patch.object(vega_core.Vega, "chat", return_value={"text": "sorry, no json here"}):
            self.assertIsNone(self.vega.plan_compound_action_llm("some odd sentence"))
        with mock.patch.object(vega_core.Vega, "chat", side_effect=RuntimeError("offline")):
            self.assertIsNone(self.vega.plan_compound_action_llm("some odd sentence"))
        with mock.patch.object(vega_core.Vega, "chat",
                               return_value={"text": '{"app_or_site": "youtube", "sub_action": {"kind": "explode"}}'}):
            self.assertIsNone(self.vega.plan_compound_action_llm("youtube lo em cheyyu"))


class SilentTeluguFailoverTests(unittest.TestCase):
    """BUG 6: a pure English reply never shows the yellow "Couldn't speak Telugu" banner."""

    _WAV = ("fake.wav", 0.5)

    def _mouth(self):
        mouth = vega_voice.Mouth()
        mouth.use_local_sapi = False
        mouth.telugu = False
        mouth.telugu_voice = "te-IN-ShrutiNeural"
        mouth.english_voice = "en-IN-NeerjaNeural"
        return mouth

    def test_translation_coming_back_latin_stays_on_the_english_voice(self):
        mouth = self._mouth()
        mouth.telugu = True  # "voice_language: telugu" explicitly switched on
        with mock.patch.object(mouth, "_edge_to_wav", return_value=self._WAV) as edge, \
             mock.patch.object(mouth, "_play"), \
             mock.patch.object(mouth, "to_telugu", return_value="Okay, I understood (Latin only)"):
            mouth.speak_item("Okay, I understood.", lang="te")
        self.assertEqual(edge.call_args.args, ("Okay, I understood.", "en-IN-NeerjaNeural"))

    def test_telugu_failure_banner_only_when_text_is_telugu(self):
        mouth = self._mouth()
        errors = []
        mouth.on_error = errors.append
        english_reply = "I couldn't find an app, website or file called 'codex open chesi andhulo new chat'."
        with mock.patch.object(mouth, "_speak_telugu",
                               side_effect=RuntimeError("No audio was received. Please verify that your parameters are correct.")), \
             mock.patch.object(mouth, "_speak_english"):
            mouth.speak_item(english_reply, lang="te")
        self.assertEqual(errors, [])  # an English reply never shows the yellow Telugu banner
        telugu_text = "\u0C12\u0C15 \u0C24\u0C46\u0C32\u0C41\u0C17\u0C41 \u0C2A\u0C3E\u0C1F"
        with mock.patch.object(mouth, "_speak_telugu", side_effect=RuntimeError("No audio was received")), \
             mock.patch.object(mouth, "_speak_english"):
            mouth.speak_item(telugu_text, lang="te")
        self.assertEqual(len(errors), 1)  # real Telugu text still reports the failure (rate-limited)
        self.assertIn("Couldn't speak Telugu", errors[0])

    def test_te_voice_messages_use_the_script_guard_everywhere(self):
        self.assertEqual(vega_voice.voice_for_script("te-IN-ShrutiNeural", "telugu song"), "en-IN-NeerjaNeural")
        self.assertEqual(vega_voice.voice_for_script("te-IN-ShrutiNeural", "\u0C24\u0C46\u0C32\u0C41\u0C17\u0C41"), "te-IN-ShrutiNeural")
        self.assertEqual(vega_voice.voice_for_script("en-IN-NeerjaNeural", "telugu song"), "en-IN-NeerjaNeural")
        # the Telegram voice-note path and the HUD synth path share the same guard
        tg_src = (PROJECT_ROOT / "vega_telegram.py").read_text(encoding="utf-8")
        self.assertIn("voice_for_script", tg_src)
        fv_src = (PROJECT_ROOT / "voice" / "friend_voice.py").read_text(encoding="utf-8")
        self.assertIn("TELUGU_SCRIPT_RE.search(clean_text)", fv_src)


class RestoredCaptureGuardTests(unittest.TestCase):
    def test_local_whisper_restores_command_language_hint_and_vad(self):
        ears = vega_voice.Ears()
        ears.language_mode = "auto"
        ears.hint = "Hey Vega. open chey. play chey."

        class FakeModel:
            def transcribe(self, source, **kwargs):
                self.kwargs = kwargs
                segment = types.SimpleNamespace(text="play the song", no_speech_prob=0.1, avg_logprob=-0.2)
                return [segment], types.SimpleNamespace(language="en")

        fake = FakeModel()
        with mock.patch.object(ears, "model", return_value=fake):
            text = ears._words(np.ones(16000, dtype=np.float32) * 0.1, prompt="play chey")
        self.assertEqual(text, "play the song")
        self.assertTrue(fake.kwargs["vad_filter"])
        self.assertEqual(fake.kwargs["initial_prompt"], "play chey")
        self.assertEqual(fake.kwargs["vad_parameters"]["min_silence_duration_ms"], 500)
        self.assertEqual(fake.kwargs["vad_parameters"]["speech_pad_ms"], 350)

    def test_groq_guard_keeps_auto_language_temperature_and_tenglish_hint(self):
        source = (PROJECT_ROOT / "voice" / "friend_voice.py").read_text(encoding="utf-8")
        self.assertIn('"temperature": "0.0"', source)
        self.assertIn('data["prompt"] = hint_prompt[:440]', source)
        self.assertIn('data["language"] = "te"', source)

    def test_browser_capture_uses_localhost_safe_16k_mono_ideal_constraints(self):
        source = (PROJECT_ROOT / "web" / "audio.js").read_text(encoding="utf-8")
        self.assertIn("channelCount: { ideal: 1 }", source)
        self.assertIn("sampleRate: { ideal: 16000 }", source)
        self.assertIn("echoCancellation: { ideal: false }", source)
        self.assertIn("navigator.mediaDevices.getUserMedia({ audio: true, video: false })", source)

    def test_manual_and_listener_mic_handoff_stays_bounded(self):
        webview_source = (PROJECT_ROOT / "vega_webview.py").read_text(encoding="utf-8")
        self.assertIn("wake.pause_for_capture(1.5)", webview_source)
        pill_source = (PROJECT_ROOT / "web" / "pill.js").read_text(encoding="utf-8")
        self.assertIn("window.setTimeout(startMicCapture, 200)", pill_source)


if __name__ == "__main__":
    unittest.main()

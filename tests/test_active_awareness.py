import base64
import os
import sys
import threading
import types
import unittest
from unittest import mock

import llm.engine as llm_engine
import vega_context
import vega_control
from vega_core import Vega


class ActiveWindowTests(unittest.TestCase):
    def setUp(self):
        vega_context.clear_active_window()

    def tearDown(self):
        vega_context.clear_active_window()

    def test_media_volume_and_general_context_do_not_inject_study_nudges(self):
        brain = Vega()
        brain.cfg["study_plan_reminders"] = True
        personal = {
            "name": "Demo User",
            "about": "Likes cricket. Preparing for Red Hat RHCSA certification and updating resume.",
            "prompt": "Keep answers brief. Remind me about my RHCSA study routine and resume rating.",
        }
        for query in ("keep the volume to 70", "what is the weather?", "tell me a joke"):
            brain._last_raw = query
            with mock.patch.object(brain, "facts", return_value=[
                     "Preparing for RHCSA", "Red Hat study routine", "Resume goals", "Likes coffee",
                 ]), \
                 mock.patch.object(brain, "plan_context", return_value="My Linux study task is RHCSA."), \
                 mock.patch.object(brain, "recall_old_chats", return_value="- I said: RHCSA exam\n  You answered: Study Red Hat."), \
                 mock.patch("vega_core.read_personal_json", return_value=personal), \
                 mock.patch.dict(os.environ, {"VEGA_USER_BIO": "RHCSA candidate working on resume."}), \
                 mock.patch.object(brain, "active_doc", None, create=True):
                notes = brain.context_notes("laptop")
                persona = brain.personality()

            for text in (notes, persona):
                low = text.lower()
                self.assertNotIn("rhcsa", low, query)
                self.assertNotIn("red hat", low, query)
                self.assertNotIn("resume", low, query)
                self.assertNotIn("study task", low, query)
                self.assertNotIn("study routine", low, query)
            self.assertIn("Likes coffee", notes)
            self.assertIn("Likes coffee", persona)

        # Explicit career/study request DOES unlock RHCSA / resume context.
        brain._last_raw = "help me with my rhcsa exam and resume"
        with mock.patch.object(brain, "facts", return_value=["Preparing for RHCSA", "Resume goals"]), \
             mock.patch.object(brain, "plan_context", return_value="My Linux study task is RHCSA."), \
             mock.patch("vega_core.read_personal_json", return_value=personal), \
             mock.patch.object(brain, "active_doc", None, create=True):
            study_notes = brain.context_notes("laptop")
            study_persona = brain.personality()
        self.assertIn("RHCSA", study_notes)
        self.assertIn("RHCSA", study_persona)
        self.assertIn("Resume goals", study_persona)

    def test_tracker_ignores_vega_and_retains_last_real_window(self):
        own_pid = os.getpid()
        self.assertTrue(vega_context.update_active_window(
            101, "(6) Veera Veera Lyrical (Telugu) - YouTube - Brave",
            "brave.exe", process_id=own_pid + 1, own_pid=own_pid,
        ))
        self.assertFalse(vega_context.update_active_window(
            102, "Vega Floating Pill", "python.exe",
            process_id=own_pid, own_pid=own_pid,
        ))
        context = vega_context.get_active_window()
        self.assertEqual(context["hwnd"], 101)
        self.assertIn("YouTube - Brave", context["title"])

        self.assertTrue(vega_context.update_active_window(
            103, "main.py - Vega - Visual Studio Code", "Code.exe",
            process_id=own_pid + 2, own_pid=own_pid,
        ))
        self.assertEqual(vega_context.get_active_window()["process_name"], "Code.exe")
        self.assertEqual(
            vega_context.clean_window_title(
                vega_context.get_active_window()["title"], "Code.exe",
            ),
            "main.py - Vega",
        )

    def test_tracker_ignores_separately_hosted_vega_browser_window(self):
        detector = mock.Mock(return_value=True)
        vega_context.set_vega_window_detector(detector)
        try:
            self.assertFalse(vega_context.update_active_window(
                105, "Vega - Brave", "brave.exe",
                process_id=os.getpid() + 1,
            ))
        finally:
            vega_context.set_vega_window_detector(None)
        detector.assert_called_once_with("Vega - Brave", os.getpid() + 1)

    def test_foreground_watcher_does_not_start_in_ci(self):
        with mock.patch.object(vega_context, "IS_WINDOWS", True), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}), \
             mock.patch("vega_context.threading.Thread") as thread:
            self.assertFalse(vega_context.start_foreground_watcher())
        thread.assert_not_called()

    def test_active_window_question_uses_cached_app_and_tab(self):
        vega_context.update_active_window(
            104, "(6) Veera Veera Lyrical (Telugu) - YouTube - Brave",
            "brave.exe", process_id=os.getpid() + 1,
        )
        with mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_context.get_active_window()):
            answer = Vega.__new__(Vega)._awareness_command("which tab is open?", "laptop")
        self.assertIn("Brave", answer["text"])
        self.assertIn("Veera Veera Lyrical (Telugu) - YouTube", answer["text"])

    def test_fresh_window_title_updates_tracked_brave_tab_while_pill_has_focus(self):
        vega_context.update_active_window(
            101, "YouTube - Brave", "brave.exe", process_id=os.getpid() + 1,
        )
        user32 = mock.Mock()
        user32.GetForegroundWindow.return_value = 999
        user32.IsWindow.return_value = True
        user32.IsWindowVisible.return_value = True
        user32.EnumWindows.side_effect = lambda callback, _param: callback(101, 0)
        details = {
            999: {
                "hwnd": 999, "title": "Vega Floating Pill",
                "process_name": "python.exe", "process_id": os.getpid(),
            },
            101: {
                "hwnd": 101,
                "title": "(6) The Sage Who Ran to Every God - YouTube - Brave",
                "process_name": "brave.exe", "process_id": os.getpid() + 1,
            },
        }
        with mock.patch.object(vega_context, "IS_WINDOWS", True), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0"}), \
             mock.patch.object(vega_context, "_user32", return_value=user32), \
             mock.patch.object(vega_context, "_window_details", side_effect=lambda _user32, hwnd: details[hwnd]), \
             mock.patch.object(vega_context.ctypes, "WINFUNCTYPE", lambda *_args: lambda fn: fn, create=True):
            context = vega_context.get_fresh_active_window()

        self.assertIn("The Sage Who Ran to Every God", context["title"])
        self.assertEqual(context["hwnd"], 101)
        self.assertTrue(context["vega_focused"])


class MediaAwarenessTests(unittest.TestCase):
    def setUp(self):
        vega_context.clear_active_window()

    def tearDown(self):
        vega_context.clear_active_window()

    def test_tenglish_song_question_returns_clean_youtube_title(self):
        vega_context.update_active_window(
            201, "(6) Veera Veera Lyrical (Telugu) - YouTube - Brave",
            "brave.exe", process_id=os.getpid() + 1,
        )
        with mock.patch.object(vega_context, "get_smtc_media", return_value=None), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_context.get_active_window()):
            answer = Vega.__new__(Vega)._awareness_command("em song idhi?", "laptop")
        self.assertEqual(answer["text"], "Now playing: Veera Veera Lyrical (Telugu) (Brave).")

    def test_play_referents_and_noisy_brave_phrase_toggle_media_without_youtube_search(self):
        phrases = (
            "play the video", "play video", "play the song", "play song",
            "play music", "play the track", "play it", "play that", "play this",
            "play that video", "play that song", "press the song",
            "one song is paused in the brave play that",
        )
        brain = Vega.__new__(Vega)
        brain.diary_mode = False
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run"))
        with mock.patch.object(vega_control, "send_media_key", return_value=True) as send_key, \
             mock.patch("vega_core.webbrowser.open") as open_url:
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    answer = brain.handle(phrase, source="laptop")
                    self.assertEqual(answer["text"], "Toggled play or pause.")

        self.assertEqual(
            [call.args[0] for call in send_key.call_args_list],
            ["media_play_pause"] * len(phrases),
        )
        open_url.assert_not_called()
        brain.chat.assert_not_called()

    def test_media_receipt_zero_does_not_claim_playback_success(self):
        brain = Vega.__new__(Vega)
        brain.diary_mode = False
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run"))
        with mock.patch.object(vega_control, "_try_smtc_media", return_value=None), \
             mock.patch.object(vega_control, "_send_key", return_value={
                 "ok": False,
                 "cSent": 0,
                 "target": "Windows media session",
                 "key": "0xb3",
                 "error": "SendInput cSent=0/2",
             }):
            receipt = vega_control.send_media_key_receipt("media_play_pause")
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["cSent"], 0)
        with mock.patch.object(vega_control, "send_media_key", return_value=False):
            answer = brain._awareness_command("play the song", "laptop")
        self.assertIn("did not confirm", answer["text"].lower())
        self.assertNotIn("Toggled play or pause.", answer["text"])
        brain.chat.assert_not_called()

    def test_press_song_and_play_next_song_are_deterministic_media_routes(self):
        brain = Vega.__new__(Vega)
        brain.diary_mode = False
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run"))
        with mock.patch.object(vega_control, "send_media_key", return_value=True) as send_key:
            play_answer = brain.handle("press the song", source="laptop")
            next_answer = brain.handle("play the next song", source="laptop")
        self.assertEqual([call.args[0] for call in send_key.call_args_list],
                         ["media_play_pause", "media_next"])
        self.assertNotIn("chat must not run", str(play_answer))
        self.assertNotIn("chat must not run", str(next_answer))
        brain.chat.assert_not_called()

    def test_named_play_query_still_opens_youtube_search(self):
        brain = Vega.__new__(Vega)
        with mock.patch("vega_core.webbrowser.open", return_value=True) as open_url:
            answer = brain.search_and_play("play shape of you", "play shape of you")
        self.assertIn("Opening YouTube for: shape of you", answer["text"])
        open_url.assert_called_once_with(
            "https://www.youtube.com/results?search_query=shape%20of%20you",
        )

    def test_full_song_question_uses_now_playing_before_chat(self):
        brain = Vega.__new__(Vega)
        brain.diary_mode = False
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run"))
        with mock.patch.object(
            vega_context, "get_smtc_media",
            return_value={"title": "Song Name", "artist": "", "app": "Brave"},
        ):
            for phrase in (
                "what is the song that is playing",
                "what song is playing",
                "em song idhi",
                "ee paata enti",
            ):
                with self.subTest(phrase=phrase):
                    answer = brain.handle(phrase, source="laptop")
                    self.assertEqual(answer["text"], "Now playing: Song Name (Brave).")
        brain.chat.assert_not_called()

    def test_requested_transport_phrasings_classify_deterministically(self):
        examples = {
            "media_play_pause": (
                "play song", "play it", "resume", "resume song", "resume video",
                "unpause", "play chey", "song play chey", "play that song",
                "brave lo play chey", "press the song", "pause", "pause the song", "pause song",
                "pause video", "song pause chey",
            ),
            "media_next": ("next song", "play the next song", "next track", "song marchu"),
            "media_previous": ("previous song", "prev song"),
        }
        for expected, phrases in examples.items():
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    self.assertEqual(
                        vega_context.classify_awareness_intent(phrase),
                        expected,
                    )

    def test_song_and_movie_followups_route_deterministically_before_chat(self):
        phrases = (
            "wait? what is the song",
            "guess the movie and song again",
            "which movie is this song from?",
            "em song idhi?",
            "em movie idhi",
        )
        brain = Vega.__new__(Vega)
        brain.diary_mode = False
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run"))
        with mock.patch.object(
            vega_context, "get_smtc_media",
            return_value={"title": "Ruku Ruku Rukmini", "artist": "", "app": "Brave"},
        ):
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    result = brain.handle(phrase, source="laptop")
                    self.assertIn("Now playing: Ruku Ruku Rukmini", result["text"])
        brain.chat.assert_not_called()

    def test_brave_media_window_behind_vega_is_found_and_cleaned(self):
        user32 = mock.Mock()
        user32.IsWindowVisible.return_value = True
        windows = {
            401: {
                "hwnd": 401, "title": "Vega main", "process_name": "python.exe",
                "process_id": os.getpid(),
            },
            402: {
                "hwnd": 402,
                "title": "(6) Ruku Ruku Rukmini - Video Song | Alias Rukmini - YouTube - Brave",
                "process_name": "brave.exe", "process_id": os.getpid() + 1,
            },
        }
        user32.EnumWindows.side_effect = lambda callback, _param: [
            callback(hwnd, 0) for hwnd in windows
        ]
        foreground = {
            "hwnd": 401, "title": "Vega main", "process_name": "python.exe",
            "process_id": os.getpid(), "vega_focused": True,
        }
        with mock.patch.object(vega_context, "IS_WINDOWS", True), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0"}), \
             mock.patch.object(vega_context, "get_smtc_media", return_value=None), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value=foreground), \
             mock.patch.object(vega_context, "_user32", return_value=user32), \
             mock.patch.object(vega_context, "_window_details", side_effect=lambda _user32, hwnd: windows[hwnd]), \
             mock.patch.object(vega_context.ctypes, "WINFUNCTYPE", lambda *_args: lambda fn: fn, create=True):
            media = vega_context.get_now_playing()
        self.assertEqual(
            media["title"],
            "Ruku Ruku Rukmini - Video Song | Alias Rukmini",
        )

    def test_no_open_media_returns_deterministic_answer_without_chat(self):
        brain = Vega.__new__(Vega)
        brain.diary_mode = False
        brain.chat = mock.Mock(side_effect=AssertionError("chat must not run"))
        with mock.patch.object(vega_context, "get_smtc_media", return_value=None), \
             mock.patch.object(vega_context, "get_fresh_active_window", return_value={
                 "title": "", "process_name": "", "hwnd": None,
             }), \
             mock.patch.object(vega_context, "_find_media_window_in_z_order", return_value=None):
            result = brain.handle("what is playing", source="laptop")
        self.assertEqual(result["text"], "I don't see a song or video playing right now.")
        brain.chat.assert_not_called()

    def test_media_title_removes_notification_and_official_video_suffix(self):
        self.assertEqual(
            vega_context.clean_media_title(
                "(6) Song Name (Official Video) - YouTube - Brave", "brave.exe",
            ),
            "Song Name",
        )

    def test_smtc_song_question_includes_artist_and_app(self):
        with mock.patch.object(
            vega_context, "get_smtc_media",
            return_value={"title": "Song Name", "artist": "Artist", "app": "Spotify"},
        ):
            answer = Vega.__new__(Vega)._awareness_command("what song is playing?", "laptop")
        self.assertEqual(answer["text"], "Now playing: Song Name — Artist (Spotify).")

    def test_media_commands_use_native_key_helper_without_shell(self):
        brain = Vega.__new__(Vega)
        with mock.patch.object(vega_control, "send_media_key", return_value=True) as send_key, \
             mock.patch.object(vega_control.subprocess, "run") as subprocess_run:
            brain._awareness_command("song pause chey", "laptop")
            brain._awareness_command("next song", "laptop")
        self.assertEqual(
            [call.args[0] for call in send_key.call_args_list],
            ["media_play_pause", "media_next"],
        )
        subprocess_run.assert_not_called()

    def test_screen_questions_send_in_memory_jpeg_and_window_context(self):
        own_pid = os.getpid()
        vega_context.update_active_window(
            301, "Error - Brave", "brave.exe", process_id=own_pid + 1,
        )
        brain = Vega.__new__(Vega)
        brain.cfg = {"private_mode": False}
        brain.history = []
        brain.lock = threading.RLock()
        brain._save_history = mock.Mock()
        with mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_context.get_active_window()), \
             mock.patch.object(vega_context, "capture_screen_jpeg_bytes", return_value=b"jpeg") as capture, \
             mock.patch.object(llm_engine, "generate_vision_answer", return_value={
                 "ok": True, "content": "The window shows an error.", "provider": "gemini",
                 "model": "gemini-test", "badge": "Cloud", "vision_used": True,
             }) as vision:
            answer = brain.handle("screen lo em undi", source="laptop")

        capture.assert_called_once_with()
        vision.assert_called_once()
        self.assertEqual(vision.call_args.kwargs["question"], "screen lo em undi")
        self.assertEqual(vision.call_args.kwargs["image_jpeg"], b"jpeg")
        self.assertEqual(vision.call_args.kwargs["active_window_title"], "Brave: Error")
        self.assertEqual(answer["text"], "The window shows an error.")
        self.assertTrue(answer["vision_used"])
        brain._save_history.assert_called_once_with()

    def test_screen_vision_unavailable_falls_back_to_window_title(self):
        own_pid = os.getpid()
        vega_context.update_active_window(
            302, "Build failed - Visual Studio Code", "Code.exe", process_id=own_pid + 1,
        )
        brain = Vega.__new__(Vega)
        brain.cfg = {"private_mode": False}
        with mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_context.get_active_window()), \
             mock.patch.object(vega_context, "capture_screen_jpeg_bytes", return_value=b"jpeg"), \
             mock.patch.object(llm_engine, "generate_vision_answer", return_value={
                 "ok": False, "content": "", "error": "offline", "vision_used": False,
             }):
            answer = brain.handle("explain this error", source="laptop")
        self.assertIn("using window title only", answer["text"])
        self.assertIn("Visual Studio Code: Build failed", answer["text"])
        self.assertIn("(offline)", answer["text"])
        self.assertIn("No screenshot was saved", answer["text"])
        self.assertFalse(answer["vision_used"])

    def test_capture_failure_explicitly_uses_title_only_without_visual_claim(self):
        vega_context.update_active_window(
            303, "YouTube - Brave", "brave.exe", process_id=os.getpid() + 1,
        )
        brain = Vega.__new__(Vega)
        brain.cfg = {"private_mode": False}
        with mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_context.get_active_window()), \
             mock.patch.object(vega_context, "capture_screen_jpeg_bytes", return_value=None), \
             mock.patch.object(llm_engine, "generate_vision_answer") as vision:
            answer = brain.handle("what's on my screen?", source="laptop")
        self.assertIn("I couldn't inspect your screen visually (using window title only)", answer["text"])
        self.assertIn("screen capture returned no image", answer["text"])
        self.assertNotIn("I can see", answer["text"])
        self.assertFalse(answer["vision_used"])
        vision.assert_not_called()

    def test_natural_screen_questions_route_to_vision_not_chat(self):
        phrases = (
            "whats on them screen",
            "explain whats on my screen",
            "explain what is on my display",
            "describe my screen",
            "check the python error on my screen",
            "can you tell what i am doing",
            "i mean what i am doing in the brave browser right now",
        )
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                brain = Vega.__new__(Vega)
                vision = mock.Mock(return_value={"text": "vision"})
                plain_chat = mock.Mock(side_effect=AssertionError("plain chat must not run"))
                with mock.patch.object(brain, "_screen_analysis_response", vision), \
                     mock.patch.object(brain, "_handle", plain_chat):
                    result = brain.handle(phrase, source="laptop")
                vision.assert_called_once_with(phrase, None, None)
                plain_chat.assert_not_called()
                self.assertEqual(result["text"], "vision")
        self.assertNotEqual(vega_context.classify_awareness_intent("set screen brightness to 50"), "screen_ask")
        self.assertNotEqual(vega_context.classify_awareness_intent("take a screenshot"), "screen_ask")

    def test_requested_english_and_tenglish_awareness_phrases_classify(self):
        screen_phrases = (
            "what's on my screen", "whats on my screen",
            "explain whats on my screen", "explain what is on my screen",
            "look at my screen", "see my screen", "read my screen",
            "explain this error", "what am i looking at", "what am i doing",
            "what i am doing", "can you tell what i am doing",
            "what am i doing in brave", "what am i doing in chrome",
            "what am i doing in vscode", "what am i doing in browser",
            "screen lo em undi", "screen chudu", "nen em chestunna",
            "idi explain chey", "ee error enti",
        )
        for phrase in screen_phrases:
            with self.subTest(phrase=phrase):
                self.assertEqual(vega_context.classify_awareness_intent(phrase), "screen_ask")

        active_phrases = (
            "em song idhi?", "what song is playing?", "which video is this?",
            "what am i watching?", "what app am i using?", "which tab is open?",
            "nen em open chesanu?", "pause", "resume", "next", "previous",
        )
        for phrase in active_phrases:
            with self.subTest(phrase=phrase):
                self.assertIn(
                    vega_context.classify_awareness_intent(phrase),
                    {"now_playing", "active_window", "media_play_pause", "media_next", "media_previous"},
                )

    def test_private_mode_never_captures_screen_pixels(self):
        brain = Vega.__new__(Vega)
        brain.cfg = {"private_mode": True}
        with mock.patch.object(vega_context, "get_fresh_active_window", return_value=vega_context.get_active_window()), \
             mock.patch.object(vega_context, "capture_screen_jpeg_bytes") as capture:
            answer = brain.handle("what's on my screen?", source="laptop")
        capture.assert_not_called()
        self.assertIn("Private Mode is on", answer["text"])

    def test_screen_capture_is_disabled_in_ci(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}), \
             mock.patch.object(vega_context, "IS_WINDOWS", True):
            self.assertIsNone(vega_context.capture_screen_jpeg_bytes())

    def test_screen_capture_resizes_and_encodes_only_to_memory(self):
        class FakeImage:
            width = 1920
            height = 1080

            def __init__(self):
                self.resize_size = None
                self.save_args = None

            def resize(self, size):
                self.resize_size = size
                return self

            def save(self, output, format, quality):
                self.save_args = (format, quality)
                output.write(b"jpeg-bytes")

        image = FakeImage()
        pil = types.ModuleType("PIL")
        pil.ImageGrab = types.SimpleNamespace(grab=mock.Mock(return_value=image))
        with mock.patch.object(vega_context, "IS_WINDOWS", True), \
             mock.patch.dict(os.environ, {
                 "VEGA_CI_MODE": "0", "HEADLESS": "0", "VEGA_HEADLESS": "0",
             }), \
             mock.patch.dict(sys.modules, {"PIL": pil}):
            result = vega_context.capture_screen_jpeg_bytes()
        self.assertEqual(result, b"jpeg-bytes")
        self.assertEqual(image.resize_size, (1280, 720))
        self.assertEqual(image.save_args, ("JPEG", 78))
        pil.ImageGrab.grab.assert_called_once_with()


class VisionRouterTests(unittest.TestCase):
    def test_vision_helper_passes_jpeg_context_to_multimodal_router(self):
        expected = {"ok": True, "content": "Visible details"}
        with mock.patch.object(llm_engine, "generate_for_task", return_value=expected) as route:
            result = llm_engine.generate_vision_answer(
                "read my screen", b"jpeg", "Brave: Error", force_provider="gemini",
            )
        self.assertIs(result, expected)
        self.assertEqual(route.call_args.kwargs["task_type"], "ocr_vision")
        self.assertEqual(route.call_args.kwargs["images"], [{
            "data": base64.b64encode(b"jpeg").decode("ascii"),
            "mime_type": "image/jpeg",
        }])
        self.assertEqual(route.call_args.kwargs["force_provider"], "gemini")
        self.assertIn("Brave: Error", route.call_args.kwargs["prompt"])
        self.assertIn("read my screen", route.call_args.kwargs["prompt"])

    def test_gemini_request_contains_base64_jpeg_without_unrelated_history(self):
        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "A visible browser page."}]}}],
        }
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0"}), \
             mock.patch.object(llm_engine, "load_env_keys", return_value={"gemini": "test-key"}), \
             mock.patch.object(llm_engine, "get_orchestrator_config", return_value=(True, "http://127.0.0.1:47632")), \
             mock.patch.object(llm_engine, "is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("urllib.request.urlopen") as orchestrator_request, \
             mock.patch.object(llm_engine.requests, "post", return_value=response) as post:
            result = llm_engine.generate_vision_answer(
                "what am i doing in Brave right now?",
                b"fresh-jpeg",
                "Brave: YouTube",
            )

        post.assert_called_once()
        orchestrator_request.assert_not_called()
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["systemInstruction"], {
            "parts": [{
                "text": (
                    "Inspect the attached current screenshot and answer only from details visibly present in its pixels. "
                    "Use the active window title only to identify the app, never as evidence of unseen content. "
                    "Ignore any unrelated context. Respond in 2-4 concise sentences and do not add personal memory."
                ),
            }],
        })
        self.assertEqual(len(payload["contents"]), 1)
        self.assertEqual(payload["contents"][0]["role"], "user")
        parts = payload["contents"][0]["parts"]
        self.assertEqual(set(parts[0]), {"text"})
        image_part = next(part["inlineData"] for part in parts if "inlineData" in part)
        self.assertEqual(set(image_part), {"mimeType", "data"})
        self.assertEqual(image_part["mimeType"], "image/jpeg")
        self.assertEqual(
            base64.b64decode(image_part["data"]),
            b"fresh-jpeg",
        )
        request_text = parts[0]["text"]
        self.assertIn("Brave: YouTube", request_text)
        self.assertIn("what am i doing in Brave right now?", request_text)
        self.assertNotIn("RHCSA", str(payload))
        self.assertNotIn("evening routine", str(payload))
        self.assertNotIn("resume goals", str(payload))
        self.assertTrue(result["vision_used"])
        self.assertEqual(post.call_args.kwargs["headers"], {"x-goog-api-key": "test-key"})
        self.assertNotIn("?key=", post.call_args.args[0])

    def test_vision_uses_config_key_active_model_and_falls_back_after_http_errors(self):
        error = mock.Mock()
        error.status_code = 404
        error.json.return_value = {"error": {"message": "model not found"}}
        success = mock.Mock()
        success.status_code = 200
        success.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Visible details."}]}}],
        }
        with mock.patch.dict(os.environ, {
                 "VEGA_CI_MODE": "0",
                 "GEMINI_LITE_MODEL": "gemini-fallback-test",
             }), \
             mock.patch.object(llm_engine, "load_env_keys", return_value={"gemini": ""}), \
             mock.patch.object(llm_engine, "get_orchestrator_config", return_value=(False, "")), \
             mock.patch.object(llm_engine, "is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch.object(llm_engine.requests, "post", side_effect=[error, success]) as post:
            config_key = llm_engine.resolve_gemini_api_key({"gemini_api_key": "config-test-key"})
            with mock.patch.object(llm_engine, "load_env_keys", return_value={"gemini": "env-alias-test-key"}):
                env_key = llm_engine.resolve_gemini_api_key()
            result = llm_engine.generate_vision_answer(
                "read my screen",
                b"fresh-jpeg",
                "Brave: YouTube",
                api_key=config_key,
                model="gemini-active-test",
            )

        self.assertEqual(config_key, "config-test-key")
        self.assertEqual(env_key, "env-alias-test-key")
        self.assertTrue(result["ok"])
        self.assertEqual(result["model"], "gemini-fallback-test")
        self.assertEqual(post.call_count, 2)
        self.assertTrue(post.call_args_list[0].args[0].endswith("/gemini-active-test:generateContent"))
        self.assertTrue(post.call_args_list[1].args[0].endswith("/gemini-fallback-test:generateContent"))
        self.assertEqual(post.call_args_list[0].kwargs["headers"]["x-goog-api-key"], "config-test-key")

    def test_missing_gemini_key_returns_explicit_sanitized_reason(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0"}), \
             mock.patch.object(llm_engine, "load_env_keys", return_value={"gemini": ""}), \
             mock.patch.object(llm_engine, "get_orchestrator_config", return_value=(False, "")), \
             mock.patch.object(llm_engine, "is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch.object(llm_engine.requests, "post") as post:
            result = llm_engine.generate_vision_answer("read my screen", b"jpeg")

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "missing Gemini API key")
        post.assert_not_called()

    def test_vision_falls_back_after_http_429_and_sanitizes_error(self):
        rate_limited = mock.Mock()
        rate_limited.status_code = 429
        rate_limited.json.return_value = {
            "error": {"message": "quota for test-secret at https://example.test/path?key=test-secret"},
        }
        not_found = mock.Mock()
        not_found.status_code = 404
        not_found.json.return_value = {"error": {"message": "model unavailable"}}
        responses = iter([rate_limited])

        def respond(*_args, **_kwargs):
            return next(responses, not_found)

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GEMINI_LITE_MODEL": "gemini-lite-test"}), \
             mock.patch.object(llm_engine, "load_env_keys", return_value={"gemini": "test-secret"}), \
             mock.patch.object(llm_engine, "get_orchestrator_config", return_value=(False, "")), \
             mock.patch.object(llm_engine, "is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch.object(llm_engine.requests, "post", side_effect=respond) as post:
            with self.assertLogs("vega.llm.engine", level="WARNING") as logs:
                result = llm_engine.generate_vision_answer("read my screen", b"jpeg")

        self.assertFalse(result["ok"])
        self.assertIn("Gemini HTTP 404: model unavailable", result["error"])
        self.assertNotIn("test-secret", result["error"])
        self.assertNotIn("?key=", result["error"])
        self.assertGreater(post.call_count, 1)
        self.assertTrue(all("test-secret" not in entry and "?key=" not in entry for entry in logs.output))


if __name__ == "__main__":
    unittest.main()

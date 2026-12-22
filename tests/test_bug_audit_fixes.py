"""
Regression tests for the December 2026 bug audit: prose vs commands, the pill's lifecycle and
monitors, stuck states, speech, window control, telemetry and quitting.

Nothing here opens a window, plays sound, presses keys or starts a program.
"""

import contextlib
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

os.environ["VEGA_CI_MODE"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

import tools.telemetry as telemetry
import vega_context
import vega_control
import vega_core
import vega_system
import vega_voice
import vega_webview as web

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROSE = (
    "start writing mail", "start drafting a reply to my boss", "start over", "start a new project plan",
    "open a discussion about ethics", "open a bank account in india", "open to feedback",
    "open source licenses explained", "run me through docker networking", "run a marathon training plan",
    "close the deal with a client", "quit smoking", "quit my job", "kill time ideas",
    "kill two birds with one stone", "launch a startup in india", "sleep is important for memory",
    "lock in my study habits", "restart my career", "stop worrying about exams",
    "sound waves are longitudinal", "play a role in the interview", "text formatting in markdown",
    "message queues in rabbitmq", "call by value vs call by reference", "move from devops to security",
)
COMMANDS = (
    "start chrome", "start notepad", "open gmail", "launch vs code", "minimize gemini",
    "gemini minimize chey", "volume 50", "take a screenshot", "open the browser", "close chrome",
    "close everything", "close all tabs", "kill notepad", "run notepad", "open task manager",
    "open file explorer", "open email", "restart", "lock the laptop", "call mom",
)
FREE_WORDS = ("play thinking out loud", "play what is love", "text mom are you home",
              "message mom dinner is ready", "open definitely_nonexistent_app_9999")


class ProseRouterTests(unittest.TestCase):
    def test_prose_is_not_a_command(self):
        for text in PROSE:
            with self.subTest(text=text):
                self.assertTrue(vega_control.is_prose_request(text))
                self.assertFalse(vega_control.is_system_command(text))

    def test_real_commands_still_work(self):
        for text in COMMANDS:
            with self.subTest(text=text):
                self.assertFalse(vega_control.is_prose_request(text))
                self.assertTrue(vega_control.is_system_command(text))

    def test_song_titles_and_message_texts_are_free_words(self):
        for text in FREE_WORDS:
            with self.subTest(text=text):
                self.assertFalse(vega_control.is_prose_request(text))

    def test_prose_reaches_chat_and_no_action_runs(self):
        with mock.patch("subprocess.Popen") as popen, \
             mock.patch("os.startfile", create=True) as startfile, \
             mock.patch("webbrowser.open") as browser, \
             mock.patch.object(vega_control, "gentle_close") as close, \
             mock.patch.object(vega_system, "power_action") as power:
            for text in PROSE:
                with self.subTest(text=text):
                    vega = vega_core.Vega()
                    vega.is_locked = False
                    vega.understand = lambda *a, **k: None
                    vega.search_files = lambda *a, **k: []
                    vega.plan_compound_action_llm = lambda *a, **k: None
                    vega.chat = lambda *a, **k: {"text": "<CHAT>", "kind": "chat"}
                    self.assertEqual(vega.handle(text).get("text"), "<CHAT>")
            for action in (popen, startfile, browser, close, power):
                action.assert_not_called()

    def test_file_explorer_is_an_app_not_a_file(self):
        self.assertIsNone(vega_system.parse_file_command("open file explorer"))
        self.assertEqual(vega_system.parse_file_command("open file report")[0], "open_file")


@contextlib.contextmanager
def pill_state(**values):
    saved = dict(web.pill_state)
    web.pill_state.update(values)
    try:
        yield web.pill_state
    finally:
        web.pill_state.clear()
        web.pill_state.update(saved)


class PillLifecycleTests(unittest.TestCase):
    def test_alt_f4_hides_the_pill_instead_of_ending_vega(self):
        hidden = threading.Event()
        with pill_state(quitting=False), \
             mock.patch.object(web, "_windows_is_shutting_down", return_value=False), \
             mock.patch.object(web, "pill_hide", side_effect=hidden.set):
            self.assertIs(web._on_pill_closing(), False)  # False = pywebview cancels the close
            self.assertTrue(hidden.wait(2))

    def test_quit_and_windows_shutdown_may_close_the_pill(self):
        with mock.patch.object(web, "pill_hide") as hide:
            with pill_state(quitting=True), mock.patch.object(web, "_windows_is_shutting_down", return_value=False):
                self.assertIs(web._on_pill_closing(), True)
            with pill_state(quitting=False), mock.patch.object(web, "IS_WINDOWS", True), \
                 mock.patch.object(web, "_windows_is_shutting_down", return_value=True):
                self.assertIs(web._on_pill_closing(), True)
            hide.assert_not_called()

    def test_one_off_error_does_not_disable_the_pill(self):
        with mock.patch.object(web, "IS_WINDOWS", True), mock.patch.object(web, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}):
            with pill_state(error="focus failed once", gui_failed=False):
                self.assertTrue(web.pill_supported())
            with pill_state(error="", gui_failed=True):
                self.assertFalse(web.pill_supported())

    def test_gui_loop_end_marks_the_pill_gone(self):
        fake = types.ModuleType("webview")

        def start(func=None, icon=None):
            raise RuntimeError("no WebView2")
        fake.start = start
        with pill_state(gui_failed=False, gui_ready=threading.Event(), web_loaded=threading.Event()) as state, \
             mock.patch.dict(sys.modules, {"webview": fake}), mock.patch.object(web, "log_error") as log:
            web._pill_gui_loop()
            self.assertTrue(state["gui_failed"])
            self.assertIn("no WebView2", log.call_args[0][0])

    def test_hiding_the_bar_returns_the_orb_to_its_own_spot(self):
        with pill_state(mode="orb", position=(700, 600), orb_anchor=(700, 600), mode_seq=5) as state, \
             mock.patch.object(web, "secondary_work_area", return_value=None), \
             mock.patch.object(web, "primary_screen_size", return_value=(1536, 864)), \
             mock.patch.object(web, "primary_work_area", return_value=(0, 0, 1536, 816)):
            web._pill_set_hidden_mode("bar")
            self.assertEqual(state["position"], (488, 610))  # the bar's centre is the orb's centre
            web._pill_set_hidden_mode("orb")
            self.assertEqual((state["mode"], tuple(state["position"])), ("orb", (700, 600)))
            self.assertEqual(state["mode_seq"], 7)  # a running morph is cancelled

    def test_native_menu_runs_open_off_the_ui_thread_and_survives_errors(self):
        items = {}

        class ClickEvent:
            def __init__(self):
                self.handlers = []

            def __iadd__(self, handler):
                self.handlers.append(handler)
                return self

        class Item:
            def __init__(self, label):
                self.Click = ClickEvent()
                items[label] = self

        forms = types.ModuleType("System.Windows.Forms")
        forms.ContextMenuStrip = mock.MagicMock
        forms.ToolStripMenuItem = Item
        forms.Cursor = types.SimpleNamespace(Position=(5, 5))
        drawing = types.ModuleType("System.Drawing")
        drawing.ColorTranslator = types.SimpleNamespace(FromHtml=lambda value: value)
        drawing.Point = lambda x, y: (x, y)
        opened_on, done = [], threading.Event()

        def open_window():
            opened_on.append(threading.current_thread())
            done.set()

        with pill_state(window=types.SimpleNamespace(native=None), context_menu=None) as state, \
             mock.patch.dict(sys.modules, {
                 "System": types.ModuleType("System"), "System.Windows": types.ModuleType("System.Windows"),
                 "System.Windows.Forms": forms, "System.Drawing": drawing}), \
             mock.patch.object(web, "open_window", side_effect=open_window), \
             mock.patch.object(web, "broadcast_event"), \
             mock.patch.object(web, "_pill_center_on_active_screen", side_effect=RuntimeError("no screen")), \
             mock.patch.object(web, "log_error") as log:
            self.assertTrue(web.PillApi().show_pill_context_menu(10, 20))
            self.assertEqual((state["context_menu"].BackColor, state["context_menu"].ForeColor),
                             ("#1a1215", "#f5e6e0"))
            state["context_menu"].Show.assert_called_once_with((10, 20))
            self.assertEqual(list(items), ["Open Vega", "Center", "Hide"])
            items["Open Vega"].Click.handlers[0](None, None)
            self.assertTrue(done.wait(2))
            self.assertIsNot(opened_on[0], threading.current_thread())
            items["Center"].Click.handlers[0](None, None)  # raises inside: logged, not thrown at WinForms
            self.assertIn("no screen", log.call_args[0][0])


class PillMonitorTests(unittest.TestCase):
    LEFT = (-1920, 0, 0, 1040)

    def test_pill_stays_on_a_monitor_left_of_the_primary(self):
        with mock.patch.object(web, "secondary_work_area", return_value=self.LEFT):
            self.assertEqual(web.clamp_pill_position(-900, 500, 116, 116), (-900, 500))
            self.assertEqual(web.clamp_pill_position(-2500, 2000, 116, 116), (-1920, 924))
            self.assertEqual(web.clamp_pill_position(-60, 500, 540, 96), (-540, 500))

    def test_primary_monitor_and_explicit_screens_use_the_old_path(self):
        with mock.patch.object(web, "secondary_work_area", return_value=self.LEFT) as other:
            self.assertEqual(web.clamp_pill_position(-50, -50, 116, 116, screen_w=1920, screen_h=1080,
                                                     work_area=(0, 0, 1920, 1040)), (0, 0))
            other.assert_not_called()

    def test_nearest_monitor_work_area_is_converted_to_logical_pixels(self):
        with mock.patch.object(web, "IS_WINDOWS", True), \
             mock.patch.object(web, "primary_dpi_scale", return_value=1.25), \
             mock.patch("ctypes.WinDLL", create=True), \
             mock.patch.object(web, "_nearest_monitor_area") as nearest:
            nearest.return_value = ((-1920, 0, 0, 1040), False)
            self.assertEqual(web.secondary_work_area((-800, 100, -684, 216)), (-1536, 0, 0, 832))
            self.assertEqual(nearest.call_args.kwargs["rect"], [-1000, 125, -855, 270])
            nearest.return_value = ((0, 0, 1920, 1040), True)  # the primary one
            self.assertIsNone(web.secondary_work_area((10, 10, 20, 20)))


class DashboardWindowTests(unittest.TestCase):
    def test_dashboard_fits_above_the_taskbar(self):
        self.assertEqual(web.dashboard_window_size((0, 0, 1536, 816)), (1280, 816))
        self.assertEqual(web.dashboard_window_size((0, 0, 2560, 1400)), (1280, 840))
        self.assertEqual(web.dashboard_window_size((0, 0, 1093, 566)), (1093, 566))

    def test_only_an_overflowing_window_is_moved(self):
        area = (0, 0, 1920, 1020)
        self.assertIsNone(web.fit_rect((100, 50, 1700, 1000), area))
        self.assertIsNone(web.fit_rect((-8, 0, 960, 1028), area, slack=12))  # snapped: invisible borders
        self.assertEqual(web.fit_rect((100, 50, 1700, 1100), area), (100, 0, 1700, 1020))
        self.assertEqual(web.fit_rect((1500, 100, 2500, 700), area), (920, 100, 1920, 700))


class StuckStateTests(unittest.TestCase):
    def setUp(self):
        saved = dict(web.S)
        self.addCleanup(lambda: (web.S.clear(), web.S.update(saved)))

    def test_locked_quick_command_without_quick_bar(self):
        web.S["locked"] = True
        with mock.patch.object(web, "popups", None), mock.patch.object(web, "status") as status, \
             mock.patch.object(web.vega, "handle") as handle:
            web.quick_submit("open notepad")
            status.assert_called_once_with("Locked", "locked")
            handle.assert_not_called()

    def test_typed_pin_resets_the_pill_and_is_never_echoed(self):
        web.S["locked"] = False
        with mock.patch.object(web, "popups", None), mock.patch.object(web, "status") as status, \
             mock.patch.object(web, "notice") as notice, mock.patch.object(web.vega, "handle") as handle, \
             mock.patch.object(web.sec, "has_pin", return_value=True), \
             mock.patch.object(web.sec, "check_pin", return_value=True):
            web.quick_submit("4821")
            self.assertEqual(status.call_args[0][1], "ready")
            self.assertNotIn("4821", notice.call_args[0][0])
            handle.assert_not_called()

    def test_transcription_has_a_time_limit(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch.object(web.ears, "transcribe", side_effect=lambda *a, **k: release.wait(5)):
            started = time.time()
            with self.assertRaises(TimeoutError):
                web.transcribe_bounded(np.zeros(16000), timeout=0.1)
            self.assertLess(time.time() - started, 2)
        with mock.patch.object(web.ears, "transcribe", return_value="hello"):
            self.assertEqual(web.transcribe_bounded(np.zeros(16000)), "hello")
        with mock.patch.object(web.ears, "transcribe", side_effect=ValueError("bad audio")):
            with self.assertRaises(ValueError):
                web.transcribe_bounded(np.zeros(16000))

    def test_microphone_timeout_returns_to_ready(self):
        web.S.update(listening=False, locked=False)
        with mock.patch.object(web, "transcribe_bounded", side_effect=TimeoutError("too slow")), \
             mock.patch.object(web, "status") as status, mock.patch.object(web, "mouth"), \
             mock.patch.object(web, "wake") as wake, mock.patch.object(web, "ears") as ears:
            web.mouth.last_spoke = 0
            wake.pause_for_capture.return_value = True
            ears.listen_once.return_value = np.zeros(16000)
            text, _audio, error = web.record_and_transcribe()
            self.assertEqual((text, error), ("", "too slow"))
            self.assertFalse(web.S["listening"])
            self.assertEqual(status.call_args[0][1], "ready")
            wake.resume_after_capture.assert_called_once()

    def test_wake_timer_leaves_a_running_recording_alone(self):
        timers = []

        class FakeTimer:
            def __init__(self, seconds, fn):
                timers.append(fn)

            def start(self):
                pass
        web.S.update(locked=False, busy=False, listening=False)
        with mock.patch.object(web.threading, "Timer", FakeTimer), mock.patch.object(web, "mouth"), \
             mock.patch.object(web, "broadcast_event"), mock.patch.object(web, "status") as status, \
             pill_state(visible=False):
            web.on_wake()
            web.on_wake()
            status.reset_mock()
            timers[0]()                      # from the first "Hey Vega": out of date
            web.S["listening"] = True
            timers[1]()                      # the microphone button is recording now
            status.assert_not_called()
            web.S["listening"] = False
            timers[1]()
            self.assertEqual(status.call_args[0][1], "ready")

    def test_failing_shortcut_is_logged_and_contained(self):
        with mock.patch.object(web, "log_error") as log:
            web.run_hotkey(mock.Mock(side_effect=RuntimeError("boom")), 4)
            self.assertIn("boom", log.call_args[0][0])

    def test_telegram_handle_stays_out_of_the_notice(self):
        with mock.patch.object(web, "notice") as notice:
            web.phone_event("status", "Phone link on: Telegram bot @some_private_bot")
            notice.assert_called_once_with("Phone link on")


class SpeechTests(unittest.TestCase):
    def test_voice_thread_survives_a_bad_utterance(self):
        spoken = threading.Event()
        calls = []

        def speak(_self, text, lang=None):
            calls.append(text)
            if text == "bad":
                raise RuntimeError("audio device gone")
            spoken.set()
        with mock.patch.object(vega_voice.Mouth, "speak_item", speak), \
             mock.patch.object(vega_voice, "log_problem") as log:
            mouth = vega_voice.Mouth()
            mouth.q.put(("bad", None))
            mouth.q.put(("good", None))
            self.assertTrue(spoken.wait(2))
            self.assertEqual(calls, ["bad", "good"])
            self.assertIn("audio device gone", log.call_args[0][0])

    def test_busy_covers_speech_that_is_still_queued(self):
        with mock.patch.object(vega_voice.threading, "Thread"):
            mouth = vega_voice.Mouth()
        self.assertFalse(mouth.busy())
        mouth.q.put(("hello", None))
        self.assertTrue(mouth.busy())

    def test_own_voice_is_dropped_while_recording(self):
        """Speech recorded while Vega talks reaches the loop as None and clears the sentence."""
        listener = vega_voice.WakeListener(mock.Mock(), mock.Mock(), mock.Mock(), lambda: False)
        listener.enabled.set()
        listener._abortable_call = mock.Mock(return_value=None)
        listener.oww_detector = None
        blocks = queue.Queue()
        loud = np.full(1600, 0.2, dtype=np.float32)
        quiet = np.full(1600, 0.0001, dtype=np.float32)
        for block in [quiet] * 3 + [loud] * 8 + [None] + [quiet] * 12:
            blocks.put(block)
        stopper = threading.Timer(1.2, listener.enabled.clear)
        stopper.start()
        with mock.patch.object(vega_voice, "log_voice_debug"), mock.patch.object(vega_voice, "log_problem"):
            listener._loop(blocks)
        listener._abortable_call.assert_not_called()

    def test_app_mutes_the_listener_with_its_own_mouth(self):
        self.assertEqual(web.wake.capture_muted, web.mouth.busy)


class OllamaTimeoutTests(unittest.TestCase):
    def test_real_calls_get_a_time_limit(self):
        client = mock.Mock()
        fake = types.ModuleType("ollama")
        fake.chat = lambda **k: self.fail("the call without a time limit was used")
        fake.Client = mock.Mock(return_value=client)
        with mock.patch.dict(sys.modules, {"ollama": fake}):
            vega_core.ollama_call("chat", 7.0, model="qwen2.5:3b")
        fake.Client.assert_called_once_with(timeout=7.0)
        client.chat.assert_called_once_with(model="qwen2.5:3b")

    def test_no_unlimited_calls_are_left_in_the_core(self):
        with open(os.path.join(PROJECT_ROOT, "vega_core.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotRegex(source, r"(?<![\w.<])ollama\.(?:chat|list)\((?!\.\.\.)")


class FakeUser32:
    """Windows that only gives the foreground to the caller that asks in the expected way."""

    def __init__(self, target, accepts):
        self.target, self.accepts, self.tries, self.front = target, accepts, 0, 1

    def SetForegroundWindow(self, _handle):
        self.tries += 1
        if self.tries >= self.accepts:
            self.front = self.target
        return True  # Windows says yes even when it only flashes the taskbar button

    def GetForegroundWindow(self):
        return self.front

    def GetWindowThreadProcessId(self, *_args):
        return 0

    def keybd_event(self, *_args):
        pass


class WindowControlTests(unittest.TestCase):
    def test_focus_is_retried_until_windows_confirms(self):
        with mock.patch.object(vega_system.time, "sleep"), \
             mock.patch.object(vega_system, "_kernel32", return_value=mock.Mock(**{"GetCurrentThreadId.return_value": 0})):
            for accepts, expected in ((1, True), (2, True), (3, True), (9, False)):
                with self.subTest(accepts=accepts):
                    user32 = FakeUser32(77, accepts)
                    self.assertIs(vega_system._confirm_foreground(user32, 77, 77), expected)

    def _windows(self, details, **kwargs):
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "_user32"), \
             mock.patch.object(vega_system, "_is_app_window", return_value=True), \
             mock.patch.object(vega_system, "_is_cloaked", return_value=False), \
             mock.patch.object(vega_system, "_enum_windows",
                               side_effect=lambda _u, collect: [collect(h) for h in details]), \
             mock.patch.object(vega_context, "_is_file_explorer_window", side_effect=lambda h: h == 3), \
             mock.patch.object(vega_context, "_is_vega_window", return_value=False), \
             mock.patch.object(vega_context, "_window_details", side_effect=lambda _u, h: details[h]):
            return [item["hwnd"] for item in vega_system.list_open_windows(**kwargs)]

    def test_same_title_windows_and_folders_are_all_minimized(self):
        details = {
            1: {"hwnd": 1, "title": "New Tab - Brave", "process_name": "brave.exe"},
            2: {"hwnd": 2, "title": "New Tab - Brave", "process_name": "brave.exe"},
            3: {"hwnd": 3, "title": "Downloads", "process_name": "explorer.exe"},
            4: {"hwnd": 4, "title": "Shell part", "process_name": "explorer.exe"},
        }
        self.assertEqual(self._windows(details), [1, 3])
        self.assertEqual(self._windows(details, limit=500, unique=False), [1, 2, 3])

    def test_minimize_all_asks_for_every_window(self):
        with mock.patch.object(vega_system, "IS_WINDOWS", True), \
             mock.patch.object(vega_system, "list_open_windows", return_value=[]) as listed:
            vega_system.minimize_all_windows()
            listed.assert_called_once_with(limit=500, unique=False)

    def test_whole_word_title_wins(self):
        windows = [{"hwnd": 1, "title": "Meeting notes - Word", "process_name": "winword.exe"},
                   {"hwnd": 2, "title": "Meet - abc", "process_name": "brave.exe"}]
        self.assertEqual(vega_system.find_window("meet", windows)["hwnd"], 2)

    def test_closed_target_is_forgotten(self):
        skill = vega_system.SystemControlMixin()
        skill._last_window_target = ("gemini", time.time())
        with mock.patch.object(vega_system, "arrange_window",
                               return_value={"ok": False, "found": False, "message": "gone"}):
            out = skill._window_command(("arrange_target", "minimize", "__it__"))
        self.assertEqual(out["text"], "gone")
        self.assertIsNone(skill._recent_window_target())


class TelemetryTests(unittest.TestCase):
    def _poll(self, stdout):
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=stdout))
        saved = telemetry.get_hardware_vitals()
        self.addCleanup(lambda: telemetry._CACHED_VITALS.update(saved))
        with mock.patch.object(telemetry.subprocess, "run", run), \
             mock.patch("urllib.request.urlopen", side_effect=OSError("off")):
            telemetry._poll_hardware_and_model()
        return run, telemetry.get_hardware_vitals()["gpu"]

    def test_two_gpus_and_no_console_window(self):
        run, gpu = self._poll("12, 1000, 4096\n0, 5, 8192\n")
        self.assertEqual((gpu["utilization_percent"], gpu["vram_total_mb"]), (12, 4096))
        self.assertEqual(run.call_args.kwargs["creationflags"], telemetry._NO_WINDOW)

    def test_repeated_problem_is_logged_once(self):
        with mock.patch.object(telemetry._log, "warning") as warning:
            telemetry._LAST_PROBLEM.pop("test", None)
            for _ in range(3):
                telemetry._log_problem("test", OSError("missing"))
            self.assertEqual(warning.call_count, 1)

    def test_ten_callers_start_one_worker(self):
        saved = telemetry._TELEMETRY_THREAD_STARTED
        telemetry._TELEMETRY_THREAD_STARTED = False
        self.addCleanup(setattr, telemetry, "_TELEMETRY_THREAD_STARTED", saved)
        with mock.patch.object(telemetry, "_poll_hardware_and_model", side_effect=lambda: time.sleep(0.05)), \
             mock.patch.object(telemetry, "_telemetry_background_worker") as worker:
            callers = [threading.Thread(target=telemetry.start_telemetry_loop) for _ in range(10)]
            [t.start() for t in callers]
            [t.join() for t in callers]
            time.sleep(0.05)
            self.assertEqual(worker.call_count, 1)


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "config.json")
        for patcher in (mock.patch.object(vega_core, "here", side_effect=lambda n: os.path.join(folder.name, n)),
                        mock.patch.object(vega_core, "load_env")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_read_waits_for_another_process_replacing_the_file(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"voice_on": false}')
        real_open, calls = open, []

        def busy_open(path, *args, **kwargs):
            calls.append(path)
            if len(calls) < 3:
                raise PermissionError(13, "Permission denied")
            return real_open(path, *args, **kwargs)
        with mock.patch("builtins.open", busy_open):
            self.assertEqual(vega_core._read_config_for_update(), {"voice_on": False})
        with mock.patch("builtins.open", side_effect=PermissionError), mock.patch.object(vega_core.time, "sleep"):
            with self.assertRaises(RuntimeError):
                vega_core._read_config_for_update()

    def test_unchanged_settings_are_not_rewritten(self):
        vega_core.load_config()
        with mock.patch.object(vega_core, "write_json") as write:
            vega_core.load_config()
            write.assert_not_called()


class QuitTests(unittest.TestCase):
    def test_every_step_runs_even_when_one_fails(self):
        done = []

        def bad():
            raise RuntimeError("tray is gone")
        steps = (("speech", lambda: done.append("speech")), ("tray icon", bad),
                 ("web server", lambda: done.append("server")))
        saved = web.S.get("quitting")
        self.addCleanup(web.S.__setitem__, "quitting", saved)
        with pill_state(), mock.patch.object(web, "shutdown_steps", return_value=steps), \
             mock.patch.object(web.threading, "Timer"), mock.patch.object(web, "log_error") as log, \
             mock.patch.object(web.os, "_exit") as leave:
            web.quit_vega()
        self.assertEqual(done, ["speech", "server"])
        self.assertIn("tray is gone", log.call_args[0][0])
        leave.assert_called_once_with(0)

    def test_steps_close_the_server_and_wait_for_the_gui(self):
        server, window = mock.Mock(), mock.Mock()
        with pill_state(window=window, gui_thread=object(), quitting=False) as state, \
             mock.patch.object(web, "SERVER", server), mock.patch.object(web, "tray", None):
            window.destroy.side_effect = lambda: state.update(gui_thread=None)
            steps = dict(web.shutdown_steps())
            steps["pill"]()
            self.assertTrue(state["quitting"])
            window.destroy.assert_called_once_with()
            steps["web server"]()
            server.shutdown.assert_called_once_with()
            server.server_close.assert_called_once_with()


class TestRunLogTests(unittest.TestCase):
    def test_tests_never_write_to_the_live_log(self):
        live = os.path.join(PROJECT_ROOT, "debug_vega.log")
        files = [h.baseFilename for h in logging.getLogger("vega").handlers if hasattr(h, "baseFilename")]
        self.assertTrue(files)
        self.assertNotIn(os.path.normcase(live), [os.path.normcase(f) for f in files])
        with mock.patch("builtins.open", mock.mock_open()) as opened:
            vega_core.log_debug_brain("test")
        self.assertEqual(os.path.dirname(opened.call_args[0][0]), tempfile.gettempdir())


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class PillScriptBehaviourTests(unittest.TestCase):
    """The real web/pill.js on a fake page with a manual clock (tests/pill_js_harness.js)."""

    @classmethod
    def setUpClass(cls):
        run = subprocess.run(["node", os.path.join(PROJECT_ROOT, "tests", "pill_js_harness.js")],
                             capture_output=True, timeout=30)
        if run.returncode:
            raise AssertionError(run.stderr.decode("utf-8", "replace"))
        cls.result = json.loads(run.stdout.decode("utf-8"))

    def test_old_reply_makes_way_for_the_ready_text(self):
        r = self.result["ticker_clears_old_reply"]
        self.assertEqual((r["shown"], r["after"]), ("Vega: The build passed.", r["ready"]))

    def test_failure_settles_to_ready(self):
        r = self.result["failed_state_settles_to_ready"]
        self.assertEqual((r["during"], r["after"], r["ticker"]), ("failed", "ready", r["ready"]))

    def test_handles_and_personal_data_are_masked(self):
        self.assertEqual(self.result["ticker_hides_handles_and_pii"], [
            "Phone link on: Telegram bot @…", "mail me at [email] now", "calling [number]",
            "focused window ok", "It is 7:30 on 22 December 2026"])

    def test_stuck_thinking_resets_only_when_the_backend_is_idle(self):
        r = self.result["stuck_thinking_resets_when_backend_is_idle"]
        self.assertEqual((r["during"], r["early"], r["after"]), ("thinking", "thinking", "ready"))
        self.assertEqual(self.result["thinking_stays_while_backend_is_busy"]["after"], "thinking")

    def test_page_menu_is_only_the_fallback(self):
        self.assertEqual(self.result["native_menu_failure_opens_the_page_menu"],
                         {"fallback": True, "nativeOnly": False})

    def test_bar_content_waits_for_the_window(self):
        self.assertEqual(self.result["bar_content_waits_for_the_native_resize"],
                         {"whileResizing": True, "done": False, "neverAnswered": False})


if __name__ == "__main__":
    unittest.main()

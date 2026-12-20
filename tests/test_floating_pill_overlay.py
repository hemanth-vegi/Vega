"""
Deterministic unit tests for Vega's always-on-top frameless floating pill overlay.

No live GUI window is launched anywhere in this suite:
  - the /pill page, its assets and the /api/pill/* + /api/window/show_main routes are
    exercised through the real Bottle WSGI app with VEGA_CI_MODE=1 (headless-safe);
  - the geometry helper is fed injected screen sizes (1920x1080, 1366x768, ...);
  - the mic / barge-in wiring is proven by source inspection: web/pill.js may only
    call the guarded endpoints whose backend path runs the WakeListener
    pause_for_capture() / resume_after_capture() handoff.
"""

import ctypes
import importlib
import inspect
import io
import json
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(PROJECT_ROOT, "web")
PILL_HOST = "127.0.0.1:47632"


def read_web(name):
    with open(os.path.join(WEB_DIR, name), "r", encoding="utf-8") as f:
        return f.read()


class PillAssetContentTests(unittest.TestCase):
    """web/pill.html / web/pill.css / web/pill.js: valid structure, only loopback endpoints."""

    def test_pill_html_references_only_local_loopback_assets(self):
        html = read_web("pill.html")
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn('id="pill"', html)
        # every asset tag points at the local server only
        for tag_src in re.findall(r'<(?:script|link)\b[^>]*>', html, re.IGNORECASE):
            src = re.search(r'\b(?:src|href)\s*=\s*["\']([^"\']+)["\']', tag_src, re.IGNORECASE)
            if src:
                asset = src.group(1)
                self.assertTrue(
                    asset.startswith("/") or asset.startswith("data:"),
                    f"pill.html references a non-local asset: {asset}",
                )
        self.assertIn("/pill.css", html)
        self.assertIn("/pill.js", html)

    def test_pill_layout_has_orb_ticker_and_three_buttons(self):
        html = read_web("pill.html")
        for dom_id in ("pill-orb", "pill-ticker-text", "pill-input",
                       "pill-mic-btn", "pill-expand-btn", "pill-hide-btn"):
            self.assertIn(f'id="{dom_id}"', html, f"pill.html is missing #{dom_id}")
        self.assertIn("orb-mark", html, "the pill handle must show Vega's infinity emblem")
        self.assertNotIn("pywebview-drag-region", html)
        input_tag = re.search(r'<input\b[^>]*id="pill-input"[^>]*>', html).group(0)
        self.assertNotIn("pywebview-drag-region", input_tag)
        self.assertNotRegex(input_tag, r"\b(?:disabled|readonly)\b")
        self.assertIn('orb.addEventListener("mousedown"', read_web("pill.js"))
        self.assertIn('api("/api/pill/drag")', read_web("pill.js"))
        self.assertIn('api("/api/pill/reset_pos")', read_web("pill.js"))

    def test_pill_theme_matches_vega_surface_accent_and_border(self):
        css = read_web("pill.css")
        for token, label in (("#111216", "surface"), ("#e11d48", "crimson accent"), ("#2a2c35", "border")):
            self.assertIn(token, css, f"pill.css is missing the Vega {label} color {token}")
        self.assertIn("data-state", css)  # the four states are switched from JS
        for animation in ("orb-breathe", "orb-ripple", "listening-wave", "speaking-wave",
                          "border-sweep", "pill-enter"):
            self.assertIn(f"@keyframes {animation}", css)

    def test_infinity_icons_exist_and_are_wired_to_pages_and_native_loaders(self):
        ico_path = os.path.join(WEB_DIR, "vega_infinity.ico")
        svg_path = os.path.join(WEB_DIR, "vega_infinity.svg")
        png_path = os.path.join(WEB_DIR, "vega_infinity.png")
        self.assertTrue(os.path.isfile(ico_path))
        self.assertTrue(os.path.isfile(svg_path))
        self.assertTrue(os.path.isfile(png_path))
        from PIL import Image
        with Image.open(ico_path) as icon:
            self.assertEqual(set(icon.ico.sizes()), {(16, 16), (32, 32), (48, 48),
                                                     (64, 64), (128, 128), (256, 256)})

        for page in ("index.html", "pill.html"):
            html = read_web(page)
            self.assertIn("/vega_infinity.svg", html)
            self.assertIn("/vega_infinity.ico", html)
        with open(os.path.join(PROJECT_ROOT, "vega_webview.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn('VERSION = "2026-12-19-v20"', source)
        self.assertIn("native.Icon = icon", source)
        self.assertIn("WM_SETICON", source)
        self.assertIn("webview.start(_pill_gui_ready, **kwargs)", source)
        self.assertIn("Image.open(VEGA_ICON_PNG_PATH)", source)
        self.assertIn('pystray.Icon("Vega"', source)

    def test_pill_js_endpoints_are_loopback_relative_and_guarded(self):
        js = read_web("pill.js")
        # every absolute-looking URL is the loopback server; fetch/EventSource use /api/ paths
        for url in re.findall(r'https?://[^\s"\')]+', js):
            self.assertTrue(
                url.startswith("http://127.0.0.1") or url.startswith("http://localhost"),
                f"pill.js references a non-loopback URL: {url}",
            )
        for call_url in re.findall(r'EventSource\("([^"]+)"\)', js):
            self.assertTrue(call_url.startswith("/api/"), f"non-relative EventSource: {call_url}")
        for call_url in re.findall(r'fetch\(\s*"([^"]+)"', js):
            self.assertTrue(
                call_url.startswith("/api/") or call_url in ("api",),
                f"pill.js fetches a non-/api URL: {call_url}",
            )

    def test_pill_state_machine_covers_all_four_states(self):
        js = read_web("pill.js")
        for state in ("ready", "listening", "thinking", "speaking", "locked"):
            self.assertIn(f'"{state}"', js, f"pill.js does not handle the {state} state")
        self.assertIn('e.key === "Enter"', js)
        self.assertIn('"/api/pill/quick"', js)
        self.assertIn('commandInput.addEventListener("pointerdown"', js)
        self.assertIn('commandInput.addEventListener("mousedown"', js)
        self.assertIn('api("/api/pill/focus")', js)
        key_handler = js.split('commandInput.addEventListener("keydown"', 1)[1].split("});", 1)[0]
        self.assertNotIn("preventDefault", key_handler)
        self.assertNotIn('document.addEventListener("keydown"', js)

    def test_phase2_companion_pill_and_top_right_trigger(self):
        pill_html = read_web("pill.html")
        pill_css = read_web("pill.css")
        pill_js = read_web("pill.js")
        index_html = read_web("index.html")
        style_css = read_web("style.css")

        for token in ("companion-orb", "companion-eye", "pill-border-shimmer"):
            self.assertIn(token, pill_html, f"pill.html is missing {token}")
        self.assertNotIn("M78 256c44-82", pill_html)

        for token in (
            "#e25d49",
            "#f07c5a",
            "@keyframes companion-float",
            "@keyframes companion-blink",
            "@keyframes ember-shimmer",
            "@keyframes companion-done-bloom",
            '[data-state="done"]',
        ):
            self.assertIn(token, pill_css, f"pill.css is missing {token}")

        self.assertIn('"done"', pill_js)
        self.assertIn("DONE_BLOOM_MS", pill_js)

        for doc, name in ((index_html, "index.html"), (style_css, "style.css")):
            for token in ("quick-pill-emblem", "quick-pill-pulse-ring"):
                self.assertIn(token, doc, f"{name} is missing {token}")
        self.assertIn("@keyframes quickPillRingBreathe", style_css)


class PillRouteTests(unittest.TestCase):
    """/pill and its assets served by the real Bottle app (WSGI, no GUI)."""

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
        # never let a live lock screen or a leftover pill window change the results
        self.was_locked = self.webview.S["locked"]
        self.webview.S["locked"] = False
        self.webview.pill_state.update({"window": None, "gui_thread": None, "visible": False,
                                        "error": "", "position": None})
        self.webview.pill_state["gui_ready"].clear()

    def tearDown(self):
        self.webview.S["locked"] = self.was_locked
        self.webview.pill_state.update({"window": None, "gui_thread": None, "visible": False,
                                        "error": "", "position": None})
        self.webview.pill_state["gui_ready"].clear()

    def test_pill_page_served_with_local_assets(self):
        status, headers, body = self.call("/pill")
        self.assertTrue(status.startswith("200"), f"GET /pill returned {status}")
        self.assertIn("text/html", headers.get("Content-Type", ""))
        page = body.decode("utf-8")
        self.assertIn('id="pill"', page)
        self.assertIn("/pill.css", page)
        self.assertIn("/pill.js", page)

    def test_pill_assets_served_with_right_types(self):
        for asset, kind in (("pill.css", "text/css"), ("pill.js", "javascript"),
                            ("vega_infinity.svg", "image/svg+xml"),
                            ("vega_infinity.png", "image/png")):
            status, headers, body = self.call(f"/{asset}")
            self.assertTrue(status.startswith("200"), f"GET /{asset} returned {status}")
            self.assertIn(kind, headers.get("Content-Type", ""))
            self.assertTrue(body.strip(), f"/{asset} came back empty")
        status, _headers, body = self.call("/vega_infinity.ico")
        self.assertTrue(status.startswith("200"))
        self.assertTrue(body.startswith(bytes.fromhex("00000100")))

    def test_pill_page_survives_a_missing_file(self):
        with mock.patch("builtins.open", side_effect=OSError("no pill.html")):
            status, _headers, body = self.call("/pill")
        self.assertTrue(status.startswith("200"), "a missing pill.html must not 500 the pill window")

    def test_pill_focus_endpoint_is_safe_in_headless_ci(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _headers, body = self.call("/api/pill/focus", method="POST")
        self.assertTrue(status.startswith("200"))
        data = json.loads(body.decode("utf-8"))
        self.assertFalse(data["ok"])
        self.assertFalse(data["focused"])
        self.assertFalse(data["supported"])
        self.assertTrue(data["ci_mode"])

    def test_pill_show_endpoint_reasserts_topmost_after_show(self):
        window = mock.MagicMock()
        self.webview.pill_state["window"] = window
        with mock.patch.object(self.webview, "pill_show", return_value=True), \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as reassert_topmost, \
             mock.patch.object(self.webview, "minimize_main_window"), \
             mock.patch.object(self.webview, "_log_pill_diagnostics"):
            status, _headers, body = self.call(
                "/api/pill/show", method="POST", body_bytes=b'{"collapse_main": false}',
            )
        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["ok"])
        reassert_topmost.assert_called_once_with(window)

    def test_pill_drag_endpoint_reasserts_topmost_after_drag(self):
        window = mock.MagicMock()
        self.webview.pill_state.update({"window": window, "visible": True})
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "_pill_drag_native", return_value=(8, 12)), \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as reassert_topmost:
            status, _headers, body = self.call("/api/pill/drag", method="POST")
        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["ok"])
        reassert_topmost.assert_called_once_with(window)

    def test_pill_focus_endpoint_is_allowed_while_locked(self):
        self.webview.S["locked"] = True
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _headers, body = self.call("/api/pill/focus", method="POST")
        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["ci_mode"])

    def test_pill_focus_endpoint_activates_and_focuses_browser_on_ui_thread(self):
        class EmbeddedWebView2:
            def __init__(self):
                self.Focus = mock.Mock()

        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 654
        native.InvokeRequired = True
        native.Invoke.side_effect = lambda action: action()
        native.webview = EmbeddedWebView2()
        window = mock.MagicMock()
        window.native = native
        self.webview.pill_state["window"] = window
        self.webview.pill_state["gui_ready"].set()
        system_module = mock.Mock(Action=lambda callback: callback)

        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        with mock.patch.dict(sys.modules, {"System": system_module}), \
             mock.patch("ctypes.WinDLL", return_value=user32, create=True), \
             mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "_pill_clear_noactivate") as clear_noactivate, \
             mock.patch.object(self.webview, "_pill_set_foreground") as foreground, \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as reassert_topmost:
            status, _headers, body = self.call("/api/pill/focus", method="POST")

        self.assertTrue(status.startswith("200"))
        self.assertTrue(json.loads(body.decode("utf-8"))["focused"])
        native.Invoke.assert_called_once()
        native.Activate.assert_called_once_with()
        native.webview.Focus.assert_called_once_with()
        clear_noactivate.assert_called_once_with(654, native=native)
        foreground.assert_called_once_with(654, native=native)
        reassert_topmost.assert_called_once_with(window)

    def test_pill_focus_clears_noactivate_style_instead_of_setting_it(self):
        user32 = mock.MagicMock()
        user32.GetWindowLongPtrW.return_value = 0x08000008
        with mock.patch("ctypes.WinDLL", return_value=user32, create=True):
            self.webview._pill_clear_noactivate(654)
        user32.SetWindowLongPtrW.assert_called_once()
        self.assertEqual(user32.SetWindowLongPtrW.call_args.args[-1], 0x8)

    def test_pill_taskbar_helper_hides_taskbar_and_alt_tab_without_noactivate(self):
        native = mock.MagicMock()
        user32 = mock.MagicMock()
        user32.GetWindowLongPtrW.return_value = 0x08040008
        with mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch("ctypes.WinDLL", return_value=user32, create=True):
            self.webview._pill_set_taskbar_hidden(native, 654)
        self.assertFalse(native.ShowInTaskbar)
        user32.SetWindowLongPtrW.assert_called_once()
        self.assertEqual(user32.SetWindowLongPtrW.call_args.args[-1], 0x88)
        self.assertEqual(user32.SetWindowPos.call_count, 2)
        self.assertEqual(user32.SetWindowPos.call_args.args[1].value, ctypes.c_void_p(-1).value)
        self.assertEqual(user32.SetWindowPos.call_args.args[-1], 0x13)
        self.assertTrue(native.TopMost)

    def test_topmost_helper_reasserts_hwnd_without_stealing_focus(self):
        class FakeHandle:
            def ToInt64(self):
                return 654

        class FakeForm:
            Handle = FakeHandle()
            TopMost = False

        native = FakeForm()
        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        user32.SetWindowPos.return_value = 1
        with mock.patch("ctypes.WinDLL", return_value=user32, create=True):
            self.webview._pill_assert_topmost(native)

        self.assertTrue(native.TopMost)
        call = user32.SetWindowPos.call_args
        self.assertEqual(call.args[0].value, 654)
        self.assertEqual(call.args[1].value, ctypes.c_void_p(-1).value)
        self.assertEqual(call.args[2:], (0, 0, 0, 0, 0x13))
        from ctypes import wintypes
        self.assertEqual(user32.SetWindowPos.argtypes[0], wintypes.HWND)
        self.assertEqual(user32.SetWindowPos.argtypes[1], wintypes.HWND)

    def test_drag_uses_ui_thread_caption_move_and_remembers_clamped_position(self):
        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 654
        native.InvokeRequired = True
        native.Invoke.side_effect = lambda callback: callback()
        window = mock.MagicMock()
        window.native = native
        user32 = mock.MagicMock()
        system_module = mock.Mock(Action=lambda callback: callback)
        position = (12, 34)
        with mock.patch.object(self.webview, "pill_geometry", return_value=(0, 0, 460, 64)), \
             mock.patch.object(self.webview, "_pill_window_position", return_value=position), \
             mock.patch("ctypes.WinDLL", return_value=user32, create=True), \
             mock.patch.dict(sys.modules, {"System": system_module}):
            dragged = self.webview._pill_drag_native(window)
        self.assertEqual(dragged, position)
        self.assertEqual(self.webview.pill_state["position"], position)
        native.Invoke.assert_called_once()
        user32.ReleaseCapture.assert_called_once_with()
        self.assertEqual(user32.SendMessageW.call_args.args[1:], (0x00A1, 2, 0))

    def test_reset_position_endpoint_recenters_and_clears_remembered_position(self):
        window = mock.MagicMock()
        window.native = None
        target = (730, 960, 460, 64)
        self.webview.pill_state.update({"window": window, "position": (12, 34)})
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "pill_geometry", return_value=target), \
             mock.patch.object(self.webview, "_pill_move_native") as move:
            status, _headers, body = self.call("/api/pill/reset_pos", method="POST", body_bytes=b"{}")
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(status.startswith("200"))
        self.assertTrue(data["ok"])
        self.assertEqual((data["x"], data["y"]), target[:2])
        self.assertIsNone(self.webview.pill_state["position"])
        move.assert_called_once_with(window, target, animate=True)

    def test_legacy_hud_and_corner_toast_are_removed_but_audio_and_pill_remain(self):
        html = read_web("index.html")
        audio_js = read_web("audio.js")
        with open(os.path.join(PROJECT_ROOT, "vega_popup.py"), encoding="utf-8") as f:
            popup_py = f.read()
        with open(os.path.join(PROJECT_ROOT, "vega_webview.py"), encoding="utf-8") as f:
            webview_py = f.read()
        self.assertNotIn("hud.js", html)
        self.assertNotIn("Focus Orb", html)
        self.assertNotIn("hud.css", html)
        self.assertIn('src="audio.js?', html)
        self.assertIn('"/pill"', webview_py)
        self.assertIn("VegaAudioManager", audio_js)
        self.assertIn("speaking-toggle-btn", html)
        self.assertIn("vega-voice-status", html)
        self.assertNotIn("Click to open Vega", popup_py)
        self.assertNotIn("_show_bubble", popup_py)
        self.assertNotIn(".bubble(", webview_py)
        self.assertIn('"/api/pill/focus"', read_web("pill.js"))


class PillNativeHandleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")

    def test_taskbar_recreation_uses_fresh_pointer_width_safe_handle(self):
        class FakeHandle:
            def __init__(self, value):
                self.value = value

            def ToInt64(self):
                return self.value

        class RecreatingForm:
            def __init__(self):
                self.handle = 111
                self._show_in_taskbar = True

            @property
            def Handle(self):
                return FakeHandle(self.handle)

            @property
            def ShowInTaskbar(self):
                return self._show_in_taskbar

            @ShowInTaskbar.setter
            def ShowInTaskbar(self, value):
                self._show_in_taskbar = value
                if value is False:
                    self.handle = 0x123456789

        native = RecreatingForm()
        user32 = mock.MagicMock()
        user32.IsWindow.side_effect = lambda handle: handle.value == native.handle
        user32.GetWindowLongPtrW.return_value = 0x00040000
        user32.SetWindowLongPtrW.return_value = 0
        user32.SetWindowPos.return_value = 1
        with mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch("ctypes.WinDLL", return_value=user32, create=True), \
             mock.patch("ctypes.set_last_error", create=True), \
             mock.patch("ctypes.get_last_error", return_value=0, create=True):
            self.webview._pill_set_taskbar_hidden(native)

        expected_handle = native.handle
        self.assertEqual(expected_handle, 0x123456789)
        hwnd_calls = (
            user32.GetWindowLongPtrW.call_args.args[0],
            user32.SetWindowLongPtrW.call_args.args[0],
            user32.SetWindowPos.call_args.args[0],
        )
        self.assertTrue(all(handle.value == expected_handle for handle in hwnd_calls))
        self.assertTrue(all(call.args[0].value == expected_handle
                            for call in user32.IsWindow.call_args_list))

        from ctypes import wintypes
        self.assertEqual(user32.GetWindowLongPtrW.argtypes[0], wintypes.HWND)
        self.assertEqual(user32.SetWindowLongPtrW.argtypes[0], wintypes.HWND)
        self.assertEqual(user32.SetWindowPos.argtypes[0], wintypes.HWND)
        self.assertEqual(user32.IsWindow.argtypes[0], wintypes.HWND)
        self.assertEqual(ctypes.sizeof(wintypes.HWND), ctypes.sizeof(ctypes.c_void_p))

    def test_global_shortcut_registrations_remain_unchanged(self):
        with open(os.path.join(PROJECT_ROOT, "vega_webview.py"), encoding="utf-8") as f:
            source = f.read()
        hotkey_function = source.split("def start_global_hotkeys():", 1)[1].split("\ndef ", 1)[0]
        self.assertEqual(hotkey_function.count("RegisterHotKey("), 5)
        self.assertIn("MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, VK_V", hotkey_function)
        self.assertIn("MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, VK_SPACE", hotkey_function)
        self.assertIn("MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE", hotkey_function)
        self.assertIn("MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, VK_S", hotkey_function)
        self.assertIn("MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, VK_K", hotkey_function)
        self.assertIn("VK_K", hotkey_function)
        self.assertIn("0x4B", hotkey_function)
        self.assertIn("hotkey_pill_focus()", hotkey_function)
        pill_helpers = source.split("def _pill_window_handle", 1)[1].split("\ndef ", 1)[0]
        self.assertNotIn("RegisterHotKey(", pill_helpers)

    def test_pill_apply_rounded_region_sets_dwm_and_gdi_clip_with_64bit_argtypes(self):
        from ctypes import wintypes

        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 0x123456789
        native._scale = 1.0

        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        user32.GetDpiForWindow.return_value = 96

        def _fake_get_rect(_handle, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 10, 20, 470, 84
            return 1

        user32.GetWindowRect.side_effect = _fake_get_rect
        user32.SetWindowRgn.return_value = 1

        dwmapi = mock.MagicMock()
        dwmapi.DwmSetWindowAttribute.return_value = 0

        gdi32 = mock.MagicMock()
        fake_hrgn = 0xABCDEF
        gdi32.CreateRoundRectRgn.return_value = fake_hrgn

        def _fake_windll(name, use_last_error=False):
            return {"user32": user32, "dwmapi": dwmapi, "gdi32": gdi32}[name]

        with mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}), \
             mock.patch("ctypes.WinDLL", side_effect=_fake_windll, create=True):
            applied = self.webview._pill_apply_rounded_region(native, width=460, height=64)

        self.assertTrue(applied)
        self.assertEqual(dwmapi.DwmSetWindowAttribute.argtypes[0], wintypes.HWND)
        self.assertEqual(dwmapi.DwmSetWindowAttribute.call_count, 1)
        dwm_args = dwmapi.DwmSetWindowAttribute.call_args.args
        self.assertEqual(dwm_args[0].value, 0x123456789)
        self.assertEqual(dwm_args[1], 33)  # DWMWA_WINDOW_CORNER_PREFERENCE
        # Read DWMWCP_ROUND (2) from byref(c_int(2))
        pref_ptr = ctypes.cast(dwm_args[2], ctypes.POINTER(ctypes.c_int))
        self.assertEqual(pref_ptr.contents.value, 2)

        self.assertEqual(gdi32.CreateRoundRectRgn.restype, wintypes.HRGN)
        self.assertEqual(gdi32.CreateRoundRectRgn.call_args.args, (0, 0, 461, 65, 40, 40))

        self.assertEqual(user32.SetWindowRgn.argtypes, (wintypes.HWND, wintypes.HRGN, wintypes.BOOL))
        rgn_args = user32.SetWindowRgn.call_args.args
        self.assertEqual(rgn_args[0].value, 0x123456789)
        self.assertEqual(rgn_args[1], fake_hrgn)
        self.assertIs(rgn_args[2], True)
        gdi32.DeleteObject.assert_not_called()

    def test_pill_apply_rounded_region_skips_in_ci_and_non_windows(self):
        native = mock.MagicMock()
        with mock.patch("ctypes.WinDLL", create=True) as windll:
            with mock.patch.object(self.webview, "IS_WINDOWS", True), \
                 mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
                self.assertFalse(self.webview._pill_apply_rounded_region(native))
            with mock.patch.object(self.webview, "IS_WINDOWS", False), \
                 mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}):
                self.assertFalse(self.webview._pill_apply_rounded_region(native))
        windll.assert_not_called()

    def test_crimson_wave_and_rounded_polish_assets(self):
        pill_html = read_web("pill.html")
        pill_css = read_web("pill.css")
        pill_js = read_web("pill.js")
        index_html = read_web("index.html")
        style_css = read_web("style.css")
        app_js = read_web("app.js")
        career_js = read_web("career.js")

        self.assertIn("--pill-radius: 20px;", pill_css)
        self.assertIn("border-radius: var(--pill-radius);", pill_css)
        self.assertIn("border-radius: 20px;", pill_css)
        for doc in (pill_css, style_css):
            self.assertIn(".vega-wave", doc)
            self.assertIn("drop-shadow(0 0 8px rgba(244, 63, 94, 0.5))", doc)
            self.assertIn("prefers-reduced-motion", doc)
            self.assertIn("1.6s", doc)
            self.assertIn("2.4s", doc)
        for html in (pill_html, index_html):
            self.assertIn("#f43f5e", html)
            self.assertIn("#fb7185", html)
        self.assertIn('id="pill-wave"', pill_html)
        self.assertIn('id="composer-wave"', index_html)
        self.assertIn('id="career-scan-wave"', index_html)
        self.assertIn("syncPillWave", pill_js)
        self.assertIn("syncComposerWave", app_js)
        self.assertIn("career-scan-wave", career_js)
        self.assertNotIn("animation: vegaSpin", style_css)

    def test_ctrl_alt_k_hotkey_shows_focuses_pill_and_focuses_pill_input(self):
        js = read_web("pill.js")
        self.assertIn('type === "pill_focus"', js)
        self.assertIn("commandInput.focus()", js)
        fake_window = mock.MagicMock()
        self.webview.pill_state["window"] = fake_window
        self.webview.pill_state["visible"] = False
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "pill_show", return_value=True) as show_fn, \
             mock.patch.object(self.webview, "_pill_focus_native") as focus_fn, \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as topmost_fn, \
             mock.patch.object(self.webview, "broadcast_event") as broadcast_fn:
            ok = self.webview.hotkey_pill_focus()
        self.assertTrue(ok)
        show_fn.assert_called_once_with()
        focus_fn.assert_called_once_with(fake_window)
        topmost_fn.assert_called_once_with(fake_window)
        broadcast_fn.assert_called_once_with("pill_focus", {"focus_input": True})


class PillEndpointCIModeTests(PillRouteTests):
    """Show / hide / toggle / state / show_main behave and stay clean in headless CI mode."""

    def test_server_bind_host_is_loopback_only(self):
        self.assertEqual(self.webview.BIND_HOST, "127.0.0.1")

    def test_pill_show_is_safe_with_vega_ci_mode(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _headers, body = self.call("/api/pill/show", method="POST", body_bytes=b"{}")
            self.assertTrue(status.startswith("200"), f"POST /api/pill/show returned {status}")
            data = json.loads(body.decode("utf-8"))
            self.assertFalse(data["ok"], "a successful show response must mean a pill was actually shown")
            self.assertTrue(data["error"])
            self.assertFalse(data["supported"], "CI mode must not pretend a window was opened")
            self.assertFalse(data["pill_visible"])
            self.assertIsNone(self.webview.pill_state["window"])
            self.assertFalse(self.webview.pill_state["visible"])

    def test_precreated_hidden_pill_uses_supported_kwargs_and_shows(self):
        import webview

        fake_window = mock.MagicMock()
        sentinel = object()
        prior_drag_setting = webview.settings.get("DRAG_REGION_DIRECT_TARGET_ONLY", sentinel)
        try:
            with mock.patch.object(self.webview, "pill_supported", return_value=True), \
                 mock.patch.object(self.webview, "IS_WINDOWS", False), \
                 mock.patch.object(self.webview, "pill_geometry", return_value=(12, 34, 380, 58)), \
                 mock.patch.object(webview, "create_window", return_value=fake_window) as create_window:
                fake_window.native = None
                self.assertTrue(self.webview.create_pill_window())
                args, kwargs = create_window.call_args
                inspect.signature(webview.create_window).bind(*args, **kwargs)
                self.assertTrue(kwargs["hidden"], "the window must be created hidden before webview.start()")
                self.assertTrue(kwargs["focus"], "the pill must activate to receive keyboard input")
                self.assertFalse(kwargs["easy_drag"], "dragging must be limited to the orb handle")
                self.webview.pill_state["gui_ready"].set()
                status, _headers, body = self.call(
                    "/api/pill/show", method="POST",
                    body_bytes=b'{"collapse_main": false}',
                )
        finally:
            if prior_drag_setting is sentinel:
                webview.settings.pop("DRAG_REGION_DIRECT_TARGET_ONLY", None)
            else:
                webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = prior_drag_setting

        data = json.loads(body.decode("utf-8"))
        self.assertTrue(status.startswith("200"))
        self.assertTrue(data["ok"])
        self.assertTrue(data["pill_visible"])
        fake_window.move.assert_called_once_with(12, 34)
        fake_window.show.assert_called_once_with()

    def test_show_and_toggle_return_error_when_show_raises(self):
        fake_window = mock.MagicMock()
        fake_window.native = None
        fake_window.show.side_effect = RuntimeError("window show failed")
        self.webview.pill_state.update({"window": fake_window, "visible": False, "error": ""})
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "IS_WINDOWS", False), \
             mock.patch.object(self.webview, "pill_geometry", return_value=(12, 34, 380, 58)):
            for path in ("/api/pill/show", "/api/pill/toggle"):
                self.webview.pill_state["visible"] = False
                status, _headers, body = self.call(path, method="POST", body_bytes=b"{}")
                data = json.loads(body.decode("utf-8"))
                self.assertTrue(status.startswith("200"))
                self.assertFalse(data["ok"])
                self.assertEqual(data["error"], "window show failed")
                self.assertFalse(data["pill_visible"])

    def test_show_does_not_minimize_main_when_hwnd_visibility_check_fails(self):
        fake_window = mock.MagicMock()
        self.webview.pill_state.update({"window": fake_window, "visible": False, "error": ""})
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "pill_geometry", return_value=(12, 34, 380, 58)), \
             mock.patch.object(self.webview, "_pill_show_native", return_value=1234), \
             mock.patch.object(self.webview, "_pill_wait_until_visible", return_value=False), \
             mock.patch.object(self.webview, "_log_pill_diagnostics"), \
             mock.patch.object(self.webview, "minimize_main_window") as minimize:
            status, _headers, body = self.call("/api/pill/show", method="POST", body_bytes=b"{}")

        data = json.loads(body.decode("utf-8"))
        self.assertTrue(status.startswith("200"))
        self.assertFalse(data["ok"])
        self.assertFalse(data["pill_visible"])
        self.assertIn("did not report it visible", data["error"])
        minimize.assert_not_called()
        self.assertFalse(self.webview.pill_state["visible"])

    def test_native_pill_actions_are_marshaled_through_winforms_invoke(self):
        native = mock.MagicMock()
        native.InvokeRequired = True
        native.Invoke.side_effect = lambda action: action()
        window = mock.MagicMock()
        window.native = native
        action = mock.Mock()
        system_module = mock.Mock(Action=lambda callback: callback)

        with mock.patch.dict(sys.modules, {"System": system_module}):
            self.webview._invoke_pill_ui(window, action)

        native.Invoke.assert_called_once_with(action)
        action.assert_called_once_with()

    def test_pill_toggle_and_hide_update_state_cleanly_in_ci(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _headers, body = self.call("/api/pill/toggle", method="POST")
            data = json.loads(body.decode("utf-8"))
            self.assertTrue(status.startswith("200") and not data["ok"] and data["visible_before"] is False)
            self.assertTrue(data["error"])
            self.assertFalse(data["pill_visible"])
            self.assertFalse(self.webview.pill_state["visible"])

            status, _headers, body = self.call("/api/pill/hide", method="POST")
            data = json.loads(body.decode("utf-8"))
            self.assertTrue(status.startswith("200") and data["ok"])
            self.assertFalse(data["pill_visible"])

            status, _headers, body = self.call("/api/pill/state")
            data = json.loads(body.decode("utf-8"))
            self.assertTrue(status.startswith("200") and data["ok"])
            self.assertFalse(data["pill_visible"])

    def test_show_main_endpoint_is_safe_in_ci(self):
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _headers, body = self.call("/api/window/show_main", method="POST")
            self.assertTrue(status.startswith("200"))
            data = json.loads(body.decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertFalse(data["opened"], "CI mode must not launch a browser window")
            self.assertTrue(data["ci_mode"])

    def test_headless_environment_is_reported_unsupported(self):
        # no VEGA_CI_MODE trick: a non-Windows / headless host also refuses the GUI quietly
        with mock.patch.object(self.webview, "IS_WINDOWS", False):
            self.assertFalse(self.webview.pill_supported())
        with mock.patch.object(self.webview, "IS_HEADLESS", True):
            self.assertFalse(self.webview.pill_supported())

    def test_pill_endpoints_answer_on_the_lock_screen(self):
        self.webview.S["locked"] = True
        for path in ("/api/pill/hide", "/api/pill/toggle", "/api/window/show_main"):
            status, _headers, body = self.call(path, method="POST")
            self.assertTrue(status.startswith("200"), f"{path} must work while Vega is locked (got {status})")
        self.webview.S["locked"] = False


class PillGeometryTests(unittest.TestCase):
    """The bottom-centre dock never falls off any standard screen."""

    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")
        cls.geometry = staticmethod(cls.webview.pill_geometry)

    def check_fits(self, screen_w, screen_h, work_bottom, width=None, height=None):
        args = {} if width is None else {"width": width}
        args.update({} if height is None else {"height": height})
        x, y, w, h = self.webview.pill_geometry(screen_w=screen_w, screen_h=screen_h,
                                                work_bottom=work_bottom, **args)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + w, screen_w, f"pill would fall off the right edge at {screen_w}x{screen_h}")
        self.assertLessEqual(y + h, work_bottom, f"pill would cover the taskbar at {screen_w}x{screen_h}")
        self.assertLessEqual(y + h, screen_h)
        return x, y, w, h

    def test_standard_resolutions(self):
        for screen_w, screen_h, work_bottom in ((1920, 1080, 1032), (1366, 768, 720),
                                                (2560, 1440, 1392), (1280, 720, 672)):
            x, y, w, h = self.check_fits(screen_w, screen_h, work_bottom)
            self.assertEqual(w, self.webview.PILL_DEFAULT_W)
            self.assertEqual(h, self.webview.PILL_DEFAULT_H)
            self.assertAlmostEqual((x + w / 2), screen_w / 2, delta=2, msg="pill is not centred")
            self.assertLessEqual(work_bottom - (y + h), self.webview.PILL_TASKBAR_GAP,
                                 "pill should sit just above the taskbar")

    def test_tiny_and_degenerate_screens(self):
        # an unusual mini screen: the pill shrinks instead of leaving the screen
        self.check_fits(320, 240, 240)
        self.check_fits(640, 480, 432)
        # a bottom taskbar of 0 (auto-hidden) still stays on screen
        self.check_fits(1920, 1080, 1080)

    def test_oversized_requests_are_clamped_on_screen(self):
        x, y, w, h = self.webview.pill_geometry(width=5000, height=3000, screen_w=1920, screen_h=1080,
                                                work_bottom=1032)
        self.assertLessEqual(x + w, 1920)
        self.assertLessEqual(y + h, 1032)

    def test_dpi_scaled_logical_work_areas_clamp_pill_inside_visible_bounds(self):
        for scale in (1.25, 1.5):
            screen_w, screen_h = round(1920 / scale), round(1080 / scale)
            work_area = (0, 0, screen_w, round(1032 / scale))
            x, y, width, height = self.webview.pill_geometry(
                width=5000, height=3000, screen_w=screen_w, screen_h=screen_h, work_area=work_area,
            )
            self.assertGreaterEqual(x, work_area[0])
            self.assertGreaterEqual(y, work_area[1])
            self.assertLessEqual(x + width, work_area[2])
            self.assertLessEqual(y + height, work_area[3])

    def test_offset_work_area_clamps_pill_inside_all_edges(self):
        area = (80, 35, 620, 410)
        x, y, width, height = self.webview.pill_geometry(
            width=1000, height=1000, screen_w=700, screen_h=500, work_area=area,
        )
        self.assertGreaterEqual(x, area[0])
        self.assertGreaterEqual(y, area[1])
        self.assertLessEqual(x + width, area[2])
        self.assertLessEqual(y + height, area[3])

    def test_dragged_position_clamps_to_work_area(self):
        area = (80, 35, 620, 410)
        self.assertEqual(
            self.webview.clamp_pill_position(-500, 900, 460, 64, 700, 500, area),
            (80, 346),
        )
        self.assertEqual(
            self.webview.clamp_pill_position(900, -20, 460, 64, 700, 500, area),
            (160, 35),
        )

    def test_fallback_queries_do_not_crash(self):
        # no injected sizes: on any machine (even headless CI) the helper returns sane coordinates
        x, y, w, h = self.webview.pill_geometry()
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)


class PillMicWiringTests(unittest.TestCase):
    """The pill's mic and barge-in go through the guarded backend endpoints only."""

    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")

    def test_backend_mic_path_runs_the_wake_listener_handoff(self):
        source = inspect.getsource(self.webview.record_and_transcribe)
        self.assertIn("wake.pause_for_capture", source,
                      "/api/mic/start's capture must pause the WakeListener before recording")
        self.assertIn("wake.resume_after_capture", source,
                      "/api/mic/start's capture must resume the WakeListener afterwards")
        endpoint_source = inspect.getsource(self.webview.mic_start)
        self.assertIn("record_and_transcribe", endpoint_source)

    def test_backend_barge_in_stops_speech(self):
        source = inspect.getsource(self.webview.stop_voice_playback)
        self.assertIn("mouth.stop", source)

    def test_pill_js_only_references_guarded_endpoints(self):
        js = read_web("pill.js")
        for endpoint in ("/api/mic/start", "/api/mic/stop", "/api/voice/stop", "/api/window/show_main"):
            self.assertIn(f'"{endpoint}"', js, f"pill.js does not use the guarded endpoint {endpoint}")
        allowed = re.search(r"var ALLOWED_ENDPOINTS = \[(.*?)\]", js, re.DOTALL).group(1)
        for endpoint in re.findall(r'"(/[^"]+)"', allowed):
            self.assertTrue(endpoint.startswith("/api/"), f"pill.js allow-list holds a non-api path: {endpoint}")
        for banned in ("sounddevice", "pyaudio", "getUserMedia", "wake.start", "ears.", "python "):
            self.assertNotIn(banned, js, f"pill.js must not touch the mic chain directly: {banned}")

    def test_pill_state_broadcasts_wired(self):
        # speech_state events keep the pill's speaking wave honest
        self.assertTrue(callable(self.webview.mouth.on_speech_start))
        self.assertTrue(callable(self.webview.mouth.on_speech_stop))

    def test_pill_endpoints_are_reachable_when_locked(self):
        from vega_webview import _LOCK_ALLOWED_API
        for endpoint in ("/api/pill/show", "/api/pill/hide", "/api/pill/toggle",
                         "/api/pill/state", "/api/pill/quick", "/api/pill/diagnostic",
                         "/api/pill/drag", "/api/pill/reset_pos",
                         "/api/window/show_main"):
            self.assertIn(endpoint, _LOCK_ALLOWED_API, f"{endpoint} missing from the lock-screen allow-list")

    def test_mini_pill_handler_reports_backend_failure(self):
        js = read_web("app.js")
        handler = js[js.index('const miniPillBtn ='):js.index("// Quick Settings Popover Toggle")]
        self.assertIn('fetch("/api/pill/show"', handler)
        self.assertIn("!result.ok", handler)
        self.assertIn("console.error(\"Mini Pill failed to open:", handler)


if __name__ == "__main__":
    unittest.main()

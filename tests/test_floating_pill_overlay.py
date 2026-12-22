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

import contextlib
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
CLEAN_STYLE = 0x90000080  # WS_POPUP | WS_VISIBLE as a style, WS_EX_TOOLWINDOW as an extended style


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

    def test_native_pill_startup_and_context_menu_are_ready_before_reveal(self):
        with open(os.path.join(PROJECT_ROOT, "vega_webview.py"), encoding="utf-8") as f:
            source = f.read()
        strip = source.split("def _pill_strip_native_border", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("FormBorderStyle", strip)
        self.assertIn("native.ControlBox = False", strip)
        self.assertIn("native.ShowInTaskbar = False", strip)
        self.assertIn('native.Text = ""', strip)

        show = source.split("def _pill_show_native", 1)[1].split("\ndef ", 1)[0]
        self.assertLess(show.index("_pill_strip_native_border(native, strict=True)"), show.index("native.Show()"))
        self.assertLess(show.index("_pill_apply_rounded_region"), show.index("native.Show()"))
        self.assertLess(show.index("native.Show()"), show.index("native.Opacity = 1.0"))
        self.assertLess(show.index("native.Opacity = 1.0"), show.index("_pill_strip_win32_frame(native)"))
        self.assertIn("native.Invalidate(True)", show)
        self.assertIn("native.Refresh()", show)
        self.assertIn("_log_pill_reveal(native)", show)
        self.assertIn('pill_state["web_loaded"].wait(15)', source)

        create = source.split("def create_pill_window", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("js_api=PillApi()", create)
        self.assertIn("_pill_prepare_hidden_window(window)", create)

        api = source.split("class PillApi:", 1)[1].split("\ndef ", 1)[0]
        for token in ("ContextMenuStrip", '"Open Vega"', '"Center"', '"Hide"', "menu.Show(point)"):
            self.assertIn(token, api)
        for token in ("item.Click += callback", "open_window()", "_pill_center_on_active_screen(window)",
                      "pill_hide()"):
            self.assertIn(token, api)
        self.assertIn("Screen.FromPoint(Cursor.Position).WorkingArea", source)

        js = read_web("pill.js")
        context_handler = js.split('pill.addEventListener("contextmenu"', 1)[1].split("\n  });", 1)[0]
        self.assertIn("event.preventDefault()", context_handler)
        self.assertIn("nativeApi.show_pill_context_menu()", context_handler)
        self.assertIn("openContextMenu()", context_handler)

    def test_native_border_strip_clears_the_winforms_caption(self):
        webview = importlib.import_module("vega_webview")
        class FakeFormBorderStyle:
            pass

        setattr(FakeFormBorderStyle, "None", 0)
        forms_mod = mock.MagicMock(FormBorderStyle=FakeFormBorderStyle)
        win_mod = mock.MagicMock(Forms=forms_mod)
        sys_mod = mock.MagicMock(Windows=win_mod)
        native = mock.MagicMock()
        native.FormBorderStyle = 1
        native.Handle.ToInt64.return_value = 0x1234
        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        dwmapi = mock.MagicMock()
        drawing_mod = mock.MagicMock(Size=lambda w, h: (w, h))

        with mock.patch.dict(
            sys.modules,
            {"System": sys_mod, "System.Windows": win_mod, "System.Windows.Forms": forms_mod,
             "System.Drawing": drawing_mod},
        ), \
             mock.patch.object(webview, "IS_WINDOWS", True), \
             mock.patch.object(webview, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}), \
             mock.patch("ctypes.WinDLL", return_value=dwmapi, create=True):
            webview._pill_strip_native_border(native, user32=user32)

        self.assertEqual(native.FormBorderStyle, 0)
        self.assertFalse(native.ControlBox)
        self.assertFalse(native.MinimizeBox)
        self.assertFalse(native.MaximizeBox)
        self.assertEqual(native.MinimumSize, (1, 1))
        self.assertFalse(native.ShowInTaskbar)
        self.assertEqual(native.Text, "")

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
        self.webview.pill_state["web_loaded"].clear()
        self.webview.pill_state["context_menu"] = None

    def tearDown(self):
        self.webview.S["locked"] = self.was_locked
        self.webview.pill_state.update({"window": None, "gui_thread": None, "visible": False,
                                        "error": "", "position": None})
        self.webview.pill_state["gui_ready"].clear()
        self.webview.pill_state["web_loaded"].clear()
        self.webview.pill_state["context_menu"] = None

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

        class FakeFormBorderStyle:
            pass

        setattr(FakeFormBorderStyle, "None", 0)
        forms_mod = mock.MagicMock(FormBorderStyle=FakeFormBorderStyle)
        win_mod = mock.MagicMock(Forms=forms_mod)
        sys_mod = mock.MagicMock(Windows=win_mod)

        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 0x123456789
        native._scale = 1.0
        native.FormBorderStyle = 1  # non-None before stripping

        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        user32.GetDpiForWindow.return_value = 96
        user32.IsIconic.return_value = False
        user32.GetWindowLongW.return_value = CLEAN_STYLE

        rect_bounds = {"value": (10, 20, 470, 84)}

        def _fake_get_rect(_handle, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = rect_bounds["value"]
            return 1

        user32.GetWindowRect.side_effect = _fake_get_rect
        user32.SetWindowRgn.return_value = 1

        dwmapi = mock.MagicMock()
        dwmapi.DwmSetWindowAttribute.return_value = 0

        gdi32 = mock.MagicMock()
        fake_hrgn = 0xABCDEF
        gdi32.CreateRoundRectRgn.return_value = fake_hrgn
        gdi32.CreateEllipticRgn.return_value = 0xDEAD

        def _fake_windll(name, use_last_error=False):
            return {"user32": user32, "dwmapi": dwmapi, "gdi32": gdi32}[name]

        with mock.patch.dict(
            sys.modules,
            {"System": sys_mod, "System.Windows": win_mod, "System.Windows.Forms": forms_mod},
        ), \
             mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}), \
             mock.patch("ctypes.WinDLL", side_effect=_fake_windll, create=True):
            applied = self.webview._pill_apply_rounded_region(native, width=460, height=64)

            self.assertTrue(applied)
            self.assertEqual(native.FormBorderStyle, 0)
            self.assertEqual(dwmapi.DwmSetWindowAttribute.argtypes[0], wintypes.HWND)
            self.assertEqual(dwmapi.DwmSetWindowAttribute.call_count, 3)
            dwm_values = {}
            for call in dwmapi.DwmSetWindowAttribute.call_args_list:
                self.assertEqual(call.args[0].value, 0x123456789)
                attr = call.args[1]
                ptr_type = ctypes.c_uint32 if attr == 34 else ctypes.c_int
                dwm_values[attr] = ctypes.cast(call.args[2], ctypes.POINTER(ptr_type)).contents.value
            self.assertEqual(
                dwm_values,
                {
                    33: 1,           # DWMWA_WINDOW_CORNER_PREFERENCE -> DWMWCP_DONOTROUND
                    34: 0xFFFFFFFE,  # DWMWA_BORDER_COLOR -> DWMWA_COLOR_NONE
                    2: 1,            # DWMWA_NCRENDERING_POLICY -> DWMNCRP_DISABLED
                },
            )

            self.assertEqual(gdi32.CreateRoundRectRgn.restype, wintypes.HRGN)
            self.assertEqual(gdi32.CreateRoundRectRgn.call_args.args, (0, 0, 461, 65, 64, 64))

            self.assertEqual(user32.SetWindowRgn.argtypes, (wintypes.HWND, wintypes.HRGN, wintypes.BOOL))
            rgn_args = user32.SetWindowRgn.call_args.args
            self.assertEqual(rgn_args[0].value, 0x123456789)
            self.assertEqual(rgn_args[1], fake_hrgn)
            self.assertIs(rgn_args[2], True)
            gdi32.DeleteObject.assert_not_called()

            # DPI-scaled 150% physical rect clipping: Bar mode uses phys_h capsule, Orb uses CreateEllipticRgn
            user32.GetDpiForWindow.return_value = 144
            rect_bounds["value"] = (100, 200, 910, 344)  # 810x144 physical (540x96 @ 150%)
            self.assertTrue(
                self.webview._pill_apply_rounded_region(native, width=540, height=96, mode="bar")
            )
            self.assertEqual(gdi32.CreateRoundRectRgn.call_args.args, (0, 0, 811, 145, 144, 144))

            rect_bounds["value"] = (100, 200, 274, 374)  # 174x174 physical (116x116 @ 150%)
            self.assertTrue(
                self.webview._pill_apply_rounded_region(native, width=116, height=116, mode="orb")
            )
            self.assertEqual(gdi32.CreateEllipticRgn.restype, wintypes.HRGN)
            self.assertEqual(gdi32.CreateEllipticRgn.call_args.args, (0, 0, 175, 175))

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

        self.assertIn("--pill-radius: 9999px;", pill_css)
        self.assertIn("border-radius: var(--pill-radius);", pill_css)
        self.assertIn("border-radius: 9999px;", pill_css)
        self.assertIn("background: transparent;", pill_css)
        self.assertIn("border-radius: 50%;", pill_css)
        self.assertNotIn("--pill-radius: 20px;", pill_css)
        self.assertNotIn("border-radius: 20px;", pill_css)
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


class PillMinimizedGhostTests(unittest.TestCase):
    """The pill must never be left as a captioned, minimized 199x34 tile (the light-blue oval)."""

    HWND = 0x4321

    @classmethod
    def setUpClass(cls):
        cls.webview = importlib.import_module("vega_webview")

    def setUp(self):
        saved = dict(self.webview.pill_state)
        self.addCleanup(lambda: (self.webview.pill_state.clear(), self.webview.pill_state.update(saved)))
        self.native = mock.MagicMock(_scale=1.25, WindowState="Normal", Visible=True)
        self.native.Handle.ToInt64.return_value = self.HWND
        self.user32 = mock.MagicMock()
        self.user32.IsWindow.return_value = True
        self.user32.IsIconic.return_value = False
        self.user32.GetWindowLongW.return_value = CLEAN_STYLE

    def live(self, **modules):
        """Run the Windows-only code paths against fakes, with no real window."""
        dlls = {"user32": self.user32, "gdi32": mock.MagicMock(), "dwmapi": mock.MagicMock()}
        self.gdi32 = dlls["gdi32"]
        stack = contextlib.ExitStack()
        for patch in (
            mock.patch.dict(sys.modules, modules),
            mock.patch.object(self.webview, "IS_WINDOWS", True),
            mock.patch.object(self.webview, "IS_HEADLESS", False),
            mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}),
            mock.patch("ctypes.WinDLL", side_effect=lambda name, **_kw: dlls[name], create=True),
        ):
            stack.enter_context(patch)
        return stack

    def set_rect(self, left, top, width, height):
        from ctypes import wintypes

        def fake(_handle, pointer):
            rect = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = left, top, left + width, top + height
            return 1
        self.user32.GetWindowRect.side_effect = fake

    def test_win32_strip_clears_caption_and_adds_toolwindow_with_framechanged(self):
        # a signed 32-bit style, as GetWindowLongW returns it: visible + every frame bit
        styles = {-16: 0x10CF0000, -20: 0x00040008}
        self.user32.GetWindowLongW.side_effect = lambda _handle, index: styles[index]
        self.assertTrue(self.webview._pill_strip_win32_frame(self.native, self.user32))

        written = {call.args[1]: call.args[2] & 0xFFFFFFFF
                   for call in self.user32.SetWindowLongW.call_args_list}
        self.assertEqual(written[-16], 0x90000000)  # WS_POPUP | WS_VISIBLE and no frame bits
        self.assertEqual(written[-20], 0x00000088)  # WS_EX_TOOLWINDOW, no WS_EX_APPWINDOW
        self.user32.SetWindowPos.assert_called_once()
        self.assertEqual(self.user32.SetWindowPos.call_args.args[2:], (0, 0, 0, 0, 0x37))
        self.assertTrue(self.user32.SetWindowPos.call_args.args[-1] & 0x0020)  # SWP_FRAMECHANGED

    def test_win32_strip_leaves_an_already_clean_window_alone(self):
        self.user32.GetWindowLongW.return_value = ctypes.c_long(CLEAN_STYLE).value  # negative
        self.assertFalse(self.webview._pill_strip_win32_frame(self.native, self.user32))
        self.user32.SetWindowLongW.assert_not_called()
        self.user32.SetWindowPos.assert_not_called()

    def test_region_is_refused_for_minimized_and_collapsed_windows(self):
        for iconic, state, size in ((True, "Normal", (145, 145)), (False, "Minimized", (145, 145)),
                                    (False, "Normal", (199, 34)), (False, "Normal", (40, 145))):
            with self.subTest(iconic=iconic, state=state, size=size), self.live():
                self.user32.IsIconic.return_value = iconic
                self.native.WindowState = state
                self.set_rect(0, 986, *size)
                self.assertFalse(self.webview._pill_apply_rounded_region(self.native, mode="orb"))
                self.user32.SetWindowRgn.assert_not_called()
                self.gdi32.CreateEllipticRgn.assert_not_called()

    def test_restore_uses_shownoactivate_and_rehides_a_hidden_pill(self):
        for visible, commands in ((True, [4]), (False, [4, 0])):
            with self.subTest(visible=visible):
                self.user32.ShowWindow.reset_mock()
                self.user32.IsIconic.return_value = True
                self.native.Visible = visible
                self.assertTrue(self.webview._pill_restore_if_minimized(self.native, self.user32))
                self.assertEqual([c.args[1] for c in self.user32.ShowWindow.call_args_list], commands)

    def test_minimize_is_undone_with_target_bounds_and_circle(self):
        area = mock.Mock(Left=0, Top=0, Right=1920, Bottom=1020)
        forms = mock.MagicMock()
        forms.Screen.FromPoint.return_value.WorkingArea = area
        modules = {"System": mock.Mock(Action=lambda callback: callback),
                   "System.Windows": mock.MagicMock(), "System.Windows.Forms": forms,
                   "System.Drawing": mock.MagicMock()}
        self.native.BeginInvoke.side_effect = lambda callback: callback()
        self.native.Resize = handlers = _FakeEvent()
        self.webview.pill_state.update({"mode": "orb", "position": (710, 692),
                                        "clip_hooked_native": None, "restoring": False})
        self.user32.IsIconic.return_value = True
        self.user32.ShowWindow.side_effect = lambda *_: setattr(self.user32.IsIconic, "return_value", False)

        def place(_handle, _after, x, y, width, height, _flags):
            self.set_rect(x, y, width, height)
            return 1
        self.user32.SetWindowPos.side_effect = place
        with self.live(**modules):
            self.webview._pill_attach_clip_hooks(self.native)
            handlers.fire()

        self.assertEqual(self.user32.SetWindowPos.call_args.args[2:6], (888, 865, 145, 145))
        self.assertEqual(self.gdi32.CreateEllipticRgn.call_args.args, (0, 0, 146, 146))
        self.user32.SetWindowRgn.assert_called_once()
        self.assertFalse(self.webview.pill_state["restoring"])

    @unittest.skipUnless(sys.platform == "win32", "uses the Win32 window enumeration callback")
    def test_main_window_search_never_picks_the_pill(self):
        pill, main = self.HWND, 0x9999
        self.webview.pill_state["hwnd"] = pill
        user32 = mock.MagicMock()
        user32.IsWindowVisible.return_value = True
        user32.IsIconic.return_value = False
        user32.GetWindowTextLengthW.return_value = 4
        user32.EnumWindows.side_effect = lambda each, _: any(not each(hwnd, 0) for hwnd in (pill, main))
        for action in (self.webview.minimize_main_window, self.webview.bring_window_to_front):
            with self.subTest(action=action.__name__), \
                 mock.patch.object(self.webview, "IS_WINDOWS", True), \
                 mock.patch.object(self.webview, "is_vega_app_window", return_value=True), \
                 mock.patch("ctypes.windll", mock.Mock(user32=user32), create=True):
                user32.ShowWindow.reset_mock()
                self.assertTrue(action())
                self.assertEqual({call.args[0] for call in user32.ShowWindow.call_args_list}, {main})


class _FakeEvent:
    """A .NET-style event: += adds a handler."""

    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        for handler in self.handlers:
            handler()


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
        self.webview.pill_state["web_loaded"].set()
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
                         "/api/pill/state", "/api/pill/mode", "/api/pill/quick",
                         "/api/pill/diagnostic", "/api/pill/drag", "/api/pill/reset_pos",
                         "/api/window/show_main"):
            self.assertIn(endpoint, _LOCK_ALLOWED_API, f"{endpoint} missing from the lock-screen allow-list")

    def test_mini_pill_handler_reports_backend_failure(self):
        js = read_web("app.js")
        handler = js[js.index('const miniPillBtn ='):js.index("// Quick Settings Popover Toggle")]
        self.assertIn('fetch("/api/pill/show"', handler)
        self.assertIn("!result.ok", handler)
        self.assertIn("console.error(\"Mini Pill failed to open:", handler)


class PillTwoStateOverlayTests(PillRouteTests):
    """Two-state companion orb <-> command bar sizing, anchoring, clipping, API, and assets."""

    def test_native_work_area_geometry_is_dpi_scaled_inside_bounds(self):
        native = mock.Mock(_scale=1.5)
        work_area = mock.Mock(Left=150, Top=75, Right=1350, Bottom=975)
        geometry = self.webview._pill_geometry_in_work_area(native, work_area, "orb")
        self.assertEqual(geometry, (442, 526, 116, 116))

    def test_two_state_dimensions_and_min_size_contract(self):
        self.assertEqual((self.webview.PILL_ORB_W, self.webview.PILL_ORB_H), (116, 116))
        self.assertEqual((self.webview.PILL_BAR_W, self.webview.PILL_BAR_H), (540, 96))
        self.assertEqual((self.webview.PILL_DEFAULT_W, self.webview.PILL_DEFAULT_H), (116, 116))
        self.assertEqual(self.webview.PILL_BAR_CORNER_RADIUS, 48)
        self.assertEqual(self.webview.PILL_BAR_CORNER_RADIUS, self.webview.PILL_BAR_H // 2)
        self.assertEqual(self.webview.PILL_CORNER_RADIUS, 48)
        self.assertEqual(self.webview.PILL_ORB_CORNER_RADIUS, 58)

        import webview
        fake_window = mock.MagicMock()
        fake_window.native = None
        sentinel = object()
        prior = webview.settings.get("DRAG_REGION_DIRECT_TARGET_ONLY", sentinel)
        try:
            with mock.patch.object(self.webview, "pill_supported", return_value=True), \
                 mock.patch.object(self.webview, "IS_WINDOWS", False), \
                 mock.patch.object(self.webview, "pill_geometry", return_value=(100, 200, 116, 116)), \
                 mock.patch.object(webview, "create_window", return_value=fake_window) as create_window:
                self.assertTrue(self.webview.create_pill_window())
                _, kwargs = create_window.call_args
                self.assertEqual(kwargs["min_size"], (116, 96))
                self.assertEqual((kwargs["width"], kwargs["height"]), (116, 116))
                self.assertFalse(kwargs["shadow"])
        finally:
            if prior is sentinel:
                webview.settings.pop("DRAG_REGION_DIRECT_TARGET_ONLY", None)
            else:
                webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = prior

    def test_anchored_geometry_centers_and_clamps_inside_work_area(self):
        area = (0, 0, 1920, 1032)
        # Middle orb -> bar centers horizontally and vertically
        x, y, w, h = self.webview.pill_anchored_geometry(
            (900, 800), "orb", "bar", screen_w=1920, screen_h=1080, work_area=area,
        )
        self.assertEqual((w, h), (540, 96))
        self.assertEqual((x, y), (688, 810))

        # Left edge orb -> bar clamps to left edge
        x_l, y_l, w_l, h_l = self.webview.pill_anchored_geometry(
            (10, 500), "orb", "bar", screen_w=1920, screen_h=1080, work_area=area,
        )
        self.assertEqual((x_l, y_l, w_l, h_l), (0, 510, 540, 96))

        # Right edge orb -> bar clamps to right edge
        x_r, y_r, w_r, h_r = self.webview.pill_anchored_geometry(
            (1800, 500), "orb", "bar", screen_w=1920, screen_h=1080, work_area=area,
        )
        self.assertEqual((x_r, y_r, w_r, h_r), (1380, 510, 540, 96))

        # Undragged bar -> orb restores original orb_anchor
        x_back, y_back, w_back, h_back = self.webview.pill_anchored_geometry(
            (1380, 510), "bar", "orb", screen_w=1920, screen_h=1080, work_area=area,
            orb_anchor=(1800, 500),
        )
        self.assertEqual((x_back, y_back, w_back, h_back), (1800, 500, 116, 116))

        # Dragged bar (orb_anchor cleared) -> orb centers on new bar location
        x_drag, y_drag, w_drag, h_drag = self.webview.pill_anchored_geometry(
            (400, 300), "bar", "orb", screen_w=1920, screen_h=1080, work_area=area,
            orb_anchor=None,
        )
        self.assertEqual((x_drag, y_drag, w_drag, h_drag), (612, 290, 116, 116))

        # DPI-scaled offset work area clamping
        offset_area = (40, 20, 1280, 720)
        x_o, y_o, w_o, h_o = self.webview.pill_anchored_geometry(
            (1180, 620), "orb", "bar", screen_w=1280, screen_h=720, work_area=offset_area,
        )
        self.assertGreaterEqual(x_o, offset_area[0])
        self.assertGreaterEqual(y_o, offset_area[1])
        self.assertLessEqual(x_o + w_o, offset_area[2])
        self.assertLessEqual(y_o + h_o, offset_area[3])

    def test_orb_mode_applies_circular_gdi_region(self):
        from ctypes import wintypes

        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 0x123456789
        native._scale = 1.0
        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        user32.GetDpiForWindow.return_value = 96
        user32.IsIconic.return_value = False
        user32.GetWindowLongW.return_value = CLEAN_STYLE

        def _fake_rect(_handle, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 100, 200, 216, 316
            return 1

        user32.GetWindowRect.side_effect = _fake_rect
        user32.SetWindowRgn.return_value = 1
        dwmapi = mock.MagicMock()
        dwmapi.DwmSetWindowAttribute.return_value = 0
        gdi32 = mock.MagicMock()
        gdi32.CreateEllipticRgn.return_value = 0xBEEF

        def _fake_windll(name, use_last_error=False):
            return {"user32": user32, "dwmapi": dwmapi, "gdi32": gdi32}[name]

        with mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}), \
             mock.patch("ctypes.WinDLL", side_effect=_fake_windll, create=True):
            applied = self.webview._pill_apply_rounded_region(native, width=116, height=116, mode="orb")

        self.assertTrue(applied)
        self.assertEqual(gdi32.CreateEllipticRgn.restype, wintypes.HRGN)
        self.assertEqual(gdi32.CreateEllipticRgn.call_args.args, (0, 0, 117, 117))
        gdi32.CreateRoundRectRgn.assert_not_called()
        dwm_values = {}
        for call in dwmapi.DwmSetWindowAttribute.call_args_list:
            attr = call.args[1]
            ptr_type = ctypes.c_uint32 if attr == 34 else ctypes.c_int
            dwm_values[attr] = ctypes.cast(call.args[2], ctypes.POINTER(ptr_type)).contents.value
        self.assertEqual(dwm_values, {33: 1, 34: 0xFFFFFFFE, 2: 1})

    def test_pill_mode_endpoint_validates_and_is_ci_safe(self):
        self.webview.pill_state["mode"] = "orb"
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}):
            status, _headers, body = self.call(
                "/api/pill/mode", method="POST", body_bytes=b'{"mode": "bar"}',
            )
            data = json.loads(body.decode("utf-8"))
            self.assertTrue(status.startswith("200"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["mode"], "bar")
            self.assertEqual((data["width"], data["height"]), (540, 96))
            self.assertTrue(data["ci_mode"])

            status_bad, _headers, body_bad = self.call(
                "/api/pill/mode", method="POST", body_bytes=b'{"mode": "huge"}',
            )
            self.assertTrue(status_bad.startswith("200"))
            self.assertFalse(json.loads(body_bad.decode("utf-8"))["ok"])

            status_st, _headers, body_st = self.call("/api/pill/state")
            state = json.loads(body_st.decode("utf-8"))
            self.assertTrue(status_st.startswith("200"))
            self.assertEqual(state["mode"], "bar")
            self.assertEqual((state["orb_width"], state["orb_height"]), (116, 116))
            self.assertEqual((state["bar_width"], state["bar_height"]), (540, 96))

    def test_pill_mode_resizes_visible_window_and_reasserts_topmost(self):
        window = mock.MagicMock()
        self.webview.pill_state.update({
            "window": window, "visible": True, "mode": "orb",
            "position": (900, 800), "orb_anchor": None,
        })
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "IS_WINDOWS", False), \
             mock.patch.object(self.webview, "pill_anchored_geometry",
                               return_value=(688, 810, 540, 96)), \
             mock.patch.object(self.webview, "_pill_resize_native") as resize_fn, \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as topmost_fn:
            status, _headers, body = self.call(
                "/api/pill/mode", method="POST", body_bytes=b'{"mode": "bar", "animate": false}',
            )
        self.assertTrue(status.startswith("200"))
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(self.webview.pill_state["mode"], "bar")
        self.assertEqual(self.webview.pill_state["orb_anchor"], (900, 800))
        resize_fn.assert_called_once()
        self.assertEqual(resize_fn.call_args.args[1], (688, 810, 540, 96))
        topmost_fn.assert_called_once_with(window)

        # Collapse back to orb restores anchored 116x116 geometry
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "IS_WINDOWS", False), \
             mock.patch.object(self.webview, "pill_anchored_geometry",
                               return_value=(900, 800, 116, 116)), \
             mock.patch.object(self.webview, "_pill_resize_native") as resize_back, \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as topmost_back:
            status_back, _headers, body_back = self.call(
                "/api/pill/mode", method="POST", body_bytes=b'{"mode": "orb", "animate": false}',
            )
        self.assertTrue(status_back.startswith("200"))
        self.assertTrue(json.loads(body_back.decode("utf-8"))["ok"])
        self.assertEqual(self.webview.pill_state["mode"], "orb")
        resize_back.assert_called_once()
        self.assertEqual(resize_back.call_args.args[1], (900, 800, 116, 116))
        self.assertEqual(resize_back.call_args.kwargs["mode"], "orb")
        topmost_back.assert_called_once_with(window)

    def test_resize_native_shrinks_bar_to_orb_on_ui_thread_with_framechanged_and_circle(self):
        from ctypes import wintypes

        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 0x123456789
        native._scale = 1.0
        native.InvokeRequired = True
        native.Invoke.side_effect = lambda action: action()
        window = mock.MagicMock()
        window.native = native
        self.webview.pill_state["visible"] = True

        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        user32.GetDpiForWindow.return_value = 96
        user32.IsIconic.return_value = False
        user32.GetWindowLongW.return_value = CLEAN_STYLE

        def _fake_rect(_handle, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 900, 800, 1016, 916
            return 1

        user32.GetWindowRect.side_effect = _fake_rect
        user32.SetWindowPos.return_value = 1
        user32.SetWindowRgn.return_value = 1
        dwmapi = mock.MagicMock()
        dwmapi.DwmSetWindowAttribute.return_value = 0
        gdi32 = mock.MagicMock()
        gdi32.CreateEllipticRgn.return_value = 0xCAFE
        system_module = mock.Mock(Action=lambda callback: callback)

        def _fake_windll(name, use_last_error=False):
            return {"user32": user32, "dwmapi": dwmapi, "gdi32": gdi32}[name]

        with mock.patch.dict(sys.modules, {"System": system_module}), \
             mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}), \
             mock.patch("ctypes.WinDLL", side_effect=_fake_windll, create=True):
            self.webview._pill_resize_native(window, (900, 800, 116, 116), mode="orb", animate=False)

        self.assertGreaterEqual(native.Invoke.call_count, 2)
        pos_args = user32.SetWindowPos.call_args.args
        self.assertEqual(pos_args[2:6], (900, 800, 116, 116))
        self.assertTrue(pos_args[6] & 0x0020)  # SWP_FRAMECHANGED
        self.assertEqual(gdi32.CreateEllipticRgn.call_args.args, (0, 0, 117, 117))
        gdi32.CreateRoundRectRgn.assert_not_called()
        self.assertGreaterEqual(dwmapi.DwmSetWindowAttribute.call_count, 3)
        native.PerformLayout.assert_called_once_with()
        native.Invalidate.assert_called_once_with(True)
        native.Update.assert_called_once_with()

    def test_pill_show_defaults_to_orb_and_hotkey_expands_visible_orb(self):
        window = mock.MagicMock()
        self.webview.pill_state.update({"window": window, "visible": False, "mode": "bar"})
        self.webview.pill_state["gui_ready"].set()
        with mock.patch.object(self.webview, "pill_show", return_value=True), \
             mock.patch.object(self.webview, "_pill_reassert_topmost"), \
             mock.patch.object(self.webview, "minimize_main_window"), \
             mock.patch.object(self.webview, "_log_pill_diagnostics"):
            status, _headers, body = self.call(
                "/api/pill/show", method="POST", body_bytes=b'{"collapse_main": false}',
            )
        self.assertTrue(status.startswith("200"))
        self.assertEqual(json.loads(body.decode("utf-8"))["mode"], "orb")
        self.assertEqual(self.webview.pill_state["mode"], "orb")

        # Explicit mode="bar" opens in Bar Mode
        with mock.patch.object(self.webview, "pill_show", return_value=True), \
             mock.patch.object(self.webview, "_pill_reassert_topmost"), \
             mock.patch.object(self.webview, "minimize_main_window"), \
             mock.patch.object(self.webview, "_log_pill_diagnostics"):
            status_bar, _headers, body_bar = self.call(
                "/api/pill/show", method="POST",
                body_bytes=b'{"mode": "bar", "collapse_main": false}',
            )
        self.assertTrue(status_bar.startswith("200"))
        self.assertEqual(json.loads(body_bar.decode("utf-8"))["mode"], "bar")
        self.assertEqual(self.webview.pill_state["mode"], "bar")

        # Visible orb expanded by Ctrl+Alt+K
        self.webview.pill_state.update({"window": window, "visible": True, "mode": "orb"})
        with mock.patch.object(self.webview, "pill_supported", return_value=True), \
             mock.patch.object(self.webview, "pill_set_mode") as set_mode_fn, \
             mock.patch.object(self.webview, "_pill_focus_native") as focus_fn, \
             mock.patch.object(self.webview, "_pill_reassert_topmost") as topmost_fn, \
             mock.patch.object(self.webview, "broadcast_event") as broadcast_fn:
            ok = self.webview.hotkey_pill_focus()
        self.assertTrue(ok)
        set_mode_fn.assert_called_once_with("bar", focus=False, animate=True, broadcast=False)
        focus_fn.assert_called_once_with(window)
        topmost_fn.assert_called_once_with(window)
        broadcast_fn.assert_called_once_with("pill_focus", {"focus_input": True})

    def test_frontend_two_state_companion_contracts(self):
        html = read_web("pill.html")
        css = read_web("pill.css")
        js = read_web("pill.js")

        for token in (
            'data-mode="orb"',
            'id="pill-collapse-btn"',
            'id="pill-context-menu"',
            'popover="auto"',
            'companion-tilt-group',
            'companion-eyes-glance',
            'companion-eyes-look',
            'companion-brows',
            'companion-brow',
            'companion-eyes-happy',
            'viewBox="0 0 64 64"',
        ):
            self.assertIn(token, html, f"pill.html missing {token}")
        # 3-bar micro-waveform inside .orb-bars
        orb_bars = re.search(r'<span class="orb-bars"[^>]*>(.*?)</span>', html).group(1)
        self.assertEqual(orb_bars.count("<i></i>"), 3)

        for token in (
            "180ms",
            "cubic-bezier(0.2, 0, 0, 1)",
            'data-mode="orb"',
            'data-mode="bar"',
            "companion-glance",
            "companion-done-nod",
            "companion-brow-left",
            "companion-brow-right",
            "--eye-x",
            "--drag-tilt",
            "84px",
            "60px",
        ):
            self.assertIn(token, css, f"pill.css missing {token}")

        for token in (
            "DRAG_THRESHOLD_PX = 5",
            "AUTO_COLLAPSE_MS = 10000",
            '"/api/pill/mode"',
            "expandToBar",
            "collapseToOrb",
            "openContextMenu",
            "--eye-x",
            "--drag-tilt",
            "is-dragging",
            'if (mode !== "bar") return;',
        ):
            self.assertIn(token, js, f"pill.js missing {token}")

        can_auto_collapse = js.split("function canAutoCollapse()", 1)[1].split("}", 1)[0]
        self.assertNotIn("document.activeElement !== commandInput", can_auto_collapse)

    def test_rounded_region_quiet_skips_dwm_strip_and_leaves_browser_region_untouched(self):
        from ctypes import wintypes
        from types import ModuleType

        none_style = object()
        form_border_style = mock.MagicMock()
        setattr(form_border_style, "None", none_style)
        forms_mod = ModuleType("System.Windows.Forms")
        forms_mod.FormBorderStyle = form_border_style
        windows_mod = ModuleType("System.Windows")
        windows_mod.Forms = forms_mod
        system_mod = ModuleType("System")
        system_mod.Windows = windows_mod
        native = mock.MagicMock()
        native.Handle.ToInt64.return_value = 0x123456789
        native._scale = 1.0
        native.FormBorderStyle = none_style
        browser = mock.MagicMock()
        browser.Region = None
        native.webview = browser

        user32 = mock.MagicMock()
        user32.IsWindow.return_value = True
        user32.GetDpiForWindow.return_value = 96
        user32.IsIconic.return_value = False
        user32.GetWindowLongW.return_value = CLEAN_STYLE

        def _fake_rect(_handle, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 100, 200, 640, 296
            return 1

        user32.GetWindowRect.side_effect = _fake_rect
        user32.SetWindowRgn.return_value = 1
        dwmapi = mock.MagicMock()
        gdi32 = mock.MagicMock()
        gdi32.CreateRoundRectRgn.return_value = 0xABCD

        def _fake_windll(name, use_last_error=False):
            return {"user32": user32, "dwmapi": dwmapi, "gdi32": gdi32}[name]

        with mock.patch.dict(
            sys.modules,
            {
                "System": system_mod,
                "System.Windows": windows_mod,
                "System.Windows.Forms": forms_mod,
            },
        ), \
             mock.patch.object(self.webview, "IS_WINDOWS", True), \
             mock.patch.object(self.webview, "IS_HEADLESS", False), \
             mock.patch.dict(os.environ, {"VEGA_CI_MODE": ""}), \
             mock.patch("ctypes.WinDLL", side_effect=_fake_windll, create=True):
            applied = self.webview._pill_apply_rounded_region(
                native, width=540, height=96, mode="bar", quiet=True,
            )

            self.assertTrue(applied)
            dwmapi.DwmSetWindowAttribute.assert_not_called()
            user32.SetWindowRgn.assert_called_once()
            self.assertIsNone(browser.Region)

    def test_resize_native_uses_eased_quiet_steps_and_respects_snap_conditions(self):
        from ctypes import wintypes
        from types import ModuleType

        def run_resize(animate, ci_mode):
            none_style = object()
            form_border_style = mock.MagicMock()
            setattr(form_border_style, "None", none_style)
            forms_mod = ModuleType("System.Windows.Forms")
            forms_mod.FormBorderStyle = form_border_style
            windows_mod = ModuleType("System.Windows")
            windows_mod.Forms = forms_mod
            system_mod = ModuleType("System")
            system_mod.Windows = windows_mod
            system_mod.Action = lambda callback: callback

            native = mock.MagicMock()
            native.Handle.ToInt64.return_value = 0x123456789
            native._scale = 1.0
            native.InvokeRequired = True
            native.Invoke.side_effect = lambda action: action()
            native.FormBorderStyle = none_style
            browser = mock.MagicMock()
            browser.Region = None
            native.webview = browser
            window = mock.MagicMock()
            window.native = native
            self.webview.pill_state["visible"] = True

            current_rect = {"left": 688, "top": 810, "right": 804, "bottom": 926}
            user32 = mock.MagicMock()
            user32.IsWindow.return_value = True
            user32.GetDpiForWindow.return_value = 96
            user32.IsIconic.return_value = False
            user32.GetWindowLongW.return_value = CLEAN_STYLE

            def _fake_rect(_handle, rect_ptr):
                rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
                rect.left = current_rect["left"]
                rect.top = current_rect["top"]
                rect.right = current_rect["right"]
                rect.bottom = current_rect["bottom"]
                return 1

            def _fake_set_window_pos(_handle, _insert_after, left, top, width, height, _flags):
                current_rect.update({
                    "left": left, "top": top,
                    "right": left + width, "bottom": top + height,
                })
                return 1

            user32.GetWindowRect.side_effect = _fake_rect
            user32.SetWindowPos.side_effect = _fake_set_window_pos
            user32.SetWindowRgn.return_value = 1
            dwmapi = mock.MagicMock()
            gdi32 = mock.MagicMock()
            gdi32.CreateRoundRectRgn.return_value = 0xBEEF

            def _fake_windll(name, use_last_error=False):
                return {"user32": user32, "dwmapi": dwmapi, "gdi32": gdi32}[name]

            env = {"VEGA_CI_MODE": ci_mode} if ci_mode is not None else {}
            with mock.patch.dict(sys.modules, {
                "System": system_mod,
                "System.Windows": windows_mod,
                "System.Windows.Forms": forms_mod,
            }), \
                 mock.patch.object(self.webview, "IS_WINDOWS", True), \
                 mock.patch.object(self.webview, "IS_HEADLESS", False), \
                 mock.patch.dict(os.environ, env), \
                 mock.patch("ctypes.WinDLL", side_effect=_fake_windll, create=True), \
                 mock.patch.object(
                     self.webview, "_pill_apply_rounded_region",
                     wraps=self.webview._pill_apply_rounded_region,
                 ) as region_fn, \
                 mock.patch.object(self.webview.time, "sleep") as sleep:
                if ci_mode is None:
                    os.environ.pop("VEGA_CI_MODE", None)
                self.webview._pill_resize_native(
                    window, (688, 810, 540, 96), mode="bar", animate=animate,
                )
            return user32, dwmapi, browser, region_fn, sleep

        user32, dwmapi, browser, region_fn, sleep = run_resize(True, None)
        position_calls = user32.SetWindowPos.call_args_list
        self.assertEqual(len(position_calls), 11)
        first_geometry = position_calls[0].args[2:6]
        first_eased = 1.0 - (1.0 - 0.1) ** 3
        self.assertEqual(first_geometry, (
            688, 810,
            round(116 + (540 - 116) * first_eased),
            round(116 + (96 - 116) * first_eased),
        ))
        self.assertEqual(position_calls[-1].args[2:6], (688, 810, 540, 96))
        self.assertTrue(all((call.args[6] & 0x0020) == 0 for call in position_calls[:-1]))
        self.assertNotEqual(position_calls[-1].args[6] & 0x0020, 0)
        self.assertEqual(sleep.call_count, 10)
        self.assertTrue(all(call.args == (0.013,) for call in sleep.call_args_list))
        self.assertEqual(len(region_fn.call_args_list), 11)
        self.assertTrue(all(call.kwargs.get("quiet") is True for call in region_fn.call_args_list))
        self.assertTrue(all(call.kwargs.get("mode") == "bar" for call in region_fn.call_args_list))
        dwmapi.DwmSetWindowAttribute.assert_not_called()
        self.assertIsNone(browser.Region)

        for animate, ci_mode in ((False, None), (True, "1")):
            with self.subTest(animate=animate, ci_mode=ci_mode):
                user32, _dwmapi, _browser, _region_fn, sleep = run_resize(animate, ci_mode)
                self.assertEqual(user32.SetWindowPos.call_count, 1)
                self.assertEqual(user32.SetWindowPos.call_args.args[2:6], (688, 810, 540, 96))
                sleep.assert_not_called()

    def test_pill_polish_icons_no_tooltip_and_cache_bust(self):
        html = read_web("pill.html")
        pill_tag = re.search(r'<main\b[^>]*id="pill"[^>]*>', html).group(0)
        orb_tag = re.search(r'<div\b[^>]*id="pill-orb"[^>]*>', html).group(0)
        self.assertNotIn("title=", pill_tag)
        self.assertNotIn("title=", orb_tag)
        self.assertNotIn("Click to expand", html)

        collapse_block = re.search(
            r'<button\b[^>]*id="pill-collapse-btn"[^>]*>.*?</button>', html, re.DOTALL
        ).group(0)
        self.assertIn('<line x1="5" y1="12" x2="19" y2="12"></line>', collapse_block)

        expand_block = re.search(
            r'<button\b[^>]*id="pill-expand-btn"[^>]*>.*?</button>', html, re.DOTALL
        ).group(0)
        self.assertIn(
            '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>',
            expand_block,
        )
        self.assertIn('<polyline points="15 3 21 3 21 9"></polyline>', expand_block)
        self.assertIn('<line x1="10" y1="14" x2="21" y2="3"></line>', expand_block)

        self.assertIn('/pill.css?v=2026-12-22-v30', html)
        self.assertIn('/pill.js?v=2026-12-22-v31', html)
        css = read_web("pill.css")
        self.assertIn('.pill[data-mode="bar"].is-closing .pill-center', css)
        self.assertNotIn('.pill[data-mode="bar"].is-opening::before', css)
        for selector in ('.pill[data-mode="bar"]::before', '.pill[data-mode="orb"]::before'):
            rim = re.search(re.escape(selector) + r'\s*\{([^}]+)\}', css).group(1)
            self.assertIn('inset: 1px;', rim)
            self.assertIn('padding: 1.5px;', rim)
            self.assertIn('linear-gradient(145deg, rgba(255, 232, 214, 0.92)', rim)
            self.assertIn('-webkit-mask-composite: xor;', rim)
            self.assertIn('mask-composite: exclude;', rim)
            self.assertIn('pointer-events: none;', rim)
        self.assertIn('border-radius: 50%;', css.split('.pill[data-mode="orb"]::before', 1)[1].split('}', 1)[0])


if __name__ == "__main__":
    unittest.main()

"""Deterministic unit tests for Vega's bilingual Tenglish & Telugu pipeline.

Everything is mocked (zero live network, microphone, audio device, or shell).
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import vega_context  # noqa: E402
import vega_control  # noqa: E402
import vega_core  # noqa: E402
import vega_voice  # noqa: E402
from voice import friend_voice  # noqa: E402


class LanguageDetectionTests(unittest.TestCase):
    def test_detects_english_tenglish_and_telugu_script(self):
        for phrase in ("Open VS Code", "play a Telugu song", "Explain Kubernetes", "What is Docker?"):
            self.assertEqual(friend_voice.detect_conversation_language(phrase), "english", phrase)

        for phrase in ("ela unnav vega", "volume 60 pettu", "oka doubt undi", "song pause chey", "bore koduthundi"):
            self.assertEqual(friend_voice.detect_conversation_language(phrase), "tenglish", phrase)

        for phrase in ("ఏం చేస్తున్నావ్", "వాల్యూమ్ పెంచు", "స్క్రీన్ లో ఏం ఉంది", "పాట ఆపు"):
            self.assertEqual(friend_voice.detect_conversation_language(phrase), "telugu_script", phrase)


class SttAndTeluguNormalizationTests(unittest.TestCase):
    def test_telugu_unicode_preserved_and_silence_artifacts_dropped(self):
        for valid_te in ("ఏం చేస్తున్నావ్", "వాల్యూమ్ పెంచు", "చెప్పు", "పాట ఆపు"):
            self.assertFalse(friend_voice.is_silence_hallucination(valid_te), valid_te)
            self.assertEqual(vega_voice.drop_filler(valid_te), valid_te, valid_te)

        for noise in ("Thank you.", "Subtitles by the Amara.org community", "హలో హలో హలో హలో", "नमस्ते दोस्त", "안녕하세요"):
            self.assertTrue(friend_voice.is_silence_hallucination(noise), noise)

    def test_telugu_script_commands_normalize_deterministically(self):
        cases = (
            ("వాల్యూమ్ పెంచు", "volume up"),
            ("వాల్యూమ్ తగ్గించు", "volume down"),
            ("పాట ఆపు", "song pause chey"),
            ("సాంగ్ పాజ్ చెయ్", "song pause chey"),
            ("ఏం సాంగ్ ఇది", "em song idhi"),
            ("స్క్రీన్ లో ఏం ఉంది", "screen lo em undi"),
        )
        for raw, expected in cases:
            self.assertEqual(friend_voice.normalize_telugu_script_command(raw), expected, raw)

        # Casual Telugu chat must stay untouched
        self.assertEqual(friend_voice.normalize_telugu_script_command("ఏం చేస్తున్నావ్"), "ఏం చేస్తున్నావ్")

        # Awareness and tenglish routers pick up Telugu-script commands cleanly
        self.assertEqual(vega_context.classify_awareness_intent("సాంగ్ పాజ్ చెయ్"), "media_play_pause")
        self.assertEqual(vega_context.classify_awareness_intent("పాట ఆపు"), "media_play_pause")
        self.assertEqual(vega_context.classify_awareness_intent("ఏం సాంగ్ ఇది"), "now_playing")
        self.assertEqual(vega_context.classify_awareness_intent("స్క్రీన్ లో ఏం ఉంది"), "screen_ask")
        self.assertEqual(vega_control.tenglish_to_command("వాల్యూమ్ పెంచు"), "volume up")
        self.assertEqual(vega_control.tenglish_to_command("వాల్యూమ్ తగ్గించు"), "volume down")

    def test_groq_stt_prefers_v3_for_telugu_and_keeps_telugu_unicode_without_english_retry(self):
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
                return FakeResp({"text": "ఏం చేస్తున్నావ్", "language": "hindi"})

        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "0", "GROQ_API_KEY": "gsk_test"}, clear=False), \
             mock.patch.object(friend_voice, "_audio_quality", return_value=(1.2, 0.05)), \
             mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "online")), \
             mock.patch("httpx.Client", FakeClient):
            res_auto = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm", language="auto")
            self.assertTrue(res_auto["ok"])
            self.assertEqual(res_auto["text"], "ఏం చేస్తున్నావ్")
            self.assertEqual(len(requests), 1, "Telugu Unicode must not trigger English retry")
            self.assertNotIn("language", requests[0])
            self.assertIn("ela unnav", requests[0]["prompt"])
            self.assertIn("screen lo em undi", requests[0]["prompt"])

            requests.clear()
            res_te = friend_voice.transcribe_audio_groq(b"x" * 1200, filename="voice.webm", language="te")
            self.assertTrue(res_te["ok"])
            self.assertEqual(res_te["model"], "whisper-large-v3")
            self.assertEqual(requests[0]["language"], "te")


class CasualTenglishChatAndReceiptsTests(unittest.TestCase):
    def _make_vega(self):
        with mock.patch.object(vega_core.Vega, "load_contacts", return_value={}):
            return vega_core.Vega()

    def test_casual_tenglish_routes_to_chat_without_command_hijack(self):
        vega = self._make_vega()
        casual_phrases = (
            "ela unnav?",
            "em chestunnav?",
            "bore koduthundi",
            "oka doubt undi",
            "naku oka idea cheppu",
            "dinner ayinda?",
        )
        for phrase in casual_phrases:
            with self.subTest(phrase=phrase):
                with mock.patch.object(vega, "understand", side_effect=AssertionError("must not hijack as command")), \
                     mock.patch.object(vega, "chat", return_value={"text": "Cheppu, em help kavali?", "kind": "chat"}) as chat_fn:
                    out = vega.handle(phrase, source="laptop")
                chat_fn.assert_called_once()
                self.assertNotIn("can't do that yet", out["text"].lower())

    def test_language_mirroring_and_no_rhcsa_leakage(self):
        vega = self._make_vega()
        with mock.patch.object(vega, "facts", return_value=["Preparing for RHCSA exam", "Likes music"]), \
             mock.patch.object(vega_core, "read_personal_json", return_value={"about": "RHCSA student"}):
            vega._last_user_prompt = "ela unnav? oka doubt undi"
            vega._last_raw = "ela unnav? oka doubt undi"
            te_prompt = vega.personality()
            te_notes = vega.context_notes("laptop")
            self.assertIn("[LANGUAGE MIRRORING — TENGLISH]", te_prompt)
            self.assertIn("[LANGUAGE MIRRORING — TENGLISH]", te_notes)
            self.assertNotIn("RHCSA", te_prompt)
            self.assertNotIn("RHCSA", te_notes)

            vega._last_user_prompt = "ఏం చేస్తున్నావ్"
            vega._last_raw = "ఏం చేస్తున్నావ్"
            telugu_prompt = vega.personality()
            self.assertIn("[LANGUAGE MIRRORING — TELUGU]", telugu_prompt)
            self.assertNotIn("RHCSA", telugu_prompt)

    def test_tenglish_receipts_friendly_while_english_stays_crisp(self):
        vega = self._make_vega()
        with mock.patch.object(vega_control, "IS_WINDOWS", True), \
             mock.patch.object(vega_control, "set_system_volume", return_value=(True, True, "ok")), \
             mock.patch.object(vega_control, "send_media_key", return_value=True):
            vol_te = vega.handle("volume 60 pettu", source="laptop")
            vol_en = vega.handle("set volume to 60", source="laptop")
            pause_te = vega.handle("song pause chey", source="laptop")
            pause_en = vega.handle("pause song", source="laptop")
        self.assertEqual(vol_te["text"], "Done, volume 60% ki pettesa.")
        self.assertEqual(vol_en["text"], "System volume is set to 60%.")
        self.assertEqual(pause_te["text"], "Done, song pause chesa.")
        self.assertEqual(pause_en["text"], "Toggled play or pause.")


class DualVoiceTtsAndPhoneticTests(unittest.TestCase):
    def test_dual_voice_router_and_english_only_mode(self):
        v_en, t_en, l_en = friend_voice.resolve_tts_voice_and_text(
            "Opening VS Code now.", voice_name="en-IN-NeerjaNeural", language_mode="auto",
        )
        self.assertEqual(v_en, "en-IN-NeerjaNeural")
        self.assertEqual(t_en, "Opening VS Code now.")
        self.assertEqual(l_en, "en-IN")

        v_te, t_te, l_te = friend_voice.resolve_tts_voice_and_text(
            "ఏం చేస్తున్నావ్", voice_name="en-IN-NeerjaNeural", language_mode="auto",
        )
        self.assertEqual(v_te, "te-IN-ShrutiNeural")
        self.assertEqual(t_te, "ఏం చేస్తున్నావ్")
        self.assertEqual(l_te, "te-IN")

        v_teng, t_teng, l_teng = friend_voice.resolve_tts_voice_and_text(
            "Cheppu, VS Code lo Docker volume ela pettesa?",
            voice_name="en-IN-NeerjaNeural",
            language_mode="auto",
        )
        self.assertEqual(v_teng, "te-IN-ShrutiNeural")
        self.assertEqual(l_teng, "te-IN")
        self.assertIn("చెప్పు", t_teng)
        self.assertIn("ఎలా", t_teng)
        self.assertIn("పెట్టేశా", t_teng)
        # Tech terms stay untouched in Latin script
        for term in ("VS Code", "Docker", "volume"):
            self.assertIn(term, t_teng)

        # English Only mode keeps Romanized Tenglish on Neerja
        v_en_only, t_en_only, _ = friend_voice.resolve_tts_voice_and_text(
            "Cheppu, em help kavali?", voice_name="en-IN-NeerjaNeural", language_mode="english",
        )
        self.assertEqual(v_en_only, "en-IN-NeerjaNeural")
        self.assertEqual(t_en_only, "Cheppu, em help kavali?")

    def test_synthesize_speech_preserves_display_text_and_converts_spoken_text(self):
        chat_text = "Sare, Gmail & Python setup ayipoyindi. Cheppu, next em kavali?"
        with mock.patch.dict(os.environ, {"VEGA_CI_MODE": "1"}, clear=False):
            res = friend_voice.synthesize_speech(chat_text, language_mode="auto")
        self.assertTrue(res["ok"])
        self.assertEqual(res["voice"], "te-IN-ShrutiNeural")
        self.assertEqual(res["text"], chat_text)
        self.assertIn("సరే", res["spoken_text"])
        self.assertIn("అయిపోయింది", res["spoken_text"])
        self.assertIn("చెప్పు", res["spoken_text"])
        self.assertIn("కావాలి", res["spoken_text"])
        self.assertIn("Gmail", res["spoken_text"])
        self.assertIn("Python", res["spoken_text"])

    def test_mouth_auto_routes_tenglish_to_shruti_without_sapi(self):
        mouth = vega_voice.Mouth()
        mouth.use_local_sapi = False
        mouth.language_mode = "auto"
        mouth.telugu = False
        with mock.patch.object(vega_voice, "IS_WINDOWS", True), \
             mock.patch.object(mouth, "_edge_to_wav", return_value=("fake.wav", 0.5)) as edge, \
             mock.patch.object(mouth, "_play"), \
             mock.patch.object(mouth, "_speak_windows") as sapi:
            mouth.speak_item("Cheppu, em help kavali?", lang=None)
        sapi.assert_not_called()
        spoken_arg, voice_arg = edge.call_args.args
        self.assertEqual(voice_arg, "te-IN-ShrutiNeural")
        self.assertIn("చెప్పు", spoken_arg)
        self.assertIn("కావాలి", spoken_arg)


if __name__ == "__main__":
    unittest.main()

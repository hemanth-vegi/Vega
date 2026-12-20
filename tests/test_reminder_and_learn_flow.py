"""Unit tests for natural reminder phrase routing, missing-label follow-up,
and 'Want me to learn it?' pending-state confirmation flow.
"""

import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest.mock import patch

import vega_core
from vega_control import is_system_command
from vega_core import Vega


class _FakeDatetime(datetime):
    """Frozen datetime class returning 2026-12-20 10:00:00 AM for deterministic tests."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 20, 10, 0, 0)


class TestReminderAndLearnFlow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name

        def _fake_here(*parts):
            return os.path.join(self.tmpdir, *parts)

        self._here_patch = patch.object(vega_core, "here", side_effect=_fake_here)
        self._dt_patch = patch.object(vega_core, "datetime", _FakeDatetime)
        self._here_patch.start()
        self._dt_patch.start()

        self.vega = Vega()
        # Keep unit tests fully offline/isolated from real LLM providers.
        self.vega.cfg["private_mode"] = False

    def tearDown(self):
        self._dt_patch.stop()
        self._here_patch.stop()
        self._tmp.cleanup()

    def _read_tmp_json(self, name, default):
        path = os.path.join(self.tmpdir, name)
        if not os.path.exists(path):
            return default
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def test_is_system_command_matches_natural_reminders(self):
        phrases = [
            "give me reminder at 2 o clock",
            "give me a reminder at 2pm",
            "reminder at 2",
            "remind me at 2",
            "set reminder for 2",
            "add a reminder tomorrow at 2pm to submit lab",
            "schedule me a reminder at 3pm",
            "remind at 4pm",
        ]
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertTrue(is_system_command(phrase))

    def test_give_me_reminder_at_2_o_clock_asks_follow_up_without_llm(self):
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            out = self.vega.handle("give me reminder at 2 o clock")

        self.assertNotIn("can't do that yet", out["text"].lower())
        self.assertTrue(out.get("pending_reminder"))
        self.assertIsNotNone(self.vega.pending_reminder)
        self.assertIn("What should I remind you about", out["text"])
        self.assertIn("2:00 PM", out["text"])

    def test_missing_label_variants_ask_follow_up_including_ollama_mode(self):
        phrases = [
            "give me reminder at 2 o clock",
            "give me a reminder at 2pm",
            "reminder at 2",
            "remind me at 2",
            "set reminder for 2",
        ]
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.vega.pending_reminder = None
                with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                        patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
                    out = self.vega.handle(phrase, preferred_provider="ollama", mode="chat")
                self.assertTrue(out.get("pending_reminder"))
                self.assertIn("2:00 PM", out["text"])

    def test_reminder_with_label_saves_immediately(self):
        cases = [
            ("give me reminder at 2 o clock to call Amma", "call Amma", "2026-12-20T14:00:00"),
            ("add a reminder tomorrow at 2pm to submit lab", "submit lab", "2026-12-21T14:00:00"),
        ]
        for phrase, expected_label, expected_iso in cases:
            with self.subTest(phrase=phrase):
                if os.path.exists(os.path.join(self.tmpdir, "reminders.json")):
                    os.remove(os.path.join(self.tmpdir, "reminders.json"))
                with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                        patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
                    out = self.vega.handle(phrase, preferred_provider="ollama", mode="chat")
                self.assertIsNone(self.vega.pending_reminder)
                self.assertIn(expected_label, out["text"])
                saved = self._read_tmp_json("reminders.json", [])
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["text"], expected_label)
                self.assertEqual(saved[0]["when"], expected_iso)

    def test_missing_label_follow_up_saves_label_and_supports_skip_and_cancel(self):
        # 1. Custom label follow-up (also verifying Ollama fast-path doesn't steal turn 2)
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            first = self.vega.handle("give me reminder at 2 o clock", preferred_provider="ollama", mode="chat")
            self.assertTrue(first.get("pending_reminder"))
            second = self.vega.handle("Call Amma", preferred_provider="ollama", mode="chat")

        self.assertIsNone(self.vega.pending_reminder)
        self.assertIn("Call Amma", second["text"])
        saved = self._read_tmp_json("reminders.json", [])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["text"], "Call Amma")
        self.assertEqual(saved[0]["when"], "2026-12-20T14:00:00")

        # 2. Skip follow-up uses default "Reminder"
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            self.vega.handle("reminder at 2")
            skipped = self.vega.handle("skip", spoken=True)
        self.assertIsNone(self.vega.pending_reminder)
        self.assertIn("Reminder", skipped["text"])
        saved = self._read_tmp_json("reminders.json", [])
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[1]["text"], "Reminder")

        # 3. Cancel follow-up aborts without adding a reminder
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            self.vega.handle("set reminder for 2")
            cancelled = self.vega.handle("cancel", spoken=True)
        self.assertIsNone(self.vega.pending_reminder)
        self.assertIn("cancelled", cancelled["text"].lower())
        saved = self._read_tmp_json("reminders.json", [])
        self.assertEqual(len(saved), 2)

    def test_parse_when_does_not_confuse_for_duration_with_clock_time(self):
        when, _ = self.vega.parse_when("for 2 minutes")
        self.assertIsNone(when)

    def test_want_me_to_learn_it_pending_state_and_confirmations(self):
        for confirm_phrase in ("yes learn it", "yes", "learn it"):
            with self.subTest(confirm_phrase=confirm_phrase):
                self.vega.pending_learn_skill = None
                with patch.object(
                    self.vega,
                    "cloud_chat",
                    return_value=("I can't do that yet. Want me to learn it?", "mock-cloud"),
                ):
                    turn1 = self.vega.handle("activate turbo desk mode")

                self.assertTrue(turn1.get("pending_learn"))
                self.assertIsInstance(self.vega.pending_learn_skill, dict)
                self.assertEqual(self.vega.pending_learn_skill["stage"], "confirm")

                with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                        patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
                    turn2 = self.vega.handle(
                        confirm_phrase,
                        spoken=(confirm_phrase == "yes"),
                        preferred_provider="ollama",
                        mode="chat",
                    )

                self.assertEqual(turn2.get("kind"), "learn")
                self.assertTrue(turn2.get("pending_learn"))
                self.assertEqual(self.vega.pending_learn_skill["stage"], "define")

    def test_learn_flow_saves_macro_and_replays_it(self):
        with patch.object(
            self.vega,
            "cloud_chat",
            return_value=("I can't do that yet. Want me to learn it?", "mock-cloud"),
        ):
            self.vega.handle("activate turbo desk mode")

        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            self.vega.handle("yes learn it")
            turn3 = self.vega.handle("what time is it")

        self.assertIsNone(self.vega.pending_learn_skill)
        self.assertEqual(turn3.get("kind"), "learn")
        macros = self._read_tmp_json("learned_macros.json", {})
        self.assertIn("activate turbo desk mode", macros)
        self.assertEqual(macros["activate turbo desk mode"]["action"], "what time is it")

        # Re-running the trigger executes the learned macro deterministically without LLM
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            replay = self.vega.handle("activate turbo desk mode")
        self.assertIn("10:00 AM", replay["text"])

    def test_learn_flow_decline_and_unrelated_command_clear_state(self):
        # Decline
        self.vega.pending_learn_skill = {
            "stage": "confirm",
            "request": "do a magic trick",
            "trigger": "do a magic trick",
            "source": "laptop",
            "expires": time.time() + 300,
        }
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            declined = self.vega.handle("no", spoken=True)
        self.assertIsNone(self.vega.pending_learn_skill)
        self.assertEqual(declined.get("kind"), "learn")

        # Unrelated command clears pending confirmation and runs normally
        self.vega.pending_learn_skill = {
            "stage": "confirm",
            "request": "do a magic trick",
            "trigger": "do a magic trick",
            "source": "laptop",
            "expires": time.time() + 300,
        }
        with patch.object(self.vega, "cloud_chat", side_effect=AssertionError("LLM must not be called")), \
                patch.object(self.vega, "ollama_chat", side_effect=AssertionError("Ollama must not be called")):
            out = self.vega.handle("what time is it")
        self.assertIsNone(self.vega.pending_learn_skill)
        self.assertIn("10:00 AM", out["text"])

    def test_ollama_fast_path_captures_learn_offer(self):
        with patch.object(
            self.vega,
            "chat",
            return_value={"text": "I can't do that yet. Want me to learn it?", "say": "I can't do that yet.", "kind": "chat"},
        ) as mock_chat:
            turn1 = self.vega.handle("activate turbo desk mode", preferred_provider="ollama", mode="chat")
        mock_chat.assert_called_once()
        self.assertTrue(turn1.get("pending_learn"))
        self.assertIsNotNone(self.vega.pending_learn_skill)
        self.assertEqual(self.vega.pending_learn_skill["stage"], "confirm")


if __name__ == "__main__":
    unittest.main()

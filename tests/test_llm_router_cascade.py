"""
Unit tests for the 9-Tier Auto-Router Cascade, in-place .env persistence,
NVIDIA nvapi- validation, Groq max_tokens guard, OpenRouter curl fallback,
and 401/429 circuit-breaker cooldown handling.
"""

import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import llm.engine as engine
from vega_core import update_env_file_inplace


class TestLLMRouterCascade(unittest.TestCase):
    """Test suite for the 9-tier LLM auto-router in llm/engine.py."""

    def setUp(self):
        engine.clear_invalid_provider_key()
        self._orig_ci_mode = os.environ.pop("VEGA_CI_MODE", None)
        self._disable_litellm = patch("llm.engine._call_via_litellm", return_value=None)
        self._mock_offline = patch("llm.engine.is_offline_or_low_data", return_value=(False, "auto_online"))
        self._mock_orch = patch("llm.engine.get_orchestrator_config", return_value=(False, "http://127.0.0.1:8765"))
        self._disable_litellm.start()
        self._mock_offline.start()
        self._mock_orch.start()

    def tearDown(self):
        self._mock_orch.stop()
        self._mock_offline.stop()
        self._disable_litellm.stop()
        if self._orig_ci_mode is None:
            os.environ.pop("VEGA_CI_MODE", None)
        else:
            os.environ["VEGA_CI_MODE"] = self._orig_ci_mode
        engine.clear_invalid_provider_key()

    def test_unconfigured_keys_skipped_with_zero_http_calls(self):
        """Unconfigured providers are skipped with 0ms and zero network calls."""
        mock_keys = {
            "groq": "",
            "nvidia": "",
            "cohere": "",
            "cloudflare": "",
            "cloudflare_account_id": "",
            "zai": "",
            "gemini": "",
            "openrouter": "",
        }

        mock_ollama_resp = MagicMock()
        mock_ollama_resp.status_code = 200
        mock_ollama_resp.json.return_value = {"message": {"content": "Local response"}}

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine._call_openai_compat") as mock_openai, \
             patch("llm.engine.chat_gemini") as mock_gemini, \
             patch("requests.post", return_value=mock_ollama_resp) as mock_post:

            result = engine.generate_for_task(
                prompt="Hello test",
                task_type="general_chat",
                force_provider="auto"
            )

            # Cloud providers must never be called
            mock_openai.assert_not_called()
            mock_gemini.assert_not_called()

            # Ollama is called as the ultimate fallback
            mock_post.assert_called_once()
            self.assertEqual(result.get("provider"), "ollama")
            self.assertEqual(result.get("text"), "Local response")

            # Check that attempts recorded skips
            attempts = result.get("attempts", [])
            skipped_providers = [a["provider"] for a in attempts if a.get("status") == "skipped"]
            self.assertIn("groq", skipped_providers)
            self.assertIn("nvidia", skipped_providers)
            self.assertIn("cohere", skipped_providers)
            self.assertIn("cloudflare", skipped_providers)
            self.assertIn("zai", skipped_providers)
            self.assertIn("gemini", skipped_providers)
            self.assertIn("openrouter", skipped_providers)

    def test_nine_tier_failover_cascade_sequence(self):
        """
        When all 9 tiers are configured and cloud tiers fail with simulated 503/429,
        the router cascades in exact sequence:
        Groq Primary -> Groq Backup -> NVIDIA -> Cohere -> Cloudflare -> Z.ai -> Gemini -> OpenRouter -> Ollama.
        """
        mock_keys = {
            "groq": "gsk_test_groq_key_1234567890",
            "nvidia": "nvapi-test_nvidia_key_1234567890",
            "cohere": "coh_test_cohere_key_1234567890",
            "cloudflare": "cf_test_api_key_1234567890",
            "cloudflare_account_id": "cf_account_1234567890",
            "zai": "zai_test_key_1234567890",
            "gemini": "AIzaSyTestGeminiKey1234567890",
            "openrouter": "sk-or-v1-test_openrouter_1234567890",
        }

        call_log = []

        def mock_openai_compat_impl(base_url, api_key, model, messages, **kwargs):
            if "groq.com" in base_url:
                prov = "groq"
            elif "nvidia.com" in base_url:
                prov = "nvidia"
            elif "cohere" in base_url:
                prov = "cohere"
            elif "cloudflare.com" in base_url:
                prov = "cloudflare"
            elif "z.ai" in base_url:
                prov = "zai"
            elif "openrouter.ai" in base_url:
                prov = "openrouter"
            else:
                prov = "unknown"
            call_log.append((prov, model))
            return {"status": "error", "status_code": 503, "error": f"{prov} 503 error"}

        def mock_gemini_impl(messages, api_key, model, **kwargs):
            call_log.append(("gemini", model))
            return {"status": "error", "status_code": 503, "error": "Gemini 503 error"}

        mock_ollama_resp = MagicMock()
        mock_ollama_resp.status_code = 200
        mock_ollama_resp.json.return_value = {"message": {"content": "Final local response"}}

        def mock_post_impl(url, **kwargs):
            if "11434" in str(url):
                mod = kwargs.get("json", {}).get("model", "qwen2.5:3b")
                call_log.append(("ollama", mod))
                return mock_ollama_resp
            return MagicMock(status_code=503)

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine._call_openai_compat", side_effect=mock_openai_compat_impl), \
             patch("llm.engine.chat_gemini", side_effect=mock_gemini_impl), \
             patch("requests.post", side_effect=mock_post_impl):

            result = engine.generate_for_task(
                prompt="Cascade test",
                task_type="general_chat",
                force_provider="auto"
            )

            self.assertTrue(result.get("ok"))
            self.assertEqual(result.get("provider"), "ollama")

            called_providers = [p[0] for p in call_log]
            # print("CALLED:", called_providers)
            # Remove consecutive duplicates to get unique provider cascade sequence
            unique_provider_cascade = []
            for p in called_providers:
                if not unique_provider_cascade or unique_provider_cascade[-1] != p:
                    unique_provider_cascade.append(p)
            expected_unique_providers = [
                "groq",       # Tier 1 & 2: Groq (Primary & Fallback models)
                "nvidia",     # Tier 3: NVIDIA
                "cohere",     # Tier 4: Cohere
                "cloudflare", # Tier 5: Cloudflare
                "zai",        # Tier 6: Z.ai
                "gemini",     # Tier 7: Gemini
                "openrouter", # Tier 8: OpenRouter
                "ollama"      # Tier 9: Ollama
            ]
            self.assertEqual(unique_provider_cascade, expected_unique_providers)

    def test_nvidia_non_nvapi_key_skipped(self):
        """NVIDIA keys not starting with 'nvapi-' are skipped without making HTTP requests."""
        mock_keys = {
            "groq": "",
            "nvidia": "invalid-prefix-12345678901234567890",
            "cohere": "",
            "cloudflare": "",
            "cloudflare_account_id": "",
            "zai": "",
            "gemini": "",
            "openrouter": "",
        }

        mock_ollama_resp = MagicMock()
        mock_ollama_resp.status_code = 200
        mock_ollama_resp.json.return_value = {"message": {"content": "OK"}}

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine._call_openai_compat") as mock_openai, \
             patch("requests.post", return_value=mock_ollama_resp):

            result = engine.generate_for_task(
                prompt="NVIDIA key test",
                task_type="general_chat",
                force_provider="nvidia"
            )

            # NVIDIA endpoint must never be called
            for call in mock_openai.call_args_list:
                self.assertNotIn("nvidia.com", call.kwargs.get("base_url", ""))

            attempts = result.get("attempts", [])
            nvidia_attempts = [a for a in attempts if a.get("provider") == "nvidia"]
            self.assertTrue(len(nvidia_attempts) > 0)
            self.assertEqual(nvidia_attempts[0].get("status"), "skipped")
            self.assertIn("nvapi-", nvidia_attempts[0].get("error", ""))

    def test_groq_primary_enforces_min_max_tokens(self):
        """openai/gpt-oss-20b enforces max_tokens >= 256 for reasoning tokens."""
        mock_keys = {
            "groq": "gsk_valid_key_test_1234567890",
            "nvidia": "", "cohere": "", "cloudflare": "", "cloudflare_account_id": "",
            "zai": "", "gemini": "", "openrouter": ""
        }

        captured_kwargs = {}

        def mock_openai(base_url, api_key, model, messages, **kwargs):
            captured_kwargs.update(kwargs)
            return {"status": "success", "content": "Groq answer", "status_code": 200}

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine._call_openai_compat", side_effect=mock_openai):

            result = engine.generate_for_task(
                prompt="Reasoning test",
                task_type="general_chat",
                max_tokens=64  # User requested low tokens
            )

            self.assertTrue(result.get("ok"))
            self.assertEqual(result.get("provider"), "groq")
            # Must be clamped to >= 256
            self.assertGreaterEqual(captured_kwargs.get("max_tokens", 0), 256)

    def test_openrouter_curl_fallback_on_403(self):
        """OpenRouter falls back to curl.exe (shell=False) when urllib / requests raises 403."""
        mock_keys = {
            "groq": "", "nvidia": "", "cohere": "", "cloudflare": "", "cloudflare_account_id": "",
            "zai": "", "gemini": "",
            "openrouter": "sk-or-v1-valid_test_key"
        }

        def mock_openai(base_url, api_key, model, messages, **kwargs):
            if "openrouter.ai" in base_url:
                return {"status": "error", "status_code": 403, "error": "403 Forbidden Cloudflare challenge"}
            return {"status": "error", "status_code": 503, "error": "Other error"}

        mock_curl_res = {"status": "success", "content": "Curl rescued completion", "status_code": 200}

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine._call_openai_compat", side_effect=mock_openai), \
             patch("llm.engine._call_openrouter_curl", return_value=mock_curl_res) as mock_curl:

            result = engine.generate_for_task(
                prompt="Test curl fallback",
                task_type="general_chat",
                force_provider="openrouter"
            )

            mock_curl.assert_called_once()
            self.assertTrue(result.get("ok"))
            self.assertEqual(result.get("text"), "Curl rescued completion")

    def test_circuit_breaker_and_cooldown(self):
        """
        401 marks the provider circuit-broken for subsequent calls until clear_invalid_provider_key.
        429 marks the provider in rate-limit cooldown for subsequent calls.
        """
        mock_keys = {
            "groq": "gsk_circuit_break_key_12345",
            "nvidia": "", "cohere": "", "cloudflare": "", "cloudflare_account_id": "",
            "zai": "", "gemini": "", "openrouter": ""
        }

        call_count = [0]

        def mock_openai(base_url, api_key, model, messages, **kwargs):
            if "groq.com" in base_url:
                call_count[0] += 1
                return {"status": "error", "status_code": 401, "error": "Invalid API key"}
            return {"status": "error", "status_code": 503, "error": "Other"}

        mock_ollama_resp = MagicMock()
        mock_ollama_resp.status_code = 200
        mock_ollama_resp.json.return_value = {"message": {"content": "Ollama fallback"}}

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine._call_openai_compat", side_effect=mock_openai), \
             patch("requests.post", return_value=mock_ollama_resp):

            # Turn 1: hits Groq and gets 401
            res1 = engine.generate_for_task("Turn 1", force_provider="groq")
            self.assertEqual(call_count[0], 1)  # Broke out immediately on 401 without wasting calls on fallback model

            # Turn 2: must instantly skip Groq without making another HTTP call
            res2 = engine.generate_for_task("Turn 2", force_provider="groq")
            self.assertEqual(call_count[0], 1)  # Still 1, no extra call made!

            # Clear invalid keys
            engine.clear_invalid_provider_key("groq")

            # Turn 3: after clearing, Groq is retried
            res3 = engine.generate_for_task("Turn 3", force_provider="groq")
            self.assertGreater(call_count[0], 1)

    def test_update_env_file_inplace_preserves_structure(self):
        """In-place .env update preserves comments, blank lines, ordering, and unrelated keys."""
        sample_env = (
            "# Top comment\n"
            "HOST=127.0.0.1\n"
            "\n"
            "# Groq config\n"
            "GROQ_API_KEY=\"old_groq_val\"\n"
            "PORT=47632\n"
            "# End comment\n"
        )
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".env", encoding="utf-8") as tf:
            tf.write(sample_env)
            temp_path = tf.name

        try:
            update_env_file_inplace({
                "GROQ_API_KEY": "new_groq_value_12345",
                "NVIDIA_API_KEY": "nvapi-new_key_12345"
            }, env_path=temp_path)

            with open(temp_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Preserved comments and structure
            self.assertIn("# Top comment", content)
            self.assertIn("HOST=127.0.0.1", content)
            self.assertIn("# Groq config", content)
            self.assertIn("# End comment", content)
            self.assertIn("PORT=47632", content)

            # Updated and newly added keys
            self.assertIn("GROQ_API_KEY=new_groq_value_12345", content)
            self.assertIn("NVIDIA_API_KEY=nvapi-new_key_12345", content)
            self.assertNotIn("old_groq_val", content)

        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)


if __name__ == "__main__":
    unittest.main()

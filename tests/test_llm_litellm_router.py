"""
Offline unit tests for the LiteLLM adapter in llm/engine.py.

Mocks keep these tests off the network and independent of live API keys.
"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import llm.engine as engine


def _keys(**present):
    base = {
        "groq": "",
        "nvidia": "",
        "cohere": "",
        "cloudflare": "",
        "cloudflare_account_id": "",
        "zai": "",
        "gemini": "",
        "openrouter": "",
        "cerebras": "",
        "mistral": "",
    }
    base.update(present)
    return base


def _ollama_ok(text="Local Ollama reply"):
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"message": {"content": text}}
    return resp


class TestLiteLLMRouter(unittest.TestCase):
    def setUp(self):
        engine.clear_invalid_provider_key()
        engine.reset_litellm_import_cache()
        self._ci = os.environ.pop("VEGA_CI_MODE", None)
        self._disable = os.environ.pop("VEGA_DISABLE_LITELLM", None)

    def tearDown(self):
        engine.clear_invalid_provider_key()
        engine.reset_litellm_import_cache()
        if self._ci is None:
            os.environ.pop("VEGA_CI_MODE", None)
        else:
            os.environ["VEGA_CI_MODE"] = self._ci
        if self._disable is None:
            os.environ.pop("VEGA_DISABLE_LITELLM", None)
        else:
            os.environ["VEGA_DISABLE_LITELLM"] = self._disable

    def test_litellm_unavailable_uses_direct_http_and_reports_adapter(self):
        mock_keys = _keys(groq="gsk_test_direct_fallback_123456")

        def mock_openai(base_url, api_key, model, messages, **kwargs):
            self.assertIn("groq.com", base_url)
            return {"status": "success", "content": "Direct Groq reply", "status_code": 200, "adapter": "direct"}

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine.is_offline_or_low_data", return_value=(False, "auto_online")), \
             patch("llm.engine.get_orchestrator_config", return_value=(False, "http://127.0.0.1:8765")), \
             patch("llm.engine.litellm_is_available", return_value=False), \
             patch("llm.engine._call_via_litellm", return_value=None) as mock_litellm, \
             patch("llm.engine._call_openai_compat", side_effect=mock_openai) as mock_openai_fn:

            result = engine.generate_for_task("Hello", task_type="general_chat", force_provider="auto")

        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("provider"), "groq")
        self.assertEqual(result.get("text"), "Direct Groq reply")
        self.assertEqual(result.get("adapter"), "direct")
        mock_openai_fn.assert_called()
        mock_litellm.assert_called()

    def test_litellm_missing_import_returns_none(self):
        with patch("llm.engine.litellm_is_available", return_value=False):
            res = engine._call_via_litellm(
                provider="groq",
                api_key="gsk_x",
                model="openai/gpt-oss-20b",
                messages=[{"role": "user", "content": "hi"}],
            )
        self.assertIsNone(res)

    def test_disable_env_skips_litellm(self):
        os.environ["VEGA_DISABLE_LITELLM"] = "1"
        engine.reset_litellm_import_cache()
        self.assertFalse(engine.litellm_is_available())

    def test_litellm_success_reports_serving_provider_and_model(self):
        mock_keys = _keys(groq="gsk_test_litellm_ok_123456")

        def mock_litellm(provider, api_key, model, messages, **kwargs):
            return {
                "status": "success",
                "content": "Served by LiteLLM Groq",
                "status_code": 200,
                "adapter": "litellm",
            }

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine.is_offline_or_low_data", return_value=(False, "auto_online")), \
             patch("llm.engine.get_orchestrator_config", return_value=(False, "http://127.0.0.1:8765")), \
             patch("llm.engine._call_via_litellm", side_effect=mock_litellm), \
             patch("llm.engine._call_openai_compat") as mock_openai:

            result = engine.generate_for_task("Hello", task_type="general_chat", force_provider="auto")

        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("provider"), "groq")
        self.assertEqual(result.get("model"), engine.GROQ_PRIMARY_MODEL)
        self.assertEqual(result.get("text"), "Served by LiteLLM Groq")
        self.assertEqual(result.get("adapter"), "litellm")
        mock_openai.assert_not_called()

    def test_429_503_timeout_cascade_reports_actual_server(self):
        mock_keys = _keys(
            groq="gsk_test_cascade_123456",
            nvidia="nvapi-test_cascade_123456",
            gemini="AIzaSyTestCascade123456",
        )
        call_log = []

        def mock_litellm(provider, api_key, model, messages, **kwargs):
            if provider == "ollama":
                return None
            call_log.append(provider)
            if provider == "groq":
                return {"status": "error", "error": "rate limited", "status_code": 429, "adapter": "litellm"}
            if provider == "nvidia":
                return {"status": "error", "error": "unavailable", "status_code": 503, "adapter": "litellm"}
            if provider == "gemini":
                return {"status": "error", "error": "timed out", "status_code": 408, "adapter": "litellm"}
            return {"status": "error", "error": "skipped path", "status_code": 503, "adapter": "litellm"}

        mock_ollama = _ollama_ok("Ollama after cloud failover")

        def mock_post(url, **kwargs):
            payload = kwargs.get("json") or {}
            self.assertIn("11434", str(url))
            self.assertEqual(payload.get("keep_alive"), "2m")
            call_log.append("ollama")
            return mock_ollama

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine.is_offline_or_low_data", return_value=(False, "auto_online")), \
             patch("llm.engine.get_orchestrator_config", return_value=(False, "http://127.0.0.1:8765")), \
             patch("llm.engine._call_via_litellm", side_effect=mock_litellm), \
             patch("llm.engine._call_openai_compat") as mock_openai, \
             patch("llm.engine.chat_gemini") as mock_gemini, \
             patch("requests.post", side_effect=mock_post):

            result = engine.generate_for_task(
                "Cascade please",
                task_type="general_chat",
                force_provider="auto",
            )

        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("provider"), "ollama")
        self.assertEqual(result.get("text"), "Ollama after cloud failover")
        self.assertEqual(result.get("adapter"), "direct")
        self.assertTrue(result.get("fallback_occurred"))
        self.assertIn("groq", call_log)
        self.assertIn("nvidia", call_log)
        self.assertIn("gemini", call_log)
        self.assertEqual(call_log[-1], "ollama")
        mock_openai.assert_not_called()
        mock_gemini.assert_not_called()
        serving = [a for a in result.get("attempts", []) if a.get("status") == "success"]
        self.assertEqual(len(serving), 1)
        self.assertEqual(serving[0]["provider"], "ollama")

    def test_forced_provider_is_honored_before_others(self):
        mock_keys = _keys(groq="gsk_test_force_123456", gemini="AIzaSyForce123456")
        order = []

        def mock_litellm(provider, api_key, model, messages, **kwargs):
            order.append(provider)
            if provider == "gemini":
                return {
                    "status": "success",
                    "content": "Forced Gemini answer",
                    "status_code": 200,
                    "adapter": "litellm",
                }
            return {
                "status": "success",
                "content": "Should not win",
                "status_code": 200,
                "adapter": "litellm",
            }

        with patch("llm.engine.load_env_keys", return_value=mock_keys), \
             patch("llm.engine.is_offline_or_low_data", return_value=(False, "auto_online")), \
             patch("llm.engine.get_orchestrator_config", return_value=(False, "http://127.0.0.1:8765")), \
             patch("llm.engine._call_via_litellm", side_effect=mock_litellm):

            result = engine.generate_for_task(
                "Pin me",
                task_type="general_chat",
                force_provider="gemini",
            )

        self.assertEqual(result.get("provider"), "gemini")
        self.assertEqual(result.get("text"), "Forced Gemini answer")
        self.assertEqual(result.get("adapter"), "litellm")
        self.assertEqual(order[0], "gemini")

    def test_completion_wrapper_maps_litellm_rate_limit(self):
        class Boom(Exception):
            status_code = 429

        fake = SimpleNamespace(
            drop_params=True,
            suppress_debug_info=True,
            completion=MagicMock(side_effect=Boom("RateLimitError")),
        )
        with patch("llm.engine.litellm_is_available", return_value=True), \
             patch("llm.engine._try_import_litellm", return_value=fake):
            res = engine._call_via_litellm(
                provider="groq",
                api_key="gsk_x",
                model="openai/gpt-oss-20b",
                messages=[{"role": "user", "content": "hi"}],
            )
        self.assertEqual(res.get("status"), "error")
        self.assertEqual(res.get("status_code"), 429)
        self.assertEqual(res.get("adapter"), "litellm")
        self.assertTrue(fake.completion.called)
        self.assertEqual(fake.completion.call_args.kwargs["num_retries"], 0)
        self.assertEqual(fake.completion.call_args.kwargs["model"], "groq/openai/gpt-oss-20b")

    def test_litellm_model_id_does_not_double_prefix(self):
        self.assertEqual(engine._litellm_model_id("openrouter", "openrouter/free"), "openrouter/free")
        self.assertEqual(engine._litellm_model_id("gemini", "gemini-3.8-flash"), "gemini/gemini-3.8-flash")
        self.assertEqual(engine._litellm_model_id("groq", "openai/gpt-oss-20b"), "groq/openai/gpt-oss-20b")


if __name__ == "__main__":
    unittest.main()

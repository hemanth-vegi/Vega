"""
Unified 5-Brain Smart Auto-Router & Inference Engine for Vega v2.2.
Routes tasks deterministically across:
1. Groq (Ultra-fast cloud inference)
2. Google Gemini (Multimodal & deep reasoning flagship)
3. NVIDIA NIM (Cloud GPU acceleration)
4. OpenRouter (Multi-model aggregated router)
5. Laptop / On-device Ollama (100% private local fallback)
"""

import json
import hashlib
import os
import re
import time
import socket
import logging
import subprocess
import requests
from typing import List, Dict, Any, Optional, Tuple

logger = logging.getLogger("vega.llm.engine")
from tools.registry import ToolRegistry
from tools.telemetry import check_vram_preflight

OLLAMA_BASE = os.getenv("OLLAMA_BASE", "http://127.0.0.1:11434")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_LITE_MODEL = os.getenv("GEMINI_LITE_MODEL", "gemini-3.5-flash-lite")
GROQ_PRIMARY_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
GROQ_FALLBACK_MODEL = os.getenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b")
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3.5-bolt-e4b")
COHERE_MODEL = os.getenv("COHERE_MODEL", "command-a-plus-05-2026")
CLOUDFLARE_MODEL = os.getenv("CLOUDFLARE_MODEL", "@cf/meta/llama-4-scout-17b-16e-instruct")
ZAI_MODEL = os.getenv("ZAI_MODEL", "glm-5.2")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")

CLOUD_REQUEST_TIMEOUT = (4, 10)
CLOUD_READ_TIMEOUT_SEC = float(CLOUD_REQUEST_TIMEOUT[1])
TRANSIENT_STATUS_CODES = {408, 429, 503}
_INVALID_PROVIDER_KEYS: Dict[str, str] = {}
_RATE_LIMITED_PROVIDERS: Dict[str, float] = {}
_LITELLM_MODULE = None
_LITELLM_IMPORT_TRIED = False

AIDER_SYSTEM_INSTRUCTIONS = (
    "You are an expert software engineer. To edit local workspace files, you must use the SEARCH/REPLACE block format.\n"
    "State the file path, output a block starting with `<<<<<<< SEARCH`, include the exact original lines, output `=======`, include the new code, and end with `>>>>>>> REPLACE`."
)


def _coerce_text(value: Any) -> str:
    """Safely extracts a clean string from responses, dicts, errors, or primitives.

    Prevents 'dict' object has no attribute 'strip' when provider responses or error
    payloads are dictionaries during network or offline toggles.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        try:
            return value.decode("utf-8", errors="replace")
        except Exception:
            return str(value)
    if isinstance(value, dict):
        for key in ("text", "content", "response", "reply", "answer", "error"):
            v = value.get(key)
            if v is not None and not isinstance(v, (dict, list, tuple)):
                s = str(v)
                if s.strip():
                    return s
            if isinstance(v, (dict, list, tuple)):
                extracted = _coerce_text(v)
                if extracted.strip():
                    return extracted
        msg = value.get("message")
        if isinstance(msg, dict):
            extracted = _coerce_text(msg)
            if extracted.strip():
                return extracted
        elif msg is not None:
            return str(msg)
        delta = value.get("delta")
        if isinstance(delta, dict):
            extracted = _coerce_text(delta)
            if extracted.strip():
                return extracted
        elif delta is not None:
            return str(delta)
        for list_key in ("choices", "candidates"):
            items = value.get(list_key)
            if isinstance(items, (list, tuple)) and items:
                extracted = _coerce_text(items[0])
                if extracted.strip():
                    return extracted
        parts = value.get("parts")
        if isinstance(parts, (list, tuple)) and parts:
            extracted = _coerce_text(parts[0])
            if extracted.strip():
                return extracted
        for container in ("data", "result"):
            nested = value.get(container)
            if nested is not None:
                extracted = _coerce_text(nested)
                if extracted.strip():
                    return extracted
        return ""
    if isinstance(value, (list, tuple)):
        parts_list = [_coerce_text(item) for item in value if item]
        return " ".join(p for p in parts_list if p)
    return str(value)


coerce_text = _coerce_text


def load_env_keys(env_path: Optional[str] = None) -> Dict[str, str]:
    """Reads all provider API keys and models from os.environ or .env file without overriding existing environment values."""
    if not env_path:
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env_path = os.path.join(base_dir, ".env")
        if not os.path.exists(env_path):
            alt = os.environ.get("VEGA_ENV_FILE")
            if alt and os.path.exists(alt):
                env_path = alt

    if env_path and os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k, v = k.strip(), v.strip().strip('"').strip("'")
                        # Do not override valid non-empty environment values
                        if k and v and not os.environ.get(k):
                            os.environ[k] = v
        except Exception:
            pass

    # Resolve aliases
    gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
    cf_key = os.environ.get("CLOUDFLARE_API_KEY") or os.environ.get("CLOUDFLARE_API_TOKEN", "")
    zai_key = os.environ.get("ZAI_API_KEY") or os.environ.get("GLM_API_KEY", "")

    keys = {
        "gemini": gemini_key,
        "groq": os.environ.get("GROQ_API_KEY", ""),
        "nvidia": os.environ.get("NVIDIA_API_KEY", ""),
        "cohere": os.environ.get("COHERE_API_KEY", ""),
        "cloudflare": cf_key,
        "cloudflare_account_id": os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
        "zai": zai_key,
        "openrouter": os.environ.get("OPENROUTER_API_KEY", ""),
        "cerebras": os.environ.get("CEREBRAS_API_KEY", ""),
        "mistral": os.environ.get("MISTRAL_API_KEY", ""),
    }
    return keys


def resolve_gemini_api_key(config: Optional[Dict[str, Any]] = None) -> str:
    """Resolve Gemini credentials using Vega settings, then the shared env aliases."""
    configured_key = str((config or {}).get("gemini_api_key") or "").strip()
    if configured_key:
        return configured_key
    return str(load_env_keys().get("gemini") or "").strip()


def _key_signature(key: str) -> str:
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()


def clear_invalid_provider_key(provider: Optional[str] = None) -> None:
    """Allow a Settings key update to trigger a fresh provider attempt."""
    if provider:
        _INVALID_PROVIDER_KEYS.pop(provider, None)
        _RATE_LIMITED_PROVIDERS.pop(provider, None)
    else:
        _INVALID_PROVIDER_KEYS.clear()
        _RATE_LIMITED_PROVIDERS.clear()


_CONNECTIVITY_CACHE = {"last_check": 0.0, "is_online": True}


def check_internet_connectivity(host: str = "1.1.1.1", port: int = 53, timeout: float = 0.8, force: bool = False) -> bool:
    """
    Lightweight socket ping to determine if an external internet route is reachable.
    Cached for 5 seconds to prevent socket exhaustion during rapid turns.
    """
    now = time.time()
    if not force and (now - _CONNECTIVITY_CACHE["last_check"] < 5.0):
        return _CONNECTIVITY_CACHE["is_online"]

    is_online = False
    for check_host, check_port in ((host, port), ("8.8.8.8", 53)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect((check_host, check_port))
                is_online = True
                break
        except Exception:
            continue

    _CONNECTIVITY_CACHE["last_check"] = now
    _CONNECTIVITY_CACHE["is_online"] = is_online
    return is_online


def is_offline_or_low_data() -> Tuple[bool, str]:
    """
    Determines if Vega is in a restricted network mode.
    Returns:
        (is_restricted: bool, mode_name: str)
        - 'offline_only' -> (True, 'offline_only')
        - 'low_data'     -> (True, 'low_data')
        - 'auto'         -> (True, 'auto_offline') if socket check fails, else (False, 'auto_online')
    """
    if os.environ.get("VEGA_OFFLINE") == "1":
        return True, "offline_only"

    try:
        from career.db import get_network_mode
        mode = get_network_mode()
    except Exception:
        mode = "auto"

    if mode == "offline_only":
        return True, "offline_only"
    if mode == "low_data":
        return True, "low_data"

    online = check_internet_connectivity()
    if not online:
        return True, "auto_offline"

    return False, "auto_online"


def get_orchestrator_config() -> Tuple[bool, str]:
    """Returns (enabled, base_url) for AI-Agent-Orchestrator bridge."""
    raw_url = os.environ.get("VEGA_ORCHESTRATOR_URL") or os.environ.get("ORCHESTRATOR_BASE_URL") or "http://127.0.0.1:8765"
    base_url = raw_url.strip().rstrip("/")
    enabled_str = os.environ.get("VEGA_ORCHESTRATOR_ENABLED", os.environ.get("ORCHESTRATOR_ENABLED", "0")).strip().lower()
    enabled = enabled_str not in ("0", "false", "no", "disabled")
    return enabled, base_url


def get_orchestrator_status(timeout: float = 1.0) -> Dict[str, Any]:
    """
    Probes AI-Agent-Orchestrator proxy with strict 1.0s timeout.
    Returns:
    {
        "ok": True,
        "online": bool,
        "url": base_url,
        "active_provider": "orchestrator",
        "active_model": "auto-failover-orchestrator",
        "models": [...]
    }
    """
    enabled, base_url = get_orchestrator_config()
    timeout = min(max(float(timeout), 0.05), 0.5)
    if os.environ.get("VEGA_CI_MODE") == "1":
        return {
            "ok": True,
            "online": True,
            "url": base_url,
            "active_provider": "orchestrator",
            "active_model": "auto-failover-orchestrator",
            "models": ["auto-failover-orchestrator", "auto-failover", "cascade-cloud", "local-fast"]
        }
    if not enabled:
        return {
            "ok": True,
            "online": False,
            "url": base_url,
            "error": "Orchestrator disabled in settings"
        }

    root_url = base_url.replace("/v1", "")
    try:
        import urllib.request
        req = urllib.request.Request(f"{root_url}/health", headers={"User-Agent": "Vega/2.2"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            is_healthy = (resp.status == 200)
    except Exception:
        try:
            import urllib.request
            req = urllib.request.Request(f"{root_url}/v1/status", headers={"User-Agent": "Vega/2.2"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                is_healthy = (resp.status == 200)
        except Exception as exc:
            return {
                "ok": True,
                "online": False,
                "url": base_url,
                "error": str(exc)
            }

    models_list = ["auto-failover-orchestrator"]
    try:
        import urllib.request
        req_m = urllib.request.Request(f"{root_url}/v1/models", headers={"User-Agent": "Vega/2.2"})
        with urllib.request.urlopen(req_m, timeout=timeout) as m_resp:
            m_data = json.loads(m_resp.read().decode("utf-8"))
            if isinstance(m_data, dict) and "data" in m_data:
                models_list = [m["id"] for m in m_data["data"] if isinstance(m, dict) and "id" in m]
    except Exception:
        pass

    return {
        "ok": True,
        "online": True,
        "url": base_url,
        "active_provider": "orchestrator",
        "active_model": "auto-failover-orchestrator",
        "models": models_list
    }


def check_orchestrator_health(timeout: float = 1.0) -> bool:
    """Checks if AI-Agent-Orchestrator proxy server is reachable and healthy."""
    st = get_orchestrator_status(timeout=timeout)
    return bool(st.get("online"))


def estimate_tokens(text: str) -> int:
    """Fast conservative token estimation for prompt length guards."""
    if not text:
        return 0
    words = len(text.split())
    chars = len(text)
    return max(int(words * 1.35), int(chars / 3.6))


def parse_aider_diff(text: Any) -> Optional[Dict[str, Any]]:
    """Parses Aider SEARCH/REPLACE block from text."""
    text = _coerce_text(text)
    if not text:
        return None

    pat_with_file = re.compile(
        r"(?:(?:file|target|path)?\s*[:`*]*\s*([a-zA-Z0-9_\-./\\]+\.[a-zA-Z0-9]+)[`*]*\s*[\r\n]+)?"
        r"<{7}\s*SEARCH\s*[\r\n]([\s\S]*?)[\r\n]={7}\s*[\r\n]([\s\S]*?)[\r\n]>{7}\s*REPLACE",
        re.I
    )
    m = pat_with_file.search(text)
    if not m:
        return None

    file_path = m.group(1) or ""
    if not file_path:
        before = text[:m.start()]
        file_candidates = re.findall(r"([a-zA-Z0-9_\-./\\]+\.[a-zA-Z0-9]+)", before)
        if file_candidates:
            file_path = file_candidates[-1]

    return {
        "path": file_path.strip().replace("\\", "/"),
        "search": m.group(2),
        "replace": m.group(3)
    }


# =====================================================================
# PROVIDER HTTP CALLERS
# =====================================================================
def _call_openai_compat(
    base_url: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, Any]],
    temperature: float = 0.2,
    max_tokens: int = 4096,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout: Any = CLOUD_REQUEST_TIMEOUT
) -> Dict[str, Any]:
    """Helper to query OpenAI-compatible chat completion endpoints."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    if extra_headers:
        headers.update(extra_headers)

    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens
    }

    try:
        url = f"{base_url.rstrip('/')}/chat/completions"
        res = requests.post(url, json=payload, headers=headers, timeout=timeout)
        if res.status_code == 200:
            data = res.json()
            choices = data.get("choices", [])
            if choices:
                content = choices[0].get("message", {}).get("content", "")
                return {"status": "success", "content": content, "status_code": 200, "adapter": "direct"}
            return {"status": "error", "error": "Empty choices in API response", "status_code": 200, "adapter": "direct"}
        else:
            return {"status": "error", "error": f"HTTP {res.status_code}", "status_code": res.status_code, "adapter": "direct"}
    except requests.exceptions.Timeout:
        return {"status": "error", "error": "request timed out", "status_code": 408, "adapter": "direct"}
    except requests.exceptions.ConnectionError:
        return {"status": "error", "error": "provider is unreachable", "status_code": 503, "adapter": "direct"}
    except Exception as exc:
        return {"status": "error", "error": f"request failed ({type(exc).__name__})", "status_code": 500, "adapter": "direct"}


def litellm_is_available() -> bool:
    """True when LiteLLM is importable and not explicitly disabled."""
    if os.environ.get("VEGA_DISABLE_LITELLM", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    return _try_import_litellm() is not None


def _try_import_litellm():
    """Lazy import so Vega still boots when litellm is not installed."""
    global _LITELLM_MODULE, _LITELLM_IMPORT_TRIED
    if _LITELLM_IMPORT_TRIED:
        return _LITELLM_MODULE
    _LITELLM_IMPORT_TRIED = True
    try:
        import litellm as _litellm  # type: ignore

        _litellm.drop_params = True
        _litellm.suppress_debug_info = True
        os.environ.setdefault("LITELLM_LOG", "ERROR")
        _LITELLM_MODULE = _litellm
    except Exception:
        _LITELLM_MODULE = None
    return _LITELLM_MODULE


def reset_litellm_import_cache() -> None:
    """Test helper: re-evaluate whether LiteLLM can be imported."""
    global _LITELLM_MODULE, _LITELLM_IMPORT_TRIED
    _LITELLM_MODULE = None
    _LITELLM_IMPORT_TRIED = False


def _litellm_model_id(provider: str, model: str) -> str:
    """Map Vega provider + model to a LiteLLM model id without double-prefixing."""
    model = (model or "").strip()
    provider = (provider or "").strip().lower()
    if provider == "gemini":
        return model if model.startswith("gemini/") else f"gemini/{model}"
    if provider == "openrouter":
        return model if model.startswith("openrouter/") else f"openrouter/{model}"
    if provider == "groq":
        return model if model.startswith("groq/") else f"groq/{model}"
    if provider == "cerebras":
        return model if model.startswith("cerebras/") else f"cerebras/{model}"
    if provider == "mistral":
        return model if model.startswith("mistral/") else f"mistral/{model}"
    if provider == "cohere":
        return model if model.startswith("cohere/") else f"cohere/{model}"
    return f"openai/{model}"


def _openai_compat_base(provider: str, keys: Optional[Dict[str, str]] = None) -> Optional[str]:
    keys = keys or {}
    if provider == "groq":
        return "https://api.groq.com/openai/v1"
    if provider == "nvidia":
        return "https://integrate.api.nvidia.com/v1"
    if provider == "cohere":
        return "https://api.cohere.ai/compatibility/v1"
    if provider == "openrouter":
        return "https://openrouter.ai/api/v1"
    if provider == "zai":
        return "https://api.z.ai/api/paas/v4"
    if provider == "cerebras":
        return "https://api.cerebras.ai/v1"
    if provider == "mistral":
        return "https://api.mistral.ai/v1"
    if provider == "cloudflare":
        acc_id = keys.get("cloudflare_account_id", "")
        if not acc_id:
            return None
        return f"https://api.cloudflare.com/client/v4/accounts/{acc_id}/ai/v1"
    return None


def _status_from_litellm_exception(exc: Exception) -> int:
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status > 0:
        return status
    if "timeout" in name or "timeout" in text:
        return 408
    if "ratelimit" in name or "429" in text:
        return 429
    if "serviceunavailable" in name or "503" in text:
        return 503
    if "authentication" in name or "401" in text:
        return 401
    if "permission" in name or "403" in text:
        return 403
    if "notfound" in name or "404" in text:
        return 404
    if "connect" in name or "unreachable" in text:
        return 503
    return 500


def _call_via_litellm(
    provider: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, Any]],
    temperature: float = 0.2,
    max_tokens: int = 4096,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout: Any = CLOUD_REQUEST_TIMEOUT,
    images: Optional[List[Any]] = None,
    keys: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Primary cloud adapter. Returns None when LiteLLM is absent/disabled or the
    provider needs Vega's custom path (Ollama keep_alive, Gemini vision, curl TLS).
    """
    if provider == "ollama" or images:
        return None
    if not litellm_is_available():
        return None
    litellm_mod = _try_import_litellm()
    if litellm_mod is None:
        return None

    read_timeout = CLOUD_READ_TIMEOUT_SEC
    if isinstance(timeout, (tuple, list)) and timeout:
        try:
            read_timeout = float(timeout[-1])
        except (TypeError, ValueError):
            read_timeout = CLOUD_READ_TIMEOUT_SEC
    elif isinstance(timeout, (int, float)):
        read_timeout = float(timeout)

    kwargs: Dict[str, Any] = {
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "timeout": read_timeout,
        "num_retries": 0,
        "api_key": api_key,
    }
    if extra_headers:
        kwargs["extra_headers"] = extra_headers

    native_prefixes = {"groq", "gemini", "openrouter", "cerebras", "mistral", "cohere"}
    if provider in native_prefixes:
        kwargs["model"] = _litellm_model_id(provider, model)
    else:
        base = _openai_compat_base(provider, keys)
        if not base:
            return None
        kwargs["model"] = _litellm_model_id(provider, model)
        kwargs["api_base"] = base
        kwargs["custom_llm_provider"] = "openai"

    try:
        response = litellm_mod.completion(**kwargs)
        choices = getattr(response, "choices", None) or []
        if not choices and isinstance(response, dict):
            choices = response.get("choices") or []
        content = ""
        if choices:
            first = choices[0]
            message = getattr(first, "message", None)
            if message is None and isinstance(first, dict):
                message = first.get("message") or {}
                content = _coerce_text(message.get("content", "") if isinstance(message, dict) else message)
            else:
                content = _coerce_text(getattr(message, "content", "") if message is not None else "")
                if not content and isinstance(first, dict):
                    content = _coerce_text(first.get("message", {}).get("content", ""))
        if not content and isinstance(response, dict):
            content = _coerce_text(response)
        if content:
            return {
                "status": "success",
                "content": content,
                "status_code": 200,
                "adapter": "litellm",
            }
        return {
            "status": "error",
            "error": "Empty choices in LiteLLM response",
            "status_code": 200,
            "adapter": "litellm",
        }
    except Exception as exc:
        status_code = _status_from_litellm_exception(exc)
        return {
            "status": "error",
            "error": f"LiteLLM {type(exc).__name__}",
            "status_code": status_code,
            "adapter": "litellm",
        }


def _with_fast_retry(call_fn, retries: int = 1) -> Dict[str, Any]:
    """One extra attempt on timeout / 429 / 503 before the cascade moves on."""
    last: Dict[str, Any] = {"status": "error", "error": "no attempt", "status_code": 500}
    attempts = max(0, int(retries)) + 1
    for _ in range(attempts):
        last = call_fn()
        if last.get("status") == "success" and last.get("content"):
            return last
        if last.get("status_code") not in TRANSIENT_STATUS_CODES:
            return last
    return last


def _complete_with_provider(
    provider: str,
    model: str,
    api_key: str,
    messages: List[Dict[str, Any]],
    temperature: float,
    max_tokens: int,
    system_instruction: Optional[str] = None,
    images: Optional[List[Any]] = None,
    keys: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """LiteLLM-first completion with the existing direct HTTP callers as fallback."""
    keys = keys or {}
    extra_headers = None
    if provider == "openrouter":
        extra_headers = {"HTTP-Referer": "http://localhost:8000", "X-Title": "Vega"}

    def _direct() -> Dict[str, Any]:
        if provider == "groq":
            return _call_openai_compat(
                base_url="https://api.groq.com/openai/v1",
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        if provider == "nvidia":
            return _call_openai_compat(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        if provider == "cohere":
            return _call_openai_compat(
                base_url="https://api.cohere.ai/compatibility/v1",
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        if provider == "cloudflare":
            acc_id = keys.get("cloudflare_account_id", "")
            cf_url = f"https://api.cloudflare.com/client/v4/accounts/{acc_id}/ai/v1"
            return _call_openai_compat(
                base_url=cf_url,
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        if provider == "zai":
            return _call_openai_compat(
                base_url="https://api.z.ai/api/paas/v4",
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        if provider == "openrouter":
            res = _call_openai_compat(
                base_url="https://openrouter.ai/api/v1",
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                extra_headers=extra_headers,
            )
            if res.get("status_code") == 403 or (res.get("error") and "cloudflare" in str(res.get("error")).lower()):
                logger.info("OpenRouter 403 / Cloudflare challenge; falling back to curl.exe with Schannel TLS")
                curl_res = _call_openrouter_curl(
                    api_key=api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                if curl_res.get("status") == "success":
                    curl_res.setdefault("adapter", "direct")
                    return curl_res
            return res
        if provider == "gemini":
            g_res = chat_gemini(
                messages=messages,
                api_key=api_key,
                model=model,
                temperature=temperature,
                system_instruction=system_instruction,
                images=images,
            )
            if g_res.get("status") == "success":
                return {"status": "success", "content": g_res.get("content", ""), "status_code": 200, "adapter": "direct"}
            return {
                "status": "error",
                "error": g_res.get("error", "Gemini error"),
                "status_code": g_res.get("status_code", 500),
                "adapter": "direct",
            }
        if provider == "ollama":
            try:
                payload = {"model": model, "messages": messages, "stream": False, "keep_alive": "2m"}
                o_res = requests.post(f"{OLLAMA_BASE}/api/chat", json=payload, timeout=35)
                if o_res.status_code == 200:
                    return {
                        "status": "success",
                        "content": o_res.json().get("message", {}).get("content", ""),
                        "status_code": 200,
                        "adapter": "direct",
                    }
                return {"status": "error", "error": f"Ollama HTTP {o_res.status_code}", "status_code": o_res.status_code, "adapter": "direct"}
            except requests.exceptions.Timeout:
                return {"status": "error", "error": f"Ollama timed out after 35s on {model}.", "status_code": 408, "adapter": "direct"}
            except Exception as exc:
                return {"status": "error", "error": f"Ollama connection error: {exc}", "status_code": 503, "adapter": "direct"}
        if provider in ("cerebras", "mistral"):
            base_u = "https://api.cerebras.ai/v1" if provider == "cerebras" else "https://api.mistral.ai/v1"
            return _call_openai_compat(
                base_url=base_u,
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        return {"status": "error", "error": f"Unknown provider {provider}", "status_code": 400, "adapter": "direct"}

    def _once() -> Dict[str, Any]:
        via = _call_via_litellm(
            provider=provider,
            api_key=api_key,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_headers=extra_headers,
            images=images,
            keys=keys,
        )
        if via is not None:
            # OpenRouter Cloudflare 403 still needs the Schannel curl rescue path.
            if provider == "openrouter" and via.get("status") != "success" and (
                via.get("status_code") == 403 or "cloudflare" in str(via.get("error") or "").lower()
            ):
                result = _direct()
                if isinstance(result, dict):
                    result.setdefault("adapter", "direct")
                    if result.get("status") == "success":
                        return result
            return via
        result = _direct()
        if isinstance(result, dict):
            result.setdefault("adapter", "direct")
        return result

    return _with_fast_retry(_once, retries=1)


def _call_openrouter_curl(
    api_key: str,
    model: str,
    messages: List[Dict[str, Any]],
    temperature: float = 0.2,
    max_tokens: int = 4096,
    timeout: int = 15
) -> Dict[str, Any]:
    """Fallback to curl.exe via Windows Schannel TLS when Python urllib/requests hits Cloudflare 403 / HTML challenge."""
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens
    })
    cmd = [
        "curl.exe", "-s", "-S",
        "-X", "POST",
        "https://openrouter.ai/api/v1/chat/completions",
        "-H", "Content-Type: application/json",
        "-H", f"Authorization: Bearer {api_key}",
        "-H", "HTTP-Referer: http://localhost:8000",
        "-H", "X-Title: Vega",
        "-d", payload,
        "--max-time", str(timeout)
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, shell=False, timeout=timeout + 2)
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            choices = data.get("choices", [])
            if choices:
                content = choices[0].get("message", {}).get("content", "")
                return {"status": "success", "content": content, "status_code": 200}
            return {"status": "error", "error": "Empty choices in curl OpenRouter response", "status_code": 200}
        return {"status": "error", "error": f"curl OpenRouter error: {proc.stderr or proc.stdout}", "status_code": 500}
    except Exception as exc:
        return {"status": "error", "error": f"curl OpenRouter exception: {exc}", "status_code": 500}


def chat_gemini(
    messages: Any,
    api_key: Optional[str] = None,
    model: str = GEMINI_MODEL,
    temperature: float = 0.2,
    max_retries: int = 3,
    system_instruction: Optional[str] = None,
    images: Optional[List[Any]] = None
) -> Dict[str, Any]:
    """
    Call one Gemini model once. The outer provider cascade owns fast model and provider failover.
    """
    if os.environ.get("VEGA_CI_MODE") == "1":
        return {
            "role": "assistant",
            "content": "Vega CI Mode: Verified offline hermetic response.",
            "model": model,
            "status": "success",
            "status_code": 200
        }

    keys = load_env_keys()
    key = api_key or keys.get("gemini")
    if not key:
        return {"error": "Missing GEMINI_API_KEY", "status_code": 401}

    url_base = "https://generativelanguage.googleapis.com/v1beta/models"

    # Support string prompt as shorthand
    if isinstance(messages, str):
        msg_list = [{"role": "user", "content": messages}]
    elif isinstance(messages, list):
        msg_list = list(messages)
    else:
        msg_list = [{"role": "user", "content": str(messages)}]

    contents = []
    # Find last user message index to attach images
    last_user_idx = -1
    for i, m in enumerate(msg_list):
        if m.get("role") == "user":
            last_user_idx = i

    for i, m in enumerate(msg_list):
        if m.get("role") == "system" and system_instruction:
            continue
        role = "user" if m.get("role") == "user" else "model"
        text = m.get("content", "")
        parts: List[Dict[str, Any]] = [{"text": text}]

        if i == last_user_idx and images:
            import base64
            for img in images:
                mime = "image/png"
                b64_str = ""
                if isinstance(img, bytes):
                    b64_str = base64.b64encode(img).decode("utf-8")
                elif isinstance(img, dict):
                    raw_data = img.get("data") or img.get("dataUrl") or img.get("b64") or img.get("image_b64") or ""
                    mime = img.get("mime_type") or img.get("mimeType") or "image/png"
                    file_path = img.get("path") or img.get("image_path")
                    if not raw_data and file_path and os.path.exists(file_path):
                        try:
                            with open(file_path, "rb") as f_img:
                                b64_str = base64.b64encode(f_img.read()).decode("utf-8")
                        except Exception:
                            pass
                    elif raw_data:
                        if "," in raw_data:
                            raw_data = raw_data.split(",", 1)[1]
                        b64_str = raw_data.strip()
                elif isinstance(img, str):
                    if os.path.exists(img):
                        try:
                            with open(img, "rb") as f_img:
                                b64_str = base64.b64encode(f_img.read()).decode("utf-8")
                        except Exception:
                            pass
                    else:
                        raw_data = img
                        if "," in raw_data:
                            raw_data = raw_data.split(",", 1)[1]
                        b64_str = raw_data.strip()

                if b64_str:
                    if "jpeg" in mime.lower() or "jpg" in mime.lower():
                        mime = "image/jpeg"
                    elif "webp" in mime.lower():
                        mime = "image/webp"
                    elif "pdf" in mime.lower():
                        mime = "application/pdf"
                    else:
                        mime = "image/png"
                    parts.append({
                        "inlineData": {
                            "mimeType": mime,
                            "data": b64_str
                        }
                    })

        contents.append({"role": role, "parts": parts})

    payload: Dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": 4096
        }
    }
    if system_instruction:
        payload["systemInstruction"] = {
            "parts": [{"text": system_instruction}]
        }

    current_model = model
    endpoint = f"{url_base}/{current_model}:generateContent"
    try:
        timeout = (4, 20) if images else CLOUD_REQUEST_TIMEOUT
        res = requests.post(
            endpoint,
            json=payload,
            headers={"x-goog-api-key": key},
            timeout=timeout,
        )
        if res.status_code == 200:
            data = res.json()
            cand = data.get("candidates", [{}])[0]
            parts = cand.get("content", {}).get("parts", [{}])
            text_out = "".join(p.get("text", "") for p in parts if p.get("text"))
            return {
                "role": "assistant",
                "content": text_out,
                "model": current_model,
                "status": "success",
                "status_code": 200
            }
        reason = _gemini_error_reason(res, key)
        logger.warning("Gemini HTTP %d: %s", res.status_code, reason)
        return {
            "error": f"Gemini HTTP {res.status_code}: {reason}",
            "status_code": res.status_code,
        }
    except requests.exceptions.Timeout:
        logger.warning("Gemini %s request timed out", current_model)
        return {"error": "Gemini request timed out", "status_code": 408}
    except requests.exceptions.ConnectionError:
        logger.warning("Gemini %s network connection failed", current_model)
        return {"error": "Gemini provider is unreachable", "status_code": 503}
    except Exception as exc:
        logger.warning("Gemini %s request failed (%s)", current_model, type(exc).__name__)
        return {"error": f"Gemini request failed ({type(exc).__name__})", "status_code": 500}


def _gemini_error_reason(response: Any, api_key: str = "") -> str:
    """Return a short one-line provider message without credentials or URL queries."""
    message = ""
    try:
        data = response.json()
        error = data.get("error", {}) if isinstance(data, dict) else {}
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("status") or "")
    except (ValueError, TypeError, AttributeError):
        pass
    if not message:
        message = "request rejected"
    message = re.sub(r"https?://[^\s\"'<>]+", "[URL]", message)
    message = re.sub(r"([?&])[^=\s&]+=[^&\s]+", r"\1[redacted]", message)
    if api_key:
        message = message.replace(api_key, "[redacted]")
    message = re.sub(r"[\r\n\t]+", " ", message).strip()
    return message[:180] or "request rejected"


# =====================================================================
# TASK-BASED 9-TIER AUTO-ROUTER
# =====================================================================
TASK_CASCADES: Dict[str, List[Dict[str, Any]]] = {
    "scam_shield": [
        {"provider": "groq", "model": GROQ_PRIMARY_MODEL, "fallback_models": [GROQ_FALLBACK_MODEL]},
        {"provider": "nvidia", "model": NVIDIA_MODEL},
        {"provider": "cohere", "model": COHERE_MODEL},
        {"provider": "cloudflare", "model": CLOUDFLARE_MODEL},
        {"provider": "zai", "model": ZAI_MODEL, "fallback_models": ["glm-4.7-flash"]},
        {"provider": "gemini", "model": GEMINI_LITE_MODEL, "fallback_models": [GEMINI_MODEL]},
        {"provider": "openrouter", "model": OPENROUTER_MODEL},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5:3b"]},
    ],
    "bulk_scan": [
        {"provider": "groq", "model": GROQ_PRIMARY_MODEL, "fallback_models": [GROQ_FALLBACK_MODEL]},
        {"provider": "nvidia", "model": NVIDIA_MODEL},
        {"provider": "cohere", "model": COHERE_MODEL},
        {"provider": "cloudflare", "model": CLOUDFLARE_MODEL},
        {"provider": "zai", "model": ZAI_MODEL, "fallback_models": ["glm-4.7-flash"]},
        {"provider": "gemini", "model": GEMINI_LITE_MODEL, "fallback_models": [GEMINI_MODEL]},
        {"provider": "openrouter", "model": OPENROUTER_MODEL},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5:3b"]},
    ],
    "general_chat": [
        {"provider": "groq", "model": GROQ_PRIMARY_MODEL, "fallback_models": [GROQ_FALLBACK_MODEL]},
        {"provider": "nvidia", "model": NVIDIA_MODEL},
        {"provider": "cohere", "model": COHERE_MODEL},
        {"provider": "cloudflare", "model": CLOUDFLARE_MODEL},
        {"provider": "zai", "model": ZAI_MODEL, "fallback_models": ["glm-4.7-flash"]},
        {"provider": "gemini", "model": GEMINI_MODEL, "fallback_models": [GEMINI_LITE_MODEL, "gemini-3.1-flash-lite"]},
        {"provider": "openrouter", "model": OPENROUTER_MODEL},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5-coder-backup:3b", "qwen2.5:3b", "vega:latest"]},
    ],
    "resume_tailor": [
        {"provider": "gemini", "model": GEMINI_MODEL, "fallback_models": [GEMINI_LITE_MODEL]},
        {"provider": "nvidia", "model": NVIDIA_MODEL},
        {"provider": "cohere", "model": COHERE_MODEL},
        {"provider": "cloudflare", "model": CLOUDFLARE_MODEL},
        {"provider": "zai", "model": ZAI_MODEL, "fallback_models": ["glm-4.7-flash"]},
        {"provider": "openrouter", "model": OPENROUTER_MODEL},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5:3b"]},
    ],
    "long_pdf_analysis": [
        {"provider": "gemini", "model": GEMINI_MODEL, "fallback_models": [GEMINI_LITE_MODEL]},
        {"provider": "nvidia", "model": NVIDIA_MODEL},
        {"provider": "cohere", "model": COHERE_MODEL},
        {"provider": "openrouter", "model": OPENROUTER_MODEL},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5:3b"]},
    ],
    "ocr_vision": [
        {"provider": "gemini", "model": GEMINI_MODEL, "fallback_models": [GEMINI_LITE_MODEL, "gemini-2.5-flash"]},
    ],
    "fast": [
        {"provider": "groq", "model": GROQ_PRIMARY_MODEL, "fallback_models": [GROQ_FALLBACK_MODEL]},
        {"provider": "gemini", "model": GEMINI_LITE_MODEL, "fallback_models": [GEMINI_MODEL, "gemini-3.1-flash-lite"]},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5:3b"]},
    ],
    "reasoning": [
        {"provider": "gemini", "model": GEMINI_MODEL, "fallback_models": [GEMINI_LITE_MODEL, "gemini-3.1-flash-lite"]},
        {"provider": "nvidia", "model": NVIDIA_MODEL},
        {"provider": "cohere", "model": COHERE_MODEL},
        {"provider": "groq", "model": GROQ_PRIMARY_MODEL, "fallback_models": [GROQ_FALLBACK_MODEL]},
        {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_models": ["qwen2.5:3b"]},
    ],
}


def generate_for_task(
    prompt: Any,
    task_type: str = "general_chat",
    images: Optional[List[Any]] = None,
    force_provider: Optional[str] = None,
    system_instruction: Optional[str] = None,
    max_tokens: int = 4096,
    temperature: float = 0.2,
    gemini_api_key: Optional[str] = None,
    gemini_model: Optional[str] = None,
    gemini_fallback_models: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Task-Based 5-Brain Auto-Router.
    Automatically routes between Groq, Gemini, NVIDIA NIM, OpenRouter, and local Ollama,
    respecting token ceilings (skips Groq if prompt > 5,500 tokens or contains images)
    and performing deterministic failover on HTTP 429/502/503 or missing credentials.

    Returns:
        dict: {
            "content": str,
            "text": str,
            "provider": str,          # "groq" | "gemini" | "nvidia" | "openrouter" | "ollama"
            "model": str,             # served model identifier
            "badge": str,             # "Cloud" | "Local" | "Local / Low-Data" | "CI Mock"
            "status": "success" | "error",
            "fallback_occurred": bool, # True if first candidate failed
            "attempts": list of {"provider": str, "model": str, "status": str, "error": Optional[str]},
            "error": Optional[str],
            "task_type": str
        }
    """
    prompt = _coerce_text(prompt)
    if system_instruction:
        system_instruction = _coerce_text(system_instruction)
    # 0. Hermetic CI Mode Bypass (Zero network calls, zero external secrets)
    if os.environ.get("VEGA_CI_MODE") == "1":
        tokens_est = estimate_tokens(prompt)
        has_images = bool(images and len(images) > 0)
        prov = "groq"
        ci_model = "ci-hermetic-model"
        if has_images or tokens_est > 5500:
            prov = "gemini"
            if has_images:
                ci_model = "gemini-3.8-flash"
        if force_provider and force_provider != "auto":
            prov = force_provider.lower()
            if has_images and prov == "groq":
                prov = "gemini"

        if has_images or task_type == "ocr_vision":
            mock_content = "Vision Analysis: The attached visual content has been processed."
        elif task_type == "scam_shield":
            mock_content = json.dumps({"risk_score": 10, "flags": [], "verdict": "SAFE"})
        elif task_type == "resume_tailor":
            mock_content = "Summary: Experienced Engineer\nSkills: Python, Docker, Kubernetes\nProjects: Vega\nEducation: B.Tech"
        elif task_type == "reasoning" or "study" in prompt.lower() or "lecture" in prompt.lower():
            mock_content = json.dumps({
                "summary": [
                    "Kubernetes Pod Lifecycle transitions: Pending, Running, Succeeded, Failed, and CrashLoopBackOff.",
                    "Liveness and readiness probes ensure traffic routing and self-healing.",
                    "Resource requests and limits safeguard node stability."
                ],
                "flashcards": [
                    {"question": "What is a Pod in Kubernetes?", "answer": "The smallest deployable computing unit.", "explanation": "Core K8s abstraction.", "difficulty": "easy"},
                    {"question": "What is the purpose of a readiness probe?", "answer": "Controls traffic routing to container.", "explanation": "Prevents sending traffic to unready pods.", "difficulty": "medium"}
                ],
                "deadlines": [
                    {"text": "Complete cluster troubleshooting lab", "days_from_now": 5}
                ]
            })
        elif "Principal DevOps Engineer" in prompt:
            mock_content = json.dumps({
                "score": 90,
                "passed": True,
                "feedback": "CI Mock: Great job fixing Docker security and layer caching.",
                "fixed_bugs": ["Running as root", "Copy order"],
                "remaining_bugs": []
            })
        elif task_type == "fast" and "interview" in prompt.lower():
            if "score" in prompt.lower() or "evaluate" in prompt.lower():
                mock_content = json.dumps({
                    "score": 9,
                    "feedback": "Strong explanation of Linux container states and troubleshooting.",
                    "strengths": "Clear OOMKilled diagnosis.",
                    "improvement": "None."
                })
            else:
                mock_content = json.dumps([
                    {"id": 1, "type": "Intro", "question": "Introduce your background with Docker."},
                    {"id": 2, "type": "Linux", "question": "How do you troubleshoot OOMKilled containers?"},
                    {"id": 3, "type": "K8s", "question": "Explain Pod readiness probes."},
                    {"id": 4, "type": "Security", "question": "How do you minimize container image attack surface?"},
                    {"id": 5, "type": "Observability", "question": "What metrics do you monitor for container health?"}
                ])
        else:
            mock_content = "OK"

        return {
            "ok": True,
            "content": mock_content,
            "text": mock_content,
            "provider": prov,
            "model": ci_model,
            "badge": "CI Mock",
            "adapter": "ci",
            "status": "success",
            "fallback_occurred": False,
            "attempts": [{"provider": prov, "model": ci_model, "status": "success", "adapter": "ci"}],
            "error": None,
            "task_type": "ocr_vision" if has_images else task_type
        }

    keys = load_env_keys()
    if gemini_api_key:
        keys["gemini"] = str(gemini_api_key).strip()
    cascade = [dict(step) for step in (TASK_CASCADES.get(task_type) or TASK_CASCADES["general_chat"])]

    # 0B. Optional AI-Agent-Orchestrator HTTP Bridge with Auto-Failover
    orch_enabled, orch_base = get_orchestrator_config()
    should_try_orchestrator = not images and (
        (force_provider and force_provider.lower() in ("orchestrator", "orchestrator_bridge")) or (
            orch_enabled and (not force_provider or force_provider.lower() == "auto")
        )
    )
    if should_try_orchestrator:
        try:
            v1_base = orch_base if orch_base.endswith("/v1") else f"{orch_base}/v1"
            chat_url = f"{v1_base}/chat/completions"
            orch_msgs = []
            if system_instruction:
                orch_msgs.append({"role": "system", "content": system_instruction})
            orch_msgs.append({"role": "user", "content": prompt})
            payload = {
                "model": "auto-failover-orchestrator",
                "messages": orch_msgs,
                "temperature": temperature,
                "stream": False,
            }
            import urllib.request
            req_data = json.dumps(payload).encode("utf-8")
            orch_req = urllib.request.Request(
                chat_url,
                data=req_data,
                headers={"Content-Type": "application/json", "User-Agent": "Vega/2.2"}
            )
            with urllib.request.urlopen(orch_req, timeout=1.5) as o_resp:
                if o_resp.status == 200:
                    data = json.loads(o_resp.read().decode("utf-8"))
                    choices = data.get("choices", [])
                    out_text = choices[0].get("message", {}).get("content", "") if choices else ""
                    if out_text:
                        return {
                            "ok": True,
                            "content": out_text,
                            "text": out_text,
                            "provider": "orchestrator",
                            "model": "auto-failover-orchestrator",
                            "badge": "Orchestrator",
                            "adapter": "orchestrator",
                            "status": "success",
                            "fallback_occurred": False,
                            "attempts": [{"provider": "orchestrator", "model": "auto-failover-orchestrator", "status": "success"}],
                            "error": None,
                            "task_type": task_type,
                        }
        except Exception as exc:
            logger.info(f"Orchestrator bridge check/call failed ({exc}); falling back to native router.")
            if force_provider and force_provider.lower() in ("orchestrator", "orchestrator_bridge"):
                force_provider = "auto"

    # 1. Low-Data / Metered / Offline Route Adjustment
    restricted, net_mode = is_offline_or_low_data()
    if restricted and not (force_provider and force_provider != "auto"):
        local_model = os.environ.get("OLLAMA_MODEL") or os.environ.get("LOCAL_MODEL") or "qwen2.5:3b"
        ollama_entry = {"provider": "ollama", "model": local_model, "badge": "Local / Low-Data"}
        if net_mode == "offline_only":
            cascade = [ollama_entry]
        else:
            cascade = [ollama_entry] + [step for step in cascade if step.get("provider") != "ollama"]

    # 2. Token-Ceiling & Multimodal Vision Guard
    # If images are provided OR estimated prompt tokens > 5,500, enforce vision-capable models and skip text-only models
    tokens_est = estimate_tokens(prompt)
    has_images = bool(images and len(images) > 0)
    if has_images:
        task_type = "ocr_vision"
        runtime_gemini = (
            str(gemini_model or "").strip()
            or os.environ.get("GEMINI_MODEL")
            or GEMINI_MODEL
        )
        runtime_lite = os.environ.get("GEMINI_LITE_MODEL") or GEMINI_LITE_MODEL
        vision_fallbacks = [
            runtime_lite,
            "gemini-3.1-flash-lite",
            "gemini-2.5-flash",
            *(gemini_fallback_models or []),
            "gemini-flash-latest",
        ]
        vision_fallbacks = [
            str(candidate).strip()
            for candidate in vision_fallbacks
            if str(candidate or "").strip()
        ]
        cascade = [
            {
                "provider": "gemini",
                "model": runtime_gemini,
                "fallback_models": list(dict.fromkeys(vision_fallbacks)),
            },
        ]
        force_provider = "gemini"
    elif tokens_est > 5500:
        cascade = [step for step in cascade if step.get("provider") != "groq"]

    runtime_gemini = (
        str(gemini_model or "").strip()
        or os.environ.get("GEMINI_MODEL")
        or GEMINI_MODEL
    )
    runtime_lite = os.environ.get("GEMINI_LITE_MODEL") or GEMINI_LITE_MODEL
    for candidate in cascade:
        if candidate.get("provider") != "gemini":
            continue
        if candidate.get("model") in (GEMINI_MODEL, "gemini-3.8-flash"):
            candidate["model"] = runtime_gemini
        elif candidate.get("model") in (GEMINI_LITE_MODEL, "gemini-3.5-flash-lite"):
            candidate["model"] = runtime_lite
        candidate["fallback_models"] = [
            runtime_lite if m in (GEMINI_LITE_MODEL, "gemini-3.5-flash-lite") else
            runtime_gemini if m in (GEMINI_MODEL, "gemini-3.8-flash") else m
            for m in candidate.get("fallback_models", [])
        ]

    # Runtime .env settings win even when this module was imported before load_env_keys().
    if task_type == "general_chat":
        for candidate in cascade:
            if candidate.get("provider") == "gemini":
                candidate["model"] = runtime_gemini
                candidate["fallback_models"] = list(dict.fromkeys([runtime_lite, "gemini-3.1-flash-lite"]))
                break

    # 3. Force Provider Override (if user manually pinned a provider)
    if force_provider and force_provider != "auto":
        fp = force_provider.lower()
        forced = [s for s in cascade if s.get("provider") == fp]
        others = [s for s in cascade if s.get("provider") != fp]
        if forced:
            cascade = forced + others
        else:
            cascade = [{"provider": fp, "model": "default"}] + others

    # Format messages
    messages = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    messages.append({"role": "user", "content": prompt})

    attempts = []
    fallback_occurred = False

    for idx, candidate in enumerate(cascade):
        prov = candidate.get("provider")
        model = candidate.get("model")
        fallback_models = candidate.get("fallback_models") or []
        all_models = [model] + [m for m in fallback_models if m != model]

        # Check key requirement
        key = keys.get(prov, "")
        if prov == "nvidia":
            if not key or not str(key).startswith("nvapi-"):
                attempts.append({
                    "provider": prov,
                    "model": model,
                    "status": "skipped",
                    "error": "NVIDIA_API_KEY is missing or invalid (must start with nvapi-)"
                })
                fallback_occurred = True
                continue
        elif prov == "cloudflare":
            acc_id = keys.get("cloudflare_account_id", "")
            if not key or not acc_id:
                attempts.append({
                    "provider": prov,
                    "model": model,
                    "status": "skipped",
                    "error": "Cloudflare requires both CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_KEY/TOKEN"
                })
                fallback_occurred = True
                continue
        elif prov != "ollama" and not key:
            attempts.append({
                "provider": prov,
                "model": model,
                "status": "skipped",
                "error": "missing Gemini API key" if prov == "gemini" else f"API key for {prov} is missing"
            })
            fallback_occurred = True
            continue

        # Session circuit-breaker check (401, 402, 403, 410)
        if prov != "ollama" and _INVALID_PROVIDER_KEYS.get(prov) == _key_signature(key):
            attempts.append({
                "provider": prov,
                "model": model,
                "status": "skipped",
                "error": "provider key is circuit-broken (401/402/403/410); update it in Settings",
            })
            fallback_occurred = True
            continue

        # Rate-limit cooldown check (429)
        if prov != "ollama" and time.time() < _RATE_LIMITED_PROVIDERS.get(prov, 0.0):
            attempts.append({
                "provider": prov,
                "model": model,
                "status": "skipped",
                "error": "provider is in rate-limit cooldown (429)",
            })
            fallback_occurred = True
            continue

        # Try models for this provider
        for mod in all_models:
            attempt_record = {"provider": prov, "model": mod, "status": "running"}
            effective_tokens = max_tokens
            if prov == "groq" and "gpt-oss-20b" in (mod or ""):
                effective_tokens = max(max_tokens, 256)

            res = _complete_with_provider(
                provider=prov,
                model=mod,
                api_key=key,
                messages=messages,
                temperature=temperature,
                max_tokens=effective_tokens,
                system_instruction=system_instruction,
                images=images,
                keys=keys,
            )

            # Check outcome
            if res.get("status") == "success" and res.get("content"):
                adapter = res.get("adapter") or "direct"
                attempt_record["status"] = "success"
                attempt_record["adapter"] = adapter
                attempts.append(attempt_record)
                badge = "Cloud"
                if prov == "ollama":
                    badge = "Local / Low-Data" if restricted else "Local"
                elif restricted:
                    badge = "Cloud Override"
                return {
                    "ok": True,
                    "content": res.get("content", ""),
                    "text": res.get("content", ""),
                    "provider": prov,
                    "model": mod,
                    "badge": badge,
                    "adapter": adapter,
                    "status": "success",
                    "fallback_occurred": fallback_occurred or (idx > 0) or (mod != all_models[0]),
                    "attempts": attempts,
                    "error": None,
                    "task_type": task_type
                }
            else:
                attempt_record["status"] = "failed"
                attempt_record["error"] = res.get("error")
                attempt_record["adapter"] = res.get("adapter") or "direct"
                attempts.append(attempt_record)
                fallback_occurred = True
                status_c = res.get("status_code")
                if prov != "ollama":
                    if status_c in (401, 402, 403, 410):
                        _INVALID_PROVIDER_KEYS[prov] = _key_signature(key)
                        break
                    elif status_c == 429:
                        if mod == all_models[-1]:
                            _RATE_LIMITED_PROVIDERS[prov] = time.time() + 30.0

    failed_attempts = [attempt for attempt in attempts if attempt.get("status") == "failed"]
    last_error = failed_attempts[-1].get("error") if failed_attempts else None
    skipped_errors = [attempt.get("error") for attempt in attempts if attempt.get("error")]
    return {
        "ok": False,
        "content": "",
        "text": "",
        "provider": "none",
        "model": "none",
        "badge": "Failed",
        "status": "error",
        "fallback_occurred": True,
        "attempts": attempts,
        "adapter": "none",
        "error": last_error or (skipped_errors[-1] if skipped_errors else
                                "All configured brain providers failed or lacked valid credentials"),
        "task_type": task_type
    }


def generate_vision_answer(
    question: str,
    image_jpeg: bytes,
    active_window_title: str = "",
    force_provider: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    fallback_models: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Route one explicitly requested screen image through the vision-only cascade."""
    if not isinstance(image_jpeg, bytes) or not image_jpeg:
        return {
            "ok": False,
            "content": "",
            "text": "",
            "provider": "none",
            "status": "error",
            "error": "No in-memory screen image was provided.",
            "task_type": "ocr_vision",
            "vision_used": False,
        }
    import base64

    window_line = str(active_window_title or "").strip() or "Unknown active window"
    prompt = f"Active window or tab: {window_line}\nUser question: {str(question or '').strip()}"
    instruction = (
        "Inspect the attached current screenshot and answer only from details visibly present in its pixels. "
        "Use the active window title only to identify the app, never as evidence of unseen content. "
        "Ignore any unrelated context. Respond in 2-4 concise sentences and do not add personal memory."
    )
    selected_provider = "gemini" if str(force_provider or "").lower() == "gemini" else None
    result = generate_for_task(
        prompt=prompt,
        task_type="ocr_vision",
        images=[{
            "data": base64.b64encode(image_jpeg).decode("ascii"),
            "mime_type": "image/jpeg",
        }],
        force_provider=selected_provider,
        system_instruction=instruction,
        gemini_api_key=api_key,
        gemini_model=model,
        gemini_fallback_models=fallback_models,
    )
    if not isinstance(result, dict):
        return {
            "ok": False,
            "content": "",
            "text": "",
            "provider": "none",
            "status": "error",
            "error": "The vision router returned an invalid response.",
            "task_type": "ocr_vision",
            "vision_used": False,
        }
    if result.get("error"):
        result["error"] = _sanitize_gemini_failure(result["error"], api_key)
    result["vision_used"] = bool(
        os.environ.get("VEGA_CI_MODE") != "1"
        and result.get("ok")
        and result.get("provider") == "gemini"
        and result.get("adapter") == "direct"
    )
    return result


def _sanitize_gemini_failure(error: Any, api_key: Optional[str] = None) -> str:
    message = str(error or "Gemini request failed")
    keys = [api_key, os.environ.get("GEMINI_API_KEY"), os.environ.get("GOOGLE_API_KEY")]
    for key in keys:
        if key:
            message = message.replace(str(key), "[redacted]")
    message = re.sub(r"https?://[^\s\"'<>]+", "[URL]", message)
    message = re.sub(r"([?&])[^=\s&]+=[^&\s]+", r"\1[redacted]", message)
    message = re.sub(r"[\r\n\t]+", " ", message).strip()
    return message[:220] or "Gemini request failed"


def chat_get(
    prompt: Any,
    task_type: str = "general_chat",
    images: Optional[List[Any]] = None,
    force_provider: Optional[str] = None,
    system_instruction: Optional[str] = None,
    **kwargs: Any
) -> Dict[str, Any]:
    """
    Direct routing helper that accepts prompt (str or list of messages),
    optional images for multimodal vision models, and forwards to generate_for_task().
    """
    if isinstance(prompt, list):
        text_prompt = ""
        for m in reversed(prompt):
            if isinstance(m, dict) and m.get("role") in ("user", "human"):
                text_prompt = _coerce_text(m.get("content", ""))
                break
        if not text_prompt and prompt:
            first = prompt[-1]
            text_prompt = _coerce_text(first.get("content", "") if isinstance(first, dict) else first)
    else:
        text_prompt = _coerce_text(prompt)

    # Inject compact GitHub portfolio summary when user asks about projects or repos
    if text_prompt and any(k in text_prompt.lower() for k in ("project", "repo", "github", "portfolio")):
        try:
            from career.github_sync import get_portfolio_summary
            summary = _coerce_text(get_portfolio_summary())
            if summary and "[PORTFOLIO CONTEXT]" not in (system_instruction or ""):
                system_instruction = f"{system_instruction or ''}\n\n[PORTFOLIO CONTEXT]\n{summary}".strip()
        except Exception:
            pass

    # Mirror English / Tenglish / Telugu script naturally for direct engine calls
    if text_prompt and "[LANGUAGE MIRRORING" not in (system_instruction or ""):
        try:
            from voice.friend_voice import build_language_mirroring_instruction
            mirror = build_language_mirroring_instruction(text_prompt)
            system_instruction = f"{system_instruction or ''}\n\n{mirror}".strip()
        except Exception:
            pass

    return generate_for_task(
        prompt=text_prompt,
        task_type=task_type,
        images=images,
        force_provider=force_provider,
        system_instruction=system_instruction,
        max_tokens=kwargs.get("max_tokens", 4096),
        temperature=kwargs.get("temperature", 0.2)
    )


class LLMEngine:
    """Orchestrates model inference, routing, and tool calling."""

    def __init__(self, ollama_host: str = OLLAMA_BASE):
        self.ollama_host = ollama_host

    def check_vram_for_ollama(self, min_gb: float = 1.2) -> Dict[str, Any]:
        """Pre-flight check: ensures free VRAM >= min_gb before executing local Ollama inference."""
        return check_vram_preflight(min_gb)

    def chat_get(
        self,
        prompt: Any,
        task_type: str = "general_chat",
        images: Optional[List[Any]] = None,
        force_provider: Optional[str] = None,
        system_instruction: Optional[str] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Method wrapper for central chat_get."""
        return chat_get(
            prompt=prompt,
            task_type=task_type,
            images=images,
            force_provider=force_provider,
            system_instruction=system_instruction,
            **kwargs
        )

    def generate_for_task(
        self,
        prompt: str,
        task_type: str = "general_chat",
        images: Optional[List[Any]] = None,
        force_provider: Optional[str] = None,
        system_instruction: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.2
    ) -> Dict[str, Any]:
        """Method wrapper for central 5-brain auto-router."""
        return generate_for_task(
            prompt=prompt,
            task_type=task_type,
            images=images,
            force_provider=force_provider,
            system_instruction=system_instruction,
            max_tokens=max_tokens,
            temperature=temperature
        )

    def chat_gemini(
        self,
        messages: List[Dict[str, Any]],
        api_key: Optional[str] = None,
        model: str = GEMINI_MODEL,
        temperature: float = 0.2,
        system_instruction: Optional[str] = None
    ) -> Dict[str, Any]:
        """Method wrapper for central chat_gemini with HTTP 429 exponential backoff."""
        return chat_gemini(
            messages=messages,
            api_key=api_key,
            model=model,
            temperature=temperature,
            system_instruction=system_instruction
        )

    def chat_direct_ollama(
        self,
        messages: List[Dict[str, Any]],
        model: str = "qwen2.5:3b",
        stream: bool = False
    ) -> Dict[str, Any]:
        """Direct fast Ollama chat routing bypassing tool/agent/ReAct loops."""
        payload = {
            "model": model,
            "messages": messages,
            "stream": stream
        }
        try:
            payload.setdefault("keep_alive", "2m")
            res = requests.post(f"{self.ollama_host}/api/chat", json=payload, timeout=45)
            if not res.ok:
                return {"error": f"Ollama error {res.status_code}: {res.text}"}
            data = res.json()
            msg = data.get("message", {})
            return {
                "role": "assistant",
                "content": msg.get("content", ""),
                "tool_calls": None
            }
        except Exception as exc:
            return {"error": f"Ollama direct chat exception: {exc}"}

    def chat_with_tools(
        self,
        messages: List[Dict[str, Any]],
        model: str = "qwen2.5:7b",
        stream: bool = False
    ) -> Dict[str, Any]:
        """
        Sends chat turn to Ollama with registered tool schemas.
        If the model requests tool calls, executes them and feeds results back.
        """
        tools = ToolRegistry.sanitize_tools_schema(ToolRegistry.get_openai_tools())
        payload = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "stream": False
        }

        try:
            payload.setdefault("keep_alive", "2m")
            res = requests.post(f"{self.ollama_host}/api/chat", json=payload, timeout=45)
            if not res.ok:
                return {"error": f"Ollama error {res.status_code}: {res.text}"}

            data = res.json()
            msg = data.get("message", {})
            tool_calls = msg.get("tool_calls")

            if not tool_calls:
                return {
                    "role": "assistant",
                    "content": msg.get("content", ""),
                    "tool_calls": None
                }

            executed_tools = []
            updated_messages = list(messages)
            updated_messages.append(msg)

            for tc in tool_calls:
                fn = tc.get("function", {})
                name = fn.get("name")
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}

                if not isinstance(name, str) or not ToolRegistry.get_tool(name):
                    print(f"[QA System] Trapped orphaned tool call: {name}")
                    tool_result = {
                        "status": "error",
                        "error": f"System error: The tool '{name}' is unavailable or deprecated in this architecture."
                    }
                else:
                    tool_result = ToolRegistry.execute_tool(name, args)

                executed_tools.append({"name": name, "args": args, "result": tool_result})

                updated_messages.append({
                    "role": "tool",
                    "name": name,
                    "content": json.dumps(tool_result, ensure_ascii=False)
                })

            followup_payload = {
                "model": model,
                "messages": updated_messages,
                "stream": False
            }
            followup_payload.setdefault("keep_alive", "2m")
            followup_res = requests.post(f"{self.ollama_host}/api/chat", json=followup_payload, timeout=45)
            if followup_res.ok:
                followup_data = followup_res.json()
                return {
                    "role": "assistant",
                    "content": followup_data.get("message", {}).get("content", ""),
                    "tool_executions": executed_tools
                }
            else:
                return {
                    "role": "assistant",
                    "content": f"Executed tools: {json.dumps(executed_tools, ensure_ascii=False)}",
                    "tool_executions": executed_tools
                }

        except Exception as exc:
            return {"error": f"Inference exception: {exc}"}


engine = LLMEngine()

import hashlib
import json
import logging
import math
from typing import Any, Dict, List, Optional
from app.config import get_settings

logger = logging.getLogger(__name__)


class LLMClient:
    """Modern Google Gemini client powered by the official `google-genai` SDK with explicit offline mock fallback."""

    def __init__(self):
        self.settings = get_settings()
        self._cached_key_fingerprint: Optional[str] = None
        self._cached_connected: Optional[bool] = None
        self._cached_message: str = "Not verified yet"

    def _fingerprint(self) -> str:
        s = get_settings()
        raw = f"{s.OFFLINE_MOCK_MODE}|{s.GEMINI_MODEL}|{s.GEMINI_API_KEY or ''}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def invalidate_status_cache(self):
        self._cached_key_fingerprint = None
        self._cached_connected = None
        self._cached_message = "Configuration updated; pending verification"

    def record_runtime_status(self, connected: bool, message: str):
        self._cached_key_fingerprint = self._fingerprint()
        self._cached_connected = connected
        self._cached_message = message

    def has_gemini_credentials(self) -> bool:
        self.settings = get_settings()
        return bool(self.settings.GEMINI_API_KEY and self.settings.GEMINI_API_KEY.strip())

    def has_openai_credentials(self) -> bool:
        self.settings = get_settings()
        return bool(self.settings.OPENAI_API_KEY and self.settings.OPENAI_API_KEY.strip())

    def is_live_gemini_available(self) -> bool:
        # Provider-agnostic on purpose: classification, RAG and embeddings always use Gemini,
        # even when the agent's tool loop is set to OpenAI. Only the key and offline mode matter here.
        self.settings = get_settings()
        if self.settings.OFFLINE_MOCK_MODE:
            return False
        return self.has_gemini_credentials()

    def is_live_openai_available(self) -> bool:
        self.settings = get_settings()
        if self.settings.OFFLINE_MOCK_MODE:
            return False
        if (self.settings.LLM_PROVIDER or "gemini").lower() != "openai":
            return False
        return bool(self.settings.OPENAI_API_KEY and self.settings.OPENAI_API_KEY.strip())

    def get_verified_status(self, force_check: bool = False) -> Dict[str, Any]:
        """Returns accurate Gemini connectivity status, probing once per config change if key is present."""
        self.settings = get_settings()
        model_name = self.settings.GEMINI_MODEL or "gemini-3.8-flash"

        if self.settings.OFFLINE_MOCK_MODE:
            return {
                "connected": False,
                "mode": "offline_mock",
                "model": model_name,
                "message": "Offline Mock Mode enabled in settings",
            }

        if not self.settings.GEMINI_API_KEY or not self.settings.GEMINI_API_KEY.strip():
            return {
                "connected": False,
                "mode": "not_configured",
                "model": model_name,
                "message": "GEMINI_API_KEY not configured (using Offline Mock)",
            }

        fp = self._fingerprint()
        if not force_check and self._cached_key_fingerprint == fp and self._cached_connected is not None:
            return {
                "connected": self._cached_connected,
                "mode": "gemini_live" if self._cached_connected else "gemini_error",
                "model": model_name,
                "message": self._cached_message,
            }

        if not force_check:
            return {
                "connected": False,
                "mode": "gemini_configured",
                "model": model_name,
                "message": "Configured; awaiting a successful request or an explicit connection check.",
            }
        res = self.test_connection()
        self.record_runtime_status(res["connected"], res["message"])
        return {
            "connected": res["connected"],
            "mode": "gemini_live" if res["connected"] else "gemini_error",
            "model": model_name,
            "message": res["message"],
        }

    def get_genai_client(self):
        from google import genai
        from google.genai import types
        self.settings = get_settings()
        if not self.settings.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY is not configured.")
        return genai.Client(
            api_key=self.settings.GEMINI_API_KEY.strip(),
            http_options=types.HttpOptions(
                timeout=self.settings.GEMINI_TIMEOUT_SECONDS * 1000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def get_openai_client(self):
        from openai import OpenAI
        self.settings = get_settings()
        if not self.settings.OPENAI_API_KEY:
            raise ValueError("OPENAI_API_KEY is not configured.")
        return OpenAI(
            api_key=self.settings.OPENAI_API_KEY.strip(),
            timeout=self.settings.OPENAI_TIMEOUT_SECONDS,
            max_retries=0,
        )

    def get_completion(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        temperature: float = 0.3,
    ) -> Dict[str, Any]:
        self.settings = get_settings()
        model_name = self.settings.GEMINI_MODEL or "gemini-3.8-flash"

        if self.is_live_gemini_available():
            try:
                from google.genai import types

                client = self.get_genai_client()
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        # temperature is accepted for backward compatibility but not sent:
                        # Google deprecated sampling parameters for Gemini 3.x models.
                    ),
                )
                text = (response.text or "").strip()
                if text:
                    self.record_runtime_status(True, f"Connected to {model_name}")
                    return {
                        "text": text,
                        "is_mock": False,
                        "model": model_name,
                        "error": None,
                    }
            except Exception as e:
                err_msg = f"{type(e).__name__}: {str(e)[:180]}"
                logger.warning(f"Gemini completion error on '{model_name}': {err_msg}")
                self.record_runtime_status(False, err_msg)
                return {
                    "text": self._offline_mock_completion(prompt, system_prompt),
                    "is_mock": True,
                    "model": "offline-mock",
                    "error": err_msg,
                }

        return {
            "text": self._offline_mock_completion(prompt, system_prompt),
            "is_mock": True,
            "model": "offline-mock",
            "error": None if self.settings.OFFLINE_MOCK_MODE else "GEMINI_API_KEY not configured",
        }

    def get_embedding(self, text: str, dimension: int = 1024) -> List[float]:
        self.settings = get_settings()
        emb_model = self.settings.EMBEDDING_MODEL or "gemini-embedding-001"

        if self.is_live_gemini_available():
            try:
                from google.genai import types

                client = self.get_genai_client()
                res = client.models.embed_content(
                    model=emb_model,
                    contents=text,
                    config=types.EmbedContentConfig(output_dimensionality=dimension),
                )
                if res.embeddings and res.embeddings[0].values:
                    return list(res.embeddings[0].values)
            except Exception as e:
                logger.warning(f"Gemini embedding error on '{emb_model}': {e}")

        return self._deterministic_fallback_embedding(text, dimension)

    def test_connection(self) -> Dict[str, Any]:
        self.settings = get_settings()
        if self.settings.OFFLINE_MOCK_MODE:
            return {
                "service": "Google Gemini (google-genai)",
                "connected": False,
                "message": "OFFLINE_MOCK_MODE=True is enabled. Disable it to test live Gemini API calls.",
            }
        if not self.settings.GEMINI_API_KEY:
            return {
                "service": "Google Gemini (google-genai)",
                "connected": False,
                "message": "GEMINI_API_KEY is not configured in .env.",
            }
        try:
            from google.genai import types

            model_name = self.settings.GEMINI_MODEL or "gemini-3.8-flash"
            client = self.get_genai_client()
            res = client.models.generate_content(
                model=model_name,
                contents="Reply with OK",
                config=types.GenerateContentConfig(
                    max_output_tokens=256,
                    thinking_config=types.ThinkingConfig(thinking_level="low"),
                ),
            )
            msg = f"Connected to Gemini model '{model_name}' successfully."
            self.record_runtime_status(True, msg)
            return {
                "service": "Google Gemini (google-genai)",
                "connected": True,
                "message": msg,
                "details": {"model": model_name, "sample": (res.text or "").strip()[:30]},
            }
        except Exception as e:
            msg = f"Gemini API handshake failed: {type(e).__name__}: {str(e)[:180]}"
            self.record_runtime_status(False, msg)
            return {
                "service": "Google Gemini (google-genai)",
                "connected": False,
                "message": msg,
            }

    def test_openai_connection(self) -> Dict[str, Any]:
        """Live, single-call handshake for the OpenAI provider. Only runs when explicitly triggered
        (POST /api/settings/test-connection with service="openai"), never automatically."""
        self.settings = get_settings()
        if self.settings.OFFLINE_MOCK_MODE:
            return {
                "service": "OpenAI (Responses API)",
                "connected": False,
                "message": "OFFLINE_MOCK_MODE=True is enabled. Disable it to test live OpenAI API calls.",
            }
        if not self.settings.OPENAI_API_KEY:
            return {
                "service": "OpenAI (Responses API)",
                "connected": False,
                "message": "OPENAI_API_KEY is not configured in .env.",
            }
        try:
            model_name = self.settings.OPENAI_MODEL or "gpt-6.1-terra"
            client = self.get_openai_client()
            res = client.responses.create(model=model_name, input="Reply with OK", store=False)
            sample = (getattr(res, "output_text", None) or "").strip()[:30]
            msg = f"Connected to OpenAI model '{model_name}' successfully."
            self.record_runtime_status(True, msg)
            return {
                "service": "OpenAI (Responses API)",
                "connected": True,
                "message": msg,
                "details": {"model": model_name, "sample": sample},
            }
        except Exception as e:
            msg = f"OpenAI API handshake failed: {type(e).__name__}: {str(e)[:180]}"
            self.record_runtime_status(False, msg)
            return {
                "service": "OpenAI (Responses API)",
                "connected": False,
                "message": msg,
            }

    @staticmethod
    def _deterministic_fallback_embedding(text: str, dimension: int = 1024) -> List[float]:
        h = hashlib.sha256(text.encode("utf-8")).digest()
        base_vals = [((b / 255.0) * 2.0 - 1.0) for b in h]
        repeat_count = (dimension // len(base_vals)) + 1
        vec = (base_vals * repeat_count)[:dimension]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    @staticmethod
    def _offline_mock_completion(prompt: str, system_prompt: str) -> str:
        return (
            "[OFFLINE MOCK RESPONSE] Thank you for contacting Customer Support. "
            "Your inquiry has been logged in simulated mode and routed according to our policy."
        )


llm_client = LLMClient()

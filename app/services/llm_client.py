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

    def is_live_gemini_available(self) -> bool:
        self.settings = get_settings()
        if self.settings.OFFLINE_MOCK_MODE:
            return False
        if (self.settings.LLM_PROVIDER or "gemini").lower() != "gemini":
            return False
        return bool(self.settings.GEMINI_API_KEY and self.settings.GEMINI_API_KEY.strip())

    def get_genai_client(self):
        from google import genai
        self.settings = get_settings()
        if not self.settings.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY is not configured.")
        return genai.Client(api_key=self.settings.GEMINI_API_KEY.strip())

    def get_completion(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        temperature: float = 0.3,
    ) -> Dict[str, Any]:
        """
        Generates text via Google Gemini (`google-genai`) or returns an explicitly labeled mock response.
        Returns: {"text": str, "is_mock": bool, "model": str, "error": Optional[str]}
        """
        self.settings = get_settings()
        model_name = self.settings.GEMINI_MODEL or "gemini-2.5-flash"

        if self.is_live_gemini_available():
            try:
                from google.genai import types

                client = self.get_genai_client()
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=temperature,
                    ),
                )
                text = (response.text or "").strip()
                if text:
                    return {
                        "text": text,
                        "is_mock": False,
                        "model": model_name,
                        "error": None,
                    }
            except Exception as e:
                logger.warning(f"Gemini completion error on '{model_name}': {e}")
                return {
                    "text": self._offline_mock_completion(prompt, system_prompt),
                    "is_mock": True,
                    "model": "offline-mock",
                    "error": str(e),
                }

        return {
            "text": self._offline_mock_completion(prompt, system_prompt),
            "is_mock": True,
            "model": "offline-mock",
            "error": None if self.settings.OFFLINE_MOCK_MODE else "GEMINI_API_KEY not configured",
        }

    def get_embedding(self, text: str, dimension: int = 1024) -> List[float]:
        """Generates dense text embeddings via `google-genai` or falls back to a normalized local vector."""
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

            model_name = self.settings.GEMINI_MODEL or "gemini-2.5-flash"
            client = self.get_genai_client()
            res = client.models.generate_content(
                model=model_name,
                contents="Reply with OK",
                config=types.GenerateContentConfig(max_output_tokens=8, temperature=0.0),
            )
            return {
                "service": "Google Gemini (google-genai)",
                "connected": True,
                "message": f"Connected to Gemini model '{model_name}' successfully.",
                "details": {"model": model_name, "sample": (res.text or "").strip()[:30]},
            }
        except Exception as e:
            return {
                "service": "Google Gemini (google-genai)",
                "connected": False,
                "message": f"Gemini API handshake failed: {type(e).__name__}: {str(e)[:180]}",
            }

    @staticmethod
    def _deterministic_fallback_embedding(text: str, dimension: int = 1024) -> List[float]:
        """Produces a unit-normalized deterministic vector of exact dimension for offline fallback."""
        h = hashlib.sha256(text.encode("utf-8")).digest()
        base_vals = [((b / 255.0) * 2.0 - 1.0) for b in h]
        repeat_count = (dimension // len(base_vals)) + 1
        vec = (base_vals * repeat_count)[:dimension]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    @staticmethod
    def _offline_mock_completion(prompt: str, system_prompt: str) -> str:
        if "classify" in system_prompt.lower() or "policy" in system_prompt.lower():
            p_lower = prompt.lower()
            if any(k in p_lower for k in ["sue", "legal", "unacceptable", "terrible", "complaint", "angry", "damaged", "manager"]):
                cat, prio = "Complaint", "High"
            elif any(k in p_lower for k in ["invoice", "receipt", "billing", "charge", "payment", "refund", "tax"]):
                cat, prio = "Billing", "Medium"
            elif any(k in p_lower for k in ["buy", "purchase", "price", "pricing", "quote", "sales", "demo", "license", "enterprise"]):
                cat, prio = "Sales", "High"
            elif any(k in p_lower for k in ["broken", "error", "bug", "crash", "issue", "help", "how to", "install", "login", "timeout"]):
                cat, prio = "Support", "Medium"
            else:
                cat, prio = "Other", "Low"

            return json.dumps(
                {
                    "category": cat,
                    "secondary_category": None,
                    "confidence": 0.85,
                    "summary": prompt[:80],
                    "reasoning": f"[OFFLINE MOCK] Keyword policy match for {cat}.",
                    "sentiment": "Negative" if cat == "Complaint" else "Positive" if cat == "Sales" else "Neutral",
                    "priority": prio,
                    "human_escalation_required": (cat == "Complaint"),
                }
            )

        return (
            "[OFFLINE MOCK RESPONSE] Thank you for contacting Customer Support. "
            "Your inquiry has been logged in simulated mode and routed according to our policy."
        )


llm_client = LLMClient()

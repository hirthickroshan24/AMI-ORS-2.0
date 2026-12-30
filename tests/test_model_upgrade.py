"""Phase 1 regression tests: Gemini 3.8 Flash default, embedding model unchanged, no sampling params sent."""

from pathlib import Path
from types import SimpleNamespace

from google.genai import types

from app.config import Settings
import sys

import app.services.llm_client  # ensure the module is loaded
from app.services.llm_client import LLMClient

llm_module = sys.modules["app.services.llm_client"]

ROOT = Path(__file__).resolve().parents[1]


def test_default_gemini_model_is_verified_flash_model():
    assert Settings.model_fields["GEMINI_MODEL"].default == "gemini-3.8-flash"


def test_embedding_model_is_unchanged():
    assert Settings.model_fields["EMBEDDING_MODEL"].default == "gemini-embedding-001"


def test_env_example_uses_new_model_and_keeps_embedding_model():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "GEMINI_MODEL=gemini-3.8-flash" in text
    assert "EMBEDDING_MODEL=gemini-embedding-001" in text
    assert "gemini-2.5-flash" not in text


def test_dashboard_model_options_do_not_offer_shutdown_models():
    html = (ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'value="gemini-3.8-flash"' in html
    assert 'value="gemini-2.0-flash"' not in html


def _live_client(monkeypatch, captured):
    """Build an LLMClient whose Gemini path is live, with a fake SDK client that records each call."""
    settings = Settings(
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY="test-key-not-real",
        GEMINI_MODEL="gemini-3.8-flash",
        OFFLINE_MOCK_MODE=False,
    )
    monkeypatch.setattr(llm_module, "get_settings", lambda: settings)

    def generate_content(model, contents, config):
        captured.append({"model": model, "config": config})
        return SimpleNamespace(text="OK")

    client = LLMClient()
    monkeypatch.setattr(client, "get_genai_client", lambda: SimpleNamespace(
        models=SimpleNamespace(generate_content=generate_content)))
    return client


def test_completion_uses_new_model_and_sends_no_temperature(monkeypatch):
    captured = []
    client = _live_client(monkeypatch, captured)
    result = client.get_completion(prompt="hi", system_prompt="sys", temperature=0.3)
    assert result["is_mock"] is False
    assert captured[0]["model"] == "gemini-3.8-flash"
    assert captured[0]["config"].temperature is None
    assert captured[0]["config"].system_instruction == "sys"


def test_connection_check_uses_new_model_with_low_thinking(monkeypatch):
    captured = []
    client = _live_client(monkeypatch, captured)
    result = client.test_connection()
    assert result["connected"] is True
    assert captured[0]["model"] == "gemini-3.8-flash"
    assert captured[0]["config"].temperature is None
    assert captured[0]["config"].thinking_config.thinking_level == types.ThinkingLevel.LOW

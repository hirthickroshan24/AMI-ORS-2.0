"""Phase 2 regression tests: OpenAI as a fully independent agent provider.

Mirrors the existing Gemini tool-loop tests (tests/test_chat_experience.py,
tests/test_local_fallback.py) but mocks the OpenAI Responses API instead of the
Gemini SDK. No real network or API key is used; llm_client.get_openai_client is
monkeypatched, exactly like the existing tests monkeypatch get_genai_client.
"""

import json
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from app.agent.support_agent import support_agent
from app.config import Settings
from app.database import db_manager
from app.main import app
from app.models import ChatRequest
from app.services.llm_client import llm_client


def request(message, session="openai-chat", email="alex@example.com", request_id=None):
    kwargs = dict(message=message, session_id=session, user_name="Alex Rivera", user_email=email)
    if request_id:
        kwargs["request_id"] = request_id
    return ChatRequest(**kwargs)


def payload(message, request_id="openai-request-1", session="openai-http"):
    return {"message": message, "user_name": "Alex Rivera", "user_email": "alex@example.com",
            "session_id": session, "request_id": request_id}


class FakeOpenAIClient:
    """Mimics openai.OpenAI enough for the agent loop: .with_options(...).responses.create(...)."""

    def __init__(self, generate):
        self._generate = generate

    def with_options(self, **_kwargs):
        return self

    @property
    def responses(self):
        return SimpleNamespace(create=self._generate)


def message_output(text):
    return SimpleNamespace(type="message", content=[SimpleNamespace(type="output_text", text=text)])


def function_call_output(name, args, call_id="call_1"):
    return SimpleNamespace(type="function_call", name=name, arguments=json.dumps(args), call_id=call_id)


def use_openai(monkeypatch, client):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "get_openai_client", lambda: client)
    monkeypatch.setattr(llm_client, "record_runtime_status", lambda *a, **kw: None)


def test_default_openai_model_and_fallback_flag():
    assert Settings.model_fields["OPENAI_MODEL"].default == "gpt-6.1-terra"
    assert Settings.model_fields["AI_FALLBACK_ENABLED"].default is False


def test_openai_simple_reply_no_tool_call(monkeypatch):
    def generate(**_kwargs):
        return SimpleNamespace(output=[message_output("Hello Alex, how can I help?")])

    use_openai(monkeypatch, FakeOpenAIClient(generate))
    result = support_agent.run(request("Can you explain your service?"))
    assert not result.is_mock
    assert result.reply.strip() == "Hello Alex, how can I help?"
    assert result.execution_mode == "openai_agent"


def test_openai_tool_calling_creates_ticket_once(monkeypatch):
    calls = {"n": 0}

    def generate(**_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return SimpleNamespace(output=[function_call_output(
                "create_or_update_ticket",
                {"category": "Support", "priority": "Medium", "sentiment": "Neutral",
                 "summary": "Cannot log in", "reasoning": "Account access issue."},
            )])
        if calls["n"] == 2:
            return SimpleNamespace(output=[function_call_output(
                "route_to_department", {"departments": ["Support"], "summary": "Account access issue."},
                call_id="call_2",
            )])
        return SimpleNamespace(output=[message_output("Your ticket has been logged with Support.")])

    use_openai(monkeypatch, FakeOpenAIClient(generate))
    result = support_agent.run(request("I cannot log in to my account."))
    assert not result.is_mock
    assert result.ticket_logged
    assert result.category == "Support"
    saved = db_manager.get_enquiry(result.enquiry_id)
    assert saved["execution_mode"] == "openai_agent"
    assert len(db_manager.list_enquiries()) == 1


@pytest.mark.parametrize("make_error", [
    lambda: openai.RateLimitError(
        "rate limited",
        response=httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
        body=None,
    ),
    lambda: openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
    lambda: openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
])
def test_openai_transient_failure_falls_back_locally_without_duplicate_ticket(monkeypatch, make_error):
    def generate(**_kwargs):
        raise make_error()

    use_openai(monkeypatch, FakeOpenAIClient(generate))
    with TestClient(app) as client:
        first = client.post("/api/chat", json=payload("I was charged twice for my subscription."))
        replay = client.post("/api/chat", json=payload("I was charged twice for my subscription."))
    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    data = first.json()
    assert data["execution_mode"] == "local_fallback" and not data["is_mock"]
    assert data["ticket_logged"]
    assert len(db_manager.list_enquiries()) == 1


def test_provider_dispatch_does_not_touch_gemini_when_openai_selected(monkeypatch):
    def generate(**_kwargs):
        return SimpleNamespace(output=[message_output("Hi from OpenAI.")])

    use_openai(monkeypatch, FakeOpenAIClient(generate))
    monkeypatch.setattr(
        llm_client, "get_genai_client",
        lambda: (_ for _ in ()).throw(AssertionError("Gemini client should not be used when LLM_PROVIDER=openai")),
    )
    result = support_agent.run(request("Can you tell me about pricing?"))
    assert not result.is_mock
    assert result.execution_mode == "openai_agent"


def test_default_provider_is_still_gemini_without_llm_provider_set(monkeypatch):
    # conftest.py sets LLM_PROVIDER=gemini for every test; OPENAI_API_KEY alone must not switch providers.
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    assert llm_client.is_live_openai_available() is False


def test_openai_test_connection_without_key_makes_no_api_call():
    # No OPENAI_API_KEY and OFFLINE_MOCK_MODE=True (the conftest default): must not attempt a real call.
    result = llm_client.test_openai_connection()
    assert result["connected"] is False
    assert "OFFLINE_MOCK_MODE" in result["message"]


def test_settings_endpoint_exposes_openai_fields_without_key_values():
    with TestClient(app) as client:
        res = client.get("/api/settings")
    assert res.status_code == 200
    data = res.json()
    assert data["LLM_PROVIDER"] == "gemini"
    assert "OPENAI_API_KEY_SET" in data and "OPENAI_API_KEY" not in data
    assert data["OPENAI_MODEL"] == "gpt-6.1-terra"


def test_settings_endpoint_rejects_invalid_provider():
    with TestClient(app) as client:
        res = client.post("/api/settings", json={"settings": {"LLM_PROVIDER": "anthropic"}})
    assert res.status_code == 400

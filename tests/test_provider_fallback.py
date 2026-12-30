"""Phase 3 tests: optional automatic fallback between Gemini and OpenAI.

All provider calls are fakes (no network, no API keys, no billing). The Gemini SDK
client and the OpenAI client are monkeypatched at the same seams the existing tests use.
"""

import json
import time
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from app.agent.support_agent import (
    AgentServiceError,
    _classify_provider_failure,
    support_agent,
)
from app.agent.tools import AgentRunContext
from app.config import get_settings
from app.database import db_manager
from app.main import app
from app.models import ChatRequest
from app.services.llm_client import llm_client

MESSAGE = "I cannot log in to my account."
REQUEST = httpx.Request("POST", "https://api.openai.com/v1/responses")


# ---------- fakes ----------

class Script:
    """Returns the next step each call. Exception instances are raised; the last step repeats."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = 0

    def __call__(self, *_args, **_kwargs):
        self.calls += 1
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, BaseException):
            raise step
        return step


class FakeOpenAIClient:
    def __init__(self, script):
        self.responses = SimpleNamespace(create=script)

    def with_options(self, **_kwargs):
        return self


class GeminiError(Exception):
    def __init__(self, code):
        super().__init__(f"gemini error {code}")
        self.code = code


def g_text(text):
    part = SimpleNamespace(text=text, function_call=None, thought=False)
    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[part]))])


def g_call(name, args, call_id="g-1"):
    fc = SimpleNamespace(name=name, args=args, id=call_id)
    part = SimpleNamespace(text=None, function_call=fc, thought=False)
    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[part]))])


def o_text(text):
    return SimpleNamespace(output=[SimpleNamespace(
        type="message", content=[SimpleNamespace(type="output_text", text=text)])])


def o_call(name, args, call_id="o-1"):
    return SimpleNamespace(output=[SimpleNamespace(
        type="function_call", name=name, arguments=json.dumps(args), call_id=call_id)])


def o_error(kind):
    if kind == "timeout":
        return openai.APITimeoutError(request=REQUEST)
    if kind == "rate_limit":
        return openai.RateLimitError("rate limited", response=httpx.Response(429, request=REQUEST), body=None)
    if kind == "unavailable":
        return openai.InternalServerError("unavailable", response=httpx.Response(503, request=REQUEST), body=None)
    if kind == "connection":
        return openai.APIConnectionError(request=REQUEST)
    if kind == "auth":
        return openai.AuthenticationError("bad key", response=httpx.Response(401, request=REQUEST), body=None)
    if kind == "invalid":
        return openai.BadRequestError("bad request", response=httpx.Response(400, request=REQUEST), body=None)
    raise ValueError(kind)


TICKET_ARGS = {"category": "Support", "priority": "Medium", "sentiment": "Neutral",
               "summary": "Cannot log in", "reasoning": "Account access issue."}
ROUTE_ARGS = {"departments": ["Support"], "summary": "Account access issue."}
ESCALATE_ARGS = {"reason": "Customer asked for a manager.", "urgency": "High"}


def configure(monkeypatch, *, primary="gemini", gemini=None, openai_script=None,
              fallback=True, gemini_key=True, openai_key=True, offline=False):
    """Set env + fake clients. Returns (gemini_script, openai_script)."""
    gemini = gemini or Script(g_text("Gemini reply."))
    openai_script = openai_script or Script(o_text("OpenAI reply."))
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "True" if offline else "False")
    monkeypatch.setenv("LLM_PROVIDER", primary)
    monkeypatch.setenv("GEMINI_API_KEY", "placeholder-gemini" if gemini_key else "")
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-openai" if openai_key else "")
    monkeypatch.setenv("AI_FALLBACK_ENABLED", "True" if fallback else "False")
    monkeypatch.setattr(llm_client, "get_genai_client",
                        lambda: SimpleNamespace(models=SimpleNamespace(generate_content=gemini)))
    monkeypatch.setattr(llm_client, "get_openai_client", lambda: FakeOpenAIClient(openai_script))
    monkeypatch.setattr(llm_client, "record_runtime_status", lambda *a, **kw: None)
    return gemini, openai_script


def chat(request_id, message=MESSAGE, session="fallback-session"):
    with TestClient(app) as client:
        return client.post("/api/chat", json={
            "message": message, "user_name": "Alex Rivera", "user_email": "alex@example.com",
            "session_id": session, "request_id": request_id,
        })


# ---------- 1-2: primary success ----------

def test_gemini_primary_success_reports_provider_and_no_fallback(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini")
    res = chat("fb-gemini-ok")
    assert res.status_code == 200
    body = res.json()
    assert body["provider_used"] == "gemini" and body["primary_provider"] == "gemini"
    assert body["fallback_used"] is False and body["fallback_reason"] is None
    assert gemini.calls == 1 and openai_script.calls == 0


def test_openai_primary_success_reports_provider_and_no_fallback(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="openai")
    res = chat("fb-openai-ok")
    assert res.status_code == 200
    body = res.json()
    assert body["provider_used"] == "openai" and body["primary_provider"] == "openai"
    assert body["fallback_used"] is False
    assert openai_script.calls == 1 and gemini.calls == 0


# ---------- 3-4: recoverable failure with successful fallback ----------

def test_gemini_rate_limit_falls_back_to_openai(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini",
                                      gemini=Script(GeminiError(429)),
                                      openai_script=Script(o_text("Answered by OpenAI.")))
    body = chat("fb-g-to-o").json()
    assert body["provider_used"] == "openai" and body["primary_provider"] == "gemini"
    assert body["fallback_used"] is True and body["fallback_reason"] == "rate_limit"
    assert "Answered by OpenAI." in body["reply"]
    assert gemini.calls == 1 and openai_script.calls == 1


@pytest.mark.parametrize("kind", ["timeout", "connection", "unavailable"])
def test_openai_recoverable_failure_falls_back_to_gemini(monkeypatch, kind):
    gemini, openai_script = configure(monkeypatch, primary="openai",
                                      openai_script=Script(o_error(kind)),
                                      gemini=Script(g_text("Answered by Gemini.")))
    body = chat(f"fb-o-to-g-{kind}").json()
    assert body["provider_used"] == "gemini" and body["primary_provider"] == "openai"
    assert body["fallback_used"] is True
    assert body["fallback_reason"] == {"timeout": "timeout", "connection": "connection",
                                       "unavailable": "unavailable"}[kind]
    assert "Answered by Gemini." in body["reply"]
    assert openai_script.calls == 1 and gemini.calls == 1


# ---------- 5: fallback disabled ----------

def test_fallback_disabled_makes_no_secondary_call(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini", fallback=False,
                                      gemini=Script(GeminiError(429)))
    res = chat("fb-disabled")
    assert openai_script.calls == 0
    assert gemini.calls == 1
    body = res.json() if res.status_code == 200 else {}
    assert body.get("fallback_used", False) is False
    assert body.get("provider_used") in (None, "gemini")


# ---------- 6: both providers failing ----------

def test_both_providers_failing_is_bounded_and_honest(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini",
                                      gemini=Script(GeminiError(503)),
                                      openai_script=Script(o_error("timeout")))
    res = chat("fb-both-fail")
    # Each provider was tried exactly once: no retry loop.
    assert gemini.calls == 1 and openai_script.calls == 1
    body = res.json() if res.status_code == 200 else {}
    saved_count = len(db_manager.list_enquiries())
    if body.get("ticket_logged"):
        # Only the existing local-fallback path may save a ticket, and then the response must say so.
        assert body["execution_mode"] == "local_fallback"
        assert saved_count == 1
    else:
        assert saved_count == 0
    assert body.get("provider_used") is None  # no provider answered


def test_both_failing_without_request_id_does_not_claim_a_ticket(monkeypatch):
    configure(monkeypatch, primary="gemini", gemini=Script(GeminiError(503)),
              openai_script=Script(o_error("timeout")))
    with TestClient(app) as client:
        res = client.post("/api/chat", json={"message": MESSAGE, "user_name": "Alex Rivera",
                                              "user_email": "alex@example.com", "session_id": "no-rid"})
    assert res.status_code != 200
    assert len(db_manager.list_enquiries()) == 0


# ---------- 7: missing secondary credentials ----------

def test_missing_secondary_credentials_skips_fallback(monkeypatch):
    def forbidden_client():
        raise AssertionError("OpenAI must not be contacted without credentials")

    gemini, _ = configure(monkeypatch, primary="gemini", gemini=Script(GeminiError(429)), openai_key=False)
    monkeypatch.setattr(llm_client, "get_openai_client", forbidden_client)
    res = chat("fb-no-openai-key")
    assert gemini.calls == 1
    body = res.json() if res.status_code == 200 else {}
    assert body.get("fallback_used", False) is False


# ---------- 8: auth and invalid-request errors never fall back ----------

@pytest.mark.parametrize("code", [401, 400])
def test_gemini_auth_or_invalid_request_never_falls_back(monkeypatch, code):
    gemini, openai_script = configure(monkeypatch, primary="gemini", gemini=Script(GeminiError(code)))
    chat(f"fb-noretry-{code}")
    assert gemini.calls == 1
    assert openai_script.calls == 0


def test_openai_auth_error_never_falls_back(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="openai", openai_script=Script(o_error("auth")))
    chat("fb-openai-auth")
    assert openai_script.calls == 1
    assert gemini.calls == 0


@pytest.mark.parametrize("exc, expected", [
    (o_error("timeout"), "timeout"), (o_error("rate_limit"), "rate_limit"),
    (o_error("unavailable"), "unavailable"), (o_error("connection"), "connection"),
    (o_error("auth"), "auth"), (o_error("invalid"), "invalid_request"),
    (GeminiError(429), "rate_limit"), (GeminiError(503), "unavailable"),
    (GeminiError(401), "auth"), (GeminiError(400), "invalid_request"),
    (TimeoutError("slow"), "timeout"), (AgentServiceError(kind="empty_response"), "other"),
    (AgentServiceError(timed_out=True), "timeout"),
])
def test_failure_classification(exc, expected):
    assert _classify_provider_failure(exc) == expected


# ---------- 9: timeout / rate-limit budget ----------

def test_no_fallback_when_time_budget_is_nearly_exhausted(monkeypatch):
    configure(monkeypatch, primary="gemini")
    ctx = AgentRunContext(ChatRequest(message=MESSAGE, session_id="budget", user_name="A", user_email="a@example.com"),
                          execution_mode="gemini_agent")
    reason = support_agent._fallback_reason(TimeoutError("slow"), ctx, "gemini", time.monotonic() + 1)
    assert reason is None


# ---------- 10-12: no duplicates, failure after persistence ----------

def test_no_duplicate_ticket_when_primary_fails_after_saving(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="openai", openai_script=Script(
        o_call("create_or_update_ticket", TICKET_ARGS, "o-1"),
        o_error("timeout"),
    ))
    res = chat("fb-after-save")
    assert gemini.calls == 0, "fallback must not run once a ticket is saved"
    assert res.status_code == 200
    body = res.json()
    assert body["ticket_logged"] is True
    assert body["fallback_used"] is False
    assert len([e for e in db_manager.list_enquiries() if e["enquiry_id"] == body["enquiry_id"]]) == 1


def test_no_duplicate_escalation_or_email_after_saved_actions(monkeypatch):
    gemini, _ = configure(monkeypatch, primary="openai", openai_script=Script(
        o_call("create_or_update_ticket", TICKET_ARGS, "o-1"),
        o_call("route_to_department", ROUTE_ARGS, "o-2"),
        o_call("escalate_to_human", ESCALATE_ARGS, "o-3"),
        o_error("timeout"),
    ))
    body = chat("fb-after-escalate").json()
    eid = body["enquiry_id"]
    assert gemini.calls == 0
    assert db_manager.get_escalation(eid) is not None
    assert len([x for x in db_manager.list_escalations() if x["enquiry_id"] == eid]) == 1
    emails = [e for e in db_manager.list_email_logs(limit=500) if e.get("enquiry_id") == eid]
    # One routing action notifies its recipients once each. A second provider must not re-send.
    recipients = [e["recipient"] for e in emails]
    assert len(recipients) == len(set(recipients)) and len(recipients) >= 1


def test_failure_after_persistence_returns_saved_ticket_without_switching(monkeypatch):
    gemini, _ = configure(monkeypatch, primary="gemini", gemini=Script(
        g_call("create_or_update_ticket", TICKET_ARGS, "g-1"),
        GeminiError(503),
    ))
    res = chat("fb-gemini-after-save")
    assert res.status_code == 200
    body = res.json()
    assert body["ticket_logged"] is True and body["fallback_used"] is False
    assert body["provider_used"] == "gemini"


# ---------- 13: fallback before persistence creates exactly one ticket ----------

def test_fallback_before_persistence_creates_exactly_one_ticket(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini",
                                      gemini=Script(GeminiError(503)),
                                      openai_script=Script(
                                          o_call("create_or_update_ticket", TICKET_ARGS, "o-1"),
                                          o_call("route_to_department", ROUTE_ARGS, "o-2"),
                                          o_text("Your ticket is logged with Support."),
                                      ))
    body = chat("fb-once-0001").json()
    assert body["fallback_used"] is True and body["provider_used"] == "openai"
    assert body["ticket_logged"] is True
    assert len([e for e in db_manager.list_enquiries() if e["enquiry_id"] == body["enquiry_id"]]) == 1
    assert len(db_manager.list_enquiries()) == 1


# ---------- 14: offline mock mode ----------

def test_offline_mock_mode_never_calls_a_provider(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini", offline=True)
    body = chat("fb-offline").json()
    assert gemini.calls == 0 and openai_script.calls == 0
    assert body["is_mock"] is True
    assert body["provider_used"] is None and body["fallback_used"] is False


# ---------- 15: metadata persistence and replay ----------

def test_fallback_metadata_is_stored_and_replayed_without_new_calls(monkeypatch):
    gemini, openai_script = configure(monkeypatch, primary="gemini",
                                      gemini=Script(GeminiError(429)),
                                      openai_script=Script(o_text("Replayed answer.")))
    first = chat("fb-replay").json()
    calls_after_first = (gemini.calls, openai_script.calls)
    second = chat("fb-replay").json()
    assert second == first
    assert (gemini.calls, openai_script.calls) == calls_after_first
    assert first["fallback_reason"] == "rate_limit" and first["primary_provider"] == "gemini"


# ---------- 16: dashboard and API compatibility ----------

def test_health_and_settings_expose_fallback_state_without_secrets(monkeypatch):
    configure(monkeypatch, primary="gemini")
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        settings_view = client.get("/api/settings").json()
    assert health["ai_fallback_enabled"] is True
    assert "ai_fallback_enabled" in health and "openai_configured" in health
    assert settings_view["AI_FALLBACK_ENABLED"] is True
    serialized = json.dumps([health, settings_view])
    assert "placeholder-openai" not in serialized and "placeholder-gemini" not in serialized


def test_settings_rejects_invalid_fallback_value_before_writing(monkeypatch):
    configure(monkeypatch, primary="gemini")
    with TestClient(app) as client:
        res = client.post("/api/settings", json={"settings": {"AI_FALLBACK_ENABLED": "maybe"}})
    assert res.status_code == 400


# ---------- regression for the Phase 2 gating bug ----------

def test_gemini_auxiliary_services_stay_live_when_agent_is_openai(monkeypatch):
    configure(monkeypatch, primary="openai")
    assert llm_client.is_live_gemini_available() is True
    assert llm_client.is_live_openai_available() is True

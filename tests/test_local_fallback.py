"""Local policy fallback with an in-process Gemini transport and isolated SQLite."""

import smtplib
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types

from app.database import db_manager
from app.agent.tools import kb_tool
from app.main import app
from app.services.llm_client import llm_client
from app.services.notification_service import notification_service


@pytest.fixture
def unavailable(monkeypatch):
    calls = []
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setenv("EMAIL_MODE", "smtp")
    monkeypatch.setenv("SMTP_USER", "test-placeholder")
    monkeypatch.setenv("SMTP_PASSWORD", "test-placeholder")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "test-placeholder")
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **kw: pytest.fail("Unexpected SMTP delivery"))

    def handler(request):
        calls.append(1)
        code = failure_code[0]
        return httpx.Response(code, json={"error": {"code": code, "message": "Synthetic failure"}})

    failure_code = [504]
    sdk = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    yield calls, failure_code
    sdk.close()


def payload(message, request_id="fallback-request-123"):
    return {"message": message, "user_name": "Synthetic", "user_email": "synthetic@example.invalid",
            "session_id": "fallback-session", "request_id": request_id}


@pytest.mark.parametrize("code", [429, 503, 504])
@pytest.mark.parametrize("message,category,secondary,departments,review", [
    ("My dashboard is slow.", "Support", None, ("Technical Support",), False),
    ("I was charged twice.", "Billing", None, ("Billing & Finance",), True),
    ("I want to speak to a manager.", "Complaint", None, ("Customer Relations",), True),
    ("I cannot log in and I was charged twice.", "Support", "Billing", ("Technical Support", "Billing & Finance"), True),
])
def test_transient_fallback_records_one_ticket_and_only_simulated_notifications(
        unavailable, code, message, category, secondary, departments, review):
    calls, failure_code = unavailable
    failure_code[0] = code
    with TestClient(app) as client:
        first = client.post("/api/chat", json=payload(message))
        replay = client.post("/api/chat", json=payload(message))
    assert first.status_code == replay.status_code == 200 and first.json() == replay.json()
    data = first.json()
    assert data["execution_mode"] == "local_fallback" and not data["is_mock"]
    assert data["ticket_logged"] and data["category"] == category and data["secondary_category"] == secondary
    assert data["human_escalation_required"] == review
    saved = db_manager.get_enquiry(data["enquiry_id"])
    assert saved["category"] == category and saved["execution_mode"] == "local_fallback"
    assert all(d in saved["routed_to"] for d in departments)
    assert bool(db_manager.get_escalation(data["enquiry_id"])) == review
    assert "Simulated Mock Mode" in data["reply"] and "no real email sent" in data["reply"]
    assert len(calls) == 1 and len(db_manager.list_enquiries()) == 1
    with db_manager._connect() as conn:
        rows = conn.execute("SELECT mode, status FROM email_logs WHERE enquiry_id=?", (data["enquiry_id"],)).fetchall()
    assert len(rows) == 1 + len(departments) and all(tuple(r) == ("mock", "simulated") for r in rows)


def test_sales_uses_local_citations_without_creating_ticket(unavailable):
    with TestClient(app) as client:
        result = client.post("/api/chat", json=payload("Show me your pricing plans."))
    assert result.status_code == 200
    data = result.json()
    assert data["execution_mode"] == "local_fallback" and data["category"] == "Sales"
    assert not data["ticket_logged"] and not db_manager.list_enquiries()
    assert data["retrieved_sources"] and "pricing" in data["retrieved_sources"][0]["source"].lower()
    assert data["retrieved_sources"][0]["text"] in data["reply"]


@pytest.mark.parametrize("message", ["How do I reset my password?", "What is your policy for duplicate charges?"])
def test_informational_questions_do_not_create_tickets(unavailable, message):
    with TestClient(app) as client:
        response = client.post("/api/chat", json=payload(message))
    assert response.status_code == 200 and response.json()["execution_mode"] == "local_fallback"
    assert not response.json()["ticket_logged"] and not db_manager.list_enquiries()


def test_unrelated_local_source_is_not_cited(unavailable, monkeypatch):
    monkeypatch.setattr(kb_tool, "_local_search", lambda *a, **kw: [{
        "source": "unrelated", "section": "Shipping", "text": "Shipping takes two days.", "score": 0.99,
    }])
    with TestClient(app) as client:
        response = client.post("/api/chat", json=payload("Show me your pricing plans."))
    assert response.status_code == 200 and not response.json()["retrieved_sources"]
    assert "Shipping takes" not in response.json()["reply"] and not db_manager.list_enquiries()


def test_mutating_fallback_requires_reusable_submission_id(unavailable):
    data = payload("My dashboard is slow.")
    del data["request_id"]
    with TestClient(app) as client:
        response = client.post("/api/chat", json=data)
    assert response.status_code == 504 and response.json()["submission_state"] == "not_saved"
    assert not db_manager.list_enquiries()


@pytest.mark.parametrize("message", ["Help", "I was not charged twice.", "What if I was charged twice?",
                                     "I don't want to speak to a manager.", "Something is wrong."])
def test_ambiguous_or_negated_requests_do_not_create_tickets(unavailable, message):
    with TestClient(app) as client:
        result = client.post("/api/chat", json=payload(message))
        replay = client.post("/api/chat", json=payload(message))
    assert result.status_code == replay.status_code == 504
    assert result.json()["submission_state"] == "not_saved" and not db_manager.list_enquiries()


def test_fallback_does_not_claim_failed_escalation(unavailable, monkeypatch):
    monkeypatch.setattr(db_manager, "create_escalation", lambda **kw: (_ for _ in ()).throw(RuntimeError("synthetic")))
    with TestClient(app) as client:
        result = client.post("/api/chat", json=payload("I want to speak to a manager."))
        replay = client.post("/api/chat", json=payload("I want to speak to a manager."))
    assert result.status_code == replay.status_code == 200 and result.json() == replay.json()
    data = result.json()
    assert data["ticket_logged"] and not data["human_escalation_required"]
    assert "Human review has not been confirmed" in data["reply"] and not db_manager.list_escalations()
    assert data["agent_steps"][-1]["tool_output"]["partial"]


def test_notification_failure_is_reported_without_retry(unavailable, monkeypatch):
    monkeypatch.setattr(notification_service, "notify_department", lambda *a, **kw: {
        "sent": False, "simulated": False, "mode": "smtp"})
    with TestClient(app) as client:
        first = client.post("/api/chat", json=payload("My dashboard is slow."))
        replay = client.post("/api/chat", json=payload("My dashboard is slow."))
    assert first.status_code == replay.status_code == 200 and first.json() == replay.json()
    assert "notification failed" in first.json()["reply"]
    assert first.json()["agent_steps"][-1]["tool_output"]["partial"]
    assert len(db_manager.list_enquiries()) == 1


def test_concurrent_submission_does_not_repeat_fallback(unavailable, monkeypatch):
    entered, release = Event(), Event()
    from app.agent import support_agent
    original = support_agent._run_local_fallback

    def wait_for_release(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(support_agent, "_run_local_fallback", wait_for_release)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, "/api/chat", json=payload("My dashboard is slow."))
        assert entered.wait(10)
        try:
            concurrent = client.post("/api/chat", json=payload("My dashboard is slow."))
            assert concurrent.status_code == 409
        finally:
            release.set()
        result = first.result(timeout=10)
        replay = client.post("/api/chat", json=payload("My dashboard is slow."))
    assert result.status_code == replay.status_code == 200 and result.json() == replay.json()
    assert len(db_manager.list_enquiries()) == 1

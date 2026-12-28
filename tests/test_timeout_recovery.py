import json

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
from app.services.router import category_router


def model_parts(parts):
    return httpx.Response(200, json={"candidates": [{
        "content": {"role": "model", "parts": parts}, "finishReason": "STOP"
    }]})


def gateway_timeout():
    return httpx.Response(504, json={"error": {
        "code": 504, "status": "GATEWAY_TIMEOUT", "message": "Test timeout"
    }})


@pytest.mark.parametrize("outcome", ["timeout", "success", "before_save", "before_503", "before_429",
                                     "without_route", "quota", "unavailable", "delivery_failed"])
@pytest.mark.parametrize("multi", [False, True])
def test_generation_failure_respects_completed_actions(monkeypatch, outcome, multi):
    calls, routes = [], []
    original_route = category_router.route_and_notify

    def route_once(*args, **kwargs):
        routes.append(1)
        result = original_route(*args, **kwargs)
        if outcome == "delivery_failed":
            result["dispatches"] = [{"sent": False, "simulated": False, "mode": "smtp"}]
        return result

    def handler(req):
        calls.append(json.loads(req.content))
        if outcome in ("before_503", "before_429") or len(calls) > 1 and outcome == "unavailable":
            code = 429 if outcome == "before_429" else 503
            return httpx.Response(code, json={"error": {"code": code, "message": "Test unavailable"}})
        if outcome == "before_save" or len(calls) > 1 and outcome in ("timeout", "without_route", "delivery_failed"):
            return gateway_timeout()
        if len(calls) > 1 and outcome == "quota":
            return httpx.Response(429, json={"error": {"code": 429, "message": "Test quota"}})
        if len(calls) > 1:
            return model_parts([{"text": "The generated response is available."}])
        category = "Support" if multi else "Billing"
        args = {"category": category, "priority": "Medium", "sentiment": "Neutral",
                "confidence": 0.9, "summary": "Customer enquiry", "reasoning": "Test enquiry"}
        if multi:
            args["secondary_category"] = "Billing"
        parts = [{"functionCall": {"id": "create", "name": "create_or_update_ticket", "args": args}}]
        if outcome != "without_route":
            parts.append({"functionCall": {"id": "route", "name": "route_to_department",
                "args": {"departments": [category], "summary": "Customer enquiry"}}})
        return model_parts(parts)

    sdk = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    monkeypatch.setattr(category_router, "route_and_notify", route_once)
    if outcome == "delivery_failed":
        monkeypatch.setattr(notification_service, "send_general_notification",
                            lambda *a, **kw: {"sent": True, "simulated": False})
    payload = {"message": ("The dashboard is slow and my invoice is incorrect." if multi else
                           "Please check my invoice."), "user_name": "Synthetic",
               "user_email": "synthetic@example.invalid", "request_id": "timeout-test-123"}
    try:
        with TestClient(app) as client:
            response = client.post("/api/chat", json=payload)
            replay = client.post("/api/chat", json=payload)
    finally:
        sdk.close()
    if outcome in ("timeout", "success", "delivery_failed", "without_route", "quota", "unavailable"):
        assert response.status_code == replay.status_code == 200
        data = response.json()
        assert replay.json() == data and data["ticket_logged"]
        assert len(calls) == 2 and routes == ([] if outcome == "without_route" else [1])
        assert len(db_manager.list_enquiries()) == 1
        assert db_manager.get_agent_traces(data["enquiry_id"])
        if outcome == "delivery_failed":
            assert data["execution_mode"] == "local_action_confirmation"
            assert "notification failed" in data["reply"]
            assert "Real SMTP Sent" not in data["reply"] and "Simulated Mock Mode" not in data["reply"]
        elif outcome == "without_route":
            assert data["execution_mode"] == "local_action_confirmation"
            assert "routing has not been confirmed" in data["reply"]
            assert data["routed_to"] == "Routing not confirmed"
        elif outcome in ("timeout", "quota", "unavailable"):
            assert data["execution_mode"] == "local_action_confirmation"
            assert "Simulated Mock Mode" in data["reply"] and "no real email sent" in data["reply"]
            assert "Real SMTP Sent" not in data["reply"]
        else:
            assert "The generated response is available." in data["reply"]
            assert data["execution_mode"] == "gemini_agent"
    elif outcome.startswith("before_"):
        assert response.status_code == replay.status_code == 200 and response.json() == replay.json()
        data = response.json()
        assert data["execution_mode"] == "local_fallback" and data["ticket_logged"]
        assert data["category"] == ("Support" if multi else "Billing")
        assert data["secondary_category"] == ("Billing" if multi else None)
        assert len(db_manager.list_enquiries()) == len(routes) == len(calls) == 1


@pytest.mark.parametrize("failure", ["service", "route", "escalation", "review_saved"])
def test_recovery_keeps_sources_and_reports_partial_actions(monkeypatch, failure):
    calls, routes = [], []
    original_route = category_router.route_and_notify

    def route(*args, **kwargs):
        routes.append(1)
        result = original_route(*args, **kwargs)
        if failure == "route":
            raise RuntimeError("Simulated failure after dispatch")
        return result

    def fail_escalation(*args, **kwargs):
        raise RuntimeError("Simulated queue failure")

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return model_parts([{"functionCall": {"id": "kb", "name": "search_knowledge_base",
                                                "args": {"query": "account help"}}}])
        if len(calls) == 2:
            parts = [
                {"functionCall": {"id": "create", "name": "create_or_update_ticket", "args": {
                    "category": "Support", "secondary_category": "Billing", "priority": "High",
                    "sentiment": "Neutral", "summary": "Account and billing", "reasoning": "Two issues"}}},
                {"functionCall": {"id": "route", "name": "route_to_department", "args": {
                    "departments": ["Support", "Billing"], "summary": "Two issues"}}},
                {"functionCall": {"id": "route-repeat", "name": "route_to_department", "args": {
                    "departments": ["Support", "Billing"], "summary": "Two issues"}}},
            ]
            if failure in ("escalation", "review_saved"):
                parts.append({"functionCall": {"id": "review", "name": "escalate_to_human",
                              "args": {"reason": "Review required", "urgency": "High"}}})
            return model_parts(parts)
        return gateway_timeout()

    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(kb_tool, "search", lambda *a, **kw: [{
        "source": "test-guide", "score": 0.9, "text": "Use account recovery.", "section": "Recovery"
    }])
    monkeypatch.setattr(category_router, "route_and_notify", route)
    if failure == "escalation":
        monkeypatch.setattr(db_manager, "create_escalation", fail_escalation)
    sdk = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    payload = {"message": "My dashboard is slow and my invoice is incorrect.",
               "user_name": "Synthetic", "user_email": "synthetic@example.invalid",
               "request_id": "partial-recovery-123"}
    try:
        with TestClient(app) as client:
            first = client.post("/api/chat", json=payload)
            replay = client.post("/api/chat", json=payload)
    finally:
        sdk.close()
    assert first.status_code == replay.status_code == 200
    data = first.json()
    assert data == replay.json() and data["execution_mode"] == "local_action_confirmation"
    assert data["category"] == "Support" and data["secondary_category"] == "Billing"
    assert data["retrieved_sources"][0]["source"] == "test-guide"
    assert len(db_manager.list_enquiries()) == 1 and routes == [1]
    if failure == "review_saved":
        assert len(db_manager.list_escalations()) == 1 and data["human_escalation_required"]
        assert "Human review status: Pending Review" in data["reply"]
    else:
        assert not db_manager.list_escalations() and not data["human_escalation_required"]
    if failure == "route":
        assert "routing has not been confirmed" in data["reply"] and len(calls) == 2
    elif failure == "escalation":
        assert "Human review has not been confirmed" in data["reply"] and len(calls) == 2
    else:
        assert "Technical Support" in data["reply"] and "Billing" in data["reply"] and len(calls) == 3
    with db_manager._connect() as conn:
        assert conn.execute("SELECT count(*) FROM email_logs WHERE enquiry_id=?", (data["enquiry_id"],)).fetchone()[0] == 3

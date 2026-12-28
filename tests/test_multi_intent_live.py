from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agent import support_agent
from app.agent.support_agent import AgentServiceError, MultiIntentPlan
from app.database import DatabaseManager, db_manager
from app.main import app
from app.models import ChatRequest
from app.services.llm_client import llm_client
from app.services.router import category_router
from app.services.sheets_service import sheets_service


MESSAGE = "I can’t access our account, and our latest invoice shows two charges for the same subscription. Could you help with access and review the duplicate charge?"


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    calls = []
    plan = MultiIntentPlan(reply="Check your registered email and try the account recovery steps. The duplicate charge needs billing review.",
                           priority="Medium", sentiment="Neutral", confidence=0.9,
                           summary="Account access and duplicate charge", reasoning="Two factual support and billing issues.")

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(parsed=plan)

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    return calls, plan


def request(request_id="test-submission-123"):
    return ChatRequest(message=MESSAGE, user_name="Test", user_email="test@example.com",
                       session_id="test-session", request_id=request_id)


def test_single_live_turn_routes_both_and_replays_without_side_effects(live, monkeypatch):
    calls, _ = live
    actions = {"persist": 0, "route": 0}
    persist = sheets_service.append_enquiry
    route = category_router.route_and_notify

    def count_persist(*a, **kw):
        actions["persist"] += 1
        return persist(*a, **kw)

    def count_route(*a, **kw):
        actions["route"] += 1
        return route(*a, **kw)

    monkeypatch.setattr(sheets_service, "append_enquiry", count_persist)
    monkeypatch.setattr(category_router, "route_and_notify", count_route)
    first = support_agent.run(request())
    second = support_agent.run(request())
    assert first == second and not first.is_mock
    assert first.category.value == "Support" and first.secondary_category == "Billing"
    assert len(calls) == 1 and actions == {"persist": 1, "route": 1}
    assert calls[0]["config"].http_options.retry_options.attempts == 1
    assert len(db_manager.lookup_customer_history(user_email="test@example.com")) == 1
    assert "Billing" in db_manager.get_enquiry(first.enquiry_id)["routed_to"]


def test_timeout_before_persistence_can_retry_same_id(live, monkeypatch):
    calls, plan = live

    def timeout(**kwargs):
        raise TimeoutError()

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=timeout)))
    ordinary = ChatRequest(message="Please explain the service policy.", user_name="Test",
                           user_email="test@example.com", request_id="ordinary-timeout-123")
    with pytest.raises(AgentServiceError) as failure:
        support_agent.run(ordinary)
    assert failure.value.timed_out and not failure.value.ticket_id
    assert not db_manager.lookup_customer_history(user_email="test@example.com")

    def success(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
            SimpleNamespace(function_call=None, text="Here is the service policy.")
        ]))])

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=success)))
    assert support_agent.run(ordinary).reply == "Here is the service policy."
    assert len(calls) == 1


@pytest.mark.parametrize("timeout_type", ["http", "builtin", "gateway"])
def test_multi_intent_live_timeout_before_save_uses_local_policy(live, monkeypatch, timeout_type):
    import httpx

    attempts = []
    routes = []
    route = category_router.route_and_notify

    class GatewayTimeout(Exception):
        code = 504

    def timeout(**kwargs):
        attempts.append(kwargs["config"].http_options.retry_options.attempts)
        if timeout_type == "http":
            raise httpx.ReadTimeout("private test detail")
        if timeout_type == "gateway":
            raise GatewayTimeout()
        raise TimeoutError()

    def count_route(*args, **kwargs):
        routes.append(1)
        return route(*args, **kwargs)

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(
        models=SimpleNamespace(generate_content=timeout)))
    monkeypatch.setattr(category_router, "route_and_notify", count_route)
    result = support_agent.run(request())
    assert support_agent.run(request()) == result
    assert result.execution_mode == "local_fallback" and result.ticket_logged
    assert result.category.value == "Support" and result.secondary_category == "Billing"
    assert result.human_escalation_required and db_manager.get_escalation(result.enquiry_id)
    assert len(db_manager.list_enquiries()) == 1 and attempts == [1] and routes == [1]


def test_non_timeout_model_error_is_not_converted_to_success(live, monkeypatch):
    class AccessError(Exception):
        code = 403

    def fail(**kwargs):
        raise AccessError()

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(
        models=SimpleNamespace(generate_content=fail)))
    with pytest.raises(AgentServiceError) as failure:
        support_agent.run(request())
    assert failure.value.kind == "access"
    assert not db_manager.list_enquiries()


INVOICE_MESSAGE = "Could you send a copy of our latest tax invoice and verify a double charge on our subscription?"


@pytest.mark.parametrize("timeout", [False, True])
def test_invoice_duplicate_billing_one_turn_and_replay(live, monkeypatch, timeout):
    _, plan = live
    attempts, routes = [], []
    route = category_router.route_and_notify

    def generate(**kwargs):
        attempts.append(kwargs)
        if timeout:
            raise TimeoutError()
        return SimpleNamespace(parsed=plan.model_copy(update={
            "reply": "We sent your invoice and verified the charge."
        }))

    def route_once(*args, **kwargs):
        routes.append(1)
        return route(*args, **kwargs)

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(
        models=SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(category_router, "route_and_notify", route_once)
    req = request("invoice-request-123").model_copy(update={"message": INVOICE_MESSAGE})
    if timeout:
        result = support_agent.run(req)
        assert result.execution_mode == "local_fallback" and result.category.value == "Billing"
        assert result.ticket_logged and result.human_escalation_required
        assert support_agent.run(req) == result
        assert len(db_manager.list_enquiries()) == len(routes) == len(attempts) == 1
        return
    result = support_agent.run(req)
    assert support_agent.run(req) == result
    assert len(attempts) == len(routes) == 1
    assert result.category.value == "Billing" and result.secondary_category is None
    assert result.ticket_logged and not result.is_mock
    assert result.execution_mode == ("local_timeout_fallback" if timeout else "gemini_agent")
    assert "Billing review" in result.reply
    assert "We sent" not in result.reply and "verified the charge" not in result.reply
    assert len(db_manager.list_enquiries()) == 1
    assert any(step.tool_name == "search_knowledge_base" for step in result.agent_steps)


def test_invoice_routing_failure_after_save_cannot_repeat(live, monkeypatch):
    routes = []
    route = category_router.route_and_notify

    def fail_after_routing(*args, **kwargs):
        routes.append(1)
        route(*args, **kwargs)
        raise TimeoutError()

    monkeypatch.setattr(category_router, "route_and_notify", fail_after_routing)
    req = request("invoice-request-456").model_copy(update={"message": INVOICE_MESSAGE})
    result = support_agent.run(req)
    assert result.ticket_logged and result.execution_mode == "local_action_confirmation"
    assert "routing has not been confirmed" in result.reply
    assert support_agent.run(req) == result
    assert routes == [1] and len(db_manager.list_enquiries()) == 1


def test_invoice_complaints_and_mixed_support_stay_on_existing_paths():
    assert support_agent._is_invoice_duplicate_request(INVOICE_MESSAGE)
    assert not support_agent._is_invoice_duplicate_request(INVOICE_MESSAGE + " I want a manager.")
    assert not support_agent._is_invoice_duplicate_request(INVOICE_MESSAGE + " I cannot access my account.")


def test_timeout_after_persistence_does_not_repeat_actions(live, monkeypatch):
    _, plan = live
    calls = []
    persist = sheets_service.append_enquiry

    def save_then_timeout(*a, **kw):
        calls.append(1)
        persist(*a, **kw)
        raise TimeoutError()

    monkeypatch.setattr(sheets_service, "append_enquiry", save_then_timeout)
    result = support_agent.run(request())
    assert result.ticket_logged and result.execution_mode == "local_action_confirmation"
    assert "routing has not been confirmed" in result.reply
    assert support_agent.run(request()) == result
    assert len(calls) == 1
    assert len(db_manager.lookup_customer_history(user_email="test@example.com")) == 1


def test_claim_is_atomic_and_persists_across_managers(tmp_path):
    path = tmp_path / "claims.db"
    managers = [DatabaseManager(path), DatabaseManager(path)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda db: db.claim_chat_request("request-123", "fingerprint", "ENQ-test"), managers))
    assert sorted(c["state"] for c in claims) == ["claimed", "running"]
    assert DatabaseManager(path).claim_chat_request("request-123", "different", "ENQ-other")["state"] == "conflict"


def test_api_reports_pending_and_conflicting_ids(live):
    db_manager.claim_chat_request("pending-123", "other-fingerprint", "ENQ-test")
    with TestClient(app) as client:
        response = client.post("/api/chat", json=request("pending-123").model_dump())
    assert response.status_code == 409


def test_missing_live_configuration_does_not_start_mock(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr(support_agent, "_run_mock_simulation", lambda *a, **kw: pytest.fail("unexpected mock"))
    with pytest.raises(AgentServiceError) as failure:
        support_agent.run(request())
    assert failure.value.kind == "not_configured"


def test_new_ticket_cannot_overwrite_an_existing_record():
    fields = dict(enquiry_id="ENQ-test-existing", session_id="test", user_name="Test",
                  user_email="test@example.com", raw_message="Original", category="Support",
                  secondary_category=None, priority="Medium", sentiment="Neutral", confidence=0.9,
                  reasoning="Test", subject="Test", create_only=True)
    db_manager.upsert_enquiry(**fields)
    with pytest.raises(sqlite3.IntegrityError):
        db_manager.upsert_enquiry(**{**fields, "raw_message": "Replacement", "category": "Billing"})
    assert db_manager.get_enquiry(fields["enquiry_id"])["category"] == "Support"
    assert db_manager.claim_chat_request("collision-123", "fingerprint", fields["enquiry_id"])["state"] == "collision"


def test_real_sdk_serializes_single_turn_with_mock_transport(live, monkeypatch):
    import httpx
    from google import genai
    from google.genai import types

    _, plan = live
    requests = []

    def respond(req):
        requests.append(req)
        return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [
            {"text": plan.model_dump_json()}
        ]}, "finishReason": "STOP"}]})

    transport_client = httpx.Client(transport=httpx.MockTransport(respond))
    client = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=transport_client,
        timeout=20000, retry_options=types.HttpRetryOptions(attempts=1),
    ))
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: client)
    try:
        result = support_agent.run(request())
    finally:
        client.close()
    assert result.ticket_logged and not result.is_mock
    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert "responseSchema" in payload["generationConfig"]
    assert 20 < requests[0].extensions["timeout"]["read"] <= 35

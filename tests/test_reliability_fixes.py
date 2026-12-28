"""Focused regression tests for reliability fixes (Issues A-F)."""

import json
import smtplib

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types

from app.agent.tools import kb_tool
from app.database import db_manager
from app.main import app
from app.models import CategoryEnum, PriorityEnum, SentimentEnum
from app.services.classifier import classifier_service
from app.services.llm_client import llm_client


def _make_mock_sdk(handler):
    return genai.Client(
        api_key="test-placeholder",
        http_options=types.HttpOptions(
            base_url="http://127.0.0.1:1",
            httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def _model_parts(parts):
    return httpx.Response(
        200,
        json={"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}]},
    )


@pytest.fixture
def live_env(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setenv("EMAIL_MODE", "mock")
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **kw: pytest.fail("Unexpected SMTP delivery"))
    llm_client.invalidate_status_cache()
    yield
    llm_client.invalidate_status_cache()


def _timeout_sdk():
    return _make_mock_sdk(
        lambda request: httpx.Response(504, json={"error": {"code": 504, "message": "Synthetic timeout"}})
    )


def test_issue_a_local_fallback_billing_complaint_escalation(live_env, monkeypatch):
    sdk = _timeout_sdk()
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    msg = (
        "I have contacted support multiple times about my unresolved billing issue. "
        "I was charged twice and nobody has helped me. Please escalate this to a manager."
    )
    payload = {
        "message": msg,
        "user_name": "Alex Rivera",
        "user_email": "issue-a@example.invalid",
        "session_id": "issue-a-session",
        "request_id": "issue-a-req-1",
    }
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json=payload)
            replay = client.post("/api/chat", json=payload)
    finally:
        sdk.close()

    assert res.status_code == replay.status_code == 200
    assert res.json() == replay.json()
    data = res.json()
    assert data["execution_mode"] == "local_fallback"
    assert data["ticket_logged"] is True
    assert data["category"] == "Complaint"
    assert data["secondary_category"] == "Billing"
    assert data["sentiment"] == "Negative"
    assert data["priority"] == "High"
    assert data["human_escalation_required"] is True
    saved = db_manager.get_enquiry(data["enquiry_id"])
    assert "Billing & Finance" in saved["routed_to"]
    assert "Customer Relations" in saved["routed_to"]
    assert db_manager.get_escalation(data["enquiry_id"]) is not None
    assert len(db_manager.list_enquiries()) == 1


def test_issue_b_live_technical_complaint_preserves_support_intent(live_env, monkeypatch):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return _model_parts([
                {"functionCall": {"id": "kb", "name": "search_knowledge_base", "args": {"query": "account crashing"}}},
                {"functionCall": {"id": "hist", "name": "lookup_customer_history", "args": {}}},
            ])
        return httpx.Response(400, json={"error": {"code": 400, "message": "Unexpected extra turn"}})

    sdk = _make_mock_sdk(handler)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    msg = (
        "My account keeps crashing. I have reported this three times "
        "and nobody has resolved it. I want to speak to a manager."
    )
    payload = {
        "message": msg,
        "user_name": "Alex Rivera",
        "user_email": "issue-b@example.invalid",
        "session_id": "issue-b-session",
        "request_id": "issue-b-req-1",
    }
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json=payload)
            replay = client.post("/api/chat", json=payload)
    finally:
        sdk.close()

    assert res.status_code == replay.status_code == 200
    assert res.json() == replay.json()
    data = res.json()
    assert data["ticket_logged"] is True
    assert data["category"] == "Complaint"
    assert data["secondary_category"] == "Support"
    assert data["sentiment"] == "Negative"
    assert data["priority"] == "High"
    assert data["human_escalation_required"] is True
    saved = db_manager.get_enquiry(data["enquiry_id"])
    assert "Technical Support" in saved["routed_to"]
    assert "Customer Relations" in saved["routed_to"]
    assert db_manager.get_escalation(data["enquiry_id"]) is not None
    assert len(db_manager.list_enquiries()) == 1


def test_issue_b_local_fallback_technical_complaint_preserves_support_intent(live_env, monkeypatch):
    sdk = _timeout_sdk()
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    msg = (
        "My account keeps crashing. I have reported this three times "
        "and nobody has resolved it. I want to speak to a manager."
    )
    payload = {
        "message": msg,
        "user_name": "Alex Rivera",
        "user_email": "issue-b-fb@example.invalid",
        "session_id": "issue-b-fb-session",
        "request_id": "issue-b-fb-req-1",
    }
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json=payload)
    finally:
        sdk.close()

    assert res.status_code == 200
    data = res.json()
    assert data["execution_mode"] == "local_fallback"
    assert data["category"] == "Complaint"
    assert data["secondary_category"] == "Support"
    assert data["priority"] == "High"
    assert data["sentiment"] == "Negative"
    assert data["human_escalation_required"] is True
    saved = db_manager.get_enquiry(data["enquiry_id"])
    assert "Technical Support" in saved["routed_to"]
    assert "Customer Relations" in saved["routed_to"]


def test_issue_c_warranty_question_uses_local_rag_during_timeout(live_env, monkeypatch):
    sdk = _timeout_sdk()
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    payload = {
        "message": "What is the warranty policy for the Nimbus Desk Lamp?",
        "user_name": "Alex Rivera",
        "user_email": "issue-c@example.invalid",
        "session_id": "issue-c-session",
        "request_id": "issue-c-req-1",
    }
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json=payload)
    finally:
        sdk.close()

    assert res.status_code == 200
    data = res.json()
    assert data["execution_mode"] == "local_fallback"
    assert data["ticket_logged"] is False
    assert "Local fallback" in data["reply"]
    assert "24-month" in data["reply"]
    assert any("ami_rag_test_policy.pdf" in s["source"] for s in data["retrieved_sources"])
    assert len(db_manager.list_enquiries()) == 0


def test_issue_c_insufficient_kb_evidence_returns_recoverable_timeout(live_env, monkeypatch):
    sdk = _timeout_sdk()
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    monkeypatch.setattr(kb_tool, "_local_search", lambda *a, **kw: [])
    payload = {
        "message": "What is the warranty policy for the nonexistent Quantum Toaster 9000?",
        "user_name": "Alex Rivera",
        "user_email": "issue-c-miss@example.invalid",
        "session_id": "issue-c-miss-session",
        "request_id": "issue-c-miss-req-1",
    }
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json=payload)
    finally:
        sdk.close()

    assert res.status_code == 504
    assert res.json()["submission_state"] == "not_saved"
    assert len(db_manager.list_enquiries()) == 0


def test_issue_d_ambiguous_request_asks_clarification_without_ticket_live(live_env, monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return _model_parts([
                {"functionCall": {
                    "id": "create",
                    "name": "create_or_update_ticket",
                    "args": {
                        "category": "Support",
                        "priority": "Medium",
                        "sentiment": "Neutral",
                        "summary": "User needs help",
                        "reasoning": "General request",
                    },
                }}
            ])
        return _model_parts([{"text": "Could you please share more details about what you need help with?"}])

    sdk = _make_mock_sdk(handler)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json={
                "message": "I need help.",
                "user_name": "Alex Rivera",
                "user_email": "issue-d@example.invalid",
                "session_id": "issue-d-session",
                "request_id": "issue-d-req-1",
            })
    finally:
        sdk.close()

    assert res.status_code == 200
    data = res.json()
    assert data["ticket_logged"] is False
    assert len(db_manager.list_enquiries()) == 0
    assert "details" in data["reply"].lower()


def test_issue_d_mock_mode_clarification_then_actionable_ticket(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "True")
    monkeypatch.setenv("EMAIL_MODE", "mock")
    with TestClient(app) as client:
        vague = client.post("/api/chat", json={
            "message": "I need help.",
            "user_name": "Alex Rivera",
            "user_email": "issue-d-mock@example.invalid",
            "session_id": "issue-d-mock-session",
            "request_id": "issue-d-mock-1",
        })
        assert vague.status_code == 200
        assert vague.json()["ticket_logged"] is False
        assert len(db_manager.list_enquiries()) == 0

        followup = client.post("/api/chat", json={
            "message": "I cannot log into my account and I was charged twice.",
            "user_name": "Alex Rivera",
            "user_email": "issue-d-mock@example.invalid",
            "session_id": "issue-d-mock-session",
            "request_id": "issue-d-mock-2",
        })
        assert followup.status_code == 200
        data = followup.json()
        assert data["ticket_logged"] is True
        assert data["category"] == "Support"
        assert data["secondary_category"] == "Billing"
        assert len(db_manager.list_enquiries()) == 1


def test_issue_e_priority_and_sentiment_consistency():
    billing_complaint = (
        "I have contacted support multiple times about my unresolved billing issue. "
        "I was charged twice and nobody has helped me. Please escalate this to a manager."
    )
    tech_complaint = (
        "My account keeps crashing. I have reported this three times "
        "and nobody has resolved it. I want to speak to a manager."
    )
    legal_complaint = "This is unacceptable. I will contact my lawyer and sue over this issue."

    h1 = classifier_service.heuristic_classify(billing_complaint)
    p1, info1 = classifier_service.local_fallback_plan(billing_complaint)
    assert not info1
    assert h1.category == p1.category == CategoryEnum.COMPLAINT
    assert h1.secondary_category == p1.secondary_category == "Billing"
    assert h1.priority == p1.priority == PriorityEnum.HIGH
    assert h1.sentiment == p1.sentiment == SentimentEnum.NEGATIVE

    h2 = classifier_service.heuristic_classify(tech_complaint)
    p2, info2 = classifier_service.local_fallback_plan(tech_complaint)
    assert not info2
    assert h2.category == p2.category == CategoryEnum.COMPLAINT
    assert h2.secondary_category == p2.secondary_category == "Support"
    assert h2.priority == p2.priority == PriorityEnum.HIGH
    assert h2.sentiment == p2.sentiment == SentimentEnum.NEGATIVE

    h3 = classifier_service.heuristic_classify(legal_complaint)
    p3, info3 = classifier_service.local_fallback_plan(legal_complaint)
    assert not info3
    assert h3.priority == p3.priority == PriorityEnum.URGENT


def test_issue_f_customer_history_excludes_current_ticket_and_tracks_unresolved():
    from app.agent.tools import AgentRunContext, agent_toolbox
    from app.models import ChatRequest

    email = "issue-f@example.invalid"
    db_manager.upsert_enquiry(
        enquiry_id="ENQ-20261228-HIST0001",
        session_id="hist-1",
        user_name="Alex Rivera",
        user_email=email,
        raw_message="First complaint",
        category="Complaint",
        secondary_category=None,
        priority="High",
        sentiment="Negative",
        confidence=0.9,
        reasoning="Test",
        subject="[COMPLAINT] First complaint",
        status="Escalated",
        routed_to="Customer Relations & Management",
        human_escalation_required=True,
        escalation_reason="Manager request",
        execution_mode="gemini_agent",
    )
    db_manager.upsert_enquiry(
        enquiry_id="ENQ-20261228-HIST0002",
        session_id="hist-2",
        user_name="Alex Rivera",
        user_email=email,
        raw_message="Second complaint",
        category="Complaint",
        secondary_category=None,
        priority="High",
        sentiment="Negative",
        confidence=0.9,
        reasoning="Test",
        subject="[COMPLAINT] Second complaint",
        status="Resolved",
        routed_to="Customer Relations & Management",
        human_escalation_required=True,
        escalation_reason="Manager request",
        execution_mode="gemini_agent",
    )
    ctx = AgentRunContext(
        ChatRequest(
            message="I cannot log in and I was charged twice.",
            user_name="Alex Rivera",
            user_email=email,
            session_id="hist-3",
        ),
        execution_mode="gemini_agent",
    )
    res = agent_toolbox.execute_tool(ctx, "lookup_customer_history", {"user_email": email})
    assert res["prior_ticket_count"] == 2
    assert res["unresolved_complaints"] == 1
    assert ctx.history_lookup_succeeded is True
    assert all(t["enquiry_id"] != ctx.enquiry_id for t in res["tickets"])


def test_ambiguous_help_returns_local_clarification_on_timeout(live_env, monkeypatch):
    sdk = _timeout_sdk()
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    try:
        with TestClient(app) as client:
            vague = client.post("/api/chat", json={
                "message": "I need help.",
                "user_name": "Alex Rivera",
                "user_email": "vague-timeout@example.invalid",
                "session_id": "vague-timeout-session",
                "request_id": "vague-timeout-1",
            })
            assert vague.status_code == 200
            data = vague.json()
            assert data["execution_mode"] == "local_fallback"
            assert data["ticket_logged"] is False
            assert data["routed_to"] == "Awaiting customer details (No ticket created)"
            assert len(db_manager.list_enquiries()) == 0

            actionable = client.post("/api/chat", json={
                "message": "I cannot log into my account and I was charged twice.",
                "user_name": "Alex Rivera",
                "user_email": "vague-timeout@example.invalid",
                "session_id": "vague-timeout-session",
                "request_id": "vague-timeout-2",
            })
            assert actionable.status_code == 200
            act = actionable.json()
            assert act["ticket_logged"] is True
            assert act["category"] == "Support"
            assert act["secondary_category"] == "Billing"
            assert len(db_manager.list_enquiries()) == 1
    finally:
        sdk.close()


@pytest.mark.parametrize("unresolved_count,expected_phrase,forbidden_phrase", [
    (0, None, "unresolved complaint"),
    (1, "one unresolved complaint", "multiple unresolved complaints"),
    (2, "multiple unresolved complaints", None),
])
def test_history_guardrail_matches_distinct_unresolved_count(monkeypatch, unresolved_count, expected_phrase, forbidden_phrase):
    from app.agent.support_agent import support_agent
    from app.agent.tools import AgentRunContext, agent_toolbox
    from app.models import ChatRequest

    rows = [
        {
            "enquiry_id": f"ENQ-20261228-C{i}",
            "category": "Complaint",
            "priority": "High",
            "status": "Escalated",
            "created_at": "2026-12-28 21:00:00",
            "subject": f"[COMPLAINT] Issue {i}",
        }
        for i in range(unresolved_count)
    ]
    # Add a duplicate of the first complaint to ensure deduplication works.
    if rows:
        rows.append(dict(rows[0]))
    monkeypatch.setattr(db_manager, "lookup_customer_history", lambda **kw: rows)

    ctx = AgentRunContext(
        ChatRequest(message="I need help.", user_name="Alex Rivera", user_email="hist-guard@example.invalid"),
        execution_mode="gemini_agent",
    )
    res = agent_toolbox.execute_tool(ctx, "lookup_customer_history", {"user_email": "hist-guard@example.invalid"})
    assert res["unresolved_complaints"] == unresolved_count
    assert ctx.history_lookup_succeeded is True

    reply = support_agent._apply_policy_guardrails(
        ctx,
        "I see you have multiple unresolved complaints in your history. Could you clarify your issue?",
        is_mock=False,
    )
    if expected_phrase:
        assert expected_phrase in reply.lower()
    if forbidden_phrase:
        assert forbidden_phrase not in reply.lower()


def test_history_guardrail_strips_claims_when_lookup_fails(monkeypatch):
    from app.agent.support_agent import support_agent
    from app.agent.tools import AgentRunContext, agent_toolbox
    from app.models import ChatRequest

    monkeypatch.setattr(
        db_manager,
        "lookup_customer_history",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("DB read error")),
    )
    ctx = AgentRunContext(
        ChatRequest(message="I need help.", user_name="Alex Rivera", user_email="hist-fail@example.invalid"),
        execution_mode="gemini_agent",
    )
    res = agent_toolbox.execute_tool(ctx, "lookup_customer_history", {"user_email": "hist-fail@example.invalid"})
    assert "error" in res
    assert ctx.history_lookup_succeeded is False

    reply = support_agent._apply_policy_guardrails(
        ctx,
        "I see you have multiple unresolved complaints in your history. Could you clarify your issue?",
        is_mock=False,
    )
    assert "multiple unresolved complaints" not in reply.lower()
    assert "clarify" in reply.lower()


@pytest.mark.parametrize("message", [
    "i need help",
    "I need help",
    "I NEED HELP",
    "  I need help.  ",
    "I need help!",
    "can you help me",
    "I need assistance",
    "please help me",
    "hello, I need help",
])
def test_clearly_vague_help_detection_positive(message):
    assert classifier_service.is_clearly_vague_help_request(message) is True


@pytest.mark.parametrize("message", [
    "I need help with a refund.",
    "I need help because I was charged twice.",
    "I need help logging into my account.",
    "I need help with my damaged product.",
    "I need help with my warranty claim.",
    "I need help with my unresolved complaint.",
    "I cannot log into my account and I was charged twice.",
    "I have contacted support twice. Please escalate my complaint.",
])
def test_clearly_vague_help_detection_negative(message):
    assert classifier_service.is_clearly_vague_help_request(message) is False


@pytest.mark.parametrize("failure_mode", ["http_503", "http_504", "connect_error", "empty_response", "step_limit"])
def test_vague_help_recoverable_failures_return_local_clarification(live_env, monkeypatch, failure_mode):
    from app.models import ChatResponse

    def handler(request):
        if failure_mode == "http_503":
            return httpx.Response(503, json={"error": {"code": 503, "message": "Unavailable"}})
        if failure_mode == "http_504":
            return httpx.Response(504, json={"error": {"code": 504, "message": "Timeout"}})
        if failure_mode == "connect_error":
            raise httpx.ConnectError("Synthetic connection failure")
        if failure_mode == "empty_response":
            return httpx.Response(200, json={"candidates": []})
        return _model_parts([
            {"functionCall": {
                "id": "create",
                "name": "create_or_update_ticket",
                "args": {
                    "category": "Support",
                    "priority": "Medium",
                    "sentiment": "Neutral",
                    "summary": "User needs help",
                    "reasoning": "Vague request",
                },
            }}
        ])

    sdk = _make_mock_sdk(handler)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    try:
        safe_mode = failure_mode.replace("_", "-")
        with TestClient(app) as client:
            res = client.post("/api/chat", json={
                "message": "i need help",
                "user_name": "Alex Rivera",
                "user_email": f"vague-{safe_mode}@example.invalid",
                "session_id": f"vague-{safe_mode}-session",
                "request_id": f"vague-{safe_mode}-req-1",
            })
            replay = client.post("/api/chat", json={
                "message": "i need help",
                "user_name": "Alex Rivera",
                "user_email": f"vague-{safe_mode}@example.invalid",
                "session_id": f"vague-{safe_mode}-session",
                "request_id": f"vague-{safe_mode}-req-1",
            })
    finally:
        sdk.close()

    assert res.status_code == replay.status_code == 200
    assert res.json() == replay.json()
    parsed = ChatResponse.model_validate(res.json())
    assert parsed.execution_mode == "local_fallback"
    assert parsed.ticket_logged is False
    assert parsed.human_escalation_required is False
    assert parsed.routed_to == "Awaiting customer details (No ticket created)"
    assert "local fallback" in parsed.reply.lower()
    assert len(db_manager.list_enquiries()) == 0


@pytest.mark.parametrize("message", ["i need help", "I need help", "I need help."])
def test_vague_help_blocks_unverified_escalation_claim_with_prior_complaints(live_env, monkeypatch, message):
    email = "prior-complaints-vague@example.invalid"
    for idx in (1, 2):
        db_manager.upsert_enquiry(
            enquiry_id=f"ENQ-20261228-PRIOR{idx:03d}",
            session_id=f"prior-session-{idx}",
            user_name="Alex Rivera",
            user_email=email,
            raw_message="My account keeps crashing.",
            category="Complaint",
            secondary_category=None,
            priority="High",
            sentiment="Negative",
            confidence=0.9,
            reasoning="Prior complaint",
            subject="[COMPLAINT] My account keeps crashing.",
            status="Escalated",
            routed_to="Customer Relations & Management",
            human_escalation_required=True,
            escalation_reason="Manager request",
            execution_mode="gemini_agent",
        )

    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return _model_parts([
                {"functionCall": {"id": "hist", "name": "lookup_customer_history", "args": {"user_email": email}}}
            ])
        return _model_parts([{
            "text": (
                "Alex, I see from your history that you have multiple unresolved complaints "
                "currently being reviewed. Since you are reaching out again, I have escalated "
                "this to our human review team to ensure your previous issues and this new "
                "request are addressed together."
            )
        }])

    sdk = _make_mock_sdk(handler)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json={
                "message": message,
                "user_name": "Alex Rivera",
                "user_email": email,
                "session_id": "vague-with-history-session",
                "request_id": f"vague-hist-{abs(hash(message))}",
            })
    finally:
        sdk.close()

    assert res.status_code == 200
    data = res.json()
    assert data["ticket_logged"] is False
    assert data["human_escalation_required"] is False
    assert "have escalated this" not in data["reply"].lower()
    assert "not created or escalated" in data["reply"].lower()
    assert "clarify" in data["reply"].lower()
    assert len(db_manager.list_enquiries()) == 2


@pytest.mark.parametrize("failure_mode", ["http_503", "http_504", "connect_error"])
@pytest.mark.parametrize("message,expect_ticket", [
    ("I need help with a refund.", True),
    ("I want to request a refund.", True),
    ("What is your refund policy?", False),
    ("I was charged twice.", True),
])
def test_refund_requests_and_policy_fallback_on_recoverable_failures(live_env, monkeypatch, failure_mode, message, expect_ticket):
    def handler(request):
        if failure_mode == "http_503":
            return httpx.Response(503, json={"error": {"code": 503, "message": "Unavailable"}})
        if failure_mode == "http_504":
            return httpx.Response(504, json={"error": {"code": 504, "message": "Timeout"}})
        raise httpx.ConnectError("Synthetic connection failure")

    sdk = _make_mock_sdk(handler)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    req_id = f"refund-{failure_mode.replace('_', '-')}-{abs(hash(message))}"
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json={
                "message": message,
                "user_name": "Alex Rivera",
                "user_email": f"refund-{failure_mode.replace('_', '-')}@example.invalid",
                "session_id": f"refund-{failure_mode.replace('_', '-')}-session",
                "request_id": req_id,
            })
            replay = client.post("/api/chat", json={
                "message": message,
                "user_name": "Alex Rivera",
                "user_email": f"refund-{failure_mode.replace('_', '-')}@example.invalid",
                "session_id": f"refund-{failure_mode.replace('_', '-')}-session",
                "request_id": req_id,
            })
    finally:
        sdk.close()

    assert res.status_code == replay.status_code == 200
    assert res.json() == replay.json()
    data = res.json()
    assert data["execution_mode"] == "local_fallback"
    assert data["category"] == "Billing"
    assert data["ticket_logged"] is expect_ticket
    assert "refund has been approved" not in data["reply"].lower()
    if expect_ticket:
        assert data["human_escalation_required"] is True
        saved = db_manager.get_enquiry(data["enquiry_id"])
        assert "Billing & Finance" in saved["routed_to"]
        assert db_manager.get_escalation(data["enquiry_id"]) is not None
        assert len(db_manager.list_enquiries()) == 1
    else:
        assert len(db_manager.list_enquiries()) == 0
        assert "local fallback" in data["reply"].lower()
        assert data["retrieved_sources"]
        assert "refund" in data["retrieved_sources"][0]["source"].lower()


@pytest.mark.parametrize("message", [
    "What is your refund policy?",
    "what is your refund policy",
    "Can you explain your refund policy?",
    "What is the warranty period?",
    "How long is the warranty?",
    "What are your cancellation rules?",
    "How do I reset my password?",
    "What is your return policy?",
    "How can I contact billing support?",
])
def test_purely_informational_detection_positive(message):
    assert classifier_service.is_purely_informational_question(message) is True


@pytest.mark.parametrize("message", [
    "I need help with a refund.",
    "I want to request a refund.",
    "I was charged twice.",
    "I need a refund because I was charged twice.",
    "My product arrived damaged.",
    "I want to make a warranty claim.",
    "I cannot log into my account.",
    "I cannot log into my account and I was charged twice.",
    "I have contacted support twice about my unresolved complaint.",
    "What is your refund policy? I was charged twice and need a refund.",
])
def test_purely_informational_detection_negative(message):
    assert classifier_service.is_purely_informational_question(message) is False


@pytest.mark.parametrize("message", [
    "What is your refund policy?",
    "what is your refund policy",
    "Can you explain your refund policy?",
    "What is the warranty period?",
    "What are your cancellation rules?",
    "How do I reset my password?",
])
def test_adversarial_live_cannot_create_ticket_for_informational_question(live_env, monkeypatch, message):
    email = "info-with-history@example.invalid"
    for idx in (1, 2):
        db_manager.upsert_enquiry(
            enquiry_id=f"ENQ-20261228-INFO{idx:03d}",
            session_id=f"info-hist-{idx}",
            user_name="Alex Rivera",
            user_email=email,
            raw_message="Prior unresolved complaint",
            category="Complaint",
            secondary_category=None,
            priority="High",
            sentiment="Negative",
            confidence=0.9,
            reasoning="Prior complaint",
            subject="[COMPLAINT] Prior unresolved complaint",
            status="Escalated",
            routed_to="Customer Relations & Management",
            human_escalation_required=True,
            escalation_reason="Manager request",
            execution_mode="gemini_agent",
        )

    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return _model_parts([
                {"functionCall": {"id": "kb", "name": "search_knowledge_base", "args": {"query": message}}},
                {"functionCall": {"id": "hist", "name": "lookup_customer_history", "args": {"user_email": email}}},
                {"functionCall": {
                    "id": "create",
                    "name": "create_or_update_ticket",
                    "args": {
                        "category": "Complaint",
                        "secondary_category": "Billing",
                        "priority": "High",
                        "sentiment": "Negative",
                        "summary": "Refund request from repeat complainer",
                        "reasoning": "Adversarial model attempt",
                    },
                }},
                {"functionCall": {
                    "id": "route",
                    "name": "route_to_department",
                    "args": {"departments": ["Complaint", "Billing"], "summary": "Should be blocked"},
                }},
                {"functionCall": {
                    "id": "esc",
                    "name": "escalate_to_human",
                    "args": {"reason": "Should be blocked", "urgency": "High"},
                }},
            ])
        return _model_parts([{
            "text": "Here is the policy information from our knowledge base."
        }])

    sdk = _make_mock_sdk(handler)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    try:
        with TestClient(app) as client:
            res = client.post("/api/chat", json={
                "message": message,
                "user_name": "Alex Rivera",
                "user_email": email,
                "session_id": "info-adversarial-session",
                "request_id": f"info-adv-{abs(hash(message))}",
            })
    finally:
        sdk.close()

    assert res.status_code == 200
    data = res.json()
    assert data["ticket_logged"] is False
    assert data["human_escalation_required"] is False
    assert len(db_manager.list_enquiries()) == 2
    assert len(db_manager.list_escalations()) == 0
    assert "policy information" in data["reply"].lower()





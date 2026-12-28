import json
import logging

import httpx
import pytest
from google import genai
from google.genai import types

from app.agent import support_agent
from app.agent.support_agent import AgentServiceError
from app.database import db_manager
from app.models import ChatRequest
from app.services.llm_client import llm_client


def sdk_client(handler):
    return genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1),
    ))


def model_response(parts):
    return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": parts},
                                                     "finishReason": "STOP"}]})


def enable_live(monkeypatch, client):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: client)


def test_complaint_sdk_round_trip_preserves_call_ids(monkeypatch):
    payloads = []

    def handler(req):
        payloads.append(json.loads(req.content))
        if len(payloads) == 1:
            return model_response([{"functionCall": {"id": "create-1", "name": "create_or_update_ticket", "args": {
                "category": "Complaint", "priority": "High", "sentiment": "Negative", "confidence": 0.95,
                "summary": "Repeated service failure", "reasoning": "Customer requested a manager.",
            }}, "thoughtSignature": "AQID"}])
        if len(payloads) == 2:
            return model_response([
                {"functionCall": {"id": "route-1", "name": "route_to_department", "args": {
                    "departments": ["Complaint"], "summary": "Review repeated service failure"}}},
                {"functionCall": {"id": "escalate-1", "name": "escalate_to_human", "args": {
                    "reason": "Customer requested a manager", "urgency": "High"}}},
            ])
        return httpx.Response(400, json={"error": {"code": 400, "message": "Simulated post-escalation failure"}})

    client = sdk_client(handler)
    enable_live(monkeypatch, client)
    try:
        request = ChatRequest(message="Service has failed repeatedly. Please escalate this complaint.",
                              user_name="Test", user_email="test@example.com", request_id="complaint-test-123")
        result = support_agent.run(request)
        replay = support_agent.run(request)
    finally:
        client.close()
    assert len(payloads) == 2 and result.human_escalation_required and not result.is_mock
    second_parts = payloads[1]["contents"][-1]["parts"]
    assert second_parts[0]["functionResponse"]["id"] == "create-1"
    assert payloads[1]["contents"][1]["parts"][0]["thoughtSignature"] == "AQID"
    assert len(db_manager.list_escalations()) == 1
    assert replay.enquiry_id == result.enquiry_id
    assert len(db_manager.list_enquiries()) == 1
    assert db_manager.get_agent_traces(result.enquiry_id)
    assert "human review queue" in result.reply


def test_quota_error_logs_stage_without_exception_text(monkeypatch, caplog):
    private_marker = "PRIVATE-MARKER-DO-NOT-LOG"

    def handler(req):
        return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                                  "message": private_marker}})

    client = sdk_client(handler)
    enable_live(monkeypatch, client)
    caplog.set_level(logging.ERROR, logger="app.processing")
    try:
        with pytest.raises(AgentServiceError) as failure:
            support_agent.run(ChatRequest(message="I need support.", user_name="Test", user_email="test@example.com",
                                          request_id="quota-test-123"))
    finally:
        client.close()
    assert failure.value.kind == "quota"
    records = [r.getMessage() for r in caplog.records if r.name == "app.processing"]
    assert any("stage=gemini.generate" in r and "http_status=429" in r for r in records)
    assert all(private_marker not in r and "test@example.com" not in r for r in records)
    assert not db_manager.lookup_customer_history(user_email="test@example.com")


@pytest.mark.parametrize("message", ["Service is failing and my ticket was ignored. I want a manager immediately.",
                                     "I want to speak to a manager."])
def test_direct_manager_escalation_creates_complaint_once(monkeypatch, message):
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) > 1:
            return httpx.Response(400, json={"error": {"code": 400, "message": "Post-action failure"}})
        return model_response([{"functionCall": {"id": "escalate-1", "name": "escalate_to_human",
            "args": {"reason": "Manager requested", "urgency": "High"}}}])

    client = sdk_client(handler)
    enable_live(monkeypatch, client)
    try:
        req = ChatRequest(message=message,
                          user_name="Test", user_email="test@example.com", request_id="direct-escalation-123")
        result = support_agent.run(req)
        replay = support_agent.run(req)
    finally:
        client.close()
    assert len(calls) == 1 and result.category.value == "Complaint"
    assert result.human_escalation_required and result.enquiry_id == replay.enquiry_id
    assert "Customer Relations" in db_manager.get_enquiry(result.enquiry_id)["routed_to"]
    assert len(db_manager.list_enquiries()) == len(db_manager.list_escalations()) == 1
    assert len(db_manager.list_enquiries()) == len(db_manager.list_escalations()) == 1


def test_parallel_complaint_actions_run_in_dependency_order(monkeypatch):
    calls = []

    def handler(req):
        calls.append(1)
        return model_response([
            {"functionCall": {"id": "escalate", "name": "escalate_to_human", "args": {"reason": "Manager requested", "urgency": "High"}}},
            {"functionCall": {"id": "route", "name": "route_to_department", "args": {"departments": ["Complaint"], "summary": "Review complaint"}}},
            {"functionCall": {"id": "create", "name": "create_or_update_ticket", "args": {
                "category": "Complaint", "priority": "High", "sentiment": "Negative", "summary": "Service failure", "reasoning": "Manager requested"}}},
        ])

    client = sdk_client(handler)
    enable_live(monkeypatch, client)
    try:
        result = support_agent.run(ChatRequest(message="Service is failing. I want a manager.", user_name="Test",
                                               user_email="test@example.com", request_id="parallel-test-123"))
    finally:
        client.close()
    assert len(calls) == 1 and result.human_escalation_required
    assert result.routed_to != "No department routing required"
    assert len(db_manager.list_enquiries()) == len(db_manager.list_escalations()) == 1

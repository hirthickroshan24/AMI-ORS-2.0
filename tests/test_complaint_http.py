import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types

from app.database import db_manager
from app.main import app
from app.models import ChatResponse
from app.services.llm_client import llm_client

COMPLAINT = "This service has been failing all morning and my previous ticket was ignored. I want to speak to a manager immediately!"


@pytest.fixture
def copied_live_db(tmp_path, monkeypatch):
    source = db_manager.db_path
    copy = tmp_path / "complaint-copy.db"
    with closing(sqlite3.connect(str(source))) as src, closing(sqlite3.connect(str(copy))) as dst:
        src.backup(dst)
    monkeypatch.setattr(db_manager, "_override_path", copy)
    monkeypatch.setattr(db_manager, "_initialized_path", None)
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    return copy


@pytest.mark.parametrize("first_action", ["lookup", "create", "text"])
def test_exact_manager_complaint_http_and_replay(copied_live_db, monkeypatch, first_action):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) > 1:
            return httpx.Response(400, json={"error": {"code": 400, "message": "Unexpected extra turn"}})
        if first_action == "lookup":
            part = {"functionCall": {"id": "lookup", "name": "lookup_customer_history", "args": {}}}
        elif first_action == "create":
            part = {"functionCall": {"id": "create", "name": "create_or_update_ticket", "args": {
                "category": "Support", "priority": "Medium", "sentiment": "Neutral",
                "summary": "Service failure", "reasoning": "Customer requests a manager."}}}
        else:
            part = {"text": "I understand your concern."}
        return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}]})

    sdk = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    rid = "complaint-http-" + uuid4().hex
    payload = {"message": COMPLAINT, "user_name": "Synthetic", "user_email": "synthetic@example.invalid",
               "session_id": "synthetic-" + uuid4().hex, "request_id": rid}
    try:
        with TestClient(app) as client:
            response = client.post("/api/chat", json=payload)
            assert response.status_code == 200
            result = ChatResponse.model_validate(response.json())
            assert result.ticket_logged and result.human_escalation_required and not result.is_mock
            assert result.category.value == "Complaint" and result.enquiry_id in result.reply
            assert client.post("/api/chat", json=payload).json() == response.json()
            assert client.get(f"/api/enquiries/{result.enquiry_id}/traces").status_code == 200
    finally:
        sdk.close()
    with closing(sqlite3.connect(str(copied_live_db))) as conn:
        assert conn.execute("SELECT state FROM chat_requests WHERE request_id=?", (rid,)).fetchone()[0] == "complete"
        for table in ("enquiries", "escalations"):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE enquiry_id=?", (result.enquiry_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM agent_traces WHERE enquiry_id=?", (result.enquiry_id,)).fetchone()[0] >= 3
    assert len(calls) == 1


def test_saved_escalation_trace_failure_is_reported(copied_live_db, monkeypatch, caplog):
    from types import SimpleNamespace

    def generate(**kwargs):
        return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
            SimpleNamespace(function_call=None, text="I understand your concern.")]))])

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(db_manager, "save_agent_traces", lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("PRIVATE-MARKER")))
    payload = {"message": COMPLAINT, "user_name": "Synthetic", "user_email": "synthetic@example.invalid",
               "request_id": "failure-" + uuid4().hex}
    with TestClient(app) as client:
        response = client.post("/api/chat", json=payload)
        assert response.status_code == 503 and "queued for human review" in response.json()["detail"]
        assert client.post("/api/chat", json=payload).status_code == 409
    assert "PRIVATE-MARKER" not in caplog.text
    assert "ticket_saved=True" in caplog.text and "escalation_saved=True" in caplog.text

from uuid import uuid4
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.agent.support_agent import support_agent
from app.database import db_manager
from app.main import app
from app.services.llm_client import llm_client


@pytest.mark.parametrize("message", ["hello", "Hi!", " good morning ", "GOOD AFTERNOON.", "hey"])
def test_live_mode_greeting_without_model_or_ticket(monkeypatch, message):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")

    def unexpected_model():
        pytest.fail("A greeting should not call Gemini")

    monkeypatch.setattr(llm_client, "get_genai_client", unexpected_model)
    payload = {
        "message": message,
        "session_id": "greeting-" + uuid4().hex,
        "request_id": "greeting-" + uuid4().hex,
        "user_name": "Synthetic",
        "user_email": "synthetic@example.invalid",
    }
    with TestClient(app) as client:
        response = client.post("/api/chat", json=payload)
        assert response.status_code == 200
        result = response.json()
        assert result["execution_mode"] == "local_greeting"
        assert result["reply"] and "help" in result["reply"].lower()
        assert not result["ticket_logged"] and not result["human_escalation_required"]
        assert not result["is_mock"] and not result["agent_steps"] and not result["retrieved_sources"]
        assert client.post("/api/chat", json=payload).json() == result
    assert not db_manager.list_enquiries()
    assert not db_manager.list_escalations()
    assert len(db_manager.get_session_messages(payload["session_id"])) == 2


@pytest.mark.parametrize("message", [
    "Hello, my invoice is incorrect",
    "Hi, I need a manager",
    "Good morning, can you help me log in?",
    "Hello is shown on the error screen",
])
def test_greetings_with_substantive_requests_are_not_intercepted(message):
    assert not support_agent._is_pure_greeting(message)


def test_greeting_storage_failure_has_sanitized_diagnostic(monkeypatch, caplog):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")

    def fail_storage(*args, **kwargs):
        raise sqlite3.OperationalError("PRIVATE-TEST-MARKER")

    monkeypatch.setattr(db_manager, "add_message", fail_storage)
    caplog.set_level(logging.ERROR, logger="app.processing")
    with TestClient(app) as client:
        response = client.post("/api/chat", json={
            "message": "hello", "user_name": "Synthetic", "user_email": "synthetic@example.invalid",
        })
    assert response.status_code == 503
    assert "Diagnostic reference" in response.json()["detail"]
    assert "stage=agent.greeting exception=OperationalError" in caplog.text
    assert "PRIVATE-TEST-MARKER" not in caplog.text

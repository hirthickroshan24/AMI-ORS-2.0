from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agent.support_agent import support_agent
from app.database import db_manager
from app.main import app
from app.models import ChatRequest
from app.services.llm_client import llm_client


def request(message, session="chat-ux", email="alex@example.com"):
    return ChatRequest(message=message, session_id=session, user_name="Alex Rivera", user_email=email)


@pytest.mark.parametrize("details", [
    {"user_name": "  ", "user_email": "alex@example.com"},
    {"user_name": "Alex", "user_email": "invalid"},
    {"user_name": "Alex", "user_email": ""},
])
def test_customer_details_are_required(details):
    response = TestClient(app).post("/api/chat", json={"message": "Please create a ticket", **details})
    assert response.status_code == 422
    assert db_manager.list_enquiries() == []


def test_offline_followup_and_new_session():
    greeting = support_agent.run(request("Hello"))
    assert "Alex Rivera" in greeting.reply
    followup = support_agent.run(request("Hello"))
    assert "Alex Rivera" not in followup.reply
    thanks = support_agent.run(request("Thanks"))
    assert not thanks.ticket_logged
    first = support_agent.run(request("What is your refund policy?", session="faq"))
    second = support_agent.run(request("What about cancellations?", session="faq"))
    assert not first.ticket_logged and not second.ticket_logged
    search = next(s for s in second.agent_steps if s.tool_name == "search_knowledge_base")
    assert "refund policy" in search.tool_args["query"]
    fresh = support_agent.run(request("Hello", session="new-chat"))
    assert "Alex Rivera" in fresh.reply
    assert db_manager.list_enquiries() == []


def test_offline_status_uses_customer_history_without_creating_ticket():
    first = support_agent.run(request("I cannot log in to my account."))
    assert first.ticket_logged
    status = support_agent.run(request("What is the status of my ticket?"))
    assert first.enquiry_id in status.reply
    assert "Open" in status.reply
    assert not status.ticket_logged
    assert len(db_manager.list_enquiries()) == 1
    assert any(s.tool_name == "lookup_customer_history" for s in status.agent_steps)
    other = support_agent.run(request("What is the status of my ticket?", email="other@example.com"))
    assert first.enquiry_id not in other.reply


def test_live_model_receives_history_and_avoids_repeated_greeting(monkeypatch):
    prompts = []

    def generate_content(model, contents, config):
        prompts.append(contents[0].parts[0].text)
        reply = "Hello Alex Rivera, how can I help?" if len(prompts) == 1 else "Hello Alex Rivera, let’s continue."
        return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(
            role="model", parts=[SimpleNamespace(function_call=None, text=reply)]
        ))])

    monkeypatch.setattr(llm_client, "is_live_gemini_available", lambda: True)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(
        models=SimpleNamespace(generate_content=generate_content)
    ))
    monkeypatch.setattr(llm_client, "record_runtime_status", lambda *args: None)
    first = support_agent.run(request("Hello, can you explain your service?"))
    second = support_agent.run(request("Can you explain more?"))
    assert not first.is_mock and not second.is_mock
    assert "User: Hello, can you explain your service?" in prompts[1]
    assert "Assistant: Hello Alex Rivera" in prompts[1]
    assert second.reply == "let’s continue."
    support_agent.run(request("Can you explain your service?", session="fresh-live"))
    assert "No previous messages" in prompts[2]


def test_live_unverified_ticket_status_is_not_reported(monkeypatch):
    def generate_content(**kwargs):
        return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(
            role="model", parts=[SimpleNamespace(function_call=None, text="Your ticket is resolved.")]
        ))])

    monkeypatch.setattr(llm_client, "is_live_gemini_available", lambda: True)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(
        models=SimpleNamespace(generate_content=generate_content)
    ))
    monkeypatch.setattr(llm_client, "record_runtime_status", lambda *args: None)
    response = support_agent.run(request("What is my ticket status?"))
    assert "resolved" not in response.reply
    assert "couldn’t verify" in response.reply
    assert not response.ticket_logged

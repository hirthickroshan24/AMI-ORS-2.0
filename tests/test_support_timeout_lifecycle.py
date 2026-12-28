"""Exercise live-agent control flow with an in-process Gemini transport and temporary SQLite."""

import json
import importlib
import sqlite3
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types

from app.agent import support_agent
from app.agent.support_agent import AgentServiceError
from app.agent.tools import agent_toolbox, kb_tool
from app.database import db_manager
from app.main import app
from app.services.llm_client import llm_client


def model_response(parts):
    return httpx.Response(200, json={"candidates": [{
        "content": {"role": "model", "parts": parts}, "finishReason": "STOP",
    }]})


def call(name, args):
    return {"functionCall": {"id": name, "name": name, "args": args}}


@pytest.mark.parametrize("failure", ["504", "503", "429", "read_timeout", "connect_timeout", "deadline"])
def test_support_before_persistence_uses_local_fallback_and_replays(monkeypatch, failure):
    attempts = []

    def generate(**kwargs):
        attempts.append(1)
        if failure == "deadline":
            raise AgentServiceError(timed_out=True)
        if failure == "read_timeout":
            raise httpx.ReadTimeout("synthetic")
        if failure == "connect_timeout":
            raise httpx.ConnectTimeout("synthetic")
        error = RuntimeError("synthetic")
        error.code = int(failure)
        raise error

    from types import SimpleNamespace
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    payload = {"message": "My dashboard is extremely slow. Please help me troubleshoot.",
               "user_name": "Synthetic", "user_email": "synthetic@example.invalid", "request_id": "support-retry"}
    with TestClient(app) as client:
        first = client.post("/api/chat", json=payload)
        assert first.status_code == 200 and first.json()["execution_mode"] == "local_fallback"
        assert first.json()["ticket_logged"] and first.json()["category"] == "Support"
        retry = client.post("/api/chat", json=payload)
        replay = client.post("/api/chat", json=payload)
    assert retry.status_code == replay.status_code == 200
    assert first.json() == retry.json() == replay.json()
    assert len(db_manager.list_enquiries()) == 1 and len(attempts) == 1


@pytest.mark.parametrize("stage", ["retrieval", "ticket", "routing", "final", "empty_response"])
def test_support_deadline_reconciles_saved_actions(monkeypatch, stage):
    generations, actions = [], []
    original_tool = agent_toolbox.execute_tool

    def tool(ctx, name, args, **kwargs):
        result = original_tool(ctx, name, args, **kwargs)
        if name in ("create_or_update_ticket", "route_to_department"):
            actions.append(name)
        if (stage == "retrieval" and name == "search_knowledge_base" and ctx.execution_mode != "local_fallback" or
            stage == "ticket" and name == "create_or_update_ticket" or
            stage == "routing" and name == "route_to_department"):
            raise AgentServiceError(timed_out=True)
        return result

    def handler(request):
        generations.append(json.loads(request.content))
        if len(generations) == 1:
            return model_response([call("search_knowledge_base", {"query": "dashboard performance"})])
        if len(generations) == 2:
            return model_response([
                call("create_or_update_ticket", {"category": "Support", "priority": "Medium", "sentiment": "Neutral",
                     "summary": "Dashboard performance", "reasoning": "Support request"}),
                call("route_to_department", {"departments": ["Support"], "summary": "Dashboard performance"}),
            ])
        if stage == "empty_response":
            return httpx.Response(200, json={"candidates": []})
        return httpx.Response(504, json={"error": {"code": 504, "message": "Synthetic timeout"}})

    sdk = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    monkeypatch.setattr(agent_toolbox, "execute_tool", tool)
    monkeypatch.setattr(kb_tool, "search", lambda *a, **kw: [{"source": "test-guide", "score": 0.9,
                                                            "text": "Synthetic guidance", "section": "Test"}])
    payload = {"message": "My dashboard is extremely slow. Please help me troubleshoot.",
               "user_name": "Synthetic", "user_email": "synthetic@example.invalid", "request_id": "support-stage"}
    try:
        with TestClient(app) as client:
            response = client.post("/api/chat", json=payload)
            replay = client.post("/api/chat", json=payload)
    finally:
        sdk.close()
    if stage == "retrieval":
        assert response.status_code == replay.status_code == 200 and response.json() == replay.json()
        assert response.json()["execution_mode"] == "local_fallback" and replay.json()["ticket_logged"]
        assert len(db_manager.list_enquiries()) == 1
        assert actions.count("create_or_update_ticket") == actions.count("route_to_department") == 1
    else:
        assert response.status_code == replay.status_code == 200 and response.json() == replay.json()
        data = response.json()
        assert data["execution_mode"] == "local_action_confirmation" and data["ticket_logged"]
        assert data["retrieved_sources"][0]["source"] == "test-guide"
        confirmation = next(s for s in data["agent_steps"] if s["tool_name"] == "local_action_confirmation")
        assert confirmation["tool_output"]["partial"] == (stage == "ticket")
        assert len(db_manager.list_enquiries()) == 1
        assert actions.count("create_or_update_ticket") == 1
        assert actions.count("route_to_department") == (0 if stage == "ticket" else 1)
        with db_manager._connect() as conn:
            assert conn.execute("SELECT count(*) FROM email_logs").fetchone()[0] == (1 if stage == "ticket" else 2)


@pytest.mark.parametrize("after_ticket", [False, True])
def test_elapsed_agent_deadline_recovers_without_more_generations(monkeypatch, after_ticket):
    clock = [0]
    calls = []
    original_tool = agent_toolbox.execute_tool

    def tool(ctx, name, args, **kwargs):
        result = original_tool(ctx, name, args, **kwargs)
        if name == "create_or_update_ticket":
            clock[0] = 100
        return result

    def monotonic():
        if not after_ticket and calls:
            return 100
        return clock[0]

    def generate(**kwargs):
        calls.append(1)
        if not after_ticket:
            clock[0] = 100
            return types.GenerateContentResponse.model_validate({"candidates": [{"content": {"role": "model", "parts": [{"text": "Late response"}]}}]})
        return types.GenerateContentResponse.model_validate({"candidates": [{"content": {"role": "model", "parts": [
            call("create_or_update_ticket", {"category": "Support", "priority": "Medium", "sentiment": "Neutral",
                 "summary": "Dashboard performance", "reasoning": "Support request"}),
            call("route_to_department", {"departments": ["Support"], "summary": "Dashboard performance"}),
        ]}}]})

    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    agent_module = importlib.import_module("app.agent.support_agent")
    monkeypatch.setattr(agent_module, "time", SimpleNamespace(monotonic=monotonic, time=time.time))
    monkeypatch.setattr(agent_toolbox, "execute_tool", tool)
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    payload = {"message": "My dashboard is slow.", "user_name": "Synthetic",
               "user_email": "synthetic@example.invalid", "request_id": "elapsed-deadline"}
    with TestClient(app) as client:
        response = client.post("/api/chat", json=payload)
        replay = client.post("/api/chat", json=payload)
    assert len(calls) == 1
    if after_ticket:
        assert response.status_code == replay.status_code == 200 and response.json() == replay.json()
        assert "routing has not been confirmed" in response.json()["reply"]
        assert len(db_manager.list_enquiries()) == 1
    else:
        assert response.status_code == replay.status_code == 200 and response.json() == replay.json()
        assert response.json()["execution_mode"] == "local_fallback" and len(db_manager.list_enquiries()) == 1


def test_unavailable_database_does_not_claim_no_ticket(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(support_agent, "_run_gemini_agent", lambda *a, **kw: (_ for _ in ()).throw(AgentServiceError(timed_out=True)))
    monkeypatch.setattr(db_manager, "get_enquiry", lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("synthetic")))
    payload = {"message": "My dashboard is slow.", "user_name": "Synthetic",
               "user_email": "synthetic@example.invalid", "request_id": "unknown-status"}
    with TestClient(app) as client:
        response = client.post("/api/chat", json=payload)
        retry = client.post("/api/chat", json=payload)
    assert response.status_code == 504 and response.json()["submission_state"] == "unknown"
    assert retry.status_code == 409 and retry.json()["submission_state"] == "unknown"


def test_retrieval_timeout_is_logged_and_does_not_create_a_ticket(monkeypatch, caplog):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return model_response([call("search_knowledge_base", {"query": "dashboard performance"})])
        return httpx.Response(504, json={"error": {"code": 504, "message": "Synthetic timeout"}})

    sdk = genai.Client(api_key="test-placeholder", http_options=types.HttpOptions(
        base_url="http://127.0.0.1:1", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: sdk)
    monkeypatch.setattr(kb_tool, "search", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("synthetic")))
    try:
        with TestClient(app) as client:
            response = client.post("/api/chat", json={"message": "My dashboard is slow.",
                "user_name": "Synthetic", "user_email": "synthetic@example.invalid", "request_id": "retrieval-timeout"})
    finally:
        sdk.close()
    assert response.status_code == 200 and response.json()["execution_mode"] == "local_fallback"
    assert "stage=tool.knowledge exception=TimeoutError" in caplog.text
    assert len(db_manager.list_enquiries()) == 1 and len(calls) == 2

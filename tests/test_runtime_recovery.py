from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import config
from app.agent import support_agent
from app.agent.support_agent import AgentServiceError
from app.main import app
from app.services.llm_client import llm_client


def test_database_default_ignores_legacy_demo_override(monkeypatch, tmp_path):
    monkeypatch.setenv("SQLITE_DB_PATH", str(tmp_path / "demo.sqlite3"))
    monkeypatch.setattr(config, "_SQLITE_OVERRIDE", None)
    assert config.get_settings().resolve_path(config.get_settings().SQLITE_DB_PATH) == (
        config.BASE_DIR / "data/storage/ami_ors.db"
    )
    monkeypatch.setattr(config, "_SQLITE_OVERRIDE", str(tmp_path / "isolated.db"))
    assert config.get_settings().SQLITE_DB_PATH == str(tmp_path / "isolated.db")


def test_health_does_not_probe_live_service_by_default(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(llm_client, "test_connection", lambda: (_ for _ in ()).throw(AssertionError("unexpected probe")))
    assert llm_client.get_verified_status()["mode"] == "gemini_configured"


def test_live_timeout_returns_504_and_never_simulates(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(support_agent, "_run_gemini_agent", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(support_agent, "_run_mock_simulation", lambda *a, **kw: (_ for _ in ()).throw(AssertionError()))
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"message": "Help with login", "user_name": "Test", "user_email": "test@example.com"})
    assert response.status_code == 504
    assert "timed out" in response.json()["detail"]


def test_live_requests_have_bounded_timeout_and_no_retries(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder")
    seen = []

    def generate_content(model, contents, config):
        seen.append(config.http_options)
        return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(
            role="model", parts=[SimpleNamespace(function_call=None, text="Test response")]
        ))])

    monkeypatch.setattr(llm_client, "get_genai_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    from app.models import ChatRequest
    result = support_agent.run(ChatRequest(message="Hello, I need help", user_name="Test", user_email="test@example.com"))
    assert not result.is_mock
    assert len(seen) == 1
    assert 0 < seen[0].timeout <= 20000
    assert seen[0].retry_options.attempts == 1

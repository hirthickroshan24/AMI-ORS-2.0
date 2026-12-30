from app import config
import pytest
from app.database import db_manager
from app.services import ingestion_service


@pytest.fixture(autouse=True)
def isolated_test_environment(tmp_path, monkeypatch):
    """Isolates SQLite DB, KB uploads, and forces safe mock defaults during pytest."""
    monkeypatch.setattr(config, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6.1-terra")
    monkeypatch.setenv("AI_FALLBACK_ENABLED", "False")
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "")
    monkeypatch.setenv("MAX_AGENT_STEPS", "6")
    test_db = tmp_path / "test_ami_ors.db"
    monkeypatch.setattr(db_manager, "_override_path", test_db)
    monkeypatch.setattr(db_manager, "_initialized_path", None)
    db_manager.ensure_initialized()

    # Force offline mock LLM & mock email so tests never hit external APIs or send real emails
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "True")
    monkeypatch.setenv("EMAIL_MODE", "mock")
    monkeypatch.setenv("PINECONE_API_KEY", "")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "")

    # Isolate ingestion output directory so tests do not write to production data/knowledge_base
    test_kb_dir = tmp_path / "kb"
    test_kb_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ingestion_service, "kb_dir", test_kb_dir)

    yield

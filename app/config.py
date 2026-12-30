import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import List, Optional
from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
# Capture the opt-in before dotenv is loaded. Normal runs always use the
# project database; isolated runs must explicitly select another file.
_SQLITE_OVERRIDE = os.environ.get("AMI_SQLITE_OVERRIDE")
_request_settings = ContextVar("ami_request_settings", default=None)
DEFAULT_SQLITE_DB_PATH = "data/storage/ami_ors.db"
load_dotenv(BASE_DIR / ".env", override=True)


class Settings(BaseSettings):
    # LLM & Embeddings Provider (Google Gemini primary; embeddings always use Gemini)
    LLM_PROVIDER: str = Field(default="gemini", description="gemini | openai | mock")
    GEMINI_API_KEY: Optional[str] = Field(default=None)
    GEMINI_MODEL: str = Field(default="gemini-3.8-flash")
    EMBEDDING_MODEL: str = Field(default="gemini-embedding-001")
    OFFLINE_MOCK_MODE: bool = Field(default=False)
    MAX_AGENT_STEPS: int = Field(default=6, ge=1, le=12)
    GEMINI_TIMEOUT_SECONDS: int = Field(default=20, ge=1, le=120)
    GEMINI_SINGLE_TURN_SECONDS: int = Field(default=35, ge=1, le=120)
    AGENT_MAX_SECONDS: int = Field(default=45, ge=1, le=180)

    # OpenAI (optional alternative provider for the agent's tool-calling loop only;
    # RAG/embeddings/classifier stay on Gemini regardless of LLM_PROVIDER)
    OPENAI_API_KEY: Optional[str] = Field(default=None)
    OPENAI_MODEL: str = Field(default="gpt-6.1-terra")
    OPENAI_TIMEOUT_SECONDS: int = Field(default=20, ge=1, le=120)
    AI_FALLBACK_ENABLED: bool = Field(default=False)

    # Pinecone Vector Database (Optional)
    PINECONE_API_KEY: Optional[str] = Field(default=None)
    PINECONE_INDEX_NAME: str = Field(default="customer-support-kb")
    PINECONE_CLOUD: str = Field(default="aws")
    PINECONE_REGION: str = Field(default="us-east-1")

    # Email / SMTP (Mock by default for safety)
    EMAIL_MODE: str = Field(default="mock", description="mock | smtp")
    SMTP_HOST: str = Field(default="smtp.gmail.com")
    SMTP_PORT: int = Field(default=587)
    SMTP_USER: Optional[str] = Field(default=None)
    SMTP_PASSWORD: Optional[str] = Field(default=None)
    SMTP_FROM_NAME: str = Field(default="Customer Support AI")

    # Department Emails
    ADMIN_EMAIL: Optional[str] = Field(default="admin@example.com")
    SALES_EMAIL: Optional[str] = Field(default="sales@example.com")
    SUPPORT_EMAIL: Optional[str] = Field(default="support@example.com")
    COMPLAINT_EMAIL: Optional[str] = Field(default="complaints@example.com")
    BILLING_EMAIL: Optional[str] = Field(default="billing@example.com")

    # Google Sheets & Google Drive (Optional)
    GOOGLE_SERVICE_ACCOUNT_FILE: str = Field(default="credentials.json")
    GOOGLE_SHEET_ID: Optional[str] = Field(default=None)
    GOOGLE_DRIVE_FOLDER_ID: Optional[str] = Field(default=None)

    # SQLite & Security
    SQLITE_DB_PATH: str = Field(default=DEFAULT_SQLITE_DB_PATH)
    CORS_ALLOWED_ORIGINS: str = Field(default="http://127.0.0.1:8000,http://localhost:8000")
    ADMIN_SETTINGS_TOKEN: Optional[str] = Field(default=None)

    # Server
    HOST: str = Field(default="127.0.0.1")
    PORT: int = Field(default=8000)
    DEBUG: bool = Field(default=True)

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def resolve_path(self, path_str: str) -> Path:
        p = Path(path_str)
        return p if p.is_absolute() else (BASE_DIR / p)

    def get_cors_origins(self) -> List[str]:
        origins = [o.strip() for o in (self.CORS_ALLOWED_ORIGINS or "").split(",") if o.strip()]
        return origins or ["http://127.0.0.1:8000", "http://localhost:8000"]


def get_settings() -> Settings:
    current = _request_settings.get()
    if current is not None:
        return current
    load_dotenv(BASE_DIR / ".env", override=True)
    return Settings(SQLITE_DB_PATH=_SQLITE_OVERRIDE or DEFAULT_SQLITE_DB_PATH)


@contextmanager
def settings_scope():
    """Reuse one configuration snapshot throughout an agent request."""
    token = _request_settings.set(get_settings())
    try:
        yield
    finally:
        _request_settings.reset(token)


settings = get_settings()

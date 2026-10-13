from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from typing import Optional
from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=True)

class Settings(BaseSettings):
    # LLM Settings
    LLM_PROVIDER: str = Field(default="openai", description="openai | gemini")
    OPENAI_API_KEY: Optional[str] = Field(default=None)
    OPENAI_MODEL: str = Field(default="gpt-4o-mini")

    GEMINI_API_KEY: Optional[str] = Field(default=None)
    GEMINI_MODEL: str = Field(default="gemini-3.8-flash")

    # Embeddings Settings
    EMBEDDING_PROVIDER: str = Field(default="gemini", description="openai | gemini")
    EMBEDDING_MODEL: str = Field(default="models/gemini-embedding-001")

    # Pinecone
    PINECONE_API_KEY: Optional[str] = Field(default=None)
    PINECONE_INDEX_NAME: str = Field(default="customer-support-kb")
    PINECONE_CLOUD: str = Field(default="aws")
    PINECONE_REGION: str = Field(default="us-east-1")

    # Email / SMTP
    SMTP_HOST: str = Field(default="smtp.gmail.com")
    SMTP_PORT: int = Field(default=587)
    SMTP_USER: Optional[str] = Field(default=None)
    SMTP_PASSWORD: Optional[str] = Field(default=None)
    SMTP_FROM_NAME: str = Field(default="Customer Support AI")

    # Department Emails
    ADMIN_EMAIL: Optional[str] = Field(default=None)
    SALES_EMAIL: Optional[str] = Field(default=None)
    SUPPORT_EMAIL: Optional[str] = Field(default=None)
    COMPLAINT_EMAIL: Optional[str] = Field(default=None)
    BILLING_EMAIL: Optional[str] = Field(default=None)

    # Google Sheets & Google Drive
    GOOGLE_SERVICE_ACCOUNT_FILE: str = Field(default="credentials.json")
    GOOGLE_SHEET_ID: Optional[str] = Field(default=None)
    GOOGLE_DRIVE_FOLDER_ID: Optional[str] = Field(default=None)

    # Server
    HOST: str = Field(default="127.0.0.1")
    PORT: int = Field(default=8000)
    DEBUG: bool = Field(default=True)

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

def get_settings() -> Settings:
    load_dotenv(BASE_DIR / ".env", override=True)
    return Settings()

settings = get_settings()

import logging
from typing import Any, Dict, Optional
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.agent import support_agent
from app.config import BASE_DIR, get_settings, settings
from app.database import db_manager
from app.models import (
    ChatRequest,
    ChatResponse,
    EscalationUpdateRequest,
    IngestResponse,
    TicketStatusUpdateRequest,
)
from app.services import (
    ingestion_service,
    llm_client,
    notification_service,
    sheets_service,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="AMI-ORS 2.0 — Agentic AI Customer Support Platform",
    version="2.0.0",
    description="Gemini-powered Autonomous Customer Support Agent with Dynamic Tool Calling, RAG, SQLite, and Human-in-the-Loop Escalation.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type", "X-Admin-Token"],
)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))

ALLOWED_SETTING_KEYS = {
    "LLM_PROVIDER",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "EMBEDDING_MODEL",
    "OFFLINE_MOCK_MODE",
    "PINECONE_API_KEY",
    "PINECONE_INDEX_NAME",
    "EMAIL_MODE",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "ADMIN_EMAIL",
    "SALES_EMAIL",
    "SUPPORT_EMAIL",
    "COMPLAINT_EMAIL",
    "BILLING_EMAIL",
    "GOOGLE_SHEET_ID",
    "GOOGLE_DRIVE_FOLDER_ID",
}


@app.get("/", response_class=HTMLResponse)
async def get_index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#2563eb"/>'
        '<path d="M20 26h24v16H20z" fill="none" stroke="#fff" stroke-width="4" rx="4"/>'
        '<circle cx="27" cy="34" r="2.5" fill="#fff"/><circle cx="37" cy="34" r="2.5" fill="#fff"/>'
        '<path d="M32 16v8" stroke="#fff" stroke-width="4" stroke-linecap="round"/>'
        '</svg>'
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/api/health")
async def health_check(verify: bool = Query(False)):
    curr = get_settings()
    gemini_status = await run_in_threadpool(llm_client.get_verified_status, verify)
    return {
        "status": "ok",
        "version": "2.0.0",
        "llm_provider": "gemini",
        "gemini_model": curr.GEMINI_MODEL,
        "gemini_connected": gemini_status["connected"],
        "gemini_mode": gemini_status["mode"],
        "gemini_status_message": gemini_status["message"],
        "live_gemini_configured": gemini_status["connected"],
        "offline_mock_mode": curr.OFFLINE_MOCK_MODE,
        "email_mode": (curr.EMAIL_MODE or "mock").lower(),
        "database": "sqlite",
    }


@app.post("/api/chat", response_model=ChatResponse)
async def process_chat(req: ChatRequest):
    """Runs the Autonomous Support Agent with dynamic tool calling, RAG, and policy guardrails."""
    return await run_in_threadpool(support_agent.run, req)


@app.post("/api/ingest", response_model=IngestResponse)
async def ingest_document(
    file: Optional[UploadFile] = File(None),
    google_drive_file_id: Optional[str] = Form(None),
):
    """Knowledge Base Ingestion Pipeline (Upload or Google Drive -> PDF/Text Extract -> Chunk -> Pinecone/Local KB)."""
    if google_drive_file_id:
        content_bytes = await run_in_threadpool(
            ingestion_service.download_from_google_drive, google_drive_file_id.strip()
        )
        if not content_bytes:
            raise HTTPException(status_code=400, detail="Could not download file from Google Drive.")
        try:
            return await run_in_threadpool(
                ingestion_service.process_and_index_bytes,
                f"gdrive_{google_drive_file_id.strip()}.txt",
                content_bytes,
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    if file:
        content_bytes = await file.read()
        if not content_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        try:
            return await run_in_threadpool(
                ingestion_service.process_and_index_bytes,
                file.filename or "uploaded_doc.txt",
                content_bytes,
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    raise HTTPException(status_code=400, detail="Provide either a file upload or a google_drive_file_id.")


@app.get("/api/kb/files")
async def list_kb_files():
    return await run_in_threadpool(ingestion_service.list_kb_files)


@app.get("/api/enquiries")
async def get_enquiries(
    category: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None, max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    return await run_in_threadpool(sheets_service.list_all_enquiries, limit, category, status, search, offset)


@app.get("/api/enquiries/{enquiry_id}/traces")
async def get_enquiry_traces(enquiry_id: str):
    enquiry = await run_in_threadpool(db_manager.get_enquiry, enquiry_id)
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found.")
    traces = await run_in_threadpool(db_manager.get_agent_traces, enquiry_id)
    return {"enquiry": enquiry, "agent_steps": traces}


@app.patch("/api/enquiries/{enquiry_id}/status")
async def update_enquiry_status(enquiry_id: str, payload: TicketStatusUpdateRequest):
    updated = await run_in_threadpool(db_manager.update_enquiry_status, enquiry_id, payload.status.value)
    if not updated:
        raise HTTPException(status_code=404, detail="Enquiry not found.")
    return updated


@app.get("/api/escalations")
async def get_escalations(status: Optional[str] = Query(None)):
    return await run_in_threadpool(db_manager.list_escalations, status)


@app.patch("/api/escalations/{enquiry_id}")
async def update_escalation(enquiry_id: str, payload: EscalationUpdateRequest):
    updated = await run_in_threadpool(
        db_manager.update_escalation,
        enquiry_id,
        payload.status.value,
        payload.reviewer_notes,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Escalation record not found.")
    return updated


@app.get("/api/email-logs")
async def get_email_logs(limit: int = Query(50, ge=1, le=200)):
    return await run_in_threadpool(db_manager.list_email_logs, limit)


class UpdateSettingsRequest(BaseModel):
    settings: Dict[str, str]


@app.get("/api/settings")
async def get_current_settings():
    curr = get_settings()
    return {
        "LLM_PROVIDER": "gemini",
        "GEMINI_API_KEY_SET": bool(curr.GEMINI_API_KEY),
        "GEMINI_MODEL": curr.GEMINI_MODEL,
        "EMBEDDING_MODEL": curr.EMBEDDING_MODEL,
        "OFFLINE_MOCK_MODE": curr.OFFLINE_MOCK_MODE,
        "PINECONE_API_KEY_SET": bool(curr.PINECONE_API_KEY),
        "PINECONE_INDEX_NAME": curr.PINECONE_INDEX_NAME,
        "EMAIL_MODE": (curr.EMAIL_MODE or "mock").lower(),
        "SMTP_USER": curr.SMTP_USER or "",
        "SMTP_PASSWORD_SET": bool(curr.SMTP_PASSWORD),
        "ADMIN_EMAIL": curr.ADMIN_EMAIL or "",
        "SALES_EMAIL": curr.SALES_EMAIL or "",
        "SUPPORT_EMAIL": curr.SUPPORT_EMAIL or "",
        "COMPLAINT_EMAIL": curr.COMPLAINT_EMAIL or "",
        "BILLING_EMAIL": curr.BILLING_EMAIL or "",
        "GOOGLE_SERVICE_ACCOUNT_FILE": curr.GOOGLE_SERVICE_ACCOUNT_FILE,
        "GOOGLE_SHEET_ID": curr.GOOGLE_SHEET_ID or "",
        "GOOGLE_DRIVE_FOLDER_ID": curr.GOOGLE_DRIVE_FOLDER_ID or "",
        "ADMIN_TOKEN_REQUIRED": bool(curr.ADMIN_SETTINGS_TOKEN),
    }


@app.post("/api/settings")
async def update_settings(
    req: UpdateSettingsRequest,
    x_admin_token: Optional[str] = Header(None),
):
    curr = get_settings()
    if curr.ADMIN_SETTINGS_TOKEN and x_admin_token != curr.ADMIN_SETTINGS_TOKEN:
        raise HTTPException(status_code=403, detail="Valid X-Admin-Token header required to update settings.")

    invalid_keys = [k for k in req.settings.keys() if k not in ALLOWED_SETTING_KEYS]
    if invalid_keys:
        raise HTTPException(status_code=400, detail=f"Unsupported configuration keys: {invalid_keys}")

    env_path = BASE_DIR / ".env"
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []

    config_map = {k: v for k, v in req.settings.items() if v is not None}
    updated_lines = []
    keys_handled = set()

    for line in existing_lines:
        if "=" in line and not line.strip().startswith("#"):
            k, _ = line.split("=", 1)
            k = k.strip()
            if k in config_map:
                sanitized_val = str(config_map[k]).replace("\n", "").replace("\r", "")
                updated_lines.append(f"{k}={sanitized_val}")
                keys_handled.add(k)
                continue
        updated_lines.append(line)

    for k, v in config_map.items():
        if k not in keys_handled:
            sanitized_val = str(v).replace("\n", "").replace("\r", "")
            updated_lines.append(f"{k}={sanitized_val}")

    env_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
    llm_client.invalidate_status_cache()
    return {"status": "success", "message": "Settings updated successfully."}


@app.post("/api/settings/test-connection")
async def test_connection(data: Dict[str, str]):
    service = data.get("service")
    if service == "llm":
        return await run_in_threadpool(llm_client.test_connection)

    if service == "pinecone":
        curr = get_settings()
        if not curr.PINECONE_API_KEY:
            return {"service": "Pinecone", "connected": False, "message": "PINECONE_API_KEY not configured"}
        try:
            def _check_pinecone():
                from pinecone import Pinecone

                pc = Pinecone(api_key=curr.PINECONE_API_KEY)
                indexes = [idx.name for idx in pc.list_indexes()]
                return indexes

            indexes = await run_in_threadpool(_check_pinecone)
            return {"service": "Pinecone", "connected": True, "message": f"Connected to Pinecone. Indexes: {indexes}"}
        except Exception as e:
            return {"service": "Pinecone", "connected": False, "message": f"Pinecone error: {type(e).__name__}: {str(e)[:150]}"}

    if service == "smtp":
        res = await run_in_threadpool(notification_service.test_smtp_connection)
        return {"service": "Email / SMTP", "connected": res.get("connected", False), "message": res.get("message", "")}

    if service == "sheets":
        res = await run_in_threadpool(sheets_service.test_connection)
        return {"service": "Google Sheets", "connected": res.get("connected", False), "message": res.get("message", "")}

    return {"service": service or "unknown", "connected": False, "message": "Unsupported service"}

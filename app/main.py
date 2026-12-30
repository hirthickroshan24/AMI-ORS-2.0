import logging
from typing import Any, Dict, Optional
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import ResponseValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.agent import support_agent
from app.agent.support_agent import AgentServiceError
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
from app.timing import diagnostic_id, diagnostic_scope, log_failure, mark_progress, timed_stage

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
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "AI_FALLBACK_ENABLED",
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
    active_provider = (curr.LLM_PROVIDER or "gemini").strip().lower()
    if active_provider not in ("gemini", "openai"):
        active_provider = "gemini"
    return {
        "status": "ok",
        "version": "2.0.0",
        "llm_provider": active_provider,
        "gemini_model": curr.GEMINI_MODEL,
        "gemini_connected": gemini_status["connected"],
        "gemini_mode": gemini_status["mode"],
        "gemini_status_message": gemini_status["message"],
        "live_gemini_configured": gemini_status["connected"],
        "openai_model": curr.OPENAI_MODEL,
        "openai_configured": bool(curr.OPENAI_API_KEY and curr.OPENAI_API_KEY.strip()),
        "ai_fallback_enabled": curr.AI_FALLBACK_ENABLED,
        "offline_mock_mode": curr.OFFLINE_MOCK_MODE,
        "chat_timeout_ms": max(75000, (curr.AGENT_MAX_SECONDS + 30) * 1000),
        "email_mode": (curr.EMAIL_MODE or "mock").lower(),
        "database": "sqlite",
        "database_file": db_manager.db_path.name,
        "database_is_default": db_manager.db_path.resolve() == (BASE_DIR / "data/storage/ami_ors.db").resolve(),
    }


@app.exception_handler(ResponseValidationError)
async def response_validation_failure(request: Request, exc: ResponseValidationError):
    with diagnostic_scope(getattr(request.state, "diagnostic_reference", None)):
        ticket = getattr(request.state, "saved_ticket", None)
        escalated = getattr(request.state, "saved_escalation", False)
        mark_progress(ticket_saved=bool(ticket), escalation_saved=escalated, response_constructed=True)
        log_failure("http.response_validation", exc)
        detail = "The response could not be returned."
        if ticket:
            detail += f" Ticket {ticket} was saved. Check Stored Enquiries before retrying."
        detail += f" Diagnostic reference {diagnostic_id()}."
        return JSONResponse(status_code=500, content={"detail": detail})


@app.post("/api/chat", response_model=ChatResponse)
async def process_chat(req: ChatRequest, request: Request):
    """Runs the Autonomous Support Agent with dynamic tool calling, RAG, and policy guardrails."""
    try:
        with diagnostic_scope(), timed_stage("http.chat"):
            request.state.diagnostic_reference = diagnostic_id()
            result = await run_in_threadpool(support_agent.run, req)
            request.state.saved_ticket = result.enquiry_id if result.ticket_logged else None
            request.state.saved_escalation = result.human_escalation_required
            return result
    except AgentServiceError as exc:
        if exc.kind == "not_configured":
            raise HTTPException(status_code=503, detail="Gemini is unavailable in the current configuration. Check Settings or explicitly enable Offline Mock Mode.") from None
        if exc.kind == "conflict":
            raise HTTPException(status_code=409, detail="This submission ID was already used for a different request.") from None
        if exc.kind == "running":
            return JSONResponse(status_code=409, content={
                "detail": "This submission is still running or awaiting review. Check Stored Enquiries before starting another.",
                "recoverable": True, "submission_state": "unknown", "diagnostic_reference": exc.diagnostic_id,
            })
        if exc.kind == "saved":
            return JSONResponse(status_code=409, content={
                "detail": "This submission already has a saved ticket. Check Stored Enquiries before retrying.",
                "recoverable": True, "submission_state": "saved", "ticket_id": exc.ticket_id,
                "diagnostic_reference": exc.diagnostic_id, "reason": "saved",
            })
        detail = {
            "quota": "Gemini reported a quota or rate limit.",
            "service_unavailable": "The live service is temporarily unavailable.",
            "connection": "The live service connection failed.",
            "access": "Gemini rejected access to the configured service.",
            "model_request": "Gemini rejected the model or request configuration.",
            "step_limit": "The live agent reached its processing step limit.",
            "empty_response": "Gemini returned no usable response.",
            "ticket_action": "The live agent could not confirm the requested ticket action.",
        }.get(exc.kind, "The live agent timed out." if exc.timed_out else "The live agent could not complete the response.")
        if exc.ticket_id:
            detail += (f" Ticket {exc.ticket_id} was saved and queued for human review." if exc.escalation_saved
                       else f" Ticket {exc.ticket_id} was saved.")
            detail += " Check Stored Enquiries before retrying."
        else:
            detail += " Check Stored Enquiries before retrying."
        detail += f" Diagnostic reference {exc.diagnostic_id}."
        if exc.timed_out or exc.kind in ("quota", "service_unavailable", "connection", "empty_response", "step_limit"):
            return JSONResponse(status_code=409 if exc.kind == "saved" else (504 if exc.timed_out else 503), content={
                "detail": detail, "recoverable": True, "submission_state": exc.submission_state,
                "ticket_id": exc.ticket_id, "diagnostic_reference": exc.diagnostic_id,
                "reason": "timeout" if exc.timed_out else exc.kind,
            })
        raise HTTPException(status_code=409 if exc.kind == "saved" else (504 if exc.timed_out else 503), detail=detail) from None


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
    provider = (curr.LLM_PROVIDER or "gemini").strip().lower()
    if provider not in ("gemini", "openai"):
        provider = "gemini"
    return {
        "LLM_PROVIDER": provider,
        "GEMINI_API_KEY_SET": bool(curr.GEMINI_API_KEY),
        "GEMINI_MODEL": curr.GEMINI_MODEL,
        "EMBEDDING_MODEL": curr.EMBEDDING_MODEL,
        "OPENAI_API_KEY_SET": bool(curr.OPENAI_API_KEY),
        "OPENAI_MODEL": curr.OPENAI_MODEL,
        "AI_FALLBACK_ENABLED": curr.AI_FALLBACK_ENABLED,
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
    provider_value = req.settings.get("LLM_PROVIDER")
    if provider_value is not None and provider_value.strip().lower() not in ("gemini", "openai"):
        raise HTTPException(status_code=400, detail="LLM_PROVIDER must be 'gemini' or 'openai'.")
    fallback_value = req.settings.get("AI_FALLBACK_ENABLED")
    if fallback_value is not None and str(fallback_value).strip().lower() not in ("true", "false"):
        raise HTTPException(status_code=400, detail="AI_FALLBACK_ENABLED must be 'True' or 'False'.")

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

    if service == "openai":
        return await run_in_threadpool(llm_client.test_openai_connection)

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

import time
import os
from pathlib import Path
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.config import get_settings, settings, BASE_DIR
from app.models import (
    ChatRequest, ChatResponse, PipelineNodeTrace,
    IngestResponse, TestConnectionResponse, CategoryEnum
)
from app.services import (
    llm_client, classifier_service, fields_transformer,
    sheets_service, notification_service, category_router,
    rag_service, ingestion_service
)

app = FastAPI(title="AI Customer Support & Ingestion Platform", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static and Templates
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))

@app.get("/", response_class=HTMLResponse)
async def get_index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")

@app.post("/api/chat", response_model=ChatResponse)
async def process_chat(req: ChatRequest):
    """
    Executes the exact workflow architecture:
    1. Chat Received -> 2. Classify -> 3. Edit Fields -> 4. Store Sheet ->
    5. Email Notification -> 6. Route by Category (Sales/Support/Complaint) ->
    7. Generate Reply (LLM + Memory + Pinecone KB) -> 8. Chat Reply
    """
    traces: List[PipelineNodeTrace] = []
    
    # Node 1: When chat message received
    t0 = time.time()
    traces.append(PipelineNodeTrace(
        node_id="trigger_chat",
        node_name="When chat message received",
        status="success",
        message=f"Received message from '{req.user_name}' ({len(req.message)} chars)",
        data={"session_id": req.session_id, "user_name": req.user_name},
        duration_ms=round((time.time() - t0) * 1000, 2)
    ))

    # Node 2: Classify Enquiry (with Classifier Model)
    t0 = time.time()
    try:
        classification = classifier_service.classify(req.message)
        traces.append(PipelineNodeTrace(
            node_id="classify_enquiry",
            node_name="Classify Enquiry",
            status="success",
            message=f"Classified as '{classification.category.value}' (Confidence: {classification.confidence:.2f})",
            data=classification.model_dump(),
            duration_ms=round((time.time() - t0) * 1000, 2)
        ))
    except Exception as e:
        from app.models import SentimentEnum, PriorityEnum
        classification = ClassificationResult(
            category=CategoryEnum.OTHER,
            confidence=0.75,
            reasoning=f"Classified via fallback rule: {str(e)[:60]}",
            sentiment=SentimentEnum.NEUTRAL,
            priority=PriorityEnum.LOW
        )
        traces.append(PipelineNodeTrace(
            node_id="classify_enquiry",
            node_name="Classify Enquiry",
            status="warning",
            message=f"Classified via policy fallback as '{classification.category.value}'",
            data=classification.model_dump(),
            duration_ms=round((time.time() - t0) * 1000, 2)
        ))

    # Node 3: Edit Fields (Manual / Transform)
    t0 = time.time()
    enriched = fields_transformer.transform(req, classification)
    traces.append(PipelineNodeTrace(
        node_id="edit_fields",
        node_name="Edit Fields",
        status="success",
        message=f"Normalized fields. Generated Enquiry ID: {enriched.enquiry_id}",
        data={
            "enquiry_id": enriched.enquiry_id,
            "subject": enriched.subject,
            "priority": enriched.priority.value,
            "sentiment": enriched.sentiment.value
        },
        duration_ms=round((time.time() - t0) * 1000, 2)
    ))

    # Node 4: Store Enquiry (Google Sheets: append sheet)
    t0 = time.time()
    sheet_res = sheets_service.append_enquiry(enriched)
    sheet_status = "success" if sheet_res.get("stored_in_google_sheets") else "warning"
    traces.append(PipelineNodeTrace(
        node_id="store_enquiry",
        node_name="Store Enquiry",
        status=sheet_status,
        message="Saved to Google Sheet" if sheet_res.get("stored_in_google_sheets") else "Stored in persistent local store (Google Sheets pending)",
        data=sheet_res,
        duration_ms=round((time.time() - t0) * 1000, 2)
    ))

    # Node 5: Email Notification (Send general alert)
    t0 = time.time()
    gen_email_res = notification_service.send_general_notification(enriched)
    traces.append(PipelineNodeTrace(
        node_id="email_notification",
        node_name="Email Notification",
        status="success" if gen_email_res.get("sent") else "warning",
        message="General alert email dispatched" if not gen_email_res.get("simulated") else "General alert logged to email simulator",
        data=gen_email_res,
        duration_ms=round((time.time() - t0) * 1000, 2)
    ))

    # Node 6: Route by Category -> Department notification
    t0 = time.time()
    route_res = category_router.route_and_notify(enriched)
    traces.append(PipelineNodeTrace(
        node_id="route_by_category",
        node_name="Route by Category",
        status="success",
        message=f"Routed to '{route_res['routed_to']}'",
        data=route_res,
        duration_ms=round((time.time() - t0) * 1000, 2)
    ))

    # Node 7: Generate Reply (LLM + Memory + Tool: Pinecone KB)
    t0 = time.time()
    try:
        rag_result = rag_service.generate_reply(enriched, req.message)
        traces.append(PipelineNodeTrace(
            node_id="generate_reply",
            node_name="Generate Reply",
            status="success",
            message=f"Reply generated. Retrieved {len(rag_result.get('retrieved_sources', []))} knowledge base citations.",
            data={"retrieved_sources": rag_result.get("retrieved_sources", [])},
            duration_ms=round((time.time() - t0) * 1000, 2)
        ))
    except Exception as e:
        rag_result = {
            "reply": f"Hello {enriched.user_name}, thank you for contacting customer support. We have recorded your inquiry under ticket #{enriched.enquiry_id} ({enriched.category.value}) and routed it to our {route_res['routed_to']}. A team member will follow up with you promptly.",
            "retrieved_sources": []
        }
        traces.append(PipelineNodeTrace(
            node_id="generate_reply",
            node_name="Generate Reply",
            status="warning",
            message=f"Generated policy response: {str(e)[:50]}",
            data={"retrieved_sources": []},
            duration_ms=round((time.time() - t0) * 1000, 2)
        ))

    # Node 8: Chat Reply (Manual/Deliver)
    t0 = time.time()
    traces.append(PipelineNodeTrace(
        node_id="chat_reply",
        node_name="Chat Reply",
        status="success",
        message="Delivered final response to user.",
        duration_ms=round((time.time() - t0) * 1000, 2)
    ))

    return ChatResponse(
        reply=rag_result["reply"],
        enquiry_id=enriched.enquiry_id,
        category=enriched.category,
        routed_to=route_res["routed_to"],
        pipeline_trace=traces,
        retrieved_sources=rag_result.get("retrieved_sources", [])
    )

@app.post("/api/ingest", response_model=IngestResponse)
async def ingest_document(
    file: Optional[UploadFile] = File(None),
    google_drive_file_id: Optional[str] = Form(None)
):
    """Knowledge Base Ingestion Pipeline (Drive Download -> KB Document Chunker -> Index to Pinecone)"""
    if google_drive_file_id:
        content = ingestion_service.download_from_google_drive(google_drive_file_id)
        if not content:
            raise HTTPException(status_code=400, detail="Could not download file from Google Drive.")
        return ingestion_service.process_and_index_document(f"gdrive_{google_drive_file_id}.txt", content)

    if file:
        content_bytes = await file.read()
        content_text = content_bytes.decode("utf-8", errors="ignore")
        return ingestion_service.process_and_index_document(file.filename or "uploaded_doc.txt", content_text)

    raise HTTPException(status_code=400, detail="Provide either a file upload or a google_drive_file_id.")

@app.get("/api/enquiries")
async def get_enquiries():
    return sheets_service.list_all_enquiries()

class UpdateSettingsRequest(BaseModel):
    settings: Dict[str, str]

@app.get("/api/settings")
async def get_current_settings():
    curr = get_settings()
    return {
        "LLM_PROVIDER": curr.LLM_PROVIDER,
        "OPENAI_API_KEY_SET": bool(curr.OPENAI_API_KEY),
        "OPENAI_MODEL": curr.OPENAI_MODEL,
        "GEMINI_API_KEY_SET": bool(curr.GEMINI_API_KEY),
        "GEMINI_MODEL": curr.GEMINI_MODEL,
        "PINECONE_API_KEY_SET": bool(curr.PINECONE_API_KEY),
        "PINECONE_INDEX_NAME": curr.PINECONE_INDEX_NAME,
        "SMTP_USER": curr.SMTP_USER or "",
        "SMTP_PASSWORD_SET": bool(curr.SMTP_PASSWORD),
        "ADMIN_EMAIL": curr.ADMIN_EMAIL or "",
        "SALES_EMAIL": curr.SALES_EMAIL or "",
        "SUPPORT_EMAIL": curr.SUPPORT_EMAIL or "",
        "COMPLAINT_EMAIL": curr.COMPLAINT_EMAIL or "",
        "GOOGLE_SERVICE_ACCOUNT_FILE": curr.GOOGLE_SERVICE_ACCOUNT_FILE,
        "GOOGLE_SHEET_ID": curr.GOOGLE_SHEET_ID or "",
        "GOOGLE_DRIVE_FOLDER_ID": curr.GOOGLE_DRIVE_FOLDER_ID or ""
    }

@app.post("/api/settings")
async def update_settings(req: UpdateSettingsRequest):
    env_path = BASE_DIR / ".env"
    existing_lines = []
    if env_path.exists():
        existing_lines = env_path.read_text(encoding="utf-8").splitlines()

    config_map = dict(req.settings)
    updated_lines = []
    keys_handled = set()

    for line in existing_lines:
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            k = k.strip()
            if k in config_map and config_map[k] is not None:
                updated_lines.append(f"{k}={config_map[k]}")
                keys_handled.add(k)
                continue
        updated_lines.append(line)

    for k, v in config_map.items():
        if k not in keys_handled and v is not None:
            updated_lines.append(f"{k}={v}")

    env_path.write_text("\n".join(updated_lines), encoding="utf-8")
    return {"status": "success", "message": "Settings updated successfully."}

@app.post("/api/settings/test-connection")
async def test_connection(data: Dict[str, str]):
    service = data.get("service")
    if service == "llm":
        curr = get_settings()
        prov = (curr.LLM_PROVIDER or "openai").lower()
        if prov == "openai":
            if not curr.OPENAI_API_KEY:
                return {"service": "OpenAI", "connected": False, "message": "OPENAI_API_KEY not configured"}
            try:
                from openai import OpenAI
                c = OpenAI(api_key=curr.OPENAI_API_KEY)
                res = c.chat.completions.create(model=curr.OPENAI_MODEL or "gpt-4o-mini", messages=[{"role": "user", "content": "ping"}], max_tokens=2)
                return {"service": "OpenAI", "connected": True, "message": "OpenAI API handshake successful"}
            except Exception as e:
                return {"service": "OpenAI", "connected": False, "message": str(e)}
        elif prov == "gemini":
            if not curr.GEMINI_API_KEY:
                return {"service": "Google Gemini", "connected": False, "message": "GEMINI_API_KEY not configured"}
            try:
                import google.generativeai as genai
                genai.configure(api_key=curr.GEMINI_API_KEY)
                m = genai.GenerativeModel(curr.GEMINI_MODEL or "gemini-3.8-flash")
                m.generate_content("ping")
                return {"service": "Google Gemini", "connected": True, "message": "Google Gemini API handshake successful"}
            except Exception as e:
                return {"service": "Google Gemini", "connected": False, "message": str(e)}

    elif service == "pinecone":
        curr = get_settings()
        if not curr.PINECONE_API_KEY:
            return {"service": "Pinecone", "connected": False, "message": "PINECONE_API_KEY not configured"}
        try:
            from pinecone import Pinecone
            pc = Pinecone(api_key=curr.PINECONE_API_KEY)
            indexes = [idx.name for idx in pc.list_indexes()]
            return {"service": "Pinecone", "connected": True, "message": f"Connected to Pinecone. Existing indexes: {indexes}"}
        except Exception as e:
            return {"service": "Pinecone", "connected": False, "message": str(e)}

    elif service == "smtp":
        res = notification_service.test_smtp_connection()
        return {"service": "Email / SMTP", "connected": res.get("connected", False), "message": res.get("message", "")}

    elif service == "sheets":
        res = sheets_service.test_connection()
        return {"service": "Google Sheets", "connected": res.get("connected", False), "message": res.get("message", "")}

    return {"service": service or "unknown", "connected": False, "message": "Unsupported service"}

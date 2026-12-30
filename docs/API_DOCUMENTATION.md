# API Documentation — AMI-ORS 2.0

Base URL (Local): `http://127.0.0.1:8000`  
Interactive Swagger UI: `http://127.0.0.1:8000/docs`

---

## 1. Health & System Status

### `GET /api/health`
Returns current runtime configuration (without exposing secrets).

**Response (`200 OK`):**
```json
{
  "status": "ok",
  "version": "2.0.0",
  "llm_provider": "gemini",
  "gemini_model": "gemini-3.8-flash",
  "live_gemini_configured": false,
  "openai_model": "gpt-6.1-terra",
  "openai_configured": false,
  "offline_mock_mode": true,
  "email_mode": "mock",
  "database": "sqlite"
}
```

Chat responses include `provider_used` (the provider that produced the reply), `primary_provider` (the provider selected in Settings), `fallback_used` (true only when the secondary provider answered) and `fallback_reason` (`timeout`, `rate_limit`, `unavailable` or `connection`). Fallback runs only when `AI_FALLBACK_ENABLED=True`, only before any ticket is saved, and at most once per provider per request.

`llm_provider` reflects the active `LLM_PROVIDER` setting (`gemini` or `openai`) and names which
provider the agent's tool-calling loop uses. Knowledge-base search and embeddings always use
Gemini, regardless of this setting. `openai_configured` only reports whether `OPENAI_API_KEY` is
set; it does not make a live API call. Use `POST /api/settings/test-connection` with
`{"service": "openai"}` to perform a single live handshake on demand.

---

## 2. Autonomous Support Agent Chat

### `POST /api/chat`
Executes the Gemini Autonomous Support Agent (or explicitly labeled offline mock simulation) with dynamic tool selection, RAG, SQLite persistence, and policy guardrails.

**Request Body:**
```json
{
  "message": "The product arrived damaged and I want a refund.",
  "session_id": "session-abc123",
  "user_name": "Alex Rivera",
  "user_email": "alex.rivera@example.com"
}
```

**Response (`200 OK`):**
```json
{
  "reply": "...",
  "enquiry_id": "ENQ-20261217-A1B2C3",
  "category": "Complaint",
  "secondary_category": "Billing",
  "priority": "High",
  "sentiment": "Negative",
  "routed_to": "Customer Relations & Management, Billing & Finance Department",
  "human_escalation_required": true,
  "execution_mode": "gemini_agent",
  "is_mock": false,
  "pipeline_trace": [...],
  "agent_steps": [
    {
      "step_index": 1,
      "tool_name": "lookup_customer_history",
      "tool_args": {"user_email": "alex.rivera@example.com"},
      "tool_output": {"prior_ticket_count": 0, "unresolved_complaints": 0, "tickets": []},
      "status": "success",
      "decision_summary": "Checked customer history: found 0 prior ticket(s).",
      "duration_ms": 2.4
    }
  ],
  "retrieved_sources": [...]
}
```

---

## 3. Enquiries & Traces

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/enquiries` | List stored enquiries. Optional query params: `category`, `status`, `limit`. |
| `GET` | `/api/enquiries/{enquiry_id}/traces` | Fetch enquiry record and persisted `agent_steps` timeline from SQLite. |
| `PATCH` | `/api/enquiries/{enquiry_id}/status` | Update ticket status (`Open`, `In Progress`, `Escalated`, `Resolved`). |

---

## 4. Human-in-the-Loop Escalation Queue

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/escalations` | List escalated cases. Optional query param: `status` (`Pending Review`, `Acknowledged`, `Resolved`). |
| `PATCH` | `/api/escalations/{enquiry_id}` | Update escalation status and save `reviewer_notes`. Syncs ticket status in `enquiries`. |

**PATCH Request Body:**
```json
{
  "status": "Resolved",
  "reviewer_notes": "Replacement dispatched and customer notified."
}
```

---

## 5. Knowledge Base Ingestion

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/ingest` | Upload `.pdf`, `.txt`, `.md`, `.csv`, `.json` (`multipart/form-data` `file`) OR provide `google_drive_file_id`. |
| `GET` | `/api/kb/files` | List active files stored in `data/knowledge_base/`. |

---

## 6. Settings, Email Logs & Connection Diagnostics

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/settings` | Returns non-secret configuration and `*_SET` boolean flags. |
| `POST` | `/api/settings` | Updates allowlisted keys in `.env`. Requires `X-Admin-Token` header if `ADMIN_SETTINGS_TOKEN` is set. |
| `POST` | `/api/settings/test-connection` | Tests `llm`, `pinecone`, `smtp`, or `sheets` connectivity. |
| `GET` | `/api/email-logs` | Lists recent mock/SMTP email dispatch records from SQLite. |

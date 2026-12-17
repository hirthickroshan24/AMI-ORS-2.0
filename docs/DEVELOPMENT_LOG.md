# Development Log — AMI-ORS 2.0 Capstone Upgrade

This log tracks all architectural decisions, code changes, security fixes, errors encountered, fixes applied, and actual test results during the upgrade of `AMI-ORS-2.0` into an Agentic AI-powered customer support system.

---

## Phase 0: Repository Hygiene, Secret Protection & Environment Setup

### Decisions
1. **Preserve Team History:** Retained the original team commit (`4e097c88` by `ELCOT <sakash1@student.tce.edu>`) intact without rewriting remote history.
2. **Untrack Secrets Safely:** Added `.gitignore` and removed `.env`, `__pycache__/`, and `data/storage/enquiries.json` from Git tracking (`git rm --cached`) without deleting local files on disk.
3. **Safe Defaults:** Added `EMAIL_MODE=mock` (default) and `OFFLINE_MOCK_MODE` support in `.env.example` so testing and demos never dispatch unintended real emails.
4. **Modern Dependencies:** Updated `requirements.txt` to replace deprecated `google-generativeai` with `google-genai>=1.0.0` (`google-genai==2.33.0` installed in `.venv`), and added `pypdf`, `google-auth`, `google-api-python-client`, and `pytest`.

---

## Phase 1: Security Hardening, Gemini SDK Migration, PDF Support & SQLite

### Changes
- **`app/config.py`:** Migrated config to Gemini-first (`gemini-2.5-flash` default, `gemini-embedding-001`), added `EMAIL_MODE=mock`, `SQLITE_DB_PATH`, `CORS_ALLOWED_ORIGINS`, `ADMIN_SETTINGS_TOKEN`, and `MAX_AGENT_STEPS=6`.
- **`app/database.py`:** Built thread-safe SQLite WAL-mode persistence (`enquiries`, `conversation_messages`, `agent_traces`, `escalations`, `email_logs`).
- **`app/services/llm_client.py`:** Migrated from `google-generativeai` to `google-genai` (`genai.Client`), standardized 1024-dim normalized embeddings, and added explicitly labeled offline mock fallback.
- **`app/services/ingestion_service.py`:** Fixed path traversal (`Path(filename).name` + extension allowlist) and added PDF extraction (`pypdf`).
- **`app/services/notification_service.py`:** Added `html.escape()` on all customer fields and enforced `EMAIL_MODE=mock` by default.
- **`app/services/rag_service.py`:** Replaced volatile RAM memory with SQLite-backed `ConversationalMemory`; updated `_local_search()` to chunk and search all KB files including `Customer_Inquiry_Policy_v1.0.pdf`.

### Errors Encountered & Fixed in Phase 1
1. **`NameError: name 'Any' is not defined`** in `app/services/ingestion_service.py`: Fixed missing `Any` import from `typing`.
2. **Legacy `.env` API Key Revoked (`403 PERMISSION_DENIED`):** Testing `llm_client.test_connection()` confirmed Google flagged the old `.env` key from commit `4e097c88` as leaked. Verified the app handles this gracefully by falling back to clearly labeled offline simulation mode.
3. **`Customer_Inquiry_Policy_v1.0.pdf` Header Issue:** `pypdf` reported `invalid pdf header: b'Custo'` because the team's file is plain UTF-8 text saved with a `.pdf` extension. Updated `extract_text_from_bytes()` to check for `%PDF` magic bytes before invoking `PdfReader`, falling back to UTF-8 text decoding otherwise.

---

## Phase 2: Autonomous Support Agent & Dynamic Tool Calling

### Changes
- **`app/models.py`:** Added Pydantic input validation schemas (`SearchKBInput`, `LookupHistoryInput`, `CreateOrUpdateTicketInput`, `RouteDepartmentInput`, `EscalateHumanInput`) and `AgentToolCallTrace`.
- **`app/agent/tools.py`:** Implemented `AgentToolbox` executing 5 validated tools with secret-safe trace sanitization.
- **`app/agent/support_agent.py`:** Implemented `SupportAgent` using `google-genai` `FunctionDeclaration` tool calling in a bounded loop (`MAX_AGENT_STEPS=6`), Policy Section 14/18 guardrails, multi-intent department routing, repeat-complaint detection, and explicitly labeled `[OFFLINE MOCK SIMULATION]` fallback.
- **`app/main.py`:** Wired `support_agent.run` via `run_in_threadpool`, added `/api/health`, `/api/escalations`, `/api/enquiries/{id}/traces`, `/api/kb/files`, `/api/email-logs`, and allowlist-validated `POST /api/settings`.

---

## Phase 3: Dashboard, Agent Timeline & Escalation Queue

### Changes
- **`app/templates/index.html` & `app/static/js/app.js`:**
  - Added live mode & email mode status pills in navbar (`GET /api/health`).
  - Added **Agent Tool Execution Timeline** showing step #, tool name, action status, concise decision summary (no hidden chain-of-thought), and expandable tool inputs / sanitized outputs.
  - Added **Human Escalation Queue** tab with status filter (`Pending Review`, `Acknowledged`, `Resolved`), reviewer notes, and stored trace modal.
  - Added XSS protection (`escapeHtml()`) across chat bubbles, traces, escalations, and enquiry tables.

---

## Phase 4: Verification, Test Fixes & Documentation

### Errors Encountered & Fixed in Phase 4
1. **`test_classifier_policy_precedence` Failure:** `classifier_service.classify()` routed offline calls to `llm_client._offline_mock_completion()`, which lacked `secondary_category` detection. Fixed `classifier_service.classify()` to delegate offline mode directly to `heuristic_classify()`, removing duplicate logic.
2. **Test File Leak into `data/knowledge_base/safe_faq.txt`:** `app/services/__init__.py` bound `ingestion_service` at package level, shadowing module-level patching in `conftest.py`. Added `self.kb_dir = KB_DATA_DIR` on `KnowledgeBaseIngestionService`, updated `conftest.py` to patch `ingestion_service.kb_dir`, and deleted the stray `safe_faq.txt` artifact.

### Verification Results
- **Automated `pytest` Suite (`.\.venv\Scripts\python.exe -m pytest -v`):**
  - **11 passed, 0 failed** in 5.56s (isolated SQLite DB + isolated KB upload directory + mocked `google-genai` multi-turn function-calling test + security & guardrail tests).
- **Live HTTP Server Smoke Check (`http://127.0.0.1:8000`):**
  - `GET /` → `200 OK`
  - `GET /static/js/app.js` → `200 OK`
  - `GET /api/health` → `200 OK` (`version: 2.0.0`, `database: sqlite`, `email_mode: mock`)
  - `GET /api/kb/files` → returned `Customer_Inquiry_Policy_v1.0.pdf` and `faq.txt`
  - `POST /api/chat` (Multi-intent complaint + refund + manager request) → `200 OK`, returned `Complaint` + `Billing`, `is_mock: True`, 6 dynamic tool traces (`lookup_customer_history`, `search_knowledge_base`, `create_or_update_ticket`, `route_to_department`, `escalate_to_human`, `policy_guardrail_check`), persisted escalation & trace in SQLite.
- **Browser UI Check via Chrome DevTools:**
  - Not executed because the `chrome_devtools` MCP server is unavailable in this environment (no Chrome remote debugging session active). Recommended manual visual check in browser at `http://127.0.0.1:8000`.

# Development Log — AMI-ORS 2.0 Capstone Upgrade

This log tracks all architectural decisions, code changes, security fixes, errors encountered, fixes applied, and actual test results during the upgrade of `AMI-ORS-2.0` into an Agentic AI-powered customer support system.

---

## Phase 0: Repository Hygiene, Secret Protection & Environment Setup

### Decisions
1. **Preserve Team History:** Retained the original team commit (`4e097c88` by `ELCOT`) intact without rewriting remote history.
2. **Untrack Secrets Safely:** Added `.gitignore` and removed `.env`, `__pycache__/`, and `data/storage/enquiries.json` from Git tracking (`git rm --cached`) without deleting local files on disk.
3. **Safe Defaults:** Added `EMAIL_MODE=mock` (default) and `OFFLINE_MOCK_MODE` support in `.env.example` so testing and demos never dispatch unintended real emails.
4. **Modern Dependencies:** Updated `requirements.txt` to replace deprecated `google-generativeai` with `google-genai>=1.0.0` (`google-genai==2.33.0` installed in `.venv`), and added `pypdf`, `google-auth`, `google-api-python-client`, and `pytest`.

---

## Phase 1: Security Hardening, Gemini SDK Migration, PDF Support & SQLite

### Changes
- **`app/config.py`:** Migrated config to Gemini-first (historical initial default: `gemini-2.5-flash`; later upgraded to `gemini-3.8-flash` in the Gemini 3.8 upgrade phase below; `gemini-embedding-001`), added `EMAIL_MODE=mock`, `SQLITE_DB_PATH`, `CORS_ALLOWED_ORIGINS`, `ADMIN_SETTINGS_TOKEN`, and `MAX_AGENT_STEPS=6`.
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


---

## Frontend Diagnosis & Self-Contained SaaS Redesign

### Root Causes Identified
1. **External CDN Dependency Failure (`cdn.tailwindcss.com` & `cdnjs.cloudflare.com`):** In `app/templates/index.html`, layout, typography, `.hidden` tab/modal hiding, and button styling depended on Tailwind CDN. When the browser failed/blocked external CDNs, `.hidden` did not exist—causing all 4 tabs and both modals to display simultaneously, breaking the grid/pipeline layout, and leaving static `"Loading..."` placeholders visible permanently.
2. **Inaccurate Header Gemini Status:** `/api/health` previously checked only whether `GEMINI_API_KEY` was non-empty (`is_live_gemini_available()`), causing the header badge to claim `"Gemini Live"` even when `.env`'s revoked key returned `403 PERMISSION_DENIED`.
3. **Model Dropdown Mismatch & `/favicon.ico` 404:** `<select id="cfg-gemini-model">` failed to display custom `.env` model IDs (e.g., historical test model `gemini-3.1-flash-lite`) when not in the hardcoded `<option>` list, and browsers logged `404` for `/favicon.ico`.

### Fixes Implemented
- **100% Local CSS & Inline SVGs (`app/static/css/style.css`, `app/templates/index.html`, `app/static/js/app.js`):** Removed all external CDNs (`tailwindcss`, `cdnjs`), built a responsive **dark navy sidebar + clean light SaaS workspace** with blue/indigo/teal accents, strict `.tab-panel` / `[hidden]` rules, cache-busted asset URLs (`?v=2.1`), dedicated Settings tab, Trace inspection modal, and inline SVG icons.
- **Accurate Cached Gemini Health Verification (`app/services/llm_client.py`, `app/main.py`):** Added `get_verified_status()` and `record_runtime_status()` so `/api/health` accurately reports `gemini_connected`, `gemini_mode`, and exact `gemini_model`. Added `/favicon.ico` SVG response.
- **Model Input with Datalist:** Replaced the rigid `<select>` with `<input list="gemini-model-options">` so any `.env` model displays accurately.

### Verification Results
- `node --check app/static/js/app.js` → `JS syntax check OK`
- `pytest -v` → **11 passed, 0 failed** in `6.48s` (updated `test_homepage_and_health` asserts zero external CDNs and verifies local CSS/JS/favicon/health schema)
- Live HTTP checks against `http://127.0.0.1:8000`:
  - `/`, `/static/css/style.css?v=2.1`, `/static/js/app.js?v=2.1`, `/favicon.ico` → all `200 OK`
  - **Historical run — `/api/health?verify=true`:** accurately reported historical model `gemini-3.1-flash-lite`, `gemini_connected: False`, `gemini_mode: 'gemini_error'` (`403 PERMISSION_DENIED` on leaked key), `email_mode: 'mock'`
  - Verified live `sales`, `support`, `billing`, and `multi` (`Complaint` + `Billing` + `escalate_to_human`) chats, SQLite persistence, and mock email logs.


---

## Phase 1–5 Audit, RAG Precision & Action-Summary Fixes (2026-12-24)

### Findings from Audit
1. `_tool_search_kb()` in `app/agent/tools.py` returned short 240-char `excerpt` fields without the full chunk `text`.
2. `_local_search()` in `app/services/rag_service.py` used exact-word matching without light stemming or a minimum multi-token threshold, allowing weak single-word matches (e.g., `"warranty"` matching unrelated products) and missing stemmed policy queries.
3. Duplicate `Verified System Actions:` blocks could appear if Gemini drafted its own summary block before `_apply_policy_guardrails()` appended the system-verified block.
4. `data/knowledge_base/faq.txt` used `"Antigravity Enterprise Plan"` wording that slightly differed from `pricing_and_plans.txt`.

### Fixes Applied
- **`app/agent/tools.py`:** Added `"text": r.get("text", "")` to `_tool_search_kb()` results and raised minimum citation relevance filter to `0.4`.
- **`app/services/rag_service.py`:** Added lightweight token stemming, expanded stopwords, raised chunk size (`220`, overlap `40`), required `score >= 0.4` and at least 2 matched stems for queries with `>= 3` content tokens, preventing irrelevant citations.
- **`app/agent/support_agent.py`:** Updated `AGENT_SYSTEM_PROMPT` to read full `text` fields, answer warranty/FAQ/unknown questions directly without unnecessary tickets, provide full troubleshooting steps, and never author `Verified System Actions:` blocks. Added regex stripping in `_apply_policy_guardrails()` so `Verified System Actions:` appears at most once. Updated offline mock FAQ handling so unknown policy questions do not create tickets.
- **`data/knowledge_base/faq.txt`:** Aligned Enterprise Plan description with `pricing_and_plans.txt`.
- **`tests/test_pipeline.py`:** Added 6 new automated tests covering full chunk text, `ami_rag_test_policy.pdf`, unknown warranty, login troubleshooting, combined `Support + Billing`, duplicate action-summary stripping, FAQ consistency, and conversation context.

### Actual Verification Results
- `node --check app/static/js/app.js` → `JS syntax OK`
- `.\.venv\Scripts\python.exe -m pytest -v` → **20 passed, 2 warnings in 3.31s**
- Detailed results recorded in `docs/TEST_REPORT.md`.


## Final documentation and verification ? 24 December 2026

- Reconciled architecture, setup, demo and handover documentation with the current implementation.
- Confirmed the pricing and troubleshooting text names are built-in knowledge labels; standalone files are absent in this checkout.
- Isolated tests: 44 Python passed with 2 deprecation warnings, 7 JavaScript passed. The browser smoke test exited before a page result.
- Live integrations were not tested. Earlier development records remain above.

## Browser verification follow-up — 24 December 2026

- Chrome exited before returning a blank page in the Windows execution environment. The underlying Windows cause remains undetermined.
- Edge passed the existing isolated search smoke test and a temporary dashboard walkthrough covering chat, ticket listing, search, New Chat and a narrow layout.
- The walkthrough used a temporary SQLite database and mock integration settings. Live integrations were not exercised.
- The preceding isolated Python and JavaScript results remain the latest suite results at that checkpoint (superseded by later runs recorded below). Application code did not change.

---

## Gemini 3.8 Upgrade, OpenAI Provider & Automatic Fallback Integration (2026-12-30)

- **Gemini 3.8 upgrade (commit `3ee871f`):** Upgraded default `GEMINI_MODEL` from historical `gemini-2.5-flash` to `gemini-3.8-flash` across config, `.env.example`, backend, UI datalist (`gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`) and docs. Removed deprecated Gemini 3.x `temperature` sampling parameters and configured `ThinkingConfig(thinking_level="low")` (`max_output_tokens=256`) for `llm_client.test_connection()`. Added `tests/test_model_upgrade.py`.
- **Optional OpenAI Responses API integration (commit `3ee871f`):** Added `openai>=1.60.0,<2.0.0` (`openai==1.109.1` installed in `.venv`), `OPENAI_API_KEY`, `OPENAI_MODEL` (default `gpt-6.1-terra`), `OPENAI_TIMEOUT_SECONDS=20`, `SupportAgent._run_openai_agent()` (`store=False`, `max_retries=0`), `llm_client.test_openai_connection()`, and Settings UI controls (`cfg-llm-provider`, `cfg-openai-model`, `cfg-openai-key`). Kept knowledge-base search, embeddings (`gemini-embedding-001`) and classification on Gemini regardless of `LLM_PROVIDER`. Kept `_run_billing_workflow` Gemini-only. Added `tests/test_openai_provider.py`.
- **Guarded automatic provider fallback (commit `3ee871f`):** Added `AI_FALLBACK_ENABLED` (default `False`), `_classify_provider_failure()`, `_run_with_fallback()`, `_fallback_reason()`, `_ticket_persisted()`, and `_record_fallback_step()`. Switches `gemini` ↔ `openai` at most once per request only on `timeout`, `rate_limit`, `unavailable`, or `connection` errors, only with secondary credentials, zero persisted ticket/actions (failing closed on SQLite errors), and `>= 5.0` seconds remaining before the deadline. Auth (`401`/`403`) and invalid-request (`400`/`404`/`422`) errors never trigger fallback. Added `provider_used`, `primary_provider`, `fallback_used` and `fallback_reason` to `ChatResponse`. Added `tests/test_provider_fallback.py`.
- **Test isolation fix:** Isolated `OPENAI_API_KEY`, `OPENAI_MODEL` and `AI_FALLBACK_ENABLED` in `tests/conftest.py` so local `.env` overrides cannot leak into isolated unit tests.
- **Validation (30 December 2026):** `.\.venv\Scripts\python.exe tests/run_isolated.py` passed **274 passed, 2 warnings** (35.63s; OpenTelemetry `_logs` and Starlette `TestClient` `httpx` deprecations). `node --test tests/enquiry_search.test.cjs tests/chat_experience.test.cjs` passed **16 passed, 0 failed** (**290 passed, 0 failed**).

## Live Gemini Test & Earlier Unexplained Failure Observation (2026-12-30 to 2026-12-31)

- **Earlier unexplained live failure(s) (30 December 2026):** Two live enquiries persisted warning-state traces before the clean run: `ENQ-20261230-B18AAF8C938C` (`21:58:51`, `enquiries.execution_mode='local_fallback'`, 8 trace steps including `local_action_confirmation` `warning`; `chat_requests` contains three entries: `local_fallback`, `local_action_confirmation`, and `gemini_agent`) and `ENQ-20261230-335A1C7898BF` (`22:02:31`, `enquiries.execution_mode='gemini_agent'`, 4 trace steps including `local_action_confirmation` `warning`, `routed_to='No department routing required'`; `chat_requests` contains two entries: `local_action_confirmation` with `provider_used='gemini'` and `human_escalation_required=False`, plus `gemini_agent` with `human_escalation_required=True`). Because no server diagnostic log files were preserved for those attempts, the exact underlying cause of the earlier failure(s) remains unconfirmed.
- **Successful live Gemini test (31 December 2026):** Enquiry `ENQ-20261231-0E4127DDC476` (`00:20:50`) completed cleanly in `gemini_agent` mode (`is_mock: False`, `provider_used: "gemini"`, `primary_provider: "gemini"`, `fallback_used: False`, `fallback_reason: None`). Classified as `Support` + `Billing` (`High` priority, `Negative` sentiment), routed to `Technical Support Department, Billing & Finance Department`, escalated (`status: Escalated`), and persisted **6 agent trace steps, all `success`**: `lookup_customer_history` (9.5 ms), `search_knowledge_base` (680.71 ms), `create_or_update_ticket` (105.75 ms), `route_to_department` (120.95 ms), `escalate_to_human` (16.34 ms), and `policy_guardrail_check` (12.83 ms). Per-request Gemini model ID is not recorded in SQLite.
- **Unverified paths:** Live OpenAI Responses API execution and live automatic cross-provider fallback (`AI_FALLBACK_ENABLED=True`) remain **unverified** against live APIs.

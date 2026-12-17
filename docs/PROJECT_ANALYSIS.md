# AMI-ORS 2.0 — Project Analysis & Security Audit

> **Capstone Context:** Wipro CPPE Capstone Rework & AI Agent Upgrade  
> **Repository:** `AMI-ORS-2.0` (`origin`: `https://github.com/hirthickroshan24/AMI-ORS-2.0`)  
> **Original Team Contribution:** Initial commit `4e097c88` by `ELCOT <sakash1@student.tce.edu>` (38 files, 3,177 insertions)  
> **Analysis Mode:** Read-only audit (no application code was modified)

---

## 1. Executive Summary (In Plain English)

Your team built **Workflow AI Orchestrator (AMI-ORS 2.0)** — a Python **FastAPI** web application that recreates an **8-step n8n customer support automation workflow** plus a **3-step Knowledge Base (KB) document ingestion pipeline**.

Right now, when a customer sends a chat message, the application runs a **fixed, straight-line script** from Step 1 to Step 8:
1. Receives the message
2. Uses an LLM (or keyword fallback) to classify it into `Sales`, `Support`, `Complaint`, `Billing`, or `Other`
3. Generates a ticket ID (`ENQ-YYYYMMDD-XXXXXX`) and subject line
4. Saves the enquiry to a local JSON file (`data/storage/enquiries.json`) and optionally Google Sheets
5. Sends a general alert email (or simulates it in the console)
6. Sends a department-specific email based on the category
7. Searches the Knowledge Base (Pinecone or local `.txt` files) and asks an LLM to write a reply
8. Returns the reply and a step-by-step execution log to the browser UI

### Does It Already Contain an AI Agent?
**No — not a true Agentic AI system yet.**

Even though the UI displays labels like *"AI Agent"* and *"Autonomous workflow orchestration active"*, the current system is an **AI-assisted linear workflow**, not an **AI Agent**. Here is the difference in simple terms:

| Feature | Current System (Linear AI Workflow) | True AI Agent (What We Need to Build) |
| :--- | :--- | :--- |
| **Control Flow** | Fixed Python code always runs Steps 1 → 8 in the exact same order. | The AI **reasons and decides** which steps or tools to use based on the situation. |
| **Tool Usage** | Hard-coded calls (`classify()` then `search()` then `reply()`). | The AI **chooses tools dynamically** (e.g., search policy PDF, check past tickets, escalate to human, or ask a clarifying question). |
| **Multi-Step Reasoning** | Single-pass: 1 classification prompt + 1 reply prompt. | **Iterative loop** (Think → Act with Tool → Observe Result → Verify Policy → Respond). |
| **Policy & Edge Cases** | Cannot check if a customer already complained before, cannot handle multi-department escalations properly, and cannot hold back to ask missing info. | Can look up prior tickets, enforce company policy guardrails (e.g., no unauthorized refund promises), and trigger Human-in-the-Loop escalation. |

---

## 2. Folder Structure & File Inventory

```text
AMI-ORS-2.0/
├── run.py                          # Entry point: launches Uvicorn ASGI server
├── requirements.txt                # Python package dependencies (incomplete)
├── .env                            # [SECURITY RISK] Tracked in Git with populated keys!
├── .env.example                    # Safe template showing expected environment variables
│
├── app/
│   ├── main.py                     # FastAPI app, REST endpoints, and 8-node chat pipeline
│   ├── config.py                   # Pydantic BaseSettings loader reading .env
│   ├── models.py                   # Pydantic schemas (ChatRequest, EnrichedEnquiry, etc.)
│   ├── services/
│   │   ├── __init__.py             # Exports singleton service instances
│   │   ├── llm_client.py           # OpenAI / Gemini wrapper + hash-based dummy embeddings
│   │   ├── classifier.py           # Policy-based intent classifier + keyword fallback
│   │   ├── fields_transformer.py   # Generates ENQ-* ID, timestamp, and formatted subject
│   │   ├── sheets_service.py       # Writes enquiries to enquiries.json & Google Sheets v4
│   │   ├── notification_service.py # Sends HTML emails via Gmail SMTP or logs simulated email
│   │   ├── router.py               # If/elif category router triggering department emails
│   │   ├── rag_service.py          # In-memory session history + Pinecone/local KB search + reply
│   │   └── ingestion_service.py    # Downloads from Google Drive, chunks text, indexes to Pinecone
│   ├── templates/
│   │   └── index.html              # Single-page dashboard (Chat, Enquiries, KB, Settings modal)
│   └── static/
│       ├── css/style.css           # Custom node-graph animations & scrollbar styles
│       └── js/app.js               # Frontend state, fetch calls, trace animation, table rendering
│
├── data/
│   ├── knowledge_base/
│   │   ├── Customer_Inquiry_Policy_v1.0.pdf  # 247-line corporate routing & escalation policy
│   │   └── faq.txt                 # 1-line test artifact left over from pytest run
│   └── storage/
│       └── enquiries.json          # Local JSON store containing 15+ test/sample enquiries
│
└── tests/
    ├── test_api_endpoints.py       # FastAPI TestClient integration tests (4 tests)
    └── test_pipeline.py            # Service-level unit tests (5 tests)
```

> **Note:** Several `__pycache__/*.pyc` binary directories are also currently tracked in Git because the repository has no `.gitignore` file.

---

## 3. Technologies Used

| Layer | Technology / Library | Purpose in This Project |
| :--- | :--- | :--- |
| **Web Framework** | `FastAPI` + `Uvicorn` | REST API backend (`/api/chat`, `/api/ingest`, `/api/enquiries`, `/api/settings`) |
| **Data Validation** | `Pydantic v2` + `pydantic-settings` | Request/response models and `.env` configuration loading |
| **Frontend UI** | `Jinja2`, `Tailwind CSS` (CDN), `Font Awesome` (CDN), Vanilla JS | Interactive 8-node pipeline visualizer, chat interface, enquiry table, KB uploader |
| **LLMs & Embeddings** | `openai` SDK, `google-generativeai` (legacy SDK) | Enquiry classification, response generation, and vector embeddings |
| **Vector Database** | `pinecone` (`>=5.0.0`) | Stores and queries embedded Knowledge Base document chunks |
| **Cloud Storage / Sheets** | Google Sheets API v4 & Google Drive API v3 (`googleapiclient`) | Appends enquiries to a Google Sheet; downloads KB files by Drive File ID |
| **Notifications** | Python `smtplib` + `email.mime` | Sends HTML department alerts over Gmail SMTP (STARTTLS on port 587) |
| **Local Storage** | JSON file (`enquiries.json`) + Python dict (`sessions`) | Stores enquiries on disk and conversation history in RAM |
| **Testing** | `pytest` + `httpx` (`TestClient`) | Automated pipeline and API endpoint tests |

---

## 4. Architecture & Execution Flow

### A. Customer Chat & Support Workflow (`POST /api/chat`)

```text
User Browser (app.js)
   │  POST /api/chat { message, session_id, user_name, user_email }
   ▼
[1] trigger_chat         ─► Records message arrival & metadata
   ▼
[2] classify_enquiry     ─► Calls LLMClient (or keyword heuristic fallback)
   │                        Outputs: category, secondary_category, priority,
   │                                 sentiment, confidence, human_escalation_required
   ▼
[3] edit_fields          ─► Generates ENQ-YYYYMMDD-XXXXXX, subject, timestamp
   ▼
[4] store_enquiry        ─► Always writes to data/storage/enquiries.json
   │                        If credentials.json + GOOGLE_SHEET_ID exist -> appends to Sheet1!A:L
   ▼
[5] email_notification   ─► Sends general admin alert email (or simulates if SMTP missing)
   ▼
[6] route_by_category    ─► Rule-based if/elif:
   │                        Sales -> notify_sales | Support -> notify_support
   │                        Complaint -> notify_complaint | Billing -> notify_billing
   ▼
[7] generate_reply       ─► Searches Pinecone (or local *.txt files) + reads RAM session history
   │                        Calls LLMClient to draft customer reply
   ▼
[8] chat_reply           ─► Returns ChatResponse JSON + 8-node PipelineNodeTrace to UI
```

### B. Knowledge Base Ingestion Workflow (`POST /api/ingest`)

```text
User uploads file OR enters Google Drive File ID
   ▼
[1] Source Loader        ─► Reads uploaded bytes (UTF-8) OR downloads via Google Drive v3 API
   ▼
[2] Local Backup & Chunk ─► Saves to data/knowledge_base/<filename>
   │                        Splits text into word chunks (size=400, overlap=50)
   ▼
[3] Embed & Index        ─► Generates vector embeddings via LLMClient
                            Creates Pinecone index (if needed) & upserts batches of 50
```

### C. Settings & Connection Diagnostics (`/api/settings` & `/api/settings/test-connection`)
- `GET /api/settings`: Returns non-secret config values and boolean flags (`*_SET: true/false`) for keys.
- `POST /api/settings`: Rewrites `.env` directly on disk with submitted key-value pairs.
- `POST /api/settings/test-connection`: Runs live handshake tests for `llm`, `pinecone`, `smtp`, or `sheets`.

---

## 5. Security Audit, Tracked Credentials & Code Findings

> **Privacy Safeguard:** No secret values, passwords, API keys, or sensitive credentials are printed in this report. Only key names and presence status are listed.

### Critical & High-Severity Security Issues

| Severity | Finding | Location | Risk & Impact |
| :--- | :--- | :--- | :--- |
| **CRITICAL** | **`.env` file is tracked in Git** | `.env` (commit `4e097c88`) | Live/configured secrets are stored in Git history (`GEMINI_API_KEY`, `PINECONE_API_KEY`, `SMTP_PASSWORD`, `SMTP_USER`, department emails, `GOOGLE_SHEET_ID`). Anyone with access to the GitHub fork can read them. |
| **CRITICAL** | **Missing `.gitignore` & tracked PII/artifacts** | Repo root, `data/storage/enquiries.json`, `__pycache__/` | Test entries containing phone numbers and email addresses are committed to Git, along with compiled `.pyc` binaries. |
| **HIGH** | **Arbitrary File Write / Path Traversal** | `app/services/ingestion_service.py` (line 138) | `KB_DATA_DIR / filename` uses `file.filename` without stripping directory paths (`Path(filename).name`). An uploaded filename like `../../app/main.py` could overwrite backend code. |
| **HIGH** | **Unauthenticated Settings Overwrite** | `app/main.py` (`GET/POST /api/settings`) | Any user who can reach the app can read configuration fields and overwrite `.env` with arbitrary keys/values without authentication. |
| **HIGH** | **Cross-Site Scripting (XSS) in Frontend** | `app/static/js/app.js` (lines 161–162, 209, 240–247) | User messages, LLM replies, trace payloads, and stored enquiries are inserted using `.innerHTML` without HTML escaping. Malicious HTML/JS in a chat message executes in the browser. |
| **MEDIUM** | **HTML Injection in Email Alerts** | `app/services/notification_service.py` | `enquiry.raw_message`, `user_name`, and `user_email` are interpolated directly into HTML email templates without `html.escape()`. |
| **MEDIUM** | **Unsafe CORS Configuration** | `app/main.py` (lines 25–31) | `allow_origins=["*"]` combined with `allow_credentials=True` violates browser CORS best practices. |

### Missing Dependencies & Environment Status

1. **Local Python Environment (`Python 3.10.8`)**: None of the packages in `requirements.txt` are installed yet (`ModuleNotFoundError: No module named 'fastapi'`), and `pip` is not directly on PATH (use `python -m pip` inside a `.venv`).
2. **Missing Packages in `requirements.txt`**:
   - `google-auth` and `google-api-python-client` — imported in `sheets_service.py` and `ingestion_service.py`, but **omitted** from `requirements.txt`.
   - `pytest` — imported in `tests/test_pipeline.py`, but **omitted** from `requirements.txt`.
   - PDF parser (e.g., `pypdf`) — missing, even though `Customer_Inquiry_Policy_v1.0.pdf` sits in `data/knowledge_base/`.
3. **Missing Runtime File**: `credentials.json` (configured as `GOOGLE_SERVICE_ACCOUNT_FILE`) is not present locally, so Google Sheets/Drive integrations gracefully fall back to local storage.

### Outdated APIs & Bugs Found in Existing Code

1. **Deprecated Google Gemini SDK (`google-generativeai>=0.8.0`)**:
   - Used in `app/services/llm_client.py` and `app/main.py`.
   - Google has deprecated `google-generativeai` in favor of the unified **`google-genai`** SDK (`from google import genai`).
2. **Outdated / Inconsistent Gemini Model Names**:
   - `.env.example` and `app/templates/index.html` reference **`gemini-1.5-flash`** (retired/deprecated 1.5 generation).
   - `app/config.py` and `app/main.py` default to `gemini-3.8-flash`, while `llm_client.py` loops through a hardcoded cascade (`gemini-3.1-flash-lite`, `gemini-3.5-flash`, `gemini-flash-latest`, `gemini-3.8-flash`), causing unnecessary retries if a model ID is invalid.
3. **`NameError` Bug in Error Fallback (`app/main.py:76`)**:
   - If `classifier_service.classify()` raises an exception, the `except` block tries to instantiate `ClassificationResult(...)`, which is **not imported** in `app/main.py`.
4. **Knowledge Base PDF & Default Docs Ignored (`app/services/rag_service.py:76-106`)**:
   - `_local_search()` only globs `*.txt`. Because `faq.txt` (1 line from `test_api_ingest`) exists in `data/knowledge_base/`, the built-in fallback knowledge is skipped AND `Customer_Inquiry_Policy_v1.0.pdf` is never read or indexed.
5. **Embedding Dimension Mismatch & Non-Semantic Dummy Vectors (`llm_client.py:76-117`)**:
   - `_dummy_embedding()` hashes text with SHA-256 (no semantic similarity). Additionally, OpenAI fallback defaults to `1536` dimensions while Gemini/Pinecone defaults to `1024`, which will fail Pinecone upsert/query if providers are switched.
6. **Blocking I/O & Concurrency Issues**:
   - Synchronous SMTP, Google API, and LLM HTTP calls run directly inside `async def process_chat()`, blocking FastAPI's event loop.
   - `enquiries.json` has no file lock for concurrent writes, and `ConversationalMemory` is RAM-only (wiped on every restart).
   - Running `pytest` mutates real project files (`data/storage/enquiries.json` and `data/knowledge_base/faq.txt`).

---

## 6. Summary Verdict

The existing `AMI-ORS-2.0` project is a **well-structured FastAPI prototype** with a polished UI and clean modular service files created by your team. However, before it can be submitted as a **Wipro CPPE Agentic AI Capstone**, we must:
1. **Secure the repository** (remove `.env` from Git, rotate exposed keys, add `.gitignore`, fix path traversal & XSS).
2. **Modernize & stabilize the foundation** (fix `requirements.txt`, migrate `google-generativeai` → `google-genai`, parse the Policy PDF, move from `enquiries.json` to SQLite).
3. **Upgrade the static pipeline into a genuine Agentic AI system** with autonomous tool-calling, multi-step reasoning, policy enforcement, and Human-in-the-Loop escalation.

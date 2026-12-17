# AMI-ORS 2.0 — Capstone Upgrade & Agentic AI Implementation Plan

> **Goal:** Upgrade your team's existing `AMI-ORS-2.0` workflow prototype into a secure, production-grade **Agentic AI-Powered Customer Support System** for the Wipro CPPE capstone — while preserving and crediting all original team contributions.

---

## Guiding Principles

1. **Preserve Team History:** Keep the original commit (`4e097c88`) intact, preserve core service concepts, and clearly document original team contributions vs. your capstone AI Agent enhancements in `README.md`.
2. **Security First:** Never commit `.env`, API keys, service account JSONs, or PII to GitHub. Rotate any secrets that were committed in the first commit before making the repo public.
3. **Beginner-Friendly, Clean Code:** Keep modules small, well-documented, and testable without breaking the existing visual pipeline UI.
4. **No Unapproved Push:** All code changes happen locally and are verified with automated tests before asking your approval to commit and push to GitHub.

---

## Target Architecture: From Static Workflow to Agentic AI

Instead of running a rigid 8-step script for every message, the upgraded backend will use an **AI Support Agent (ReAct / Function-Calling Loop)** backed by **SQLite**, **Pinecone/PDF RAG**, and **Human-in-the-Loop (HITL) Escalation**:

```text
Customer Message
   │
   ▼
┌────────────────────────────────────────────────────────────────────┐
│                    AUTONOMOUS SUPPORT AGENT                        │
│  Brain: Gemini (google-genai) / OpenAI with Structured Tool Calling│
│  Policy: Loaded from Customer_Inquiry_Policy_v1.0.pdf              │
│                                                                    │
│  Agent Reasoning Loop (Max 5 Steps):                               │
│   1. Analyze intent, sentiment, urgency, & missing info            │
│   2. Choose & invoke tools as needed:                              │
│      ├── search_knowledge_base(query)      [Pinecone + PDF/TXT KB] │
│      ├── lookup_customer_history(email/id) [SQLite Ticket DB]      │
│      ├── create_or_update_ticket(...)      [SQLite + Sheets Sync]  │
│      ├── route_department_alert(...)       [Multi-intent Email]    │
│      └── escalate_to_human(...)            [HITL Review Queue]     │
│   3. Verify response against No-Hallucination & Policy Guardrails  │
└────────────────────────────────────────────────────────────────────┘
   │
   ▼
Structured Reply + Live Agent Reasoning Trace + Ticket/Escalation UI
```

---

## Phased Development Roadmap

### Phase 0: Repository Hygiene & Security Remediation (Mandatory First Step)
**Why:** `.env` and `__pycache__` are currently tracked in Git, and local Python packages are not installed yet.

- [ ] **0.1 Create `.gitignore`:** Ignore `.env`, `credentials.json`, `*.pyc`, `__pycache__/`, `.venv/`, `data/storage/*.db`, and test artifacts.
- [ ] **0.2 Untrack Sensitive Files:** Run `git rm --cached` on `.env`, `__pycache__/*`, and runtime test data (keeping `.env.example` as the template).
- [ ] **0.3 Key Rotation & History Cleanup Guidance:** Provide exact steps for you to rotate your exposed `GEMINI_API_KEY`, `PINECONE_API_KEY`, and Gmail App Password, and optionally rewrite commit history before pushing to GitHub.
- [ ] **0.4 Virtual Environment & Dependencies:** Create a local `.venv`, update `requirements.txt` with missing packages (`google-auth`, `google-api-python-client`, `pypdf`, `pytest`), and verify local startup.

---

### Phase 1: Bug Fixes, Security Hardening & API Modernization
**Why:** Fix crashes, security vulnerabilities, and deprecated SDKs before adding AI Agent logic.

- [ ] **1.1 Fix Critical Bugs:**
  - Import `ClassificationResult` in `app/main.py` so the exception fallback never throws `NameError`.
  - Wrap blocking I/O (SMTP, Sheets, LLM calls) safely so FastAPI's async event loop isn't stalled.
- [ ] **1.2 Harden Security:**
  - **Path Traversal (`ingestion_service.py`):** Sanitize filenames with `Path(filename).name` and validate allowed extensions (`.txt`, `.md`, `.pdf`, `.csv`, `.json`).
  - **Frontend XSS (`app.js`):** Replace unsafe `.innerHTML` interpolation of user/LLM/trace text with safe HTML escaping (`escapeHtml`) or `textContent`.
  - **Email HTML Injection (`notification_service.py`):** Escape customer fields using `html.escape()`.
  - **Settings & CORS (`main.py`):** Restrict CORS origins via config and protect `POST /api/settings` (require an optional admin token or restrict sensitive `.env` overwrites).
- [ ] **1.3 Upgrade Deprecated Google SDK & Model IDs:**
  - Migrate from deprecated `google-generativeai` to the official **`google-genai`** SDK (`from google import genai`).
  - Standardize valid Gemini model names across `.env.example`, `app/config.py`, `app/main.py`, and `index.html`.
- [ ] **1.4 Upgrade Knowledge Base Ingestion & Retrieval:**
  - Add PDF text extraction (`pypdf`) so `Customer_Inquiry_Policy_v1.0.pdf` and uploaded PDFs are properly chunked, indexed in Pinecone, and searchable locally.
  - Fix `_local_search()` in `rag_service.py` so `faq.txt` doesn't hide built-in knowledge or PDF policies, and use TF-IDF/cosine keyword scoring as a reliable offline fallback.
  - Standardize embedding dimensions (1024) across providers and fallback vectors.
- [ ] **1.5 Upgrade Persistence to SQLite (`app/database.py`):**
  - Replace race-prone `enquiries.json` and volatile RAM-only `ConversationalMemory` with a lightweight **SQLite** database (`enquiries`, `conversation_messages`, `agent_steps`, and `escalations` tables), while keeping Google Sheets sync intact.

---

### Phase 2: Agentic AI Core Implementation (Capstone Requirement)
**Why:** Transform the fixed 8-step pipeline into a genuine **Agentic AI Customer Support Agent** that reasons, plans, uses tools, and respects corporate policy.

- [ ] **2.1 Define Agent Tools (`app/agent/tools.py`):**
  1. `search_knowledge_base(query, top_k)` — Retrieves relevant chunks from Pinecone / local PDF & text KB.
  2. `lookup_customer_history(user_email, enquiry_id)` — Checks SQLite for past tickets/complaints from the same customer (detects *repeated unresolved issues*).
  3. `classify_and_log_ticket(...)` — Records/updates structured ticket data (Primary & Secondary category, Priority, Sentiment, Confidence) in SQLite + Google Sheets.
  4. `send_department_notifications(departments, enquiry_id, summary)` — Supports **multi-intent routing** (e.g., notifying *both* Complaint and Billing teams when a customer reports a broken item and demands a refund).
  5. `escalate_to_human_agent(enquiry_id, reason, urgency)` — Moves the ticket into the Human Review queue when confidence is low, policy exceptions are requested, legal threats appear, or the user asks for a manager.
- [ ] **2.2 Implement the Agent Orchestrator (`app/agent/support_agent.py`):**
  - Implement a structured **Tool-Calling ReAct Loop** (supporting both Gemini `google-genai` function calling and OpenAI tool calling, plus a deterministic offline fallback mode so tests and demos work even without API keys).
  - Embed corporate guardrails directly from `Customer_Inquiry_Policy_v1.0.pdf`:
    - **Precedence Rule:** `Complaint > Billing > Sales > Support > Other`
    - **No-Hallucination Rule:** Never invent order IDs, prices, or policies not found in KB/tools.
    - **No Unauthorized Commitments:** Never promise refunds or discounts; route to Billing/Human Review instead.
  - Record every **Thought → Tool Call → Tool Result** step into the execution trace.
- [ ] **2.3 Multi-Turn Clarifying Behavior:**
  - If a user sends an ambiguous greeting like `"hi"` or `"yes"`, the Agent avoids prematurely emailing departments or creating noisy escalations, and instead responds conversationally to gather context (only creating/routing a ticket once actionable intent is clear).

---

### Phase 3: Dashboard & Human-in-the-Loop (HITL) UI Enhancements
**Why:** Make the Agentic AI behavior immediately visible and impressive during your capstone live demo.

- [ ] **3.1 Upgrade Live Pipeline & Trace UI:**
  - Keep the clean 8-node visual tracker, enhanced to display **Agent Reasoning Steps & Tool Invocations** (showing *which* tools the AI Agent decided to call and *why*).
  - Display Human Escalation badges when a ticket is flagged for review.
- [ ] **3.2 Add "Escalation & Ticket Queue" Management:**
  - Allow viewing ticket status (`Open`, `Escalated`, `In Progress`, `Resolved`), inspecting full agent tool traces, and marking tickets resolved from the UI.
- [ ] **3.3 Clean Up Preset & KB Experience:**
  - Add a Billing preset button alongside Sales, Support, and Complaint.
  - Show indexed KB files (including `Customer_Inquiry_Policy_v1.0.pdf`) in the KB Ingestion tab.

---

### Phase 4: Testing, Documentation & Capstone Submission
**Why:** Prove reliability, keep tests isolated from production data, and prepare a clear submission package.

- [ ] **4.1 Isolated Test Suite (`tests/`):**
  - Use `pytest` fixtures (`tmp_path` / temporary SQLite DB) so running tests never pollutes `data/storage/` or `data/knowledge_base/`.
  - Add tests covering:
    - Agent tool-calling loop & multi-step execution trace (mocked LLM + offline mode)
    - Multi-intent classification & precedence (`Complaint + Billing`)
    - Repeat-customer history detection
    - Human escalation triggers (low confidence / manager request)
    - Security regressions (path traversal upload blocked, XSS escaped, PDF ingestion)
- [ ] **4.2 Write Comprehensive `README.md`:**
  - Project overview, architecture diagram, team credits, setup guide, `.env.example` instructions, and capstone rubric mapping (showing the Agentic AI upgrade clearly).
- [ ] **4.3 Final Review & Approved GitHub Push:**
  - Verify `git status` and `git diff` (confirming zero secrets tracked).
  - Run full `pytest` suite and verify live FastAPI server.
  - Present final summary and push to GitHub **only after your explicit approval**.

---

## Next Step — Waiting for Your Approval

Before I write or change any code, please review `docs/PROJECT_ANALYSIS.md` and this `docs/IMPLEMENTATION_PLAN.md` and confirm:
1. Are you ready for me to start with **Phase 0 & Phase 1** (securing the repo, setting up `.venv`, fixing bugs/security issues, and upgrading to `google-genai` + PDF support + SQLite)?
2. Which LLM provider do you plan to use primarily for your live demo (**Google Gemini**, **OpenAI**, or **both with offline fallback**)?

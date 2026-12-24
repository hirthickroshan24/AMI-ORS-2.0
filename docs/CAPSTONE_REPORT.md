# Capstone Project Report — AMI-ORS 2.0: Agentic AI Customer Support System

**Program:** Wipro CPPE Capstone Submission  
**Project Name:** AMI-ORS 2.0 — Autonomous Multi-Intent Inquiry & Support Agent  
**Base Team Contribution:** Commit `4e097c88` (`ELCOT`)

---

## 1. Problem Statement
Modern customer support teams receive inquiries across sales, technical support, billing, and urgent complaints. Traditional rule-based chatbots and static workflow scripts treat every message identically—they cannot check whether a customer has complained repeatedly, handle multi-intent requests (e.g., a damaged item requiring both Customer Relations and Billing review), enforce compliance guardrails against unauthorized refund promises, or transparently show *why* a routing decision was made.

## 2. Existing System Limitations (Pre-Upgrade)
An initial audit of `AMI-ORS-2.0` revealed:
1. **No True AI Agent:** The backend executed a hardcoded 8-step script without dynamic tool selection or iterative reasoning.
2. **Security Vulnerabilities:** `.env` with credentials was tracked in Git; file uploads lacked path-traversal protection; frontend JS and HTML email templates lacked XSS escaping; `/api/settings` allowed unauthenticated `.env` overwrites.
3. **Outdated SDKs & Broken PDF Retrieval:** Used deprecated `google-generativeai` instead of `google-genai`; local RAG ignored `Customer_Inquiry_Policy_v1.0.pdf`.
4. **Fragile Persistence:** Used race-prone `enquiries.json` and volatile RAM-only chat history.

## 3. Solution Architecture & Rework
The project was upgraded into an **Autonomous Agentic AI Customer Support Platform**:
- **Gemini Function-Calling Agent (`app/agent/support_agent.py`):** Uses the `google-genai` SDK with a configurable model and bounded tool loop. The default step limit is six. A labelled offline simulation is available.
- **5 Pydantic-Validated Tools (`app/agent/tools.py`):**
  1. `lookup_customer_history` — Queries SQLite for prior tickets and unresolved complaints.
  2. `search_knowledge_base` — Hybrid RAG across Pinecone and chunked local PDF/TXT files (`Customer_Inquiry_Policy_v1.0.pdf`).
  3. `create_or_update_ticket` — Enforces policy precedence (`Complaint > Billing > Sales > Support > Other`) and persists tickets in SQLite (+ optional Google Sheets).
  4. `route_to_department` — Multi-intent department alerting (safe `mock` mode by default).
  5. `escalate_to_human` — Queues high-risk, repeat, or low-confidence cases in the Human-in-the-Loop (HITL) Escalation Queue.
- **Policy guardrails:** The agent prompt and response checks address grounding and unauthorized commitments. Live model behaviour still requires evaluation.
- **SQLite Persistence (`app/database.py`):** Thread-safe WAL-mode SQLite schema storing `enquiries`, `conversation_messages`, `agent_traces`, `escalations`, and `email_logs`.
- **Transparent Dashboard (`app/templates/index.html`, `app/static/js/app.js`):** Real-time Agent Tool Execution Timeline (inputs, sanitized outputs, decision summaries without exposing raw chain-of-thought), Human Escalation Queue, Ticket Ledger, and KB Ingestion UI.

## 4. Key Outcomes & Verification
- **Security Hardened:** `.gitignore` added, `.env` and `__pycache__` untracked, XSS and path traversal remediated, email mode defaulted to `mock`.
- **Honest Simulation Mode:** When `GEMINI_API_KEY` is unavailable or `OFFLINE_MOCK_MODE=True`, the system explicitly labels outputs `[OFFLINE MOCK SIMULATION]`.
- **Automated Test Suite:** 44 isolated `pytest` tests and 7 JavaScript regression tests passed in the final local run. Python reported two dependency deprecation warnings. Earlier results are recorded in `docs/TEST_REPORT.md`.

The dashboard supports session-based chat, New Chat, enquiry search and category filtering. Knowledge retrieval uses local documents and built-in entries, with optional Pinecone queries. Google Sheets and SMTP require separate configuration. Live integrations were not exercised in the latest isolated test run.

An isolated Edge walkthrough also loaded the dashboard and exercised chat, ticket creation, search, New Chat and the narrow layout. Chrome exited before returning a blank page in this environment.

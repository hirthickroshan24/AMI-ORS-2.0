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
- **Primary & Optional Multi-Provider Agent (`app/agent/support_agent.py`):** Uses the `google-genai` SDK by default (`GEMINI_MODEL=gemini-3.8-flash`, deprecated Gemini 3.x `temperature` parameter omitted) with a bounded tool loop (`MAX_AGENT_STEPS=6`). An optional OpenAI Responses API provider (`LLM_PROVIDER=openai`, `OPENAI_MODEL=gpt-6.1-terra`, `store=False`, `max_retries=0`) can run the agent tool-calling loop while keeping RAG, embeddings (`gemini-embedding-001`) and classification on Gemini. Optional cross-provider automatic fallback (`AI_FALLBACK_ENABLED=False` by default) is distinct from deterministic local fallback and switches at most once only for pre-persistence `timeout`, `rate_limit`, `unavailable`, or `connection` errors when secondary credentials exist and at least 5.0 seconds remain. A labelled offline simulation is available when `OFFLINE_MOCK_MODE=True`.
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
- **Honest Simulation Mode:** Offline mock simulation runs only when `OFFLINE_MOCK_MODE=True`, and explicitly labels outputs `[OFFLINE MOCK SIMULATION]`. When `OFFLINE_MOCK_MODE=False` and live provider credentials are unavailable, `/api/chat` raises `AgentServiceError(kind="not_configured")` (HTTP `503`) rather than silently falling back to simulation.
- **Automated Test Suite (30 December 2026):** **274 isolated `pytest` tests** (2 upstream dependency deprecation warnings: OpenTelemetry `_logs` and Starlette `TestClient` `httpx`) and **16 JavaScript regression tests** passed (**290 passed, 0 failed**). Earlier results (including the 44/7 run on 24 December 2026 and 221/16 run on 28 December 2026) are preserved as historical snapshots in `docs/TEST_REPORT.md`.
- **Live Gemini Verification (31 December 2026):** Enquiry `ENQ-20261231-0E4127DDC476` succeeded end-to-end in `gemini_agent` mode (`is_mock: False`, `provider_used: "gemini"`, `fallback_used: False`) with all **6 agent trace steps** succeeding (`lookup_customer_history`, `search_knowledge_base`, `create_or_update_ticket`, `route_to_department`, `escalate_to_human`, `policy_guardrail_check`). Earlier live attempts on 30 December 2026 (`ENQ-20261230-B18AAF8C938C`, `ENQ-20261230-335A1C7898BF`) produced `local_fallback` / `local_action_confirmation` warnings without saved server logs; their root cause remains unconfirmed.
- **Unverified Live Paths:** Live OpenAI Responses API execution and live automatic cross-provider fallback (`AI_FALLBACK_ENABLED=True`) remain **unverified** against live APIs and are covered only by mocked isolated tests.

The dashboard supports session-based chat, New Chat, enquiry search, category filtering, active provider selection, automatic fallback toggle and provider status metadata (`provider_used`, `primary_provider`, `fallback_used`, `fallback_reason`). Knowledge retrieval uses local documents and built-in entries, with optional Pinecone queries. Google Sheets and SMTP require separate configuration. Live external integrations were not exercised in the isolated automated test suite.

Earlier browser checks on 24 December 2026 noted that an isolated Edge walkthrough loaded the dashboard and exercised chat, ticket creation, search, New Chat and the narrow layout, while Chrome exited before returning a blank page in that environment.

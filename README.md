# AMI-ORS 2.0 — Autonomous Multi-Intent Customer Support AI Agent

> **Wipro CPPE Capstone Project** | Reworked & Upgraded with a **Google Gemini (`google-genai`) Autonomous AI Support Agent**, Hybrid RAG (Pinecone + PDF/Text), SQLite Persistence, and Human-in-the-Loop (HITL) Escalation.

---

## Original Team Attribution & Capstone Rework

This repository builds upon the original **AMI-ORS 2.0** prototype created by the project team (`ELCOT <sakash1@student.tce.edu>`, commit `4e097c88`), which established the FastAPI backend, 8-node workflow visualizer, Gmail/Google Sheets/Pinecone integrations, and corporate `Customer_Inquiry_Policy_v1.0.pdf`.

For the **Wipro CPPE Capstone submission**, the project has been upgraded from a static linear script into a **secure, Agentic AI-powered Customer Support System**:
- **Dynamic Tool-Calling AI Agent** (`google-genai` SDK) replacing fixed step-by-step execution
- **5 Validated Agent Tools** (`lookup_customer_history`, `search_knowledge_base`, `create_or_update_ticket`, `route_to_department`, `escalate_to_human`)
- **Policy Guardrails** enforcing `Customer_Inquiry_Policy_v1.0.pdf` (Complaint > Billing > Sales > Support > Other, no-hallucination, and no unauthorized refund commitments)
- **SQLite Persistence** replacing volatile RAM memory and race-prone JSON files
- **PDF Knowledge Base Ingestion** (`pypdf` + text fallback) & path-traversal protection
- **Human Escalation Queue** with status workflow (`Pending Review` → `Acknowledged` → `Resolved`)
- **Honest Offline Mock Simulation Mode** (`[OFFLINE MOCK SIMULATION]`) & safe `EMAIL_MODE=mock` default
- **XSS & Secret Protection** (HTML escaping, `.gitignore`, untracked `.env`)

---

## High-Level Architecture

```text
Customer Browser (HTML + Tailwind + XSS-Safe JS)
   │  POST /api/chat
   ▼
FastAPI Server (app/main.py)
   │  Async threadpool execution
   ▼
Autonomous Support Agent (app/agent/support_agent.py)
   ├── LLM Brain: Google Gemini (`google-genai`) or Explicit Offline Mock Simulation
   ├── Bounded ReAct Tool Loop (MAX_AGENT_STEPS = 6) + Pydantic Validation
   │     ├── 1. lookup_customer_history ──► SQLite (`ami_ors.db`)
   │     ├── 2. search_knowledge_base   ──► Pinecone / Local PDF & TXT RAG
   │     ├── 3. create_or_update_ticket ──► SQLite + Optional Google Sheets
   │     ├── 4. route_to_department     ──► Mock Email Log / Optional SMTP
   │     └── 5. escalate_to_human       ──► HITL Escalation Queue (SQLite)
   └── Policy Guardrail Check (Section 14 & Section 18 Compliance)
```

---

## Quick Start

```powershell
# 1. Navigate to project directory
cd AMI-ORS-2.0

# 2. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
python -m pip install -r requirements.txt

# 4. Configure environment variables
Copy-Item .env.example .env
# Edit .env and add your GEMINI_API_KEY (or set OFFLINE_MOCK_MODE=True for offline demo)

# 5. Run the application
python run.py
```

Open **http://127.0.0.1:8000** in your browser.

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

All tests run against an isolated temporary SQLite database and temporary Knowledge Base folder (`tests/conftest.py`) with `EMAIL_MODE=mock`, so production data and external APIs are never affected.

---

## Documentation Index

| Document | Description |
| :--- | :--- |
| [Project Analysis & Audit](docs/PROJECT_ANALYSIS.md) | Initial codebase audit, security findings, and gap analysis |
| [Implementation Plan](docs/IMPLEMENTATION_PLAN.md) | Phased engineering roadmap from Phase 0 to Phase 4 |
| [Architecture & Workflow](docs/ARCHITECTURE_AND_WORKFLOW.md) | Mermaid system architecture, agent loop, and sequence diagrams |
| [API Documentation](docs/API_DOCUMENTATION.md) | Complete REST API reference and schemas |
| [Setup & Execution Guide](docs/SETUP_AND_EXECUTION_GUIDE.md) | Beginner-friendly installation and configuration guide |
| [Demonstration Guide](docs/DEMONSTRATION_GUIDE.md) | Live demo walkthrough script for capstone evaluation |
| [Capstone Project Report](docs/CAPSTONE_REPORT.md) | Formal Wipro CPPE capstone report |
| [Beginner's Guide](docs/BEGINNER_GUIDE.md) | Plain-English explanation of every file and AI Agent concept |
| [Wipro Interview Prep](docs/WIPRO_INTERVIEW_GUIDE.md) | Technical Q&A tailored to this project |
| [Development Log](docs/DEVELOPMENT_LOG.md) | Chronological log of changes, fixes, and test results |
| [GitHub Submission Checklist](docs/GITHUB_SUBMISSION_CHECKLIST.md) | Pre-push security and verification checklist |

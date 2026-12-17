# Beginner-Friendly Project Explanation — AMI-ORS 2.0

If you need to explain how **AMI-ORS 2.0** works in simple, non-jargon language, use this guide.

---

## 1. What Does This Application Do?
Imagine a company's customer support inbox where hundreds of messages arrive every day:
- Some people want **pricing** (*Sales*).
- Some people have **login or software bugs** (*Support*).
- Some people need **invoices or refunds** (*Billing*).
- Some people are **angry about a damaged product** (*Complaint*).

**AMI-ORS 2.0** is an AI-powered web application that reads each customer message, **thinks like a trained support coordinator**, checks company rules and past customer tickets, logs the ticket in a database, alerts the right department(s), and writes a polite, accurate reply—or hands the case to a human manager when needed.

---

## 2. How Is an "AI Agent" Different from a Normal Chatbot?
- **Normal Chatbot / Script:** Always follows Step 1 → Step 2 → Step 3 blindly, even when it makes no sense (like emailing a department when the user only typed *"hi"*).
- **Our AI Agent:** Has a **toolbox of 5 real tools**. When a message arrives, Google Gemini looks at the message and **decides for itself**:
  - *"Let me first check `lookup_customer_history` to see if this person already complained yesterday."*
  - *"Let me call `search_knowledge_base` to read our refund policy PDF."*
  - *"This message has BOTH a damaged item AND a refund request, so I'll call `route_to_department` for both Complaint and Billing, and call `escalate_to_human` so a manager reviews it."*

---

## 3. What Each Folder Does (Plain English)
- `run.py` — The "Start Button" that launches the FastAPI web server.
- `app/main.py` — The "Front Desk" that receives web requests (`/api/chat`, `/api/escalations`, `/api/ingest`) and sends responses back to the browser.
- `app/agent/support_agent.py` — The "AI Brain" that runs the Gemini tool-calling loop, enforces safety guardrails, and switches to clearly labeled Offline Mock mode if no API key is active.
- `app/agent/tools.py` — The "Toolbox" containing the 5 validated tools the AI Agent can use.
- `app/database.py` — The "Filing Cabinet" (SQLite database `ami_ors.db`) storing tickets, chat history, agent traces, escalations, and email logs.
- `app/services/` — Helper workers for Gemini (`llm_client.py`), PDF/file chunking (`ingestion_service.py`), RAG search (`rag_service.py`), mock/SMTP email (`notification_service.py`), and Google Sheets (`sheets_service.py`).
- `app/templates/index.html` & `app/static/js/app.js` — The website dashboard you see in Chrome/Edge.
- `data/knowledge_base/` — Folder containing company documents like `Customer_Inquiry_Policy_v1.0.pdf`.
- `tests/` — Automated `pytest` checks that verify everything works without touching real customer data.

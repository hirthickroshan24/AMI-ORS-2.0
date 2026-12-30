# Live Demonstration Guide — Wipro CPPE Capstone

Use this 5-minute script when presenting **AMI-ORS 2.0** to faculty or Wipro CPPE evaluators.

---

## 1. Pre-Demo Verification (1 Minute Before Presenting)
1. Confirm `python run.py` is running cleanly on `http://127.0.0.1:8000`.
2. Open the dashboard and check the **top navbar pill**:
   - Shows `Gemini Live (gemini-3.8-flash)` if your fresh `GEMINI_API_KEY` is configured, OR `Offline Mock Simulation` if running offline.
   - Shows `Email: MOCK` (confirming safe mock alerts).

---

## 2. Demo Walkthrough (5 Scenarios)

### Scenario A: Sales Inquiry + Knowledge Base RAG
1. Click the **Sales** preset button and click **Send**.
2. Point out on the right-hand **Agent Tool Execution Timeline**:
   - The Agent checked `lookup_customer_history`, searched `search_knowledge_base` (retrieving pricing/SLA info), logged the ticket (`create_or_update_ticket`), routed it to **Sales Department**, and passed `policy_guardrail_check`.
   - Expand **"Inspect tool inputs & sanitized output"** on one step to show Pydantic-validated arguments and clean outputs.

### Scenario B: Multi-Intent Complaint + Billing + Human Escalation (HITL)
1. Click the **Multi-Intent** preset (*"The product I purchased arrived damaged and I am very unhappy with the delay. I want a full refund and technical help."*).
2. Click **Send**.
3. Highlight:
   - **Policy Precedence:** Classified as **Complaint** (primary) + **Billing** (secondary), because `Complaint > Billing > Sales > Support`.
   - **Multi-Department Routing:** Routed to both *Customer Relations & Management* and *Billing & Finance Department*.
   - **Policy Guardrail:** The AI Agent does **not** promise an unauthorized refund; instead it triggers `escalate_to_human`.

### Scenario C: Repeat Customer Detection (Stateful Memory)
1. Send another complaint using the **same email** (`alex.rivera@example.com`).
2. Open `lookup_customer_history` in the timeline — show `prior_ticket_count >= 1` detected automatically from SQLite!

### Scenario D: Human Escalation Queue
1. Click the **Escalations** tab (notice the red count badge updated).
2. Add a reviewer note (e.g., *"Reviewed invoice and initiated replacement"*) and click **Acknowledge** or **Mark Resolved**.
3. Click **View Trace** to prove every tool decision is permanently audited in SQLite.

### Scenario E: Knowledge Base & PDF Ingestion
1. Click the **Knowledge Base** tab.
2. Show `Customer_Inquiry_Policy_v1.0.pdf` is already loaded and searchable, and optionally upload a `.txt` or `.pdf` FAQ file to demonstrate live chunking and indexing.

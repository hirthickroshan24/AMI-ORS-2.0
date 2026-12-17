# Wipro Technical Interview Preparation Guide — AMI-ORS 2.0

Common technical questions an interviewer or capstone evaluator may ask about your project, along with crisp answers grounded in your actual codebase.

---

### Q1: What makes your project an "Agentic AI" system instead of a basic LLM API wrapper?
**Answer:**  
In the original prototype, every chat request executed a hardcoded 8-step Python sequence. In our upgraded `SupportAgent` (`app/agent/support_agent.py`), we use Google Gemini's **function-calling (`google-genai`)** inside a **bounded ReAct loop (`MAX_AGENT_STEPS=6`)**. The model dynamically selects which of the 5 Pydantic-validated tools to call (`lookup_customer_history`, `search_knowledge_base`, `create_or_update_ticket`, `route_to_department`, `escalate_to_human`), observes the tool outputs, and can skip noisy routing for greetings or trigger multi-department routing and human escalation when repeat complaints or policy risks are detected.

### Q2: How do you prevent the AI Agent from hallucinating or making unsafe promises?
**Answer:**  
We apply **three layers of guardrails**:
1. **RAG Grounding:** The agent is instructed to retrieve company rules from `Customer_Inquiry_Policy_v1.0.pdf` and KB documents via `search_knowledge_base` before answering policy/pricing questions.
2. **Schema Validation:** Every tool argument is validated by Pydantic models (`SearchKBInput`, `CreateOrUpdateTicketInput`, etc.) in `app/agent/tools.py` before any database write or notification runs.
3. **Output Guardrail (`_apply_policy_guardrails`):** Checks draft responses against unauthorized commitment patterns (e.g., promising an approved refund) per Policy Section 18 and automatically appends a policy disclaimer + escalates to the Human Review Queue.

### Q3: Why did you migrate from `google-generativeai` to `google-genai` and from JSON to SQLite?
**Answer:**  
- `google-generativeai` is Google's deprecated legacy SDK; migrating to `google-genai` (`from google import genai`) ensures long-term support, unified `Client` API, and clean `FunctionDeclaration` tool calling.
- Storing enquiries in `enquiries.json` had file-overwrite race conditions under concurrent FastAPI requests, and RAM-only conversation memory was lost on server restarts. **SQLite** (`app/database.py` with WAL mode and a `threading.Lock`) provides ACID persistence for tickets, session messages, agent tool traces, email logs, and the HITL escalation queue.

### Q4: What security vulnerabilities did you find and fix in the original repository?
**Answer:**  
1. **Tracked `.env` in Git:** Added `.gitignore` and ran `git rm --cached .env` so secrets are never pushed to GitHub.
2. **Path Traversal in File Upload:** Sanitized uploaded filenames via `Path(filename).name` and restricted extensions to `{.txt, .md, .pdf, .csv, .json}`.
3. **XSS & HTML Injection:** Added `escapeHtml()` in `app/static/js/app.js` and `html.escape()` in `notification_service.py`.
4. **Unauthenticated Settings Mutation:** Added an `ALLOWED_SETTING_KEYS` allowlist and optional `X-Admin-Token` check on `POST /api/settings`, plus tightened CORS origins.
5. **Safe Email Default:** Added `EMAIL_MODE=mock` by default so tests/demos never send accidental real emails.

### Q5: How does your system behave if the Gemini API key is missing, revoked, or offline?
**Answer:**  
It gracefully switches to an **explicitly labeled Offline Mock Simulation mode** (`execution_mode="mock_simulation"`, `is_mock=True`), prepending `[OFFLINE MOCK SIMULATION]` to replies and showing an amber simulation banner in the dashboard so simulated runs are never misrepresented as live Gemini reasoning.

### Q6: How do you test the AI Agent without calling paid APIs or corrupting real data?
**Answer:**  
In `tests/conftest.py`, an `autouse` pytest fixture redirects SQLite (`db_manager._override_path`) and KB uploads to `tmp_path`, sets `OFFLINE_MOCK_MODE=True` and `EMAIL_MODE=mock`, and in `test_agent_dynamic_gemini_tool_loop_with_mocked_sdk`, we monkeypatch `get_genai_client()` with a multi-turn function-calling mock to verify the real Gemini loop end-to-end.

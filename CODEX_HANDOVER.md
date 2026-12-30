# AMI-ORS 2.0 handover

## Project

Wipro CPPE capstone customer support application. FastAPI serves a REST API and an HTML, CSS and JavaScript dashboard. The support agent uses Google Gemini function calling by default (`gemini-3.8-flash`), optionally supports the OpenAI Responses API (`gpt-6.1-terra`) for the agent tool-calling loop, offers opt-in cross-provider fallback (`AI_FALLBACK_ENABLED=False` by default), and retains deterministic local fallback and labelled offline mock simulation. Knowledge-base search, embeddings (`gemini-embedding-001`) and classification always remain on Gemini regardless of `LLM_PROVIDER`.

## Components

| Location | Responsibility |
| --- | --- |
| `app/main.py` | API routes and dashboard |
| `app/agent/` | Agent orchestration and validated tools |
| `app/services/` | Classification, retrieval, ingestion, notifications and integrations |
| `app/database.py` | SQLite persistence for enquiries, messages, traces, escalations and email logs |
| `app/templates/`, `app/static/` | Dashboard UI |
| `tests/` | Isolated Python tests, JavaScript tests and optional browser smoke test |

See [architecture and workflows](docs/ARCHITECTURE_AND_WORKFLOW.md). Local PDF and text documents live in `data/knowledge_base/`. The retrieval code also includes built-in entries labelled `pricing_and_plans.txt` and `troubleshooting_guide.txt`. Those standalone files are absent from this checkout and are optional for the built-in examples.

## Dashboard

The Live AI Agent offers editable samples, customer details, session history, New Chat and a tool execution timeline. Stored Enquiries supports partial case-insensitive search, category filtering and trace viewing. The escalation queue supports review status and notes.

## Setup and tests

Follow [README.md](README.md) for installation, configuration, demonstration and test commands. The isolated test runner uses temporary SQLite storage and mock integration settings. Configure live services privately only when needed.

## Verification

- **Automated isolated suite (30 December 2026):** **274 Python tests passed** (2 dependency deprecation warnings: OpenTelemetry `_logs` and Starlette `TestClient` `httpx`) and **16 JavaScript tests passed** (**290 passed, 0 failed**). Earlier test runs (e.g., 221 Python / 16 JS on 28 December 2026) are preserved as historical snapshots in [docs/TEST_REPORT.md](docs/TEST_REPORT.md). Both Gemini and OpenAI are mocked in automated tests; `tests/conftest.py` isolates `OPENAI_API_KEY`, `OPENAI_MODEL` and `AI_FALLBACK_ENABLED` alongside Gemini/email/Pinecone settings.
- **Live Gemini (31 December 2026):** Verified via enquiry `ENQ-20261231-0E4127DDC476` (`execution_mode: "gemini_agent"`, `is_mock: False`, `provider_used: "gemini"`, `fallback_used: False`). All **6 agent trace steps** succeeded (`lookup_customer_history`, `search_knowledge_base`, `create_or_update_ticket`, `route_to_department`, `escalate_to_human`, `policy_guardrail_check`). The per-request model ID is not recorded in SQLite.
- **Earlier unexplained live failure(s):** Earlier live attempts on 30 December 2026 (`ENQ-20261230-B18AAF8C938C`, `ENQ-20261230-335A1C7898BF`) entered `local_fallback` / `local_action_confirmation` warning states. No server diagnostic logs were preserved for those runs, so the underlying live failure cause remains unconfirmed. Earlier historical diagnostic references (`f7eae3354f34`, `4cf9f1de758c`, `f63e74fda3d5`, `a5c4c97c89de`) were similarly absent from local logs.
- **Live OpenAI & automatic provider fallback:** **Unverified** against live APIs. Only isolated mocked test coverage exists (`tests/test_openai_provider.py`, `tests/test_provider_fallback.py`).

## Reliability safeguards

- Pre-persistence guards prevent ticket creation, routing, or escalation on vague help requests and purely informational policy/FAQ questions, even if the model attempts those tool calls or customer history contains prior unresolved complaints.
- Runtime guardrails block unverified escalation claims and ensure customer-history references match distinct retrieved prior records (excluding the current ticket).
- **Optional automatic cross-provider fallback (`AI_FALLBACK_ENABLED`, default `False`):** switches `gemini` ↔ `openai` at most once per request only on `timeout` (`APITimeoutError`, `TimeoutError`, `httpx.TimeoutException`, `timed_out=True`, HTTP `408`), `rate_limit` (`RateLimitError`, `kind="quota"`, HTTP `429`), `unavailable` (`InternalServerError`, `kind="service_unavailable"`, HTTP `500`/`502`/`503`/`504`), or `connection` (`APIConnectionError`, `httpx.TransportError`, `kind="connection"`), only when the secondary provider has credentials, no ticket/action is persisted (fails closed on SQLite error), and `>= 5.0` seconds remain before the deadline. Auth (`401`/`403`) and invalid-request (`400`/`404`/`422`) errors never trigger fallback.
- **Local rule-based fallback (`_run_local_fallback` & vague clarification):** distinct from cross-provider fallback; runs after verifying `submission_state == "not_saved"` using local policy/KB tools and simulated mock notifications.
- **Saved-action recovery (`_recover_completed_actions`):** if a ticket/action was already persisted, reports confirmed records as `local_action_confirmation` without rerunning tools or switching providers.
- Ticket creation and submission replays are idempotent via `request_id`. `ChatResponse` exposes `provider_used`, `primary_provider`, `fallback_used` and `fallback_reason`.

## Remaining work

- Optionally verify live OpenAI Responses API execution and live automatic provider fallback (`AI_FALLBACK_ENABLED=True`) once an `OPENAI_API_KEY` is configured and approved for live testing.
- Note minor copy inconsistency: `app/main.py` error detail strings in `POST /api/chat` still refer generically to `"Gemini"` even when `LLM_PROVIDER=openai`.
- Evaluate the OpenTelemetry and Starlette test client deprecation warnings during a future dependency update.
- Perform a manual visual browser walkthrough after restarting `python run.py` when Chrome/Edge is available.
- Keep `FINAL_TEST_REPORT.md` and `phase1-gemini-3.8-flash.patch` local (unstaged) unless explicitly approved for submission.

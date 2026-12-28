# AMI-ORS 2.0 handover

## Project

Wipro CPPE capstone customer support application. FastAPI serves a REST API and an HTML, CSS and JavaScript dashboard. The support agent uses Gemini function calling when configured and can fall back to a labelled local simulation.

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

The 28 December 2026 isolated test run passed **221 Python tests** (with 2 dependency deprecation warnings: OpenTelemetry and Starlette `TestClient`) and **16 JavaScript tests**. Gemini behaviour in automated tests was verified with mocked responses and isolated temporary SQLite databases. Live integrations were not invoked during automated testing.

## Reliability safeguards

- Pre-persistence guards prevent ticket creation, routing, or escalation on vague help requests and purely informational policy/FAQ questions, even if the model attempts those tool calls or customer history contains prior unresolved complaints.
- Runtime guardrails block unverified escalation claims and ensure customer-history references match distinct retrieved prior records (excluding the current ticket).
- Deterministic local fallback handles actionable billing/refund/support/complaint requests and grounded informational KB questions during recoverable Gemini failures (`timeout`, `503`, `504`, transport errors), while clearly labelling fallback responses and keeping mock notifications honest.
- Ticket creation and submission replays are idempotent via `request_id`.

## Remaining work

- Perform a final manual walkthrough after restarting `python run.py` (see the checklist in the final report).
- Evaluate the OpenTelemetry and Starlette test client deprecation warnings during a future dependency update.
- Keep `FINAL_TEST_REPORT.md` local (unstaged) unless explicitly approved for submission.

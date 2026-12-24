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

The 24 December 2026 local run passed 44 Python tests with two dependency deprecation warnings and 7 JavaScript tests. Gemini behaviour was tested with mocked responses. Chrome exited before returning a blank page. Edge passed the isolated search smoke test and a temporary dashboard walkthrough covering chat, ticket creation, search, New Chat and a narrow layout. Live integrations were not verified.

## Remaining work

- Perform a manual visual walkthrough if desired. The automated Edge check used a temporary database and mock integrations.
- Evaluate the OpenTelemetry and Starlette test client deprecation warnings during a dependency update.
- Verify live integrations separately with authorization and test resources.
- Review the proposed documentation changes before committing. Keep the historical final test report local unless explicitly approved for submission.

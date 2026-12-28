# AMI-ORS 2.0

Wipro CPPE capstone project for an autonomous, multi-intent customer support assistant. The application combines a conversational agent, knowledge retrieval, persistent enquiries and a dashboard for reviewing activity.

## Objectives

- Classify sales, support, billing, complaint and multi-intent enquiries.
- Answer knowledge questions using available documents and record actionable requests.
- Route enquiries, retain customer history and support human review.
- Make agent tool execution and stored tickets visible in the dashboard.

## Architecture and stack

The browser dashboard uses HTML, CSS and JavaScript. FastAPI serves the dashboard and REST endpoints. Pydantic validates requests and tool inputs. The support agent in `app/agent/` selects tools through the Google Gemini SDK or runs an explicitly labelled offline simulation.

Services in `app/services/` handle classification, document ingestion, retrieval, routing and notifications. SQLite is the primary store for enquiries, conversation messages, tool traces, escalations and email logs. Local PDF and text documents live in `data/knowledge_base/`. Pinecone and Google Sheets are optional integrations.

## Main features

- Live AI Agent with five editable sample enquiries, customer details and New Chat.
- Session-based conversation history and an execution timeline.
- Stored Enquiries with partial, case-insensitive search, category filtering and trace viewing.
- Human review queue with status updates and reviewer notes.
- Knowledge document upload and optional Google Drive import.
- Offline simulation and mock email mode for demonstrations.

## Installation

From PowerShell in the project directory, use the existing environment if available.

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

For a fresh checkout, create the environment first with `python -m venv .venv`. Copy `.env.example` to `.env` only if you do not already have a local configuration. Edit the local configuration privately.

For an offline demonstration, set `OFFLINE_MOCK_MODE=True`, `EMAIL_MODE=mock` and `SQLITE_DB_PATH=data/storage/demo.sqlite3` in the local configuration. Leave optional external integrations unconfigured for the demo. Offline agent simulation can still use configured retrieval integrations.

## Run locally

```powershell
python run.py
```

Open http://127.0.0.1:8000. The API documentation is available at http://127.0.0.1:8000/docs.

## Integrations

| Integration | Configuration |
| --- | --- |
| Gemini | Configure `GEMINI_API_KEY` and `GEMINI_MODEL` locally for live agent use. Set `OFFLINE_MOCK_MODE=True` for simulation. |
| Pinecone | Optional. Configure `PINECONE_API_KEY` and `PINECONE_INDEX_NAME` for vector retrieval. Local document retrieval is also available. |
| SQLite | `SQLITE_DB_PATH` defaults to `data/storage/ami_ors.db`. Existing records persist across sessions. |
| Email and Sheets | `EMAIL_MODE=mock` keeps notifications simulated. Google Sheets synchronization is optional and requires local configuration. |

Use a separate database and test integration resources for demonstrations that create tickets or ingest documents. Live Gemini requires local model and API configuration. Pinecone is optional, and local retrieval also includes built-in knowledge entries. The standalone `pricing_and_plans.txt` and `troubleshooting_guide.txt` files are optional because their example content is embedded in the retrieval service.

## Testing

The following PowerShell commands run the Python suite with a temporary database and mocked external integrations. Run them in a separate PowerShell session so the test settings do not affect the application session.

```powershell
.\.venv\Scripts\python.exe tests/run_isolated.py
```

The latest isolated run (28 December 2026) passed **221 Python tests** (2 existing dependency deprecation warnings) and **16 JavaScript tests**.

The pytest fixtures create a separate database and upload directory for each test. JavaScript regression tests use Node.js.

```powershell
node --test tests/enquiry_search.test.cjs tests/chat_experience.test.cjs
```

## Gemini Live vs. local fallback & known limitations

- **Gemini Live** (`OFFLINE_MOCK_MODE=False` with `GEMINI_API_KEY`): uses `google-genai` function calling with bounded timeouts, pre-persistence guards for vague and purely informational questions, and runtime guardrails blocking unverified escalations or unsupported customer-history claims.
- **Local fallback**: when Gemini experiences a recoverable failure (timeout, HTTP `503`/`504`, transport error) before a ticket is saved, deterministic policy logic returns grounded KB answers without creating tickets for informational questions, asks for clarification on clearly vague help requests, or logs/routes actionable enquiries with clearly labelled `Local fallback` status and simulated mock notifications.
- **Mock email mode** (`EMAIL_MODE=mock`): simulates department notifications locally in SQLite and never claims real external emails were sent.
- **Known limitations**: automated tests mock Gemini and use isolated temporary SQLite databases (no paid live API calls). Two dependency deprecation warnings (OpenTelemetry and Starlette `TestClient`) remain upstream.

An optional browser smoke test uses Chrome or Edge and a temporary database.

```powershell
.\.venv\Scripts\python.exe tests/browser_search_smoke.py
```

Set `CHROME_PATH` to the browser executable if it is not in a standard location.

On this Windows setup, Chrome exited before loading a blank page. Edge completed the isolated search smoke test. To select Edge explicitly in PowerShell, set `$env:CHROME_PATH` to the Edge executable before running the command.

## Demo workflow

1. Configure the isolated demo database and offline settings above, then start the application and open the dashboard.
2. Send an ordinary support enquiry using the demo customer details. Review the ticket and execution timeline.
3. Select **Multi-Intent**, edit the sample and send it. Review the primary and secondary categories.
4. Ask a knowledge question such as “What is your refund policy?” and inspect the sources and reply.
5. Send a follow-up, then select **New Chat** to start a fresh session. Existing tickets remain available.
6. Open **Stored Enquiries**, search by ticket ID, name, email or message, and combine the search with a category. Clear the search to restore the category's records.
7. Review an escalated enquiry if one was created. Point out the offline simulation label and mock notification status.

See [CODEX_HANDOVER.md](CODEX_HANDOVER.md) and [docs/ARCHITECTURE_AND_WORKFLOW.md](docs/ARCHITECTURE_AND_WORKFLOW.md) for further details.

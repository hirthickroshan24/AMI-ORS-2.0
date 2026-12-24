# AMI-ORS 2.0 handover

## Project overview

AMI-ORS is a Wipro CPPE customer support capstone. The FastAPI application serves a browser dashboard and REST endpoints. The support agent handles customer messages, retrieves knowledge, records actionable enquiries, routes work, and can queue human review.

## Architecture

| Component | Location | Responsibility |
| --- | --- | --- |
| Web application | `app/main.py` | FastAPI routes, dashboard template and static files |
| Dashboard | `app/templates/index.html`, `app/static/` | Live agent, escalation queue, stored enquiries, knowledge base and settings |
| Agent | `app/agent/support_agent.py`, `app/agent/tools.py` | Gemini tool loop, offline simulation, tool execution and response traces |
| Services | `app/services/` | Classification, field transformation, retrieval, ingestion, routing, notifications and optional integrations |
| Persistence | `app/database.py` | SQLite enquiries, conversation messages, agent traces, escalations and email logs |
| Configuration | `app/config.py` | Environment-backed settings and project-relative paths |
| Tests | `tests/` | Pytest API and pipeline tests, JavaScript regression tests and optional browser smoke test |

SQLite is the primary enquiry store. The sheets service can optionally sync records to Google Sheets. Knowledge retrieval uses local documents and optionally Pinecone. The agent can use Gemini or offline mock simulation. Email defaults to mock mode unless configured otherwise.

## Existing features

- Customer chat with category, priority and escalation handling.
- Agent tool traces and stored trace viewing.
- Persistent enquiry ledger and status updates.
- Human review queue with acknowledgement and resolution.
- Knowledge document upload and optional Google Drive import.
- Optional Gemini, Pinecone, Google Sheets and SMTP integrations.

These features were present in the inherited working tree. Live integrations were not exercised during this handover.

## Search fix

The inherited working tree already contained an initial search implementation. The dashboard sends search and category together to `GET /api/enquiries`, which passes them through the sheets service to SQLite. The database now uses Unicode case folding and literal substring matching across ticket ID, customer name, email and raw message. Category and status filters are combined with the search.

The dashboard ignores outdated responses, debounces typing, restores the current category's records when search is cleared, and displays “No matching enquiries found.” for an empty filtered result. It fetches successive pages of up to 500 records so clearing also restores records beyond the previous default limit. The API retains its default limit of 100 for other callers. Offset pagination can shift if records are added during a fetch.

## Setup

From PowerShell in the project folder, use the existing environment if available.

```powershell
.\.venv\Scripts\Activate.ps1
python run.py
```

Open http://127.0.0.1:8000. For a fresh environment, create it with `python -m venv .venv` and install dependencies with `python -m pip install -r requirements.txt`. Only copy `.env.example` to `.env` if no configuration file exists. Configure credentials privately. Set `OFFLINE_MOCK_MODE=True` and `EMAIL_MODE=mock` for an offline demonstration. Keep the existing SQLite file and configuration backed up according to your local practices.

## Verification

The full pytest suite was run using the existing virtual environment with a temporary SQLite path, mock settings and the dotenv loader disabled at startup. Result on 24 December 2026 was **37 passed, 2 deprecation warnings**. The warnings concern OpenTelemetry logs and the Starlette HTTP test client.

The JavaScript tests passed **4 of 4** with Node.js.

```powershell
node --test tests/enquiry_search.test.cjs
```

An optional isolated browser smoke test is available below. Chrome failed to start its crash server in the current environment and Edge timed out, so real-browser verification remains pending.

```powershell
.\.venv\Scripts\python.exe tests/browser_search_smoke.py
# Optionally set CHROME_PATH to a Chrome or Edge executable first.
```

For an isolated full pytest run, the following PowerShell command assigns a temporary database before application imports and disables dotenv overrides. The test fixtures also use per-test databases and mock integrations.

```powershell
$env:SQLITE_DB_PATH = Join-Path ([System.IO.Path]::GetTempPath()) ("ami-pytest-" + [guid]::NewGuid().ToString() + ".db")
$env:OFFLINE_MOCK_MODE = "True"
$env:EMAIL_MODE = "mock"
$env:PINECONE_API_KEY = ""
$env:GEMINI_API_KEY = ""
$env:GOOGLE_SHEET_ID = ""
$env:GOOGLE_DRIVE_FOLDER_ID = ""
.\.venv\Scripts\python.exe -c "import dotenv; dotenv.load_dotenv=lambda *a, **k: False; import pytest; raise SystemExit(pytest.main(['-q']))"
```

Run this in a separate PowerShell session to keep test environment variables out of the application session.

## Pending work

- Verify search, category selection and clearing in a normal browser when browser startup is available.
- Review the inherited uncommitted changes before any future commit.
- Evaluate the two dependency deprecation warnings during a planned dependency update.
- Verify live integrations separately only when authorized and with appropriate test resources.

No commit or push was made. The search work did not modify existing SQLite records or the live Pinecone index.

# AMI-ORS 2.0

Wipro CPPE capstone project for an autonomous, multi-intent customer support assistant. The application combines a conversational agent, knowledge retrieval, persistent enquiries and a dashboard for reviewing activity.

## Objectives

- Classify sales, support, billing, complaint and multi-intent enquiries.
- Answer knowledge questions using available documents and record actionable requests.
- Route enquiries, retain customer history and support human review.
- Make agent tool execution and stored tickets visible in the dashboard.

## Architecture and stack

The browser dashboard uses HTML, CSS and JavaScript. FastAPI serves the dashboard and REST endpoints. Pydantic validates requests and tool inputs. The support agent in `app/agent/` runs dynamic tool calling through the Google Gemini SDK by default (with an optional OpenAI Responses API provider for the tool-calling loop), or runs an explicitly labelled offline simulation when `OFFLINE_MOCK_MODE=True`.

Services in `app/services/` handle classification, document ingestion, retrieval, routing and notifications. Knowledge-base search, embeddings and classification always use Gemini regardless of `LLM_PROVIDER`. SQLite is the primary store for enquiries, conversation messages, tool traces, escalations and email logs. Local PDF and text documents live in `data/knowledge_base/`. Pinecone and Google Sheets are optional integrations.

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
| Gemini (Primary) | Configure `GEMINI_API_KEY` and `GEMINI_MODEL` locally (default `gemini-3.8-flash`; `EMBEDDING_MODEL` defaults to `gemini-embedding-001`). Set `OFFLINE_MOCK_MODE=True` for simulation. |
| OpenAI (Optional) | Set `LLM_PROVIDER=openai` with `OPENAI_API_KEY` and `OPENAI_MODEL` (default `gpt-6.1-terra`, `OPENAI_TIMEOUT_SECONDS=20`). Replaces only the agent tool-calling loop via the Responses API (`store=False`, `max_retries=0`); RAG/embeddings/classification remain on Gemini. |
| Automatic Provider Fallback (Optional) | `AI_FALLBACK_ENABLED` (default `False`). Opt-in cross-provider switching between Gemini and OpenAI under strict pre-persistence conditions; see below. |
| Pinecone | Optional. Configure `PINECONE_API_KEY` and `PINECONE_INDEX_NAME` for vector retrieval. Local document retrieval is also available. |
| SQLite | `SQLITE_DB_PATH` defaults to `data/storage/ami_ors.db`. Existing records persist across sessions. |
| Email and Sheets | `EMAIL_MODE=mock` keeps notifications simulated. Google Sheets synchronization is optional and requires local configuration. |

Use a separate database and test integration resources for demonstrations that create tickets or ingest documents. Live Gemini requires local model and API configuration. Pinecone is optional, and local retrieval also includes built-in knowledge entries. The standalone `pricing_and_plans.txt` and `troubleshooting_guide.txt` files are optional because their example content is embedded in the retrieval service.

## Testing

The following PowerShell commands run the Python suite with a temporary database and mocked external integrations. Run them in a separate PowerShell session so the test settings do not affect the application session.

```powershell
.\.venv\Scripts\python.exe tests/run_isolated.py
```

The latest isolated verification run (30 December 2026) passed **274 Python tests** (2 existing dependency deprecation warnings) and **16 JavaScript tests** (**290 passed, 0 failed**). Earlier results (e.g., 221 Python / 16 JS on 28 December 2026) are preserved as historical snapshots in [docs/TEST_REPORT.md](docs/TEST_REPORT.md).

The pytest fixtures create a separate database and upload directory for each test. JavaScript regression tests use Node.js.

```powershell
node --test tests/enquiry_search.test.cjs tests/chat_experience.test.cjs
```

## Live providers, fallback modes & verification status

- **Gemini Live (default provider, `LLM_PROVIDER=gemini`, `GEMINI_MODEL=gemini-3.8-flash`)**: uses `google-genai` function calling with bounded timeouts (`GEMINI_TIMEOUT_SECONDS=20`, `AGENT_MAX_SECONDS=45`), pre-persistence guards for vague and purely informational questions, and runtime guardrails blocking unverified escalations or unsupported customer-history claims. Deprecated Gemini 3.x sampling parameters (`temperature`) are omitted from generation requests.
- **OpenAI Live (optional provider, `LLM_PROVIDER=openai`, `OPENAI_MODEL=gpt-6.1-terra`)**: uses the OpenAI Responses API (`openai>=1.60.0,<2.0.0`, `store=False`, `max_retries=0`) for the agent's 5-tool calling loop only. Knowledge-base search, embeddings, and classification always remain on Gemini, and the specialized billing-workflow shortcut (`_run_billing_workflow`) is Gemini-only.
- **Optional automatic cross-provider fallback (`AI_FALLBACK_ENABLED`, default `False`)**: distinct from local rule-based fallback. When enabled, `SupportAgent._run_with_fallback()` switches at most once (`gemini` ↔ `openai`) only if:
  1. the failure classifies as `timeout` (`AgentServiceError(timed_out=True)`, `TimeoutError`, `httpx.TimeoutException`, `APITimeoutError`, or HTTP `408`), `rate_limit` (`kind="quota"`, `RateLimitError`, or HTTP `429`), `unavailable` (`kind="service_unavailable"`, `InternalServerError`, or HTTP `500`/`502`/`503`/`504`), or `connection` (`kind="connection"`, `APIConnectionError`, or `httpx.TransportError`);
  2. the secondary provider has credentials configured;
  3. no ticket or action has been persisted for the request (fails closed on SQLite error); and
  4. at least `5.0` seconds remain before the request deadline.
  Auth errors (`401`/`403`, `AuthenticationError`, `PermissionDeniedError`), invalid-request errors (`400`/`404`/`422`, `BadRequestError`, `NotFoundError`, `UnprocessableEntityError`), and other errors never switch providers.
- **Local rule-based fallback & saved-action recovery**: separate from cross-provider fallback and active even when `AI_FALLBACK_ENABLED=False`. After verifying no ticket was saved, vague help requests return a local clarification on `timeout`, `service_unavailable`, `connection`, `empty_response`, or `step_limit`; actionable or informational requests use deterministic local policy logic (`_run_local_fallback`) on `timeout`, `quota`, `service_unavailable`, or `connection` with SQLite-only writes and simulated mock notifications. If a ticket or action was already saved, `_recover_completed_actions()` returns a `local_action_confirmation` without rerunning tools or switching providers.
- **Offline Mock Simulation (`OFFLINE_MOCK_MODE=True`)**: runs deterministic simulation explicitly labelled as mock. When `OFFLINE_MOCK_MODE=False` and live credentials are missing, `/api/chat` returns HTTP `503` instead of silently mocking.
- **Mock email mode (`EMAIL_MODE=mock`)**: simulates department notifications locally in SQLite and never claims real external emails were sent.
- **Live verification status**:
  - **Live Gemini — Verified (31 December 2026):** `ENQ-20261231-0E4127DDC476` completed in `gemini_agent` mode (`is_mock: False`, `provider_used: "gemini"`, `fallback_used: False`) with all **6 agent trace steps** succeeding (`lookup_customer_history`, `search_knowledge_base`, `create_or_update_ticket`, `route_to_department`, `escalate_to_human`, `policy_guardrail_check`). Earlier live attempts on 30 December 2026 triggered `local_fallback` / `local_action_confirmation` warnings (`ENQ-20261230-B18AAF8C938C`, `ENQ-20261230-335A1C7898BF`) without saved server diagnostic logs; their original failure cause remains unconfirmed.
  - **Live OpenAI & automatic cross-provider fallback — Unverified:** covered only by isolated mocked tests (`tests/test_openai_provider.py`, `tests/test_provider_fallback.py`); no live OpenAI or live fallback run has been executed.
- **Known limitations**: automated tests mock both providers and use isolated temporary SQLite databases (no paid live API calls). Two dependency deprecation warnings (OpenTelemetry and Starlette `TestClient`) remain upstream.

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

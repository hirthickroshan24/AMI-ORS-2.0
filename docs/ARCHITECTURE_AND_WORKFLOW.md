# Architecture and workflow — AMI-ORS 2.0

## Provider selection and optional cross-provider fallback

Google Gemini is the primary configured provider (`LLM_PROVIDER=gemini`, default `GEMINI_MODEL=gemini-3.8-flash`). An optional OpenAI Responses API provider (`LLM_PROVIDER=openai`, default `OPENAI_MODEL=gpt-6.1-terra`, `OPENAI_TIMEOUT_SECONDS=20`, `store=False`, `max_retries=0`) can replace **only** the agent's 5-tool calling loop. Knowledge-base retrieval, embeddings (`gemini-embedding-001`) and classification always remain on Gemini regardless of `LLM_PROVIDER`. The specialized billing-workflow shortcut (`_run_billing_workflow`) is Gemini-only; OpenAI processes those messages through its general tool-calling loop.

Cross-provider automatic fallback (`SupportAgent._run_with_fallback`) is **distinct from local rule-based fallback** and is disabled by default (`AI_FALLBACK_ENABLED=False`). When enabled, it switches at most once per request (`gemini` ↔ `openai`) only if **all** of the following hold:

1. `AI_FALLBACK_ENABLED` is `True`.
2. `_classify_provider_failure(exc)` classifies the error into `FALLBACK_ELIGIBLE_REASONS`:
   - `timeout`: `AgentServiceError(timed_out=True)`, `TimeoutError`, `httpx.TimeoutException`, `APITimeoutError`, or HTTP `408`.
   - `rate_limit`: `AgentServiceError(kind="quota")`, `RateLimitError`, or HTTP `429`.
   - `unavailable`: `AgentServiceError(kind="service_unavailable")`, `InternalServerError`, or HTTP `500`, `502`, `503`, `504`.
   - `connection`: `AgentServiceError(kind="connection")`, `APIConnectionError`, or `httpx.TransportError`.
3. The secondary provider has credentials configured (`has_openai_credentials()` or `has_gemini_credentials()`).
4. `_ticket_persisted(ctx)` returns `False` (no `ticket_logged`, no `completed_actions`, and `db_manager.get_enquiry(ctx.enquiry_id)` is `None`; fails closed on `sqlite3.Error`).
5. At least `MIN_FALLBACK_SECONDS` (`5.0` seconds) remain before the request deadline.

Auth errors (`AuthenticationError`, `PermissionDeniedError`, HTTP `401`/`403`), invalid-request errors (`BadRequestError`, `NotFoundError`, `UnprocessableEntityError`, HTTP `400`/`404`/`422`), and all other errors (such as `empty_response`, `step_limit`, or `ticket_action`) **never** trigger cross-provider fallback. When cross-provider fallback runs, it reuses the same `enquiry_id`, appends a `provider_fallback` trace step (`status="warning"`), and records `primary_provider`, `provider_used`, `fallback_used=True` and `fallback_reason` on `ChatResponse`.

Live OpenAI and automatic cross-provider fallback have been validated only with isolated mocked tests (`tests/test_openai_provider.py`, `tests/test_provider_fallback.py`); **live API verification remains unverified**.

## Local rule-based fallback during transient live failures

When cross-provider fallback is disabled or ineligible (or after a fallback attempt also fails), deterministic local fallback handles recoverable failures only after the agent verifies `submission_state == "not_saved"` in SQLite. A saved ticket uses saved-action recovery (`local_action_confirmation`) instead:

- **Vague help requests** (`is_clearly_vague_help_request`): triggered on `timed_out` or `kind in ("service_unavailable", "connection", "empty_response", "step_limit")`; returns a `local_fallback` clarification without creating a ticket.
- **Actionable and informational fallback** (`_run_local_fallback`): triggered on `timed_out` or `kind in ("quota", "service_unavailable", "connection")`.

Note that error-code inspection differs slightly between the two handlers:
- `_classify_provider_failure` (cross-provider fallback) reads `getattr(exc, "code", None) or getattr(exc, "status_code", None)`, maps HTTP `504` to `"unavailable"`, and maps `400`/`404`/`422` to `"invalid_request"`.
- The outer handler in `SupportAgent._run` (local fallback / final error mapping) inspects only `getattr(exc, "code", None)` (not `.status_code`) for non-`AgentServiceError` exceptions, treating `408`/`504` as `timed_out`, `429` as `quota`, `500`/`502`/`503` as `service_unavailable`, non-timeout `httpx.TransportError` as `connection`, `401`/`403` as `access`, and `400`/`404` as `model_request`. (In `_run_openai_agent`, `APITimeoutError`, `RateLimitError`, `APIConnectionError`, and `InternalServerError` are caught and converted into `AgentServiceError`; uncaught OpenAI SDK errors such as `AuthenticationError` or `BadRequestError` fall through with `.code=None` and `.status_code` set, so neither cross-provider nor local fallback runs.)

Configuration, access and unexpected programming errors do not trigger local fallback. Reported historical diagnostic references (`f7eae3354f34`, `4cf9f1de758c`, `f63e74fda3d5`, `a5c4c97c89de`) were absent from available project logs, and earlier unexplained live warnings on 30 December 2026 (`ENQ-20261230-B18AAF8C938C`, `ENQ-20261230-335A1C7898BF`) lack saved server logs, so their original exception stages remain unconfirmed.

The fallback uses conservative policy signals and the existing classifier,
local knowledge search, SQLite ticket tools, routing and review queue. Clear
support and billing issues share one ticket when both apply. Explicit manager
requests enter human review. Informational questions use matching local
knowledge without creating a ticket. Ambiguous requests keep the recoverable
error. More than two detected intents also require clarification because the
ticket model supports one secondary category.

Fallback writes require a submission ID. The existing SQLite claim and replay
mechanism protects retries and concurrent requests. Fallback writes stay in
SQLite, skip Google Sheets and remote retrieval, and record simulated
notifications even if SMTP is configured. The dashboard labels the result
Local fallback or Partial action confirmation. Action summaries use persisted
tickets and review records, and confirmed routing results.

## Timeout recovery and quick enquiries

The dashboard sends a session ID and a submission ID with each chat request.
SQLite claims the submission before the agent runs. Replays of completed IDs
return the recorded response, and concurrent or saved submissions are not run
again. A failed submission can be retried with the same ID only after the server
checks that its ticket was not saved. Reusing an ID with different content is
rejected.

The live agent bounds model calls and its tool loop by the configured agent
deadline and per-call timeout. On a transient service failure or deadline, it
checks the saved ticket and reports only verified actions. Routing must match the
saved record and recorded tool result. Human review is checked in the escalation
table. Partial routing or notification results are labelled as partial, and
simulated notifications are identified as such. Recovery does not rerun tools.
Retrieved citations remain available in the confirmation.

Before persistence, a recoverable response includes the diagnostic reference
and the verified submission state. If the database cannot confirm the state,
the dashboard offers a link to Stored Enquiries and retains the submission ID.
The browser restores the draft and controls after failure. Its timeout allows
additional time beyond the configured agent deadline for recovery. Blocking I/O
can still outlast a deadline, so a browser timeout leaves status unknown.

The five visible quick enquiries submit once through the normal chat form.
There is no suggestion popup. Buttons are disabled during a request, repeated
clicks are ignored, and New Chat resets the browser session. Failed submission
IDs are retained for retries within that chat. Reloading the page or starting a
new chat does not retain those browser IDs, so check Stored Enquiries first if a
previous submission has an unknown status.

The historical reference `f7eae3354f34` was not found in the available local
log files. A read-only exact-message query found no matching saved enquiry.
The original exception and stage remain unconfirmed. The deadline gap fixed
here was reproduced with isolated tests, including expiry immediately after a
ticket write.

## System architecture

```mermaid
flowchart TB
    Browser["HTML / CSS / JavaScript dashboard"] --> API["FastAPI routes"]
    API --> Agent["SupportAgent"]
    Agent <--> Gemini["Gemini SDK (default, gemini-3.8-flash)"]
    Agent <-.-> OpenAI["Optional OpenAI Responses API (gpt-6.1-terra)"]
    Agent -.-> Mock["Offline simulation / local fallback"]
    Agent <--> Tools["Validated agent tools"]
    Tools --> Retrieval["Knowledge retrieval"]
    Retrieval --> Local["Local documents and built-in knowledge"]
    Retrieval -.-> Pinecone["Optional Pinecone index"]
    Tools --> DB["SQLite"]
    Tools -.-> Sheets["Optional Google Sheets sync"]
    Tools --> Notify["Notification service"]
    Notify --> Email["Mock log or configured SMTP"]
    API --> DB
```

FastAPI serves the dashboard and API. SQLite stores enquiries, conversation messages, tool traces, escalations and email logs. The retrieval service searches local documents and built-in knowledge, and can query Pinecone when configured. Google Sheets synchronization and SMTP delivery are optional.

## Chat and ticket flow

```mermaid
sequenceDiagram
    participant UI as Dashboard
    participant API as FastAPI
    participant Agent as SupportAgent
    participant Model as Gemini / optional OpenAI / offline simulation
    participant Tools as Agent tools
    participant DB as SQLite
    UI->>API: POST /api/chat with session ID and customer details
    API->>Agent: Run request
    Agent->>DB: Read session history
    Agent->>Model: Select tools or simulate locally
    loop As needed, within configured step limit
        Agent->>Tools: Execute validated tool call
        Tools-->>Agent: Tool result
    end
    Agent->>Agent: Apply response guardrails
    Agent->>DB: Save conversation and traces
    Agent-->>API: Reply and execution details
    API-->>UI: Display reply and timeline
```

The live agent can look up customer history, search knowledge, create a ticket, route departments and request human review. Knowledge-only questions can be answered without a ticket. If a recoverable Gemini failure occurs after persistence, the agent returns a labelled local confirmation of saved actions without repeating them. Before persistence, a recoverable error is returned. Mock email records a simulated notification.

## Dashboard and persistence

Stored Enquiries calls `GET /api/enquiries` with optional search, category, status, limit and offset. Search matches partial ticket IDs, names, emails and messages without case sensitivity. Clearing the search restores the current category's results. The dashboard fetches successive pages.

New Chat creates a new session ID and clears the visible conversation and timeline. Existing tickets and prior session records remain in SQLite. A request already submitted can finish after New Chat; its response is ignored by the new view.

The chat and execution timeline share a responsive grid. At narrower widths the panels stack vertically.

## Classification and review

```mermaid
flowchart TD
    Message["Customer message"] --> Triage["Agent or offline classifier"]
    Triage --> Intent["Primary and optional secondary intent"]
    Intent --> Decision{"Actionable enquiry?"}
    Decision -->|No| Answer["Answer from available knowledge or ask for clarification"]
    Decision -->|Yes| Ticket["Create or update local ticket"]
    Ticket --> Route["Route to relevant departments"]
    Route --> Review{"Human review required?"}
    Review -->|Yes| Queue["SQLite escalation queue"]
    Review -->|No| Reply["Respond with recorded actions"]
    Queue --> Reply
```

The classifier applies policy precedence and can identify secondary intent. The offline classifier also handles factual support and billing combinations. The escalation dashboard supports acknowledgement, resolution and reviewer notes.


## Reliability and submission recovery

The normal live path uses bounded Gemini calls (or optional OpenAI Responses API calls when `LLM_PROVIDER=openai`) with one SDK attempt per call (`attempts=1` for Gemini; `max_retries=0` for OpenAI). The
agent executes validated tools locally and uses the submission ID and payload
fingerprint to claim a request in SQLite. A completed submission replays its
stored response. A failed submission with a saved ticket cannot rerun its actions.

On a recoverable provider error, timeout or step limit after persistence, the
agent reads the saved enquiry and checks completed routing and the escalation
record. It returns a labelled local action confirmation with the ticket,
classification, priority and confirmed actions. Unconfirmed routing or review
is reported as such. Mock notifications are identified as simulated. Recovery
does not resend notifications or create another ticket. If no ticket exists,
the agent can use the local fallback described above or return a recoverable
error. Local action failures can also produce
a partial confirmation when a ticket is already saved.

The response retains knowledge sources retrieved in the current run. The
confirmation does not provide a newly generated answer or promise an action
that was not recorded. A partial result requires manual review. A new
submission ID represents a new request, so check Stored Enquiries before
resubmitting. Existing records and the live integrations are unchanged.

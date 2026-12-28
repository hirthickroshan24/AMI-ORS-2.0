# Architecture and workflow — AMI-ORS 2.0

## Local fallback during transient live failures

Gemini remains the primary path when configured. A timeout, deadline, connection
failure or HTTP 429, 500, 502, 503 or 504 can trigger local fallback after the
agent verifies that no ticket was saved. A saved ticket uses action recovery
instead. Configuration, access and unexpected programming errors do not trigger
fallback. The reported diagnostic references were absent from available project
logs, so their original exception stages remain unconfirmed.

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
    Agent <--> Gemini["Gemini SDK, when configured"]
    Agent -.-> Mock["Offline simulation / fallback"]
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
    participant Model as Gemini or offline simulation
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

The normal live path uses bounded Gemini calls with one SDK attempt per call. The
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

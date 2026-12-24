# Architecture and workflow — AMI-ORS 2.0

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

The live agent can look up customer history, search knowledge, create a ticket, route departments and request human review. Knowledge-only questions can be answered without a ticket. If live execution fails, the agent can fall back to the labelled simulation, reusing the current run state. Mock email records a simulated notification.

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

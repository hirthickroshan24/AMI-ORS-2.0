# Architecture & Workflow Diagrams — AMI-ORS 2.0

## 1. System Architecture

```mermaid
flowchart TB
    User["Customer / Evaluator Browser"]
    UI["Dashboard UI (index.html + app.js)"]
    API["FastAPI Backend (app/main.py)"]

    subgraph AgentLayer["Autonomous Agent Layer (app/agent/)"]
        Agent["SupportAgent (ReAct Loop, Max 6 Steps)"]
        Guard["Policy Guardrails (Sections 14 & 18)"]
        Toolbox["AgentToolbox (Pydantic Validation)"]
    end

    subgraph LLM["AI & Retrieval"]
        Gemini["Google Gemini (google-genai SDK)"]
        Mock["Offline Mock Simulation (Explicitly Labeled)"]
        KB["Hybrid RAG (Pinecone + Local PDF/TXT)"]
    end

    subgraph Persistence["Storage & Notifications"]
        SQLite["SQLite Database (ami_ors.db)"]
        Sheets["Google Sheets v4 (Optional)"]
        Email["Notification Service (Mock Default / SMTP)"]
    end

    User --> UI
    UI -->|REST JSON| API
    API --> Agent
    Agent <--> Gemini
    Agent -.->|Fallback| Mock
    Agent <--> Toolbox
    Agent --> Guard
    Toolbox --> KB
    Toolbox --> SQLite
    Toolbox --> Sheets
    Toolbox --> Email
```

## 2. Dynamic Agent Execution Sequence

```mermaid
sequenceDiagram
    participant C as Customer UI
    participant F as FastAPI (/api/chat)
    participant A as SupportAgent
    participant G as Gemini (google-genai)
    participant T as Validated Tools
    participant DB as SQLite DB

    C->>F: POST /api/chat (message, user_email)
    F->>A: support_agent.run(request)
    A->>G: Send prompt + 5 FunctionDeclarations
    loop Max 6 Steps
        G-->>A: function_call (e.g. lookup_customer_history)
        A->>T: Validate args (Pydantic) & execute tool
        T->>DB: Query prior tickets / KB / log ticket
        T-->>A: Sanitized tool output
        A->>G: Send function_response
    end
    G-->>A: Grounded final reply
    A->>A: Apply Policy Guardrails (No unauthorized promises)
    A->>DB: Save conversation turns & agent_traces
    A-->>F: ChatResponse (reply, agent_steps, pipeline_trace)
    F-->>C: Render reply + Agent Tool Execution Timeline
```

## 3. Policy Classification Precedence (`Customer_Inquiry_Policy_v1.0.pdf`)

```mermaid
flowchart TD
    Msg["Incoming Customer Message"] --> Q1{"Primary intent is dissatisfaction, damaged item, or escalation?"}
    Q1 -->|Yes| C1["Complaint (Precedence 1)"]
    Q1 -->|No| Q2{"Payment, invoice, charge, or refund?"}
    Q2 -->|Yes| C2["Billing (Precedence 2)"]
    Q2 -->|No| Q3{"Pricing, demo, quote, or enterprise purchase?"}
    Q3 -->|Yes| C3["Sales (Precedence 3)"]
    Q3 -->|No| Q4{"Bug, login error, or technical help?"}
    Q4 -->|Yes| C4["Support (Precedence 4)"]
    Q4 -->|No| C5["Other (Precedence 5)"]

    C1 --> Multi["Detect Secondary Intent & Check Repeat History"]
    C2 --> Multi
    Multi --> Esc{"Legal threat, manager request, repeat complaint, or low confidence?"}
    Esc -->|Yes| HITL["Escalate to Human Review Queue"]
    Esc -->|No| Auto["Route to Department(s) & Respond"]
```

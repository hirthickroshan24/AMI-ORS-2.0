# Local fallback validation

The complete isolated Python suite passed **145 tests** with **2 dependency
deprecation warnings**. The JavaScript suite passed **16 tests**.
`git diff --check` passed. Edge smoke checks passed in offline mock, simulated
timeout fallback, and simulated live complaint modes, using temporary SQLite.
The fallback run checked the five quick enquiries and restart persistence.
No paid Gemini requests or external deliveries were made.

The tests cover 429, 503, 504, connection/read timeouts, deadlines, saved-action
recovery, support, billing, manager complaints, sales knowledge citations,
multi-intent routing, ambiguous requests, concurrent submissions, replay,
notification failures and accurate UI labels. The SDK transport is mocked.
An initial complaint browser run exposed that the short manager prompt was not
recognized by the live manager workflow. The workflow now recognizes an explicit
manager request and records routing and review before confirming it. The rerun
passed.

References `4cf9f1de758c`, `f63e74fda3d5` and `a5c4c97c89de` were absent
from available project log files. Read-only database inspection cannot establish
which historical failure occurred at which stage. The original live exceptions
remain unconfirmed. Genuine Gemini latency was not tested.

Commands from the project directory

    .\.venv\Scripts\python.exe tests/run_isolated.py
    node --test tests/*.test.cjs
    .\.venv\Scripts\python.exe tests/browser_search_smoke.py --fallback
    .\.venv\Scripts\python.exe tests/browser_search_smoke.py --complaint
    git diff --check

## Previous reliability validation

### Timeout and quick-enquiry changes

The complete isolated Python suite passed **119 tests** with **2 dependency
deprecation warnings**. The JavaScript suite passed **15 tests**. The Edge
headless dashboard smoke test passed using temporary SQLite and offline mock
integrations. It exercised the five quick enquiries, repeated clicks, New Chat,
search, traces, the escalation count, a narrow layout and restart persistence
of 8 enquiries and 2 escalations. Edge initially failed to start inside the
sandbox because its crash process could not launch. The local smoke test passed
when run outside that sandbox. No paid Gemini request was made.

New tests cover pre-save 429, 503, 504 and connection/read timeouts, elapsed
deadlines, retrieval errors, empty model responses, partial and completed actions, unknown database
status, same-ID retry and replay. The SDK transport and model responses in these
tests are mocked. Existing tests also cover multi-intent routing, notification
outcomes, escalation and duplicate prevention.

The reported reference `f7eae3354f34` was not found in available local logs.
The exact reported message had no matching enquiry in the original database
when queried read-only. Its historical failure stage remains unknown. A separate
deadline exit after a ticket write was reproduced and now reconciles saved
actions without repeating them. Live Gemini latency and delivery remain untested.

Commands from the project directory

    .\.venv\Scripts\python.exe tests/run_isolated.py
    node --test tests/*.test.cjs
    .\.venv\Scripts\python.exe tests/browser_search_smoke.py
    git diff --check

Earlier validation results follow.

### Earlier reliability run

The isolated Python suite passed 104 tests with two dependency deprecation
warnings. The JavaScript suite passed 13 tests. Git diff formatting passed.
No paid Gemini calls or live integrations were used in these tests.

Commands from the project directory

    .\.venv\Scripts\python.exe tests/run_isolated.py
    node --test tests/*.test.cjs
    git diff --check

The mocked SDK HTTP transport covers 504, 503 and 429 before and after
persistence, successful generation, incomplete routing, failed notification,
recorded and failed human review, multiple intents, citation retention,
repeated tool calls and submission replay. The frontend test checks the local
confirmation label and restored controls. Tests use isolated SQLite storage.

The reported 537ce2f264b7 log sequence establishes a 504 after persistence
and routing. Its ticket is present with Technical Support routing in the
original database, inspected read-only. The original diagnostic log files
were not available locally. The support ticket referenced in the request
was saved without confirmed routing. Other reported failures cannot be
assigned the same cause without their diagnostic logs.

Live Gemini latency, real delivery and external integrations remain unverified.
The historical results below describe earlier runs.

# Test report ? current verification

On 24 December 2026, the isolated Python suite passed 44 tests with two dependency deprecation warnings. The JavaScript regression suite passed 7 tests. These suites were run in the preceding session and no application code changed afterward. Live integrations were not exercised.

Chrome exited with code 2147483651 before returning even a blank page. The underlying Windows cause was not established. Edge returned a page and passed the existing isolated search smoke test. An additional temporary Edge walkthrough exercised dashboard loading, normal and multi-intent chat, a knowledge question, follow-up, New Chat, ticket listing, search and the narrow layout. It used a temporary SQLite database and mock integrations.

Run `.\.venv\Scripts\python.exe tests/run_isolated.py` and `node --test tests/enquiry_search.test.cjs tests/chat_experience.test.cjs` from the project directory. The earlier report below records historical results and source names, including names used by built-in knowledge entries.

---

# Automated Test Report — AMI-ORS 2.0

**Execution Date:** 2026-12-24  
**Command Executed:** `.\.venv\Scripts\python.exe -m pytest -v`  
**Environment:** Windows, Python 3.10.8 (`.venv`), `pytest-9.2.0`  
**Isolation:** Temporary SQLite database & temporary KB upload folder via `tests/conftest.py`; `OFFLINE_MOCK_MODE=True`, `EMAIL_MODE=mock`.

---

## Summary
- **Total Tests:** 20
- **Passed:** 20
- **Failed:** 0
- **Warnings:** 2 deprecation warnings (`opentelemetry._logs` inside `fastapi/telemetry`, `starlette.testclient` `httpx` notice)
- **Duration:** 3.31s

---

## Test Coverage Breakdown

### API Endpoint & Security Tests (`tests/test_api_endpoints.py`)
1. `test_homepage_and_health` — Verifies `/` (`200 OK`), zero external CDN dependencies (`cdn.tailwindcss.com`, `cdnjs.cloudflare.com`), local CSS/JS/favicon (`200 OK`), and `/api/health` schema.
2. `test_chat_escalation_and_trace_endpoints` — Verifies `/api/chat`, SQLite `/api/enquiries`, persisted `/api/enquiries/{id}/traces`, `/api/escalations`, and `PATCH /api/escalations/{id}` resolution.
3. `test_api_ingest_and_security_validation` — Verifies path traversal prefix stripping (`../../safe_faq.txt` → `safe_faq.txt`) and blocks disallowed extensions (`.exe` → `400`).
4. `test_settings_validation` — Verifies safe `/api/settings` view and rejects unknown env keys (`400`).

### AI Agent, RAG & Guardrail Tests (`tests/test_pipeline.py`)
5. `test_classifier_policy_precedence` — Sales, Support, Billing, and Complaint + Billing precedence.
6. `test_sqlite_persistence_and_escalation_lifecycle` — Ticket persistence, customer history lookup, and escalation resolution.
7. `test_kb_policy_search_and_path_traversal_protection` — Policy document retrieval and filename sanitization.
8. `test_agent_offline_mock_mode_labels_and_repeat_escalation` — Explicit `[OFFLINE MOCK SIMULATION]` labeling, greeting handling, and repeat-complaint escalation.
9. `test_agent_dynamic_gemini_tool_loop_with_mocked_sdk` — Multi-turn mocked `google-genai` function-calling loop invoking all 5 tools.
10. `test_policy_guardrail_blocks_unauthorized_refund_promise` — Blocks unauthorized refund approval language and triggers escalation.
11. `test_email_html_escaping_and_mock_logging` — Escapes HTML/XSS in email bodies and logs in `mock` mode.
12–14. `test_guardrail_removes_misleading_action_claims` (3 parametrized cases) — Removes false email/contact/approval claims in mock mode.
15. `test_search_kb_tool_returns_full_chunk_text_and_filters_irrelevant` — Confirms full `"text"` field is returned in `_tool_search_kb()` and unknown product warranty returns 0 matches.
16. `test_unknown_warranty_does_not_create_ticket` — Verifies unknown product query (`Galactic Toaster 9000`) returns no citations and creates no ticket.
17. `test_login_troubleshooting_retrieves_full_steps_and_no_unrelated_docs` — Verifies login query retrieves only `troubleshooting_guide.txt` with full recovery steps.
18. `test_combined_support_and_billing_classification_consistency` — Verifies factual login + double-charge inquiry classifies as `Support` + `Billing` (not `Complaint`), routes consistently, and prints `Verified System Actions:` once.
19. `test_guardrail_deduplicates_verified_system_actions` — Strips model-generated duplicate `Verified System Actions:` blocks.
20. `test_enterprise_faq_consistency_and_conversation_context` — Confirms `pricing_and_plans.txt` and `faq.txt` align and SQLite conversation history persists.

---

## JavaScript Syntax Check
- `node --check app/static/js/app.js` → `JS syntax OK`

## Live RAG Retrieval Check (`ami_rag_test_policy.pdf`)
Executed locally against `kb_tool._local_search()`:
- `"What is the Nimbus Desk Lamp warranty and exclusions?"` → `1. Nimbus Desk Lamp Warranty` (1.0), `2. Warranty Claim Requirements` (0.47), `4. Return Shipping` (0.4)
- `"Nimbus Desk Lamp replacement policy after review"` → `1. Nimbus Desk Lamp Warranty` (0.721), `5. Replacement Policy` (0.671), `3. Claim Processing` (0.429)
- `"How long does Nimbus warranty claim processing take?"` → `3. Claim Processing` (0.617), `1. Nimbus Desk Lamp Warranty` (0.45), `2. Warranty Claim Requirements` (0.45)
- `"What is the warranty for the Galactic Toaster 9000?"` → `[]` (no irrelevant citations)
- `"I cannot log into my account"` → `troubleshooting_guide.txt` (`Login & Account Access Recovery`, 1.0)
- `"What does the Enterprise plan include?"` → `pricing_and_plans.txt` (1.0), `faq.txt` (0.783)

## Known Limitations
- Live Gemini API integration tests are intentionally separated from the offline `pytest` suite so automated tests remain repeatable and cost-free. Run manual live checks against `http://127.0.0.1:8000` when a valid `GEMINI_API_KEY` is configured in local `.env`.
- Browser DevTools automation (`chrome_devtools` MCP) is not active in this environment; visually inspect the dashboard in Chrome/Edge.

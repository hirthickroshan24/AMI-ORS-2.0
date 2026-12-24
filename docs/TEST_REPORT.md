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

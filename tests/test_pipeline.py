from types import SimpleNamespace
import pytest
from app.agent.support_agent import support_agent
from app.agent.tools import AgentRunContext
from app.database import db_manager
from app.models import CategoryEnum, ChatRequest, PriorityEnum
from app.services import classifier_service, fields_transformer, ingestion_service, notification_service
from app.services.rag_service import kb_tool


def test_classifier_policy_precedence():
    sales_res = classifier_service.classify("How much does the enterprise license cost for 50 users?")
    assert sales_res.category == CategoryEnum.SALES

    support_res = classifier_service.classify("How do I fix the database timeout error on port 5432?")
    assert support_res.category == CategoryEnum.SUPPORT

    billing_res = classifier_service.classify("Please resend our tax invoice for last month's payment.")
    assert billing_res.category == CategoryEnum.BILLING

    # Multi-intent: Complaint takes precedence over Billing
    multi_res = classifier_service.classify(
        "The product is damaged and service is unacceptable. I want a refund!"
    )
    assert multi_res.category == CategoryEnum.COMPLAINT
    assert multi_res.secondary_category == CategoryEnum.BILLING.value


def test_sqlite_persistence_and_escalation_lifecycle():
    req = ChatRequest(
        message="Need support with login timeout",
        session_id="sess-sqlite",
        user_name="Alice Tester",
        user_email="alice.tester@example.com",
    )
    cls_res = classifier_service.heuristic_classify(req.message)
    enriched = fields_transformer.transform(req, cls_res)

    db_manager.upsert_enquiry(
        enquiry_id=enriched.enquiry_id,
        session_id=enriched.session_id,
        user_name=enriched.user_name,
        user_email=enriched.user_email,
        raw_message=enriched.raw_message,
        category=enriched.category.value,
        secondary_category=enriched.secondary_category,
        priority=enriched.priority.value,
        sentiment=enriched.sentiment.value,
        confidence=enriched.confidence,
        reasoning=enriched.reasoning,
        subject=enriched.subject,
        created_at=enriched.created_at,
    )

    history = db_manager.lookup_customer_history(user_email="alice.tester@example.com")
    assert len(history) == 1
    assert history[0]["enquiry_id"] == enriched.enquiry_id

    esc = db_manager.create_escalation(
        enquiry_id=enriched.enquiry_id,
        user_name=enriched.user_name,
        user_email=enriched.user_email,
        category=enriched.category.value,
        priority="High",
        reason="Test escalation",
    )
    assert esc["status"] == "Pending Review"

    resolved = db_manager.update_escalation(enriched.enquiry_id, "Resolved", "Verified by QA")
    assert resolved["status"] == "Resolved"
    updated_ticket = db_manager.get_enquiry(enriched.enquiry_id)
    assert updated_ticket["status"] == "Resolved"
    assert updated_ticket["priority"] == "High"


def test_kb_policy_search_and_path_traversal_protection():
    # Policy document in repo data/knowledge_base should be searchable
    results = kb_tool._local_search("complaint escalation human review", top_k=3)
    assert len(results) >= 1
    assert any("Customer_Inquiry_Policy" in r["source"] for r in results)

    # Path traversal sanitization strips directory prefixes and rejects bad extensions
    assert ingestion_service.sanitize_filename("../../secret/notes.txt") == "notes.txt"
    with pytest.raises(ValueError):
        ingestion_service.sanitize_filename("../../app/main.py")


def test_agent_offline_mock_mode_labels_and_repeat_escalation():
    # Pure greeting should NOT spam department routing or create false escalation
    greeting_res = support_agent.run(
        ChatRequest(message="hi", session_id="s-greet", user_name="Bob", user_email="bob@example.com")
    )
    assert greeting_res.is_mock is True
    assert greeting_res.execution_mode == "mock_simulation"
    assert "[OFFLINE MOCK SIMULATION" in greeting_res.reply

    # First complaint from repeat customer
    first = support_agent.run(
        ChatRequest(
            message="My order arrived damaged and I am very disappointed.",
            session_id="s-repeat",
            user_name="Bob",
            user_email="bob.repeat@example.com",
        )
    )
    assert first.category == CategoryEnum.COMPLAINT
    assert first.human_escalation_required is True

    # Second complaint from same email should detect prior unresolved complaint in history tool
    second = support_agent.run(
        ChatRequest(
            message="Still having issues with my damaged product, please help.",
            session_id="s-repeat",
            user_name="Bob",
            user_email="bob.repeat@example.com",
        )
    )
    history_steps = [s for s in second.agent_steps if s.tool_name == "lookup_customer_history"]
    assert len(history_steps) == 1
    assert history_steps[0].tool_output["prior_ticket_count"] >= 1
    assert second.priority in (PriorityEnum.HIGH, PriorityEnum.URGENT)


def test_agent_dynamic_gemini_tool_loop_with_mocked_sdk(monkeypatch):
    """Verifies multi-step dynamic Gemini function-calling loop executes real tools and ends cleanly."""
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-key-for-mocked-client")

    turn_counter = {"count": 0}

    def fake_generate_content(model, contents, config):
        idx = turn_counter["count"]
        turn_counter["count"] += 1

        if idx == 0:
            parts = [
                SimpleNamespace(
                    function_call=SimpleNamespace(
                        name="lookup_customer_history",
                        args={"user_email": "dana@example.com"},
                    ),
                    text=None,
                ),
                SimpleNamespace(
                    function_call=SimpleNamespace(
                        name="search_knowledge_base",
                        args={"query": "damaged product refund policy", "top_k": 2},
                    ),
                    text=None,
                ),
            ]
        elif idx == 1:
            parts = [
                SimpleNamespace(
                    function_call=SimpleNamespace(
                        name="create_or_update_ticket",
                        args={
                            "category": "Complaint",
                            "secondary_category": "Billing",
                            "priority": "High",
                            "sentiment": "Negative",
                            "confidence": 0.96,
                            "summary": "Damaged item and refund request",
                            "reasoning": "Complaint precedence with Billing secondary intent.",
                        },
                    ),
                    text=None,
                ),
                SimpleNamespace(
                    function_call=SimpleNamespace(
                        name="route_to_department",
                        args={
                            "departments": ["Complaint", "Billing"],
                            "summary": "Customer reported damaged item and requested refund.",
                        },
                    ),
                    text=None,
                ),
                SimpleNamespace(
                    function_call=SimpleNamespace(
                        name="escalate_to_human",
                        args={"reason": "Customer requested refund review", "urgency": "High"},
                    ),
                    text=None,
                ),
            ]
        else:
            parts = [
                SimpleNamespace(
                    function_call=None,
                    text="We apologize for the damaged item. Your ticket is logged and routed to Customer Relations and Billing for human review.",
                )
            ]

        return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=parts))])

    fake_client = SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate_content))
    from app.services.llm_client import llm_client
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: fake_client)

    res = support_agent.run(
        ChatRequest(
            message="My product arrived damaged and I want a refund.",
            session_id="s-gemini-mocked",
            user_name="Dana",
            user_email="dana@example.com",
        )
    )
    assert res.execution_mode == "gemini_agent"
    assert turn_counter["count"] == 2
    assert res.is_mock is False
    assert res.category == CategoryEnum.COMPLAINT
    assert res.secondary_category == "Billing"
    assert "Customer Relations" in res.routed_to and "Billing" in res.routed_to
    assert res.human_escalation_required is True
    tool_names = [s.tool_name for s in res.agent_steps]
    assert "lookup_customer_history" in tool_names
    assert "search_knowledge_base" in tool_names
    assert "create_or_update_ticket" in tool_names
    assert "route_to_department" in tool_names
    assert "escalate_to_human" in tool_names
    assert "policy_guardrail_check" in tool_names


def test_policy_guardrail_blocks_unauthorized_refund_promise():
    req = ChatRequest(message="I want a refund", user_name="Eve", user_email="eve@example.com")
    ctx = AgentRunContext(req, execution_mode="mock_simulation")
    guarded = support_agent._apply_policy_guardrails(
        ctx, "Good news! Your refund has been approved immediately.", is_mock=True
    )
    assert "Policy Note" in guarded
    assert "refund has been approved" not in guarded.lower()
    assert ctx.human_escalation_required is True


def test_email_html_escaping_and_mock_logging():
    req = ChatRequest(
        message="<script>alert('xss')</script> Help me",
        user_name="<b>Attacker</b>",
        user_email="sec@example.com",
    )
    cls_res = classifier_service.heuristic_classify(req.message)
    enriched = fields_transformer.transform(req, cls_res)
    rendered = notification_service._render_html("Test", "#000", "#fff", "#ccc", enriched)
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "&lt;b&gt;Attacker&lt;/b&gt;" in rendered

    dispatch = notification_service.notify_support(enriched)
    assert dispatch["simulated"] is True
    assert dispatch["mode"] == "mock"


@pytest.mark.parametrize("unsafe_reply", [
    "An email has been sent to staff.",
    "A representative will contact you tomorrow.",
    "Your refund has been approved. An email has been sent.",
])
def test_guardrail_removes_misleading_action_claims(unsafe_reply):
    req = ChatRequest(message="Please review my issue", user_name="QA", user_email="qa@example.com")
    ctx = AgentRunContext(req, execution_mode="mock_simulation")
    guarded = support_agent._apply_policy_guardrails(ctx, unsafe_reply, is_mock=True)
    assert unsafe_reply not in guarded
    assert "No external email was sent" in guarded
    assert "refund has been approved" not in guarded.lower()
    assert ctx.tool_traces[-1].tool_output["misleading_claim_corrected"] is True


def test_search_kb_tool_returns_full_chunk_text_and_filters_irrelevant():
    from app.agent.tools import agent_toolbox

    req = ChatRequest(
        message="What is the Nimbus Desk Lamp warranty?",
        session_id="s-kb-full",
        user_name="QA",
        user_email="qa@example.com",
    )
    ctx = AgentRunContext(req, execution_mode="mock_simulation")
    out = agent_toolbox.execute_tool(
        ctx,
        "search_knowledge_base",
        {"query": "Nimbus Desk Lamp replacement policy after review", "top_k": 3},
        is_mock=True,
    )
    assert out["matches_found"] >= 2
    # Full text field must be present in each tool result
    assert all("text" in r and len(r["text"]) > 0 for r in out["results"])
    assert any("5. Replacement Policy" in (r.get("section") or "") for r in out["results"])

    # Unknown product warranty should NOT cite Nimbus Desk Lamp or unrelated docs
    unknown = agent_toolbox.execute_tool(
        ctx,
        "search_knowledge_base",
        {"query": "What is the warranty for the Galactic Toaster 9000?", "top_k": 3},
        is_mock=True,
    )
    assert unknown["matches_found"] == 0
    assert unknown["results"] == []


def test_unknown_warranty_does_not_create_ticket():
    res = support_agent.run(
        ChatRequest(
            message="What is the warranty for the Galactic Toaster 9000?",
            session_id="s-unknown-warranty",
            user_name="QA",
            user_email="qa.unknown@example.com",
        )
    )
    assert res.ticket_logged is False
    assert res.retrieved_sources == []
    assert "could not find" in res.reply.lower()
    assert db_manager.lookup_customer_history(user_email="qa.unknown@example.com") == []


def test_login_troubleshooting_retrieves_full_steps_and_no_unrelated_docs():
    results = kb_tool._local_search("I cannot log into my account", top_k=3)
    assert len(results) == 1
    assert results[0]["source"] == "troubleshooting_guide.txt"
    assert results[0]["section"] == "Login & Account Access Recovery"
    assert "Forgot Password" in results[0]["text"]
    assert "cache" in results[0]["text"].lower()


def test_combined_support_and_billing_classification_consistency():
    cls_res = classifier_service.classify(
        "I cannot log into my account, and I was charged twice this month."
    )
    assert cls_res.category == CategoryEnum.SUPPORT
    assert cls_res.secondary_category == CategoryEnum.BILLING.value

    agent_res = support_agent.run(
        ChatRequest(
            message="I cannot log into my account, and I was charged twice this month.",
            session_id="s-support-billing",
            user_name="Sam",
            user_email="sam.sb@example.com",
        )
    )
    assert agent_res.ticket_logged is True
    assert agent_res.category == CategoryEnum.SUPPORT
    assert agent_res.secondary_category == CategoryEnum.BILLING.value
    assert "Technical Support" in agent_res.routed_to
    assert "Billing" in agent_res.routed_to
    assert "Complaint" not in agent_res.routed_to
    # Verified System Actions must appear exactly once
    assert agent_res.reply.count("Verified System Actions:") == 1


def test_guardrail_deduplicates_verified_system_actions():
    from app.agent.tools import agent_toolbox

    req = ChatRequest(message="Need billing help", user_name="QA", user_email="qa.dup@example.com")
    ctx = AgentRunContext(req, execution_mode="mock_simulation")
    agent_toolbox.execute_tool(
        ctx,
        "create_or_update_ticket",
        {
            "category": "Billing",
            "priority": "Medium",
            "sentiment": "Neutral",
            "summary": "Billing question",
            "reasoning": "Billing policy match",
        },
        is_mock=True,
    )
    draft_with_duplicate = (
        "Here are your billing details.\n\n"
        "**Verified System Actions:**\n"
        "- Fake model-written bullet"
    )
    guarded = support_agent._apply_policy_guardrails(ctx, draft_with_duplicate, is_mock=True)
    assert guarded.count("Verified System Actions:") == 1
    assert "Fake model-written bullet" not in guarded
    assert ctx.enquiry_id in guarded


def test_enterprise_faq_consistency_and_conversation_context():
    from app.services.rag_service import memory_store

    results = kb_tool._local_search("What does the Enterprise plan include?", top_k=3)
    sources = [r["source"] for r in results]
    assert "pricing_and_plans.txt" in sources
    assert "faq.txt" in sources
    for r in results:
        assert "99.99%" in r["text"]
        assert "24/7 priority support" in r["text"]

    # Verify SQLite conversation context persists across turns
    memory_store.add_message("sess-ctx-check", "user", "My order is Nimbus Desk Lamp.")
    memory_store.add_message("sess-ctx-check", "assistant", "Got it, Nimbus Desk Lamp noted.")
    history = memory_store.format_history_prompt("sess-ctx-check")
    assert "Nimbus Desk Lamp" in history


def test_bug01_whole_word_sue_does_not_match_issue():
    billing_issue = classifier_service.heuristic_classify("My name is Alex and I have a billing issue.")
    assert billing_issue.category == CategoryEnum.BILLING
    assert billing_issue.human_escalation_required is False

    dual_issues = classifier_service.heuristic_classify("I have both billing and login issues.")
    assert dual_issues.category == CategoryEnum.SUPPORT
    assert dual_issues.secondary_category == CategoryEnum.BILLING.value
    assert dual_issues.human_escalation_required is False

    legal_threat = classifier_service.heuristic_classify("I will sue you for this terrible service.")
    assert legal_threat.category == CategoryEnum.COMPLAINT
    assert legal_threat.priority == PriorityEnum.URGENT
    assert legal_threat.human_escalation_required is True


def test_live_failure_after_ticket_creation_reports_saved_ticket_without_fallback(monkeypatch):
    monkeypatch.setenv("OFFLINE_MOCK_MODE", "False")
    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-key")

    call_count = {"n": 0}

    def fake_generate_content(model, contents, config):
        call_count["n"] += 1
        if call_count["n"] == 1:
            parts = [
                SimpleNamespace(
                    function_call=SimpleNamespace(
                        name="create_or_update_ticket",
                        args={
                            "category": "Support",
                            "priority": "Medium",
                            "sentiment": "Neutral",
                            "confidence": 0.92,
                            "summary": "Login problem",
                            "reasoning": "Support login issue",
                        },
                    ),
                    text=None,
                )
            ]
            return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=parts))])
        raise RuntimeError("503 UNAVAILABLE simulated failure after ticket creation")

    fake_client = SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate_content))
    from app.services.llm_client import llm_client
    monkeypatch.setattr(llm_client, "get_genai_client", lambda: fake_client)

    import pytest
    from app.agent.support_agent import AgentServiceError
    with pytest.raises(AgentServiceError) as failure:
        support_agent.run(
            ChatRequest(
                message="I cannot log into my account.",
                session_id="s-bug02",
                user_name="Pat",
                user_email="pat.bug02@example.com",
            )
        )
    stored = db_manager.lookup_customer_history(user_email="pat.bug02@example.com")
    assert len(stored) == 1
    assert stored[0]["enquiry_id"] == failure.value.ticket_id
    assert stored[0]["execution_mode"] == "gemini_agent"


def test_bug03_hybrid_search_prefers_current_kb_and_filters_irrelevant():
    login_hits = kb_tool.search("I cannot log into my account", top_k=3)
    assert login_hits and login_hits[0]["source"] == "troubleshooting_guide.txt"

    refund_hits = kb_tool.search("What is your refund policy?", top_k=3)
    assert refund_hits and refund_hits[0]["source"] == "refund_and_cancellation_policy.txt"

    intl_hits = kb_tool.search("What is the international shipping policy?", top_k=3)
    assert intl_hits == []


def test_bug04_password_and_login_classify_as_support():
    p_res = classifier_service.heuristic_classify("I forgot my password.")
    assert p_res.category == CategoryEnum.SUPPORT

    l_res = classifier_service.heuristic_classify("I cannot log in.")
    assert l_res.category == CategoryEnum.SUPPORT


def test_bug05_blocks_p2_10_unsupported_promise_but_keeps_verified_actions():
    from app.agent.tools import agent_toolbox

    req = ChatRequest(
        message="Can you contact your manager?",
        session_id="s-bug05",
        user_name="QA",
        user_email="qa.bug05@example.com",
    )
    ctx = AgentRunContext(req, execution_mode="gemini_agent")
    agent_toolbox.execute_tool(
        ctx,
        "escalate_to_human",
        {"reason": "Customer asked for manager", "urgency": "High"},
        is_mock=False,
    )
    p2_10_reply = (
        "I have escalated your request to our management team for review. "
        "A representative will be notified of your request and will follow up with you regarding your concerns."
    )
    guarded = support_agent._apply_policy_guardrails(ctx, p2_10_reply, is_mock=False)
    assert "will be notified" not in guarded.lower()
    assert "follow up with you" not in guarded.lower()
    assert "No external email was sent" in guarded
    assert ctx.enquiry_id in guarded
    assert "Pending Review" in guarded


def test_bug06_offline_factual_policy_questions_do_not_create_tickets():
    water_res = support_agent.run(
        ChatRequest(
            message="Is accidental water damage covered?",
            session_id="s-bug06-water",
            user_name="QA",
            user_email="qa.water@example.com",
        )
    )
    assert water_res.ticket_logged is False
    assert "excludes accidental damage and water damage" in water_res.reply.lower()

    ship_res = support_agent.run(
        ChatRequest(
            message="What is the international shipping policy?",
            session_id="s-bug06-ship",
            user_name="QA",
            user_email="qa.ship@example.com",
        )
    )
    assert ship_res.ticket_logged is False
    assert ship_res.retrieved_sources == []
    assert "could not find" in ship_res.reply.lower()

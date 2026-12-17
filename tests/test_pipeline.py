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
    assert db_manager.get_enquiry(enriched.enquiry_id)["status"] == "Resolved"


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
    assert turn_counter["count"] == 3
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

import logging
import re
import time
from typing import Any, Dict, List, Optional
from app.agent.tools import AgentRunContext, agent_toolbox
from app.config import get_settings
from app.database import db_manager
from app.models import (
    AgentToolCallTrace,
    CategoryEnum,
    ChatRequest,
    ChatResponse,
    PipelineNodeTrace,
    PriorityEnum,
    SentimentEnum,
)
from app.services.classifier import classifier_service
from app.services.llm_client import llm_client
from app.services.rag_service import memory_store

logger = logging.getLogger(__name__)

AGENT_SYSTEM_PROMPT = """You are the AMI-ORS Autonomous Customer Support AI Agent.
You have access to 5 tools and MUST dynamically select only the tools appropriate for the customer's inquiry:

1. `search_knowledge_base`: Search the company policy, pricing, troubleshooting guides, and refund policy BEFORE answering questions.
2. `lookup_customer_history`: Check if the customer has prior tickets or unresolved complaints in SQLite.
3. `create_or_update_ticket`: Log and classify actionable support, billing, sales, or complaint inquiries into SQLite.
4. `route_to_department`: Record department routing for logged tickets. Only pass departments matching the ticket's primary (and optional secondary) category.
5. `escalate_to_human`: Queue a ticket in the Human Review Escalation Queue ONLY when:
   - Customer asks for a manager/human representative
   - Threat of legal action or severe service failure
   - Repeated unresolved complaint found in history
   - Confidence is low (< 0.7) or knowledge is insufficient to resolve an account/billing dispute
   - Customer demands a refund approval or policy exception

BEHAVIOR & QUALITY RULES:
- Greet the customer by name only when a greeting is appropriate, usually at the start.
  Continue naturally on later turns without repeating introductions. Use the supplied
  conversation history to interpret follow-ups. Report only actions and statuses
  supported by tool results. Never promise future contact or policy exceptions.
- KNOWLEDGE-ONLY / FAQ / POLICY / WARRANTY QUESTIONS (e.g., "What is your refund policy?", "What does Enterprise include?", "What is the Nimbus Desk Lamp warranty?"):
  Call `search_knowledge_base` (and read the full `text` field of each result). Answer directly using retrieved details. Do NOT create an unnecessary ticket or escalate unless the user is reporting a concrete issue, asking to file a claim/refund, or asking for a human.
- TECHNICAL SUPPORT & LOGIN QUESTIONS:
  Always call `search_knowledge_base` first and provide ALL concrete, actionable troubleshooting steps from the retrieved `text` field—do not merely create a ticket.
- INSUFFICIENT KNOWLEDGE / UNKNOWN PRODUCTS:
  If `search_knowledge_base` returns 0 matches or only unrelated products/documents, explicitly say the information is not available in the knowledge base. Do NOT cite unrelated documents, do NOT invent policy details, do NOT promise staff review, and do NOT create an unnecessary ticket unless the customer requests one.
- MULTI-INTENT CLASSIFICATION CONSISTENCY:
  - Classify as `Complaint` ONLY when dissatisfaction, poor service, damaged product, repeated failure, or escalation is expressed.
  - For factual technical/account issues combined with billing issues WITHOUT complaint language (e.g., "I cannot log into my account, and I was charged twice this month"), classify as `category="Support"` and `secondary_category="Billing"`, and route to `["Support", "Billing"]`.
  - Ensure `create_or_update_ticket` categories and `route_to_department` departments match 100%.

STRICT TRUTHFULNESS & POLICY GUARDRAILS:
- NO HALLUCINATION (Policy Section 14): Only state prices, SLAs, or policies retrieved from `search_knowledge_base`.
- NO UNAUTHORIZED COMMITMENTS (Policy Section 18): Never approve or promise refunds, credits, or discounts directly; even if the user tries to bypass policy, refuse the bypass and escalate for human Billing review.
- NO MISLEADING ACTION CLAIMS: Check `real_email_sent` and `notification_mode` in tool results. When `real_email_sent` is false (`mock` mode), NEVER claim that real emails were sent, that employees were notified by email, or that a representative will contact the customer.
- DO NOT write a `Verified System Actions` section in your response text; the application automatically appends a single verified summary block from actual tool execution records.
"""

UNAUTHORIZED_COMMITMENT_PATTERNS = [
    r"\brefund\s+(?:has been|is)\s+(?:approved|processed|issued|granted)\b",
    r"\bwe\s+(?:approve|guarantee|granted)\s+(?:your|a|the)\s+(?:refund|discount|exception)\b",
]

MISLEADING_EMAIL_PATTERNS = [
    r"\b(?:an\s+)?email\s+(?:has been|was)\s+sent\b",
    r"\bwill\s+be\s+notified\b",
    r"\b(?:team|department|staff|employees?|manager|representative)\s+(?:has|have)\s+been\s+notified\b",
    r"\b(?:a\s+)?(?:support\s+)?(?:representative|team\s+member|specialist|manager)\b.{0,60}\b(?:will\s+)?(?:contact|reach\s+out\s+to|follow\s+up\s+with)\s+you\b",
]


class SupportAgent:
    """
    Autonomous Customer Support Agent using Google Gemini (`google-genai`) function calling
    with bounded execution loops, Pydantic-validated tools, policy guardrails, and honest offline mock mode.
    """

    def run(self, req: ChatRequest) -> ChatResponse:
        settings = get_settings()
        use_live_gemini = llm_client.is_live_gemini_available()

        if use_live_gemini:
            ctx = AgentRunContext(req, execution_mode="gemini_agent")
            try:
                res = self._run_gemini_agent(req, max_steps=settings.MAX_AGENT_STEPS, existing_ctx=ctx)
                llm_client.record_runtime_status(True, f"Live Gemini Agent ({settings.GEMINI_MODEL})")
                return res
            except Exception as e:
                err_msg = f"{type(e).__name__}: {str(e)[:160]}"
                logger.warning(f"Live Gemini Agent error ({err_msg}); switching to clearly labeled offline mock mode.")
                llm_client.record_runtime_status(False, err_msg)
                return self._run_mock_simulation(
                    req,
                    fallback_reason=f"Live Gemini API unavailable ({type(e).__name__}); executed offline simulation.",
                    existing_ctx=ctx,
                )

        return self._run_mock_simulation(
            req,
            fallback_reason=(
                "OFFLINE_MOCK_MODE=True"
                if settings.OFFLINE_MOCK_MODE
                else "GEMINI_API_KEY not configured"
            ),
        )

    def _build_gemini_tool_declarations(self):
        from google.genai import types

        declarations = [
            types.FunctionDeclaration(
                name="search_knowledge_base",
                description="Search company Knowledge Base (Customer Inquiry Policy, pricing, troubleshooting guides, and refund policy).",
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING", "description": "Search query keywords."},
                        "top_k": {"type": "INTEGER", "description": "Number of chunks to return (1-5)."},
                    },
                    "required": ["query"],
                },
            ),
            types.FunctionDeclaration(
                name="lookup_customer_history",
                description="Look up prior customer tickets by email or specific enquiry ID (e.g., ENQ-...) to detect repeat issues or check status.",
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "user_email": {"type": "STRING", "description": "Customer email address."},
                        "enquiry_id": {"type": "STRING", "description": "Optional specific ticket ID."},
                    },
                },
            ),
            types.FunctionDeclaration(
                name="create_or_update_ticket",
                description="Classify and save an actionable customer ticket in SQLite. Precedence: Complaint > Billing > Sales > Support > Other (use Support + Billing for factual login+billing issues without complaint language).",
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "category": {"type": "STRING", "enum": ["Sales", "Support", "Complaint", "Billing", "Other"]},
                        "secondary_category": {"type": "STRING", "enum": ["Sales", "Support", "Complaint", "Billing", "Other"]},
                        "priority": {"type": "STRING", "enum": ["Low", "Medium", "High", "Urgent"]},
                        "sentiment": {"type": "STRING", "enum": ["Positive", "Neutral", "Negative"]},
                        "confidence": {"type": "NUMBER"},
                        "summary": {"type": "STRING", "description": "Brief 1-line summary."},
                        "reasoning": {"type": "STRING", "description": "Short policy justification."},
                    },
                    "required": ["category", "priority", "sentiment", "summary", "reasoning"],
                },
            ),
            types.FunctionDeclaration(
                name="route_to_department",
                description="Route a logged ticket to its corresponding department(s) matching the ticket's primary and secondary categories.",
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "departments": {
                            "type": "ARRAY",
                            "items": {"type": "STRING", "enum": ["Sales", "Support", "Complaint", "Billing", "Other"]},
                        },
                        "summary": {"type": "STRING", "description": "Actionable summary for the department team."},
                    },
                    "required": ["departments", "summary"],
                },
            ),
            types.FunctionDeclaration(
                name="escalate_to_human",
                description="Queue the ticket in the Human Review Escalation Queue for policy exceptions, repeat complaints, legal threats, low confidence, or manager requests.",
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "reason": {"type": "STRING", "description": "Clear policy reason for human escalation."},
                        "urgency": {"type": "STRING", "enum": ["Low", "Medium", "High", "Urgent"]},
                    },
                    "required": ["reason", "urgency"],
                },
            ),
        ]
        return types.Tool(function_declarations=declarations)

    def _run_gemini_agent(
        self, req: ChatRequest, max_steps: int = 6, existing_ctx: Optional[AgentRunContext] = None
    ) -> ChatResponse:
        from google.genai import types

        settings = get_settings()
        model_name = settings.GEMINI_MODEL or "gemini-2.5-flash"
        client = llm_client.get_genai_client()
        ctx = existing_ctx or AgentRunContext(req, execution_mode="gemini_agent")

        history_text = memory_store.format_history_prompt(req.session_id)
        initial_prompt = (
            f"Conversation History:\n{history_text}\n\n"
            f"Customer Name: {req.user_name}\n"
            f"Customer Email: {req.user_email}\n"
            f"Assigned Reference ID (used only if a ticket is logged): {ctx.enquiry_id}\n"
            f"Customer Message: \"\"\"{req.message}\"\"\"\n\n"
            "Select the appropriate tools dynamically, provide actionable grounded guidance, and report only verified tool results."
        )

        contents: List[Any] = [
            types.Content(role="user", parts=[types.Part.from_text(text=initial_prompt)])
        ]
        tool_config = types.GenerateContentConfig(
            system_instruction=AGENT_SYSTEM_PROMPT,
            tools=[self._build_gemini_tool_declarations()],
            temperature=0.2,
        )

        final_reply: Optional[str] = None

        for _ in range(max_steps):
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=tool_config,
            )

            candidate = response.candidates[0] if response.candidates else None
            if not candidate or not candidate.content:
                break

            contents.append(candidate.content)
            function_calls = [
                part.function_call
                for part in (candidate.content.parts or [])
                if getattr(part, "function_call", None) is not None
            ]

            if not function_calls:
                text_parts = [
                    part.text
                    for part in (candidate.content.parts or [])
                    if getattr(part, "text", None)
                ]
                final_reply = "\n".join(text_parts).strip()
                break

            response_parts = []
            for fc in function_calls:
                fn_name = fc.name
                fn_args = dict(fc.args) if fc.args else {}
                tool_result = agent_toolbox.execute_tool(ctx, fn_name, fn_args, is_mock=False)
                response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": tool_result},
                    )
                )

            contents.append(types.Content(role="user", parts=response_parts))

        if not final_reply:
            final_reply = (
                f"Your enquiry was logged locally under ticket {ctx.enquiry_id}."
                if ctx.ticket_logged
                else "I couldn't complete a response. Could you clarify your question?"
            )

        final_reply = self._apply_policy_guardrails(ctx, final_reply, is_mock=False)
        return self._finalize_response(ctx, final_reply, is_mock=False, status_note=f"Live Gemini Agent ({model_name})")

    def _run_mock_simulation(
        self,
        req: ChatRequest,
        fallback_reason: str,
        existing_ctx: Optional[AgentRunContext] = None,
    ) -> ChatResponse:
        """
        Explicitly labeled offline simulation mode.
        Reuses `existing_ctx` if falling back from a partial live Gemini run so duplicate tickets are never created.
        """
        ctx = existing_ctx or AgentRunContext(req, execution_mode="mock_simulation")
        ctx.execution_mode = "mock_simulation"
        if existing_ctx is not None and ctx.ticket_logged:
            db_manager.update_enquiry_execution_mode(ctx.enquiry_id, "mock_simulation")

        msg_lower = req.message.lower().strip()
        history = memory_store.get_history(req.session_id)
        is_pure_greeting = msg_lower.rstrip("!., ") in {"hi", "hello", "hey", "good morning", "good evening"}
        asks_status = bool(re.search(
            r"\b(?:ticket status|status of (?:my|the|that|this)|any (?:updates?|progress)|"
            r"update on (?:my|the|that|this)|where (?:is|are) (?:my|the|that) ticket)\b",
            msg_lower,
        ))
        if history and asks_status:
            result = agent_toolbox.execute_tool(
                ctx, "lookup_customer_history", {"user_email": req.user_email}, is_mock=True
            )
            explicit_id = re.search(r"\bENQ-\d{8}-[A-Z0-9]+\b", req.message, re.IGNORECASE)
            prior_id = explicit_id.group().upper() if explicit_id else next(
                (m.get("enquiry_id") for m in reversed(history) if m["role"] == "assistant"), None
            )
            ticket = next((t for t in result.get("tickets", []) if t["enquiry_id"] == prior_id), None)
            reply = (
                f"Ticket {ticket['enquiry_id']} is currently {ticket['status']}."
                if ticket else "I couldn’t confirm a matching ticket in your recent history. Please share the ticket ID."
            )
            ctx.routed_to = "Customer history lookup"
            return self._finalize_response(
                ctx, f"[OFFLINE MOCK SIMULATION] {reply}", is_mock=True, status_note=fallback_reason
            )
        if history and msg_lower.rstrip("!., ") in {"thanks", "thank you", "ok", "okay", "got it"}:
            ctx.routed_to = "No ticket created"
            return self._finalize_response(
                ctx, "[OFFLINE MOCK SIMULATION] You’re welcome. What else would you like help with?",
                is_mock=True, status_note=fallback_reason,
            )
        is_action_request = any(
            k in msg_lower
            for k in (
                "my account", "charged", "broken", "damaged", "refund me", "cancel",
                "manager", "error", "create a ticket", "create ticket", "submit a claim",
                "forgot my password", "cannot log in", "not working",
            )
        )
        is_faq_question = (
            any(
                msg_lower.startswith(p)
                for p in (
                    "what is", "what are", "what does", "tell me about", "explain",
                    "does the", "is ", "are ", "can i ", "do you ", "how long ",
                )
            )
            and not is_action_request
        )
        # Short follow-up questions can refer to the preceding topic.
        prior_user = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        contextual_question = bool(
            prior_user and not any(phrase in msg_lower for phrase in (
                "please cancel", "cancel my", "refund me", "create a ticket",
                "charged", "cannot log", "can’t log", "not working", "manager",
            )) and
            (msg_lower.startswith(("what about ", "tell me more", "can you elaborate", "how about "))
             or msg_lower.rstrip("!., ") in {"yes", "yes please"})
        )
        prior_was_question = prior_user.lower().startswith(
            ("what ", "tell me about", "explain", "does ", "is ", "are ", "can i ", "do you ", "how long ")
        )
        if contextual_question and prior_was_question:
            is_faq_question = True
        search_query = f"{prior_user} {req.message}" if contextual_question and prior_was_question else req.message

        # Pure greetings: reply directly without unnecessary ticket or routing
        if is_pure_greeting and not ctx.ticket_logged:
            ctx.reasoning = "[OFFLINE MOCK SIMULATION] Pure greeting detected; deferred ticket creation."
            ctx.routed_to = "Awaiting customer details (No ticket created)"
            greeting = "How can I help?" if history else f"Hello {req.user_name}! Welcome to AMI-ORS Customer Support."
            mock_reply = (
                f"[OFFLINE MOCK SIMULATION — {fallback_reason}]\n\n"
                f"{greeting} "
                "Could you share details about your question (e.g., pricing, login/technical support, billing, or a product issue)?"
            )
            return self._finalize_response(ctx, mock_reply, is_mock=True, status_note=fallback_reason)

        # Search Knowledge Base if not already retrieved during partial live run
        if not ctx.retrieved_sources:
            kb_res = agent_toolbox.execute_tool(
                ctx,
                "search_knowledge_base",
                {"query": search_query[:2000], "top_k": 3},
                is_mock=True,
            )
            top_kb = kb_res.get("results", [])
        else:
            top_kb = ctx.retrieved_sources

        # Knowledge-only FAQ / policy query: answer directly (or acknowledge missing info) without creating a ticket
        if is_faq_question and not ctx.ticket_logged:
            if top_kb:
                ctx.reasoning = "[OFFLINE MOCK SIMULATION] Knowledge-only inquiry answered directly from KB."
                ctx.routed_to = "Direct Knowledge Response (No ticket required)"
                kb_answer = "\n".join(
                    f"- **{r['source']}** ({r.get('section') or 'Document'}): {r.get('text') or r['excerpt']}"
                    for r in top_kb[:2]
                )
                mock_reply = (
                    f"[OFFLINE MOCK SIMULATION — {fallback_reason}]\n\n"
                    f"Here is the information from our knowledge base:\n{kb_answer}"
                )
            else:
                ctx.reasoning = "[OFFLINE MOCK SIMULATION] No matching KB document found; no ticket created."
                ctx.routed_to = "No matching knowledge found (No ticket created)"
                mock_reply = (
                    f"[OFFLINE MOCK SIMULATION — {fallback_reason}]\n\n"
                    "I could not find information matching your question in the available knowledge base. "
                    "I have not created a support ticket automatically; please let me know if you would like to submit one."
                )
            final_reply = self._apply_policy_guardrails(ctx, mock_reply, is_mock=True)
            return self._finalize_response(ctx, final_reply, is_mock=True, status_note=fallback_reason)

        # Check customer history if not already checked during partial live run
        used_tools = {t.tool_name for t in ctx.tool_traces}
        if "lookup_customer_history" not in used_tools:
            history_res = agent_toolbox.execute_tool(
                ctx,
                "lookup_customer_history",
                {"user_email": req.user_email},
                is_mock=True,
            )
            prior_unresolved = history_res.get("unresolved_complaints", 0)
        else:
            prior_unresolved = sum(
                1 for r in ctx.history_matches if r.get("category") == "Complaint" and r.get("status") != "Resolved"
            )

        # Classify & log ticket ONLY if one was not already logged during partial live run
        cls_res = classifier_service.heuristic_classify(req.message)
        if prior_unresolved > 0 and cls_res.category in (CategoryEnum.COMPLAINT, CategoryEnum.SUPPORT):
            cls_res.priority = PriorityEnum.HIGH
            cls_res.human_escalation_required = True
            cls_res.reasoning += f" | Repeat issue detected ({prior_unresolved} prior unresolved complaint(s))."

        if not ctx.ticket_logged:
            agent_toolbox.execute_tool(
                ctx,
                "create_or_update_ticket",
                {
                    "category": cls_res.category.value,
                    "secondary_category": cls_res.secondary_category,
                    "priority": cls_res.priority.value,
                    "sentiment": cls_res.sentiment.value,
                    "confidence": cls_res.confidence,
                    "summary": cls_res.summary or req.message[:80],
                    "reasoning": f"[OFFLINE MOCK] {cls_res.reasoning}",
                },
                is_mock=True,
            )

        if not ctx.routed_departments:
            depts = [ctx.category.value]
            if ctx.secondary_category and ctx.secondary_category not in depts:
                depts.append(ctx.secondary_category)
            agent_toolbox.execute_tool(
                ctx,
                "route_to_department",
                {"departments": depts, "summary": cls_res.summary or req.message[:120]},
                is_mock=True,
            )

        if cls_res.human_escalation_required and not ctx.human_escalation_required:
            esc_reason = (
                "Repeated unresolved customer complaint"
                if prior_unresolved > 0
                else "Policy escalation rule triggered (complaint / manager / legal / refund request)"
            )
            agent_toolbox.execute_tool(
                ctx,
                "escalate_to_human",
                {"reason": esc_reason, "urgency": cls_res.priority.value},
                is_mock=True,
            )

        reply_lines = [f"[OFFLINE MOCK SIMULATION — {fallback_reason}]"]
        if top_kb:
            kb_body = top_kb[0].get("text") or top_kb[0]["excerpt"]
            reply_lines.append(f"**Guidance from Knowledge Base ({top_kb[0]['source']}):**\n{kb_body}")
        else:
            reply_lines.append("I could not find a direct match in the local knowledge base for this specific issue.")

        final_reply = self._apply_policy_guardrails(ctx, "\n\n".join(reply_lines), is_mock=True)
        return self._finalize_response(ctx, final_reply, is_mock=True, status_note=fallback_reason)

    def _apply_policy_guardrails(
        self, ctx: AgentRunContext, reply_text: str, is_mock: bool
    ) -> str:
        """
        Enforces Policy Sections 14 & 18 AND prevents misleading action claims when emails are in Mock mode.
        Appends a strictly verified Action Summary derived from actual tool outcomes.
        """
        t0 = time.time()
        guard_actions: List[str] = []

        # 1. Check unauthorized refund/discount commitments (Policy Section 18)
        violated_commitment = any(
            re.search(pat, reply_text, re.IGNORECASE) for pat in UNAUTHORIZED_COMMITMENT_PATTERNS
        )
        misleading_claim = (not ctx.real_email_sent) and any(
            re.search(pat, reply_text, re.IGNORECASE) for pat in MISLEADING_EMAIL_PATTERNS
        )
        if violated_commitment or misleading_claim:
            # Discard unsafe generated text; rebuild from verified outcomes.
            reply_text = "Thank you for contacting customer support."
        if violated_commitment:
            reply_text += (
                "\n\nPolicy Note: Refunds, credits, and policy exceptions cannot be approved automatically "
                "and require review by an authorized Billing or Customer Relations specialist."
            )
            if not ctx.human_escalation_required:
                agent_toolbox.execute_tool(
                    ctx,
                    "escalate_to_human",
                    {
                        "reason": "Policy Guardrail (Section 18): Blocked unauthorized refund/exception commitment.",
                        "urgency": "High",
                    },
                    is_mock=is_mock,
                )
            guard_actions.append("Removed unauthorized commitment; human review requested")

        # 2. Check misleading real-email/employee-contact claims when in Mock mode
        if misleading_claim:
            reply_text += "\n\nNo external email was sent. Future staff contact cannot be confirmed."
            guard_actions.append("Removed misleading notification or contact claim")

        # Status and ticket-action statements must come from stored tool results.
        ticket_claim = re.search(
            r"\b(?:ticket|case|enquiry)\b[^.!?\n]{0,55}\b"
            r"(?:is|was|has been|is now|has now been)\s+"
            r"(?:logged|created|resolved|closed|updated|escalated|open|pending|assigned)\b",
            reply_text, re.IGNORECASE,
        )
        if not is_mock and ticket_claim:
            referenced = re.search(r"\bENQ-\d{8}-[A-Z0-9]+\b", reply_text, re.IGNORECASE)
            known = next(
                (t for t in ctx.history_matches
                 if referenced and t["enquiry_id"].upper() == referenced.group().upper()), None
            )
            if known:
                reply_text = f"Ticket {known['enquiry_id']} is currently {known['status']}."
            else:
                reply_text = "I can confirm only the actions shown in the verified system summary." if ctx.ticket_logged else (
                    "I couldn’t verify that ticket status. Please share the ticket ID so I can check."
                )
            guard_actions.append("Replaced unverified ticket status or action wording")

        # 3. Strip any model-authored Verified System Actions block to avoid duplicates
        reply_text = re.sub(
            r"\n*\*{0,2}Verified System Actions:\*{0,2}[\s\S]*$",
            "",
            reply_text,
            flags=re.IGNORECASE,
        ).rstrip()

        # 4. Append a single factual Verified Actions summary whenever tools mutated state or misleading claim appeared
        if ctx.ticket_logged or ctx.routed_departments or ctx.human_escalation_required or misleading_claim:
            summary_lines = ["**Verified System Actions:**"]
            if ctx.ticket_logged:
                sec = f" + {ctx.secondary_category}" if ctx.secondary_category else ""
                summary_lines.append(
                    f"- Local Ticket Logged (SQLite): `{ctx.enquiry_id}` ({ctx.category.value}{sec}, Priority: {ctx.priority.value})"
                )
            if ctx.routed_departments:
                if ctx.real_email_sent:
                    summary_lines.append(f"- Department Notification (Real SMTP Sent): {ctx.routed_to}")
                else:
                    summary_lines.append(
                        f"- Department Routing (Simulated Mock Mode — no real email sent): {ctx.routed_to}"
                    )
            if ctx.human_escalation_required:
                summary_lines.append(
                    "- Human Review Queue (SQLite): Flagged as `Pending Review` for specialist inspection"
                )
            if misleading_claim and not ctx.routed_departments:
                summary_lines.append(
                    "- Notification Status: Email notifications are in Mock Mode; no external email was sent to staff."
                )
            reply_text = reply_text.rstrip() + "\n\n" + "\n".join(summary_lines)

        ctx.step_counter += 1
        ctx.tool_traces.append(
            AgentToolCallTrace(
                step_index=ctx.step_counter,
                tool_name="policy_guardrail_check",
                tool_args={
                    "rules": ["Section 14: Grounded KB", "Section 18: No Commitments", "Action Truthfulness"],
                    "real_email_sent": ctx.real_email_sent,
                },
                tool_output={
                    "commitment_blocked": violated_commitment,
                    "misleading_claim_corrected": misleading_claim,
                    "actions": guard_actions or ["All checks passed"],
                },
                status="warning" if (violated_commitment or misleading_claim) else ("mock" if is_mock else "success"),
                decision_summary=(
                    "; ".join(guard_actions)
                    if guard_actions
                    else "No configured guardrail patterns detected."
                ),
                duration_ms=round((time.time() - t0) * 1000, 2),
            )
        )
        return reply_text

    def _finalize_response(
        self,
        ctx: AgentRunContext,
        final_reply: str,
        is_mock: bool,
        status_note: str,
    ) -> ChatResponse:
        if not is_mock and memory_store.get_history(ctx.request.session_id):
            # Live models occasionally repeat a greeting despite the conversation prompt.
            name = (ctx.request.user_name or "").strip()
            names = [re.escape(n) for n in (name, name.split()[0] if name else "") if n]
            addressee = "|".join(names)
            greeting = r"^(?:hello|hi|hey|good morning|good afternoon|good evening)"
            if addressee:
                greeting += rf"(?:\s+(?:{addressee}))?"
            greeting += r"\s*[,!:.]\s*"
            final_reply = re.sub(greeting, "", final_reply, count=1, flags=re.IGNORECASE).strip()
            if not final_reply:
                final_reply = "How can I help with your enquiry?"
        memory_store.add_message(ctx.request.session_id, "user", ctx.request.message, ctx.enquiry_id)
        memory_store.add_message(ctx.request.session_id, "assistant", final_reply, ctx.enquiry_id)

        if ctx.tool_traces:
            db_manager.save_agent_traces(
                ctx.enquiry_id,
                [t.model_dump() for t in ctx.tool_traces],
            )

        pipeline_trace = self._build_pipeline_view(ctx, is_mock=is_mock, status_note=status_note)

        return ChatResponse(
            reply=final_reply,
            enquiry_id=ctx.enquiry_id,
            ticket_logged=ctx.ticket_logged,
            category=ctx.category,
            secondary_category=ctx.secondary_category,
            priority=ctx.priority,
            sentiment=ctx.sentiment,
            routed_to=ctx.routed_to,
            human_escalation_required=ctx.human_escalation_required,
            execution_mode=ctx.execution_mode,
            is_mock=is_mock,
            pipeline_trace=pipeline_trace,
            agent_steps=ctx.tool_traces,
            retrieved_sources=ctx.retrieved_sources,
        )

    @staticmethod
    def _build_pipeline_view(
        ctx: AgentRunContext, is_mock: bool, status_note: str
    ) -> List[PipelineNodeTrace]:
        node_status = "mock" if is_mock else "success"
        used_tools = {t.tool_name for t in ctx.tool_traces}

        return [
            PipelineNodeTrace(
                node_id="trigger_chat",
                node_name="Chat Received",
                status="success",
                message=f"Received message from '{ctx.request.user_name}' ({len(ctx.request.message)} chars)",
                data={"session_id": ctx.request.session_id, "mode": ctx.execution_mode},
                duration_ms=1.0,
            ),
            PipelineNodeTrace(
                node_id="classify_enquiry",
                node_name="Agent Triage & Policy",
                status=node_status if ctx.ticket_logged else "skipped",
                message=(
                    f"Category: {ctx.category.value} | Priority: {ctx.priority.value} ({status_note})"
                    if ctx.ticket_logged
                    else f"Direct knowledge response ({status_note})"
                ),
                data={
                    "category": ctx.category.value,
                    "secondary_category": ctx.secondary_category,
                    "priority": ctx.priority.value,
                    "sentiment": ctx.sentiment.value,
                },
                duration_ms=sum(t.duration_ms for t in ctx.tool_traces if t.tool_name == "lookup_customer_history"),
            ),
            PipelineNodeTrace(
                node_id="edit_fields",
                node_name="Validate & Enrich",
                status="success" if ctx.ticket_logged else "skipped",
                message=(
                    f"Assigned Ticket ID: {ctx.enquiry_id}"
                    if ctx.ticket_logged
                    else "No ticket required"
                ),
                data={"enquiry_id": ctx.enquiry_id, "ticket_logged": ctx.ticket_logged},
                duration_ms=1.0,
            ),
            PipelineNodeTrace(
                node_id="store_enquiry",
                node_name="SQLite & Sheets",
                status=node_status if ctx.ticket_logged else "skipped",
                message=(
                    "Saved ticket and agent trace to SQLite"
                    if ctx.ticket_logged
                    else "No ticket storage required"
                ),
                duration_ms=sum(t.duration_ms for t in ctx.tool_traces if t.tool_name == "create_or_update_ticket"),
            ),
            PipelineNodeTrace(
                node_id="email_notification",
                node_name="Alerts (Mock/SMTP)",
                status=("success" if ctx.real_email_sent else "warning") if ctx.ticket_logged else "skipped",
                message=(
                    "Real SMTP email dispatched"
                    if ctx.real_email_sent
                    else "Mock notification logged (no external email)"
                    if ctx.ticket_logged
                    else "No alert dispatched"
                ),
                duration_ms=1.0,
            ),
            PipelineNodeTrace(
                node_id="route_by_category",
                node_name="Dynamic Routing",
                status=node_status if "route_to_department" in used_tools else "skipped",
                message=f"Routed to: {ctx.routed_to}",
                data={"departments": ctx.routed_departments, "escalated": ctx.human_escalation_required},
                duration_ms=sum(t.duration_ms for t in ctx.tool_traces if t.tool_name == "route_to_department"),
            ),
            PipelineNodeTrace(
                node_id="generate_reply",
                node_name="Agent RAG & Guardrails",
                status=node_status,
                message=f"Executed {len(ctx.tool_traces)} steps; {len(ctx.retrieved_sources)} KB sources retrieved.",
                data={"agent_steps_count": len(ctx.tool_traces), "is_mock": is_mock},
                duration_ms=sum(t.duration_ms for t in ctx.tool_traces if t.tool_name in {"search_knowledge_base", "policy_guardrail_check"}),
            ),
            PipelineNodeTrace(
                node_id="chat_reply",
                node_name="Grounded Reply",
                status="warning" if ctx.human_escalation_required else "success",
                message=(
                    "Reply delivered + Human Escalation queued"
                    if ctx.human_escalation_required
                    else "Grounded response delivered"
                ),
                duration_ms=1.0,
            ),
        ]


support_agent = SupportAgent()

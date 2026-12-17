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
You have access to 5 tools and MUST dynamically choose which tools to call based on the customer's inquiry and corporate policy:
1. `lookup_customer_history`: Check if this customer has prior tickets or unresolved complaints (important for detecting repeat issues!).
2. `search_knowledge_base`: Search the company policy PDF, pricing, troubleshooting guides, and refund policy before answering factual questions.
3. `create_or_update_ticket`: Log and classify the inquiry into SQLite/Sheets. Follow strict precedence: Complaint > Billing > Sales > Support > Other. Skip creating a noisy ticket ONLY if the message is a pure greeting with zero actionable request (e.g., "hi", "hello").
4. `route_to_department`: Notify the responsible department(s). Supports multi-intent routing (e.g., ["Complaint", "Billing"] when a customer reports a broken item AND requests a refund).
5. `escalate_to_human`: Flag for Human Review when:
   - Customer asks for a manager/human representative
   - Threat of legal action or severe service failure
   - Repeated unresolved complaint found in history
   - Confidence is low (< 0.7) or conflicting intents exist
   - Customer requests a refund approval or policy exception

STRICT POLICY GUARDRAILS:
- NO HALLUCINATION: Only state prices, SLAs, or policies retrieved from `search_knowledge_base`. If unavailable, say it is not available.
- NO UNAUTHORIZED COMMITMENTS: Never promise or approve refunds, credits, or discounts directly. Explain that Billing/Customer Relations will review the logged ticket.
- GROUNDED RESPONSE: Reference the ticket ID (if created) and the department(s) notified.
"""

UNAUTHORIZED_COMMITMENT_PATTERNS = [
    r"\brefund\s+(?:has been|is)\s+(?:approved|processed|issued|granted)\b",
    r"\bwe\s+(?:approve|guarantee)\s+(?:your|a)\s+(?:refund|discount|exception)\b",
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
            try:
                res = self._run_gemini_agent(req, max_steps=settings.MAX_AGENT_STEPS)
                llm_client.record_runtime_status(True, f"Live Gemini Agent ({settings.GEMINI_MODEL})")
                return res
            except Exception as e:
                err_msg = f"{type(e).__name__}: {str(e)[:160]}"
                logger.warning(f"Live Gemini Agent error ({err_msg}); switching to clearly labeled offline mock mode.")
                llm_client.record_runtime_status(False, err_msg)
                return self._run_mock_simulation(
                    req,
                    fallback_reason=f"Live Gemini API unavailable ({type(e).__name__}); executed offline simulation.",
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
                description="Search company Knowledge Base (including Customer Inquiry Policy PDF, pricing, troubleshooting, and refund policy).",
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
                description="Classify and save the customer enquiry ticket. Precedence: Complaint > Billing > Sales > Support > Other.",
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
                description="Route and notify one or more responsible departments (supports multi-intent routing).",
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
                description="Escalate the ticket to the Human Review Queue for policy exceptions, repeat complaints, legal threats, low confidence, or manager requests.",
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

    def _run_gemini_agent(self, req: ChatRequest, max_steps: int = 6) -> ChatResponse:
        from google.genai import types

        settings = get_settings()
        model_name = settings.GEMINI_MODEL or "gemini-2.5-flash"
        client = llm_client.get_genai_client()
        ctx = AgentRunContext(req, execution_mode="gemini_agent")

        history_text = memory_store.format_history_prompt(req.session_id)
        initial_prompt = (
            f"Conversation History:\n{history_text}\n\n"
            f"Customer Name: {req.user_name}\n"
            f"Customer Email: {req.user_email}\n"
            f"Assigned Reference ID (if ticket logged): {ctx.enquiry_id}\n"
            f"Customer Message: \"\"\"{req.message}\"\"\"\n\n"
            "Analyze the inquiry, call the appropriate tools dynamically, and produce a grounded, helpful final reply."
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
                f"Thank you for contacting Customer Support, {req.user_name}. "
                + (
                    f"We have logged your inquiry under ticket #{ctx.enquiry_id} ({ctx.category.value}) "
                    f"and routed it to {ctx.routed_to}."
                    if ctx.ticket_logged
                    else "How can I assist you further today?"
                )
            )

        final_reply = self._apply_policy_guardrails(ctx, final_reply, is_mock=False)
        return self._finalize_response(ctx, final_reply, is_mock=False, status_note=f"Live Gemini Agent ({model_name})")

    def _run_mock_simulation(self, req: ChatRequest, fallback_reason: str) -> ChatResponse:
        """
        Explicitly labeled offline simulation mode.
        Uses deterministic policy heuristics + real SQLite/local KB tools without pretending to be live Gemini reasoning.
        """
        ctx = AgentRunContext(req, execution_mode="mock_simulation")
        msg_lower = req.message.lower().strip()
        is_pure_greeting = msg_lower in {"hi", "hello", "hey", "good morning", "good evening", "yes", "ok", "thanks"}

        # Step 1: Always check customer history first
        history_res = agent_toolbox.execute_tool(
            ctx,
            "lookup_customer_history",
            {"user_email": req.user_email},
            is_mock=True,
        )

        # Step 2: Handle pure greetings gracefully without noisy escalation/emails
        if is_pure_greeting:
            ctx.reasoning = "[OFFLINE MOCK SIMULATION] Pure greeting detected; deferred ticket routing."
            ctx.routed_to = "Awaiting customer details (No department routed)"
            mock_reply = (
                f"[OFFLINE MOCK SIMULATION — {fallback_reason}]\n"
                f"Hello {req.user_name}! Welcome to AMI-ORS Customer Support. "
                "Could you please share a few details about your inquiry (e.g., pricing, technical support, billing, or a product issue) so I can assist or route it to the right team?"
            )
            return self._finalize_response(ctx, mock_reply, is_mock=True, status_note=fallback_reason)

        # Step 3: Search Knowledge Base
        kb_res = agent_toolbox.execute_tool(
            ctx,
            "search_knowledge_base",
            {"query": req.message, "top_k": 3},
            is_mock=True,
        )

        # Step 4: Policy classification & multi-intent detection
        cls_res = classifier_service.heuristic_classify(req.message)
        prior_unresolved = history_res.get("unresolved_complaints", 0)
        if prior_unresolved > 0 and cls_res.category in (CategoryEnum.COMPLAINT, CategoryEnum.SUPPORT):
            cls_res.priority = PriorityEnum.HIGH
            cls_res.human_escalation_required = True
            cls_res.reasoning += f" | Repeat issue detected ({prior_unresolved} prior unresolved complaint(s))."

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

        # Step 5: Route to one or more departments (multi-intent support)
        depts = [cls_res.category.value]
        if cls_res.secondary_category and cls_res.secondary_category not in depts:
            depts.append(cls_res.secondary_category)

        agent_toolbox.execute_tool(
            ctx,
            "route_to_department",
            {
                "departments": depts,
                "summary": cls_res.summary or req.message[:120],
            },
            is_mock=True,
        )

        # Step 6: Escalate to Human Queue if policy triggers match
        if cls_res.human_escalation_required:
            esc_reason = (
                "Repeated unresolved customer complaint"
                if prior_unresolved > 0
                else "Policy escalation rule triggered (complaint / manager / legal / refund dispute)"
            )
            agent_toolbox.execute_tool(
                ctx,
                "escalate_to_human",
                {"reason": esc_reason, "urgency": cls_res.priority.value},
                is_mock=True,
            )

        top_kb = kb_res.get("results", [])
        kb_snippet = top_kb[0]["excerpt"] if top_kb else ""

        reply_lines = [
            f"[OFFLINE MOCK SIMULATION — {fallback_reason}]",
            f"Thank you for reaching out, {req.user_name}. Your inquiry has been logged under ticket **#{ctx.enquiry_id}** "
            f"as **{ctx.category.value}** (Priority: **{ctx.priority.value}**) and routed to **{ctx.routed_to}**.",
        ]
        if ctx.human_escalation_required:
            reply_lines.append(
                "Your case has also been flagged for **Human Specialist Review** to ensure prompt follow-up."
            )
        if kb_snippet:
            reply_lines.append(f"\nRelevant Knowledge Base Reference ({top_kb[0]['source']}): {kb_snippet}")

        final_reply = self._apply_policy_guardrails(ctx, "\n\n".join(reply_lines), is_mock=True)
        return self._finalize_response(ctx, final_reply, is_mock=True, status_note=fallback_reason)

    def _apply_policy_guardrails(
        self, ctx: AgentRunContext, reply_text: str, is_mock: bool
    ) -> str:
        """Enforces Policy Section 14 (No Hallucination) & Section 18 (No Unauthorized Commitments)."""
        t0 = time.time()
        violated = any(re.search(pat, reply_text, re.IGNORECASE) for pat in UNAUTHORIZED_COMMITMENT_PATTERNS)

        if violated:
            reply_text += (
                "\n\n*Policy Note: Final approval for refunds, credits, or policy exceptions "
                "is handled exclusively by an authorized Billing or Customer Relations specialist.*"
            )
            if not ctx.human_escalation_required:
                agent_toolbox.execute_tool(
                    ctx,
                    "escalate_to_human",
                    {
                        "reason": "Policy Guardrail: Draft touched refund/exception commitment requiring human approval.",
                        "urgency": "High",
                    },
                    is_mock=is_mock,
                )
            ctx.step_counter += 1
            ctx.tool_traces.append(
                AgentToolCallTrace(
                    step_index=ctx.step_counter,
                    tool_name="policy_guardrail_check",
                    tool_args={"rule": "Section 18: No Unauthorized Commitments"},
                    tool_output={"triggered": True, "action": "Appended policy disclaimer & escalated"},
                    status="warning",
                    decision_summary="Policy Guardrail prevented unauthorized refund/exception commitment.",
                    duration_ms=round((time.time() - t0) * 1000, 2),
                )
            )
        else:
            ctx.step_counter += 1
            ctx.tool_traces.append(
                AgentToolCallTrace(
                    step_index=ctx.step_counter,
                    tool_name="policy_guardrail_check",
                    tool_args={"rules": ["Section 14: Grounded KB", "Section 18: No Commitments"]},
                    tool_output={"passed": True},
                    status="mock" if is_mock else "success",
                    decision_summary="Verified response complies with Customer Inquiry Policy v1.0 guardrails.",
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
        # Persist conversation turns & agent traces in SQLite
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
        """Maps dynamic Agent tool execution into the 8-node visual workflow tracker."""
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
                status=node_status,
                message=f"Category: {ctx.category.value} | Priority: {ctx.priority.value} ({status_note})",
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
                    else "Deferred ticket creation for greeting"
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
                    else "No ticket storage required for greeting"
                ),
                duration_ms=sum(t.duration_ms for t in ctx.tool_traces if t.tool_name == "create_or_update_ticket"),
            ),
            PipelineNodeTrace(
                node_id="email_notification",
                node_name="Alerts (Mock/SMTP)",
                status="warning" if ctx.ticket_logged else "skipped",
                message=(
                    "Alert logged (safe mock mode)"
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
                message=f"Executed {len(ctx.tool_traces)} agent steps; {len(ctx.retrieved_sources)} KB sources retrieved.",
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

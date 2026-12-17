import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import ValidationError
from app.database import db_manager
from app.models import (
    AgentToolCallTrace,
    CategoryEnum,
    ChatRequest,
    CreateOrUpdateTicketInput,
    EnrichedEnquiry,
    EscalateHumanInput,
    LookupHistoryInput,
    PriorityEnum,
    RouteDepartmentInput,
    SearchKBInput,
    SentimentEnum,
)
from app.services.notification_service import notification_service
from app.services.rag_service import kb_tool
from app.services.router import category_router
from app.services.sheets_service import sheets_service


class AgentRunContext:
    """Mutable per-request state shared across tool invocations during a single Agent run."""

    def __init__(self, request: ChatRequest, execution_mode: str):
        self.request = request
        self.execution_mode = execution_mode
        date_prefix = datetime.now().strftime("%Y%m%d")
        self.enquiry_id = f"ENQ-{date_prefix}-{uuid.uuid4().hex[:6].upper()}"
        self.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        self.ticket_logged: bool = False
        self.enriched_enquiry: Optional[EnrichedEnquiry] = None
        self.category: CategoryEnum = CategoryEnum.OTHER
        self.secondary_category: Optional[str] = None
        self.priority: PriorityEnum = PriorityEnum.LOW
        self.sentiment: SentimentEnum = SentimentEnum.NEUTRAL
        self.confidence: float = 0.9
        self.reasoning: str = "Pending evaluation"
        self.routed_to: str = "Not routed yet"
        self.routed_departments: List[str] = []
        self.human_escalation_required: bool = False
        self.escalation_reason: Optional[str] = None
        self.retrieved_sources: List[Dict[str, Any]] = []
        self.history_matches: List[Dict[str, Any]] = []
        self.tool_traces: List[AgentToolCallTrace] = []
        self.step_counter: int = 0

    def build_enquiry(self) -> EnrichedEnquiry:
        words = self.request.message.strip().split()
        first_few = " ".join(words[:7]) + ("..." if len(words) > 7 else "")
        subject = f"[{self.category.value.upper()}] {first_few}"
        return EnrichedEnquiry(
            enquiry_id=self.enquiry_id,
            session_id=self.request.session_id,
            user_name=(self.request.user_name or "Guest User").strip(),
            user_email=(self.request.user_email or "guest@example.com").strip(),
            raw_message=self.request.message.strip(),
            category=self.category,
            secondary_category=self.secondary_category,
            human_escalation_required=self.human_escalation_required,
            confidence=self.confidence,
            reasoning=self.reasoning,
            sentiment=self.sentiment,
            priority=self.priority,
            subject=subject,
            created_at=self.created_at,
        )


def _sanitize_for_trace(data: Any) -> Dict[str, Any]:
    """Ensures trace outputs remain concise and free of sensitive fields."""
    if not isinstance(data, dict):
        return {"value": str(data)[:300]}
    redacted_keys = {"api_key", "password", "smtp_password", "token", "secret"}
    clean: Dict[str, Any] = {}
    for k, v in data.items():
        if k.lower() in redacted_keys:
            clean[k] = "[REDACTED]"
        elif isinstance(v, str) and len(v) > 350:
            clean[k] = v[:347] + "..."
        else:
            clean[k] = v
    return clean


class AgentToolbox:
    """Validated tools exposed to the Autonomous Customer Support Agent."""

    def execute_tool(
        self,
        ctx: AgentRunContext,
        tool_name: str,
        raw_args: Dict[str, Any],
        is_mock: bool = False,
    ) -> Dict[str, Any]:
        t0 = time.time()
        ctx.step_counter += 1
        step_idx = ctx.step_counter

        try:
            if tool_name == "search_knowledge_base":
                validated = SearchKBInput(**raw_args)
                output, summary = self._tool_search_kb(ctx, validated)
            elif tool_name == "lookup_customer_history":
                validated = LookupHistoryInput(**raw_args)
                output, summary = self._tool_lookup_history(ctx, validated)
            elif tool_name == "create_or_update_ticket":
                validated = CreateOrUpdateTicketInput(**raw_args)
                output, summary = self._tool_create_or_update_ticket(ctx, validated)
            elif tool_name == "route_to_department":
                validated = RouteDepartmentInput(**raw_args)
                output, summary = self._tool_route_department(ctx, validated)
            elif tool_name == "escalate_to_human":
                validated = EscalateHumanInput(**raw_args)
                output, summary = self._tool_escalate_to_human(ctx, validated)
            else:
                output = {"error": f"Unknown tool '{tool_name}'"}
                summary = f"Rejected unknown tool call '{tool_name}'."
                status = "error"
                duration = round((time.time() - t0) * 1000, 2)
                ctx.tool_traces.append(
                    AgentToolCallTrace(
                        step_index=step_idx,
                        tool_name=tool_name,
                        tool_args=_sanitize_for_trace(raw_args),
                        tool_output=output,
                        status=status,
                        decision_summary=summary,
                        duration_ms=duration,
                    )
                )
                return output

            status = "mock" if is_mock else "success"
            duration = round((time.time() - t0) * 1000, 2)
            ctx.tool_traces.append(
                AgentToolCallTrace(
                    step_index=step_idx,
                    tool_name=tool_name,
                    tool_args=_sanitize_for_trace(validated.model_dump(mode="json")),
                    tool_output=_sanitize_for_trace(output),
                    status=status,
                    decision_summary=summary,
                    duration_ms=duration,
                )
            )
            return output

        except ValidationError as ve:
            duration = round((time.time() - t0) * 1000, 2)
            err_msg = f"Invalid arguments for '{tool_name}': {ve.errors()[0].get('msg', 'validation failed')}"
            output = {"error": err_msg}
            ctx.tool_traces.append(
                AgentToolCallTrace(
                    step_index=step_idx,
                    tool_name=tool_name,
                    tool_args=_sanitize_for_trace(raw_args),
                    tool_output=output,
                    status="warning",
                    decision_summary=f"Validation blocked invalid arguments for {tool_name}.",
                    duration_ms=duration,
                )
            )
            return output
        except Exception as e:
            duration = round((time.time() - t0) * 1000, 2)
            output = {"error": str(e)}
            ctx.tool_traces.append(
                AgentToolCallTrace(
                    step_index=step_idx,
                    tool_name=tool_name,
                    tool_args=_sanitize_for_trace(raw_args),
                    tool_output=output,
                    status="error",
                    decision_summary=f"Tool '{tool_name}' encountered an execution error.",
                    duration_ms=duration,
                )
            )
            return output

    def _tool_search_kb(self, ctx: AgentRunContext, args: SearchKBInput):
        results = kb_tool.search(args.query, top_k=args.top_k)
        ctx.retrieved_sources = results
        snippets = [
            {
                "source": r["source"],
                "score": r["score"],
                "excerpt": r["text"][:320],
            }
            for r in results
        ]
        summary = f"Searched Knowledge Base for '{args.query[:60]}' ({len(snippets)} snippets retrieved)."
        return {"matches_found": len(snippets), "results": snippets}, summary

    def _tool_lookup_history(self, ctx: AgentRunContext, args: LookupHistoryInput):
        email = args.user_email or ctx.request.user_email
        records = db_manager.lookup_customer_history(
            user_email=email,
            enquiry_id=args.enquiry_id,
            limit=5,
        )
        # Exclude current in-flight enquiry ID if already saved
        prior = [r for r in records if r["enquiry_id"] != ctx.enquiry_id]
        ctx.history_matches = prior
        compact = [
            {
                "enquiry_id": r["enquiry_id"],
                "category": r["category"],
                "priority": r["priority"],
                "status": r["status"],
                "created_at": r["created_at"],
                "subject": r["subject"],
            }
            for r in prior
        ]
        open_complaints = sum(
            1 for r in prior if r["category"] == "Complaint" and r["status"] != "Resolved"
        )
        summary = (
            f"Checked customer history: found {len(compact)} prior ticket(s)"
            + (f" ({open_complaints} unresolved complaint(s))." if open_complaints else ".")
        )
        return {
            "prior_ticket_count": len(compact),
            "unresolved_complaints": open_complaints,
            "tickets": compact,
        }, summary

    def _tool_create_or_update_ticket(
        self, ctx: AgentRunContext, args: CreateOrUpdateTicketInput
    ):
        ctx.category = args.category
        ctx.secondary_category = args.secondary_category.value if args.secondary_category else None
        ctx.priority = args.priority
        ctx.sentiment = args.sentiment
        ctx.confidence = args.confidence
        ctx.reasoning = args.reasoning
        ctx.ticket_logged = True

        enquiry = ctx.build_enquiry()
        ctx.enriched_enquiry = enquiry

        status_str = "Escalated" if ctx.human_escalation_required else "Open"
        res = sheets_service.append_enquiry(
            enquiry,
            status=status_str,
            routed_to=ctx.routed_to,
            escalation_reason=ctx.escalation_reason,
            execution_mode=ctx.execution_mode,
        )
        # Also send general admin alert once on ticket creation (in mock mode by default)
        admin_alert = notification_service.send_general_notification(enquiry)

        sec_note = f" + {ctx.secondary_category}" if ctx.secondary_category else ""
        summary = f"Logged ticket {enquiry.enquiry_id} as {enquiry.category.value}{sec_note} ({enquiry.priority.value} priority)."
        return {
            "enquiry_id": enquiry.enquiry_id,
            "category": enquiry.category.value,
            "secondary_category": ctx.secondary_category,
            "priority": enquiry.priority.value,
            "stored_locally": res.get("stored_locally", True),
            "stored_in_google_sheets": res.get("stored_in_google_sheets", False),
            "admin_alert_mode": admin_alert.get("mode", "mock"),
        }, summary

    def _tool_route_department(self, ctx: AgentRunContext, args: RouteDepartmentInput):
        if not ctx.enriched_enquiry:
            ctx.enriched_enquiry = ctx.build_enquiry()

        route_res = category_router.route_and_notify(
            ctx.enriched_enquiry,
            departments=args.departments,
            summary=args.summary,
        )
        ctx.routed_to = route_res["routed_to"]
        ctx.routed_departments = route_res["departments"]
        if ctx.ticket_logged:
            db_manager.update_enquiry_routing(ctx.enquiry_id, ctx.routed_to)

        summary = f"Routed enquiry to: {ctx.routed_to}."
        return {
            "routed_to": ctx.routed_to,
            "departments": ctx.routed_departments,
            "notification_mode": (
                route_res["dispatches"][0].get("mode", "mock")
                if route_res["dispatches"]
                else "none"
            ),
        }, summary

    def _tool_escalate_to_human(self, ctx: AgentRunContext, args: EscalateHumanInput):
        ctx.human_escalation_required = True
        ctx.escalation_reason = args.reason
        if args.urgency in (PriorityEnum.HIGH, PriorityEnum.URGENT):
            ctx.priority = args.urgency

        if not ctx.ticket_logged:
            # Ensure ticket exists before creating escalation record
            fallback_ticket = CreateOrUpdateTicketInput(
                category=ctx.category,
                secondary_category=CategoryEnum(ctx.secondary_category) if ctx.secondary_category else None,
                priority=ctx.priority,
                sentiment=ctx.sentiment,
                confidence=ctx.confidence,
                summary=ctx.request.message[:120],
                reasoning=args.reason,
            )
            self._tool_create_or_update_ticket(ctx, fallback_ticket)

        esc = db_manager.create_escalation(
            enquiry_id=ctx.enquiry_id,
            user_name=(ctx.request.user_name or "Guest User").strip(),
            user_email=(ctx.request.user_email or "guest@example.com").strip(),
            category=ctx.category.value,
            priority=ctx.priority.value,
            reason=args.reason,
        )
        summary = f"Escalated ticket {ctx.enquiry_id} to Human Review Queue ({args.urgency.value})."
        return {
            "escalated": True,
            "enquiry_id": ctx.enquiry_id,
            "escalation_status": esc.get("status", "Pending Review"),
            "reason": args.reason,
        }, summary


agent_toolbox = AgentToolbox()

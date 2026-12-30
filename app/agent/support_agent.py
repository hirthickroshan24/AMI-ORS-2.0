import logging
import hashlib
import json
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from app.agent.tools import AgentRunContext, agent_toolbox
from app.config import get_settings, settings_scope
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
from app.timing import diagnostic_id, diagnostic_scope, log_failure, mark_progress, timed_stage

logger = logging.getLogger(__name__)


class MultiIntentPlan(BaseModel):
    reply: str = Field(min_length=1, max_length=4000)
    priority: PriorityEnum
    sentiment: SentimentEnum
    confidence: float = Field(ge=0, le=1)
    summary: str = Field(min_length=3, max_length=300)
    reasoning: str = Field(min_length=3, max_length=500)


class AgentServiceError(Exception):
    def __init__(self, timed_out=False, ticket_id=None, kind=None, escalation_saved=False):
        super().__init__("Agent response timed out" if timed_out else "Live agent unavailable")
        self.timed_out = timed_out
        self.ticket_id = ticket_id
        self.kind = kind
        self.escalation_saved = escalation_saved
        self.submission_state = "saved" if ticket_id else "unknown"
        self.diagnostic_id = diagnostic_id()

# Provider failures that a different provider might not share. Auth and invalid-request
# errors are deliberately excluded: they are configuration problems, and switching
# providers would hide them.
FALLBACK_ELIGIBLE_REASONS = frozenset({"timeout", "rate_limit", "unavailable", "connection"})
MIN_FALLBACK_SECONDS = 5.0


def _other_provider(name: str) -> str:
    return "openai" if name == "gemini" else "gemini"


def _classify_provider_failure(exc: BaseException) -> str:
    """Coarse category for a provider error. Matches by class name and status code so this
    module does not need to import either provider SDK."""
    import httpx

    if isinstance(exc, AgentServiceError):
        if exc.timed_out:
            return "timeout"
        return {"quota": "rate_limit", "service_unavailable": "unavailable",
                "connection": "connection"}.get(exc.kind, "other")
    name = type(exc).__name__
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)) or name == "APITimeoutError":
        return "timeout"
    if name == "RateLimitError":
        return "rate_limit"
    if name == "InternalServerError":
        return "unavailable"
    if name == "APIConnectionError" or isinstance(exc, httpx.TransportError):
        return "connection"
    if name in ("AuthenticationError", "PermissionDeniedError"):
        return "auth"
    if name in ("BadRequestError", "NotFoundError", "UnprocessableEntityError"):
        return "invalid_request"
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 408:
        return "timeout"
    if code == 429:
        return "rate_limit"
    if code in (500, 502, 503, 504):
        return "unavailable"
    if code in (401, 403):
        return "auth"
    if code in (400, 404, 422):
        return "invalid_request"
    return "other"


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
  Call `search_knowledge_base` (and read the full `text` field of each result). Answer directly using retrieved details. Do NOT create an unnecessary ticket or escalate unless the user is reporting a concrete issue, asking to file a claim/refund, or asking for a human. Prior unresolved complaints in customer history NEVER turn a purely informational question into a complaint or ticket.
- AMBIGUOUS / VAGUE REQUESTS (e.g., "I need help", "Help me", "Something is wrong"):
  Do NOT call `create_or_update_ticket` or `route_to_department` yet. Ask a brief, helpful clarification question to identify the customer's actual issue first.
- CUSTOMER HISTORY ACCURACY:
  Only state that a customer has prior unresolved complaints if `lookup_customer_history` returned `unresolved_complaints >= 1` (use "multiple" ONLY when `>= 2`). Never count the current message as a prior complaint and never invent history.
- TECHNICAL SUPPORT & LOGIN QUESTIONS:
  Always call `search_knowledge_base` first and provide ALL concrete, actionable troubleshooting steps from the retrieved `text` field—do not merely create a ticket.
- INSUFFICIENT KNOWLEDGE / UNKNOWN PRODUCTS:
  If `search_knowledge_base` returns 0 matches or only unrelated products/documents, explicitly say the information is not available in the knowledge base. Do NOT cite unrelated documents, do NOT invent policy details, do NOT promise staff review, and do NOT create an unnecessary ticket unless the customer requests one.
- MULTI-INTENT CLASSIFICATION CONSISTENCY:
  - Classify as `Complaint` ONLY when dissatisfaction, poor service, damaged product, repeated failure, or escalation is expressed.
  - When a complaint also involves a technical/account issue or billing issue, preserve it in `secondary_category` (e.g., `category="Complaint"`, `secondary_category="Support"` or `"Billing"`) and route to BOTH departments.
  - For factual technical/account issues combined with billing issues WITHOUT complaint language (e.g., "I cannot log into my account, and I was charged twice this month"), classify as `category="Support"` and `secondary_category="Billing"`, and route to `["Support", "Billing"]`.
  - Ensure `create_or_update_ticket` categories and `route_to_department` departments match 100%.
- PRIORITY RULES:
  - `Urgent`: Legal threats, fraud/security emergencies, or explicit immediate-action demands.
  - `High`: Manager escalation requests, repeated unresolved complaints, major service failures, or significant financial disputes.
  - `Medium`: Routine complaints, product/service issues, standard refund requests, or sales inquiries.
  - `Low`: General information or FAQ questions.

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
        with diagnostic_scope(), timed_stage("agent.total"):
            try:
                with settings_scope():
                    return self._run_request(req)
            except AgentServiceError:
                raise
            except Exception as exc:
                log_failure("agent.request", exc)
                raise AgentServiceError() from None

    def _run_request(self, req: ChatRequest) -> ChatResponse:
        with timed_stage("submission.process"):
            if not req.request_id:
                return self._run(req)
            ctx = AgentRunContext(req, execution_mode="gemini_agent")
            payload = req.model_dump(exclude={"request_id"})
            fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            with timed_stage("submission.claim"):
                for _ in range(3):
                    claim = db_manager.claim_chat_request(req.request_id, fingerprint, ctx.enquiry_id)
                    if claim["state"] != "collision":
                        break
                    ctx = AgentRunContext(req, execution_mode="gemini_agent")
                else:
                    raise AgentServiceError()
            if claim["state"] == "complete":
                return ChatResponse.model_validate_json(claim["response_json"])
            if claim["state"] in ("running", "saved", "conflict"):
                raise AgentServiceError(ticket_id=claim.get("enquiry_id") if claim["state"] == "saved" else None,
                                        kind=claim["state"])
            ctx.enquiry_id = claim["enquiry_id"]
            try:
                result = self._run(req, existing_ctx=ctx)
            except Exception as exc:
                # Only release a claim for retry after checking the durable record.
                try:
                    saved = db_manager.get_enquiry(ctx.enquiry_id)
                except Exception as lookup_error:
                    log_failure("submission.verify", lookup_error)
                    if isinstance(exc, AgentServiceError):
                        exc.submission_state = "unknown"
                    raise exc from None
                if saved:
                    escalation = self._confirmed_escalation(ctx.enquiry_id)
                    mark_progress(ticket_saved=True, escalation_saved=bool(escalation))
                    raise AgentServiceError(timed_out=isinstance(exc, AgentServiceError) and exc.timed_out,
                                            ticket_id=ctx.enquiry_id, kind=getattr(exc, "kind", None),
                                            escalation_saved=bool(escalation)) from None
                db_manager.finish_chat_request(req.request_id)
                if isinstance(exc, AgentServiceError):
                    exc.submission_state = "not_saved"
                raise
            # If recording completion fails, leave the claim running. Re-execution
            # could repeat actions that have already completed.
            with timed_stage("submission.complete"):
                db_manager.finish_chat_request(req.request_id, result.model_dump_json())
            return result

    def _run(self, req: ChatRequest, existing_ctx: Optional[AgentRunContext] = None) -> ChatResponse:
        settings = get_settings()
        provider = (settings.LLM_PROVIDER or "gemini").strip().lower()
        if provider not in ("gemini", "openai"):
            provider = "gemini"
        provider_label = "OpenAI" if provider == "openai" else "Gemini"
        active_model = settings.OPENAI_MODEL if provider == "openai" else settings.GEMINI_MODEL
        use_live = (
            llm_client.is_live_openai_available() if provider == "openai"
            else llm_client.is_live_gemini_available()
        )

        if use_live:
            ctx = existing_ctx or AgentRunContext(req, execution_mode=f"{provider}_agent")
            ctx.execution_mode = f"{provider}_agent"
            try:
                if self._is_pure_greeting(req.message):
                    ctx.execution_mode = "local_greeting"
                    ctx.routed_to = "No ticket created"
                    with timed_stage("agent.greeting"):
                        return self._finalize_response(
                            ctx, "Hello! How can I help you today?",
                            is_mock=False, status_note="Local greeting",
                        )
                deadline_at = time.monotonic() + settings.AGENT_MAX_SECONDS
                res, ctx, failure = self._run_with_fallback(req, provider, ctx, deadline_at)
                if failure is not None:
                    raise failure
                used = res.provider_used or provider
                used_label = "OpenAI" if used == "openai" else "Gemini"
                used_model = settings.OPENAI_MODEL if used == "openai" else settings.GEMINI_MODEL
                if res.execution_mode == "local_action_confirmation":
                    llm_client.record_runtime_status(False, f"Live {used_label} response unavailable; saved actions retained")
                elif res.execution_mode == "local_timeout_fallback":
                    llm_client.record_runtime_status(False, f"Live {used_label} response timed out")
                else:
                    llm_client.record_runtime_status(True, f"Live {used_label} Agent ({used_model})")
                return res
            except Exception as exc:
                log_failure("agent.greeting" if ctx.execution_mode == "local_greeting" else "agent.live", exc)
                import httpx
                timed_out = isinstance(exc, (TimeoutError, httpx.TimeoutException)) or getattr(exc, "code", None) in (408, 504) or (
                    isinstance(exc, AgentServiceError) and exc.timed_out
                )
                code = getattr(exc, "code", None)
                kind = ("quota" if code == 429 else "service_unavailable" if code in (500, 502, 503) else
                        "connection" if isinstance(exc, httpx.TransportError) and not timed_out else
                        "access" if code in (401, 403) else "model_request" if code in (400, 404) else None)
                if isinstance(exc, AgentServiceError):
                    kind = exc.kind
                # A deadline can expire between tools as well as during generation.
                # Reconcile all transient exits against saved actions before returning.
                if timed_out or kind in ("quota", "service_unavailable", "connection", "empty_response", "step_limit", "ticket_action"):
                    reason = "limit" if kind == "step_limit" else "action" if kind == "ticket_action" else "service"
                    recovered = self._recover_completed_actions(ctx, reason=reason)
                    if recovered:
                        llm_client.record_runtime_status(False, f"Live {provider_label} response unavailable; saved actions retained")
                        return recovered
                ticket_id = None
                submission_state = "unknown"
                try:
                    saved = db_manager.get_enquiry(ctx.enquiry_id)
                    submission_state = "saved" if saved else "not_saved"
                    if saved:
                        ticket_id = ctx.enquiry_id
                except Exception as lookup_error:
                    log_failure("submission.verify", lookup_error)
                if (submission_state == "not_saved" and
                    (timed_out or kind in ("service_unavailable", "connection", "empty_response", "step_limit")) and
                    classifier_service.is_clearly_vague_help_request(req.message)):
                    ctx.execution_mode = "local_fallback"
                    ctx.routed_to = "Awaiting customer details (No ticket created)"
                    ctx.category = CategoryEnum.OTHER
                    ctx.priority = PriorityEnum.LOW
                    ctx.sentiment = SentimentEnum.NEUTRAL
                    reply = (
                        "Local fallback. I'd be happy to help, but I need a bit more detail first. "
                        "Could you describe your issue or question (for example, account access, billing, "
                        "pricing, or a product warranty)?"
                    )
                    llm_client.record_runtime_status(False, "Live service unavailable; local clarification used")
                    return self._finalize_response(ctx, reply, is_mock=False, status_note="Local fallback")
                if (submission_state == "not_saved" and
                    (timed_out or kind in ("quota", "service_unavailable", "connection"))):
                    fallback = self._run_local_fallback(req, ctx)
                    if fallback is not None:
                        llm_client.record_runtime_status(False, "Live service unavailable; local fallback used")
                        return fallback
                message = f"Live {provider_label} response timed out" if timed_out else f"Live {provider_label} request failed"
                logger.warning("%s", message)
                llm_client.record_runtime_status(False, message)
                error = AgentServiceError(timed_out, ticket_id, kind=kind,
                                          escalation_saved=bool(self._confirmed_escalation(ticket_id)) if ticket_id else False)
                error.submission_state = submission_state
                raise error from None

        if not settings.OFFLINE_MOCK_MODE:
            raise AgentServiceError(kind="not_configured")
        return self._run_mock_simulation(
            req,
            fallback_reason="OFFLINE_MOCK_MODE=True",
            existing_ctx=existing_ctx,
        )

    def _run_local_fallback(self, req, ctx):
        """Use local policy and tools only after a verified pre-save transient failure."""
        plan = classifier_service.local_fallback_plan(req.message)
        if not plan:
            return None  # Keep the recoverable error for ambiguous requests.
        classification, informational = plan
        if not informational and not req.request_id:
            return None  # Mutating fallback needs a reusable submission ID.
        ctx.execution_mode = "local_fallback"
        ctx.local_knowledge_only = True
        ctx.local_actions_only = True
        ctx.retrieved_sources = []
        ctx.category = classification.category
        ctx.priority = classification.priority
        ctx.sentiment = classification.sentiment
        ctx.secondary_category = classification.secondary_category
        with timed_stage("agent.local_fallback"):
            kb = agent_toolbox.execute_tool(ctx, "search_knowledge_base", {"query": req.message[:500], "top_k": 5})
            # Require a topic match as well as the local retrieval score. A shared
            # generic word alone is insufficient to cite a policy or guide.
            topics = (
                (r"\bdashboard\b", r"\bdashboard\b"),
                (r"\b(?:log\s*in|login|sign\s*in|account|password)\b", r"\b(?:log\s*in|login|sign\s*in|account|password)\b"),
                (r"\b(?:charg(?:e|ed|es)|billing|invoice|refund|payment)\b", r"\b(?:charg(?:e|ed|es)|billing|invoice|refund|payment)\b"),
                (r"\b(?:pricing|prices?|plans?|product|sales|demo|quote)\b", r"\b(?:pricing|prices?|plans?|product|sales|demo|quote)\b"),
            )
            wanted = [target for trigger, target in topics if re.search(trigger, req.message, re.I)]
            if wanted:
                ctx.retrieved_sources = [r for r in ctx.retrieved_sources if r.get("score", 0) >= 0.5 and
                                         any(re.search(pattern, (r.get("section") or "") + " " + r.get("text", ""), re.I)
                                             for pattern in wanted)]
            else:
                ctx.retrieved_sources = [r for r in ctx.retrieved_sources if r.get("score", 0) >= 0.5]
            if informational:
                if classification.category == CategoryEnum.OTHER and not ctx.retrieved_sources:
                    return None  # Preserve honest recoverable timeout when KB evidence is insufficient.
                ctx.routed_to = "Direct knowledge response (no ticket)"
                if ctx.retrieved_sources:
                    source = ctx.retrieved_sources[0]
                    reply = f"Local fallback. According to {source['source']},\n\n{source['text']}"
                else:
                    reply = "Local fallback. I couldn't find matching information in the local knowledge base. Could you share more detail about your question?"
                return self._finalize_response(ctx, reply, is_mock=False, status_note="Local fallback")
            history = agent_toolbox.execute_tool(ctx, "lookup_customer_history", {"user_email": req.user_email})
            escalate = classification.human_escalation_required or (
                history.get("unresolved_complaints", 0) > 0 and classification.category == CategoryEnum.SUPPORT)
            ctx.review_planned = escalate
            try:
                created = agent_toolbox.execute_tool(ctx, "create_or_update_ticket", {
                    "category": classification.category.value, "secondary_category": classification.secondary_category,
                    "priority": classification.priority.value, "sentiment": classification.sentiment.value,
                    "confidence": classification.confidence, "summary": classification.summary,
                    "reasoning": classification.reasoning,
                })
                if not created.get("stored_in_sqlite"):
                    raise AgentServiceError(kind="ticket_action")
                departments = [classification.category.value]
                if classification.secondary_category:
                    departments.append(classification.secondary_category)
                agent_toolbox.execute_tool(ctx, "route_to_department", {
                    "departments": departments, "summary": classification.summary,
                })
                if escalate:
                    agent_toolbox.execute_tool(ctx, "escalate_to_human", {
                        "reason": "Local policy requires human review for a complaint or billing dispute, or an unresolved complaint.",
                        "urgency": classification.priority.value,
                    })
            except (RuntimeError, AgentServiceError):
                recovered = self._recover_completed_actions(ctx, reason="fallback")
                if recovered:
                    return recovered
                raise AgentServiceError(kind="ticket_action") from None
            recovered = self._recover_completed_actions(ctx, reason="fallback")
            if recovered:
                return recovered
            raise AgentServiceError(kind="ticket_action")

    @staticmethod
    def _is_pure_greeting(message: str) -> bool:
        return bool(re.fullmatch(
            r"(?:hi|hello|hey|good\s+(?:morning|afternoon|evening))[\s!.,?]*",
            message.strip(), flags=re.IGNORECASE,
        ))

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

    @staticmethod
    def _build_openai_tool_declarations():
        """Same 5 tools as the Gemini declarations, in OpenAI Responses API function-tool format."""
        return [
            {
                "type": "function",
                "name": "search_knowledge_base",
                "description": "Search company Knowledge Base (Customer Inquiry Policy, pricing, troubleshooting guides, and refund policy).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query keywords."},
                        "top_k": {"type": "integer", "description": "Number of chunks to return (1-5)."},
                    },
                    "required": ["query"],
                },
            },
            {
                "type": "function",
                "name": "lookup_customer_history",
                "description": "Look up prior customer tickets by email or specific enquiry ID (e.g., ENQ-...) to detect repeat issues or check status.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "user_email": {"type": "string", "description": "Customer email address."},
                        "enquiry_id": {"type": "string", "description": "Optional specific ticket ID."},
                    },
                    "required": [],
                },
            },
            {
                "type": "function",
                "name": "create_or_update_ticket",
                "description": "Classify and save an actionable customer ticket in SQLite. Precedence: Complaint > Billing > Sales > Support > Other (use Support + Billing for factual login+billing issues without complaint language).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "category": {"type": "string", "enum": ["Sales", "Support", "Complaint", "Billing", "Other"]},
                        "secondary_category": {"type": "string", "enum": ["Sales", "Support", "Complaint", "Billing", "Other"]},
                        "priority": {"type": "string", "enum": ["Low", "Medium", "High", "Urgent"]},
                        "sentiment": {"type": "string", "enum": ["Positive", "Neutral", "Negative"]},
                        "confidence": {"type": "number"},
                        "summary": {"type": "string", "description": "Brief 1-line summary."},
                        "reasoning": {"type": "string", "description": "Short policy justification."},
                    },
                    "required": ["category", "priority", "sentiment", "summary", "reasoning"],
                },
            },
            {
                "type": "function",
                "name": "route_to_department",
                "description": "Route a logged ticket to its corresponding department(s) matching the ticket's primary and secondary categories.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "departments": {
                            "type": "array",
                            "items": {"type": "string", "enum": ["Sales", "Support", "Complaint", "Billing", "Other"]},
                        },
                        "summary": {"type": "string", "description": "Actionable summary for the department team."},
                    },
                    "required": ["departments", "summary"],
                },
            },
            {
                "type": "function",
                "name": "escalate_to_human",
                "description": "Queue the ticket in the Human Review Escalation Queue for policy exceptions, repeat complaints, legal threats, low confidence, or manager requests.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string", "description": "Clear policy reason for human escalation."},
                        "urgency": {"type": "string", "enum": ["Low", "Medium", "High", "Urgent"]},
                    },
                    "required": ["reason", "urgency"],
                },
            },
        ]

    def _dispatch_live(self, req: ChatRequest, provider: str, ctx: AgentRunContext, deadline_at: float) -> ChatResponse:
        settings = get_settings()
        if provider == "openai":
            return self._run_openai_agent(req, max_steps=settings.MAX_AGENT_STEPS, existing_ctx=ctx,
                                          deadline_at=deadline_at)
        return self._run_gemini_agent(req, max_steps=settings.MAX_AGENT_STEPS, existing_ctx=ctx,
                                      deadline_at=deadline_at)

    def _run_with_fallback(self, req: ChatRequest, primary: str, ctx: AgentRunContext, deadline_at: float):
        """Run the selected provider, and at most one other provider if allowed.

        Returns (response, final_ctx, failure). Exactly one of response or failure is set.
        Each provider is attempted at most once per request.
        """
        try:
            res = self._dispatch_live(req, primary, ctx, deadline_at)
        except Exception as primary_exc:
            reason = self._fallback_reason(primary_exc, ctx, primary, deadline_at)
            if reason is None:
                return None, ctx, primary_exc
            secondary = _other_provider(primary)
            # Fresh context for the second provider, but the same enquiry ID, so any
            # ticket it saves is the same record and the request claim still applies.
            ctx2 = AgentRunContext(req, execution_mode=f"{secondary}_agent")
            ctx2.enquiry_id = ctx.enquiry_id
            ctx2.tool_traces = list(ctx.tool_traces)
            ctx2.step_counter = ctx.step_counter
            self._record_fallback_step(ctx2, primary, secondary, reason)
            logger.warning("AI provider fallback: %s -> %s (%s)", primary, secondary, reason)
            try:
                res = self._dispatch_live(req, secondary, ctx2, deadline_at)
            except Exception as secondary_exc:
                return None, ctx2, secondary_exc
            res.primary_provider = primary
            res.provider_used = secondary
            res.fallback_used = True
            res.fallback_reason = reason
            return res, ctx2, None
        res.primary_provider = primary
        res.provider_used = primary
        return res, ctx, None

    def _fallback_reason(self, exc: BaseException, ctx: AgentRunContext, primary: str, deadline_at: float) -> Optional[str]:
        """Return the failure category if fallback is allowed for this failure, otherwise None."""
        if not get_settings().AI_FALLBACK_ENABLED:
            return None
        reason = _classify_provider_failure(exc)
        if reason not in FALLBACK_ELIGIBLE_REASONS:
            logger.warning("AI fallback not used: %s error is not recoverable by switching providers", reason)
            return None
        secondary = _other_provider(primary)
        has_credentials = (llm_client.has_gemini_credentials() if secondary == "gemini"
                           else llm_client.has_openai_credentials())
        if not has_credentials:
            logger.warning("AI fallback not used: %s credentials are not configured", secondary)
            return None
        if self._ticket_persisted(ctx):
            logger.warning("AI fallback not used: a ticket was already saved in this request")
            return None
        if deadline_at - time.monotonic() < MIN_FALLBACK_SECONDS:
            logger.warning("AI fallback not used: request time budget is nearly exhausted")
            return None
        return reason

    def _ticket_persisted(self, ctx: AgentRunContext) -> bool:
        """True if anything from this request may already have been saved. Fails closed."""
        if ctx.ticket_logged or ctx.completed_actions:
            return True
        try:
            return db_manager.get_enquiry(ctx.enquiry_id) is not None
        except sqlite3.Error as exc:
            log_failure("submission.verify", exc)
            return True

    @staticmethod
    def _record_fallback_step(ctx: AgentRunContext, primary: str, secondary: str, reason: str) -> None:
        ctx.step_counter += 1
        ctx.tool_traces.append(AgentToolCallTrace(
            step_index=ctx.step_counter, tool_name="provider_fallback", status="warning",
            tool_output={"from_provider": primary, "to_provider": secondary, "reason": reason, "ticket_saved": False},
            decision_summary=(f"Switched from {primary} to {secondary} after a recoverable {reason} error. "
                              "No ticket had been saved, so nothing was duplicated."),
        ))

    def _run_openai_agent(
        self, req: ChatRequest, max_steps: int = 6, existing_ctx: Optional[AgentRunContext] = None,
        deadline_at: Optional[float] = None,
    ) -> ChatResponse:
        """OpenAI equivalent of _run_gemini_agent, using the Responses API function-calling loop.

        Mirrors the Gemini loop's tool ordering, guardrails, caching, deadline handling and
        idempotent recovery exactly. The specialised billing-workflow shortcut
        (_run_billing_workflow) is Gemini-only in this phase; OpenAI handles those messages
        through this same general tool-calling loop instead.
        """
        import openai

        settings = get_settings()
        model_name = settings.OPENAI_MODEL or "gpt-6.1-terra"
        client = llm_client.get_openai_client()
        ctx = existing_ctx or AgentRunContext(req, execution_mode="openai_agent")

        deadline = deadline_at if deadline_at is not None else time.monotonic() + settings.AGENT_MAX_SECONDS
        with timed_stage("agent.history"):
            history_text = memory_store.format_history_prompt(req.session_id)
        initial_prompt = (
            f"Conversation History:\n{history_text}\n\n"
            f"Customer Name: {req.user_name}\n"
            f"Customer Email: {req.user_email}\n"
            f"Assigned Reference ID (used only if a ticket is logged): {ctx.enquiry_id}\n"
            f"Customer Message: \"\"\"{req.message}\"\"\"\n\n"
            "Select the appropriate tools dynamically, provide actionable grounded guidance, and report only verified tool results."
        )

        input_items: List[Any] = [{"role": "user", "content": initial_prompt}]
        tools = self._build_openai_tool_declarations()

        final_reply: Optional[str] = None
        read_cache = {}
        manager_complaint = self._is_manager_complaint(req.message)
        ambiguous_request = classifier_service.is_ambiguous_request(req.message)
        informational_question = classifier_service.is_purely_informational_question(req.message)
        action_order = {"create_or_update_ticket": 1, "route_to_department": 2, "escalate_to_human": 3}

        for _ in range(max_steps):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                recovered = self._recover_completed_actions(ctx)
                if recovered:
                    return recovered
                raise AgentServiceError(timed_out=True)
            try:
                with timed_stage("openai.generate"):
                    response = client.with_options(timeout=max(1.0, min(settings.OPENAI_TIMEOUT_SECONDS, remaining))).responses.create(
                        model=model_name,
                        instructions=AGENT_SYSTEM_PROMPT,
                        input=input_items,
                        tools=tools,
                        store=False,
                    )
            except (openai.APITimeoutError,) as exc:
                recovered = self._recover_completed_actions(ctx, reason="service")
                if recovered:
                    return recovered
                raise AgentServiceError(timed_out=True) from exc
            except openai.RateLimitError as exc:
                recovered = self._recover_completed_actions(ctx, reason="service")
                if recovered:
                    return recovered
                raise AgentServiceError(kind="quota") from exc
            except openai.APIConnectionError as exc:
                recovered = self._recover_completed_actions(ctx, reason="service")
                if recovered:
                    return recovered
                raise AgentServiceError(kind="connection") from exc
            except openai.InternalServerError as exc:
                recovered = self._recover_completed_actions(ctx, reason="service")
                if recovered:
                    return recovered
                raise AgentServiceError(kind="service_unavailable") from exc

            if time.monotonic() >= deadline:
                recovered = self._recover_completed_actions(ctx)
                if recovered:
                    return recovered
                raise AgentServiceError(timed_out=True)

            output_items = list(response.output or [])
            if not output_items:
                raise AgentServiceError(kind="empty_response")

            function_calls = [
                (position, item)
                for position, item in enumerate(output_items)
                if getattr(item, "type", None) == "function_call"
            ]

            if not function_calls:
                text_parts = [
                    content.text
                    for item in output_items
                    if getattr(item, "type", None) == "message"
                    for content in (getattr(item, "content", None) or [])
                    if getattr(content, "type", None) == "output_text" and getattr(content, "text", None)
                ]
                final_reply = "\n".join(text_parts).strip()
                if manager_complaint and final_reply:
                    try:
                        final_reply = self._complete_manager_complaint(ctx)
                    except (RuntimeError, AgentServiceError):
                        recovered = self._recover_completed_actions(ctx, reason="action")
                        if recovered:
                            return recovered
                        raise
                elif not final_reply:
                    raise AgentServiceError(kind="empty_response")
                break

            input_items.extend(output_items)
            response_items = []
            escalation_saved = False
            ordered_calls = sorted(function_calls, key=lambda pair: action_order.get(pair[1].name, 0))
            for position, fc in ordered_calls:
                if time.monotonic() >= deadline:
                    if escalation_saved:
                        break
                    raise AgentServiceError(timed_out=True)
                fn_name = fc.name
                fn_args = json.loads(fc.arguments) if fc.arguments else {}
                if ambiguous_request and fn_name in ("create_or_update_ticket", "route_to_department", "escalate_to_human"):
                    tool_result = {
                        "error": "Request is too vague to create a ticket. Ask the customer for specific details first."
                    }
                    response_items.append((position, {
                        "type": "function_call_output", "call_id": fc.call_id,
                        "output": json.dumps({"result": tool_result}),
                    }))
                    continue
                if informational_question and fn_name in ("create_or_update_ticket", "route_to_department", "escalate_to_human"):
                    tool_result = {
                        "error": (
                            "This is a purely informational question. Do not create a ticket, route to a department, "
                            "or escalate. Answer directly using retrieved knowledge base content."
                        )
                    }
                    response_items.append((position, {
                        "type": "function_call_output", "call_id": fc.call_id,
                        "output": json.dumps({"result": tool_result}),
                    }))
                    continue
                if manager_complaint and fn_name in ("route_to_department", "escalate_to_human") and not ctx.ticket_logged:
                    continue
                if manager_complaint and fn_name == "create_or_update_ticket" and not ctx.ticket_logged:
                    detected_sec = classifier_service.detect_secondary_intent_for_complaint(req.message)
                    priority_val = classifier_service.complaint_priority_for_message(req.message).value
                    fn_args.update(category="Complaint", priority=priority_val, sentiment="Negative")
                    if not fn_args.get("secondary_category") and detected_sec:
                        fn_args["secondary_category"] = detected_sec.value
                cache_key = (fn_name, json.dumps(fn_args, sort_keys=True))
                if fn_name in {"search_knowledge_base", "lookup_customer_history"} and cache_key in read_cache:
                    tool_result = read_cache[cache_key]
                else:
                    try:
                        with timed_stage("agent.tool"):
                            tool_result = agent_toolbox.execute_tool(ctx, fn_name, fn_args, is_mock=False)
                    except RuntimeError:
                        if fn_name in ("create_or_update_ticket", "route_to_department", "escalate_to_human"):
                            recovered = self._recover_completed_actions(ctx, reason="action")
                            if recovered:
                                return recovered
                        raise
                    if fn_name in {"search_knowledge_base", "lookup_customer_history"} and "error" not in tool_result:
                        read_cache[cache_key] = tool_result
                if (fn_name == "escalate_to_human" and tool_result.get("escalated") is True
                        and ctx.category == CategoryEnum.COMPLAINT):
                    escalation_saved = True
                if time.monotonic() >= deadline and not escalation_saved:
                    recovered = self._recover_completed_actions(ctx, reason="action")
                    if recovered:
                        return recovered
                    raise AgentServiceError(timed_out=True)
                response_items.append((position, {
                    "type": "function_call_output", "call_id": fc.call_id,
                    "output": json.dumps({"result": tool_result}),
                }))
                if escalation_saved:
                    break

            if escalation_saved:
                try:
                    final_reply = self._complete_manager_complaint(ctx) if manager_complaint else self._complaint_confirmation(ctx)
                except (RuntimeError, AgentServiceError):
                    recovered = self._recover_completed_actions(ctx, reason="action")
                    if recovered:
                        return recovered
                    raise
                break
            if manager_complaint:
                try:
                    final_reply = self._complete_manager_complaint(ctx)
                except (RuntimeError, AgentServiceError):
                    recovered = self._recover_completed_actions(ctx, reason="action")
                    if recovered:
                        return recovered
                    raise
                break
            input_items.extend(part for _, part in sorted(response_items, key=lambda pair: pair[0]))

        if not final_reply:
            recovered = self._recover_completed_actions(ctx, reason="limit")
            if recovered:
                return recovered
            raise AgentServiceError(kind="step_limit")

        final_reply = self._apply_policy_guardrails(ctx, final_reply, is_mock=False)
        with timed_stage("agent.finalize"):
            return self._finalize_response(ctx, final_reply, is_mock=False, status_note=f"Live OpenAI Agent ({model_name})")

    def _run_gemini_agent(
        self, req: ChatRequest, max_steps: int = 6, existing_ctx: Optional[AgentRunContext] = None,
        deadline_at: Optional[float] = None,
    ) -> ChatResponse:
        from google.genai import types
        import httpx

        settings = get_settings()
        model_name = settings.GEMINI_MODEL or "gemini-3.8-flash"
        client = llm_client.get_genai_client()
        ctx = existing_ctx or AgentRunContext(req, execution_mode="gemini_agent")

        deadline = deadline_at if deadline_at is not None else time.monotonic() + settings.AGENT_MAX_SECONDS
        if self._is_access_billing_request(req.message):
            return self._run_billing_workflow(req, ctx, client, model_name, settings, deadline)
        if self._is_invoice_duplicate_request(req.message):
            return self._run_billing_workflow(req, ctx, client, model_name, settings, deadline, invoice_only=True)
        with timed_stage("agent.history"):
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
        tools = [self._build_gemini_tool_declarations()]

        final_reply: Optional[str] = None
        read_cache = {}
        manager_complaint = self._is_manager_complaint(req.message)
        ambiguous_request = classifier_service.is_ambiguous_request(req.message)
        informational_question = classifier_service.is_purely_informational_question(req.message)

        for _ in range(max_steps):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                recovered = self._recover_completed_actions(ctx)
                if recovered:
                    return recovered
                raise AgentServiceError(timed_out=True)
            tool_config = types.GenerateContentConfig(
                system_instruction=AGENT_SYSTEM_PROMPT,
                tools=tools,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                http_options=types.HttpOptions(
                    timeout=max(1, int(min(settings.GEMINI_TIMEOUT_SECONDS, remaining) * 1000)),
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
            try:
                with timed_stage("gemini.generate"):
                    response = client.models.generate_content(
                        model=model_name, contents=contents, config=tool_config,
                    )
            except Exception as exc:
                if isinstance(exc, (TimeoutError, httpx.TransportError)) or getattr(exc, "code", None) in (408, 429, 500, 502, 503, 504):
                    recovered = self._recover_completed_actions(ctx, reason="service")
                    if recovered:
                        return recovered
                raise
            if time.monotonic() >= deadline:
                recovered = self._recover_completed_actions(ctx)
                if recovered:
                    return recovered
                raise AgentServiceError(timed_out=True)

            candidate = response.candidates[0] if response.candidates else None
            if not candidate or not candidate.content:
                raise AgentServiceError(kind="empty_response")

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
                    if getattr(part, "text", None) and not getattr(part, "thought", False)
                ]
                final_reply = "\n".join(text_parts).strip()
                if manager_complaint and final_reply:
                    try:
                        final_reply = self._complete_manager_complaint(ctx)
                    except (RuntimeError, AgentServiceError):
                        recovered = self._recover_completed_actions(ctx, reason="action")
                        if recovered:
                            return recovered
                        raise
                elif not final_reply:
                    raise AgentServiceError(kind="empty_response")
                break

            response_parts = []
            escalation_saved = False
            # Gemini can return dependent calls together in any order.
            call_positions = {id(call): index for index, call in enumerate(function_calls)}
            action_order = {"create_or_update_ticket": 1, "route_to_department": 2, "escalate_to_human": 3}
            function_calls.sort(key=lambda call: action_order.get(call.name, 0))
            for fc in function_calls:
                if time.monotonic() >= deadline:
                    if escalation_saved:
                        break
                    raise AgentServiceError(timed_out=True)
                fn_name = fc.name
                fn_args = dict(fc.args) if fc.args else {}
                if ambiguous_request and fn_name in ("create_or_update_ticket", "route_to_department", "escalate_to_human"):
                    tool_result = {
                        "error": "Request is too vague to create a ticket. Ask the customer for specific details first."
                    }
                    response_parts.append((call_positions[id(fc)], types.Part(function_response=types.FunctionResponse(
                        id=getattr(fc, "id", None), name=fn_name, response={"result": tool_result},
                    ))))
                    continue
                if informational_question and fn_name in ("create_or_update_ticket", "route_to_department", "escalate_to_human"):
                    tool_result = {
                        "error": (
                            "This is a purely informational question. Do not create a ticket, route to a department, "
                            "or escalate. Answer directly using retrieved knowledge base content."
                        )
                    }
                    response_parts.append((call_positions[id(fc)], types.Part(function_response=types.FunctionResponse(
                        id=getattr(fc, "id", None), name=fn_name, response={"result": tool_result},
                    ))))
                    continue
                if manager_complaint and fn_name in ("route_to_department", "escalate_to_human") and not ctx.ticket_logged:
                    continue
                if manager_complaint and fn_name == "create_or_update_ticket" and not ctx.ticket_logged:
                    detected_sec = classifier_service.detect_secondary_intent_for_complaint(req.message)
                    priority_val = classifier_service.complaint_priority_for_message(req.message).value
                    fn_args.update(category="Complaint", priority=priority_val, sentiment="Negative")
                    if not fn_args.get("secondary_category") and detected_sec:
                        fn_args["secondary_category"] = detected_sec.value
                cache_key = (fn_name, json.dumps(fn_args, sort_keys=True))
                if fn_name in {"search_knowledge_base", "lookup_customer_history"} and cache_key in read_cache:
                    tool_result = read_cache[cache_key]
                else:
                    try:
                        with timed_stage("agent.tool"):
                            tool_result = agent_toolbox.execute_tool(ctx, fn_name, fn_args, is_mock=False)
                    except RuntimeError:
                        if fn_name in ("create_or_update_ticket", "route_to_department", "escalate_to_human"):
                            recovered = self._recover_completed_actions(ctx, reason="action")
                            if recovered:
                                return recovered
                        raise
                    if fn_name in {"search_knowledge_base", "lookup_customer_history"} and "error" not in tool_result:
                        read_cache[cache_key] = tool_result
                if (fn_name == "escalate_to_human" and tool_result.get("escalated") is True
                        and ctx.category == CategoryEnum.COMPLAINT):
                    escalation_saved = True
                if time.monotonic() >= deadline and not escalation_saved:
                    recovered = self._recover_completed_actions(ctx, reason="action")
                    if recovered:
                        return recovered
                    raise AgentServiceError(timed_out=True)
                response_parts.append((call_positions[id(fc)], types.Part(function_response=types.FunctionResponse(
                    id=getattr(fc, "id", None), name=fn_name, response={"result": tool_result},
                ))))
                if escalation_saved:
                    break

            if escalation_saved:
                # The queue write is authoritative. Finish from its verified result
                # so a subsequent model failure cannot strand an already saved action.
                try:
                    final_reply = self._complete_manager_complaint(ctx) if manager_complaint else self._complaint_confirmation(ctx)
                except (RuntimeError, AgentServiceError):
                    recovered = self._recover_completed_actions(ctx, reason="action")
                    if recovered:
                        return recovered
                    raise
                break
            if manager_complaint:
                try:
                    final_reply = self._complete_manager_complaint(ctx)
                except (RuntimeError, AgentServiceError):
                    recovered = self._recover_completed_actions(ctx, reason="action")
                    if recovered:
                        return recovered
                    raise
                break
            contents.append(types.Content(role="user", parts=[part for _, part in sorted(response_parts)]))

        if not final_reply:
            recovered = self._recover_completed_actions(ctx, reason="limit")
            if recovered:
                return recovered
            raise AgentServiceError(kind="step_limit")

        final_reply = self._apply_policy_guardrails(ctx, final_reply, is_mock=False)
        with timed_stage("agent.finalize"):
            return self._finalize_response(ctx, final_reply, is_mock=False, status_note=f"Live Gemini Agent ({model_name})")

    @staticmethod
    def _confirmed_escalation(ticket_id):
        try:
            return db_manager.get_escalation(ticket_id)
        except sqlite3.Error as exc:
            log_failure("submission.verify_escalation", exc)
            return None

    def _recover_completed_actions(self, ctx, reason="service"):
        """Describe persisted actions without rerunning any mutating tool."""
        try:
            saved = db_manager.get_enquiry(ctx.enquiry_id)
        except sqlite3.Error as exc:
            log_failure("submission.verify", exc)
            return None
        if not saved:
            return None
        route = ctx.completed_actions.get("route_to_department", {})
        required = {saved["category"]}
        if saved.get("secondary_category"):
            required.add(saved["secondary_category"])
        routed = bool(route.get("departments") and "error" not in route
                      and saved["routed_to"] == route.get("routed_to")
                      and required.issubset(set(route["departments"])))
        escalation = self._confirmed_escalation(ctx.enquiry_id)
        review_requested = (ctx.review_planned or ctx.human_escalation_required or saved["human_escalation_required"]
                            or self._is_manager_complaint(ctx.request.message))
        ctx.ticket_logged = True
        ctx.category = CategoryEnum(saved["category"])
        ctx.secondary_category = saved.get("secondary_category")
        ctx.priority = PriorityEnum(saved["priority"])
        ctx.sentiment = SentimentEnum(saved["sentiment"])
        ctx.routed_to = saved["routed_to"] if routed else "Routing not confirmed"
        ctx.routed_departments = list(route["departments"]) if routed else []
        ctx.human_escalation_required = bool(escalation)
        ctx.execution_mode = "local_fallback" if reason == "fallback" else "local_action_confirmation"
        intro = {"service": "The live assistant could not finish its response.",
                 "fallback": "The live service was unavailable. Local fallback confirmed these actions.",
                 "limit": "The live assistant reached its processing limit."}.get(
                     reason, "Some requested actions could not be confirmed.")
        lines = [intro, f"Ticket {ctx.enquiry_id} was saved.",
                 f"Classification: {ctx.category.value}" + (f" + {ctx.secondary_category}" if ctx.secondary_category else ""),
                 f"Priority: {ctx.priority.value}"]
        lines.append(f"Department routing: {ctx.routed_to}." if routed
                     else "Department routing has not been confirmed. Please check Stored Enquiries.")
        if routed:
            if route.get("real_email_sent"):
                lines.append("At least one department email was sent.")
            if route.get("simulated"):
                lines.append("Department Routing (Simulated Mock Mode — no real email sent for simulated deliveries).")
            if route.get("notification_failed"):
                lines.append("A department notification failed.")
            if not any(route.get(k) for k in ("real_email_sent", "simulated", "notification_failed")):
                lines.append("No department notification delivery was confirmed.")
        if escalation:
            lines.append(f"Human review status: {escalation['status']}.")
        elif review_requested:
            lines.append("Human review has not been confirmed.")
        if reason == "fallback" and ctx.retrieved_sources:
            source = ctx.retrieved_sources[0]
            lines.append(f"Local knowledge from {source['source']}:\n{source['text']}")
        ctx.step_counter += 1
        ctx.tool_traces.append(AgentToolCallTrace(
            step_index=ctx.step_counter, tool_name="local_action_confirmation", status="warning",
            tool_output={"ticket_saved": True, "routing_confirmed": routed, "escalation_confirmed": bool(escalation),
                         "partial": not routed or bool(review_requested and not escalation)
                         or bool(routed and (route.get("notification_failed") or not
                                 any(route.get(k) for k in ("real_email_sent", "simulated"))))},
            decision_summary="Reported saved actions without repeating notifications.",
        ))
        with timed_stage("agent.finalize"):
            return self._finalize_response(ctx, "\n".join(lines), is_mock=False,
                                           status_note="Local fallback" if reason == "fallback" else "Local action confirmation")

    @staticmethod
    def _is_manager_complaint(message: str) -> bool:
        return classifier_service.is_manager_escalation_request(message)

    @staticmethod
    def _complaint_confirmation(ctx) -> str:
        return ("I'm sorry you've experienced this issue. Your complaint has been placed in the human review queue. "
                f"Your ticket reference is {ctx.enquiry_id}.")

    def _complete_manager_complaint(self, ctx) -> str:
        """Enforce an explicit manager request after a successful live model turn."""
        secondary = (
            CategoryEnum(ctx.secondary_category)
            if ctx.secondary_category
            else classifier_service.detect_secondary_intent_for_complaint(ctx.request.message)
        )
        priority_val = classifier_service.complaint_priority_for_message(ctx.request.message).value
        if not ctx.ticket_logged:
            ticket_args = {
                "category": "Complaint",
                "priority": priority_val,
                "sentiment": "Negative",
                "confidence": 1.0,
                "summary": (
                    f"Customer requested manager review ({secondary.value} issue)"
                    if secondary else "Customer requested manager review"
                ),
                "reasoning": (
                    f"Customer explicitly requested manager review for a {secondary.value.lower()} issue."
                    if secondary else "Customer explicitly requested manager review."
                ),
            }
            if secondary:
                ticket_args["secondary_category"] = secondary.value
            created = agent_toolbox.execute_tool(ctx, "create_or_update_ticket", ticket_args)
            if not created.get("stored_in_sqlite"):
                raise AgentServiceError(kind="ticket_action")
        if not ctx.completed_actions.get("route_to_department", {}).get("departments"):
            departments = ["Complaint"]
            if secondary and secondary.value not in departments:
                departments.append(secondary.value)
            routed = agent_toolbox.execute_tool(ctx, "route_to_department", {
                "departments": departments,
                "summary": (
                    f"Customer requested manager review ({secondary.value} issue)"
                    if secondary else "Customer requested manager review"
                ),
            })
            if not routed.get("departments"):
                raise AgentServiceError(kind="ticket_action")
        if not ctx.completed_actions.get("escalate_to_human", {}).get("escalated"):
            escalated = agent_toolbox.execute_tool(ctx, "escalate_to_human", {
                "reason": "Customer explicitly requested manager review.", "urgency": priority_val,
            })
            if not escalated.get("escalated"):
                raise AgentServiceError(kind="ticket_action")
        return self._complaint_confirmation(ctx)

    @staticmethod
    def _is_access_billing_request(message: str) -> bool:
        text = message.casefold().replace("’", "'")
        if re.search(r"\b(complaint|complain|manager|human|legal|refund|cancel|fraud|stolen|urgent)\b", text):
            return False
        access = re.search(r"\b(can't|cannot|can not|unable to)\s+(access|log\s*in(?:to)?|sign\s*in)\b", text)
        billing = re.search(r"\b(duplicate|double|twice|two charges|charged twice|double charged)\b", text)
        return bool(access and billing and re.search(r"\b(account|login|sign in|access)\b", text)
                    and re.search(r"\b(charge|charges|charged|invoice|billing|payment)\b", text))

    @staticmethod
    def _is_invoice_duplicate_request(message: str) -> bool:
        text = message.casefold().replace("\u2019", "'")
        if re.search(r"\b(complaint|complain|manager|human|legal|refund|cancel|fraud|stolen|urgent|login|access|sales|upgrade|quote|troubleshoot)\b", text):
            return False
        return bool(re.search(r"\binvoice\b", text)
                    and re.search(r"\b(copy|send|provide|download)\b", text)
                    and re.search(r"\b(double|duplicate|twice|two charges|charged twice)\b", text)
                    and re.search(r"\b(charge|charges|charged|billing|payment)\b", text))

    def _run_billing_workflow(self, req, ctx, client, model_name, settings, deadline, invoice_only=False):
        """One live generation followed by verified actions for explicit billing requests."""
        import httpx
        from google.genai import types

        ctx.local_knowledge_only = True
        with timed_stage("agent.history"):
            history = memory_store.format_history_prompt(req.session_id)
            prior = agent_toolbox.execute_tool(ctx, "lookup_customer_history", {"user_email": req.user_email})
        with timed_stage("agent.local_knowledge"):
            access = ({} if invoice_only else agent_toolbox.execute_tool(
                ctx, "search_knowledge_base", {"query": "account login troubleshooting", "top_k": 2}))
            billing = agent_toolbox.execute_tool(ctx, "search_knowledge_base", {"query": "duplicate subscription charge invoice billing", "top_k": 2})
        remaining = deadline - time.monotonic() - 5
        if remaining <= 0:
            raise AgentServiceError(timed_out=True)
        task = (
            "Handle this invoice-copy and duplicate-charge enquiry as Billing. Explain that the invoice request "
            "and duplicate charge need billing review. Do not claim an invoice was sent, a charge verified, "
            "or a refund approved."
            if invoice_only else
            "Handle this factual account-access and duplicate-billing enquiry as Support + Billing. "
            "Provide helpful account troubleshooting grounded in the supplied knowledge. Explain that the duplicate "
            "charge needs billing review."
        )
        prompt = (
            task + " Do not claim actions, refunds, resolutions, or future contact. "
            "Return a concise customer reply and classification details. Use only the supplied policy context.\n"
            f"Conversation: {history}\nCustomer message: {req.message}\n"
            f"Customer history: {json.dumps(prior)}\n"
            f"Account knowledge: {json.dumps(access)}\nBilling knowledge: {json.dumps(billing)}"
        )
        config = types.GenerateContentConfig(
            system_instruction=("You are a customer support assistant. Ground policy details in the supplied knowledge. "
                                "Never invent actions, promises, prices or policy exceptions."),
            response_mime_type="application/json", response_schema=MultiIntentPlan,
            max_output_tokens=1200,
            http_options=types.HttpOptions(
                timeout=max(1, int(min(settings.GEMINI_SINGLE_TURN_SECONDS, remaining) * 1000)),
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        try:
            with timed_stage("gemini.generate"):
                response = client.models.generate_content(model=model_name, contents=prompt, config=config)
        except Exception as exc:
            if isinstance(exc, (TimeoutError, httpx.TimeoutException)) or getattr(exc, "code", None) in (408, 504):
                raise AgentServiceError(timed_out=True) from None
            raise
        with timed_stage("gemini.parse"):
            plan = response.parsed
            if not isinstance(plan, MultiIntentPlan):
                plan = MultiIntentPlan.model_validate(plan) if plan is not None else MultiIntentPlan.model_validate_json(response.text)
        if time.monotonic() >= deadline:
            raise AgentServiceError(timed_out=True)
        return self._complete_billing_plan(ctx, plan, model_name, invoice_only)

    def _complete_billing_plan(self, ctx, plan, model_name, invoice_only):
        """Complete a successful live billing plan using the existing tools."""
        departments = ["Billing"] if invoice_only else ["Support", "Billing"]
        try:
            created = agent_toolbox.execute_tool(ctx, "create_or_update_ticket", {
                "category": "Billing" if invoice_only else "Support",
                "secondary_category": None if invoice_only else "Billing", "priority": plan.priority.value,
                "sentiment": plan.sentiment.value, "confidence": plan.confidence,
                "summary": plan.summary, "reasoning": plan.reasoning,
            })
        except RuntimeError:
            recovered = self._recover_completed_actions(ctx, reason="action")
            if recovered:
                return recovered
            raise
        if not created.get("stored_in_sqlite"):
            raise AgentServiceError()
        try:
            routed = agent_toolbox.execute_tool(ctx, "route_to_department", {
                "departments": departments, "summary": plan.summary,
            })
        except RuntimeError:
            recovered = self._recover_completed_actions(ctx, reason="action")
            if recovered:
                return recovered
            raise
        if "error" in routed or not routed.get("departments"):
            recovered = self._recover_completed_actions(ctx, reason="action")
            if recovered:
                return recovered
            raise AgentServiceError()
        if plan.confidence < 0.7 or any(t["category"] == "Complaint" and t["status"] != "Resolved"
                                        for t in ctx.history_matches):
            try:
                agent_toolbox.execute_tool(ctx, "escalate_to_human", {
                    "reason": "Low confidence or unresolved complaint in customer history.", "urgency": "High",
                })
            except RuntimeError:
                recovered = self._recover_completed_actions(ctx, reason="action")
                if recovered:
                    return recovered
                raise
        reply = plan.reply
        if invoice_only and model_name:
            # Invoice delivery and charge verification require separate actions.
            # Confirm only the ticket and routing performed above.
            reply = ("Your invoice-copy request and duplicate-charge concern have been "
                     "recorded for Billing review.")
        reply = self._apply_policy_guardrails(ctx, reply, is_mock=False)
        with timed_stage("agent.finalize"):
            status = f"Live Gemini Agent ({model_name})" if model_name else "Local timeout fallback"
            return self._finalize_response(ctx, reply, is_mock=False, status_note=status)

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

        # Pure greetings or vague requests: reply directly without unnecessary ticket or routing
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

        if classifier_service.is_ambiguous_request(req.message) and not ctx.ticket_logged:
            ctx.reasoning = "[OFFLINE MOCK SIMULATION] Request is too vague; asked for clarification before creating a ticket."
            ctx.routed_to = "Awaiting customer details (No ticket created)"
            mock_reply = (
                f"[OFFLINE MOCK SIMULATION — {fallback_reason}]\n\n"
                "I'd be happy to help. Could you please describe the specific issue or question "
                "(for example, account access, billing, pricing, or a product warranty)?"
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

        # 2b. Check unsupported customer-history claims (must match distinct retrieved prior records)
        if not is_mock:
            distinct_unresolved = len({
                r.get("enquiry_id")
                for r in ctx.history_matches
                if r.get("enquiry_id")
                and r.get("enquiry_id") != ctx.enquiry_id
                and r.get("category") == "Complaint"
                and r.get("status") != "Resolved"
            })
            claims_multiple_complaints = bool(re.search(
                r"\b(?:multiple|several|repeated)\s+unresolved\s+complaints?\b",
                reply_text,
                re.IGNORECASE,
            ))
            claims_any_history_complaint = bool(re.search(
                r"\b(?:you\s+have|your\s+history\s+(?:shows|has|includes)|prior|previous)\b[^.!?\n]{0,40}"
                r"\bunresolved\s+complaints?\b",
                reply_text,
                re.IGNORECASE,
            ))
            if claims_multiple_complaints and (not ctx.history_lookup_succeeded or distinct_unresolved < 2):
                if ctx.history_lookup_succeeded and distinct_unresolved == 1:
                    reply_text = re.sub(
                        r"\b(?:multiple|several|repeated)\s+unresolved\s+complaints?\b",
                        "one unresolved complaint",
                        reply_text,
                        flags=re.IGNORECASE,
                    )
                    guard_actions.append("Adjusted complaint history wording to match 1 distinct unresolved complaint")
                else:
                    reply_text = re.sub(
                        r"[^.!?\n]*(?:multiple|several|repeated)\s+unresolved\s+complaints?[^.!?\n]*[.!?]?\s*",
                        "",
                        reply_text,
                        flags=re.IGNORECASE,
                    ).strip() or "How can I help you today?"
                    guard_actions.append("Removed unsupported multiple-complaint history claim")
            elif claims_any_history_complaint and (not ctx.history_lookup_succeeded or distinct_unresolved < 1):
                reply_text = re.sub(
                    r"[^.!?\n]*(?:you\s+have|your\s+history\s+(?:shows|has|includes)|prior|previous)[^.!?\n]{0,40}"
                    r"unresolved\s+complaints?[^.!?\n]*[.!?]?\s*",
                    "",
                    reply_text,
                    flags=re.IGNORECASE,
                ).strip() or "How can I help you today?"
                guard_actions.append("Removed unsupported unresolved-complaint history claim")

        # Unverified escalation claims must never appear when no escalation was recorded.
        if not is_mock and not ctx.human_escalation_required:
            false_escalation = bool(re.search(
                r"\b(?:i|we)\s+(?:have\s+)?escalated\s+(?:this|it|your\s+(?:request|issue|case|ticket|enquir(?:y|ies)|inquir(?:y|ies)))\b|"
                r"\b(?:this|it|your\s+(?:request|issue))\s+(?:is|was|has\s+been)\s+(?:now\s+)?escalated\b|"
                r"\bplaced\s+(?:this|it|your\s+(?:request|issue|ticket))\s+in\s+the\s+human\s+review\s+queue\b|"
                r"\bflagged\s+(?:this|it|your\s+(?:request|issue))\s+for\s+(?:urgent\s+)?human\s+review\b",
                reply_text,
                re.IGNORECASE,
            ))
            if false_escalation:
                if classifier_service.is_ambiguous_request(ctx.request.message) and not ctx.ticket_logged:
                    reply_text = (
                        "I'd be happy to help. I have not created or escalated a new ticket yet. "
                        "Could you please clarify the specific issue you are experiencing today?"
                    )
                else:
                    reply_text = re.sub(
                        r"[^.!?\n]*\b(?:(?:i|we)\s+(?:have\s+)?escalated|(?:is|was|has\s+been)\s+(?:now\s+)?escalated|"
                        r"placed\s+[^.!?\n]*human\s+review\s+queue|flagged\s+[^.!?\n]*human\s+review)[^.!?\n]*[.!?]?\s*",
                        "",
                        reply_text,
                        flags=re.IGNORECASE,
                    ).strip() or "I can confirm only the actions shown in the verified system summary."
                guard_actions.append("Removed unverified escalation claim")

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
                route = ctx.completed_actions.get("route_to_department", {})
                if route.get("real_email_sent"):
                    summary_lines.append(f"- Department Notification (Real SMTP Sent): at least one email; routing: {ctx.routed_to}")
                if route.get("simulated"):
                    simulation_note = ("some notifications simulated; no email sent for those"
                                       if route.get("real_email_sent") or route.get("notification_failed")
                                       else "Simulated Mock Mode — no real email sent")
                    summary_lines.append(
                        f"- Department Routing ({simulation_note}): {ctx.routed_to}"
                    )
                if route.get("notification_failed"):
                    summary_lines.append(f"- Department routing recorded; a notification failed: {ctx.routed_to}")
                if not any(route.get(k) for k in ("real_email_sent", "simulated", "notification_failed")):
                    summary_lines.append(f"- Department routing recorded: {ctx.routed_to}")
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

        response = ChatResponse(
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
        mark_progress(response_constructed=True)
        return response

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
                    "At least one real SMTP email dispatched"
                    if ctx.real_email_sent
                    else "Mock notification logged (no external email)" if ctx.simulated_notification
                    else "Notification delivery not confirmed"
                    if ctx.ticket_logged
                    else "No alert dispatched"
                ),
                duration_ms=1.0,
            ),
            PipelineNodeTrace(
                node_id="route_by_category",
                node_name="Dynamic Routing",
                status=node_status if ctx.routed_departments else "skipped",
                message=f"Routed to: {ctx.routed_to}" if ctx.routed_departments else "Routing not confirmed",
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

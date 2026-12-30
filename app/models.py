from enum import Enum
import re
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator


class CategoryEnum(str, Enum):
    SALES = "Sales"
    SUPPORT = "Support"
    COMPLAINT = "Complaint"
    BILLING = "Billing"
    OTHER = "Other"


class PriorityEnum(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"
    URGENT = "Urgent"


class SentimentEnum(str, Enum):
    POSITIVE = "Positive"
    NEUTRAL = "Neutral"
    NEGATIVE = "Negative"


class TicketStatusEnum(str, Enum):
    OPEN = "Open"
    IN_PROGRESS = "In Progress"
    ESCALATED = "Escalated"
    RESOLVED = "Resolved"


class EscalationStatusEnum(str, Enum):
    PENDING_REVIEW = "Pending Review"
    ACKNOWLEDGED = "Acknowledged"
    RESOLVED = "Resolved"


class ChatRequest(BaseModel):
    request_id: Optional[str] = Field(default=None, min_length=8, max_length=80, pattern=r"^[A-Za-z0-9-]+$")
    message: str = Field(..., min_length=1, max_length=4000, description="Customer chat message")
    session_id: str = Field(default="default-session", max_length=128, description="Conversation session ID")
    user_name: Optional[str] = Field(default="Guest User", max_length=120, description="Customer full name")
    user_email: Optional[str] = Field(default="guest@example.com", max_length=200, description="Customer email address")

    @field_validator("user_name")
    @classmethod
    def validate_customer_name(cls, value: Optional[str]) -> str:
        if not value or not value.strip():
            raise ValueError("Customer name is required.")
        return value.strip()

    @field_validator("user_email")
    @classmethod
    def validate_customer_email(cls, value: Optional[str]) -> str:
        if not value or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value.strip()):
            raise ValueError("A valid customer email is required.")
        return value.strip()

    @field_validator("message")
    @classmethod
    def validate_message(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        return cleaned


class ClassificationResult(BaseModel):
    category: CategoryEnum
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    reasoning: str = Field(default="")
    summary: Optional[str] = Field(default=None)
    secondary_category: Optional[str] = Field(default=None)
    human_escalation_required: bool = Field(default=False)
    sentiment: SentimentEnum = Field(default=SentimentEnum.NEUTRAL)
    priority: PriorityEnum = Field(default=PriorityEnum.MEDIUM)


class EnrichedEnquiry(BaseModel):
    enquiry_id: str
    session_id: str
    user_name: str
    user_email: str
    raw_message: str
    category: CategoryEnum
    secondary_category: Optional[str] = None
    human_escalation_required: bool = False
    confidence: float
    reasoning: str
    sentiment: SentimentEnum
    priority: PriorityEnum
    subject: str
    created_at: str


class PipelineNodeTrace(BaseModel):
    node_id: str
    node_name: str
    status: str = "success"  # success, warning, failed, skipped, mock
    message: str
    data: Optional[Dict[str, Any]] = None
    duration_ms: float = 0.0


class AgentToolCallTrace(BaseModel):
    step_index: int
    tool_name: str
    tool_args: Dict[str, Any] = Field(default_factory=dict)
    tool_output: Dict[str, Any] = Field(default_factory=dict)
    status: str = "success"  # success, warning, blocked, error, mock
    decision_summary: str
    duration_ms: float = 0.0


class ChatResponse(BaseModel):
    reply: str
    enquiry_id: str
    ticket_logged: bool = False
    category: CategoryEnum
    secondary_category: Optional[str] = None
    priority: PriorityEnum = PriorityEnum.MEDIUM
    sentiment: SentimentEnum = SentimentEnum.NEUTRAL
    routed_to: str
    human_escalation_required: bool = False
    execution_mode: str = "gemini_agent"  # gemini_agent | mock_simulation
    is_mock: bool = False
    pipeline_trace: List[PipelineNodeTrace]
    agent_steps: List[AgentToolCallTrace] = Field(default_factory=list)
    retrieved_sources: List[Dict[str, Any]] = Field(default_factory=list)
    # Provider metadata (added in Phase 3). Defaults keep older stored responses valid.
    provider_used: Optional[str] = None  # gemini | openai, when a live provider produced the run
    primary_provider: Optional[str] = None  # the provider selected in Settings
    fallback_used: bool = False
    fallback_reason: Optional[str] = None  # timeout | rate_limit | unavailable | connection


class DocumentChunk(BaseModel):
    doc_id: str
    source_name: str
    chunk_index: int
    text: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IngestResponse(BaseModel):
    status: str
    file_name: str
    chunks_indexed: int
    duration_ms: float
    message: str


class TestConnectionResponse(BaseModel):
    service: str
    connected: bool
    message: str
    details: Optional[Dict[str, Any]] = None


class EscalationUpdateRequest(BaseModel):
    status: EscalationStatusEnum
    reviewer_notes: str = Field(default="", max_length=1000)


class TicketStatusUpdateRequest(BaseModel):
    status: TicketStatusEnum
    reviewer_notes: str = Field(default="", max_length=1000)


# --- Validated Tool Argument Schemas for the AI Agent ---

class SearchKBInput(BaseModel):
    query: str = Field(..., min_length=2, max_length=500, description="Focused search query for company policies, pricing, troubleshooting, or refunds.")
    top_k: int = Field(default=3, ge=1, le=5)


class LookupHistoryInput(BaseModel):
    user_email: Optional[str] = Field(default=None, max_length=200, description="Customer email address to check prior enquiries or open tickets.")
    enquiry_id: Optional[str] = Field(default=None, max_length=64, description="Specific enquiry/ticket ID (e.g., ENQ-20261217-XXXXXX).")


class CreateOrUpdateTicketInput(BaseModel):
    category: CategoryEnum = Field(..., description="Primary category: Sales, Support, Complaint, Billing, or Other.")
    secondary_category: Optional[CategoryEnum] = Field(default=None, description="Optional secondary category for multi-intent messages.")
    priority: PriorityEnum = Field(..., description="Assigned priority: Low, Medium, High, or Urgent.")
    sentiment: SentimentEnum = Field(..., description="Detected customer sentiment: Positive, Neutral, or Negative.")
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    summary: str = Field(..., min_length=3, max_length=300, description="Concise 1-line summary of the customer's issue.")
    reasoning: str = Field(..., min_length=3, max_length=500, description="Policy justification for this classification and priority.")


class RouteDepartmentInput(BaseModel):
    departments: List[CategoryEnum] = Field(..., min_length=1, max_length=3, description="Department(s) to notify (supports multi-intent routing).")
    summary: str = Field(..., min_length=3, max_length=400, description="Actionable summary sent to the department team(s).")


class EscalateHumanInput(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500, description="Policy reason requiring human review (e.g., legal threat, repeated unresolved issue, policy exception, low confidence, explicit manager request).")
    urgency: PriorityEnum = Field(default=PriorityEnum.HIGH)

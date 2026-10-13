from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
from enum import Enum
from datetime import datetime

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

class ChatRequest(BaseModel):
    message: str = Field(..., description="Customer chat message")
    session_id: str = Field(default="default-session", description="Conversation session ID")
    user_name: Optional[str] = Field(default="Guest User", description="Customer full name")
    user_email: Optional[str] = Field(default="guest@example.com", description="Customer email address")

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
    status: str = "success"  # success, warning, failed, skipped
    message: str
    data: Optional[Dict[str, Any]] = None
    duration_ms: float = 0.0

class ChatResponse(BaseModel):
    reply: str
    enquiry_id: str
    category: CategoryEnum
    routed_to: str
    pipeline_trace: List[PipelineNodeTrace]
    retrieved_sources: List[Dict[str, Any]] = []

class DocumentChunk(BaseModel):
    doc_id: str
    source_name: str
    chunk_index: int
    text: str
    metadata: Dict[str, Any] = {}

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

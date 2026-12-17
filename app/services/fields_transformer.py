import uuid
from datetime import datetime
from app.models import ChatRequest, ClassificationResult, EnrichedEnquiry


class FieldsTransformer:
    """Normalizes incoming chat requests and classification metadata into an EnrichedEnquiry."""

    def transform(self, req: ChatRequest, classification: ClassificationResult) -> EnrichedEnquiry:
        timestamp_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        date_prefix = datetime.now().strftime("%Y%m%d")
        short_id = uuid.uuid4().hex[:6].upper()
        enquiry_id = f"ENQ-{date_prefix}-{short_id}"

        words = req.message.strip().split()
        first_few = " ".join(words[:7]) + ("..." if len(words) > 7 else "")
        subject = f"[{classification.category.value.upper()}] {first_few}"

        return EnrichedEnquiry(
            enquiry_id=enquiry_id,
            session_id=req.session_id,
            user_name=(req.user_name or "Guest User").strip(),
            user_email=(req.user_email or "guest@example.com").strip(),
            raw_message=req.message.strip(),
            category=classification.category,
            secondary_category=classification.secondary_category,
            human_escalation_required=classification.human_escalation_required,
            confidence=classification.confidence,
            reasoning=classification.reasoning,
            sentiment=classification.sentiment,
            priority=classification.priority,
            subject=subject,
            created_at=timestamp_str,
        )


fields_transformer = FieldsTransformer()
